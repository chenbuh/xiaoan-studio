"""阶段 3「作品整理」测试：标签存储、组合筛选、可解释结果、相似候选与 HTTP 契约。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import media_tags as mt  # noqa: E402
from prompt_studio import Gallery  # noqa: E402


def _make_gallery(root: Path) -> Gallery:
    return Gallery(root)


def _write_asset(gallery: Gallery, relative: str, *, model: str = "", prompt: str = "", media_type: str = "image") -> Path:
    path = gallery.output_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + relative.encode("utf-8"))
    gallery.metadata_dir.mkdir(parents=True, exist_ok=True)
    key = "images" if media_type == "image" else "videos"
    manifest = gallery.metadata_dir / f"m-{abs(hash(relative)) % 10**8}.json"
    manifest.write_text(
        json.dumps({key: [{"path": relative, "model": model, "prompt": prompt}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _asset_id(gallery: Gallery, relative: str) -> str:
    return gallery.image_id(gallery.output_dir / relative)


class TagNormalizationTests(unittest.TestCase):
    def test_normalize_tag_collapses_and_caps(self) -> None:
        self.assertEqual(mt.normalize_tag("  夏日   海报 "), "夏日 海报")
        self.assertEqual(mt.normalize_tag(""), "")
        self.assertEqual(len(mt.normalize_tag("x" * 80)), mt.MAX_TAG_LENGTH)

    def test_normalize_tags_dedupes_case_insensitively(self) -> None:
        self.assertEqual(mt.normalize_tags(["Cat", "cat", " CAT ", "dog"]), ["Cat", "dog"])

    def test_normalize_tags_caps_count(self) -> None:
        many = [f"t{i}" for i in range(40)]
        self.assertEqual(len(mt.normalize_tags(many)), mt.MAX_TAGS_PER_ASSET)

    def test_parse_iso_and_epoch(self) -> None:
        self.assertGreater(mt.parse_iso_to_ts("2026-01-01T00:00:00+00:00"), 0)
        self.assertGreater(mt.parse_iso_to_ts("1767225600"), 0)
        self.assertEqual(mt.parse_iso_to_ts("not-a-date"), 0.0)
        self.assertEqual(mt.parse_iso_to_ts(""), 0.0)


class TagStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.gallery = _make_gallery(self.root)
        self.store = self.gallery.tags

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_set_get_and_clear(self) -> None:
        self.assertEqual(self.store.set_asset_tags("a1", ["夏日", "海报"]), ["夏日", "海报"])
        self.assertEqual(self.store.get("a1"), ["夏日", "海报"])
        self.assertEqual(self.store.set_asset_tags("a1", []), [])
        self.assertEqual(self.store.get("a1"), [])

    def test_bulk_add_and_remove(self) -> None:
        result = self.store.bulk_update(["a1", "a2"], add=["精选"])
        self.assertEqual(result["affected"], 2)
        self.assertEqual(self.store.get("a1"), ["精选"])
        self.store.bulk_update(["a1"], add=["海报"])
        self.assertEqual(self.store.get("a1"), ["精选", "海报"])
        removed = self.store.bulk_update(["a1", "a2"], remove=["精选"])
        self.assertEqual(removed["affected"], 2)
        self.assertEqual(self.store.get("a1"), ["海报"])
        self.assertEqual(self.store.get("a2"), [])

    def test_bulk_requires_tags_and_ids(self) -> None:
        with self.assertRaises(ValueError):
            self.store.bulk_update([], add=["x"])
        with self.assertRaises(ValueError):
            self.store.bulk_update(["a1"])

    def test_all_tags_counts_and_sorting(self) -> None:
        self.store.bulk_update(["a1", "a2", "a3"], add=["热门"])
        self.store.bulk_update(["a1"], add=["冷门"])
        tags = {row["name"]: row["count"] for row in self.store.all_tags()}
        self.assertEqual(tags["热门"], 3)
        self.assertEqual(tags["冷门"], 1)
        self.assertEqual(self.store.all_tags()[0]["name"], "热门")

    def test_rename_merges_into_existing_tag(self) -> None:
        self.store.bulk_update(["a1"], add=["旧名"])
        self.store.bulk_update(["a2"], add=["新名"])
        result = self.store.rename_tag("旧名", "新名")
        self.assertEqual(result["affected"], 1)
        self.assertEqual(self.store.get("a1"), ["新名"])
        self.assertEqual(len([row for row in self.store.all_tags() if row["name"] == "新名"]), 1)

    def test_delete_tag_everywhere(self) -> None:
        self.store.bulk_update(["a1", "a2"], add=["临时"])
        result = self.store.delete_tag("临时")
        self.assertEqual(result["affected"], 2)
        self.assertEqual(self.store.get("a1"), [])

    def test_filter_ids_any_all(self) -> None:
        self.store.bulk_update(["a1"], add=["蓝天"])
        self.store.bulk_update(["a2"], add=["蓝天", "海洋"])
        self.assertEqual(self.store.filter_ids(["蓝天"], "any"), {"a1", "a2"})
        self.assertEqual(self.store.filter_ids(["蓝天", "海洋"], "all"), {"a2"})
        self.assertIsNone(self.store.filter_ids([], "any"))

    def test_migrate_and_drop(self) -> None:
        self.store.set_asset_tags("old-id", ["保留"])
        self.assertEqual(self.store.migrate_ids({"old-id": "new-id"}), 1)
        self.assertEqual(self.store.get("new-id"), ["保留"])
        self.assertEqual(self.store.get("old-id"), [])
        self.assertEqual(self.store.drop(["new-id"]), 1)
        self.assertEqual(self.store.get("new-id"), [])

    def test_prune_removes_unknown(self) -> None:
        self.store.bulk_update(["a1", "a2"], add=["x"])
        self.assertEqual(self.store.prune(["a1"]), 1)
        self.assertEqual(self.store.get("a2"), [])

    def test_persistence_across_instances(self) -> None:
        self.store.set_asset_tags("a1", ["持久化"])
        reloaded = _make_gallery(self.root)
        self.assertEqual(reloaded.tags.get("a1"), ["持久化"])

    def test_invalid_asset_id_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.store.set_asset_tags("../../etc/passwd", ["x"])


class GalleryFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.gallery = _make_gallery(self.root)
        _write_asset(self.gallery, "sunset.png", model="seedream-5.5", prompt="金色沙漠日落 暖色")
        _write_asset(self.gallery, "cat.png", model="seedream-5.5", prompt="窗边的绿植 小猫")
        _write_asset(self.gallery, "city.png", model="gemini-3-pro-image-preview", prompt="赛博朋克 城市 夜景")
        _write_asset(self.gallery, "clip.mp4", model="seedance2.5", prompt="白鹭 芦苇", media_type="video")
        self.ids = {
            name: _asset_id(self.gallery, name)
            for name in ("sunset.png", "cat.png", "city.png", "clip.mp4")
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_page_includes_tags_and_explain(self) -> None:
        self.gallery.tags.set_asset_tags(self.ids["sunset.png"], ["日落"])
        page = self.gallery.page(0, 10)
        self.assertEqual(page["total"], 4)
        self.assertIn("explain", page)
        self.assertEqual(page["explain"]["matched"], 4)
        self.assertEqual(page["explain"]["scanned"], 4)
        item = next(row for row in page["items"] if row["id"] == self.ids["sunset.png"])
        self.assertEqual(item["tags"], ["日落"])

    def test_filter_by_tag_any_and_all(self) -> None:
        self.gallery.tags.set_asset_tags(self.ids["sunset.png"], ["日落", "沙漠"])
        self.gallery.tags.set_asset_tags(self.ids["cat.png"], ["日落"])
        any_page = self.gallery.page(0, 10, tags=["日落"], tag_mode="any")
        self.assertEqual(any_page["total"], 2)
        all_page = self.gallery.page(0, 10, tags=["日落", "沙漠"], tag_mode="all")
        self.assertEqual(all_page["total"], 1)
        self.assertEqual(all_page["items"][0]["id"], self.ids["sunset.png"])
        self.assertIn("标签", all_page["explain"]["summary"])

    def test_filter_by_model(self) -> None:
        page = self.gallery.page(0, 10, models=["seedream-5.5"])
        self.assertEqual(page["total"], 2)
        self.assertTrue(all(row["model"] == "seedream-5.5" for row in page["items"]))

    def test_combined_filters(self) -> None:
        self.gallery.tags.set_asset_tags(self.ids["cat.png"], ["精选"])
        self.gallery.tags.set_asset_tags(self.ids["sunset.png"], ["精选"])
        page = self.gallery.page(0, 10, keyword="绿植", models=["seedream-5.5"], tags=["精选"])
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["id"], self.ids["cat.png"])
        applied_keys = {item["key"] for item in page["explain"]["applied"]}
        self.assertEqual(applied_keys, {"keyword", "tags", "models"})

    def test_date_range_filter(self) -> None:
        now = time.time()
        future = self.gallery.page(0, 10, created_after=now + 3600)
        self.assertEqual(future["total"], 0)
        past = self.gallery.page(0, 10, created_before=now + 3600)
        self.assertEqual(past["total"], 4)

    def test_media_and_starred_filters_still_work(self) -> None:
        self.gallery.action({"action": "star", "ids": [self.ids["city.png"]]})
        video_page = self.gallery.page(0, 10, media_type="video")
        self.assertEqual(video_page["total"], 1)
        starred_page = self.gallery.page(0, 10, starred_only=True)
        self.assertEqual(starred_page["total"], 1)
        self.assertEqual(starred_page["items"][0]["id"], self.ids["city.png"])

    def test_keyword_matches_tag_name(self) -> None:
        self.gallery.tags.set_asset_tags(self.ids["city.png"], ["霓虹港风"])
        page = self.gallery.page(0, 10, keyword="霓虹港风")
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["id"], self.ids["city.png"])

    def test_facets_shape(self) -> None:
        self.gallery.tags.set_asset_tags(self.ids["cat.png"], ["精选"])
        facets = self.gallery.facets()
        self.assertEqual(facets["total"], 4)
        self.assertEqual(facets["image_count"], 3)
        self.assertEqual(facets["video_count"], 1)
        self.assertEqual(facets["tagged_count"], 1)
        models = {row["name"]: row["count"] for row in facets["models"]}
        self.assertEqual(models["seedream-5.5"], 2)
        self.assertEqual(len(facets["tags"]), 1)

    def test_similar_returns_explainable_candidates(self) -> None:
        self.gallery.tags.set_asset_tags(self.ids["cat.png"], ["室内"])
        self.gallery.tags.set_asset_tags(self.ids["sunset.png"], ["室内"])
        result = self.gallery.similar(self.ids["cat.png"])
        self.assertEqual(result["target"]["id"], self.ids["cat.png"])
        self.assertTrue(result["items"])
        top = result["items"][0]
        self.assertIn("score", top)
        self.assertTrue(top["reasons"])
        self.assertNotEqual(top["id"], self.ids["cat.png"])
        self.assertIn("不代表视觉相似", result["basis"])
        # 不同模型、无共享标签、提示词无重合的作品不应入选
        ids = {row["id"] for row in result["items"]}
        self.assertNotIn(self.ids["city.png"], ids)

    def test_similar_unknown_asset(self) -> None:
        with self.assertRaises(ValueError):
            self.gallery.similar("does-not-exist")

    def test_move_migrates_tags(self) -> None:
        original = self.ids["sunset.png"]
        self.gallery.tags.set_asset_tags(original, ["要保留"])
        created = self.gallery.mutate_projects({"action": "create", "name": "Proj X"})
        project = created["created"]
        moved = self.gallery.action(
            {"action": "move_project", "ids": [original], "project_id": project["id"]}
        )
        self.assertEqual(moved["affected"], 1)
        new_id = _asset_id(self.gallery, f"{project['dir_name']}/sunset.png")
        self.assertNotEqual(new_id, original)
        self.assertEqual(self.gallery.tags.get(new_id), ["要保留"])
        self.assertEqual(self.gallery.tags.get(original), [])

    def test_delete_drops_tags(self) -> None:
        target = self.ids["clip.mp4"]
        self.gallery.tags.set_asset_tags(target, ["删除我"])
        self.gallery.action({"action": "delete", "ids": [target]})
        self.assertEqual(self.gallery.tags.get(target), [])

    def test_tag_store_survives_json_corruption(self) -> None:
        self.gallery.tags.path.write_text("{not json", encoding="utf-8")
        reloaded = _make_gallery(self.root)
        self.assertEqual(reloaded.tags.get("anything"), [])
        reloaded.tags.set_asset_tags("a1", ["x"])
        self.assertEqual(reloaded.tags.get("a1"), ["x"])


class FilterParsingTests(unittest.TestCase):
    def test_parse_query_values(self) -> None:
        query = {
            "keyword": ["日落"],
            "media_type": ["video"],
            "tags": ["日落,沙漠"],
            "models": ["seedance2.5"],
            "starred": ["1"],
            "tag_mode": ["all"],
            "created_after": ["2026-01-01"],
        }
        parsed = mt.parse_filter_request({}, lambda key, default: query.get(key, default))
        self.assertEqual(parsed["keyword"], "日落")
        self.assertEqual(parsed["media_type"], "video")
        self.assertEqual(parsed["tags"], ["日落", "沙漠"])
        self.assertEqual(parsed["models"], ["seedance2.5"])
        self.assertTrue(parsed["starred_only"])
        self.assertEqual(parsed["tag_mode"], "all")
        self.assertGreater(parsed["created_after"], 0)

    def test_parse_rejects_bad_enum_values(self) -> None:
        parsed = mt.parse_filter_request({}, lambda key, default: [{"media_type": "audio", "tag_mode": "weird"}.get(key, "")])
        self.assertEqual(parsed["media_type"], "all")
        self.assertEqual(parsed["tag_mode"], "any")

    def test_describe_filters_explains_every_condition(self) -> None:
        filters = {
            "keyword": "绿植",
            "media_type": "image",
            "project_id": "summer",
            "tags": ["精选", "室内"],
            "tag_mode": "all",
            "models": ["seedream-5.5"],
            "starred_only": True,
            "created_after": 1767225600,
            "created_before": 0,
        }
        explain = mt.describe_filters(filters, matched=3, scanned=10)
        self.assertEqual(explain["matched"], 3)
        self.assertEqual(explain["scanned"], 10)
        self.assertEqual(len(explain["applied"]), 7)
        self.assertIn("同时包含", explain["summary"])
        self.assertTrue(explain["notes"])

    def test_describe_without_filters(self) -> None:
        explain = mt.describe_filters({"media_type": "all", "project_id": "all"}, matched=4, scanned=4)
        self.assertEqual(explain["applied"], [])
        self.assertEqual(explain["summary"], "未应用任何筛选")


class GalleryTagHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        from prompt_studio import (
            AppServer,
            EphemeralRefStore,
            Jobs,
            Library,
            ManagedGallery,
            Settings,
            fallback_model_kind,
            image_mime,
            probe_connection_models,
        )
        from auth_db import AuthDB
        from user_workspace import UserWorkspaceManager
        from test_auth_and_admin import _Client

        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.auth_db = AuthDB(root / "data")
        lib = Library(
            storage_path=root / "data" / "prompts" / "my-prompts.json",
            covers_dir=root / "data" / "prompts" / "prompt-covers",
        )
        ws_mgr = UserWorkspaceManager(
            self.auth_db,
            library=lib,
            ephemeral_refs=EphemeralRefStore(),
            gallery_factory=lambda db_, uid, out_dir: ManagedGallery(db_, uid, out_dir),
            jobs_factory=lambda gal, st, eph: Jobs(gal, st, ephemeral_refs=eph),
            probe_models_fn=probe_connection_models,
            fallback_model_kind_fn=fallback_model_kind,
            image_mime_fn=image_mime,
            search_prompts_fn=lambda k, c, l: [],
        )
        legacy_out = root / "legacy_out"
        legacy_out.mkdir(parents=True, exist_ok=True)
        legacy_settings = Settings(root / "legacy_settings.json")
        legacy_gal = Gallery(legacy_out)
        self.server = AppServer(
            ("127.0.0.1", 0),
            lib,
            legacy_settings,
            legacy_gal,
            Jobs(legacy_gal, legacy_settings),
            "test-token",
            {"source": "default", "locked": False, "default_path": legacy_out},
            auth_db=self.auth_db,
            workspace_manager=ws_mgr,
            allow_any_host=False,
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = _Client(f"http://127.0.0.1:{self.server.server_address[1]}")
        status, payload = self.client.post_json(
            "/api/auth/setup", {"username": "admin_tags", "password": "AdminPassword#99"}
        )
        self.assertEqual(status, 201, payload)
        self.ws = ws_mgr.for_user(payload["user"]["id"])
        _write_asset(self.ws.gallery, "alpha.png", model="seedream-5.5", prompt="窗边的绿植")
        _write_asset(self.ws.gallery, "beta.png", model="seedream-5.5", prompt="金色沙漠日落")
        self.alpha = _asset_id(self.ws.gallery, "alpha.png")
        self.beta = _asset_id(self.ws.gallery, "beta.png")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def test_tag_lifecycle_over_http(self) -> None:
        status, page = self.client.get_json("/api/gallery?limit=10")
        self.assertEqual(status, 200, page)
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["explain"]["matched"], 2)

        status, created = self.client.post_json(
            "/api/gallery/tags", {"action": "add", "ids": [self.alpha, self.beta], "tags": ["精选"]}
        )
        self.assertEqual(status, 200, created)
        self.assertEqual(created["affected"], 2)
        self.assertEqual(created["tagged_count"], 2)

        status, filtered = self.client.get_json(f"/api/gallery?limit=10&tags={quote('精选')}")
        self.assertEqual(status, 200)
        self.assertEqual(filtered["total"], 2)
        self.assertIn("精选", filtered["explain"]["summary"])

        status, renamed = self.client.post_json(
            "/api/gallery/tags", {"action": "rename", "from": "精选", "to": "主推"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(renamed["affected"], 2)

        status, facets = self.client.get_json("/api/gallery/facets")
        self.assertEqual(status, 200)
        self.assertEqual([row["name"] for row in facets["tags"]], ["主推"])

        status, similar = self.client.get_json(f"/api/gallery/similar?id={self.alpha}")
        self.assertEqual(status, 200)
        self.assertEqual(similar["target"]["id"], self.alpha)

        status, removed = self.client.post_json(
            "/api/gallery/tags", {"action": "delete_tag", "tag": "主推"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(removed["affected"], 2)

    def test_tag_writes_require_csrf_and_validate(self) -> None:
        status, _ = self.client.post_json(
            "/api/gallery/tags",
            {"action": "add", "ids": [self.alpha], "tags": ["x"]},
            include_csrf=False,
        )
        self.assertEqual(status, 403)

        status, err = self.client.post_json("/api/gallery/tags", {"action": "add", "ids": [], "tags": ["x"]})
        self.assertEqual(status, 400)
        self.assertIn("选择作品", err["error"])

        status, err = self.client.post_json("/api/gallery/tags", {"action": "bogus"})
        self.assertEqual(status, 400)
        self.assertIn("不支持", err["error"])

    def test_gallery_filter_validation(self) -> None:
        status, err = self.client.get_json("/api/gallery?limit=999")
        self.assertEqual(status, 400)
        self.assertIn("error", err)

    def test_move_and_delete_keep_tag_integrity(self) -> None:
        self.client.post_json("/api/gallery/tags", {"action": "add", "ids": [self.alpha], "tags": ["要保留"]})
        status, project = self.client.post_json("/api/projects", {"action": "create", "name": "标签迁移项目"})
        self.assertEqual(status, 200, project)
        created = project["created"]
        status, moved = self.client.post_json(
            "/api/gallery/action",
            {"action": "move_project", "ids": [self.alpha], "project_id": created["id"]},
        )
        self.assertEqual(status, 200, moved)
        self.assertEqual(moved["affected"], 1)
        new_id = _asset_id(self.ws.gallery, f"{created['dir_name']}/alpha.png")
        self.assertEqual(self.ws.gallery.tags.get(new_id), ["要保留"])

        status, _ = self.client.post_json("/api/gallery/action", {"action": "delete", "ids": [new_id]})
        self.assertEqual(status, 200)
        self.assertEqual(self.ws.gallery.tags.get(new_id), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
