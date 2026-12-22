"""Per-user isolated workspace, AES-256-GCM encrypted connection vault, and background retention worker."""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

import h3_video
import job_center
import sdj_video
from workflow_store import WorkflowStore
from agent_bridge import AgentManager
from auth_db import AuthDB, MEDIA_EXTS, VIDEO_EXTS, file_sha256_id, now_iso
from connection_store import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    clean,
    require_connection_address,
    validate_api_key,
)
from image_relay import MODELS as IMAGE_MODELS


def _clean_multiline(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


class EncryptedUserSettings:
    """Drop-in replacement for Settings backed by AuthDB AES-256-GCM encrypted vault (zero shared/env keys)."""

    def __init__(
        self,
        db: AuthDB,
        user_id: str,
        *,
        probe_models_fn: Callable[[str, str, str, str], dict[str, Any]],
        fallback_model_kind_fn: Callable[[str], str],
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.lock = threading.RLock()
        self._probe_models = probe_models_fn
        self._fallback_model_kind = fallback_model_kind_fn

    @staticmethod
    def _connection_id(value: object) -> str:
        cid = clean(value)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", cid):
            raise ValueError("invalid connection id")
        return cid

    @staticmethod
    def _connection_name(value: object) -> str:
        name = clean(value)
        if not name or len(name) > 60:
            raise ValueError("连接名称不能为空且不能超过 60 个字符")
        return name

    @staticmethod
    def _models(value: object, limit: int = 400) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("models must be an array")
        return list(dict.fromkeys(clean(item) for item in value if clean(item)))[:limit]

    def cli_agent_paths(self) -> dict[str, str]:
        prefs = self.db.get_user_preferences(self.user_id)
        raw = prefs.get("cli_agent_paths") or {}
        return {k: clean(raw.get(k))[:400] for k in ("codex", "claude", "agy") if clean(raw.get(k))}

    def set_cli_agent_paths(self, payload: dict[str, Any]) -> dict[str, str]:
        current = self.cli_agent_paths()
        for k in ("codex", "claude", "agy"):
            if k in payload:
                val = clean(payload.get(k))[:400]
                if val:
                    current[k] = val
                else:
                    current.pop(k, None)
        updated = self.db.update_user_preferences(self.user_id, cli_agent_paths=current)
        return dict(updated.get("cli_agent_paths") or {})

    def set_keyring_options(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "auto_route_groups" in payload:
            self.db.update_user_preferences(self.user_id, auto_route_groups=bool(payload.get("auto_route_groups")))
        return self.snapshot()

    def _stored_snapshot(self, row: dict[str, Any]) -> dict[str, Any]:
        raw_models = self._models(row.get("models", []))
        clean_image: list[str] = []
        displaced_chat: list[str] = []
        for m in raw_models:
            mlow = m.lower()
            if mlow.startswith("gpt-") and not mlow.startswith("gpt-image-"):
                displaced_chat.append(m)
            else:
                clean_image.append(m)

        base_url = row.get("base_url") or DEFAULT_BASE_URL
        all_models = list(dict.fromkeys(clean_image))
        video_models: list[str] = []
        chat_models = list(displaced_chat)
        detected_groups: list[str] = [
            clean(item)[:60] for item in (row.get("detected_groups") or []) if clean(item)
        ][:20]

        # Partition persisted models if synced previously
        for m in self._models(row.get("models", []), 600):
            kind = self._fallback_model_kind(m)
            if m in IMAGE_MODELS:
                if m not in clean_image:
                    clean_image.append(m)
            elif h3_video.is_h3_model(m) or sdj_video.is_json_model(m) or m.lower() == "happywan" or kind == "video":
                canon = h3_video.MODEL if h3_video.is_h3_model(m) else m
                if canon not in video_models:
                    video_models.append(canon)
            elif kind == "chat" and m not in chat_models:
                chat_models.append(m)

        if base_url == DEFAULT_BASE_URL:
            clean_image = list(IMAGE_MODELS)
            video_models = list({
                m.lower(): (h3_video.MODEL if h3_video.is_h3_model(m) else m)
                for m in [*video_models, "happywan", *sdj_video.JSON_MODELS, *h3_video.MODELS]
            }.values())
        else:
            clean_image = [m for m in clean_image if m in IMAGE_MODELS]
        video_models = [m for m in video_models if m not in IMAGE_MODELS]
        all_models = list(dict.fromkeys([*all_models, *clean_image, *video_models]))
        chat_models = [
            m for m in chat_models
            if m not in ("happywan", *sdj_video.JSON_MODELS)
            and not h3_video.is_h3_model(m)
            and m not in IMAGE_MODELS
            and self._fallback_model_kind(m)
        ]

        default_model = clean(row.get("default_model") or DEFAULT_MODEL)[:120]
        if default_model not in IMAGE_MODELS and not self._fallback_model_kind(default_model):
            default_model = DEFAULT_MODEL

        return {
            "id": row["id"],
            "name": row["name"] or "未命名连接",
            "base_url": base_url,
            "default_model": default_model,
            "models": clean_image,
            "video_models": video_models,
            "chat_models": chat_models,
            "all_models": all_models,
            "detected_groups": detected_groups,
            "model_scope": clean(row.get("model_scope")) or "auto",
            "m2a_protocol": False,
            "models_synced_at": row.get("models_synced_at", ""),
            "key_configured": bool(row.get("key_configured")),
            "key_storage": "server_vault",
            "key_source": "server_vault" if row.get("key_configured") else "none",
            "key_hint": row.get("key_hint", ""),
            "persistent_secret_storage": True,
            "readonly": False,
            "remote_token_id": row.get("remote_token_id", ""),
            "remote_group": row.get("remote_group", ""),
            "remote_remain_quota": row.get("remote_remain_quota"),
            "remote_unlimited_quota": bool(row.get("remote_unlimited_quota")),
        }

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            prefs = self.db.get_user_preferences(self.user_id)
            auto_route = prefs.get("auto_route_groups", True) is not False
            stored_rows = self.db.list_user_connections(self.user_id)
            connections = [self._stored_snapshot(row) for row in stored_rows]
            active_id = next((r["id"] for r in stored_rows if r.get("is_active")), "")
            if not any(c["id"] == active_id for c in connections):
                active_id = next((c["id"] for c in connections if c.get("key_configured")), connections[0]["id"] if connections else "")
            active = next((c for c in connections if c["id"] == active_id), None)

        fallback = {
            "id": "",
            "name": "未配置",
            "base_url": DEFAULT_BASE_URL,
            "default_model": DEFAULT_MODEL,
            "key_configured": False,
            "key_storage": "server_vault",
            "key_source": "none",
            "key_hint": "",
            "persistent_secret_storage": True,
            "models": [],
            "video_models": [],
            "chat_models": [],
            "all_models": [],
            "detected_groups": [],
            "m2a_protocol": False,
            "models_synced_at": "",
            "readonly": False,
        }
        active = active or fallback

        keyring_image: list[str] = []
        keyring_video: list[str] = []
        keyring_chat: list[str] = []
        owners: dict[str, dict[str, str]] = {}
        for conn in connections:
            if not conn.get("key_configured"):
                continue
            for m in conn.get("models") or []:
                if m not in keyring_image:
                    keyring_image.append(m)
                owners.setdefault(m, {"id": conn["id"], "name": conn["name"]})
            for m in conn.get("video_models") or []:
                if m not in keyring_video:
                    keyring_video.append(m)
                owners.setdefault(m, {"id": conn["id"], "name": conn["name"]})
            for m in conn.get("chat_models") or []:
                if m not in keyring_chat:
                    keyring_chat.append(m)
                owners.setdefault(m, {"id": conn["id"], "name": conn["name"]})

        keyring_chat.sort(key=lambda mid: (1 if mid.lower() == "gpt-6" else 0))

        return {
            "schema_version": 4,
            "auto_route_groups": auto_route,
            "cli_agent_paths": self.cli_agent_paths(),
            "active_connection_id": active_id,
            "active_connection": active,
            "connections": connections,
            "keyring": {
                "image_models": keyring_image,
                "video_models": keyring_video,
                "chat_models": keyring_chat,
                "model_owners": owners,
            },
            "base_url": active["base_url"],
            "default_model": active["default_model"],
            "key_configured": active["key_configured"],
            "key_source": active["key_source"],
            "key_hint": active["key_hint"],
            "persistent_secret_storage": True,
            "models": active["models"],
        }

    def _collect_models_for_storage(self, payload: dict[str, Any], existing_models: list[str] | None = None) -> list[str]:
        combined: list[str] = []
        found_explicit = False
        for field in ("models", "video_models", "chat_models", "all_models"):
            if field in payload and isinstance(payload[field], list):
                found_explicit = True
                for item in payload[field]:
                    tok = clean(item)
                    if tok and tok not in combined:
                        combined.append(tok)
        if not found_explicit and existing_models:
            return list(existing_models)
        return combined[:800]

    @staticmethod
    def _detected_groups(value: object) -> list[str] | None:
        """None 表示"本次不修改分组"，[] 表示清空。"""
        if not isinstance(value, list):
            return None
        return list(dict.fromkeys(clean(item)[:60] for item in value if clean(item)))[:20]

    @staticmethod
    def _model_scope(value: object) -> str | None:
        """密钥用途：auto（按已同步模型推断）/ image / video / audio / chat / image_video / all。"""
        if value is None:
            return None
        scope = clean(value).lower()
        if not scope:
            return None
        return scope if scope in {"auto", "image", "video", "audio", "chat", "image_video", "all"} else "auto"

    def create(self, payload: dict[str, Any], request_headers: dict[str, str] | None = None) -> dict[str, Any]:
        require_connection_address(payload, DEFAULT_BASE_URL)
        cid = secrets.token_hex(6)
        name = self._connection_name(payload.get("name") or "新连接")
        default_model = clean(payload.get("default_model") or DEFAULT_MODEL)[:120]
        if not default_model:
            raise ValueError("默认模型不能为空")
        api_key = str(payload.get("api_key") or "").strip()
        if api_key:
            validate_api_key(api_key)
        models = self._collect_models_for_storage(payload)
        self.db.upsert_user_connection(
            self.user_id,
            cid,
            name=name,
            base_url=DEFAULT_BASE_URL,
            default_model=default_model,
            models=models,
            models_synced_at=clean(payload.get("models_synced_at")),
            raw_api_key=api_key,
            make_active=bool(payload.get("activate", True)),
            detected_groups=self._detected_groups(payload.get("detected_groups")),
            model_scope=self._model_scope(payload.get("model_scope")),
        )
        return self.snapshot()

    def update(self, connection_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        cid = self._connection_id(connection_id)
        require_connection_address(payload, DEFAULT_BASE_URL)
        stored = next((r for r in self.db.list_user_connections(self.user_id) if r["id"] == cid), None)
        if not stored:
            raise ValueError("连接配置不存在")
        name = self._connection_name(payload.get("name") or stored["name"])
        default_model = clean(payload.get("default_model") or stored["default_model"] or DEFAULT_MODEL)[:120]
        api_key = str(payload.get("api_key") or "").strip()
        if api_key:
            validate_api_key(api_key)
        clear_key = bool(payload.get("clear_api_key"))
        if clear_key:
            # Remove ciphertext cleanly by recreating without key if explicitly requested
            raw_key: str | None = None
            with self.db._lock, self.db._connect() as conn:
                conn.execute("UPDATE user_connections SET api_key_enc='', key_hint='' WHERE user_id=? AND id=?", (self.user_id, cid))
        else:
            raw_key = api_key if api_key else None
        models = self._collect_models_for_storage(payload, stored.get("models"))
        self.db.upsert_user_connection(
            self.user_id,
            cid,
            name=name,
            base_url=DEFAULT_BASE_URL,
            default_model=default_model,
            models=models,
            models_synced_at=clean(payload.get("models_synced_at") or stored.get("models_synced_at")),
            raw_api_key=raw_key,
            make_active=bool(payload.get("activate")),
            detected_groups=self._detected_groups(payload.get("detected_groups")),
            model_scope=self._model_scope(payload.get("model_scope")),
        )
        return self.snapshot()

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        snap = self.snapshot()
        cid = clean(payload.get("connection_id")) or snap.get("active_connection_id", "")
        if cid and any(c["id"] == cid for c in snap["connections"]):
            return self.update(cid, payload)
        return self.create(payload)

    def activate(self, connection_id: str) -> dict[str, Any]:
        cid = self._connection_id(connection_id)
        self.db.activate_user_connection(self.user_id, cid)
        return self.snapshot()

    def delete(self, connection_id: str) -> dict[str, Any]:
        cid = self._connection_id(connection_id)
        self.db.delete_user_connection(self.user_id, cid)
        return self.snapshot()

    @staticmethod
    def _snapshot_supports_model(conn_snapshot: dict[str, Any], target_model: str) -> bool:
        target = target_model.strip().lower()
        if not target:
            return False
        for field in ("all_models", "models", "video_models", "chat_models"):
            if any(clean(m).lower() == target for m in (conn_snapshot.get(field) or [])):
                return True
        return False

    def resolve(self, connection_id: object = "", target_model: object = "") -> dict[str, Any]:
        explicit_id = clean(connection_id)
        snap = self.snapshot()
        requested_id = explicit_id or snap.get("active_connection_id", "")
        model_name = clean(target_model)
        auto_route = snap.get("auto_route_groups", True) is not False
        ready_conns = [c for c in snap["connections"] if c.get("key_configured")]

        chosen = next((c for c in ready_conns if c["id"] == requested_id), None)
        if auto_route and model_name:
            chosen_synced = bool(chosen and (chosen.get("all_models") or chosen.get("models")))
            if explicit_id and chosen and self._snapshot_supports_model(chosen, model_name):
                pass
            elif not chosen or (chosen_synced and not self._snapshot_supports_model(chosen, model_name)):
                matched = next((c for c in ready_conns if self._snapshot_supports_model(c, model_name)), None)
                if matched:
                    chosen = matched

        if not chosen and ready_conns and not explicit_id:
            chosen = ready_conns[0]

        if not chosen:
            if not snap["connections"]:
                raise ValueError("请先在右上角「设置 → 密钥」中添加个人 API Key")
            raise ValueError("请先为当前连接配置有效的 API Key")

        cid = chosen["id"]
        raw_key = self.db.decrypt_user_connection_key(self.user_id, cid)
        if not raw_key:
            raise ValueError("请先为当前连接填写 API Key")
        return {
            "id": cid,
            "name": str(chosen["name"]),
            "api_key": validate_api_key(raw_key),
            "base_url": str(chosen["base_url"]),
            "default_model": str(chosen["default_model"]),
            "m2a_protocol": bool(chosen.get("m2a_protocol")),
        }

    def api_key(self, connection_id: object = "") -> str:
        try:
            return str(self.resolve(connection_id)["api_key"])
        except ValueError:
            return ""

    def base_url(self, connection_id: object = "") -> str:
        try:
            return str(self.resolve(connection_id)["base_url"])
        except ValueError:
            return DEFAULT_BASE_URL

    def default_model(self, connection_id: object = "") -> str:
        snap = self.snapshot()
        return str((snap.get("active_connection") or {}).get("default_model") or DEFAULT_MODEL)

    def test(self, payload: dict[str, Any]) -> dict[str, Any]:
        cid = clean(payload.get("connection_id"))
        base_url = DEFAULT_BASE_URL
        require_connection_address(payload, base_url)
        raw_key = str(payload.get("api_key") or "").strip()
        if not raw_key and cid:
            raw_key = self.db.decrypt_user_connection_key(self.user_id, self._connection_id(cid))
        if not raw_key:
            raise ValueError("请先填写 API Key")
        validate_api_key(raw_key)

        bundle = self._probe_models(base_url, raw_key, cid or "connection-test", clean(payload.get("name")) or "连接测试")
        image_models = self._models(bundle.get("models", []), 300)
        video_models = self._models(bundle.get("video_models", []), 200)
        chat_models = self._models(bundle.get("chat_models", []), 300)
        all_models = self._models(bundle.get("all_models", []), 500)
        detected_groups = self._models(bundle.get("detected_groups", []), 20)

        video_models = list({
            m.lower(): (h3_video.MODEL if h3_video.is_h3_model(m) else m)
            for m in [*video_models, "happywan", *sdj_video.JSON_MODELS, *h3_video.MODELS]
        }.values())
        image_models = list(IMAGE_MODELS)
        merged_for_storage = list(dict.fromkeys([*all_models, *image_models, *video_models, *chat_models]))

        if cid:
            stored = next((r for r in self.db.list_user_connections(self.user_id) if r["id"] == cid), None)
            if stored:
                self.db.upsert_user_connection(
                    self.user_id,
                    cid,
                    name=stored["name"],
                    base_url=DEFAULT_BASE_URL,
                    default_model=stored["default_model"],
                    models=merged_for_storage,
                    models_synced_at=now_iso(),
                    raw_api_key=raw_key if payload.get("api_key") else None,
                    make_active=False,
                    detected_groups=detected_groups,
                )

        return {
            "ok": True,
            "models": image_models,
            "video_models": video_models,
            "chat_models": chat_models,
            "all_models": list(dict.fromkeys([m for m in all_models if m not in IMAGE_MODELS] + image_models + video_models)),
            "detected_groups": detected_groups,
            "model_count": len(image_models),
            "total_model_count": len(all_models),
        }


class UserWorkspace:
    """Isolated runtime bundle for a single authenticated user."""

    def __init__(
        self,
        db: AuthDB,
        user_id: str,
        *,
        gallery: Any,
        settings: EncryptedUserSettings,
        jobs: Any,
        agent: AgentManager,
        workflows: Any = None,
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.gallery = gallery
        self.settings = settings
        self.jobs = jobs
        self.agent = agent
        self.workflows = workflows
        self.storage_lock = threading.RLock()

    def storage_snapshot(self) -> dict[str, Any]:
        stats = self.gallery.storage_stats()
        user = self.db.get_user_by_id(self.user_id) or {}
        sys_cfg = self.db.get_system_settings()
        quota_mb = user.get("storage_quota_mb")
        if quota_mb is None and user.get("role") != "admin":
            quota_mb = int(sys_cfg.get("default_storage_quota_mb", 2048) or 2048)
        return {
            "output_dir": f"用户空间 ({user.get('username', '')})",
            "default_output_dir": "",
            "source": "user_workspace",
            "locked": True,
            "quota_mb": 0 if user.get("role") == "admin" else int(quota_mb or 0),
            "role": user.get("role", "user"),
            **stats,
        }

    def apply_job_limits(self, user: dict[str, Any], sys_cfg: dict[str, Any]) -> int | None:
        cap = None if user.get("role") == "admin" else int(sys_cfg.get("max_user_concurrency") or 2)
        # Each account owns its gate. The single ordinary-user setting must allow
        # the full quota even when every task uses the same model and connection.
        self.jobs.apply_runtime_limits({
            "max_total": cap if cap is not None else sys_cfg.get("max_job_concurrency"),
            "max_per_model": cap if cap is not None else sys_cfg.get("max_model_concurrency"),
            "max_per_connection": cap if cap is not None else sys_cfg.get("max_connection_concurrency"),
        })
        self.jobs.retry_policy.max_attempts = max(
            1, min(10, int(sys_cfg.get("job_retry_max_attempts", 3) or 3))
        )
        return cap

    def create_job(self, payload: dict[str, Any], request_headers: dict[str, str] | None = None) -> dict[str, Any]:
        # Serialize admission through registration, never through generation itself.
        with self.storage_lock:
            user = self.db.get_user_by_id(self.user_id)
            if not user or user["status"] != "active":
                raise ValueError("账号不可用")
            cap = self.apply_job_limits(user, self.db.get_system_settings())
            if cap is not None:
                with self.jobs.lock:
                    active = sum(job_center.is_active(j.get("status")) for j in self.jobs.jobs.values())
                if active >= cap:
                    raise ValueError(f"当前账号已达上限（{cap} 个任务，图片和视频共用，含排队），请等待完成后再提交")
            self.db.check_user_quota(self.user_id)
            return self.jobs.create(payload, request_headers=request_headers)


class UserWorkspaceManager:
    """Manages per-user workspaces and background auto-retention cleanup."""

    def __init__(
        self,
        db: AuthDB,
        *,
        library: Any,
        ephemeral_refs: Any,
        gallery_factory: Callable[[AuthDB, str, Path], Any],
        jobs_factory: Callable[[Any, EncryptedUserSettings, Any], Any],
        probe_models_fn: Callable[[str, str, str, str], dict[str, Any]],
        fallback_model_kind_fn: Callable[[str], str],
        image_mime_fn: Callable[[bytes, str], str],
        search_prompts_fn: Callable[[str, str, int], list[dict[str, Any]]],
    ) -> None:
        self.db = db
        self.library = library
        self.ephemeral_refs = ephemeral_refs
        self._gallery_factory = gallery_factory
        self._jobs_factory = jobs_factory
        self._probe_models_fn = probe_models_fn
        self._fallback_model_kind_fn = fallback_model_kind_fn
        self._image_mime_fn = image_mime_fn
        self._search_prompts_fn = search_prompts_fn
        self._lock = threading.RLock()
        self._workspaces: dict[str, UserWorkspace] = {}
        self._stop_event = threading.Event()
        self._cleanup_thread: threading.Thread | None = None

    def start_retention_worker(self) -> None:
        if self._cleanup_thread and self._cleanup_thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            # Short initial wait so startup completes smoothly.
            if self._stop_event.wait(10.0):
                return
            while not self._stop_event.is_set():
                try:
                    self.db.run_cleanup(dry_run=False, trigger_type="auto")
                except Exception:
                    pass
                interval_mins = int(self.db.get_system_settings().get("cleanup_interval_minutes", 60) or 60)
                wait_secs = max(60.0, min(86400.0, interval_mins * 60.0))
                if self._stop_event.wait(wait_secs):
                    break

        self._cleanup_thread = threading.Thread(target=_loop, name="xiaoan-retention-worker", daemon=True)
        self._cleanup_thread.start()

    def stop_retention_worker(self) -> None:
        self._stop_event.set()

    def evict_user(self, user_id: str) -> None:
        with self._lock:
            self._workspaces.pop(user_id, None)

    def refresh_user_limits(self) -> None:
        with self._lock:
            workspaces = list(self._workspaces.values())
        sys_cfg = self.db.get_system_settings()
        for ws in workspaces:
            with ws.storage_lock:
                user = self.db.get_user_by_id(ws.user_id)
                if user:
                    ws.apply_job_limits(user, sys_cfg)

    def for_user(self, user_id: str) -> UserWorkspace:
        with self._lock:
            ws = self._workspaces.get(user_id)
            if ws is not None:
                return ws
            user = self.db.get_user_by_id(user_id) or {}
            trust_proxy = os.environ.get("XIAOAN_TRUST_PROXY", "").strip() == "1"
            allow_host_cli = (user.get("role") == "admin") and not trust_proxy
            output_dir = self.db.user_outputs_dir(user_id)
            output_dir.mkdir(parents=True, exist_ok=True)
            settings = EncryptedUserSettings(
                self.db,
                user_id,
                probe_models_fn=self._probe_models_fn,
                fallback_model_kind_fn=self._fallback_model_kind_fn,
            )
            gallery = self._gallery_factory(self.db, user_id, output_dir)
            jobs = self._jobs_factory(gallery, settings, self.ephemeral_refs)

            def resolve_vision(asset_id: str) -> tuple[str, str] | None:
                asset = gallery.get_asset(clean(asset_id))
                if not asset or asset.get("media_type") != "image":
                    return None
                try:
                    raw = asset["path"].read_bytes()
                    if not raw or len(raw) > 8 * 1024 * 1024:
                        return None
                    mime = self._image_mime_fn(raw, "image/png")
                    if mime == "application/octet-stream":
                        return None
                    return mime, base64.b64encode(raw).decode("ascii")
                except OSError:
                    return None

            def resolve_path(asset_id: str) -> Path | None:
                asset = gallery.get_asset(clean(asset_id))
                if not asset:
                    return None
                p = asset.get("path")
                return p if isinstance(p, Path) and p.is_file() else None

            def pref_image_model() -> str:
                imgs = settings.snapshot().get("keyring", {}).get("image_models") or []
                return DEFAULT_MODEL if DEFAULT_MODEL in imgs or not imgs else imgs[0]

            def pref_video_model() -> str:
                vids = settings.snapshot().get("keyring", {}).get("video_models") or []
                for cand in ("seedance2.5", "seedance2.5-flash", "seedance2.0", "wan-3.0"):
                    if cand in vids:
                        return cand
                return vids[0] if vids else "seedance2.5"

            ws = UserWorkspace(
                self.db,
                user_id,
                gallery=gallery,
                settings=settings,
                jobs=jobs,
                agent=None,  # populated below
            )
            ws.apply_job_limits(user, self.db.get_system_settings())
            ws.agent = AgentManager(
                output_dir,
                dispatch_job=ws.create_job,
                list_assets=lambda mtype, limit: gallery.recent_assets(mtype, limit),
                resolve_chat_connection=lambda cid, model: settings.resolve(cid, target_model=model),
                default_image_model=pref_image_model,
                default_video_model=pref_video_model,
                available_image_models=lambda: settings.snapshot().get("keyring", {}).get("image_models") or [],
                available_video_models=lambda: settings.snapshot().get("keyring", {}).get("video_models") or [],
                resolve_asset_vision=resolve_vision,
                resolve_asset_path=resolve_path,
                search_prompts=self._search_prompts_fn,
                cli_agent_paths=settings.cli_agent_paths,
                allow_host_cli=allow_host_cli,
            )
            # 阶段 2：流程 → 任务 → 作品 的可追溯关联；执行仍走 ws.create_job（含配额与并发闸门）
            ws.workflows = WorkflowStore(
                gallery,
                job_lookup=jobs.get,
                create_job=ws.create_job,
                asset_lookup=gallery.get_asset,
                archive_assets=lambda ids, project_id: gallery.action(
                    {"action": "move_project", "ids": list(ids), "project_id": project_id}
                ),
                active_project_id=lambda: gallery.active_project_id() or "default",
            )
            self._workspaces[user_id] = ws
            return ws
