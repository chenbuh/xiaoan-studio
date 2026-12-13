"""列表性能优化的回归测试：缓存必须"快"，但更重要的是**不能读旧数据**。

覆盖：
* image_id 快路径与旧的 resolve() 结果一致
* _metadata / historical_jobs 的目录指纹缓存能正确失效（新增 / 改写 / 删除清单）
* 缓存不会跨 Gallery 实例串味（换目录后必须重算）
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from prompt_studio import Gallery  # noqa: E402


def _write_manifest(gallery: Gallery, job_id: str, *, images: list[str], model: str = "seedream-5.5") -> Path:
    gallery.metadata_dir.mkdir(parents=True, exist_ok=True)
    manifest = gallery.metadata_dir / f"{job_id}.json"
    manifest.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "id": job_id,
                "name": f"任务 {job_id}",
                "model": model,
                "prompt": "bench",
                "status": "completed",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:01+00:00",
                "images": [{"path": rel, "model": model, "prompt": "bench"} for rel in images],
                "videos": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return manifest


def _touch_asset(gallery: Gallery, relative: str) -> Path:
    path = gallery.output_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + relative.encode("utf-8"))
    return path


class ImageIdFastPathTests(unittest.TestCase):
    def test_matches_resolve_based_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gallery = Gallery(Path(tmp))
            for relative in ("a.png", "sub/b.png", "sub/deep/c.jpg"):
                path = _touch_asset(gallery, relative)
                fast = gallery.image_id(path)
                expected_relative = path.resolve().relative_to(gallery.output_dir).as_posix()
                import base64

                expected = base64.urlsafe_b64encode(expected_relative.encode("utf-8")).decode("ascii").rstrip("=")
                self.assertEqual(fast, expected, relative)

    def test_falls_back_outside_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gallery = Gallery(Path(tmp) / "gallery")
            gallery.output_dir.mkdir(parents=True, exist_ok=True)
            outside = Path(tmp) / "elsewhere.png"
            outside.write_bytes(b"x")
            with self.assertRaises(ValueError):
                gallery.image_id(outside)


class MetadataCacheInvalidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.gallery = Gallery(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_new_manifest_is_seen_immediately(self) -> None:
        _touch_asset(self.gallery, "one.png")
        _write_manifest(self.gallery, "job1", images=["one.png"])
        self.assertEqual(len(self.gallery._metadata()), 1)

        _touch_asset(self.gallery, "two.png")
        _write_manifest(self.gallery, "job2", images=["two.png"])
        metadata = self.gallery._metadata()
        self.assertEqual(len(metadata), 2, "新增清单必须让缓存失效")
        self.assertIn("two.png", metadata)

    def test_rewritten_manifest_is_seen_immediately(self) -> None:
        _touch_asset(self.gallery, "one.png")
        manifest = _write_manifest(self.gallery, "job1", images=["one.png"])
        self.assertEqual(self.gallery._metadata()["one.png"]["model"], "seedream-5.5")

        time.sleep(0.02)
        _write_manifest(self.gallery, "job1", images=["one.png"], model="gemini-3-pro-image-preview")
        self.assertEqual(self.gallery._metadata()["one.png"]["model"], "gemini-3-pro-image-preview")
        self.assertTrue(manifest.exists())

    def test_deleted_manifest_is_seen_immediately(self) -> None:
        _touch_asset(self.gallery, "one.png")
        manifest = _write_manifest(self.gallery, "job1", images=["one.png"])
        self.assertEqual(len(self.gallery._metadata()), 1)
        manifest.unlink()
        self.assertEqual(self.gallery._metadata(), {}, "删除清单必须让缓存失效")

    def test_records_pick_up_new_modelmetadata(self) -> None:
        _touch_asset(self.gallery, "one.png")
        _write_manifest(self.gallery, "job1", images=["one.png"], model="seedream-5.5")
        self.assertEqual(self.gallery.page(0, 10)["total"], 1)
        self.assertEqual(self.gallery.page(0, 10, models=["gemini-3-pro-image-preview"])["total"], 0)

        time.sleep(0.02)
        _write_manifest(self.gallery, "job1", images=["one.png"], model="gemini-3-pro-image-preview")
        self.assertEqual(self.gallery.page(0, 10, models=["gemini-3-pro-image-preview"])["total"], 1)


class HistoricalJobsCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.gallery = Gallery(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_new_job_appears_without_restart(self) -> None:
        _write_manifest(self.gallery, "job1", images=[])
        self.assertEqual(len(self.gallery.historical_jobs()), 1)
        _write_manifest(self.gallery, "job2", images=[])
        self.assertEqual(len(self.gallery.historical_jobs()), 2)

    def test_hidden_history_disappears(self) -> None:
        _touch_asset(self.gallery, "one.png")
        _write_manifest(self.gallery, "job1", images=["one.png"])
        self.assertEqual(len(self.gallery.historical_jobs()), 1)
        self.gallery.hide_job_history("job1")
        self.assertEqual(self.gallery.historical_jobs(), [])

    def test_returned_list_is_a_copy(self) -> None:
        _write_manifest(self.gallery, "job1", images=[])
        first = self.gallery.historical_jobs()
        first[0]["model"] = "被人改过"
        second = self.gallery.historical_jobs()
        self.assertEqual(second[0]["model"], "seedream-5.5", "缓存不能被调用方改坏")


class CacheIsolationTests(unittest.TestCase):
    def test_different_gallery_instances_do_not_share_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first_dir = root / "a"
            second_dir = root / "b"
            first = Gallery(first_dir)
            second = Gallery(second_dir)
            _touch_asset(first, "one.png")
            _write_manifest(first, "job1", images=["one.png"])
            self.assertEqual(len(first._metadata()), 1)
            self.assertEqual(second._metadata(), {}, "不同作品目录必须各算各的")


class ThumbnailTests(unittest.TestCase):
    """作品墙缩略图：原图动辄 20–35 MB，缩略图必须小到"随手加载"的量级。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.gallery = Gallery(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_big_jpeg(self, name: str, size: int = 1600) -> Path:
        from PIL import Image

        path = self.gallery.output_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.effect_noise((size, size), 64).convert("RGB").save(path, format="JPEG", quality=92)
        return path

    def test_make_thumbnail_returns_small_webp(self) -> None:
        from prompt_studio import make_thumbnail

        source = self._write_big_jpeg("big.jpg")
        payload = make_thumbnail(source, 320)
        self.assertIsNotNone(payload)
        self.assertGreater(len(payload), 0)
        self.assertLess(len(payload), source.stat().st_size, "缩略图必须比原图小")
        self.assertTrue(payload.startswith(b"RIFF"), "必须是 WebP 容器")

    def test_make_thumbnail_returns_none_for_non_image(self) -> None:
        from prompt_studio import make_thumbnail

        broken = self.gallery.output_dir / "broken.png"
        broken.parent.mkdir(parents=True, exist_ok=True)
        broken.write_bytes(b"not an image at all")
        self.assertIsNone(make_thumbnail(broken, 320), "坏图必须回退原图而不是抛异常")

    def test_cache_path_is_stable_and_content_aware(self) -> None:
        source = self._write_big_jpeg("stable.jpg")
        first = self.gallery.thumb_cache_path(source, 320)
        second = self.gallery.thumb_cache_path(source, 320)
        self.assertEqual(first, second, "同一文件同一宽度必须命中同一缓存")
        self.assertNotEqual(first, self.gallery.thumb_cache_path(source, 480), "不同宽度不能共用缓存")

        time.sleep(0.02)
        self._write_big_jpeg("stable.jpg", size=900)  # 内容变化 → mtime/size 变化
        self.assertNotEqual(first, self.gallery.thumb_cache_path(source, 320), "图片变了缓存必须失效")

    def test_thumb_cache_lives_outside_media_listing(self) -> None:
        from prompt_studio import make_thumbnail

        source = self._write_big_jpeg("big.jpg")
        cache_path = self.gallery.thumb_cache_path(source, 320)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(make_thumbnail(source, 320) or b"")
        records = self.gallery._active_records()
        self.assertEqual(len(records), 1, "缩略图缓存不能被当成作品列出来")


if __name__ == "__main__":
    unittest.main(verbosity=2)
