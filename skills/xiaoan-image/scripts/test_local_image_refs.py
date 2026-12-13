"""Tests for local reference image uploads, native OpenAI/Gemini passthrough, and ephemeral Seedream refs."""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SCRIPTS_DIR = Path(__file__).resolve().parent
DEPLOY_DIR = SCRIPTS_DIR.parents[2] / "deploy"
if str(DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(DEPLOY_DIR))

import ephemeral_refs as er  # noqa: E402
import image_relay as relay  # noqa: E402
import prompt_studio  # noqa: E402
import seedream_ref_relay as srr  # noqa: E402

PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aXXsAAAAASUVORK5CYII="
PNG = base64.b64decode(PNG_B64)
DATA_PNG = f"data:image/png;base64,{PNG_B64}"


class EphemeralRefStoreTests(unittest.TestCase):
    def test_register_head_get_expiry_and_revoke(self):
        store = er.EphemeralRefStore()
        tok, rel = store.register(PNG, "image/png", owner_job="job-1", max_downloads=2)
        self.assertTrue(rel.startswith("/api/public-ref/") and rel.endswith(".png"))
        self.assertEqual(store.active_count(), 1)

        # HEAD does not consume download budget
        for _ in range(3):
            res = store.fetch(tok, consume=False)
            self.assertEqual(res, (PNG, "image/png"))

        # GET consumes budget and deletes once depleted
        self.assertEqual(store.fetch(tok, consume=True), (PNG, "image/png"))
        self.assertEqual(store.fetch(tok, consume=True), (PNG, "image/png"))
        self.assertIsNone(store.fetch(tok, consume=True))
        self.assertEqual(store.active_count(), 0)

        # Path traversal or unknown token rejected
        self.assertIsNone(store.fetch("../etc/passwd"))
        self.assertIsNone(store.fetch("abc.png"))

        # revoke_job cleans immediately
        tok2, _ = store.register(PNG, "image/png", owner_job="job-2", ttl=300)
        self.assertEqual(store.active_count(), 1)
        self.assertEqual(store.revoke_job("job-2"), 1)
        self.assertIsNone(store.fetch(tok2))

        # Invalid bytes / spoofed MIME rejected
        with self.assertRaises(ValueError):
            er.decode_data_url_image("data:image/png;base64," + base64.b64encode(b"not-a-png").decode())

    def test_resolve_public_base_url_blocks_loopback_and_private_hosts(self):
        self.assertEqual(er.resolve_public_base_url({"Host": "127.0.0.1:8765"}), "")
        self.assertEqual(er.resolve_public_base_url({"Host": "localhost:8765"}), "")
        self.assertEqual(er.resolve_public_base_url({"Host": "192.168.1.50:8765"}), "")
        self.assertEqual(
            er.resolve_public_base_url({"X-Forwarded-Proto": "https", "X-Forwarded-Host": "studio.example.com"}),
            "https://studio.example.com",
        )
        self.assertEqual(
            er.resolve_public_base_url({"Host": "127.0.0.1:8765"}, env_public_base="https://ai.22codex.xyz/"),
            "https://ai.22codex.xyz",
        )


class LocalRelayAndStudioTests(unittest.TestCase):
    def test_openai_and_gemini_accept_data_url_and_local_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_png = Path(tmp) / "local.png"
            local_png.write_bytes(PNG)

            # OpenAI multipart receives binary directly for local file and data URL
            gpt_body = relay.task_body("gpt-image-2.6-flare", "修图", "1024x1024", 1, [str(local_png), DATA_PNG])
            req = relay.submit_request("https://gateway.example", "stub-key", gpt_body, 10)
            self.assertEqual(req.full_url, "https://gateway.example/v1/images/edits?async=true")
            msg = BytesParser(policy=policy.default).parsebytes(
                ("Content-Type: " + req.get_header("Content-type") + "\r\n\r\n").encode() + req.data
            )
            parts = [p.get_payload(decode=True) for p in msg.iter_parts() if p.get_param("name", header="content-disposition") == "image[]"]
            self.assertEqual(parts, [PNG, PNG])

            # Gemini inlineData receives local file bytes natively
            gem_body = relay.task_body("gemini-nano-banana-3", "修图", "2K", 1, [str(local_png)])
            g_req = relay.submit_request("https://gateway.example", "stub-key", gem_body, 10)
            self.assertTrue(g_req.full_url.endswith("/v1beta/models/gemini-nano-banana-3:generateContent"))
            g_payload = json.loads(g_req.data)
            self.assertEqual(g_payload["contents"][0]["parts"][1], {"inlineData": {"mimeType": "image/png", "data": PNG_B64}})

    def test_studio_seedream_rejects_local_without_public_domain_and_cleans_up_with_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = prompt_studio.Settings(Path(tmp) / "settings.json")
            with patch.dict(os.environ, {"KLONG_BASE_URL": "https://gateway.example", "KLONG_API_KEY": "fake-key"}, clear=False):
                settings.data = {"active_connection_id": "environment"}
                store = er.EphemeralRefStore()
                jobs = prompt_studio.Jobs(prompt_studio.Gallery(Path(tmp) / "out"), settings, ephemeral_refs=store)

                # 1) Loopback Host -> clear error, zero tokens allocated
                with self.assertRaisesRegex(ValueError, "KLONG_PUBLIC_BASE_URL|公网"):
                    jobs.create(
                        {
                            "media_type": "image",
                            "model": "seedream-5.5",
                            "prompt": "换背景",
                            "size": "1K",
                            "count": 1,
                            "ordered_reference_images": [{"kind": "data_url", "value": DATA_PNG, "name": "a.png"}],
                        },
                        request_headers={"Host": "127.0.0.1:8765"},
                    )
                self.assertEqual(store.active_count(), 0)

                # 2) Public domain configured -> token registered only at submit, never exposed in job, revoked on finish
                captured_args: list[str] = []

                def fake_run(job_id, payload, connection, prev_res, prev_batches, batch, exec_refs=None):
                    captured_args.extend(exec_refs or [])
                    # Token is active during job execution and serves HTTP GET
                    self.assertEqual(store.active_count(), 1)
                    token_name = exec_refs[0].rsplit("/", 1)[-1]
                    self.assertEqual(store.fetch(token_name, consume=False), (PNG, "image/png"))
                    store.revoke_job(job_id)

                with patch.object(jobs, "run", side_effect=fake_run):
                    job = jobs.create(
                        {
                            "media_type": "image",
                            "model": "seedream-5.5",
                            "prompt": "换背景",
                            "size": "1K",
                            "count": 1,
                            "ordered_reference_images": [{"kind": "data_url", "value": DATA_PNG, "name": "a.png"}],
                        },
                        request_headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "studio.example.com"},
                    )
                time.sleep(0.05)
                self.assertEqual(len(captured_args), 1)
                self.assertTrue(captured_args[0].startswith("https://studio.example.com/api/public-ref/"))
                # Must not leak ephemeral URL into returned job metadata or reference_images
                self.assertNotIn("/api/public-ref/", json.dumps(job, ensure_ascii=False))
                self.assertEqual(job["reference_images"], [])
                self.assertEqual(len(job["references"]), 1)
                self.assertEqual(store.active_count(), 0)

    def test_docker_seedream_relay_lifecycle_and_immediate_revoke_on_upstream_error(self):
        captured_upstream_payloads: list[dict] = []
        next_upstream_status = {"code": 202, "body": {"task_id": "sd_task_1", "status": "queued"}}

        class FakeUpstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                captured_upstream_payloads.append(json.loads(self.rfile.read(length).decode("utf-8")))
                raw = json.dumps(next_upstream_status["body"]).encode("utf-8")
                self.send_response(next_upstream_status["code"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        upstream_base = f"http://127.0.0.1:{upstream.server_port}"
        store = er.EphemeralRefStore()
        relay_server = srr.RelayServer(("127.0.0.1", 0), store=store, upstream_base=upstream_base)
        threading.Thread(target=relay_server.serve_forever, daemon=True).start()
        relay_base = f"http://127.0.0.1:{relay_server.server_port}"

        try:
            with patch.object(srr, "_resolve_upstream_target", return_value=(upstream_base, {})):
                # A) Successful submit registers token under public domain, upstream can fetch it, response hides URL
                req = Request(
                    f"{relay_base}/api/seedream-relay/submit",
                    data=json.dumps({
                        "model": "seedream-5.5",
                        "prompt": "小猫",
                        "size": "1K",
                        "n": 1,
                        "reference_images": [DATA_PNG],
                    }).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer test-key",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "studio.example.com",
                    },
                    method="POST",
                )
                with urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 202)
                    client_json = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(client_json, {"task_id": "sd_task_1", "status": "queued"})
                self.assertEqual(store.active_count(), 1)
                ephemeral_url = captured_upstream_payloads[-1]["reference_images"][0]
                self.assertTrue(ephemeral_url.startswith("https://studio.example.com/api/public-ref/"))

                # Public origin endpoint serves the image with no-store & noindex
                path_only = "/" + ephemeral_url.split("://", 1)[1].split("/", 1)[1]
                with urlopen(f"{relay_base}{path_only}", timeout=5) as img_resp:
                    self.assertEqual(img_resp.status, 200)
                    self.assertEqual(img_resp.read(), PNG)
                    self.assertIn("no-store", img_resp.headers.get("Cache-Control", ""))
                    self.assertIn("noindex", img_resp.headers.get("X-Robots-Tag", ""))

                # Client revokes on completion -> immediate 404
                rev_req = Request(
                    f"{relay_base}/api/seedream-relay/revoke",
                    data=json.dumps({"task_id": "sd_task_1"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(rev_req, timeout=5) as rev_resp:
                    self.assertEqual(json.loads(rev_resp.read().decode("utf-8"))["revoked"], 1)
                self.assertEqual(store.active_count(), 0)
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{relay_base}{path_only}", timeout=5)
                self.assertEqual(ctx.exception.code, 404)

                # B) Upstream 401 invalid key -> token MUST be revoked immediately (no bucket abuse!)
                next_upstream_status.update({"code": 401, "body": {"error": {"message": "invalid key"}}})
                bad_req = Request(
                    f"{relay_base}/api/seedream-relay/submit",
                    data=json.dumps({
                        "model": "seedream-5.5",
                        "prompt": "小猫",
                        "size": "1K",
                        "n": 1,
                        "reference_images": [DATA_PNG],
                    }).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer fake-key",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "studio.example.com",
                    },
                    method="POST",
                )
                with self.assertRaises(HTTPError) as err_ctx:
                    urlopen(bad_req, timeout=5)
                self.assertEqual(err_ctx.exception.code, 401)
                self.assertEqual(store.active_count(), 0)
        finally:
            relay_server.shutdown()
            relay_server.server_close()
            upstream.shutdown()
            upstream.server_close()
