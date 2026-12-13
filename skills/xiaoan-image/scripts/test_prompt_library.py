"""Unit tests for the user-owned plain-text Prompt Library and AI Prompt Assistant."""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import prompt_studio

PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aXXsAAAAASUVORK5CYII="
)


class PromptLibraryTests(unittest.TestCase):
    def test_starter_seeding_crud_covers_import_export_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "my-prompts.json"
            covers = root / "prompt-covers"
            lib = prompt_studio.Library(storage_path=storage, covers_dir=covers)

            snap = lib.snapshot()
            self.assertFalse(snap["encrypted_vault"])
            self.assertTrue(snap["custom_library"])
            self.assertEqual(snap["prompt_count"], 8)
            self.assertEqual([s["id"] for s in snap["sources"]], ["image", "video"])
            self.assertTrue(storage.is_file())
            self.assertTrue(all(not it.get("locked") and it.get("prompt") for it in lib.items))
            self.assertTrue(all(
                it.get("preview", "").startswith("/prompt-covers/")
                for it in lib.items if it.get("media_type") == "image"
            ))

            # Create card with uploaded local cover PNG
            created = lib.create_item({
                "title": "自建赛博猫咪",
                "prompt": "赛博朋克机械小猫站在霓虹屋顶",
                "media_type": "image",
                "category": "概念设计",
                "tags": ["赛博", "猫咪"],
                "cover_data_url": PNG_DATA_URL,
                "image_model": "seedream-5.5",
                "aspect_ratio": "16:9",
            })
            item = created["item"]
            self.assertTrue(item["preview"].startswith(f"/api/prompts/cover?id={item['id']}"))
            loaded_cover = lib.get_cover_file(item["id"])
            self.assertIsNotNone(loaded_cover)
            self.assertIn(loaded_cover[1], ("image/webp", "image/png"))

            # Reload from disk preserves user additions
            lib_reloaded = prompt_studio.Library(storage_path=storage, covers_dir=covers)
            self.assertEqual(lib_reloaded.snapshot()["prompt_count"], 9)
            self.assertEqual(lib_reloaded.get(item["id"])["title"], "自建赛博猫咪")

            # Update card and clear cover
            updated = lib_reloaded.update_item({
                "id": item["id"],
                "title": "自建航拍视频词",
                "media_type": "video",
                "clear_cover": True,
            })
            self.assertEqual(updated["item"]["source_id"], "video")
            self.assertEqual(updated["item"]["preview"], "")
            self.assertIsNone(lib_reloaded.get_cover_file(item["id"]))

            # Export and merge import deduplication
            exported = lib_reloaded.export_payload()
            self.assertEqual(exported["total"], 9)
            merged = lib_reloaded.import_items({
                "items": [
                    exported["items"][0],  # duplicate -> skipped
                    {"title": "新增导入词", "prompt": "日落海滩慢镜头推进", "media_type": "video", "category": "视频运镜"},
                ],
                "mode": "merge",
            })
            self.assertEqual(merged["imported"], 1)
            self.assertEqual(merged["total"], 10)

            # Clear all stays empty across reload, and reset_starters restores the 8 starters
            cleared = lib_reloaded.delete_items({"clear_all": True})
            self.assertEqual(cleared["deleted"], 10)
            self.assertEqual(lib_reloaded.snapshot()["prompt_count"], 0)
            lib_empty_reloaded = prompt_studio.Library(storage_path=storage, covers_dir=covers)
            self.assertEqual(lib_empty_reloaded.snapshot()["prompt_count"], 0)

            restored = lib_empty_reloaded.reset_starters()
            self.assertEqual(restored["added"], 8)
            self.assertEqual(lib_empty_reloaded.snapshot()["prompt_count"], 8)

    def test_ai_prompt_assistant_uses_user_chat_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = prompt_studio.Library(storage_path=root / "my-prompts.json", covers_dir=root / "covers")
            settings = prompt_studio.Settings(root / "settings.json")
            self.enterContext(patch.dict(os.environ, {
                "KLONG_BASE_URL": "https://gateway.example",
                "KLONG_API_KEY": "chat-key",
            }))
            settings.data = {
                "active_connection_id": "environment",
                "environment_chat_models": ["gpt-4.1", "claude-sonnet-4"],
            }

            captured = {}

            class FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    return False

                def read(self):
                    return json.dumps({
                        "choices": [{
                            "message": {
                                "content": '```xiaoan-prompt\n{"title":"雨夜赛博猫","category":"赛博国风","tags":["雨夜","机械猫"],"prompt":"霓虹雨夜下站在屋檐的机械橘猫","aspect_ratio":"16:9"}\n```',
                            }
                        }],
                        "usage": {"total_tokens": 42},
                    }).encode("utf-8")

            def fake_urlopen(req, timeout=None, context=None):
                captured["url"] = req.full_url
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return FakeResp()

            with patch.object(prompt_studio, "urlopen", side_effect=fake_urlopen):
                res = lib.assist_via_chat(settings, {
                    "query": "写一个雨夜赛博猫咪",
                    "media_type": "image",
                    "model": "claude-sonnet-4",
                })

            self.assertTrue(res["ok"])
            self.assertEqual(res["model_used"], "claude-sonnet-4")
            self.assertEqual(captured["body"]["model"], "claude-sonnet-4")
            self.assertNotEqual(captured["body"]["model"], "xiaoan-prompt-pro")
            self.assertEqual(res["title"], "雨夜赛博猫")
            self.assertEqual(res["prompt"], "霓虹雨夜下站在屋檐的机械橘猫")
            self.assertEqual(res["tags"], ["雨夜", "机械猫"])


if __name__ == "__main__":
    unittest.main()
