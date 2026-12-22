"""Unit & mock-upstream tests for xiaoan_tts (seed-tts-3.0 / seed-audio-1.5)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import xiaoan_tts


class TestXiaoAnTtsSpec(unittest.TestCase):
    def test_50_voices_with_unique_string_ids(self) -> None:
        self.assertEqual(len(xiaoan_tts.TTS_30_VOICES), 50)
        ids = [vid for _, vid in xiaoan_tts.TTS_30_VOICES]
        self.assertTrue(all(isinstance(vid, str) and vid.isdigit() for vid in ids))
        self.assertEqual(len(set(ids)), 50)

        catalog = xiaoan_tts.public_catalog()
        self.assertEqual(len(catalog["tts_30_voices"]), 50)
        self.assertEqual(len(catalog["audio_15_voices"]), 6)
        # Duplicate name "天津小哥" must be marked duplicate=True with distinct IDs
        tj = [v for v in catalog["tts_30_voices"] if v["name"] == "天津小哥"]
        self.assertEqual(len(tj), 2)
        self.assertTrue(all(v["duplicate"] for v in tj))
        self.assertNotEqual(tj[0]["voice_id"], tj[1]["voice_id"])

    def test_seed_tts_30_omits_forbidden_fields(self) -> None:
        payload = xiaoan_tts.build_payload(
            model="seed-tts-3.0",
            prompt="你好，世界！🎉",
            voice_id="7382879228393427493",
            scenario="text-reading",
            image_urls=["https://example.com/a.png"],
            audio_urls=["https://example.com/a.mp3"],
            video_urls=["https://example.com/a.mp4"],
        )
        self.assertEqual(set(payload.keys()), {"model", "voice_id", "prompt"})
        for forbidden in xiaoan_tts.FORBIDDEN_TTS_30_FIELDS:
            self.assertNotIn(forbidden, payload)
        self.assertIsInstance(payload["voice_id"], str)

    def test_seed_tts_30_code_point_limit_and_billing(self) -> None:
        # Supplementary plane emoji counts as 1 Unicode code point
        prompt_exact = "🎉" * 10_000
        self.assertEqual(xiaoan_tts.count_code_points(prompt_exact), 10_000)
        self.assertEqual(xiaoan_tts.estimate_tts_30_units(prompt_exact), 10)
        payload = xiaoan_tts.build_payload(
            model="seed-tts-3.0",
            prompt=prompt_exact,
            voice_id="7382879228393427493",
        )
        self.assertEqual(len(payload["prompt"]), 10_000)

        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(
                model="seed-tts-3.0",
                prompt="🎉" * 10_001,
                voice_id="7382879228393427493",
            )
        self.assertEqual(xiaoan_tts.estimate_tts_30_units("你好"), 1)
        self.assertEqual(xiaoan_tts.estimate_tts_30_units("a" * 1001), 2)

    def test_seed_audio_15_validation(self) -> None:
        # Missing scenario rejected
        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(model="seed-audio-1.5", prompt="hi", voice_id="7382879228393427493")

        # text-reading requires voice_id and <= 300 chars
        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(model="seed-audio-1.5", scenario="text-reading", prompt="hi")
        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(
                model="seed-audio-1.5",
                scenario="text-reading",
                voice_id="7382879228393427493",
                prompt="中" * 301,
            )
        p_read = xiaoan_tts.build_payload(
            model="seed-audio-1.5",
            scenario="text-reading",
            voice_id="7382879228393427493",
            prompt="测试朗读",
            image_urls=["https://example.com/ignored.png"],
        )
        self.assertEqual(set(p_read.keys()), {"model", "scenario", "voice_id", "prompt"})

        # omni-dubbing allows optional voice_id and enforces media limits
        p_dub = xiaoan_tts.build_payload(
            model="seed-audio-1.5",
            scenario="omni-dubbing",
            prompt="海边配音",
            image_urls=["https://example.com/i.png"],
            audio_urls=[f"https://example.com/a{i}.mp3" for i in range(6)],
            video_urls=["https://example.com/v.mp4"],
        )
        self.assertNotIn("voice_id", p_dub)
        self.assertEqual(len(p_dub["image_urls"]), 1)
        self.assertEqual(len(p_dub["audio_urls"]), 6)
        self.assertEqual(len(p_dub["video_urls"]), 1)

        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(
                model="seed-audio-1.5",
                scenario="omni-dubbing",
                prompt="超限",
                image_urls=["https://example.com/1.png", "https://example.com/2.png"],
            )
        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(
                model="seed-audio-1.5",
                scenario="omni-dubbing",
                prompt="超限",
                audio_urls=[f"https://example.com/a{i}.mp3" for i in range(7)],
            )
        with self.assertRaises(ValueError):
            xiaoan_tts.build_payload(
                model="seed-audio-1.5",
                scenario="omni-dubbing",
                prompt="内网拒绝",
                video_urls=["http://127.0.0.1/private.mp4"],
            )


class TestXiaoAnTtsHttpFlow(unittest.TestCase):
    def setUp(self) -> None:
        self.seen_auth_headers: dict[str, str | None] = {}
        self.polls = 0
        self.audio_mode = "relative"
        test = self

        class MockHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                if self.path == "/v1/audio/generations":
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length) or b"{}")
                    test.seen_auth_headers["create"] = self.headers.get("Authorization")
                    assert body.get("model") == "seed-tts-3.0"
                    for f in xiaoan_tts.FORBIDDEN_TTS_30_FIELDS:
                        assert f not in body
                    raw = json.dumps({"code": 200, "data": [{"status": "submitted", "task_id": "task_123"}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_error(404)

            def do_GET(self) -> None:
                if self.path == "/v1/audio/tasks/task_123":
                    test.seen_auth_headers["poll"] = self.headers.get("Authorization")
                    test.polls += 1
                    if test.polls < 2:
                        data = {"code": 200, "data": {"status": "processing"}}
                    else:
                        dl_url = (
                            "/v1/audio/tasks/task_123/content"
                            if test.audio_mode == "relative"
                            else f"http://127.0.0.1:{test.port}/signed/file.mp3?X-Amz-Signature=abc%2B1"
                        )
                        data = {
                            "code": 200,
                            "data": {
                                "status": "completed",
                                "result": {"audios": [{"url": dl_url, "duration": 4.2}]},
                                "usage": {"prompt_characters": 6, "billable_thousand_characters": 1},
                            },
                        }
                    raw = json.dumps(data).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path == "/v1/audio/tasks/task_123/content":
                    test.seen_auth_headers["download_relative"] = self.headers.get("Authorization")
                    raw = b"ID3-relative-audio"
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path.startswith("/signed/file.mp3"):
                    test.seen_auth_headers["download_signed"] = self.headers.get("Authorization")
                    test.seen_auth_headers["signed_path"] = self.path
                    raw = b"ID3-signed-audio"
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_error(404)

        self.server = HTTPServer(("127.0.0.1", 0), MockHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_signed_url_download_omits_authorization_header(self) -> None:
        signed = f"http://127.0.0.1:{self.port}/signed/file.mp3?X-Amz-Signature=abc%2B1"
        data, ext, mime = xiaoan_tts.download_audio(
            f"http://127.0.0.1:{self.port}",
            "sk-secret-key",
            signed,
            "task_123",
        )
        self.assertEqual(data, b"ID3-signed-audio")
        self.assertEqual(ext, ".mp3")
        self.assertEqual(mime, "audio/mpeg")
        self.assertIsNone(self.seen_auth_headers.get("download_signed"))
        self.assertEqual(self.seen_auth_headers.get("signed_path"), "/signed/file.mp3?X-Amz-Signature=abc%2B1")

    def test_relative_download_sends_authorization_header(self) -> None:
        data, ext, _ = xiaoan_tts.download_audio(
            f"http://127.0.0.1:{self.port}",
            "sk-secret-key",
            "/v1/audio/tasks/task_123/content",
            "task_123",
        )
        self.assertEqual(data, b"ID3-relative-audio")
        self.assertEqual(ext, ".mp3")
        self.assertEqual(self.seen_auth_headers.get("download_relative"), "Bearer sk-secret-key")

    def test_audio_job_store_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = xiaoan_tts.AudioJobStore(Path(tmp) / "audio", poll_interval=0.05)
            payload = xiaoan_tts.build_payload(
                model="seed-tts-3.0",
                prompt="你好，小安！",
                voice_id="7382879228393427493",
            )
            job = store.start_job(
                base_url=f"http://127.0.0.1:{self.port}",
                api_key="sk-secret-key",
                payload=payload,
                retention_days=2,
            )
            self.assertEqual(job["status"], "pending")
            self.assertTrue(job.get("expires_at"))

            deadline = time.monotonic() + 5.0
            final = job
            while time.monotonic() < deadline:
                items = store.list_jobs(retention_days=2)
                final = items[0]
                if final["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.05)
            self.assertEqual(final["status"], "completed")
            self.assertEqual(final["duration"], 4.2)
            audio_path = store.resolve_audio_file(final["id"])
            self.assertEqual(audio_path.read_bytes(), b"ID3-relative-audio")
            # Ensure API key is never written to jobs.json
            raw_json = (Path(tmp) / "audio" / "jobs.json").read_text(encoding="utf-8")
            self.assertNotIn("sk-secret-key", raw_json)
            self.assertTrue(store.delete_job(final["id"]))
            self.assertFalse(audio_path.exists())


if __name__ == "__main__":
    unittest.main()
