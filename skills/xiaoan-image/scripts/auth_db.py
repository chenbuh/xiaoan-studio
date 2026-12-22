"""SQLite WAL data store for multi-user auth, encrypted user connections, prompt review, retention cleanup, and admin console."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from media_store import S3MediaStore
from typing import Any

from connection_store import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    clean,
    unprotect_local_secret,
    validate_api_key,
    validate_base_url,
)
from cover_optimizer import optimize_cover_image
from oauth_client import derive_oauth_endpoints, validate_oauth_url
from security_crypto import CaptchaStore, KeyMaterial, RateLimiter

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS

DEFAULT_SYSTEM_SETTINGS: dict[str, Any] = {
    "site_title": "小安工作台",
    "announcement": "",
    "registration_mode": "open",  # open | invite | closed
    "captcha_on_register": True,
    "captcha_on_login_failures": 3,
    "default_image_retention_days": 2,
    "default_video_retention_days": 2,
    "cleanup_starred_assets": True,
    "cleanup_interval_minutes": 60,
    "default_storage_quota_mb": 2048,
    "max_user_concurrency": 2,
    # 任务中心（阶段 1）：按模型 / 连接配置的并发上限与自动重试次数
    "max_job_concurrency": 4,
    "max_model_concurrency": 2,
    "max_connection_concurrency": 2,
    "job_retry_max_attempts": 3,
    "oauth_enabled": False,
    "oauth_provider_name": "小安主站",
    "oauth_base_url": "https://app.22codex.xyz/oauth2",
    "oauth_authorize_url": "",
    "oauth_token_url": "",
    "oauth_userinfo_url": "",
    "oauth_quota_url": "",
    "oauth_tokens_url": "",
    "oauth_token_reveal_url": "",
    "oauth_client_id": "",
    "oauth_scopes": "profile quota tokens",
    "oauth_auto_register": True,
    "oauth_allow_token_sync": True,
    "oauth_only_login": False,
    "oauth_topup_url": "https://app.22codex.xyz/console/topup",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_list(raw: object, limit: int = 20) -> list[str]:
    """Decode a JSON string column that is expected to hold a list of short strings."""
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [clean(item)[:60] for item in parsed if clean(item)][:limit]


def file_sha256_id(output_root: Path, path: Path) -> str:
    relative = path.resolve().relative_to(output_root.resolve()).as_posix()
    return hashlib.sha256(relative.encode("utf-8")).hexdigest()[:16]


class AuthDB:
    """Thread-safe SQLite store backing auth, encrypted settings, prompt review, cleanup, and audit logs."""

    SESSION_TTL_SECONDS = 7 * 86400
    OAUTH_LINK_TTL = 600

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "studio.db"
        self.submissions_dir = self.data_dir / "submissions"
        self.submissions_dir.mkdir(parents=True, exist_ok=True)
        self.users_dir = self.data_dir / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.crypto = KeyMaterial(self.data_dir)
        self.captchas = CaptchaStore(self.crypto)
        self.rate_limiter = RateLimiter()
        self._lock = threading.RLock()
        self._init_schema()
        # 阶段 4：团队协作与提示词版本 / 审核历史（独立模块，复用同一 SQLite 连接）
        from team_store import TeamStore

        self.teams = TeamStore(self)
        self.teams._ensure_schema()
        self._bootstrap_env_admin_if_needed()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    username_lower TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
                    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
                    storage_quota_mb INTEGER,
                    image_retention_days INTEGER,
                    video_retention_days INTEGER,
                    exempt_cleanup INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    expires_at REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

                CREATE TABLE IF NOT EXISTS user_connections (
                    id TEXT NOT NULL,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    default_model TEXT NOT NULL,
                    models_json TEXT NOT NULL DEFAULT '[]',
                    models_synced_at TEXT NOT NULL DEFAULT '',
                    detected_groups_json TEXT NOT NULL DEFAULT '[]',
                    model_scope TEXT NOT NULL DEFAULT 'auto',
                    api_key_enc TEXT NOT NULL DEFAULT '',
                    key_hint TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, id)
                );

                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    auto_route_groups INTEGER NOT NULL DEFAULT 1,
                    preferences_json TEXT NOT NULL DEFAULT '{}',
                    cli_agent_paths_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS media_assets (
                    id TEXT NOT NULL,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL DEFAULT 'default',
                    media_type TEXT NOT NULL CHECK (media_type IN ('image', 'video')),
                    rel_path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    bytes INTEGER NOT NULL DEFAULT 0,
                    starred INTEGER NOT NULL DEFAULT 0,
                    keep_forever INTEGER NOT NULL DEFAULT 0,
                    job_id TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    created_ts REAL NOT NULL,
                    PRIMARY KEY (user_id, id)
                );
                CREATE INDEX IF NOT EXISTS idx_media_created ON media_assets(user_id, media_type, created_ts);

                CREATE TABLE IF NOT EXISTS prompt_submissions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    username TEXT NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL,
                    aspect_ratio TEXT NOT NULL DEFAULT '',
                    image_model TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    reference_image_urls_json TEXT NOT NULL DEFAULT '[]',
                    staged_cover_rel TEXT NOT NULL DEFAULT '',
                    source_asset_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'withdrawn')),
                    review_note TEXT NOT NULL DEFAULT '',
                    reviewed_by TEXT NOT NULL DEFAULT '',
                    reviewed_at TEXT NOT NULL DEFAULT '',
                    published_prompt_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_submissions_status ON prompt_submissions(status, created_at);

                CREATE TABLE IF NOT EXISTS invite_codes (
                    code TEXT PRIMARY KEY,
                    max_uses INTEGER NOT NULL DEFAULT 1,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    expires_at TEXT NOT NULL DEFAULT '',
                    expires_ts REAL NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL DEFAULT '',
                    disabled INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS system_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cleanup_logs (
                    id TEXT PRIMARY KEY,
                    trigger_type TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL DEFAULT '',
                    deleted_images INTEGER NOT NULL DEFAULT 0,
                    deleted_videos INTEGER NOT NULL DEFAULT 0,
                    freed_bytes INTEGER NOT NULL DEFAULT 0,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id TEXT PRIMARY KEY,
                    actor_user_id TEXT NOT NULL DEFAULT '',
                    actor_username TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT '',
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);

                CREATE TABLE IF NOT EXISTS user_oauth_identities (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    remote_username TEXT NOT NULL DEFAULT '',
                    remote_display_name TEXT NOT NULL DEFAULT '',
                    remote_email TEXT NOT NULL DEFAULT '',
                    remote_group TEXT NOT NULL DEFAULT '',
                    access_token_enc TEXT NOT NULL DEFAULT '',
                    refresh_token_enc TEXT NOT NULL DEFAULT '',
                    token_expires_at REAL NOT NULL DEFAULT 0,
                    quota_json TEXT NOT NULL DEFAULT '{}',
                    quota_updated_at TEXT NOT NULL DEFAULT '',
                    bound_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(provider, subject),
                    UNIQUE(user_id, provider)
                );

                CREATE TABLE IF NOT EXISTS pending_oauth_links (
                    ticket_hash TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    payload_enc TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pending_oauth_expiry ON pending_oauth_links(expires_at);

                CREATE TABLE IF NOT EXISTS oauth_states (
                    state_hash TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    action TEXT NOT NULL,
                    bind_user_id TEXT NOT NULL DEFAULT '',
                    code_verifier_enc TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                """
            )
            # Incremental schema upgrades for existing databases
            user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            for col_sql in (
                ("display_name", "TEXT NOT NULL DEFAULT ''"),
                ("avatar_rel", "TEXT NOT NULL DEFAULT ''"),
                ("bio", "TEXT NOT NULL DEFAULT ''"),
                ("email", "TEXT NOT NULL DEFAULT ''"),
                ("auth_source", "TEXT NOT NULL DEFAULT 'local'"),
                ("has_local_password", "INTEGER NOT NULL DEFAULT 1"),
            ):
                if col_sql[0] not in user_cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col_sql[0]} {col_sql[1]}")

            conn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_connections)").fetchall()}
            for col_sql in (
                ("remote_token_id", "TEXT NOT NULL DEFAULT ''"),
                ("remote_group", "TEXT NOT NULL DEFAULT ''"),
                ("remote_remain_quota", "INTEGER"),
                ("remote_unlimited_quota", "INTEGER NOT NULL DEFAULT 0"),
                # 「刷新模型」拿到的接口分组必须落库，否则下拉只能退化成密钥昵称分组
                ("detected_groups_json", "TEXT NOT NULL DEFAULT '[]'"),
                # 每个密钥的用途（auto / image / video / all），决定它出现在哪一页的模型下拉
                ("model_scope", "TEXT NOT NULL DEFAULT 'auto'"),
            ):
                if col_sql[0] not in conn_cols:
                    conn.execute(f"ALTER TABLE user_connections ADD COLUMN {col_sql[0]} {col_sql[1]}")

            now = now_iso()
            for key, value in DEFAULT_SYSTEM_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO system_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(value, ensure_ascii=False), now),
                )

    def _bootstrap_env_admin_if_needed(self) -> None:
        env_user = clean(os.environ.get("XIAOAN_ADMIN_USER", ""))
        env_pass = str(os.environ.get("XIAOAN_ADMIN_PASS", ""))
        if not env_user or not env_pass:
            return
        if self.has_any_user():
            return
        self.setup_initial_admin(env_user, env_pass)

    @staticmethod
    def _validate_username(raw: object) -> str:
        name = clean(raw)
        if not USERNAME_RE.fullmatch(name):
            raise ValueError("用户名须为 3–32 位字母、数字、下划线、点或连字符")
        return name

    def _csrf_for_token_hash(self, token_hash: str) -> str:
        return hmac.new(
            self.crypto.master_key,
            f"xiaoan-csrf-v1:{token_hash}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def has_any_user(self) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            return bool(row and row["cnt"] > 0)

    def get_system_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM system_settings").fetchall()
        merged = dict(DEFAULT_SYSTEM_SETTINGS)
        for row in rows:
            if row["key"] in DEFAULT_SYSTEM_SETTINGS:
                try:
                    merged[row["key"]] = json.loads(row["value_json"])
                except ValueError:
                    pass
        return merged

    def public_auth_status(self, client_ip: str = "", username: str = "") -> dict[str, Any]:
        settings = self.get_system_settings()
        initialized = self.has_any_user()
        fail_threshold = int(settings.get("captcha_on_login_failures", 3) or 0)
        require_login_captcha = False
        if fail_threshold > 0 and client_ip:
            # Never expose per-username failure counts to unauthenticated callers (prevents username enumeration).
            ip_fails, _ = self.rate_limiter.failure_state(f"login-ip:{client_ip}")
            require_login_captcha = ip_fails >= fail_threshold
        oauth_cfg = self.get_oauth_config(include_secret=False)
        return {
            "initialized": initialized,
            "site_title": str(settings.get("site_title") or "小安工作台"),
            "announcement": str(settings.get("announcement") or ""),
            "registration_mode": str(settings.get("registration_mode") or "open"),
            "captcha_on_register": bool(settings.get("captcha_on_register", True)),
            "captcha_on_login": require_login_captcha,
            "oauth_enabled": bool(oauth_cfg["oauth_enabled"] and oauth_cfg["oauth_client_id"] and oauth_cfg["has_client_secret"]),
            "oauth_provider_name": oauth_cfg["oauth_provider_name"],
            "oauth_only_login": bool(oauth_cfg["oauth_only_login"] and oauth_cfg["oauth_enabled"]),
        }

    def update_system_settings(self, actor: dict[str, Any], payload: dict[str, Any], ip: str = "") -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if "site_title" in payload:
            title = clean(payload["site_title"])[:48]
            if not title:
                raise ValueError("站点标题不能为空")
            updates["site_title"] = title
        if "announcement" in payload:
            updates["announcement"] = str(payload["announcement"] or "").strip()[:500]
        if "registration_mode" in payload:
            mode = clean(payload["registration_mode"]).lower()
            if mode not in {"open", "invite", "closed"}:
                raise ValueError("registration_mode 必须为 open / invite / closed")
            updates["registration_mode"] = mode
        if "captcha_on_register" in payload:
            updates["captcha_on_register"] = bool(payload["captcha_on_register"])
        if "captcha_on_login_failures" in payload:
            val = int(payload["captcha_on_login_failures"])
            if not 0 <= val <= 20:
                raise ValueError("登录验证码触发失败次数须在 0–20 之间")
            updates["captcha_on_login_failures"] = val
        for key in ("default_image_retention_days", "default_video_retention_days"):
            if key in payload:
                val = int(payload[key])
                if not 0 <= val <= 365:
                    raise ValueError("保留天数须在 0–365 之间（0 表示暂停自动清理）")
                updates[key] = val
        if "cleanup_starred_assets" in payload:
            updates["cleanup_starred_assets"] = bool(payload["cleanup_starred_assets"])
        if "cleanup_interval_minutes" in payload:
            val = int(payload["cleanup_interval_minutes"])
            if not 5 <= val <= 1440:
                raise ValueError("自动清理巡检周期须在 5–1440 分钟之间")
            updates["cleanup_interval_minutes"] = val
        if "default_storage_quota_mb" in payload:
            val = int(payload["default_storage_quota_mb"])
            if not 100 <= val <= 1024 * 1024:
                raise ValueError("默认存储配额须在 100–1048576 MB 之间")
            updates["default_storage_quota_mb"] = val
        if "max_user_concurrency" in payload:
            val = int(payload["max_user_concurrency"])
            if not 1 <= val <= 16:
                raise ValueError("普通用户最大并发数须在 1–16 之间")
            updates["max_user_concurrency"] = val
        for key, label in (
            ("max_job_concurrency", "管理员总并发上限"),
            ("max_model_concurrency", "管理员同模型并发上限"),
            ("max_connection_concurrency", "管理员同连接并发上限"),
        ):
            if key in payload:
                val = int(payload[key])
                if not 1 <= val <= 64:
                    raise ValueError(f"{label}须在 1–64 之间")
                updates[key] = val

        now = now_iso()
        with self._lock, self._connect() as conn:
            for k, v in updates.items():
                conn.execute(
                    "INSERT INTO system_settings(key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
        self.log_audit(actor["id"], actor["username"], "admin.settings.update", "system_settings", ip, updates)
        return self.get_system_settings()

    def _is_flag_true(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM system_settings WHERE key=?", (key,)).fetchone()
            if not row:
                return False
            try:
                return bool(json.loads(row["value_json"]))
            except ValueError:
                return False

    def _set_flag(self, key: str, val: Any) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO system_settings(key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (key, json.dumps(val, ensure_ascii=False), now_iso()),
            )

    def setup_initial_admin(
        self,
        username: object,
        password: object,
        *,
        legacy_gallery_dir: Path | None = None,
        legacy_settings_path: Path | None = None,
        legacy_prompt_cache: Path | None = None,
        legacy_prompt_covers: Path | None = None,
        library: Any = None,
        ip: str = "",
    ) -> dict[str, Any]:
        clean_name = self._validate_username(username)
        pw_hash = self.crypto.hash_password(str(password or ""))
        now = now_iso()
        user_id = f"u_{secrets.token_hex(8)}"
        with self._lock, self._connect() as conn:
            cnt_row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            if cnt_row and cnt_row["cnt"] > 0:
                raise ValueError("管理员已存在，请使用登录入口")
            conn.execute(
                "INSERT INTO users(id, username, username_lower, password_hash, role, status, exempt_cleanup, created_at, updated_at, last_login_at) "
                "VALUES (?, ?, ?, ?, 'admin', 'active', 1, ?, ?, ?)",
                (user_id, clean_name, clean_name.lower(), pw_hash, now, now, now),
            )
            conn.execute(
                "INSERT INTO user_preferences(user_id, auto_route_groups, preferences_json, cli_agent_paths_json, updated_at) VALUES (?, 1, '{}', '{}', ?)",
                (user_id, now),
            )
        migration_summary = self.migrate_legacy_data_to_admin(
            user_id,
            legacy_gallery_dir=legacy_gallery_dir,
            legacy_settings_path=legacy_settings_path,
            legacy_prompt_cache=legacy_prompt_cache,
            legacy_prompt_covers=legacy_prompt_covers,
            library=library,
        )
        self.log_audit(user_id, clean_name, "system.setup_admin", user_id, ip, migration_summary)
        return self.get_user_by_id(user_id)  # type: ignore[return-value]

    def migrate_legacy_data_to_admin(
        self,
        admin_id: str,
        *,
        legacy_gallery_dir: Path | None = None,
        legacy_settings_path: Path | None = None,
        legacy_prompt_cache: Path | None = None,
        legacy_prompt_covers: Path | None = None,
        library: Any = None,
    ) -> dict[str, Any]:
        if self._is_flag_true("legacy_migrated"):
            return {"migrated": False}
        summary: dict[str, Any] = {"migrated": True, "connections": 0, "media": 0, "prompts_copied": False}
        target_outputs = self.user_outputs_dir(admin_id)
        target_outputs.mkdir(parents=True, exist_ok=True)

        # 1. Migrate legacy outputs/prompt-studio -> data/users/<admin_id>/outputs (keep_forever=1)
        if legacy_gallery_dir and legacy_gallery_dir.expanduser().is_dir():
            src_root = legacy_gallery_dir.expanduser().resolve()
            if src_root != target_outputs.resolve():
                for src in src_root.rglob("*"):
                    if not src.is_file():
                        continue
                    rel = src.relative_to(src_root)
                    if rel.parts[:2] == (".xiaoan", "private"):
                        continue
                    dest = target_outputs / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        shutil.copy2(src, dest)
            summary["media"] = self.reindex_user_outputs(admin_id, force_keep_forever=True)

        # 2. Migrate legacy settings.json connections -> AES-256-GCM encrypted user_connections
        if legacy_settings_path and legacy_settings_path.expanduser().is_file():
            try:
                raw_settings = json.loads(legacy_settings_path.expanduser().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw_settings = {}
            if isinstance(raw_settings, dict):
                auto_route = raw_settings.get("auto_route_groups", True) is not False
                active_id = clean(raw_settings.get("active_connection_id"))
                raw_conns = raw_settings.get("connections") if isinstance(raw_settings.get("connections"), list) else []
                now = now_iso()
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE user_preferences SET auto_route_groups=?, updated_at=? WHERE user_id=?",
                        (1 if auto_route else 0, now, admin_id),
                    )
                    for idx, item in enumerate(raw_conns):
                        if not isinstance(item, dict):
                            continue
                        cid = clean(item.get("id")) or f"conn-{idx + 1}"
                        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", cid):
                            cid = f"conn-{secrets.token_hex(4)}"
                        name = clean(item.get("name"))[:60] or f"连接 {idx + 1}"
                        try:
                            base_url = validate_base_url(item.get("base_url") or DEFAULT_BASE_URL)
                        except ValueError:
                            base_url = DEFAULT_BASE_URL
                        default_model = clean(item.get("default_model")) or DEFAULT_MODEL
                        models = [clean(m) for m in (item.get("models") or []) if clean(m)][:400]
                        synced_at = clean(item.get("models_synced_at"))
                        raw_key = ""
                        if item.get("api_key_dpapi") or item.get("api_key_keybox"):
                            try:
                                raw_key = unprotect_local_secret(item)
                            except (OSError, ValueError):
                                raw_key = ""
                        elif item.get("api_key"):
                            raw_key = str(item["api_key"]).strip()
                        enc = self.crypto.encrypt_secret(raw_key, f"{admin_id}:{cid}") if raw_key else ""
                        hint = self.crypto.mask_api_key(raw_key) if raw_key else ""
                        is_active = 1 if (cid == active_id or (not active_id and idx == 0)) else 0
                        conn.execute(
                            "INSERT OR REPLACE INTO user_connections(id, user_id, name, base_url, default_model, models_json, models_synced_at, api_key_enc, key_hint, is_active, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (cid, admin_id, name, base_url, default_model, json.dumps(models, ensure_ascii=False), synced_at, enc, hint, is_active, now, now),
                        )
                        summary["connections"] += 1

        # 3. Migrate legacy prompt cache & covers -> global permanent library
        if library is not None:
            src_cache = legacy_prompt_cache.expanduser().resolve() if legacy_prompt_cache else None
            dst_cache = Path(getattr(library, "storage_path", getattr(library, "cache_path", ""))).expanduser().resolve()
            src_covers = legacy_prompt_covers.expanduser().resolve() if legacy_prompt_covers else None
            dst_covers = Path(getattr(library, "covers_dir", getattr(library, "cover_dir", ""))).expanduser().resolve()
            if src_covers and src_covers.is_dir() and dst_covers and src_covers != dst_covers:
                dst_covers.mkdir(parents=True, exist_ok=True)
                for f in src_covers.iterdir():
                    if f.is_file():
                        dest_f = dst_covers / f.name
                        if not dest_f.exists():
                            shutil.copy2(f, dest_f)
            if src_cache and src_cache.is_file() and str(dst_cache) and src_cache != dst_cache:
                try:
                    legacy_data = json.loads(src_cache.read_text(encoding="utf-8"))
                    legacy_items = legacy_data.get("items", []) if isinstance(legacy_data, dict) else []
                except (OSError, ValueError):
                    legacy_items = []
                if legacy_items:
                    dst_cache.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_cache, dst_cache)
                    summary["prompts_copied"] = True
            if hasattr(library, "load"):
                library.load()

        self._set_flag("legacy_migrated", True)
        return summary

    def user_outputs_dir(self, user_id: str) -> Path:
        if not re.fullmatch(r"u_[A-Za-z0-9_-]{4,40}", str(user_id or "")):
            raise ValueError("invalid user id")
        return (self.users_dir / user_id / "outputs").resolve()

    def reindex_user_outputs(self, user_id: str, *, force_keep_forever: bool = False) -> int:
        root = self.user_outputs_dir(user_id)
        if not root.is_dir():
            return 0
        user = self.get_user_by_id(user_id)
        is_admin = bool(user and user["role"] == "admin")
        starred_rel: set[str] = set()
        proj_path = root / ".xiaoan" / "projects.json"
        if proj_path.is_file():
            try:
                pdata = json.loads(proj_path.read_text(encoding="utf-8"))
                if isinstance(pdata, dict):
                    starred_rel = {clean(x) for x in (pdata.get("starred") or []) if clean(x)}
            except ValueError:
                pass
        count = 0
        with self._lock, self._connect() as conn:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                suffix = path.suffix.lower()
                if suffix not in MEDIA_EXTS:
                    continue
                rel_parts = path.relative_to(root).parts
                if rel_parts and rel_parts[0].startswith("."):
                    continue
                rel_posix = path.relative_to(root).as_posix()
                media_id = file_sha256_id(root, path)
                media_type = "video" if suffix in VIDEO_EXTS else "image"
                proj_id = rel_parts[0] if len(rel_parts) > 1 and rel_parts[0] != "default" else "default"
                st = path.stat()
                created_ts = st.st_mtime
                created_str = datetime.fromtimestamp(created_ts, tz=timezone.utc).isoformat(timespec="seconds")
                starred = 1 if (rel_posix in starred_rel or media_id in starred_rel) else 0
                keep = 1 if (force_keep_forever or is_admin) else 0
                conn.execute(
                    "INSERT OR IGNORE INTO media_assets(id, user_id, project_id, media_type, rel_path, name, bytes, starred, keep_forever, job_id, model, prompt, created_at, created_ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', ?, ?)",
                    (media_id, user_id, proj_id, media_type, rel_posix, path.name, st.st_size, starred, keep, created_str, created_ts),
                )
                count += 1
        return count

    def record_media_asset(
        self,
        *,
        user_id: str,
        asset_id: str,
        project_id: str,
        media_type: str,
        rel_path: str,
        name: str,
        size_bytes: int,
        job_id: str = "",
        model: str = "",
        prompt: str = "",
        starred: bool = False,
        keep_forever: bool | None = None,
    ) -> None:
        user = self.get_user_by_id(user_id)
        auto_keep = 1 if (keep_forever is True or (keep_forever is None and user and user["role"] == "admin")) else 0
        now_ts = time.time()
        now_str = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO media_assets(id, user_id, project_id, media_type, rel_path, name, bytes, starred, keep_forever, job_id, model, prompt, created_at, created_ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, id) DO UPDATE SET project_id=excluded.project_id, rel_path=excluded.rel_path, name=excluded.name, bytes=excluded.bytes, starred=excluded.starred",
                (
                    asset_id,
                    user_id,
                    clean(project_id) or "default",
                    "video" if media_type == "video" else "image",
                    rel_path,
                    name,
                    max(0, int(size_bytes)),
                    1 if starred else 0,
                    auto_keep,
                    clean(job_id),
                    clean(model),
                    str(prompt or "")[:300],
                    now_str,
                    now_ts,
                ),
            )

    def sync_asset_starred(self, user_id: str, asset_ids: list[str], starred: bool) -> None:
        if not asset_ids:
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                "UPDATE media_assets SET starred=? WHERE user_id=? AND id=?",
                [(1 if starred else 0, user_id, aid) for aid in asset_ids],
            )

    def sync_asset_moved(self, user_id: str, old_id: str, new_id: str, new_rel: str, new_project: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE media_assets SET id=?, rel_path=?, project_id=? WHERE user_id=? AND id=?",
                (new_id, new_rel, clean(new_project) or "default", user_id, old_id),
            )

    def delete_user_media_rows(self, user_id: str, asset_ids: list[str]) -> None:
        if not asset_ids:
            return
        with self._lock, self._connect() as conn:
            conn.executemany("DELETE FROM media_assets WHERE user_id=? AND id=?", [(user_id, aid) for aid in asset_ids])

    def check_user_quota(self, user_id: str, extra_bytes: int = 0) -> None:
        user = self.get_user_by_id(user_id)
        if not user or user["role"] == "admin":
            return
        settings = self.get_system_settings()
        quota_mb = user.get("storage_quota_mb")
        if quota_mb is None:
            quota_mb = int(settings.get("default_storage_quota_mb", 2048) or 2048)
        if quota_mb <= 0:
            return
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COALESCE(SUM(bytes), 0) AS total FROM media_assets WHERE user_id=?", (user_id,)).fetchone()
            used = int(row["total"] if row else 0)
        if used + max(0, extra_bytes) > quota_mb * 1024 * 1024:
            raise ValueError(f"已超过个人存储空间配额上限（{quota_mb} MiB），请先清理旧作品或联系管理员扩容")

    def register_user(
        self,
        *,
        username: object,
        password: object,
        invite_code: object = "",
        captcha_id: object = "",
        captcha_answer: object = "",
        ip: str = "",
        oauth_link: tuple[str, str] | None = None,
        use_oauth_profile: bool = False,
    ) -> dict[str, Any]:
        if not self.has_any_user():
            raise ValueError("系统尚未初始化管理员，请先完成管理员初始化")
        if not self.rate_limiter.allow(f"reg-ip:{ip}", 10, 600):
            raise ValueError("注册请求过于频繁，请稍后再试")
        settings = self.get_system_settings()
        reg_mode = str(settings.get("registration_mode") or "open")
        if reg_mode == "closed":
            raise ValueError("当前站点已关闭自助注册，请联系管理员开通账号")
        if settings.get("captcha_on_register", True):
            if not self.captchas.verify(str(captcha_id or ""), captcha_answer):
                raise ValueError("图形验证码错误或已过期，请刷新重试")

        if use_oauth_profile and not oauth_link:
            raise ValueError("请先完成主站授权")
        if not use_oauth_profile and settings.get("oauth_only_login"):
            raise ValueError("本站未开放账号密码注册")
        clean_name = "" if use_oauth_profile else self._validate_username(username)
        pw_hash = "" if use_oauth_profile else self.crypto.hash_password(str(password or ""))
        code = clean(invite_code).upper()
        now = now_iso()
        now_ts = time.time()
        user_id = f"u_{secrets.token_hex(8)}"

        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            pending = self._take_oauth_link(conn, *oauth_link) if oauth_link else None
            if use_oauth_profile:
                if not pending or not self.get_system_settings().get("oauth_auto_register"):
                    raise ValueError("管理员已关闭主站快捷注册")
                info = pending["userinfo"]
                clean_name = self._next_available_username(conn, info.get("username", ""), info["sub"])
            if reg_mode == "invite":
                if not code:
                    raise ValueError("当前仅开放邀请码注册，请填写邀请码")
                inv = conn.execute("SELECT * FROM invite_codes WHERE code=?", (code,)).fetchone()
                if not inv or inv["disabled"]:
                    raise ValueError("邀请码无效或已作废")
                if inv["expires_ts"] and inv["expires_ts"] <= now_ts:
                    raise ValueError("邀请码已过期")
                if inv["used_count"] >= inv["max_uses"]:
                    raise ValueError("邀请码已达到使用次数上限")

            dup = conn.execute("SELECT id FROM users WHERE username_lower=?", (clean_name.lower(),)).fetchone()
            if dup:
                raise ValueError("该用户名已被注册")

            conn.execute(
                "INSERT INTO users(id, username, username_lower, password_hash, role, status, exempt_cleanup, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'user', 'active', 0, ?, ?)",
                (user_id, clean_name, clean_name.lower(), pw_hash, now, now),
            )
            conn.execute(
                "INSERT INTO user_preferences(user_id, auto_route_groups, preferences_json, cli_agent_paths_json, updated_at) VALUES (?, 1, '{}', '{}', ?)",
                (user_id, now),
            )
            if pending:
                if use_oauth_profile:
                    conn.execute("UPDATE users SET has_local_password=0 WHERE id=?", (user_id,))
                self._apply_oauth_identity(conn, **pending, action="bind", bind_user_id=user_id)
            if reg_mode == "invite" and code:
                cur = conn.execute(
                    "UPDATE invite_codes SET used_count = used_count + 1 WHERE code=? AND disabled=0 AND used_count < max_uses",
                    (code,),
                )
                if cur.rowcount != 1:
                    raise ValueError("邀请码已被用完")

        self.user_outputs_dir(user_id).mkdir(parents=True, exist_ok=True)
        self.log_audit(user_id, clean_name, "auth.oauth_register" if pending else "auth.register",
                       user_id, ip, {"mode": reg_mode, "invite": bool(code)})
        return self.get_user_by_id(user_id)  # type: ignore[return-value]

    def authenticate(
        self,
        *,
        username: object,
        password: object,
        captcha_id: object = "",
        captcha_answer: object = "",
        ip: str = "",
    ) -> dict[str, Any]:
        if not self.rate_limiter.allow(f"login-req:{ip}", 30, 300):
            raise ValueError("请求过于频繁，请稍后再试")
        clean_name = clean(username)
        lower_name = clean_name.lower()
        ip_key = f"login-ip:{ip}"
        user_key = f"login-user:{lower_name}"

        _, lock_ip = self.rate_limiter.failure_state(ip_key)
        _, lock_user = self.rate_limiter.failure_state(user_key) if lower_name else (0, 0.0)
        wait_secs = max(lock_ip, lock_user)
        if wait_secs > 0:
            raise ValueError(f"连续登录失败次数过多，请在 {int(wait_secs) + 1} 秒后重试")

        settings = self.get_system_settings()
        fail_threshold = int(settings.get("captcha_on_login_failures", 3) or 0)
        ip_fails, _ = self.rate_limiter.failure_state(ip_key)
        user_fails, _ = self.rate_limiter.failure_state(user_key) if lower_name else (0, 0.0)
        if fail_threshold > 0 and max(ip_fails, user_fails) >= fail_threshold:
            if not self.captchas.verify(str(captcha_id or ""), captcha_answer):
                raise ValueError("验证码错误或已过期，请重新输入")

        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username_lower=?", (lower_name,)).fetchone()

        if not row or not row["has_local_password"] or not row["password_hash"] or not self.crypto.verify_password(str(password or ""), row["password_hash"]):
            self.rate_limiter.record_failure(ip_key)
            if lower_name:
                self.rate_limiter.record_failure(user_key)
            self.log_audit("", clean_name, "auth.login_failed", clean_name, ip, {"reason": "invalid_credentials"})
            raise ValueError("用户名或密码错误")

        if row["status"] != "active":
            self.log_audit(row["id"], row["username"], "auth.login_blocked", row["id"], ip, {"reason": "disabled"})
            raise ValueError("账号已被禁用，请联系管理员")

        self.rate_limiter.clear_failures(ip_key)
        self.rate_limiter.clear_failures(user_key)
        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE users SET last_login_at=?, updated_at=? WHERE id=?", (now, now, row["id"]))
        self.log_audit(row["id"], row["username"], "auth.login", row["id"], ip, {})
        return self._public_user_row(row)

    def create_session(self, user_id: str, ip: str = "", user_agent: str = "") -> dict[str, Any]:
        raw_token = self.crypto.generate_token(32)
        token_hash = self.crypto.hash_token(raw_token)
        now = now_iso()
        expires_at = time.time() + self.SESSION_TTL_SECONDS
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions(token_hash, user_id, ip, user_agent, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (token_hash, user_id, clean(ip)[:64], clean(user_agent)[:200], expires_at, now, now),
            )
        return {
            "token": raw_token,
            "csrf_token": self._csrf_for_token_hash(token_hash),
            "expires_in": self.SESSION_TTL_SECONDS,
        }

    def get_session(self, raw_token: str) -> dict[str, Any] | None:
        token = str(raw_token or "").strip()
        if not token or len(token) < 20:
            return None
        token_hash = self.crypto.hash_token(token)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT s.token_hash, s.expires_at, u.* FROM sessions s JOIN users u ON s.user_id = u.id WHERE s.token_hash=?",
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] <= now_ts or row["status"] != "active":
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
                return None
            conn.execute("UPDATE sessions SET last_seen_at=? WHERE token_hash=?", (now_iso(), token_hash))
        user = self._public_user_row(row)
        return {
            "user": user,
            "token_hash": token_hash,
            "csrf_token": self._csrf_for_token_hash(token_hash),
        }

    def revoke_session_by_token(self, raw_token: str) -> None:
        if not raw_token:
            return
        token_hash = self.crypto.hash_token(raw_token)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def revoke_session_by_hash(self, user_id: str, token_hash: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash=?", (user_id, token_hash))
            return cur.rowcount > 0

    def revoke_user_sessions(self, user_id: str, *, except_token_hash: str = "") -> int:
        with self._lock, self._connect() as conn:
            if except_token_hash:
                cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", (user_id, except_token_hash))
            else:
                cur = conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            return cur.rowcount

    def list_user_sessions(self, user_id: str, current_token_hash: str = "") -> list[dict[str, Any]]:
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_ts,))
            rows = conn.execute(
                "SELECT token_hash, ip, user_agent, created_at, last_seen_at, expires_at FROM sessions WHERE user_id=? ORDER BY last_seen_at DESC",
                (user_id,),
            ).fetchall()
        return [
            {
                "id": r["token_hash"][:16],
                "token_hash": r["token_hash"],
                "ip": r["ip"],
                "user_agent": r["user_agent"],
                "created_at": r["created_at"],
                "last_seen_at": r["last_seen_at"],
                "current": r["token_hash"] == current_token_hash,
            }
            for r in rows
        ]

    def change_password(self, user_id: str, old_password: str, new_password: str, *, except_token_hash: str = "", ip: str = "") -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise ValueError("用户不存在")
            if row["has_local_password"] and row["password_hash"]:
                if not self.crypto.verify_password(str(old_password or ""), row["password_hash"]):
                    raise ValueError("原密码不正确")
            new_hash = self.crypto.hash_password(str(new_password or ""))
            now = now_iso()
            next_src = "both" if row["auth_source"] == "oauth" else row["auth_source"]
            conn.execute(
                "UPDATE users SET password_hash=?, has_local_password=1, auth_source=?, updated_at=? WHERE id=?",
                (new_hash, next_src, now, user_id),
            )
        self.revoke_user_sessions(user_id, except_token_hash=except_token_hash)
        self.log_audit(user_id, row["username"], "auth.change_password", user_id, ip, {})

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return self._public_user_row(row) if row else None

    @staticmethod
    def _public_user_row(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        avatar_rel = row["avatar_rel"] if "avatar_rel" in keys else ""
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"] if "display_name" in keys else "",
            "bio": row["bio"] if "bio" in keys else "",
            "email": row["email"] if "email" in keys else "",
            "auth_source": row["auth_source"] if "auth_source" in keys else "local",
            "has_local_password": bool(row["has_local_password"]) if "has_local_password" in keys else True,
            "has_avatar": bool(avatar_rel),
            "avatar_url": f"/api/user/avatar?v={hashlib.sha256(str(avatar_rel).encode()).hexdigest()[:8]}" if avatar_rel else "",
            "role": row["role"],
            "status": row["status"],
            "storage_quota_mb": row["storage_quota_mb"],
            "image_retention_days": row["image_retention_days"],
            "video_retention_days": row["video_retention_days"],
            "exempt_cleanup": bool(row["exempt_cleanup"]),
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"],
        }

    # -------------------- Encrypted User Connections & Preferences --------------------

    def get_user_preferences(self, user_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM user_preferences WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            return {"auto_route_groups": True, "preferences": {}, "cli_agent_paths": {}}
        try:
            prefs = json.loads(row["preferences_json"])
        except ValueError:
            prefs = {}
        try:
            cli_paths = json.loads(row["cli_agent_paths_json"])
        except ValueError:
            cli_paths = {}
        return {
            "auto_route_groups": bool(row["auto_route_groups"]),
            "preferences": prefs if isinstance(prefs, dict) else {},
            "cli_agent_paths": cli_paths if isinstance(cli_paths, dict) else {},
        }

    def update_user_preferences(self, user_id: str, *, auto_route_groups: bool | None = None, preferences: dict[str, Any] | None = None, cli_agent_paths: dict[str, str] | None = None) -> dict[str, Any]:
        cur = self.get_user_preferences(user_id)
        if auto_route_groups is not None:
            cur["auto_route_groups"] = bool(auto_route_groups)
        if isinstance(preferences, dict):
            merged_prefs = dict(cur["preferences"])
            for k, v in preferences.items():
                if isinstance(k, str) and len(k) <= 64 and k not in {"api_key", "token", "password"}:
                    if v is None:
                        merged_prefs.pop(k, None)
                    else:
                        merged_prefs[k] = v
            cur["preferences"] = merged_prefs
        if isinstance(cli_agent_paths, dict):
            cur["cli_agent_paths"] = {str(k): clean(v) for k, v in cli_agent_paths.items() if clean(v)}
        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO user_preferences(user_id, auto_route_groups, preferences_json, cli_agent_paths_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET auto_route_groups=excluded.auto_route_groups, "
                "preferences_json=excluded.preferences_json, cli_agent_paths_json=excluded.cli_agent_paths_json, updated_at=excluded.updated_at",
                (
                    user_id,
                    1 if cur["auto_route_groups"] else 0,
                    json.dumps(cur["preferences"], ensure_ascii=False),
                    json.dumps(cur["cli_agent_paths"], ensure_ascii=False),
                    now,
                ),
            )
        return cur

    def list_user_connections(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM user_connections WHERE user_id=? ORDER BY created_at ASC, id ASC",
                (user_id,),
            ).fetchall()
        out = []
        for r in rows:
            try:
                models = json.loads(r["models_json"])
            except ValueError:
                models = []
            out.append({
                "id": r["id"],
                "name": r["name"],
                "base_url": r["base_url"],
                "default_model": r["default_model"],
                "models": models if isinstance(models, list) else [],
                "models_synced_at": r["models_synced_at"],
                "detected_groups": _json_list(
                    r["detected_groups_json"] if "detected_groups_json" in r.keys() else "[]"
                ),
                "model_scope": clean(r["model_scope"]) if "model_scope" in r.keys() and clean(r["model_scope"]) else "auto",
                "api_key_enc": r["api_key_enc"],
                "key_hint": r["key_hint"],
                "key_configured": bool(r["api_key_enc"]),
                "is_active": bool(r["is_active"]),
                "remote_token_id": r["remote_token_id"] if "remote_token_id" in r.keys() else "",
                "remote_group": r["remote_group"] if "remote_group" in r.keys() else "",
                "remote_remain_quota": r["remote_remain_quota"] if "remote_remain_quota" in r.keys() else None,
                "remote_unlimited_quota": bool(r["remote_unlimited_quota"]) if "remote_unlimited_quota" in r.keys() else False,
            })
        return out

    def upsert_user_connection(
        self,
        user_id: str,
        conn_id: str,
        *,
        name: str,
        base_url: str,
        default_model: str,
        models: list[str],
        models_synced_at: str,
        raw_api_key: str | None = None,
        make_active: bool = False,
        remote_token_id: str | None = None,
        remote_group: str | None = None,
        remote_remain_quota: int | None = None,
        remote_unlimited_quota: bool | None = None,
        detected_groups: list[str] | None = None,
        model_scope: str | None = None,
    ) -> None:
        now = now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM user_connections WHERE user_id=? AND id=?",
                (user_id, conn_id),
            ).fetchone()
            if raw_api_key is not None and raw_api_key.strip():
                validated_key = validate_api_key(raw_api_key.strip())
                api_key_enc = self.crypto.encrypt_secret(validated_key, f"{user_id}:{conn_id}")
                key_hint = self.crypto.mask_api_key(validated_key)
            elif existing:
                api_key_enc = existing["api_key_enc"]
                key_hint = existing["key_hint"]
            else:
                api_key_enc = ""
                key_hint = ""

            if make_active:
                conn.execute("UPDATE user_connections SET is_active=0 WHERE user_id=?", (user_id,))
            else:
                has_active = conn.execute(
                    "SELECT 1 FROM user_connections WHERE user_id=? AND is_active=1 LIMIT 1",
                    (user_id,),
                ).fetchone()
                if not has_active:
                    make_active = True

            rtok_id = clean(remote_token_id) if remote_token_id is not None else (existing["remote_token_id"] if existing and "remote_token_id" in existing.keys() else "")
            rgrp = clean(remote_group) if remote_group is not None else (existing["remote_group"] if existing and "remote_group" in existing.keys() else "")
            rrem = remote_remain_quota if remote_remain_quota is not None else (existing["remote_remain_quota"] if existing and "remote_remain_quota" in existing.keys() else None)
            runlim = (1 if remote_unlimited_quota else 0) if remote_unlimited_quota is not None else (int(existing["remote_unlimited_quota"]) if existing and "remote_unlimited_quota" in existing.keys() else 0)
            if detected_groups is not None:
                dgrp = json.dumps(
                    list(dict.fromkeys(clean(g)[:60] for g in detected_groups if clean(g)))[:20],
                    ensure_ascii=False,
                )
            else:
                dgrp = (
                    existing["detected_groups_json"]
                    if existing and "detected_groups_json" in existing.keys() and existing["detected_groups_json"]
                    else "[]"
                )
            if model_scope is not None:
                scope = clean(model_scope).lower()
                mscope = scope if scope in {"auto", "image", "video", "audio", "chat", "image_video", "all"} else "auto"
            else:
                mscope = (
                    existing["model_scope"]
                    if existing and "model_scope" in existing.keys() and existing["model_scope"]
                    else "auto"
                )

            conn.execute(
                "INSERT INTO user_connections(id, user_id, name, base_url, default_model, models_json, models_synced_at, detected_groups_json, model_scope, api_key_enc, key_hint, is_active, remote_token_id, remote_group, remote_remain_quota, remote_unlimited_quota, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, id) DO UPDATE SET name=excluded.name, base_url=excluded.base_url, "
                "default_model=excluded.default_model, models_json=excluded.models_json, models_synced_at=excluded.models_synced_at, "
                "detected_groups_json=excluded.detected_groups_json, model_scope=excluded.model_scope, "
                "api_key_enc=excluded.api_key_enc, key_hint=excluded.key_hint, "
                "remote_token_id=excluded.remote_token_id, remote_group=excluded.remote_group, remote_remain_quota=excluded.remote_remain_quota, remote_unlimited_quota=excluded.remote_unlimited_quota, "
                "is_active=CASE WHEN excluded.is_active=1 THEN 1 ELSE user_connections.is_active END, "
                "updated_at=excluded.updated_at",
                (
                    conn_id,
                    user_id,
                    name,
                    base_url,
                    default_model,
                    json.dumps(models, ensure_ascii=False),
                    models_synced_at,
                    dgrp,
                    mscope,
                    api_key_enc,
                    key_hint,
                    1 if (make_active or (existing and existing["is_active"])) else 0,
                    rtok_id,
                    rgrp,
                    rrem,
                    runlim,
                    existing["created_at"] if existing else now,
                    now,
                ),
            )

    def import_remote_user_connection(
        self,
        user_id: str,
        *,
        remote_token_id: str,
        name: str,
        raw_api_key: str,
        remote_group: str = "",
        remote_remain_quota: int | None = None,
        remote_unlimited_quota: bool = False,
        make_active: bool = False,
    ) -> str:
        rtok = clean(remote_token_id)
        if not rtok:
            raise ValueError("缺少主站令牌 ID")
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id, default_model, models_json, models_synced_at FROM user_connections WHERE user_id=? AND remote_token_id=? LIMIT 1",
                (user_id, rtok),
            ).fetchone()
        conn_id = existing["id"] if existing else secrets.token_hex(6)
        default_model = existing["default_model"] if existing and existing["default_model"] else DEFAULT_MODEL
        try:
            models = json.loads(existing["models_json"]) if existing else []
        except ValueError:
            models = []
        synced_at = existing["models_synced_at"] if existing else ""
        self.upsert_user_connection(
            user_id,
            conn_id,
            name=clean(name)[:60] or f"主站密钥 #{rtok}",
            base_url=DEFAULT_BASE_URL,
            default_model=default_model,
            models=models if isinstance(models, list) else [],
            models_synced_at=synced_at,
            raw_api_key=raw_api_key,
            make_active=make_active,
            remote_token_id=rtok,
            remote_group=remote_group,
            remote_remain_quota=remote_remain_quota,
            remote_unlimited_quota=remote_unlimited_quota,
        )
        return conn_id

    def activate_user_connection(self, user_id: str, conn_id: str) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT 1 FROM user_connections WHERE user_id=? AND id=?", (user_id, conn_id)).fetchone()
            if not row:
                raise ValueError("连接配置不存在")
            conn.execute("UPDATE user_connections SET is_active=0 WHERE user_id=?", (user_id,))
            conn.execute("UPDATE user_connections SET is_active=1, updated_at=? WHERE user_id=? AND id=?", (now_iso(), user_id, conn_id))

    def delete_user_connection(self, user_id: str, conn_id: str) -> None:
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT is_active FROM user_connections WHERE user_id=? AND id=?", (user_id, conn_id)).fetchone()
            if not existing:
                raise ValueError("连接配置不存在")
            conn.execute("DELETE FROM user_connections WHERE user_id=? AND id=?", (user_id, conn_id))
            if existing["is_active"]:
                nxt = conn.execute("SELECT id FROM user_connections WHERE user_id=? ORDER BY created_at ASC LIMIT 1", (user_id,)).fetchone()
                if nxt:
                    conn.execute("UPDATE user_connections SET is_active=1 WHERE user_id=? AND id=?", (user_id, nxt["id"]))

    def decrypt_user_connection_key(self, user_id: str, conn_id: str) -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT api_key_enc FROM user_connections WHERE user_id=? AND id=?", (user_id, conn_id)).fetchone()
        if not row or not row["api_key_enc"]:
            return ""
        return self.crypto.decrypt_secret(row["api_key_enc"], f"{user_id}:{conn_id}")

    # -------------------- Prompt Submissions & Admin Review --------------------

    def create_submission(
        self,
        user: dict[str, Any],
        payload: dict[str, Any],
        *,
        cover_bytes: bytes | None = None,
        cover_ext: str = ".png",
        source_asset_id: str = "",
    ) -> dict[str, Any]:
        title = clean(payload.get("title"))[:80]
        prompt = str(payload.get("prompt") or "").strip()
        category = clean(payload.get("category"))[:40]
        aspect_ratio = clean(payload.get("aspect_ratio"))[:16]
        image_model = clean(payload.get("image_model"))[:80]
        raw_tags = payload.get("tags") or []
        tags = [clean(t)[:32] for t in raw_tags if clean(t)][:8] if isinstance(raw_tags, list) else []
        raw_refs = payload.get("reference_image_urls") or []
        refs = [str(u).strip() for u in raw_refs if isinstance(u, str) and u.strip().startswith(("http://", "https://"))][:6] if isinstance(raw_refs, list) else []
        if not title:
            raise ValueError("投稿标题不能为空")
        if not prompt or len(prompt) > 20_000:
            raise ValueError("提示词内容须为 1–20,000 字符")

        sub_id = f"sub_{secrets.token_hex(8)}"
        staged_rel = ""
        if cover_bytes:
            mime_hint = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}.get(cover_ext.lower(), "")
            opt = optimize_cover_image(cover_bytes, fallback_mime=mime_hint)
            staged_ext = str(opt["full_ext"])
            staged_rel = f"{sub_id}{staged_ext}"
            staged_path = self.submissions_dir / staged_rel
            staged_path.write_bytes(opt["full_bytes"])

        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO prompt_submissions(id, user_id, username, title, category, prompt, aspect_ratio, image_model, tags_json, reference_image_urls_json, staged_cover_rel, source_asset_id, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    sub_id,
                    user["id"],
                    user["username"],
                    title,
                    category,
                    prompt,
                    aspect_ratio,
                    image_model,
                    json.dumps(tags, ensure_ascii=False),
                    json.dumps(refs, ensure_ascii=False),
                    staged_rel,
                    clean(source_asset_id),
                    now,
                    now,
                ),
            )
        self.log_audit(user["id"], user["username"], "prompt.submit", sub_id, "", {"title": title})
        return self.get_submission(sub_id)  # type: ignore[return-value]

    @staticmethod
    def _submission_view(row: sqlite3.Row) -> dict[str, Any]:
        try:
            tags = json.loads(row["tags_json"])
        except ValueError:
            tags = []
        try:
            refs = json.loads(row["reference_image_urls_json"])
        except ValueError:
            refs = []
        has_cover = bool(row["staged_cover_rel"])
        return {
            "id": row["id"],
            "user_id": row["user_id"],
            "username": row["username"],
            "title": row["title"],
            "category": row["category"],
            "prompt": row["prompt"],
            "aspect_ratio": row["aspect_ratio"],
            "image_model": row["image_model"],
            "tags": tags if isinstance(tags, list) else [],
            "reference_image_urls": refs if isinstance(refs, list) else [],
            "has_cover": has_cover,
            "cover_url": f"/api/prompts/submissions/cover?id={row['id']}" if has_cover else "",
            "source_asset_id": row["source_asset_id"],
            "status": row["status"],
            "review_note": row["review_note"],
            "reviewed_by": row["reviewed_by"],
            "reviewed_at": row["reviewed_at"],
            "published_prompt_id": row["published_prompt_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_submission(self, sub_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM prompt_submissions WHERE id=?", (sub_id,)).fetchone()
        return self._submission_view(row) if row else None

    def get_submission_cover_file(self, sub_id: str) -> Path | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT staged_cover_rel FROM prompt_submissions WHERE id=?", (sub_id,)).fetchone()
        if not row or not row["staged_cover_rel"]:
            return None
        raw_target = self.submissions_dir / row["staged_cover_rel"]
        if raw_target.is_symlink():
            return None
        target = raw_target.resolve()
        if self.submissions_dir.resolve() not in target.parents or target.is_symlink() or not target.is_file():
            return None
        return target

    def list_submissions(self, *, user_id: str | None = None, status: str = "all", limit: int = 100) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if user_id:
            clauses.append("user_id=?")
            params.append(user_id)
        if status and status != "all":
            clauses.append("status=?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM prompt_submissions {where} ORDER BY created_at DESC LIMIT ?",
                (*params, max(1, min(500, int(limit)))),
            ).fetchall()
        return [self._submission_view(r) for r in rows]

    def withdraw_submission(self, user: dict[str, Any], sub_id: str, ip: str = "") -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM prompt_submissions WHERE id=?", (sub_id,)).fetchone()
            if not row or (row["user_id"] != user["id"] and user["role"] != "admin"):
                raise ValueError("找不到该投稿申请")
            if row["status"] != "pending":
                raise ValueError("仅待审核状态的投稿可以撤回")
            staged_rel = row["staged_cover_rel"]
            now = now_iso()
            conn.execute(
                "UPDATE prompt_submissions SET status='withdrawn', staged_cover_rel='', updated_at=? WHERE id=?",
                (now, sub_id),
            )
            self.teams.log_submission_review(
                conn, actor=user, submission_id=sub_id, decision="withdrawn", note="投稿人撤回",
            )
        if staged_rel:
            p = (self.submissions_dir / staged_rel).resolve()
            if self.submissions_dir.resolve() in p.parents:
                p.unlink(missing_ok=True)
        self.log_audit(user["id"], user["username"], "prompt.withdraw", sub_id, ip, {})
        return self.get_submission(sub_id)  # type: ignore[return-value]

    def approve_submission(
        self,
        admin_user: dict[str, Any],
        sub_id: str,
        library: Any,
        overrides: dict[str, Any] | None = None,
        ip: str = "",
    ) -> dict[str, Any]:
        overrides = overrides or {}
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM prompt_submissions WHERE id=?", (sub_id,)).fetchone()
            if not row:
                raise ValueError("投稿申请不存在")
            if row["status"] != "pending":
                raise ValueError("该投稿已处理，无法重复审核")

        sub = self._submission_view(row)
        title = clean(overrides.get("title")) or sub["title"]
        category = clean(overrides.get("category")) if "category" in overrides else sub["category"]
        prompt_text = str(overrides.get("prompt") or sub["prompt"]).strip()
        aspect_ratio = clean(overrides.get("aspect_ratio")) if "aspect_ratio" in overrides else sub["aspect_ratio"]
        image_model = clean(overrides.get("image_model")) if "image_model" in overrides else sub["image_model"]
        tags = overrides.get("tags") if isinstance(overrides.get("tags"), list) else sub["tags"]
        review_note = clean(overrides.get("review_note"))[:300]

        staged_file = self.get_submission_cover_file(sub_id)
        cover_data_url = ""
        if staged_file and staged_file.is_file():
            import base64
            ext = staged_file.suffix.lower()
            mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "image/png")
            cover_data_url = f"data:{mime};base64,{base64.b64encode(staged_file.read_bytes()).decode('ascii')}"

        author_user = self.get_user_by_id(sub["user_id"])
        display_author = clean((author_user or {}).get("display_name")) or sub["username"]
        created = library.create_item({
            "title": title,
            "prompt": prompt_text,
            "category": category or "用户投稿",
            "aspect_ratio": aspect_ratio,
            "image_model": image_model,
            "tags": tags,
            "reference_image_urls": sub["reference_image_urls"],
            "author": display_author,
            **({"cover_data_url": cover_data_url} if cover_data_url else {}),
        })
        published_id = clean((created.get("item") or {}).get("id"))
        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE prompt_submissions SET status='approved', title=?, category=?, prompt=?, review_note=?, reviewed_by=?, reviewed_at=?, published_prompt_id=?, staged_cover_rel='', updated_at=? WHERE id=?",
                (title, category, prompt_text, review_note, admin_user["username"], now, published_id, now, sub_id),
            )
            self.teams.log_submission_review(
                conn, actor=admin_user, submission_id=sub_id, decision="approved", note=review_note,
            )
        if staged_file and staged_file.is_file() and self.submissions_dir.resolve() in staged_file.parents:
            staged_file.unlink(missing_ok=True)
        self.log_audit(admin_user["id"], admin_user["username"], "admin.submission.approve", sub_id, ip, {"published_prompt_id": published_id})
        return {"submission": self.get_submission(sub_id), "prompt_item": created.get("item")}

    def reject_submission(self, admin_user: dict[str, Any], sub_id: str, review_note: object = "", ip: str = "") -> dict[str, Any]:
        note = clean(review_note)[:300] or "暂不符合收录要求"
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM prompt_submissions WHERE id=?", (sub_id,)).fetchone()
            if not row:
                raise ValueError("投稿申请不存在")
            if row["status"] != "pending":
                raise ValueError("该投稿已处理，无法重复审核")
            staged_rel = row["staged_cover_rel"]
            now = now_iso()
            conn.execute(
                "UPDATE prompt_submissions SET status='rejected', review_note=?, reviewed_by=?, reviewed_at=?, staged_cover_rel='', updated_at=? WHERE id=?",
                (note, admin_user["username"], now, now, sub_id),
            )
            self.teams.log_submission_review(
                conn, actor=admin_user, submission_id=sub_id, decision="rejected", note=note,
            )
        if staged_rel:
            p = (self.submissions_dir / staged_rel).resolve()
            if self.submissions_dir.resolve() in p.parents:
                p.unlink(missing_ok=True)
        self.log_audit(admin_user["id"], admin_user["username"], "admin.submission.reject", sub_id, ip, {"reason": note})
        return self.get_submission(sub_id)  # type: ignore[return-value]

    # -------------------- Retention & Auto-Cleanup (HARD ADMIN EXEMPTION) --------------------

    def asset_retention_info(self, user: dict[str, Any], asset_row: dict[str, Any], settings: dict[str, Any] | None = None) -> dict[str, Any]:
        settings = settings or self.get_system_settings()
        is_admin = user.get("role") == "admin"
        keep = bool(is_admin or user.get("exempt_cleanup") or asset_row.get("keep_forever"))
        if not keep and asset_row.get("starred") and not settings.get("cleanup_starred_assets", True):
            keep = True
        if keep:
            return {"keep_forever": True, "retention_days": None, "expires_at": ""}

        mtype = asset_row.get("media_type", "image")
        override = user.get("video_retention_days") if mtype == "video" else user.get("image_retention_days")
        default_days = int(settings.get("default_video_retention_days" if mtype == "video" else "default_image_retention_days", 2) or 0)
        days = int(override) if override is not None else default_days
        if days <= 0:
            return {"keep_forever": True, "retention_days": 0, "expires_at": ""}

        created_ts = float(asset_row.get("created_ts") or time.time())
        exp_ts = created_ts + days * 86400
        exp_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat(timespec="seconds")
        return {"keep_forever": False, "retention_days": days, "expires_at": exp_iso, "expires_ts": exp_ts}

    def run_cleanup(
        self,
        *,
        dry_run: bool = False,
        trigger_type: str = "auto",
        actor_user_id: str = "",
        actor_username: str = "",
        ip: str = "",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        settings = self.get_system_settings()
        current_ts = float(time.time() if now_ts is None else now_ts)
        default_img_days = int(settings.get("default_image_retention_days", 2) or 0)
        default_vid_days = int(settings.get("default_video_retention_days", 2) or 0)
        cleanup_starred = bool(settings.get("cleanup_starred_assets", True))

        if not dry_run:
            with self._lock, self._connect() as conn:
                conn.execute("DELETE FROM pending_oauth_links WHERE expires_at <= ?", (time.time(),))

        # Layer 1 SQL filter: HARD exclusion of admin users, exempt users, and pinned assets.
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT a.*, u.username, u.role, u.exempt_cleanup, u.image_retention_days, u.video_retention_days
                FROM media_assets a
                JOIN users u ON a.user_id = u.id
                WHERE u.role != 'admin' AND u.exempt_cleanup = 0 AND a.keep_forever = 0
                ORDER BY a.created_ts ASC
                """
            ).fetchall()

        candidates: list[dict[str, Any]] = []
        for r in rows:
            # Layer 2 Python hard assertion: never delete admin files under any circumstance.
            if r["role"] == "admin" or r["exempt_cleanup"] or r["keep_forever"]:
                continue
            if r["starred"] and not cleanup_starred:
                continue
            mtype = r["media_type"]
            override = r["video_retention_days"] if mtype == "video" else r["image_retention_days"]
            days = int(override) if override is not None else (default_vid_days if mtype == "video" else default_img_days)
            if days <= 0:
                continue
            expires_ts = float(r["created_ts"]) + days * 86400
            if expires_ts <= current_ts:
                candidates.append({
                    "id": r["id"],
                    "user_id": r["user_id"],
                    "username": r["username"],
                    "media_type": mtype,
                    "rel_path": r["rel_path"],
                    "name": r["name"],
                    "bytes": int(r["bytes"]),
                    "job_id": r["job_id"],
                    "created_at": r["created_at"],
                    "retention_days": days,
                })

        if dry_run:
            del_img = sum(1 for c in candidates if c["media_type"] == "image")
            del_vid = sum(1 for c in candidates if c["media_type"] == "video")
            freed = sum(c["bytes"] for c in candidates)
            return {
                "dry_run": True,
                "deleted_images": del_img,
                "deleted_videos": del_vid,
                "freed_bytes": freed,
                "items": candidates[:200],
            }

        del_img = 0
        del_vid = 0
        freed = 0
        removed_rows: list[tuple[str, str]] = []
        affected_users: dict[str, int] = {}

        remote_store = S3MediaStore()
        for item in candidates:
            user_root = self.user_outputs_dir(item["user_id"])
            target = (user_root / Path(item["rel_path"])).resolve()
            if user_root.resolve() not in target.parents:
                continue
            actual_size = item["bytes"]
            try:
                remote_store.delete(item["user_id"], item["rel_path"])
            except Exception:
                # Leave the database record eligible for retry if remote deletion failed.
                continue
            if target.is_file():
                try:
                    actual_size = target.stat().st_size
                    target.unlink()
                except OSError:
                    continue
            if item["media_type"] == "video":
                del_vid += 1
            else:
                del_img += 1
            freed += actual_size
            removed_rows.append((item["user_id"], item["id"]))
            affected_users[item["username"]] = affected_users.get(item["username"], 0) + 1

        # Also clean expired non-admin job manifests whose media files no longer exist.
        max_non_admin_days = max(default_img_days, default_vid_days)
        if max_non_admin_days > 0:
            self._prune_expired_non_admin_manifests(current_ts, max_non_admin_days)

        log_id = f"cln_{secrets.token_hex(6)}"
        now = now_iso()
        with self._lock, self._connect() as conn:
            if removed_rows:
                conn.executemany("DELETE FROM media_assets WHERE user_id=? AND id=?", removed_rows)
            if removed_rows or trigger_type == "manual":
                conn.execute(
                    "INSERT INTO cleanup_logs(id, trigger_type, actor_user_id, deleted_images, deleted_videos, freed_bytes, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (log_id, trigger_type, actor_user_id, del_img, del_vid, freed, json.dumps({"affected_users": affected_users}, ensure_ascii=False), now),
                )
        if trigger_type == "manual" and actor_user_id:
            self.log_audit(actor_user_id, actor_username, "admin.cleanup.run", log_id, ip, {"deleted_images": del_img, "deleted_videos": del_vid, "freed_bytes": freed})

        return {
            "dry_run": False,
            "log_id": log_id,
            "deleted_images": del_img,
            "deleted_videos": del_vid,
            "freed_bytes": freed,
            "affected_users": affected_users,
            "executed_at": now,
        }

    def _prune_expired_non_admin_manifests(self, current_ts: float, default_days: int) -> None:
        with self._lock, self._connect() as conn:
            users = conn.execute(
                "SELECT id, role, exempt_cleanup, image_retention_days, video_retention_days FROM users WHERE role != 'admin' AND exempt_cleanup = 0"
            ).fetchall()
        for u in users:
            if u["role"] == "admin" or u["exempt_cleanup"]:
                continue
            days = max(
                int(u["image_retention_days"] if u["image_retention_days"] is not None else default_days),
                int(u["video_retention_days"] if u["video_retention_days"] is not None else default_days),
            )
            if days <= 0:
                continue
            jobs_dir = self.user_outputs_dir(u["id"]) / ".xiaoan" / "jobs"
            if not jobs_dir.is_dir():
                continue
            cutoff = current_ts - days * 86400
            for mf in jobs_dir.glob("*.json"):
                try:
                    if mf.stat().st_mtime <= cutoff:
                        mf.unlink(missing_ok=True)
                except OSError:
                    pass

    # -------------------- Admin Dashboard, Users, Invites, Media, Audit --------------------

    def dashboard_stats(self) -> dict[str, Any]:
        settings = self.get_system_settings()
        with self._lock, self._connect() as conn:
            u_counts = conn.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN role='admin' THEN 1 ELSE 0 END) AS admins, SUM(CASE WHEN status='disabled' THEN 1 ELSE 0 END) AS disabled FROM users"
            ).fetchone()
            pending_subs = conn.execute("SELECT COUNT(*) AS cnt FROM prompt_submissions WHERE status='pending'").fetchone()["cnt"]
            media_stats = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_assets,
                    SUM(CASE WHEN a.media_type='image' THEN 1 ELSE 0 END) AS images,
                    SUM(CASE WHEN a.media_type='video' THEN 1 ELSE 0 END) AS videos,
                    COALESCE(SUM(a.bytes), 0) AS total_bytes,
                    COALESCE(SUM(CASE WHEN u.role='admin' THEN a.bytes ELSE 0 END), 0) AS admin_bytes,
                    COALESCE(SUM(CASE WHEN u.role!='admin' THEN a.bytes ELSE 0 END), 0) AS user_bytes
                FROM media_assets a
                JOIN users u ON a.user_id = u.id
                """
            ).fetchone()
            cleanups = conn.execute("SELECT * FROM cleanup_logs ORDER BY created_at DESC LIMIT 20").fetchall()
        preview_next_24h = self.run_cleanup(dry_run=True, now_ts=time.time() + 86400)
        preview_now = self.run_cleanup(dry_run=True)
        disk_usage = shutil.disk_usage(self.data_dir)
        return {
            "users_total": int(u_counts["total"] or 0),
            "admins_total": int(u_counts["admins"] or 0),
            "disabled_total": int(u_counts["disabled"] or 0),
            "pending_submissions": int(pending_subs or 0),
            "images_total": int(media_stats["images"] or 0),
            "videos_total": int(media_stats["videos"] or 0),
            "total_bytes": int(media_stats["total_bytes"] or 0),
            "admin_bytes": int(media_stats["admin_bytes"] or 0),
            "user_bytes": int(media_stats["user_bytes"] or 0),
            "expiring_now": {
                "images": preview_now["deleted_images"],
                "videos": preview_now["deleted_videos"],
                "freed_bytes": preview_now["freed_bytes"],
            },
            "expiring_24h": {
                "images": preview_next_24h["deleted_images"],
                "videos": preview_next_24h["deleted_videos"],
                "freed_bytes": preview_next_24h["freed_bytes"],
            },
            "disk": {
                "free_bytes": disk_usage.free,
                "total_bytes": disk_usage.total,
                "db_bytes": self.db_path.stat().st_size if self.db_path.is_file() else 0,
            },
            "settings": settings,
            "cleanup_logs": [
                {
                    "id": c["id"],
                    "trigger_type": c["trigger_type"],
                    "deleted_images": c["deleted_images"],
                    "deleted_videos": c["deleted_videos"],
                    "freed_bytes": c["freed_bytes"],
                    "details": json.loads(c["details_json"] or "{}"),
                    "created_at": c["created_at"],
                }
                for c in cleanups
            ],
        }

    def list_users(self, keyword: str = "", role: str = "all") -> list[dict[str, Any]]:
        kw = clean(keyword).lower()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT u.*,
                    COUNT(a.id) AS asset_count,
                    SUM(CASE WHEN a.media_type='image' THEN 1 ELSE 0 END) AS image_count,
                    SUM(CASE WHEN a.media_type='video' THEN 1 ELSE 0 END) AS video_count,
                    COALESCE(SUM(a.bytes), 0) AS used_bytes,
                    (SELECT o.subject FROM user_oauth_identities o WHERE o.user_id = u.id LIMIT 1) AS oauth_subject,
                    (SELECT o.remote_username FROM user_oauth_identities o WHERE o.user_id = u.id LIMIT 1) AS oauth_username
                FROM users u
                LEFT JOIN media_assets a ON u.id = a.user_id
                GROUP BY u.id
                ORDER BY u.created_at DESC
                """
            ).fetchall()
        out = []
        for r in rows:
            if kw and kw not in r["username_lower"] and kw not in clean(r["display_name"]).lower() and kw not in clean(r["oauth_username"]).lower():
                continue
            if role in {"admin", "user"} and r["role"] != role:
                continue
            item = self._public_user_row(r)
            item.update(
                asset_count=int(r["asset_count"] or 0),
                image_count=int(r["image_count"] or 0),
                video_count=int(r["video_count"] or 0),
                used_bytes=int(r["used_bytes"] or 0),
                oauth_subject=clean(r["oauth_subject"]),
                oauth_username=clean(r["oauth_username"]),
            )
            out.append(item)
        return out

    def create_user_by_admin(self, actor: dict[str, Any], payload: dict[str, Any], ip: str = "") -> dict[str, Any]:
        clean_name = self._validate_username(payload.get("username"))
        role = clean(payload.get("role") or "user").lower()
        if role not in {"admin", "user"}:
            raise ValueError("角色必须为 admin 或 user")
        pw_hash = self.crypto.hash_password(str(payload.get("password") or ""))
        user_id = f"u_{secrets.token_hex(8)}"
        now = now_iso()
        quota = payload.get("storage_quota_mb")
        quota_val = int(quota) if quota not in (None, "") else None
        with self._lock, self._connect() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username_lower=?", (clean_name.lower(),)).fetchone():
                raise ValueError("用户名已存在")
            conn.execute(
                "INSERT INTO users(id, username, username_lower, password_hash, role, status, storage_quota_mb, exempt_cleanup, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                (user_id, clean_name, clean_name.lower(), pw_hash, role, quota_val, 1 if role == "admin" else 0, now, now),
            )
            conn.execute(
                "INSERT INTO user_preferences(user_id, auto_route_groups, preferences_json, cli_agent_paths_json, updated_at) VALUES (?, 1, '{}', '{}', ?)",
                (user_id, now),
            )
        self.user_outputs_dir(user_id).mkdir(parents=True, exist_ok=True)
        self.log_audit(actor["id"], actor["username"], "admin.user.create", clean_name, ip, {"role": role})
        return self.get_user_by_id(user_id)  # type: ignore[return-value]

    def update_user_by_admin(self, actor: dict[str, Any], target_id: str, payload: dict[str, Any], ip: str = "") -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
            if not row:
                raise ValueError("用户不存在")
            active_admins = conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE role='admin' AND status='active'").fetchone()["cnt"]
            role = clean(payload.get("role", row["role"])).lower()
            status = clean(payload.get("status", row["status"])).lower()
            if role not in {"admin", "user"} or status not in {"active", "disabled"}:
                raise ValueError("无效的角色或状态")
            if row["role"] == "admin" and row["status"] == "active" and (role != "admin" or status != "active") and active_admins <= 1:
                raise ValueError("系统至少需要保留 1 个启用中的管理员")

            quota = payload["storage_quota_mb"] if "storage_quota_mb" in payload else row["storage_quota_mb"]
            quota_val = int(quota) if quota not in (None, "") else None
            img_days = payload["image_retention_days"] if "image_retention_days" in payload else row["image_retention_days"]
            img_val = int(img_days) if img_days not in (None, "") else None
            vid_days = payload["video_retention_days"] if "video_retention_days" in payload else row["video_retention_days"]
            vid_val = int(vid_days) if vid_days not in (None, "") else None
            exempt = 1 if role == "admin" else (1 if payload.get("exempt_cleanup", row["exempt_cleanup"]) else 0)

            now = now_iso()
            conn.execute(
                "UPDATE users SET role=?, status=?, storage_quota_mb=?, image_retention_days=?, video_retention_days=?, exempt_cleanup=?, updated_at=? WHERE id=?",
                (role, status, quota_val, img_val, vid_val, exempt, now, target_id),
            )
            if payload.get("new_password"):
                pw_hash = self.crypto.hash_password(str(payload["new_password"]))
                conn.execute("UPDATE users SET password_hash=?, has_local_password=1, updated_at=? WHERE id=?", (pw_hash, now, target_id))
        if status == "disabled" or payload.get("new_password") or payload.get("revoke_sessions"):
            self.revoke_user_sessions(target_id)
        self.log_audit(actor["id"], actor["username"], "admin.user.update", target_id, ip, {k: v for k, v in payload.items() if k != "new_password"})
        return self.get_user_by_id(target_id)  # type: ignore[return-value]

    def delete_user_by_admin(self, actor: dict[str, Any], target_id: str, *, delete_files: bool = True, ip: str = "") -> dict[str, Any]:
        if target_id == actor["id"]:
            raise ValueError("不能删除当前登录的管理员账号")
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
            if not row:
                raise ValueError("用户不存在")
            if row["role"] == "admin":
                admins = conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE role='admin'").fetchone()["cnt"]
                if admins <= 1:
                    raise ValueError("不能删除最后一个管理员账号")
            conn.execute("DELETE FROM users WHERE id=?", (target_id,))
        if delete_files:
            user_dir = (self.users_dir / target_id).resolve()
            if self.users_dir.resolve() in user_dir.parents and user_dir.is_dir():
                shutil.rmtree(user_dir, ignore_errors=True)
        self.log_audit(actor["id"], actor["username"], "admin.user.delete", row["username"], ip, {"delete_files": delete_files})
        return {"deleted": True, "user_id": target_id}

    def create_invite(self, actor: dict[str, Any], payload: dict[str, Any], ip: str = "") -> dict[str, Any]:
        max_uses = max(1, min(1000, int(payload.get("max_uses") or 1)))
        valid_days = int(payload.get("valid_days") or 7)
        note = clean(payload.get("note"))[:120]
        code = f"XA-{secrets.token_hex(4).upper()}"
        now = now_iso()
        exp_ts = time.time() + valid_days * 86400 if valid_days > 0 else 0
        exp_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat(timespec="seconds") if exp_ts else ""
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO invite_codes(code, max_uses, used_count, expires_at, expires_ts, created_by, disabled, note, created_at) VALUES (?, ?, 0, ?, ?, ?, 0, ?, ?)",
                (code, max_uses, exp_iso, exp_ts, actor["username"], note, now),
            )
        self.log_audit(actor["id"], actor["username"], "admin.invite.create", code, ip, {"max_uses": max_uses, "valid_days": valid_days})
        return {"code": code, "max_uses": max_uses, "expires_at": exp_iso, "note": note}

    def list_invites(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM invite_codes ORDER BY created_at DESC LIMIT 200").fetchall()
        return [
            {
                "code": r["code"],
                "max_uses": r["max_uses"],
                "used_count": r["used_count"],
                "expires_at": r["expires_at"],
                "created_by": r["created_by"],
                "disabled": bool(r["disabled"]),
                "note": r["note"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def disable_invite(self, actor: dict[str, Any], code: str, ip: str = "") -> dict[str, Any]:
        clean_code = clean(code).upper()
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE invite_codes SET disabled=1 WHERE code=?", (clean_code,))
            if cur.rowcount == 0:
                raise ValueError("邀请码不存在")
        self.log_audit(actor["id"], actor["username"], "admin.invite.disable", clean_code, ip, {})
        return {"code": clean_code, "disabled": True}

    def list_all_media(self, *, user_id: str = "", media_type: str = "all", limit: int = 120, offset: int = 0) -> dict[str, Any]:
        clauses = []
        params: list[Any] = []
        if user_id:
            clauses.append("a.user_id=?")
            params.append(user_id)
        if media_type in {"image", "video"}:
            clauses.append("a.media_type=?")
            params.append(media_type)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        settings = self.get_system_settings()
        with self._lock, self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) AS cnt FROM media_assets a {where}", params).fetchone()["cnt"]
            rows = conn.execute(
                f"""
                SELECT a.*, u.username, u.role, u.exempt_cleanup, u.image_retention_days, u.video_retention_days
                FROM media_assets a
                JOIN users u ON a.user_id = u.id
                {where}
                ORDER BY a.created_ts DESC
                LIMIT ? OFFSET ?
                """,
                (*params, max(1, min(200, int(limit))), max(0, int(offset))),
            ).fetchall()
        items = []
        for r in rows:
            row_dict = dict(r)
            user_dict = {
                "role": r["role"],
                "exempt_cleanup": r["exempt_cleanup"],
                "image_retention_days": r["image_retention_days"],
                "video_retention_days": r["video_retention_days"],
            }
            ret = self.asset_retention_info(user_dict, row_dict, settings)
            items.append({
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"],
                "role": r["role"],
                "project_id": r["project_id"],
                "media_type": r["media_type"],
                "name": r["name"],
                "bytes": int(r["bytes"]),
                "starred": bool(r["starred"]),
                "keep_forever": ret["keep_forever"],
                "expires_at": ret["expires_at"],
                "retention_days": ret["retention_days"],
                "url": f"/api/admin/media/file?user_id={r['user_id']}&id={r['id']}",
                "created_at": r["created_at"],
            })
        return {"total": int(total or 0), "items": items}

    def resolve_admin_media_file(self, user_id: str, asset_id: str) -> Path | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT rel_path FROM media_assets WHERE user_id=? AND id=?", (user_id, asset_id)).fetchone()
        if not row:
            return None
        root = self.user_outputs_dir(user_id)
        raw_target = root / Path(row["rel_path"])
        if raw_target.is_symlink():
            return None
        target = raw_target.resolve()
        if root.resolve() not in target.parents or target.is_symlink() or not target.is_file():
            return None
        return target

    def set_media_keep_forever(self, actor: dict[str, Any], user_id: str, asset_id: str, keep_forever: bool, ip: str = "") -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE media_assets SET keep_forever=? WHERE user_id=? AND id=?",
                (1 if keep_forever else 0, user_id, asset_id),
            )
            if cur.rowcount == 0:
                raise ValueError("作品不存在")
        self.log_audit(actor["id"], actor["username"], "admin.media.pin", f"{user_id}:{asset_id}", ip, {"keep_forever": keep_forever})
        return {"user_id": user_id, "id": asset_id, "keep_forever": keep_forever}

    def delete_media_by_admin(self, actor: dict[str, Any], items: list[dict[str, str]], ip: str = "") -> dict[str, Any]:
        deleted = 0
        for entry in items:
            uid = clean(entry.get("user_id"))
            aid = clean(entry.get("id"))
            if not uid or not aid:
                continue
            target = self.resolve_admin_media_file(uid, aid)
            if target and target.is_file():
                try:
                    target.unlink()
                except OSError:
                    pass
            with self._lock, self._connect() as conn:
                cur = conn.execute("DELETE FROM media_assets WHERE user_id=? AND id=?", (uid, aid))
                deleted += cur.rowcount
        self.log_audit(actor["id"], actor["username"], "admin.media.delete", f"{deleted} items", ip, {})
        return {"deleted": deleted}

    def log_audit(self, actor_user_id: str, actor_username: str, action: str, target: str = "", ip: str = "", detail: dict[str, Any] | None = None) -> None:
        try:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "INSERT INTO audit_logs(id, actor_user_id, actor_username, action, target, ip, detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"aud_{secrets.token_hex(6)}",
                        clean(actor_user_id),
                        clean(actor_username),
                        clean(action)[:64],
                        clean(target)[:120],
                        clean(ip)[:64],
                        json.dumps(detail or {}, ensure_ascii=False)[:1000],
                        now_iso(),
                    ),
                )
                conn.execute(
                    "DELETE FROM audit_logs WHERE id IN (SELECT id FROM audit_logs ORDER BY created_at DESC LIMIT -1 OFFSET 2000)"
                )
        except sqlite3.Error:
            pass

    def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(300, int(limit))),),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "actor_user_id": r["actor_user_id"],
                "actor_username": r["actor_username"],
                "action": r["action"],
                "target": r["target"],
                "ip": r["ip"],
                "detail": json.loads(r["detail_json"] or "{}"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def backup_database_bytes(self) -> bytes:
        tmp = self.data_dir / f".backup-{secrets.token_hex(4)}.db"
        try:
            with self._lock, self._connect() as src:
                dst = sqlite3.connect(str(tmp))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            return tmp.read_bytes()
        finally:
            tmp.unlink(missing_ok=True)

    # -------------------- OAuth 2.0 Config, Identity & Profile --------------------

    def get_oauth_config(self, *, include_secret: bool = False) -> dict[str, Any]:
        s = self.get_system_settings()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM system_settings WHERE key='oauth_client_secret_enc'").fetchone()
        secret_enc = ""
        if row:
            try:
                secret_enc = str(json.loads(row["value_json"]) or "")
            except ValueError:
                secret_enc = ""
        endpoints = derive_oauth_endpoints(s)
        out: dict[str, Any] = {
            "oauth_enabled": bool(s.get("oauth_enabled", False)),
            "oauth_provider_name": str(s.get("oauth_provider_name") or "小安主站"),
            "oauth_base_url": str(s.get("oauth_base_url") or "https://app.22codex.xyz/oauth2"),
            "oauth_authorize_url": str(s.get("oauth_authorize_url") or ""),
            "oauth_token_url": str(s.get("oauth_token_url") or ""),
            "oauth_userinfo_url": str(s.get("oauth_userinfo_url") or ""),
            "oauth_quota_url": str(s.get("oauth_quota_url") or ""),
            "oauth_tokens_url": str(s.get("oauth_tokens_url") or ""),
            "oauth_token_reveal_url": str(s.get("oauth_token_reveal_url") or ""),
            "oauth_client_id": str(s.get("oauth_client_id") or ""),
            "oauth_scopes": str(s.get("oauth_scopes") or "profile quota tokens"),
            "oauth_auto_register": bool(s.get("oauth_auto_register", True)),
            "oauth_allow_token_sync": bool(s.get("oauth_allow_token_sync", True)),
            "oauth_only_login": bool(s.get("oauth_only_login", False)),
            "oauth_topup_url": str(s.get("oauth_topup_url") or "https://app.22codex.xyz/console/topup"),
            "has_client_secret": bool(secret_enc),
            "derived_endpoints": endpoints,
        }
        if include_secret and secret_enc:
            out["oauth_client_secret"] = self.crypto.decrypt_secret(secret_enc, "system:oauth_client_secret")
        elif include_secret:
            out["oauth_client_secret"] = ""
        return out

    def update_oauth_config(self, actor: dict[str, Any], payload: dict[str, Any], ip: str = "") -> dict[str, Any]:
        updates: dict[str, Any] = {}
        for bool_key in ("oauth_enabled", "oauth_auto_register", "oauth_allow_token_sync", "oauth_only_login"):
            if bool_key in payload:
                updates[bool_key] = bool(payload[bool_key])
        if "oauth_provider_name" in payload:
            updates["oauth_provider_name"] = clean(payload["oauth_provider_name"])[:40] or "小安主站"
        if "oauth_client_id" in payload:
            updates["oauth_client_id"] = clean(payload["oauth_client_id"])[:120]
        if "oauth_scopes" in payload:
            updates["oauth_scopes"] = clean(payload["oauth_scopes"])[:200] or "profile quota tokens"
        for url_key, label in (
            ("oauth_base_url", "OAuth 基础地址"),
            ("oauth_authorize_url", "Authorize 地址"),
            ("oauth_token_url", "Token 地址"),
            ("oauth_userinfo_url", "UserInfo 地址"),
            ("oauth_quota_url", "额度查询地址"),
            ("oauth_tokens_url", "密钥列表地址"),
            ("oauth_token_reveal_url", "密钥同步地址"),
            ("oauth_topup_url", "主站充值地址"),
        ):
            if url_key in payload:
                updates[url_key] = validate_oauth_url(payload[url_key], label=label)

        now = now_iso()
        with self._lock, self._connect() as conn:
            for k, v in updates.items():
                conn.execute(
                    "INSERT INTO system_settings(key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
            if payload.get("oauth_client_secret"):
                raw_sec = str(payload["oauth_client_secret"]).strip()
                if len(raw_sec) < 8:
                    raise ValueError("Client Secret 长度不能少于 8 个字符")
                sec_enc = self.crypto.encrypt_secret(raw_sec, "system:oauth_client_secret")
                conn.execute(
                    "INSERT INTO system_settings(key, value_json, updated_at) VALUES ('oauth_client_secret_enc', ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (json.dumps(sec_enc), now),
                )
            elif payload.get("clear_client_secret"):
                conn.execute("DELETE FROM system_settings WHERE key='oauth_client_secret_enc'")

        merged_cfg = self.get_oauth_config(include_secret=False)
        if merged_cfg["oauth_enabled"] and (not merged_cfg["oauth_client_id"] or not merged_cfg["has_client_secret"]):
            raise ValueError("启用 OAuth 授权登录须同时填写 Client ID 与 Client Secret")
        self.log_audit(actor["id"], actor["username"], "admin.oauth.update", "oauth", ip, {k: v for k, v in updates.items()})
        return merged_cfg

    def create_oauth_state(
        self,
        *,
        provider: str,
        action: str,
        bind_user_id: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> str:
        raw_state = self.crypto.generate_token(24)
        sh = self.crypto.hash_token(raw_state)
        ver_enc = self.crypto.encrypt_secret(code_verifier, f"oauth_state:{sh}")
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM oauth_states WHERE expires_at <= ?", (now_ts,))
            conn.execute(
                "INSERT INTO oauth_states(state_hash, provider, action, bind_user_id, code_verifier_enc, redirect_uri, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sh, provider, action, clean(bind_user_id), ver_enc, redirect_uri, now_ts + 300),
            )
        return raw_state

    def consume_oauth_state(self, raw_state: str) -> dict[str, Any] | None:
        if not raw_state:
            return None
        sh = self.crypto.hash_token(raw_state)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM oauth_states WHERE state_hash=?", (sh,)).fetchone()
            conn.execute("DELETE FROM oauth_states WHERE state_hash=?", (sh,))
            if not row or row["expires_at"] <= now_ts:
                return None
        return {
            "provider": row["provider"],
            "action": row["action"],
            "bind_user_id": row["bind_user_id"],
            "redirect_uri": row["redirect_uri"],
            "code_verifier": self.crypto.decrypt_secret(row["code_verifier_enc"], f"oauth_state:{sh}"),
        }

    def _next_available_username(self, conn: sqlite3.Connection, preferred: str, subject: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_.-]+", "_", clean(preferred)).strip("._-")[:24]
        if len(base) < 3:
            base = f"user_{re.sub(r'[^A-Za-z0-9]+', '', subject)[:12] or secrets.token_hex(4)}"
        if not conn.execute("SELECT 1 FROM users WHERE username_lower=?", (base.lower(),)).fetchone():
            return base
        for idx in range(1, 20):
            cand = f"{base[:24]}_{idx}"
            if not conn.execute("SELECT 1 FROM users WHERE username_lower=?", (cand.lower(),)).fetchone():
                return cand
        return f"{base[:20]}_{secrets.token_hex(4)}"

    @staticmethod
    def _link_context(cfg: dict[str, Any]) -> list[str]:
        return [cfg["oauth_client_id"], cfg["derived_endpoints"]["userinfo_url"]]

    def prepare_oauth_link(
        self, *, provider: str, userinfo: dict[str, Any], token_payload: dict[str, Any],
        quota_snapshot: dict[str, Any] | None, cfg: dict[str, Any],
    ) -> str:
        """Return a short-lived browser ticket only when this subject is unbound."""
        subject = clean(userinfo.get("sub"))
        if not subject or not token_payload.get("access_token"):
            raise ValueError("主站授权信息不完整，请重新授权")
        with self._lock, self._connect() as conn:
            if conn.execute(
                "SELECT 1 FROM user_oauth_identities WHERE provider=? AND subject=?", (provider, subject)
            ).fetchone():
                return ""
            now = time.time()
            ttl = min(self.OAUTH_LINK_TTL, int(token_payload.get("expires_in") or 86400))
            if ttl <= 0:
                raise ValueError("主站授权已过期，请重新登录")
            ticket = self.crypto.generate_token()
            key = self.crypto.hash_token(ticket)
            payload = {
                "provider": provider, "context": self._link_context(cfg),
                "userinfo": {k: clean(userinfo.get(k)) for k in ("sub", "username", "display_name", "email", "group")},
                "token_payload": {**token_payload, "issued_at": now},
                "quota_snapshot": quota_snapshot,
            }
            ciphertext = self.crypto.encrypt_secret(json.dumps(payload), f"oauth_link:{key}")
            conn.execute("DELETE FROM pending_oauth_links WHERE expires_at<=?", (now,))
            conn.execute("INSERT INTO pending_oauth_links VALUES (?, ?, ?, ?)",
                         (key, self.crypto.generate_token(16), ciphertext, now + ttl))
            return ticket

    def pending_oauth_link(self, ticket: str) -> dict[str, Any] | None:
        return self.oauth_link_status(ticket)[0]

    def oauth_link_status(self, ticket: str) -> tuple[dict[str, Any] | None, str]:
        """Read only. A missing browser cookie is not evidence of expiry."""
        if not ticket:
            return None, "missing_cookie"
        key = self.crypto.hash_token(ticket)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM pending_oauth_links WHERE ticket_hash=?", (key,)).fetchone()
        if not row:
            return None, "unavailable"
        if row["expires_at"] <= time.time():
            return None, "expired"
        cfg = self.get_oauth_config()
        if not cfg["oauth_enabled"]:
            return None, "config_changed"
        payload = json.loads(self.crypto.decrypt_secret(row["payload_enc"], f"oauth_link:{key}"))
        if payload["context"] != self._link_context(cfg):
            return None, "config_changed"
        info = payload["userinfo"]
        return {"id": row["request_id"], "name": info.get("username") or info.get("display_name") or "主站用户",
                "quick_register": cfg["oauth_auto_register"], "expires_at": row["expires_at"]}, ""

    def cancel_oauth_link(self, ticket: str) -> None:
        if ticket:
            with self._lock, self._connect() as conn:
                conn.execute("DELETE FROM pending_oauth_links WHERE ticket_hash=?", (self.crypto.hash_token(ticket),))

    def _take_oauth_link(self, conn: sqlite3.Connection, ticket: str, request_id: str) -> dict[str, Any]:
        # This delete and the account/identity writes share one transaction.
        key = self.crypto.hash_token(ticket)
        row = conn.execute(
            "SELECT * FROM pending_oauth_links WHERE ticket_hash=? AND request_id=? AND expires_at>?",
            (key, request_id, time.time()),
        ).fetchone()
        if not row:
            raise ValueError("绑定请求已过期或已变更，请重新授权")
        payload = json.loads(self.crypto.decrypt_secret(row["payload_enc"], f"oauth_link:{key}"))
        cfg = self.get_oauth_config()
        if not cfg["oauth_enabled"] or payload.pop("context") != self._link_context(cfg):
            raise ValueError("主站登录配置已更改，请重新授权")
        if conn.execute("SELECT 1 FROM user_oauth_identities WHERE provider=? AND subject=?",
                        (payload["provider"], payload["userinfo"]["sub"])).fetchone():
            raise ValueError("该主站账号已完成绑定，请重新使用主站登录")
        conn.execute("DELETE FROM pending_oauth_links WHERE ticket_hash=?", (key,))
        return payload

    def link_authenticated_user(self, user_id: str, ticket: str, request_id: str, ip: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            payload = self._take_oauth_link(conn, ticket, request_id)
            self._apply_oauth_identity(conn, **payload, action="bind", bind_user_id=user_id)
        user = self.get_user_by_id(user_id)
        assert user is not None
        self.log_audit(user_id, user["username"], "auth.oauth_bind", payload["userinfo"]["sub"], ip, {})
        return user

    def complete_oauth_login_or_bind(
        self,
        *,
        provider: str,
        action: str,
        bind_user_id: str,
        userinfo: dict[str, Any],
        token_payload: dict[str, Any],
        quota_snapshot: dict[str, Any] | None = None,
        ip: str = "",
    ) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            target_uid, audit_act = self._apply_oauth_identity(
                conn, provider=provider, action=action, bind_user_id=bind_user_id,
                userinfo=userinfo, token_payload=token_payload, quota_snapshot=quota_snapshot,
            )
        sub = clean(userinfo.get("sub"))
        r_user = clean(userinfo.get("username"))
        self.user_outputs_dir(target_uid).mkdir(parents=True, exist_ok=True)
        user_obj = self.get_user_by_id(target_uid)
        assert user_obj is not None
        self.log_audit(target_uid, user_obj["username"], audit_act, sub, ip, {"provider": provider, "remote_username": r_user})
        return user_obj

    def _apply_oauth_identity(
        self,
        conn: sqlite3.Connection,
        *,
        provider: str,
        action: str,
        bind_user_id: str,
        userinfo: dict[str, Any],
        token_payload: dict[str, Any],
        quota_snapshot: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        sub = clean(userinfo.get("sub"))
        if not sub:
            raise ValueError("主站用户信息缺少唯一标识 sub")
        r_user = clean(userinfo.get("username"))
        r_disp = clean(userinfo.get("display_name"))[:40]
        r_mail = clean(userinfo.get("email"))[:120]
        r_grp = clean(userinfo.get("group") or "default")[:40]
        access_tok = str(token_payload.get("access_token") or "")
        refresh_tok = str(token_payload.get("refresh_token") or "")
        exp_in = int(token_payload.get("expires_in") or 86400)
        tok_exp_ts = float(token_payload.get("issued_at") or time.time()) + max(1, exp_in)
        if tok_exp_ts <= time.time():
            raise ValueError("主站授权已过期，请重新登录")
        now = now_iso()
        q_json = json.dumps(quota_snapshot or {}, ensure_ascii=False)
        q_at = now if quota_snapshot else ""

        existing_ident = conn.execute(
            "SELECT * FROM user_oauth_identities WHERE provider=? AND subject=?",
            (provider, sub),
        ).fetchone()

        if action == "bind":
            if not bind_user_id:
                raise ValueError("未登录账号无法执行 OAuth 绑定")
            u_row = conn.execute("SELECT * FROM users WHERE id=?", (bind_user_id,)).fetchone()
            if not u_row or u_row["status"] != "active":
                raise ValueError("当前账号不可用")
            if existing_ident and existing_ident["user_id"] != bind_user_id:
                raise ValueError("该主站账号已绑定了其他工作台账号，请勿重复绑定")
            current = conn.execute(
                "SELECT subject FROM user_oauth_identities WHERE user_id=? AND provider=?",
                (bind_user_id, provider),
            ).fetchone()
            if current and current["subject"] != sub:
                raise ValueError("此工作台账号已绑定其他主站账号，请先在个人资料中解绑")
            acc_enc = self.crypto.encrypt_secret(access_tok, f"oauth:{bind_user_id}:{provider}")
            ref_enc = self.crypto.encrypt_secret(refresh_tok, f"oauth:{bind_user_id}:{provider}") if refresh_tok else (existing_ident["refresh_token_enc"] if existing_ident else "")
            conn.execute(
                "INSERT INTO user_oauth_identities(id, user_id, provider, subject, remote_username, remote_display_name, remote_email, remote_group, access_token_enc, refresh_token_enc, token_expires_at, quota_json, quota_updated_at, bound_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, provider) DO UPDATE SET subject=excluded.subject, remote_username=excluded.remote_username, "
                "remote_display_name=excluded.remote_display_name, remote_email=excluded.remote_email, remote_group=excluded.remote_group, "
                "access_token_enc=excluded.access_token_enc, refresh_token_enc=excluded.refresh_token_enc, token_expires_at=excluded.token_expires_at, "
                "quota_json=CASE WHEN excluded.quota_json!='{}' THEN excluded.quota_json ELSE user_oauth_identities.quota_json END, "
                "quota_updated_at=CASE WHEN excluded.quota_updated_at!='' THEN excluded.quota_updated_at ELSE user_oauth_identities.quota_updated_at END, "
                "updated_at=excluded.updated_at",
                (
                    existing_ident["id"] if existing_ident else f"oai_{secrets.token_hex(8)}",
                    bind_user_id,
                    provider,
                    sub,
                    r_user,
                    r_disp,
                    r_mail,
                    r_grp,
                    acc_enc,
                    ref_enc,
                    tok_exp_ts,
                    q_json,
                    q_at,
                    existing_ident["bound_at"] if existing_ident else now,
                    now,
                ),
            )
            next_src = "both" if u_row["has_local_password"] else "oauth"
            next_disp = u_row["display_name"] or r_disp
            next_mail = u_row["email"] or r_mail
            conn.execute(
                "UPDATE users SET auth_source=?, display_name=?, email=?, updated_at=? WHERE id=?",
                (next_src, next_disp, next_mail, now, bind_user_id),
            )
            target_uid = bind_user_id
            audit_act = "auth.oauth_bind"
        else:
            if not existing_ident:
                raise ValueError("主站账号尚未绑定，请重新授权并选择工作台账号")
            target_uid = existing_ident["user_id"]
            u_row = conn.execute("SELECT * FROM users WHERE id=?", (target_uid,)).fetchone()
            if not u_row or u_row["status"] != "active":
                raise ValueError("绑定的工作台账号已被禁用，请联系管理员")
            acc_enc = self.crypto.encrypt_secret(access_tok, f"oauth:{target_uid}:{provider}")
            ref_enc = self.crypto.encrypt_secret(refresh_tok, f"oauth:{target_uid}:{provider}") if refresh_tok else existing_ident["refresh_token_enc"]
            conn.execute(
                "UPDATE user_oauth_identities SET remote_username=?, remote_display_name=?, remote_email=?, remote_group=?, access_token_enc=?, refresh_token_enc=?, token_expires_at=?, "
                "quota_json=CASE WHEN ?!='' THEN ? ELSE quota_json END, quota_updated_at=CASE WHEN ?!='' THEN ? ELSE quota_updated_at END, updated_at=? WHERE id=?",
                (r_user, r_disp, r_mail, r_grp, acc_enc, ref_enc, tok_exp_ts, q_at, q_json, q_at, q_at, now, existing_ident["id"]),
            )
            conn.execute("UPDATE users SET last_login_at=?, updated_at=? WHERE id=?", (now, now, target_uid))
            audit_act = "auth.oauth_login"
        return target_uid, audit_act

    def get_user_oauth_identity(self, user_id: str, *, provider: str = "newapi", include_tokens: bool = False) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_oauth_identities WHERE user_id=? AND provider=?",
                (user_id, provider),
            ).fetchone()
        if not row:
            return None
        try:
            quota = json.loads(row["quota_json"] or "{}")
        except ValueError:
            quota = {}
        out: dict[str, Any] = {
            "id": row["id"],
            "provider": row["provider"],
            "subject": row["subject"],
            "remote_username": row["remote_username"],
            "remote_display_name": row["remote_display_name"],
            "remote_email": row["remote_email"],
            "remote_group": row["remote_group"],
            "token_expires_at": float(row["token_expires_at"] or 0),
            "quota": quota if isinstance(quota, dict) else {},
            "quota_updated_at": row["quota_updated_at"],
            "bound_at": row["bound_at"],
        }
        if include_tokens:
            out["access_token"] = self.crypto.decrypt_secret(row["access_token_enc"], f"oauth:{user_id}:{provider}") if row["access_token_enc"] else ""
            out["refresh_token"] = self.crypto.decrypt_secret(row["refresh_token_enc"], f"oauth:{user_id}:{provider}") if row["refresh_token_enc"] else ""
        return out

    def update_user_oauth_tokens(
        self,
        user_id: str,
        *,
        provider: str = "newapi",
        access_token: str,
        refresh_token: str = "",
        expires_in: int = 86400,
    ) -> None:
        acc_enc = self.crypto.encrypt_secret(access_token, f"oauth:{user_id}:{provider}")
        now = now_iso()
        exp_ts = time.time() + max(60, int(expires_in))
        with self._lock, self._connect() as conn:
            if refresh_token:
                ref_enc = self.crypto.encrypt_secret(refresh_token, f"oauth:{user_id}:{provider}")
                conn.execute(
                    "UPDATE user_oauth_identities SET access_token_enc=?, refresh_token_enc=?, token_expires_at=?, updated_at=? WHERE user_id=? AND provider=?",
                    (acc_enc, ref_enc, exp_ts, now, user_id, provider),
                )
            else:
                conn.execute(
                    "UPDATE user_oauth_identities SET access_token_enc=?, token_expires_at=?, updated_at=? WHERE user_id=? AND provider=?",
                    (acc_enc, exp_ts, now, user_id, provider),
                )

    def update_user_oauth_quota_cache(self, user_id: str, quota_data: dict[str, Any], *, provider: str = "newapi") -> None:
        now = now_iso()
        grp = clean(quota_data.get("group") or "default")[:40]
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE user_oauth_identities SET quota_json=?, quota_updated_at=?, remote_group=?, updated_at=? WHERE user_id=? AND provider=?",
                (json.dumps(quota_data, ensure_ascii=False), now, grp, now, user_id, provider),
            )

    def unbind_user_oauth(self, user_id: str, *, provider: str = "newapi", ip: str = "") -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise ValueError("用户不存在")
            if not row["has_local_password"] or not row["password_hash"]:
                raise ValueError("纯 OAuth 账号请先在「账号安全」中设置本地密码，再解除主站 OAuth 绑定")
            cur = conn.execute("DELETE FROM user_oauth_identities WHERE user_id=? AND provider=?", (user_id, provider))
            if cur.rowcount == 0:
                raise ValueError("尚未绑定主站 OAuth 账号")
            conn.execute("UPDATE users SET auth_source='local', updated_at=? WHERE id=?", (now_iso(), user_id))
        self.log_audit(user_id, row["username"], "auth.oauth_unbind", provider, ip, {})
        return {"unbound": True}

    def get_user_profile(self, user_id: str) -> dict[str, Any]:
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("用户不存在")
        sys_cfg = self.get_system_settings()
        oauth_cfg = self.get_oauth_config(include_secret=False)
        oauth_ident = self.get_user_oauth_identity(user_id, include_tokens=False)
        with self._lock, self._connect() as conn:
            m_row = conn.execute(
                "SELECT SUM(CASE WHEN media_type='image' THEN 1 ELSE 0 END) AS img_cnt, "
                "SUM(CASE WHEN media_type='video' THEN 1 ELSE 0 END) AS vid_cnt, "
                "COALESCE(SUM(bytes), 0) AS used_bytes FROM media_assets WHERE user_id=?",
                (user_id,),
            ).fetchone()
            s_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM prompt_submissions WHERE user_id=? GROUP BY status",
                (user_id,),
            ).fetchall()
        sub_stats = {"pending": 0, "approved": 0, "rejected": 0, "withdrawn": 0}
        for sr in s_rows:
            if sr["status"] in sub_stats:
                sub_stats[sr["status"]] = int(sr["cnt"] or 0)

        quota_mb = user.get("storage_quota_mb")
        if quota_mb is None and user["role"] != "admin":
            quota_mb = int(sys_cfg.get("default_storage_quota_mb", 2048) or 2048)
        img_days = None if (user["role"] == "admin" or user["exempt_cleanup"]) else (
            user["image_retention_days"] if user["image_retention_days"] is not None else int(sys_cfg.get("default_image_retention_days", 2) or 0)
        )
        vid_days = None if (user["role"] == "admin" or user["exempt_cleanup"]) else (
            user["video_retention_days"] if user["video_retention_days"] is not None else int(sys_cfg.get("default_video_retention_days", 2) or 0)
        )
        return {
            "user": user,
            "oauth": {
                "enabled": bool(oauth_cfg["oauth_enabled"] and oauth_cfg["oauth_client_id"] and oauth_cfg["has_client_secret"]),
                "provider_name": oauth_cfg["oauth_provider_name"],
                "allow_token_sync": bool(oauth_cfg["oauth_allow_token_sync"]),
                "topup_url": oauth_cfg["oauth_topup_url"],
                "bound": bool(oauth_ident),
                "identity": oauth_ident,
            },
            "stats": {
                "image_count": int((m_row["img_cnt"] if m_row else 0) or 0),
                "video_count": int((m_row["vid_cnt"] if m_row else 0) or 0),
                "used_bytes": int((m_row["used_bytes"] if m_row else 0) or 0),
                "quota_mb": 0 if user["role"] == "admin" else int(quota_mb or 0),
                "image_retention_days": img_days,
                "video_retention_days": vid_days,
                "submissions": sub_stats,
            },
        }

    def update_user_profile(self, user_id: str, payload: dict[str, Any], ip: str = "") -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if "display_name" in payload:
            updates["display_name"] = clean(payload["display_name"])[:40]
        if "bio" in payload:
            updates["bio"] = str(payload["bio"] or "").strip()[:240]
        if "email" in payload:
            mail = clean(payload["email"])[:120]
            if mail and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", mail):
                raise ValueError("邮箱格式不正确")
            updates["email"] = mail
        if not updates:
            return self.get_user_profile(user_id)
        now = now_iso()
        set_clauses = ", ".join(f"{k}=?" for k in updates)
        with self._lock, self._connect() as conn:
            conn.execute(
                f"UPDATE users SET {set_clauses}, updated_at=? WHERE id=?",
                (*updates.values(), now, user_id),
            )
        user = self.get_user_by_id(user_id)
        assert user is not None
        self.log_audit(user_id, user["username"], "user.profile.update", user_id, ip, updates)
        return self.get_user_profile(user_id)

    def set_user_avatar(self, user_id: str, raw_bytes: bytes, mime_hint: str = "", ip: str = "") -> dict[str, Any]:
        opt = optimize_cover_image(raw_bytes, fallback_mime=mime_hint, max_full_side=256, max_thumb_side=128, full_quality=82)
        u_dir = (self.users_dir / user_id).resolve()
        u_dir.mkdir(parents=True, exist_ok=True)
        for old_ext in (".webp", ".png", ".jpg", ".jpeg", ".gif"):
            old_p = u_dir / f"avatar{old_ext}"
            if old_p.is_file():
                old_p.unlink(missing_ok=True)
        ext = str(opt["full_ext"])
        fname = f"avatar{ext}"
        target = u_dir / fname
        tmp = u_dir / f".avatar.{secrets.token_hex(4)}.tmp"
        tmp.write_bytes(opt["full_bytes"])
        try:
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE users SET avatar_rel=?, updated_at=? WHERE id=?", (fname, now_iso(), user_id))
        user = self.get_user_by_id(user_id)
        assert user is not None
        self.log_audit(user_id, user["username"], "user.avatar.update", user_id, ip, {"bytes": len(opt["full_bytes"])})
        return self.get_user_profile(user_id)

    def get_user_avatar_file(self, user_id: str) -> Path | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT avatar_rel FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not row["avatar_rel"]:
            return None
        base_dir = (self.users_dir / user_id).resolve()
        raw_p = base_dir / row["avatar_rel"]
        if raw_p.is_symlink():
            return None
        target = raw_p.resolve()
        if target.parent != base_dir or target.is_symlink() or not target.is_file():
            return None
        return target
