"""Unit and end-to-end tests for the xiaoan-sdj video generation models."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_bridge
import generate_video
import prompt_studio
import sdj_video


class SdjVideoValidationTests(unittest.TestCase):
    def test_fixed_presets_workspace_and_upstream(self):
        img = "https://media.example.com/boat.jpg"
        vid = "https://media.example.com/boat.mp4"
        audio = "https://media.example.com/boat.mp3"

        def build(model, **kwargs):
            payload = {"model": model, "prompt": "镜头跟随小船", **kwargs}
            params = sdj_video.studio_inputs(payload, None)
            if "draft_task_id" in params:
                return sdj_video.body({"model": model, "draft_task_id": params["draft_task_id"],
                                       "resolution": params["resolution"]})
            return sdj_video.body({"model": model, "prompt": payload["prompt"], **params})

        flash, standard = "sdj-2.6-flash", "sdj-2.6"
        for mode in ("reference", "edit", "extend"):
            body = build(flash, reference_videos=[vid], reference_images=[img], reference_audios=[audio],
                         task_mode=mode, seconds=30, resolution="1080p")
            self.assertEqual(body["omni_reference_task_type"], mode)
            self.assertEqual(body["duration"], 30)
            self.assertEqual([item.get("role") for item in body["content"]],
                             [None, "reference_image", "reference_video", "reference_audio"])
            self.assertNotIn("prompt", body)
        body = build(standard, first_frame=img, resolution="4k", seconds=4)
        self.assertEqual(body["content"][1]["role"], "first_frame")
        self.assertNotIn("omni_reference_task_type", body)
        kling = build(sdj_video.KLING, draft=True, seconds=45, first_frame=img,
                      last_frame=img + "?last", generate_audio=False, return_last_frame=True)
        self.assertEqual(kling["resolution"], "480p")
        self.assertFalse(kling["generate_audio"])
        self.assertEqual(build(sdj_video.KLING, draft_task_id="vid_example", prompt=""),
                         {"model": sdj_video.KLING, "draft_task_id": "vid_example", "resolution": "1080p"})
        omni = build(sdj_video.OMNI, seconds=3, aspect_ratio="9:16", first_frame=img,
                     resolution="360p", negative_prompt="文字")
        self.assertEqual(omni, {"model": sdj_video.OMNI, "seconds": 3, "aspect_ratio": "9:16",
                               "input_reference": img, "prompt": "镜头跟随小船", "resolution": "360p",
                               "negative_prompt": "文字"})
        images = [img + str(n) for n in range(8)]
        self.assertEqual(build(sdj_video.OMNI, reference_images=images[:7])["reference_images"], images[:7])
        for model, params in [
            (standard, dict(task_mode="edit", reference_videos=[vid])), (standard, dict(seconds=31)),
            (standard, dict(resolution="1280x720")), (standard, dict(seed=0)), (flash, dict(frames=120)),
            (flash, dict(first_frame=img, reference_audios=[audio])), (flash, dict(task_mode="reference")),
            (flash, dict(task_mode="extend", reference_images=[img])), (flash, dict(resolution="4k")),
            (flash, dict(reference_videos=[vid + str(i) for i in range(6)])),
            (sdj_video.KLING, dict(resolution="480p")), (sdj_video.KLING, dict(resolution="720p")),
            (sdj_video.KLING, dict(reference_images=[img])), (sdj_video.KLING, dict(seconds=46)),
            (sdj_video.OMNI, dict(first_frame=img, last_frame=img + "2")), (sdj_video.OMNI, dict(seconds=16)),
            (sdj_video.OMNI, dict(reference_images=images)), (sdj_video.OMNI, dict(aspect_ratio="1:1")),
            (sdj_video.OMNI, dict(reference_images=images[:1], first_frame=img)),
        ]:
            with self.subTest(model=model, params=params), self.assertRaises(ValueError):
                build(model, **params)

    def test_resolution_and_duration_matrix_across_models(self):
        for model in ("sdj-2.0", "sdj-2.5"):
            for res in ("480p", "720p", "1080p", "4k", "1280x720", "1920x1080"):
                out = sdj_video.body({"model": model, "prompt": "测试", "resolution": res, "seconds": 5})
                self.assertEqual(out["resolution"], res.lower())

        for model in ("sdj-2.0-fast", "sdj-2.0-mini", "sdj-2.5-flash"):
            for res in ("480p", "720p", "854x480", "1280x720"):
                out = sdj_video.body({"model": model, "prompt": "测试", "resolution": res, "seconds": 5})
                self.assertEqual(out["resolution"], res.lower())
            for bad_res in ("1080p", "4k", "1920x1080"):
                with self.assertRaises(ValueError):
                    sdj_video.body({"model": model, "prompt": "测试", "resolution": bad_res, "seconds": 5})

        self.assertEqual(sdj_video.body({"model": "sdj-2.0", "prompt": "测试", "duration": 15})["duration"], 15)
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.0", "prompt": "测试", "duration": 16})

        for model in ("sdj-2.5", "sdj-2.5-flash"):
            self.assertEqual(sdj_video.body({"model": model, "prompt": "测试", "duration": 30})["duration"], 30)
            with self.assertRaises(ValueError):
                sdj_video.body({"model": model, "prompt": "测试", "duration": 31})

    def test_sdj_2_0_mini_min_seconds_with_video(self):
        vid = "https://cdn.example.com/clip.mp4"
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.0-mini", "prompt": "参考", "reference_videos": [vid], "duration": 4})
        out = sdj_video.body({"model": "sdj-2.0-mini", "prompt": "参考", "reference_videos": [vid], "duration": 5})
        self.assertEqual(out["duration"], 5)

    def test_sdj_2_5_flash_dynamic_media_limits(self):
        imgs_30 = [f"https://cdn.example.com/{i}.png" for i in range(30)]
        auds_10 = [f"https://cdn.example.com/{i}.mp3" for i in range(10)]
        out = sdj_video.body({
            "model": "sdj-2.5-flash",
            "prompt": "多图无视频",
            "reference_images": imgs_30,
            "reference_audios": auds_10,
        })
        self.assertEqual(len(out["reference_images"]), 30)
        self.assertEqual(len(out["reference_audios"]), 10)

        with self.assertRaises(ValueError):
            sdj_video.body({
                "model": "sdj-2.5-flash",
                "prompt": "超图",
                "reference_images": [*imgs_30[:11]],
                "reference_videos": ["https://cdn.example.com/v1.mp4"],
            })
        with self.assertRaises(ValueError):
            sdj_video.body({
                "model": "sdj-2.5-flash",
                "prompt": "超音频",
                "reference_videos": ["https://cdn.example.com/v1.mp4"],
                "reference_audios": auds_10[:6],
            })
        ok = sdj_video.body({
            "model": "sdj-2.5-flash",
            "prompt": "合规",
            "reference_images": imgs_30[:10],
            "reference_videos": [f"https://cdn.example.com/v{i}.mp4" for i in range(5)],
            "reference_audios": auds_10[:5],
        })
        self.assertEqual(len(ok["reference_videos"]), 5)

    def test_rejects_duplicates_data_url_adaptive_forbidden_and_frame_conflicts(self):
        url = "https://cdn.example.com/a.png"
        for bad in (
            {"model": "sdj-2.0", "prompt": "dup", "reference_images": [url, url]},
            {"model": "sdj-2.5", "prompt": "dup2", "first_frame": url, "reference_audios": [url], "ratio": "16:9"},
            {"model": "sdj-2.0", "prompt": "data", "reference_images": ["data:image/png;base64,AAAA"]},
            {"model": "sdj-2.0", "prompt": "adaptive", "ratio": "adaptive"},
            {"model": "sdj-2.0", "prompt": "no ratio", "first_frame": url},
            {"model": "sdj-2.0", "prompt": "tail only", "last_frame": url, "ratio": "16:9"},
            {
                "model": "sdj-2.0",
                "prompt": "mix",
                "first_frame": url,
                "reference_images": ["https://cdn.example.com/b.png"],
                "ratio": "16:9",
            },
            {"model": "sdj-2.0", "prompt": "size", "size": "1280x720"},
            {"model": "sdj-2.0", "prompt": "cb", "callback_url": "https://cb.example.com/hook"},
            {"model": "sdj-2.0", "prompt": "both", "duration": 5, "frames": 120},
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad}"):
                sdj_video.body(bad)

        frames_out = sdj_video.body({"model": "sdj-2.0", "prompt": "按帧数", "frames": 120, "fps": 24})
        self.assertEqual(frames_out["frames"], 120)
        self.assertEqual(frames_out["fps"], 24)
        self.assertNotIn("duration", frames_out)

    def test_sdj_2_5_task_modes_draft_and_upgrade(self):
        gen = sdj_video.body({"model": "sdj-2.5", "prompt": "自动", "task_mode": "generate", "draft": True, "resolution": "480p"})
        self.assertEqual(gen["omni_reference_task_type"], "auto")
        self.assertTrue(gen["draft"])

        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.5", "prompt": "draft res", "draft": True, "resolution": "720p"})
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.0", "prompt": "no draft", "draft": True, "resolution": "480p"})
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.5", "prompt": "edit needs vid", "task_mode": "edit"})
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.0", "prompt": "no edit", "task_mode": "edit", "reference_videos": ["https://cdn.example.com/v.mp4"]})

        edit = sdj_video.body({
            "model": "sdj-2.5",
            "prompt": "替换颜色",
            "task_mode": "edit",
            "reference_videos": ["https://cdn.example.com/v.mp4"],
        })
        self.assertEqual(edit["omni_reference_task_type"], "edit")

        upgrade = sdj_video.body({"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "4k"})
        self.assertEqual(upgrade, {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "4k"})
        for bad_upgrade in (
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "720p"},
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "1080p", "prompt": "不能传"},
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "1080p", "draft": True},
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "1080p", "task_mode": "edit"},
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "1080p", "ratio": "16:9"},
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "1080p", "generateAudio": True},
            {"model": "sdj-2.5", "draft_task_id": "vid_draft_1", "resolution": "1080p", "content": [{"type": "text", "text": "x"}]},
            {"model": "sdj-2.0", "draft_task_id": "vid_draft_1", "resolution": "1080p"},
        ):
            with self.assertRaises(ValueError):
                sdj_video.body(bad_upgrade)

    def test_content_array_aliases_optional_ratio_and_omni_guards(self):
        # 1. Standard content array (text + first_frame + last_frame + ref video/audio)
        content_body = sdj_video.body({
            "model": "sdj-2.5",
            "resolution": "1080p",
            "ratio": "16:9",
            "duration": 6,
            "content": [
                {"type": "text", "text": "人物走进花园"},
                {"type": "image_url", "role": "first_frame", "image_url": {"url": "https://cdn.example.com/first.png"}},
                {"type": "image_url", "role": "last_frame", "image_url": {"url": "https://cdn.example.com/last.png"}},
                {"type": "video_url", "role": "reference_video", "video_url": {"url": "https://cdn.example.com/cam.mp4"}},
                {"type": "audio_url", "role": "reference_audio", "audio_url": {"url": "https://cdn.example.com/bgm.mp3"}},
            ],
        })
        self.assertEqual(len(content_body["content"]), 5)
        self.assertNotIn("prompt", content_body)
        self.assertNotIn("first_frame", content_body)

        # 2. Content upgrade via draft_task element
        content_upgrade = sdj_video.body({
            "model": "sdj-2.5",
            "resolution": "4k",
            "content": [{"type": "draft_task", "draft_task": {"id": "vid_draft_99"}}],
        })
        self.assertEqual(content_upgrade, {
            "model": "sdj-2.5",
            "content": [{"type": "draft_task", "draft_task": {"id": "vid_draft_99"}}],
            "resolution": "4k",
        })

        # 3. Cannot mix content with prompt or shortcut fields
        with self.assertRaises(ValueError):
            sdj_video.body({
                "model": "sdj-2.0",
                "prompt": "冲突",
                "content": [{"type": "text", "text": "冲突"}],
            })
        with self.assertRaises(ValueError):
            sdj_video.body({
                "model": "sdj-2.0",
                "first_image": "https://cdn.example.com/f.png",
                "ratio": "16:9",
                "content": [
                    {"type": "text", "text": "冲突"},
                    {"type": "image_url", "role": "reference_image", "image_url": {"url": "https://cdn.example.com/r.png"}},
                ],
            })

        # 4. Field aliases & omitted/auto ratio
        alias_body = sdj_video.body({
            "model": "sdj-2.0",
            "prompt": "别名测试",
            "ratio": "auto",
            "first_image": "https://cdn.example.com/a.png",
        }) if False else sdj_video.body({
            "model": "sdj-2.0",
            "prompt": "别名测试",
            "ratio": "auto",
            "referenceImages": ["https://cdn.example.com/r1.png"],
            "generateAudio": True,
            "video_format": "mp4",
        })
        self.assertNotIn("ratio", alias_body)
        self.assertEqual(alias_body["reference_images"], ["https://cdn.example.com/r1.png"])
        self.assertTrue(alias_body["generate_audio"])
        self.assertEqual(alias_body["output_format"], "mp4")

        frame_alias = sdj_video.body({
            "model": "sdj-2.0",
            "prompt": "首尾帧别名",
            "start_frame": "https://cdn.example.com/start.png",
            "end_frame": "https://cdn.example.com/end.png",
            "aspect_ratio": "9:16",
        })
        self.assertEqual(frame_alias["first_frame"], "https://cdn.example.com/start.png")
        self.assertEqual(frame_alias["last_frame"], "https://cdn.example.com/end.png")
        self.assertEqual(frame_alias["ratio"], "9:16")

        # 5. Non-sdj-2.5 rejects explicit omni_reference_task_type, frames rejects seconds
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.0", "prompt": "bad", "omni_reference_task_type": "edit"})
        with self.assertRaises(ValueError):
            sdj_video.body({"model": "sdj-2.0", "prompt": "bad", "frames": 120, "seconds": 5})

        # 6. studio_inputs preserves omitted ratio when ratio=auto
        class _DummyGallery:
            def get_asset(self, _id):
                return None

        studio_out = sdj_video.studio_inputs({"model": "sdj-2.0", "prompt": "自动画幅", "aspect_ratio": "auto"}, _DummyGallery())
        self.assertEqual(studio_out["aspect_ratio"], "")


class SdjVideoRuntimeAndEndToEndTests(unittest.TestCase):
    def test_direct_https_download_preserves_signature_without_bearer_and_falls_back(self):
        signed = "https://media.example.net/video.mp4?signature=abc123&expires=999999"
        mp4 = b"\x00\x00\x00\x18ftypmp42"
        with patch.object(sdj_video.happywan, "public_image", return_value=(mp4, "video/mp4")) as pub_mock, \
             patch.object(sdj_video.happywan, "download") as fallback_mock:
            data, mime, used_url = sdj_video.download(
                "https://api.example.com",
                "secret-key",
                "vid_direct_1",
                {"id": "vid_direct_1", "status": "completed", "url": signed, "video_url": signed},
                30,
                1024 * 1024,
            )
        self.assertEqual(data, mp4)
        self.assertEqual(mime, "video/mp4")
        self.assertEqual(used_url, signed)
        pub_mock.assert_called_once_with(signed, 30, 1024 * 1024, accept="video/*")
        fallback_mock.assert_not_called()

        # Compatible url-only response & fallback to /v1/videos/{id}/content on direct error
        with patch.object(sdj_video.happywan, "public_image", side_effect=RuntimeError("expired")), \
             patch.object(sdj_video.happywan, "download", return_value=(mp4, "video/mp4", "https://api.example.com/v1/videos/vid_direct_2/content")) as fallback_mock:
            data2, mime2, used2 = sdj_video.download(
                "https://api.example.com",
                "secret-key",
                "vid_direct_2",
                {"id": "vid_direct_2", "status": "completed", "url": signed},
                30,
                1024 * 1024,
            )
        self.assertEqual(data2, mp4)
        self.assertEqual(mime2, "video/mp4")
        self.assertIn("/v1/videos/vid_direct_2/content", used2)
        fallback_mock.assert_called_once_with("https://api.example.com", "secret-key", "vid_direct_2", "/v1/videos/vid_direct_2/content", 30, 1024 * 1024)

    def test_run_polling_failure_and_timeout(self):
        states = [
            {"id": "vid_1", "status": "queued"},
            {"id": "vid_1", "status": "in_progress"},
            {"id": "vid_1", "status": "completed", "video_url": "/v1/videos/vid_1/content"},
        ]
        seen = []
        with patch.object(sdj_video, "request_json", side_effect=states), patch.object(sdj_video.time, "sleep"):
            remote, final = sdj_video.run("https://api.example.com", "k", {"model": "sdj-2.0"}, "", 30, 5, lambda *a: seen.append(a[0]))
        self.assertEqual(remote, "vid_1")
        self.assertEqual(final["status"], "completed")
        self.assertEqual(seen, ["submitted", "queued", "in_progress", "completed"])

        with patch.object(sdj_video, "request_json", side_effect=[{"id": "vid_2", "status": "failed", "error": {"message": "上游报错"}}]):
            with self.assertRaisesRegex(RuntimeError, "上游报错"):
                sdj_video.run("https://api.example.com", "k", {}, "", 30, 5, lambda *_: None)

        with patch.object(sdj_video, "request_json", side_effect=[{"id": "vid_3", "status": "queued"}]), \
             patch.object(sdj_video.time, "sleep"), \
             patch.object(sdj_video.time, "monotonic", side_effect=[0.0, 0.0, 2.0]):
            with self.assertRaises(TimeoutError):
                sdj_video.run("https://api.example.com", "k", {}, "", 1.0, 5, lambda *_: None)

    def test_studio_jobs_agent_and_draft_upgrade_end_to_end(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                requests.append({
                    "method": "POST",
                    "path": self.path,
                    "ua": self.headers.get("User-Agent"),
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(raw),
                })
                task_id = "vid_sdj_final" if requests[-1]["body"].get("draft_task_id") else "vid_sdj_draft"
                self._json(200, {"id": task_id, "status": "queued"})

            def do_GET(self):
                requests.append({
                    "method": "GET",
                    "path": self.path,
                    "ua": self.headers.get("User-Agent"),
                    "auth": self.headers.get("Authorization"),
                })
                if self.path == "/v1/videos/vid_sdj_draft":
                    self._json(200, {
                        "id": "vid_sdj_draft",
                        "status": "completed",
                        "video_url": "/v1/videos/vid_sdj_draft/content",
                        "jm_video_url": "https://cdn.example.com/draft.mp4",
                        "last_frame_url": "https://cdn.example.com/last.png",
                        "draft": True,
                        "upgrade_expires_at": "2026-12-10T12:00:00Z",
                        "usage": {"total_tokens": 1200},
                    })
                elif self.path == "/v1/videos/vid_sdj_final":
                    self._json(200, {
                        "id": "vid_sdj_final",
                        "status": "completed",
                        "video_url": "/v1/videos/vid_sdj_final/content",
                        "jm_video_url": "https://cdn.example.com/final.mp4",
                        "usage": {"total_tokens": 3600},
                    })
                elif self.path.endswith("/content"):
                    data = b"\x00\x00\x00\x18ftypmp42"
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()

            def _json(self, code: int, payload: dict):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                gallery = prompt_studio.Gallery(root)
                settings = prompt_studio.Settings(root / "settings.json")
                self.enterContext(patch.dict(os.environ, {"KLONG_BASE_URL": base, "KLONG_API_KEY": "secret-key"}))
                settings.data = {"active_connection_id": "environment"}
                jobs = prompt_studio.Jobs(gallery, settings)
                mgr = agent_bridge.AgentManager(
                    root,
                    dispatch_job=jobs.create,
                    list_assets=lambda *_: [],
                    resolve_chat_connection=lambda *_: {},
                    default_image_model=lambda: "",
                    default_video_model=lambda: "sdj-2.5",
                    available_video_models=lambda: list(sdj_video.MODELS),
                )

                with patch.object(sdj_video.time, "sleep"):
                    args = mgr._prepare_tool_proposal("generate_video", {
                        "model": "sdj-2.5",
                        "prompt": "金色沙漠日落，镜头推进",
                        "resolution": "480p",
                        "aspect_ratio": "16:9",
                        "seconds": 5,
                        "draft": True,
                        "return_last_frame": True,
                        "camera_fixed": False,
                        "prompt_extend": True,
                        "negative_prompt": "模糊",
                    })
                    res = mgr._execute_tool("generate_video", args, [])
                    self.assertIn("job_id", res, res)
                    for _ in range(300):
                        if not jobs.has_active_jobs():
                            break
                        threading.Event().wait(0.05)

                    draft_job = jobs.get(res["job_id"])
                    self.assertIsNotNone(draft_job)
                    self.assertEqual(draft_job["status"], "completed", draft_job.get("error"))
                    self.assertEqual(draft_job["remote_task_id"], "vid_sdj_draft")
                    self.assertTrue(draft_job["draft"])
                    self.assertEqual(draft_job["jm_video_url"], "https://cdn.example.com/draft.mp4")
                    self.assertEqual(draft_job["last_frame_url"], "https://cdn.example.com/last.png")
                    self.assertEqual(draft_job["upgrade_expires_at"], "2026-12-10T12:00:00Z")
                    self.assertEqual(draft_job["usage"], {"total_tokens": 1200})

                    # Studio upgrade from the 480p draft task ID to 1080p
                    up_created = jobs.create({
                        "media_type": "video",
                        "project_id": "default",
                        "model": "sdj-2.5",
                        "draft_task_id": draft_job["remote_task_id"],
                        "resolution": "1080p",
                        "prompt": "应被剥离的默认文本",
                        "seconds": 5,
                    })
                    for _ in range(300):
                        if not jobs.has_active_jobs():
                            break
                        threading.Event().wait(0.05)
                    up_job = jobs.get(up_created["id"])
                    self.assertEqual(up_job["status"], "completed", up_job.get("error"))
                    self.assertEqual(up_job["remote_task_id"], "vid_sdj_final")

                    posts = [r for r in requests if r["method"] == "POST"]
                    self.assertEqual(len(posts), 2)
                    self.assertEqual(posts[0]["ua"], "xiaoan-studio/1.0")
                    self.assertEqual(posts[0]["auth"], "Bearer secret-key")
                    self.assertTrue(posts[0]["body"]["draft"])
                    self.assertEqual(posts[0]["body"]["omni_reference_task_type"], "auto")
                    self.assertEqual(posts[1]["body"], {
                        "model": "sdj-2.5",
                        "draft_task_id": "vid_sdj_draft",
                        "resolution": "1080p",
                    })

                    # End-to-end CLI test for sdj-2.5-flash with pixel resolution, frames, fps & advanced params
                    cli_out = root / "cli_sdj.mp4"
                    argv = [
                        "generate_video.py",
                        "--model", "sdj-2.5-flash",
                        "--prompt", "CLI 冒烟",
                        "--resolution", "1280x720",
                        "--frames", "120",
                        "--fps", "24",
                        "--service-tier", "standard",
                        "--execution-expires-after", "3600",
                        "--priority", "5",
                        "--output-format", "mp4",
                        "--negative-prompt", "噪点",
                        "--return-last-frame",
                        "--camera-fixed",
                        "--prompt-extend",
                        "--base-url", base,
                        "--output", str(cli_out),
                        "--no-history",
                        "--no-progress",
                    ]
                    with patch.object(sys, "argv", argv), \
                         patch.object(generate_video, "resolve_cli_connection", return_value={"id": "environment", "name": "environment", "base_url": base, "api_key": "secret-key"}):
                        self.assertEqual(generate_video.main(), 0)
                    self.assertTrue(cli_out.is_file())
                    cli_post = [r for r in requests if r["method"] == "POST"][-1]["body"]
                    self.assertEqual(cli_post["resolution"], "1280x720")
                    self.assertNotIn("ratio", cli_post)
                    self.assertEqual(cli_post["frames"], 120)
                    self.assertEqual(cli_post["fps"], 24)
                    self.assertEqual(cli_post["service_tier"], "standard")
                    self.assertEqual(cli_post["execution_expires_after"], 3600)
                    self.assertEqual(cli_post["priority"], 5)
                    self.assertEqual(cli_post["output_format"], "mp4")
                    self.assertNotIn("duration", cli_post)
                    self.assertTrue(cli_post["return_last_frame"])
                    self.assertTrue(cli_post["camera_fixed"])
                    self.assertTrue(cli_post["prompt_extend"])

                    # Exercise the same local submission, polling and download path as the video page.
                    for model, options, expected in [
                        ("sdj-2.6-flash", {"task_mode": "extend", "reference_videos": ["https://media.example.com/a.mp4"]},
                         {"omni_reference_task_type": "extend", "duration": 5}),
                        ("sdj-2.6", {"resolution": "4k"}, {"resolution": "4k", "ratio": "16:9"}),
                        (sdj_video.KLING, {"resolution": "1080p", "seconds": 45}, {"duration": 45}),
                        (sdj_video.OMNI, {"resolution": "360p", "aspect_ratio": "9:16", "seconds": 3},
                         {"seconds": 3, "aspect_ratio": "9:16"}),
                    ]:
                        with self.subTest(model=model):
                            created = jobs.create({"media_type": "video", "model": model, "prompt": "日落", **options})
                            for _ in range(300):
                                if not jobs.has_active_jobs():
                                    break
                                threading.Event().wait(0.05)
                            job = jobs.get(created["id"])
                            self.assertEqual(job["status"], "completed", job.get("error"))
                            post = [r for r in requests if r["method"] == "POST"][-1]
                            self.assertEqual(post["path"], "/v1/videos")
                            self.assertEqual(post["body"]["model"], model)
                            for key, value in expected.items():
                                self.assertEqual(post["body"][key], value)
                            self.assertEqual(requests[-1]["path"], "/v1/videos/vid_sdj_draft/content")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
