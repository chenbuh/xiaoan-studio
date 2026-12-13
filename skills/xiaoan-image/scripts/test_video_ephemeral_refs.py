"""Unit & integration tests for hidden temporary public URLs for video reference media."""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = Path(__file__).resolve().parent
DEPLOY_DIR = ROOT_DIR / "deploy"
for p in (SCRIPTS_DIR, DEPLOY_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ephemeral_refs
import prompt_studio
import seedream_ref_relay

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc```\x00\x00\x00\x04\x00\x01\xf6\x178U"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"ABCD" * 16
MP3_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 8


def _data_url(mime: str, raw: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


class EphemeralVideoMediaUnitTests(unittest.TestCase):
    def test_detect_and_decode_image_video_audio_and_reject_bad(self) -> None:
        self.assertEqual(ephemeral_refs.detect_media_mime(PNG_BYTES, "image"), ("image/png", ".png"))
        self.assertEqual(ephemeral_refs.detect_media_mime(MP4_BYTES, "video"), ("video/mp4", ".mp4"))
        self.assertEqual(ephemeral_refs.detect_media_mime(MP3_BYTES, "audio"), ("audio/mpeg", ".mp3"))

        decoded_vid, vmime, vext = ephemeral_refs.decode_data_url_media(_data_url("video/mp4", MP4_BYTES), "video")
        self.assertEqual(decoded_vid, MP4_BYTES)
        self.assertEqual(vmime, "video/mp4")
        self.assertEqual(vext, ".mp4")

        with self.assertRaises(ValueError):
            ephemeral_refs.decode_data_url_media(_data_url("image/png", PNG_BYTES), "video")
        with self.assertRaises(ValueError):
            ephemeral_refs.decode_data_url_media(_data_url("video/mp4", b"not-a-video"), "video")

    def test_parse_byte_range_and_store_expiry(self) -> None:
        self.assertEqual(ephemeral_refs.parse_byte_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(ephemeral_refs.parse_byte_range("bytes=80-", 100), (80, 99))
        self.assertEqual(ephemeral_refs.parse_byte_range("bytes=-10", 100), (90, 99))
        self.assertEqual(ephemeral_refs.parse_byte_range("bytes=50-500", 100), (50, 99))
        self.assertIsNone(ephemeral_refs.parse_byte_range("bytes=100-120", 100))
        self.assertIsNone(ephemeral_refs.parse_byte_range("bytes=0-1,2-3", 100))

        store = ephemeral_refs.EphemeralRefStore()
        tok, rel = store.register_media(MP4_BYTES, "video/mp4", category="video", owner_job="job1")
        self.assertTrue(rel.startswith("/api/public-ref/") and rel.endswith(".mp4"))
        fetched = store.fetch(tok, consume=False)
        self.assertEqual(fetched, (MP4_BYTES, "video/mp4"))
        self.assertEqual(store.revoke_job("job1"), 1)
        self.assertIsNone(store.fetch(tok, consume=False))


class VideoRelayServerTests(unittest.TestCase):
    def test_multipart_video_relay_hidden_urls_range_and_revoke(self) -> None:
        captured: list[dict] = []

        class StubUpstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured.append(body)
                out = json.dumps({"id": "vid_h3_relay_1", "status": "queued"}).encode("utf-8")
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), StubUpstream)
        relay = seedream_ref_relay.RelayServer(("127.0.0.1", 0))
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        up_port = upstream.server_address[1]
        rl_port = relay.server_address[1]
        try:
            boundary = "----TestVideoRelayBoundary"
            payload_json = json.dumps({
                "model": "MiniMax-H3",
                "prompt": "人物跳舞",
                "duration": 5,
                "resolution": "720p",
                "ratio": "16:9",
                "reference_images": ["__upload__:file_0"],
                "reference_videos": ["__upload__:file_1"],
            })
            body = (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="payload"\r\n'
                f"Content-Type: application/json\r\n\r\n{payload_json}\r\n"
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file_0"; filename="a.png"\r\n'
                f"Content-Type: image/png\r\n\r\n"
            ).encode("utf-8") + PNG_BYTES + (
                f"\r\n--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file_1"; filename="b.mp4"\r\n'
                f"Content-Type: video/mp4\r\n\r\n"
            ).encode("utf-8") + MP4_BYTES + f"\r\n--{boundary}--\r\n".encode("utf-8")

            with patch.dict(os.environ, {"KLONG_PUBLIC_BASE_URL": f"https://studio.example.com:{rl_port}"}):
                with patch("seedream_ref_relay._resolve_upstream_target", return_value=(f"http://127.0.0.1:{up_port}", {})):
                    req = Request(
                        f"http://127.0.0.1:{rl_port}/api/video-relay/submit",
                        data=body,
                        method="POST",
                        headers={
                            "Content-Type": f"multipart/form-data; boundary={boundary}",
                            "Authorization": "Bearer sk-test",
                        },
                    )
                    with urlopen(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 202)
                        resp_data = json.loads(resp.read().decode("utf-8"))

            self.assertEqual(resp_data["id"], "vid_h3_relay_1")
            self.assertNotIn("/api/public-ref/", json.dumps(resp_data))
            self.assertEqual(len(captured), 1)
            upstream_content = captured[0]["content"]
            img_url = upstream_content[1]["image_url"]["url"]
            vid_url = upstream_content[2]["video_url"]["url"]
            self.assertTrue(img_url.startswith(f"https://studio.example.com:{rl_port}/api/public-ref/"))
            self.assertTrue(vid_url.startswith(f"https://studio.example.com:{rl_port}/api/public-ref/"))

            # Verify HTTP Range (206 Partial Content) on ephemeral video URL
            vid_token_path = vid_url.split("/api/public-ref/", 1)[1]
            range_req = Request(
                f"http://127.0.0.1:{rl_port}/api/public-ref/{vid_token_path}",
                headers={"Range": "bytes=0-15"},
            )
            with urlopen(range_req, timeout=5) as rresp:
                self.assertEqual(rresp.status, 206)
                self.assertEqual(rresp.headers.get("Accept-Ranges"), "bytes")
                self.assertEqual(rresp.headers.get("Content-Range"), f"bytes 0-15/{len(MP4_BYTES)}")
                self.assertEqual(rresp.read(), MP4_BYTES[:16])

            # Revoke destroys immediately -> 404
            rev_req = Request(
                f"http://127.0.0.1:{rl_port}/api/video-relay/revoke",
                data=json.dumps({"task_id": "vid_h3_relay_1"}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(rev_req, timeout=5) as rv:
                self.assertEqual(json.loads(rv.read().decode("utf-8"))["revoked"], 2)
            with self.assertRaises(HTTPError) as herr:
                urlopen(f"http://127.0.0.1:{rl_port}/api/public-ref/{vid_token_path}", timeout=5)
            self.assertEqual(herr.exception.code, 404)
        finally:
            relay.shutdown()
            relay.server_close()
            upstream.shutdown()
            upstream.server_close()


class LocalStudioVideoEphemeralTests(unittest.TestCase):
    def test_local_studio_hides_ephemeral_url_and_requires_public_base(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = prompt_studio.Settings(root / "settings.json")
            settings.data = {"active_connection_id": "environment"}
            gallery = prompt_studio.Gallery(root / "gallery")
            store = ephemeral_refs.EphemeralRefStore()
            jobs = prompt_studio.Jobs(gallery, settings, ephemeral_refs=store)

            payload = {
                "media_type": "video",
                "model": "MiniMax-H3",
                "prompt": "local frame test",
                "first_frame": _data_url("image/png", PNG_BYTES),
                "duration": 5,
                "resolution": "720p",
                "aspect_ratio": "16:9",
            }

            base_env = {"KLONG_BASE_URL": "https://api.example.com", "KLONG_API_KEY": "sk-test"}
            with patch.dict(os.environ, base_env, clear=True):
                with self.assertRaises(ValueError) as ctx:
                    jobs.create(payload, request_headers={"Host": "127.0.0.1:8765"})
                self.assertIn("KLONG_PUBLIC_BASE_URL", str(ctx.exception))
                self.assertEqual(store.active_count(), 0)

            captured_exec: list[dict] = []

            def fake_run_video(job_id, req_payload, connection, exec_bundle):
                captured_exec.append(dict(exec_bundle))
                store.revoke_job(job_id)

            with patch.dict(os.environ, {**base_env, "KLONG_PUBLIC_BASE_URL": "https://xiaoan.example.com"}, clear=True):
                with patch.object(jobs, "run_video", side_effect=fake_run_video):
                    job = jobs.create(payload, request_headers={"Host": "xiaoan.example.com"})
                    # Wait briefly for daemon thread
                    for _ in range(50):
                        if captured_exec:
                            break
                        threading.Event().wait(0.02)

            self.assertEqual(len(captured_exec), 1)
            self.assertTrue(captured_exec[0]["first_frame"].startswith("https://xiaoan.example.com/api/public-ref/"))
            # Returned job metadata must never expose any /api/public-ref/ or raw video data URL
            self.assertNotIn("/api/public-ref/", json.dumps(job, ensure_ascii=False))
            self.assertEqual(job.get("first_frame", ""), "")
            self.assertEqual(store.active_count(), 0)


if __name__ == "__main__":
    unittest.main()
