"""接口分组（detected_groups）持久化回归测试。

背景：多用户部署下 `EncryptedUserSettings` 曾把 `detected_groups` 硬编码成空列表，
导致「刷新模型」探测到的接口分组永远存不下来，模型下拉只能退化成密钥昵称分组。
这组测试锁住"探测 → 落库 → 读回 → 下拉分组"这条链路。
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from auth_db import AuthDB  # noqa: E402
from user_workspace import EncryptedUserSettings  # noqa: E402


def _settings(db: AuthDB, user_id: str) -> EncryptedUserSettings:
    return EncryptedUserSettings(
        db,
        user_id,
        probe_models_fn=lambda *args, **kwargs: {"models": [], "video_models": [], "chat_models": [], "all_models": [], "detected_groups": []},
        fallback_model_kind_fn=lambda model: "image",
    )


class DetectedGroupsPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = AuthDB(Path(self._tmp.name) / "data")
        admin = self.db.setup_initial_admin("admin_groups", "AdminPassword#99")
        self.user_id = admin["id"]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_upsert_persists_and_reads_back(self) -> None:
        self.db.upsert_user_connection(
            self.user_id,
            "c1",
            name="香蕉",
            base_url="https://app.22codex.xyz",
            default_model="seedream-5.5",
            models=["seedream-5.5", "gpt-image-2"],
            models_synced_at="2026-01-01T00:00:00+00:00",
            raw_api_key="sk-test1234567890abcd",
            make_active=True,
            detected_groups=["香蕉", "Seedream官方"],
        )
        rows = self.db.list_user_connections(self.user_id)
        self.assertEqual(rows[0]["detected_groups"], ["香蕉", "Seedream官方"])

        snapshot = _settings(self.db, self.user_id).snapshot()
        conn = snapshot["connections"][0]
        self.assertEqual(conn["detected_groups"], ["香蕉", "Seedream官方"])
        self.assertEqual(conn["name"], "香蕉")

    def test_groups_survive_unrelated_update(self) -> None:
        self.db.upsert_user_connection(
            self.user_id, "c1", name="A", base_url="https://app.22codex.xyz",
            default_model="seedream-5.5", models=["seedream-5.5"],
            models_synced_at="2026-01-01T00:00:00+00:00",
            raw_api_key="sk-test1234567890abcd", detected_groups=["分组甲"],
        )
        # 再次 upsert 时不传 detected_groups → 必须保留旧值，而不是被清空
        self.db.upsert_user_connection(
            self.user_id, "c1", name="A2", base_url="https://app.22codex.xyz",
            default_model="seedream-5.5", models=["seedream-5.5"],
            models_synced_at="2026-02-01T00:00:00+00:00",
        )
        rows = self.db.list_user_connections(self.user_id)
        self.assertEqual(rows[0]["name"], "A2")
        self.assertEqual(rows[0]["detected_groups"], ["分组甲"])

    def test_explicit_empty_list_clears(self) -> None:
        self.db.upsert_user_connection(
            self.user_id, "c1", name="A", base_url="https://app.22codex.xyz",
            default_model="seedream-5.5", models=["seedream-5.5"],
            models_synced_at="2026-01-01T00:00:00+00:00",
            raw_api_key="sk-test1234567890abcd", detected_groups=["分组甲"],
        )
        self.db.upsert_user_connection(
            self.user_id, "c1", name="A", base_url="https://app.22codex.xyz",
            default_model="seedream-5.5", models=["seedream-5.5"],
            models_synced_at="2026-02-01T00:00:00+00:00", detected_groups=[],
        )
        self.assertEqual(self.db.list_user_connections(self.user_id)[0]["detected_groups"], [])

    def test_payload_groups_normalised_and_capped(self) -> None:
        settings = _settings(self.db, self.user_id)
        groups = settings._detected_groups(["  香蕉  ", "香蕉", "", "Seedream官方"])
        self.assertEqual(groups, ["香蕉", "Seedream官方"])
        self.assertIsNone(settings._detected_groups("not-a-list"))
        self.assertGreaterEqual(len(settings._detected_groups([f"g{i}" for i in range(40)]) or []), 1)
        self.assertLessEqual(len(settings._detected_groups([f"g{i}" for i in range(40)]) or []), 20)

    def test_old_database_gets_column_migrated(self) -> None:
        """老库没有 detected_groups_json 列时，重新打开必须自动补列而不是报错。"""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True)
            db_path = data_dir / "studio.db"
            raw = sqlite3.connect(str(db_path))
            raw.executescript(
                """
                CREATE TABLE user_connections (
                    id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    default_model TEXT NOT NULL,
                    models_json TEXT NOT NULL DEFAULT '[]',
                    models_synced_at TEXT NOT NULL DEFAULT '',
                    api_key_enc TEXT NOT NULL DEFAULT '',
                    key_hint TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, id)
                );
                """
            )
            raw.commit()
            raw.close()

            db = AuthDB(data_dir)
            admin = db.setup_initial_admin("admin_legacy", "AdminPassword#99")
            db.upsert_user_connection(
                admin["id"], "c1", name="老库", base_url="https://app.22codex.xyz",
                default_model="seedream-5.5", models=["seedream-5.5"],
                models_synced_at="2026-01-01T00:00:00+00:00",
                detected_groups=["迁移后分组"],
            )
            rows = db.list_user_connections(admin["id"])
            self.assertEqual(rows[0]["detected_groups"], ["迁移后分组"])

    def test_snapshot_defaults_to_empty_before_first_refresh(self) -> None:
        self.db.upsert_user_connection(
            self.user_id, "c1", name="新密钥", base_url="https://app.22codex.xyz",
            default_model="seedream-5.5", models=["seedream-5.5"],
            models_synced_at="", raw_api_key="sk-test1234567890abcd",
        )
        conn = _settings(self.db, self.user_id).snapshot()["connections"][0]
        self.assertEqual(conn["detected_groups"], [])


class ModelScopeTests(unittest.TestCase):
    """密钥用途（auto/image/video/all）决定它出现在图片页还是视频页的模型下拉。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = AuthDB(Path(self._tmp.name) / "data")
        self.user_id = self.db.setup_initial_admin("admin_scope", "AdminPassword#99")["id"]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _save(self, **kwargs) -> None:
        payload = {
            "name": "香蕉",
            "models": ["seedream-5.5"],
            "models_synced_at": "2026-01-01T00:00:00+00:00",
        }
        payload.update(kwargs)
        self.db.upsert_user_connection(
            self.user_id,
            "c1",
            base_url="https://app.22codex.xyz",
            default_model="seedream-5.5",
            **payload,
        )

    def test_scope_persists_and_reads_back(self) -> None:
        self._save(raw_api_key="sk-test1234567890abcd", model_scope="video")
        self.assertEqual(self.db.list_user_connections(self.user_id)[0]["model_scope"], "video")
        conn = _settings(self.db, self.user_id).snapshot()["connections"][0]
        self.assertEqual(conn["model_scope"], "video")

    def test_scope_defaults_to_auto(self) -> None:
        self._save(raw_api_key="sk-test1234567890abcd")
        self.assertEqual(self.db.list_user_connections(self.user_id)[0]["model_scope"], "auto")

    def test_scope_survives_unrelated_update(self) -> None:
        self._save(raw_api_key="sk-test1234567890abcd", model_scope="image")
        self._save(name="改个名")
        row = self.db.list_user_connections(self.user_id)[0]
        self.assertEqual(row["name"], "改个名")
        self.assertEqual(row["model_scope"], "image")

    def test_invalid_scope_normalises_to_auto(self) -> None:
        self._save(raw_api_key="sk-test1234567890abcd", model_scope="banana")
        self.assertEqual(self.db.list_user_connections(self.user_id)[0]["model_scope"], "auto")

    def test_scope_normaliser(self) -> None:
        settings = _settings(self.db, self.user_id)
        self.assertEqual(settings._model_scope("IMAGE"), "image")
        self.assertEqual(settings._model_scope(" video "), "video")
        self.assertEqual(settings._model_scope("audio"), "audio")
        self.assertEqual(settings._model_scope("chat"), "chat")
        self.assertEqual(settings._model_scope("image_video"), "image_video")
        self.assertEqual(settings._model_scope("all"), "all")
        self.assertEqual(settings._model_scope("weird"), "auto")
        self.assertIsNone(settings._model_scope(None))
        self.assertIsNone(settings._model_scope(""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
