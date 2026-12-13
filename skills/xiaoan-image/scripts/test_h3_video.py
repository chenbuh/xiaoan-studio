"""Unit tests for the official MiniMax-H3 /v1/videos integration."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import generate_video
import h3_video
import pricing_catalog
import seedream


class H3VideoValidationTests(unittest.TestCase):
    def test_model_canonicalization_and_spec(self) -> None:
        self.assertTrue(h3_video.is_h3_model("MiniMax-H3"))
        self.assertTrue(h3_video.is_h3_model("minimax-h3"))
        body = h3_video.body({"model": "minimax-h3", "prompt": "海浪拍打礁石"})
        self.assertEqual(body["model"], "MiniMax-H3")
        self.assertEqual(body["duration"], 5)
        self.assertEqual(body["resolution"], "720p")
        self.assertEqual(body["ratio"], "16:9")
        self.assertEqual(body["prompt"], "海浪拍打礁石")
        self.assertNotIn("content", body)

        spec = pricing_catalog.video_model_spec("MiniMax-H3")
        self.assertEqual(spec["resolutions"], ["720p", "1080P", "2K", "4K"])
        self.assertEqual(spec["max_seconds"], 30)
        self.assertTrue(spec["supports_reference_videos"])
        self.assertTrue(spec["supports_last_frame"])

    def test_resolutions_aliases_and_ratios(self) -> None:
        cases = {
            "720": "720p",
            "720p": "720p",
            "720P": "720p",
            "768p": "720p",
            "768P": "720p",
            "1080p": "1080P",
            "1080P": "1080P",
            "2k": "2K",
            "2K": "2K",
            "4k": "4K",
            "4K": "4K",
        }
        for raw, expected in cases.items():
            out = h3_video.body({"model": "MiniMax-H3", "prompt": "test", "resolution": raw})
            self.assertEqual(out["resolution"], expected)

        for ratio in ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"):
            out = h3_video.body({"model": "MiniMax-H3", "prompt": "test", "ratio": ratio})
            self.assertEqual(out["ratio"], ratio)

        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "test", "resolution": "480p"})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "test", "ratio": "2:1"})

    def test_duration_and_context_ir_and_metadata_precedence(self) -> None:
        out_30 = h3_video.body({"model": "MiniMax-H3", "prompt": "long clip", "duration": 30})
        self.assertEqual(out_30["duration"], 30)

        out_meta = h3_video.body({
            "model": "MiniMax-H3",
            "prompt": "ir clip",
            "duration": 15,
            "seconds": 15,
            "use_context_ir": True,
            "mute_audio": False,
            "metadata": {
                "use_context_ir": False,
                "skill_id": "skill_top",
                "mute_audio": True,
                "aigc_watermark": True,
            },
        })
        self.assertTrue(out_meta["use_context_ir"])
        self.assertEqual(out_meta["skill_id"], "skill_top")
        self.assertNotIn("mute_audio", out_meta)
        self.assertTrue(out_meta["aigc_watermark"])

        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "too long", "duration": 16, "use_context_ir": True})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "mismatch", "duration": 6, "seconds": 8})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "skill without ir", "skill_id": "s1"})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "cb", "callback_url": "https://example.com/cb"})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "cb", "metadata": {"callback_token": "tok"}})

    def test_content_media_rules_and_limits(self) -> None:
        # First + last frame allowed without prompt
        ff = h3_video.body({
            "model": "MiniMax-H3",
            "first_frame": "https://cdn.example.com/a.png",
            "last_frame": "https://cdn.example.com/b.png",
        })
        self.assertNotIn("prompt", ff)
        self.assertEqual(
            ff["content"],
            [
                {"type": "image_url", "image_url": {"url": "https://cdn.example.com/a.png"}, "role": "first_frame"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example.com/b.png"}, "role": "last_frame"},
            ],
        )

        # Prompt + references -> text item has no role
        refs = h3_video.body({
            "model": "MiniMax-H3",
            "prompt": "结合人物与背景",
            "reference_images": ["https://cdn.example.com/1.png", "https://cdn.example.com/2.png"],
            "reference_videos": ["https://cdn.example.com/v1.mp4"],
            "reference_audios": ["https://cdn.example.com/a1.mp3"],
        })
        self.assertEqual(refs["content"][0], {"type": "text", "text": "结合人物与背景"})
        self.assertNotIn("role", refs["content"][0])
        self.assertEqual(refs["content"][-1]["role"], "reference_audio")

        # Pure text requires prompt and <= 7000 chars
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "   "})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "a" * 7001})

        # Reject data URLs, local paths, private URLs
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "x", "first_frame": "data:image/png;base64,AAAA"})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "x", "reference_images": ["C:/tmp/a.png"]})
        with self.assertRaises(ValueError):
            h3_video.body({"model": "MiniMax-H3", "prompt": "x", "reference_images": ["http://127.0.0.1/a.png"]})

        # Cannot mix first/last frame with references
        with self.assertRaises(ValueError):
            h3_video.body({
                "model": "MiniMax-H3",
                "first_frame": "https://cdn.example.com/a.png",
                "reference_images": ["https://cdn.example.com/b.png"],
            })

        # Audio cannot be used alone
        with self.assertRaises(ValueError):
            h3_video.body({
                "model": "MiniMax-H3",
                "prompt": "audio only",
                "reference_audios": ["https://cdn.example.com/a.mp3"],
            })

        # Counts: <= 9 imgs, <= 3 vids, <= 3 auds, <= 12 total
        with self.assertRaises(ValueError):
            h3_video.body({
                "model": "MiniMax-H3",
                "prompt": "too many imgs",
                "reference_images": [f"https://cdn.example.com/{i}.png" for i in range(10)],
            })
        with self.assertRaises(ValueError):
            h3_video.body({
                "model": "MiniMax-H3",
                "prompt": "too many total",
                "reference_images": [f"https://cdn.example.com/{i}.png" for i in range(8)],
                "reference_videos": [f"https://cdn.example.com/{i}.mp4" for i in range(3)],
                "reference_audios": [f"https://cdn.example.com/{i}.mp3" for i in range(2)],
            })

    def test_generate_video_forbids_multipart(self) -> None:
        self.assertIsNone(
            generate_video.build_video_multipart_body(
                model="MiniMax-H3",
                prompt="test",
                seconds=5,
                effective_res="720p",
                aspect_ratio="16:9",
                task_mode="generate",
                ref_images=["data:image/png;base64,AAAA"],
                ref_videos=[],
                ref_audios=[],
                last_frame="",
            )
        )


class H3VideoRuntimeTests(unittest.TestCase):
    def test_polling_unknown_and_2h_warning_continues_to_completion(self) -> None:
        responses = iter([
            {"id": "vid_h3_1", "status": "queued"},
            {"id": "vid_h3_1", "status": "unknown"},
            {
                "id": "vid_h3_1",
                "status": "in_progress",
                "metadata": {"warning": {"code": "suspected_content_violation", "message": "任务已超过2小时仍在排队或审查"}},
            },
            {
                "id": "vid_h3_1",
                "status": "completed",
                "warning": {"code": "suspected_content_violation", "message": "任务已超过2小时仍在排队或审查"},
                "metadata": {"url": "/v1/videos/vid_h3_1/content"},
            },
        ])
        events: list[tuple[str, str]] = []

        with patch.object(seedream, "request_json", side_effect=lambda *args, **kwargs: next(responses)), patch("h3_video.time.sleep"):
            remote_id, payload = h3_video.run(
                "https://api.example.com",
                "sk-test",
                {"model": "MiniMax-H3", "prompt": "hi"},
                poll_interval=5.0,
                emit_event=lambda ev, val: events.append((ev, val)),
            )

        self.assertEqual(remote_id, "vid_h3_1")
        self.assertEqual(payload["status"], "completed")
        self.assertIn(("unknown", "vid_h3_1"), events)
        warning_events = [v for k, v in events if k == "warning"]
        self.assertEqual(len(warning_events), 1)
        self.assertIn("suspected_content_violation", json.loads(warning_events[0])["code"])

    def test_failed_error_formats(self) -> None:
        responses = iter([
            {"id": "vid_h3_err", "status": "queued"},
            {"id": "vid_h3_err", "status": "failed", "errors": [{"message": "上游审核未通过"}, {"detail": "内容违规"}]},
        ])
        with patch.object(seedream, "request_json", side_effect=lambda *args, **kwargs: next(responses)), patch("h3_video.time.sleep"):
            with self.assertRaises(RuntimeError) as ctx:
                h3_video.run("https://api.example.com", "sk-test", {"model": "MiniMax-H3", "prompt": "hi"}, poll_interval=5.0)
        self.assertIn("上游审核未通过", str(ctx.exception))
        self.assertIn("内容违规", str(ctx.exception))

    def test_download_resolves_metadata_url_and_default_content(self) -> None:
        with patch("h3_video.happywan.download", return_value=(b"\x00\x00\x00\x18ftypmp42", "video/mp4", "ok")) as mock_dl:
            h3_video.download("https://api.example.com", "sk-test", "vid_123", {"metadata": {"url": "/v1/videos/vid_123/content"}})
            mock_dl.assert_called_with("https://api.example.com", "sk-test", "vid_123", "/v1/videos/vid_123/content", 180, 512 * 1024 * 1024)

            h3_video.download("https://api.example.com", "sk-test", "vid_123", {})
            mock_dl.assert_called_with("https://api.example.com", "sk-test", "vid_123", "/v1/videos/vid_123/content", 180, 512 * 1024 * 1024)

            h3_video.download("https://api.example.com", "sk-test", "vid_123", {"metadata": {"url": "https://cdn.example.com/out.mp4"}})
            mock_dl.assert_called_with("https://api.example.com", "sk-test", "vid_123", "https://cdn.example.com/out.mp4", 180, 512 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
