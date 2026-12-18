"""Offline HappyWan protocol, routing and recovery checks."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import happywan
from agent_bridge import AgentManager
from connection_store import DEFAULT_BASE_URL
from pricing_catalog import _normalize_pricing_response, load_cached_catalog
from prompt_studio import Gallery, Jobs, Settings

IMAGE = "https://media.example.org/tea.png"
VIDEO = "https://media.example.org/tea.mp4"
AUDIO = "https://media.example.org/tea.wav"
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 12
USAGE = {"output_video_duration": 45, "input_video_duration": 5, "billing_seconds": 50}


class HappyWanTests(unittest.TestCase):
    def test_defaults_inputs_and_bounds(self):
        build = lambda **kw: happywan.body(dict(prompt="tea", **kw))
        self.assertEqual(build(), {"model": "happywan", "prompt": "tea", "resolution": "720p", "ratio": "16:9",
                                   "duration": 5, "omni_reference_task_type": "auto"})
        for mode in ("reference", "edit", "extend"):
            self.assertEqual(build(task_mode=mode, seconds=45, reference_images=[IMAGE] * 50,
                                   reference_videos=[VIDEO] * 10, reference_audios=[AUDIO] * 10)["ratio"], "adaptive")
        self.assertEqual(build(first_frame=IMAGE, last_frame=IMAGE, aspect_ratio="3:4")["last_frame"], IMAGE)
        self.assertEqual(len(happywan.body({"prompt": "茶" * 20_000})["prompt"]), 20_000)
        with self.assertRaises(ValueError):
            happywan.body({"prompt": "茶" * 20_001})
        for fields in ({"seconds": 3}, {"seconds": 46}, {"seconds": True}, {"seconds": 4.5},
                       {"resolution": "4k"}, {"aspect_ratio": "adaptive"}, {"reference_audios": [AUDIO]},
                       {"reference_images": [IMAGE] * 51}, {"reference_videos": [VIDEO] * 11},
                       {"reference_audios": [AUDIO] * 11}, {"task_mode": "edit"}, {"task_mode": "extend"},
                       {"task_mode": "reference"}, {"last_frame": IMAGE}, {"first_frame": IMAGE, "reference_images": [IMAGE]},
                       {"first_frame": IMAGE, "reference_videos": [VIDEO]}, {"first_frame": "file:///private"},
                       {"reference_videos": ["data:video/mp4;base64,aaa"]}, {"watermark": 1}, {"seed": True}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                build(**fields)

    def test_poll_timing_failed_submit_download_safety(self):
        body = happywan.body({"prompt": "tea"})
        remote = "task_one"
        states = [{"id": remote, "status": "queued"}, {"id": remote, "status": "in_progress"},
                  {"id": remote, "status": "failed", "error": {"message": "render failed"}}]
        with patch.object(happywan, "request_json", side_effect=states) as api, patch.object(happywan.time, "sleep") as wait:
            with self.assertRaisesRegex(RuntimeError, "render failed"):
                happywan.run("https://example.org", "fake", body, "", 180, 1, lambda *args: None)
            self.assertEqual([c.args[2] for c in api.call_args_list], [body, None, None])
            self.assertEqual([c.args for c in wait.call_args_list], [(5,), (5,)])
        with patch.object(happywan, "request_json", side_effect=happywan.TransientError("503")) as api:
            with self.assertRaisesRegex(RuntimeError, "503"):
                happywan.run("https://example.org", "fake", body, "", 180, 8, lambda *args: None)
            api.assert_called_once()
        for link in ("//evil.example/abc", "/v1/videos/different/content", "https://example.org/other", "/v1/videos/task_one/content#x"):
            with self.subTest(url=link), self.assertRaises(ValueError):
                happywan.download("https://example.org", "fake", remote, link, 10, 100)
        with patch.object(happywan, "public_image", return_value=(MP4, "video/mp4")) as public:
            self.assertEqual(happywan.download("https://example.org", "fake", remote, VIDEO, 10, 100)[0], MP4)
            public.assert_called_once_with(VIDEO, 10, 100, accept="video/*")

    def test_catalog_and_presets(self):
        info = _normalize_pricing_response(DEFAULT_BASE_URL, {"data": []})["models"]["happywan"]
        self.assertEqual(info["kind"], "video")
        self.assertEqual(info["video_spec"]["max_seconds"], 45)
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "pricing.json"
            cache.write_text(json.dumps({"sites": {DEFAULT_BASE_URL: {"models": {"happywan": {"kind": "chat"}},
                                                                       "group_ratios": {}}}}))
            with patch("pricing_catalog.PRICING_CACHE_PATH", cache):
                self.assertEqual(load_cached_catalog()["models"]["happywan"]["video_spec"]["max_reference_images"], 50)
            settings = Settings(Path(tmp) / "settings.json")
            settings.data = {"connections": [{"id": "a", "base_url": DEFAULT_BASE_URL, "video_models": ["seedance2.5"],
                                              "chat_models": ["happywan", "gpt-4.1"]}], "active_connection_id": "a"}
            env = {"KLONG_PRESET_1_KEY": "x", "KLONG_PRESET_1_MODELS": "happywan",
                   "KLONG_PRESET_2_KEY": "y", "KLONG_PRESET_2_MODELS": "seedream-*"}
            with patch.dict(os.environ, env, clear=True):
                conns = {c["id"]: c for c in settings.snapshot()["connections"]}
                self.assertEqual(conns["a"]["video_models"], ["seedance2.5", "happywan", "sdj-2.0", "sdj-2.0-fast", "sdj-2.0-mini", "sdj-2.5", "sdj-2.5-flash", "sdj-2.6-flash", "sdj-2.6", "kling-4.5-preview", "gemini-omni-1.2-flash", "MiniMax-H3"])
                self.assertNotIn("happywan", conns["a"]["chat_models"])
                self.assertEqual(conns["preset-1"]["video_models"], ["happywan"])
                self.assertEqual(conns["preset-2"]["video_models"], [])

    def test_agent_job_cli_download_resume_and_atomic_history(self):
        events = []
        path = "/v1/videos/task_123/content?signature=stub"
        completed = {"id": "task_123", "status": "completed", "video_url": path, "usage": USAGE}

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, data):
                data = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                events.append(("POST", self.path, self.headers.get("Authorization"), body, self.headers.get("User-Agent")))
                self.reply(200, {"id": "task_123", "status": "queued"})

            def do_GET(self):
                events.append(("GET", self.path, self.headers.get("Authorization"), None, self.headers.get("User-Agent")))
                if self.path == "/v1/videos/task_123":
                    self.reply(200, completed)
                elif self.path == path and len([e for e in events if e[1] == path]) > 1:
                    self.reply(200, MP4)
                else:
                    self.reply(503, {"error": "download unavailable"})

        def wait_until_done(jobs):
            deadline = time.monotonic() + 15
            while jobs.has_active_jobs() and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertFalse(jobs.has_active_jobs())

        with ThreadingHTTPServer(("127.0.0.1", 0), Stub) as server, tempfile.TemporaryDirectory() as tmp:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                settings = Settings(Path(tmp) / "settings.json")
                self.enterContext(patch.dict(os.environ, {"KLONG_BASE_URL": base, "KLONG_API_KEY": "video-fake"}))
                settings.data = {"active_connection_id": "environment"}
                gallery = Gallery(Path(tmp) / "out")
                jobs = Jobs(gallery, settings)
                agent = object.__new__(AgentManager)
                agent.default_video_model = lambda: "happywan"
                agent.available_video_models = lambda: ["happywan"]
                agent.dispatch_job = jobs.create
                args = agent._prepare_tool_proposal("generate_video", {
                    "model": "happywan", "prompt": "green tea", "seconds": 45, "watermark": False, "generate_audio": True,
                    "reference_images": [IMAGE], "reference_videos": [VIDEO], "reference_audios": [AUDIO],
                    "seed": -7, "task_mode": "edit"})
                out = agent._execute_tool("generate_video", args, [])
                job_id = out["job_id"]
                wait_until_done(jobs)
                history = gallery.historical_job(job_id)
                self.assertEqual((history["status"], history["remote_status"], history["remote_task_id"]),
                                 ("failed", "completed", "task_123"))
                self.assertEqual(history["usage"], USAGE)
                self.assertEqual((history["reference_images"], history["reference_videos"], history["reference_audios"]),
                                 ([IMAGE], [VIDEO], [AUDIO]))
                self.assertEqual((history["task_mode"], history["aspect_ratio"], history["watermark"], history["seed"]),
                                 ("edit", "adaptive", False, -7))
                # Resume from disk after a restarted studio. Observe visibility while metadata write is in flight.
                jobs = Jobs(gallery, settings)
                writing, release = threading.Event(), threading.Event()
                write = gallery.record_job
                def pause_terminal(job, payload, result):
                    if job["status"] == "completed":
                        writing.set()
                        release.wait(5)
                    return write(job, payload, result)
                with patch.object(gallery, "record_job", side_effect=pause_terminal):
                    resumed = jobs.create({"model": "happywan", "resume_job_id": job_id, "resume_task_id": "task_123"})
                    self.assertEqual(resumed["id"], job_id)
                    self.assertTrue(writing.wait(5))
                    self.assertEqual(jobs.get(job_id)["status"], "running")
                    release.set()
                    wait_until_done(jobs)
                job, historical = jobs.get(job_id), gallery.historical_job(job_id)
                for item in (job, historical):
                    self.assertEqual((item["status"], item["usage"], item["result"]["usage"]), ("completed", USAGE, USAGE))
                    self.assertEqual(Path(item["result"]["videos"][0]["output"]).read_bytes(), MP4)
                    self.assertTrue(item["result"]["videos"][0]["url"].startswith("/api/gallery/image?id="))
                self.assertEqual([e[:2] for e in events], [("POST", "/v1/videos"), ("GET", "/v1/videos/task_123"), ("GET", path),
                                                           ("GET", "/v1/videos/task_123"), ("GET", path)])
                self.assertTrue(all(e[2] == "Bearer video-fake" for e in events))
                self.assertTrue(all(e[4] == happywan.USER_AGENT for e in events))
                self.assertEqual(events[0][3], {"model": "happywan", "prompt": "green tea", "duration": 45,
                    "resolution": "720p", "ratio": "adaptive", "omni_reference_task_type": "edit",
                    "reference_images": [IMAGE], "reference_videos": [VIDEO], "reference_audios": [AUDIO],
                    "seed": -7, "watermark": False, "generate_audio": True})
            finally:
                server.shutdown()
