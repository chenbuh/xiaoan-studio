"""Offline checks for the xiaoan-seedream task contract."""
import unittest
from unittest.mock import patch

import seedream
from image_relay import MODELS


class SeedreamTests(unittest.TestCase):
    def test_lite_default_and_custom_resolution(self):
        self.assertEqual(seedream.task_body("seedream-5.0-lite", "tea")["resolution"], "2K")
        self.assertEqual(seedream.task_body("seedream-5.5", "tea", "1920x1080")["resolution"], "1920x1080")
        for size in ("4K", "400x400", "10000x200"):
            with self.assertRaises(ValueError):
                seedream.task_body("seedream-5.5", "tea", size)

    def test_layers_and_references(self):
        refs = ["https://example.org/reference.jpg"]
        opts = {"layer": True, "layer_max_count": 3}
        body = seedream.task_body("seedream-5.5", "", "1.5K", 1, refs, opts)
        self.assertEqual(body["provider_options"], opts)
        for m, s, n, r, o in [
            ("gpt-image-2-exact", "1K", 1, [], {}),
            ("seedream-5.5", "1K", 17, [], {}),
            ("seedream-5.5", "1K", 2, refs, opts),
            ("seedream-5.0-lite", "2K", 1, refs, opts),
            ("seedream-5.0-pro", "1K", 1, refs, opts),
            ("seedream-5.5", "1254x1254", 1, refs, opts),
            ("seedream-5.5", "1K", 1, ["data:image/png;base64,xx"], {}),
            ("seedream-5.5", "1K", 1, ["http://127.0.0.1/x.png"], {}),
            ("seedream-5.5", "1K", 1, refs * 15, {}),
        ]:
            with self.subTest(model=m, size=s), self.assertRaises(ValueError):
                seedream.task_body(m, "tea", s, n, r, o)

    def test_async_downloads(self):
        images = [{"url": "/v1/tasks/t-1/artifacts/image-0/content?sig=x"},
                  {"url": "https://cdn.example.org/asset.png?signature=z"}]
        states = [{"task_id": "t-1", "status": "queued"}, {"status": "in_progress"},
                  {"status": "completed", "images": images}]
        with patch.object(seedream, "request_json", side_effect=states) as request, patch.object(seedream.time, "sleep"):
            task_id, results = seedream.run_task("https://app.example.org", "test-key", {"n": 2}, 40, 0, lambda _:None)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(request.call_args_list[0].args[0], "https://app.example.org/xiaoan-seedream/v1/images/tasks")
        self.assertEqual(request.call_args_list[0].args[2], {"n": 2})
        self.assertEqual(request.call_args_list[1].args[2], None)
        self.assertEqual(task_id, "t-1")
        self.assertEqual(results, images)
        for i, image in enumerate(results):
            req = seedream.artifact_request("https://app.example.org", "test-key", task_id, i, image["url"])
            self.assertEqual(req.get_header("Authorization"), "Bearer test-key" if i == 0 else None)
            self.assertEqual(req.get_header("User-agent"), seedream.USER_AGENT)
            self.assertTrue(req.full_url.endswith(image["url"]))
        for bad in ("//third.example/x", "/v1/tasks/other/artifacts/image-0/content", "http://third.example/x"):
            with self.assertRaises(ValueError):
                seedream.artifact_request("https://app.example.org", "test-key", task_id, 0, bad)

    def test_failure_does_not_resubmit(self):
        with patch.object(seedream,"request_json", side_effect=[{"id":"t-1"},{"status":"failed","error":{"message":"render failed"}}]) as request:
            with self.assertRaisesRegex(RuntimeError,"render failed"):
                seedream.run_task("https://app.example.org","test-key", {"n":1}, 30, 0, lambda _:None)
        self.assertEqual(request.call_count,2)


class StudioIntegrationTests(unittest.TestCase):
    def test_job_saves_every_layer_and_history(self):
        import base64
        import json
        import os
        import tempfile
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from pathlib import Path
        from prompt_studio import Gallery, Jobs, Settings

        events = []
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aXXsAAAAASUVORK5CYII=")
        endpoint = seedream.TASK_PATH
        task = "stub-1"
        urls = [f"/v1/tasks/{task}/artifacts/image-{i}/content?sig=demo" for i in range(2)]
        images = [
            {"url": urls[0], "size": "1024x1024", "layer": {"z_index": 0}},
            {"url": urls[1], "size": "640x480", "layer": {"z_index": 1, "bounding_box": {"absolute": [5, 6, 645, 486]}}},
        ]

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, payload):
                is_image = isinstance(payload, bytes)
                data = payload if is_image else json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "image/png" if is_image else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                events.append(("POST", self.path, self.headers.get("Authorization"), body, self.headers.get("User-Agent")))
                self.send({"id": task, "status": "queued"})

            def do_GET(self):
                events.append(("GET", self.path, self.headers.get("Authorization"), None, self.headers.get("User-Agent")))
                if self.path == endpoint + "/" + task:
                    self.send({"status": "completed", "images": images})
                elif self.path in urls:
                    self.send(png)
                else:
                    self.send_error(404)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                base = f"http://127.0.0.1:{server.server_port}"
                settings = Settings(root / "settings.json")
                self.enterContext(patch.dict(os.environ, {"KLONG_BASE_URL": base, "KLONG_API_KEY": "fake-local-key",
                                                          "KLONG_DEFAULT_MODEL": "gpt-image-2-exact"}))
                settings.data = {"active_connection_id": "environment", "environment_models": ["gpt-image-2-exact", "seedream-5.5"],
                                 "environment_chat_models": ["gpt-4.1"], "environment_all_models": ["gpt-image-2-exact", "gpt-4.1", "seedream-5.5"]}
                snap = settings.snapshot()["active_connection"]
                self.assertEqual(snap["default_model"], "seedream-5.5")
                self.assertEqual(snap["models"], ["seedream-5.5"])
                self.assertEqual(snap["chat_models"], ["gpt-4.1"])
                self.assertNotIn("gpt-image-2-exact", snap["all_models"])
                gallery = Gallery(root / "out")
                manager = Jobs(gallery, settings)
                refs = ["https://example.org/image.jpg"]
                opts = {"layer": True, "layer_max_count": 4}
                with patch.dict(os.environ, {"PYTHONDONTWRITEBYTECODE": "1", "KLONG_STUDIO_HOME": temp}):
                    job = manager.create({"model": "seedream-5.5", "size": "auto", "provider_options": opts,
                                          "reference_images": refs, "connection_id": "environment"})
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if not manager.has_active_jobs() and gallery.historical_job(job["id"]) is not None:
                            break
                        time.sleep(0.05)
                    current = manager.get(job["id"])
                    self.assertEqual(current["status"], "completed", current["error"])
                self.assertEqual([(e[0], e[1]) for e in events], [("POST", endpoint), ("GET", endpoint + "/" + task)] + [("GET", url) for url in urls])
                self.assertTrue(all(e[2] == "Bearer fake-local-key" for e in events))
                self.assertTrue(all(e[4] == seedream.USER_AGENT for e in events))
                self.assertEqual(events[0][3], {"model": "seedream-5.5", "resolution": "auto", "n": 1,
                                               "reference_images": refs, "provider_options": opts})
                historical = gallery.historical_job(job["id"])
                self.assertEqual(historical["remote_task_id"], task)
                self.assertEqual(historical["reference_images"], refs)
                self.assertEqual(historical["provider_options"], opts)
                self.assertEqual(len(historical["result"]["images"]), 2)
                for record in (current, historical):
                    self.assertEqual(
                        [(item.get("size"), item.get("layer")) for item in record["result"]["images"]],
                        [(item["size"], item["layer"]) for item in images],
                    )
                self.assertEqual(len({p["output"] for p in current["result"]["images"]}), 2)
                for image in current["result"]["images"]:
                    self.assertEqual(Path(image["output"]).read_bytes(), png)
                with self.assertRaisesRegex(ValueError, "不支持"):
                    manager.create({"model": "gpt-image-2-exact", "prompt": "tea"})
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_allowlist_preserves_video_and_chat(self):
        from pricing_catalog import classify_models_for_connection, _normalize_pricing_response
        from connection_store import DEFAULT_BASE_URL, saved_base_url
        self.assertEqual(DEFAULT_BASE_URL, "https://app.22codex.xyz")
        self.assertNotEqual(saved_base_url({"api_key_dpapi":"legacy"}), DEFAULT_BASE_URL)
        rows = [{"model_name": m, "supported_endpoint_types": ["image-generation"]}
                for m in [*MODELS, "gpt-image-2-exact", "seedream-other"]]
        catalog = _normalize_pricing_response(DEFAULT_BASE_URL, {"data": rows})
        self.assertEqual({m for m, info in catalog["models"].items() if info["kind"] == "image"}, set(MODELS))
        with patch("pricing_catalog.sync_pricing_catalog", return_value=catalog):
            listed = classify_models_for_connection([*(r["model_name"] for r in rows), "seedance2.5", "gpt-4.1"])
        self.assertEqual(listed["image_models"], list(MODELS))
        self.assertEqual(listed["chat_models"], ["gpt-4.1"])
        self.assertEqual(listed["video_models"], ["seedance2.5"])

    def test_ssl_context_and_resilient_https_handshake_retry(self):
        import http.client
        import ssl
        from urllib.request import Request

        ctx = seedream._ssl_context()
        ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if ignore_eof:
            self.assertTrue(ctx.options & ignore_eof)

        conn = seedream._ResilientHTTPSConnection("example.com", 443, context=ctx)
        attempts = []

        def flaky_connect(self_conn):
            attempts.append(1)
            if len(attempts) == 1:
                raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
            if len(attempts) == 2:
                raise ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接")
            return None

        with patch.object(http.client.HTTPSConnection, "connect", flaky_connect), patch.object(seedream.time, "sleep") as sleep_mock:
            conn.connect()
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleep_mock.call_count, 2)

        cert_conn = seedream._ResilientHTTPSConnection("example.com", 443, context=ctx)
        cert_attempts = []

        def bad_cert_connect(self_conn):
            cert_attempts.append(1)
            raise ssl.SSLCertVerificationError(1, "certificate verify failed")

        with patch.object(http.client.HTTPSConnection, "connect", bad_cert_connect), patch.object(seedream.time, "sleep") as sleep_mock:
            with self.assertRaises(ssl.SSLCertVerificationError):
                cert_conn.connect()
        self.assertEqual(len(cert_attempts), 1)
        sleep_mock.assert_not_called()

        captured = {}

        class DummyResponse:
            status = 200
            headers = type("H", (), {"get": lambda self, k: None, "get_content_type": lambda self: "application/json"})()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, n): return b"{}"

        class DummyOpener:
            def open(self, req, timeout=None):
                captured["ua"] = req.get_header("User-agent")
                captured["conn"] = req.get_header("Connection")
                return DummyResponse()

        with patch.object(seedream, "build_opener", return_value=DummyOpener()):
            seedream._read(Request("https://example.com/v1/test"), 10, 1024)
        self.assertEqual(captured["ua"], seedream.USER_AGENT)
        self.assertEqual(captured["conn"], "close")

if __name__ == "__main__":
    unittest.main()
