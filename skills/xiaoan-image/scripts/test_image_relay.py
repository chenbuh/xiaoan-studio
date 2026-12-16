"""Offline regression checks for the local studio and both image relay formats."""
import base64
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import image_relay as relay
from agent_bridge import AgentManager
from prompt_studio import Gallery, Jobs, Settings

PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aXXsAAAAASUVORK5CYII="
PNG = base64.b64decode(PNG_B64)
GEMINI_OUTPUT = {"candidates": [{"content": {"parts": [
    {"text": "done"}, {"inlineData": {"mimeType": "image/png", "data": PNG_B64}}]}}]}


class ImageRelayTests(unittest.TestCase):
    def test_rules_and_catalog(self):
        from pricing_catalog import _normalize_pricing_response, classify_models_for_connection
        self.assertEqual(len(set(relay.MODELS)), 18)
        rows = [{"model_name": m, "supported_endpoint_types": ["image-generation"]}
                for m in (*relay.MODELS, "gpt-image-2-exact", "[官渠]gpt-image-custom")]
        catalog = _normalize_pricing_response("https://example.org", {"data": rows})
        self.assertEqual({m: row["protocol"] for m, row in catalog["models"].items()},
                         {m: relay.image_protocol(m) for m in relay.MODELS})
        with patch("pricing_catalog.sync_pricing_catalog", return_value=catalog):
            listed = classify_models_for_connection([r["model_name"] for r in rows] + ["seedance2.5", "gpt-4.1"])
        self.assertEqual(listed["image_models"], list(relay.MODELS))
        self.assertEqual(listed["video_models"], ["seedance2.5"])
        self.assertEqual(listed["chat_models"], ["gpt-4.1"])
        for model in relay.GPT_MODELS + relay.GEMINI_MODELS:
            self.assertEqual(relay.task_body(model, "tea")["resolution"], "auto")
        for model, size, n in ((relay.GPT_MODELS[0], "1K", 1), (relay.GPT_MODELS[0], "auto", 11),
                              (relay.GEMINI_MODELS[0], "2K", 2), ("other", "auto", 1)):
            with self.assertRaises(ValueError):
                relay.task_body(model, "tea", size, n)
        with self.assertRaises(ValueError):
            relay.task_body(relay.GPT_MODELS[0], "tea", provider_options={"layer": True})

    def test_reference_bytes_in_edit_and_gemini(self):
        ref = "https://images.example.org/ref.png"
        with patch.object(relay, "public_image", return_value=(PNG, "image/png")) as fetch:
            model = "[官渠]gpt-image-2.6-sunburst"
            body = relay.task_body(model, "红茶", "1536x1024", 2, [ref])
            req = relay.submit_request("https://gateway.example", "stub", body, 12)
            self.assertEqual(req.get_header("User-agent"), relay.seedream.USER_AGENT)
            self.assertEqual(req.full_url, "https://gateway.example/v1/images/edits?async=true")
            msg = BytesParser(policy=policy.default).parsebytes(
                ("Content-Type: " + req.get_header("Content-type") + "\r\n\r\n").encode() + req.data)
            fields = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in msg.iter_parts()}
            self.assertEqual(fields, {"model": model.encode(), "prompt": "红茶".encode(),
                                      "n": b"2", "size": b"1536x1024", "image": PNG})
            body = relay.task_body("gemini-nano-banana-2.1", "tea", "2k", 1, [ref])
            req = relay.submit_request("https://gateway.example", "stub", body, 12)
            self.assertEqual(req.get_header("User-agent"), relay.seedream.USER_AGENT)
            self.assertTrue(req.full_url.endswith("/v1beta/models/gemini-nano-banana-2.1:generateContent"))
            payload = json.loads(req.data)
            self.assertEqual(payload["generationConfig"]["imageConfig"], {"imageSize": "2K"})
            self.assertEqual(payload["contents"][0]["parts"][1], {"inlineData": {"data": PNG_B64, "mimeType": "image/png"}})
            self.assertEqual(fetch.call_count, 2)
        response = Mock()
        response.getheader.return_value = "http://127.0.0.1/ref"
        response.status = 302
        with patch.object(relay.http.client, "HTTPSConnection") as conn:
            conn.return_value.getresponse.return_value.__enter__.return_value = response
            with self.assertRaises(ValueError):
                relay.public_image(ref, 1, 1000, schemes=("http", "https"))
            conn.return_value.request.assert_called_once_with(
                "GET", "/ref.png", headers={"Accept": "image/*", "User-Agent": relay.seedream.USER_AGENT}
            )
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with patch.object(socket, "getaddrinfo", return_value=records), patch.object(socket, "socket") as sock:
            with self.assertRaises(ValueError):
                relay._public_socket(("images.example.org", 443), 1)
            sock.assert_not_called()
        with patch.object(relay, "public_image", return_value=(PNG, "image/png")) as fetch:
            self.assertEqual(relay.artifact_bytes("https://gateway.example", "secret", model, "t", 0,
                                                  {"url": ref}, 5, 0), (PNG, "image/png"))
            fetch.assert_called_once_with(ref, 5, relay.RESULT_LIMIT)

    def test_no_resubmit_and_retry_after(self):
        body = relay.task_body("[官渠]gpt-image-2", "tea")
        for states in ([relay.seedream.TransientError("HTTP 503")],
                       [({"id": "t", "status": "queued"}, 202, 5),
                        ({"id": "t", "status": "failed", "error": {"message": "quota"}}, 200, 2)]):
            with patch.object(relay, "_json_response", side_effect=states) as request, patch.object(relay.time, "sleep") as wait:
                with self.assertRaises(RuntimeError):
                    relay.run_task("https://gateway.example", "key", body, 40, 3, lambda _: None)
                self.assertEqual([call.args[0].get_method() for call in request.call_args_list],
                                 ["POST", "GET"][:len(states)])
                if len(states) > 1:
                    wait.assert_called_once_with(5)
                    self.assertEqual(request.call_args_list[-1].args[0].get_header("Authorization"), "Bearer key")

    def test_poll_rejects_another_task_id(self):
        states = [({"id": "task_a", "status": "queued"}, 202, 0),
                  ({"id": "task_b", "status": "completed", "result": GEMINI_OUTPUT}, 200, 0)]
        with patch.object(relay, "_json_response", side_effect=states) as request:
            with self.assertRaisesRegex(RuntimeError, "task_a"):
                relay.run_task("https://gateway.example", "key", relay.task_body(relay.GEMINI_MODELS[0], "tea"), 10, 1, lambda _: None)
        self.assertEqual([call.args[0].get_method() for call in request.call_args_list], ["POST", "GET"])

    def test_async_gemini_native_result(self):
        states = [({"id": "t-1", "status": "queued"}, 202, 0),
                  ({"status": "completed", "result": GEMINI_OUTPUT}, 200, 0)]
        for model in relay.GEMINI_MODELS:
            with patch.object(relay, "_json_response", side_effect=states) as request:
                body = relay.task_body(model, "tea", "4K")
                task_id, images = relay.run_task("https://gateway.example", "key", body, 10, 1, lambda _: None)
                self.assertEqual(request.call_args_list[0].args[0].full_url,
                                 f"https://gateway.example/v1beta/models/{model}:generateContent")
                self.assertEqual(request.call_args_list[1].args[0].full_url,
                                 "https://gateway.example/v1/images/generations/t-1")
                self.assertEqual(relay.artifact_bytes("", "", model, task_id, 0, images[0], 5, 0), (PNG, "image/png"))
        with self.assertRaises(ValueError):
            relay.artifact_bytes("", "", model, "t-1", 0, {"b64_json": "invalid."}, 5, 0)

    def test_continuation_uploads_only_new_images_and_keeps_preview_on_storage_failure(self):
        for fail_upload in (False, True):
            with self.subTest(fail_upload=fail_upload), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
                gallery = Gallery(Path(tmp) / "out")
                jobs = Jobs(gallery, Settings(Path(tmp) / "settings.json"))
                gallery.output_dir.mkdir(exist_ok=True)
                old = gallery.output_dir / "old.png"
                new = gallery.output_dir / "new.png"
                old.write_bytes(PNG)
                new.write_bytes(PNG)
                previous = {"images": [{"index": 1, "output": str(old), "batch_id": "first"}]}
                batch = dict(id="second", model="gpt-image-2", count=1, prompt="tea", size="auto", concurrency=1)
                jobs.jobs["j"] = dict(batch, id="j", name="tea", connection_id="local",
                                      connection_name="stub", progress=[], result=previous)
                # Exercise the final result even when no partial progress line was received.
                result = {"images": [{"index": 1, "output": str(new)}], "succeeded": 1}
                proc = Mock(stdout=io.StringIO(json.dumps(result)), stderr=io.StringIO(""))
                proc.wait.return_value = 0
                with patch("prompt_studio.subprocess.Popen", return_value=proc) as launch, \
                     patch.object(gallery.object_store, "put_file", side_effect=OSError("offline") if fail_upload else None) as upload:
                    jobs.run("j", dict(batch, provider_options={}, reference_images=[]),
                             dict(api_key="fixture", base_url="http://127.0.0.1", default_model=batch["model"]),
                             previous, [], batch)
                launch.assert_called_once()
                upload.assert_called_once()
                self.assertEqual(upload.call_args.args[2], new)
                job = jobs.get("j")
                self.assertFalse(job["saving"])
                self.assertEqual(job["status"], "failed" if fail_upload else "completed")
                self.assertEqual(len(job["result"]["images"]), 2)
                self.assertEqual(gallery.resolve_image(job["result"]["images"][-1]["id"]), new)
                if fail_upload:
                    self.assertTrue(job["save_failed"])
                    self.assertFalse(job["retryable"])
                    self.assertIn("下载备份", job["error"])

    def test_studio_agent_cli_history(self):
        events = []
        def emit(handler, payload, code):
            data = json.dumps(payload, ensure_ascii=False).encode()
            handler.send_response(code)
            handler.send_header("Retry-After", "0")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                events.append(("POST", self.path, self.headers.get("Authorization"), body, self.headers.get("User-Agent")))
                if "generateContent" in self.path:
                    emit(self, GEMINI_OUTPUT, 200)
                else:
                    emit(self, {"id": "async-gpt-1", "status": "queued"}, 202)

            def do_GET(self):
                events.append(("GET", self.path, self.headers.get("Authorization"), None, self.headers.get("User-Agent")))
                if len([e for e in events if e[0] == "GET"]) == 1:
                    emit(self, {"status": "in_progress"}, 200)
                else:
                    emit(self, {"status": "completed", "result": {"data": [{"b64_json": PNG_B64}] * 2}}, 200)

        with ThreadingHTTPServer(("127.0.0.1", 0), Stub) as server, tempfile.TemporaryDirectory() as tmp:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                settings = Settings(Path(tmp) / "settings.json")
                self.enterContext(patch.dict(os.environ, {"KLONG_BASE_URL": base, "KLONG_API_KEY": "local-fake"}))
                settings.data = {"active_connection_id": "environment"}
                jobs = Jobs(Gallery(Path(tmp) / "out"), settings)
                states_while_saving = []
                uploads = []
                def observe_upload(owner, rel, path, mime):
                    current = next(jobs.get(jid) for jid in jobs.jobs if jobs.get(jid)["status"] == "running")
                    self.assertTrue(current.get("saving"))
                    self.assertEqual(current["status"], "running")
                    self.assertTrue(any(i.get("url") and i["output"] == str(path)
                                        for i in current["result"]["images"]))
                    uploads.append(rel)
                jobs.gallery.object_store.put_file = observe_upload
                record_job = jobs.gallery.record_job

                def record_and_observe(job, payload, result):
                    if job["status"] == "completed":
                        states_while_saving.append(jobs.get(job["id"])["status"])
                    return record_job(job, payload, result)

                agent = object.__new__(AgentManager)
                agent.default_image_model = lambda: "seedream-5.5"
                agent.available_image_models = lambda: list(relay.MODELS)
                agent.dispatch_job = jobs.create
                with patch.object(jobs.gallery, "record_job", side_effect=record_and_observe), patch.dict(
                    os.environ, {"KLONG_STUDIO_HOME": tmp, "PYTHONDONTWRITEBYTECODE": "1"}
                ):
                    for model, size, count, proto in (("[官渠]gpt-image-2.6-flare", "1536x1024", 2, "openai"),
                                                      ("gemini-3-pro-image-preview", "auto", 1, "gemini")):
                        proposal = agent._prepare_tool_proposal("generate_image", {"model": model, "prompt": "tea", "count": count, "size": size})
                        dispatched = agent._execute_tool("generate_image", proposal, [])
                        deadline = time.monotonic() + 10
                        while jobs.has_active_jobs() and time.monotonic() < deadline:
                            time.sleep(0.05)
                        job = jobs.gallery.historical_job(dispatched["job_id"])
                        self.assertEqual(job["status"], "completed", job.get("error"))
                        self.assertEqual((job["model"], job["protocol"]), (model, proto))
                        self.assertEqual(len(job["result"]["images"]), count)
                        for image in job["result"]["images"]:
                            self.assertEqual(Path(image["output"]).read_bytes(), PNG)
                        if proto == "openai":
                            self.assertEqual(job["remote_task_id"], "async-gpt-1")
                self.assertEqual([e[:2] for e in events], [("POST", "/v1/images/generations?async=true"),
                                 ("GET", "/v1/images/generations/async-gpt-1"), ("GET", "/v1/images/generations/async-gpt-1"),
                                 ("POST", "/v1beta/models/gemini-3-pro-image-preview:generateContent")])
                self.assertEqual(states_while_saving, ["running", "running"])
                self.assertEqual(len(uploads), 3)
                self.assertEqual(len(set(uploads)), 3)
                self.assertTrue(all(event[2] == "Bearer local-fake" for event in events))
                self.assertTrue(all(event[4] == relay.seedream.USER_AGENT for event in events))
                self.assertEqual(events[0][3]["model"], "[官渠]gpt-image-2.6-flare")
                self.assertNotIn("imageConfig", events[-1][3]["generationConfig"])
            finally:
                server.shutdown()

    def test_preset_limits_and_literal_model_prefix(self):
        env = {"KLONG_PRESET_1_KEY": "local-fake", "KLONG_PRESET_1_MODELS": "[官渠]gpt-image-*"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True):
            settings = Settings(Path(tmp) / "settings.json")
            snap = settings.snapshot()["active_connection"]
            self.assertEqual(set(snap["models"]), {"[官渠]" + x for x in relay.GPT_NAMES})
            self.assertEqual(settings.resolve("preset-1", "[官渠]gpt-image-2")["id"], "preset-1")
            with self.assertRaisesRegex(ValueError, "未开放"):
                settings.resolve("preset-1", "gpt-image-2")

    def test_openai_official_sizes_quality_background_gif_and_svg(self):
        # 1) Official aspect/tier pixel sizes & custom multiples of 16
        for valid_size in ("auto", "1280x720", "2048x1152", "3840x2160", "1536x864"):
            body = relay.task_body("gpt-image-2.6-sunburst", "tea", valid_size, 1)
            self.assertEqual(body["resolution"], valid_size)
            self.assertNotIn("provider_options", body)
        for bad_size in ("1920x1080", "512x512", "4096x1024", "1K"):
            with self.assertRaises(ValueError):
                relay.task_body("gpt-image-2.6-sunburst", "tea", bad_size, 1)

        # 2) Quality options differ by model generation
        for bad_q in ("xhigh", "max"):
            with self.assertRaises(ValueError):
                relay.task_body("gpt-image-2", "tea", "1024x1024", 1, provider_options={"quality": bad_q})
        body_26 = relay.task_body(
            "[官渠]gpt-image-2.6-flare",
            "tea",
            "2048x1152",
            2,
            provider_options={"quality": "xhigh", "background": "transparent", "output_format": "webp"},
        )
        self.assertEqual(body_26["provider_options"], {
            "quality": "xhigh", "background": "transparent", "output_format": "webp",
        })
        req_json = relay.submit_request("https://gateway.example", "stub", body_26, 12)
        self.assertEqual(json.loads(req_json.data), {
            "model": "[官渠]gpt-image-2.6-flare",
            "prompt": "tea",
            "size": "2048x1152",
            "n": 2,
            "quality": "xhigh",
            "background": "transparent",
            "output_format": "webp",
        })

        # 3) Transparent background constraints & multipart passthrough
        for bad_fmt in ("jpeg", "svg"):
            with self.assertRaises(ValueError):
                relay.task_body("gpt-image-2.6-sunburst", "tea", "1024x1024", 1,
                                provider_options={"background": "transparent", "output_format": bad_fmt})
        ref = "https://images.example.org/ref.png"
        with patch.object(relay, "public_image", return_value=(PNG, "image/png")):
            req_edit = relay.submit_request("https://gateway.example", "stub", body_26 | {"reference_images": [ref]}, 12)
            msg = BytesParser(policy=policy.default).parsebytes(
                ("Content-Type: " + req_edit.get_header("Content-type") + "\r\n\r\n").encode() + req_edit.data)
            fields = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in msg.iter_parts()}
            self.assertEqual(fields["quality"], b"xhigh")
            self.assertEqual(fields["background"], b"transparent")
            self.assertEqual(fields["output_format"], b"webp")

        # 4) GIF & SVG only on 2.6, with frame bounds & svg constraints
        for fmt in ("gif", "svg"):
            with self.assertRaises(ValueError):
                relay.task_body("gpt-image-2.5-sunburst", "tea", "1024x1024", 1,
                                provider_options={"output_format": fmt})
        gif_body = relay.task_body(
            "gpt-image-2.6-sunburst", "tea", "1024x1024", 1,
            provider_options={"output_format": "gif", "frame_count": 12, "frame_duration_ms": 150, "background": "transparent"},
        )
        self.assertEqual(gif_body["provider_options"], {
            "background": "transparent", "output_format": "gif", "frame_count": 12, "frame_duration_ms": 150,
        })
        with self.assertRaises(ValueError):
            relay.task_body("gpt-image-2.6-sunburst", "tea", "1024x1024", 1,
                            provider_options={"output_format": "gif", "frame_count": 17})
        with self.assertRaises(ValueError):
            relay.task_body("gpt-image-2.6-sunburst", "tea", "1024x1024", 1,
                            provider_options={"output_format": "png", "frame_count": 8})

        svg_body = relay.task_body("gpt-image-2.6-flare", "vector cat", "auto", 1, provider_options={"output_format": "svg"})
        self.assertEqual(svg_body["provider_options"], {"output_format": "svg"})
        with self.assertRaises(ValueError):
            relay.task_body("gpt-image-2.6-flare", "vector cat", "auto", 2, provider_options={"output_format": "svg"})
        with self.assertRaises(ValueError):
            relay.task_body("gpt-image-2.6-flare", "vector cat", "auto", 1, [ref], provider_options={"output_format": "svg"})

    def test_gemini_custom_pixel_sizes_and_image_config_mapping(self):
        # Tier presets still map cleanly
        self.assertEqual(relay.gemini_image_config("auto"), {})
        self.assertEqual(relay.gemini_image_config("2k"), {"imageSize": "2K"})
        # Exact base preset pixel size maps directly to ratio + tier
        self.assertEqual(relay.gemini_image_config("1376x768"), {"aspectRatio": "16:9", "imageSize": "1K"})
        # Arbitrary custom pixel sizes map cleanly to nearest aspectRatio and tier
        self.assertEqual(relay.gemini_image_config("1920x1080"), {"aspectRatio": "16:9", "imageSize": "2K"})
        self.assertEqual(relay.gemini_image_config("3840x2160"), {"aspectRatio": "16:9", "imageSize": "4K"})

        req = relay.submit_request(
            "https://gateway.example",
            "stub",
            relay.task_body("gemini-nano-banana-2.1", "茶室", "1920x1080", 1),
            12,
        )
        payload = json.loads(req.data)
        self.assertEqual(payload["generationConfig"]["imageConfig"], {"aspectRatio": "16:9", "imageSize": "2K"})

        req_nb3 = relay.submit_request(
            "https://gateway.example",
            "stub",
            relay.task_body("gemini-nano-banana-3", "茶室", "1920x1080", 1),
            12,
        )
        self.assertTrue(req_nb3.full_url.endswith("/v1beta/models/gemini-nano-banana-3:generateContent"))
        payload_nb3 = json.loads(req_nb3.data)
        self.assertEqual(payload_nb3["generationConfig"]["imageConfig"], {"aspectRatio": "16:9", "imageSize": "2K"})

        # 8K is supported exclusively on gemini-nano-banana-3
        self.assertEqual(relay.gemini_image_config("8K", "gemini-nano-banana-3"), {"imageSize": "8K"})
        self.assertEqual(relay.gemini_image_config("11008x6144", "gemini-nano-banana-3"), {"aspectRatio": "16:9", "imageSize": "8K"})
        self.assertEqual(relay.gemini_image_config("7680x4320", "gemini-nano-banana-3"), {"aspectRatio": "16:9", "imageSize": "8K"})
        req_nb3_8k = relay.submit_request(
            "https://gateway.example",
            "stub",
            relay.task_body("gemini-nano-banana-3", "茶室", "11008x6144", 1),
            12,
        )
        self.assertEqual(
            json.loads(req_nb3_8k.data)["generationConfig"]["imageConfig"],
            {"aspectRatio": "16:9", "imageSize": "8K"},
        )
        self.assertEqual(relay.gemini_image_config("7680x4320", "gemini-3-pro-image-preview"), {"aspectRatio": "16:9", "imageSize": "4K"})
        for non_8k_model in ("gemini-3-pro-image-preview", "gemini-nano-banana-2.1"):
            for forbidden_8k in ("8K", "8k", "11008x6144"):
                with self.assertRaises(ValueError):
                    relay.task_body(non_8k_model, "tea", forbidden_8k, 1)

        for bad_size in ("32x32", "1000x100", "9000x9000", "invalid"):
            with self.assertRaises(ValueError):
                relay.task_body("gemini-3-pro-image-preview", "tea", bad_size, 1)
