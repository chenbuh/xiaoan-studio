#!/usr/bin/env python3
"""Run the local 小安 prompt browser and image generation studio."""

from __future__ import annotations

import argparse
import base64
import binascii
import copy
import hashlib
import io
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zipfile
from contextvars import ContextVar
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from agent_bridge import AgentManager
import analytics
from cover_optimizer import optimize_cover_image
from oauth_client import (
    OAuthRemoteError,
    build_authorize_url,
    derive_oauth_endpoints,
    exchange_code_for_token,
    fetch_oauth_quota,
    fetch_oauth_tokens,
    fetch_oauth_userinfo,
    generate_pkce_pair,
    refresh_oauth_token,
    reveal_oauth_token,
)
from connection_store import (
    CACHE_DIR,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    ENVIRONMENT_CONNECTION_ID,
    LEGACY_BASE_URL,
    SETTINGS_PATH,
    active_connection_id,
    address_keys,
    environment_connection_available,
    matches_allowed_models,
    needs_personal_key,
    persistent_storage_supported,
    preset_environment_connections,
    protect_local_secret,
    require_connection_address,
    resolve_output_directory,
    unprotect_local_secret,
    validate_api_key,
    validate_base_url,
)
import happywan
import h3_video
import job_center
import media_tags
import sdj_video
import seedream
import team_store
import workflow_store
import xiaoan_tts
from ephemeral_refs import (
    EphemeralRefStore,
    decode_data_url_image,
    decode_data_url_media,
    detect_image_mime,
    parse_byte_range,
    resolve_public_base_url,
)
from generation_manifest import record_generation_manifest
from image_relay import MODELS as IMAGE_MODELS, image_protocol, task_body
from pricing_catalog import BUILTIN_VIDEO_SPECS, fallback_model_kind, resolve_model_info, sync_pricing_catalog, video_model_spec
from system_updater import current_version, fetch_latest_tag, perform_update
from auth_db import AuthDB, file_sha256_id
from security_crypto import verify_request_timestamp
from user_workspace import UserWorkspace, UserWorkspaceManager
from media_store import S3MediaStore

REGISTRY_MANIFEST_MAX_BYTES = 128 * 1024
REGISTRY_PAYLOAD_MAX_BYTES = 8 * 1024 * 1024
REGISTRY_TIMEOUT = 30
MAX_INPUT_IMAGES = 16
MAX_INPUT_BYTES = 30 * 1024 * 1024
MAX_BODY_BYTES = 680 * 1024 * 1024
MAX_PREVIEW_BYTES = 12 * 1024 * 1024
MAX_GALLERY_BATCH = 10_000
SOURCE_TIMEOUT = 12
ASSET_DIR = Path(__file__).resolve().parent.parent / "assets" / "prompt-studio"
GENERATE_SCRIPT = Path(__file__).resolve().parent / "generate.py"
GENERATE_VIDEO_SCRIPT = Path(__file__).resolve().parent / "generate_video.py"
CACHE_PATH = CACHE_DIR / "my-prompts.json"
PROMPT_COVERS_DIR = CACHE_DIR / "prompt-covers"
TOKEN_PATH = CACHE_DIR / "local-csrf.token"
PREVIEW_CACHE_DIR = CACHE_DIR / "previews"
# 作品墙缩略图：原图动辄 20–35 MB，直接塞进 300px 卡片会拖垮滚动
THUMB_WIDTHS = (160, 320, 480, 720)
THUMB_DEFAULT_WIDTH = 480
THUMB_MAX_WIDTH = 960
THUMB_MAX_CACHE_FILES = 800
# 首次访问作品墙时会有多张缓存未命中同时到达；限并发避免 CPU 被打满导致页面无响应
THUMB_RENDER_LOCK = threading.Semaphore(3)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".svg"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov"}
MEDIA_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS
SOURCES = [
    {"id": "image", "name": "生图提示词"},
    {"id": "video", "name": "视频运镜词"},
]

REGISTRY_ITEM_FIELDS = {
    "id",
    "sourceId",
    "title",
    "prompt",
    "description",
    "coverUrl",
    "referenceImageUrls",
    "tags",
    "author",
    "sourceUrl",
    "createdAt",
    "imageMode",
    "imageModel",
    "imageSize",
    "imageCount",
}
REGISTRY_REQUIRED_ITEM_FIELDS = REGISTRY_ITEM_FIELDS - {"imageSize", "imageCount"}
REGISTRY_MANIFEST_FIELDS = {
    "schemaVersion",
    "generatedAt",
    "registryHash",
    "total",
    "promptsPath",
    "sources",
}
REGISTRY_SOURCE_FIELDS = {"id", "name", "homepage", "upstreamUrl", "count", "path", "sha256"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_or_create_studio_token() -> str:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        existing = TOKEN_PATH.read_text(encoding="utf-8").strip()
        if len(existing) >= 24 and re.fullmatch(r"[A-Za-z0-9_-]+", existing):
            return existing
    except OSError:
        pass
    token = secrets.token_urlsafe(24)
    try:
        TOKEN_PATH.write_text(token, encoding="utf-8")
        os.chmod(TOKEN_PATH, 0o600)
    except OSError:
        pass
    return token


def clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def clean_multiline(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def job_output_stem(value: object, job_id: str) -> str:
    fallback = f"image-{job_id}"
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", clean(value) or fallback)[:64].strip(".-") or fallback
    suffix = re.sub(r"[^A-Za-z0-9_-]+", "", job_id)[:8] or secrets.token_hex(4)
    return f"{base}-{suffix}"


def _nonnegative_int(value: object, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def continuation_result(job: dict[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize an existing job so a new generation batch can be appended safely."""
    if not job:
        return {
            "requested": 0,
            "succeeded": 0,
            "failed": 0,
            "duration_seconds": 0,
            "images": [],
            "failures": [],
            "batches": [],
        }, []

    raw_result = job.get("result") if isinstance(job.get("result"), dict) else {}
    result = copy.deepcopy(raw_result)
    images = [dict(image) for image in result.get("images", []) if isinstance(image, dict)]
    failures = [dict(failure) for failure in result.get("failures", []) if isinstance(failure, dict)]
    requested = _nonnegative_int(result.get("requested"), _nonnegative_int(job.get("count"), len(images) + len(failures)))
    legacy_batch_id = clean(job.get("batch_id")) or f"{clean(job.get('id')) or 'legacy'}-initial"
    for position, image in enumerate(images, 1):
        image.setdefault("index", position)
        image.setdefault("batch_index", position)
        image.setdefault("batch_id", legacy_batch_id)
        image.setdefault("prompt", clean_multiline(job.get("prompt")))
        image.setdefault("model", clean(job.get("model")))
        image.setdefault("size", clean(job.get("size")))
        image.setdefault("mode", clean(result.get("mode") or job.get("mode")))
        image.setdefault("protocol", clean(result.get("protocol") or job.get("protocol")))
        image.setdefault("connection_id", clean(job.get("connection_id")))
        image.setdefault("connection_name", clean(job.get("connection_name")))
        image.setdefault("created_at", job.get("completed_at") or job.get("created_at", ""))

    batches = [dict(batch) for batch in result.get("batches", []) if isinstance(batch, dict)]
    if not batches and (requested or images or failures):
        batches = [{
            "id": legacy_batch_id,
            "status": clean(job.get("status")) or "completed",
            "created_at": job.get("created_at", ""),
            "completed_at": job.get("completed_at", ""),
            "prompt": clean_multiline(job.get("prompt")),
            "model": clean(job.get("model")),
            "size": clean(job.get("size")),
            "mode": clean(result.get("mode") or job.get("mode")),
            "protocol": clean(result.get("protocol") or job.get("protocol")),
            "connection_id": clean(job.get("connection_id")),
            "connection_name": clean(job.get("connection_name")),
            "count": requested,
            "concurrency": _nonnegative_int(job.get("concurrency"), 1),
            "succeeded": _nonnegative_int(result.get("succeeded"), len(images)),
            "failed": _nonnegative_int(result.get("failed"), len(failures)),
            "duration_seconds": result.get("duration_seconds", 0),
        }]

    result.update({
        "requested": requested,
        "succeeded": _nonnegative_int(result.get("succeeded"), len(images)),
        "failed": _nonnegative_int(result.get("failed"), len(failures)),
        "duration_seconds": result.get("duration_seconds", 0) or 0,
        "images": images,
        "failures": failures,
        "batches": batches,
    })
    result.pop("current_batch", None)
    return result, batches


def merge_generation_batch(
    previous_result: dict[str, Any],
    previous_batches: list[dict[str, Any]],
    batch: dict[str, Any],
    batch_result: dict[str, Any] | None,
    status: str,
) -> dict[str, Any]:
    """Append one batch while preserving image-level generation metadata."""
    current = copy.deepcopy(batch_result) if isinstance(batch_result, dict) else {}
    previous_images = [dict(image) for image in previous_result.get("images", []) if isinstance(image, dict)]
    previous_failures = [dict(failure) for failure in previous_result.get("failures", []) if isinstance(failure, dict)]
    offset = max((_nonnegative_int(image.get("index")) for image in previous_images), default=0)

    current_images = []
    for position, raw_image in enumerate(current.get("images", []), 1):
        if not isinstance(raw_image, dict):
            continue
        image = dict(raw_image)
        local_index = _nonnegative_int(image.get("index"), position) or position
        image.update({
            "index": offset + position,
            "batch_index": local_index,
            "reference_images": batch.get("reference_images", []),
            "provider_options": batch.get("provider_options", {}),
            "batch_id": batch["id"],
            "prompt": batch["prompt"],
            "model": batch["model"],
            "size": image.get("size") or batch["size"],
            "mode": current.get("mode") or batch.get("mode", ""),
            "protocol": current.get("protocol") or batch.get("protocol", ""),
            "connection_id": batch.get("connection_id", ""),
            "connection_name": batch.get("connection_name", ""),
            "created_at": image.get("created_at") or batch.get("completed_at") or batch.get("created_at", ""),
        })
        current_images.append(image)

    current_failures = []
    for position, raw_failure in enumerate(current.get("failures", []), 1):
        if not isinstance(raw_failure, dict):
            continue
        failure = dict(raw_failure)
        failure.setdefault("index", position)
        failure["batch_id"] = batch["id"]
        current_failures.append(failure)

    current_succeeded = _nonnegative_int(current.get("succeeded"), len(current_images))
    current_failed = _nonnegative_int(current.get("failed"), len(current_failures))
    batch_summary = {
        **batch,
        "remote_task_id": current.get("remote_task_id", ""),
        "status": status,
        "completed_at": batch.get("completed_at", ""),
        "protocol": current.get("protocol") or batch.get("protocol", ""),
        "mode": current.get("mode") or batch.get("mode", ""),
        "succeeded": current_succeeded,
        "failed": current_failed,
        "duration_seconds": current.get("duration_seconds", 0) or 0,
    }
    batches = [copy.deepcopy(item) for item in previous_batches] + [batch_summary]
    return {
        "protocol": current.get("protocol") or batch.get("protocol") or previous_result.get("protocol", ""),
        "mode": current.get("mode") or batch.get("mode") or previous_result.get("mode", ""),
        "model": batch["model"],
        "remote_task_id": current.get("remote_task_id", ""),
        "requested": _nonnegative_int(previous_result.get("requested")) + _nonnegative_int(batch.get("count")),
        "concurrency": batch.get("concurrency", 1),
        "succeeded": _nonnegative_int(previous_result.get("succeeded"), len(previous_images)) + current_succeeded,
        "failed": _nonnegative_int(previous_result.get("failed"), len(previous_failures)) + current_failed,
        "duration_seconds": round(float(previous_result.get("duration_seconds", 0) or 0) + float(current.get("duration_seconds", 0) or 0), 3),
        "images": previous_images + current_images,
        "failures": previous_failures + current_failures,
        "batches": batches,
        "current_batch": batch_summary,
    }


def validate_output_directory(value: object) -> Path:
    raw_path = str(value or "").strip()
    if not raw_path:
        raise ValueError("请选择或填写图库位置")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        raise ValueError("图库位置必须使用绝对路径")
    path = path.resolve()
    if path == Path(path.anchor):
        raise ValueError("不要把整个磁盘根目录设为图库位置")
    path.mkdir(parents=True, exist_ok=True)
    probe = None
    try:
        handle = tempfile.NamedTemporaryFile(prefix=".xiaoan-write-", dir=path, delete=False)
        probe = Path(handle.name)
        handle.close()
    except OSError as exc:
        raise ValueError(f"图库位置不可写入: {exc}") from exc
    finally:
        if probe:
            probe.unlink(missing_ok=True)
    return path


def choose_output_directory(initial: Path) -> str:
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
            selected = filedialog.askdirectory(
                initialdir=str(initial),
                mustexist=False,
                title="选择小安图库位置",
            )
        finally:
            root.destroy()
    except Exception as exc:
        raise ValueError("当前系统无法打开目录选择器，请直接填写绝对路径") from exc
    return str(Path(selected).resolve()) if selected else ""


def open_output_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise ValueError(f"无法打开图库位置: {exc}") from exc


def item_category(item: dict[str, Any]) -> str:
    return " / ".join(value for value in (clean(item.get("category")), clean(item.get("sub_category"))) if value)


def validate_public_https_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("only public HTTPS URLs are allowed")
    addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)}
    if not addresses:
        raise ValueError("preview host did not resolve")
    for resolved_address in addresses:
        address = ipaddress.ip_address(resolved_address)
        if address.is_private or address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved:
            raise ValueError("private preview addresses are not allowed")
    return value


class PublicHttpsRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Request | None:
        validate_public_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def image_mime(payload: bytes, fallback: str = "") -> str:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if payload.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    if len(payload) >= 12 and payload[4:8] == b"ftyp" and payload[8:12] in {b"avif", b"avis"}:
        return "image/avif"
    head = payload[:2048].lstrip()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    low_head = head.lower()
    if low_head.startswith(b"<svg") or (low_head.startswith(b"<?xml") and b"<svg" in low_head):
        return "image/svg+xml"
    return fallback if fallback.startswith("image/") else "application/octet-stream"


def media_mime(payload: bytes, fallback: str = "") -> str:
    img = image_mime(payload, fallback)
    if img != "application/octet-stream":
        return img
    if len(payload) >= 12 and payload[4:8] == b"ftyp":
        return "video/mp4"
    if payload.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    return fallback if fallback.startswith(("image/", "video/")) else "application/octet-stream"


def make_thumbnail(source: Path, width: int) -> bytes | None:
    """把原图缩到指定宽度并编码为 WebP。任何异常都返回 None，由调用方回退原图。"""
    try:
        from PIL import Image, ImageOps
    except Exception:  # noqa: BLE001 - Pillow 缺失时直接回退原图
        return None
    trimmed = max(64, min(THUMB_MAX_WIDTH, int(width or THUMB_DEFAULT_WIDTH)))
    try:
        with Image.open(source) as opened:
            # JPEG 走 draft 让解码器直接按 1/2、1/4、1/8 缩放解码：
            # 34 MB 的原图从 ~900ms 降到几十毫秒，是缩略图能"随手生成"的关键。
            try:
                opened.draft("RGB", (trimmed, trimmed))
            except Exception:  # noqa: BLE001 - 非 JPEG 解码器忽略 draft
                pass
            image = ImageOps.exif_transpose(opened)
            image.thumbnail((trimmed, trimmed * 4), Image.LANCZOS)
            has_alpha = image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in getattr(image, "info", {})
            )
            rendered = image.convert("RGBA" if has_alpha else "RGB")
            buffer = io.BytesIO()
            rendered.save(buffer, format="WEBP", quality=78, method=4)
            payload = buffer.getvalue()
        return payload or None
    except Exception:  # noqa: BLE001 - 损坏的图直接回退原图，不让列表挂掉
        return None


def registry_path(value: object) -> str:
    """Return a safe path relative to the published registry directory."""
    path = str(value or "").replace("\\", "/").lstrip("/")
    if not path or ".." in path.split("/") or not re.fullmatch(r"[A-Za-z0-9._/-]+", path):
        raise ValueError("invalid prompt registry path")
    return path


def cached_source_definition(raw: object, fallback: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Normalize a source definition stored by an older or newer cache."""
    if not isinstance(raw, dict):
        return None
    fallback = fallback or {}
    source_id = clean(raw.get("id") or fallback.get("id"))
    if not re.fullmatch(r"[a-z0-9-]+", source_id):
        return None
    name = clean(raw.get("name") or fallback.get("name"))
    homepage = clean(raw.get("homepage") or fallback.get("homepage"))
    upstream_url = clean(
        raw.get("url")
        or raw.get("upstream_url")
        or raw.get("upstreamUrl")
        or fallback.get("url")
        or fallback.get("upstream_url")
    )
    if not name or not homepage.startswith(("http://", "https://")) or not upstream_url.startswith(("http://", "https://")):
        return None
    result = {
        **fallback,
        "id": source_id,
        "name": name[:160],
        "adapter": clean(raw.get("adapter"))
        or ("registry" if raw.get("path") or raw.get("sha256") else clean(fallback.get("adapter")))
        or "registry",
        "url": upstream_url,
        "homepage": homepage,
    }
    path = raw.get("registry_path") or raw.get("path") or fallback.get("registry_path") or fallback.get("path")
    if path:
        try:
            result["registry_path"] = registry_path(path)
        except ValueError:
            return None
    if "count" in raw:
        try:
            result["count"] = max(0, int(raw["count"]))
        except (TypeError, ValueError):
            result["count"] = 0
    if "sha256" in raw and re.fullmatch(r"[a-fA-F0-9]{64}", clean(raw.get("sha256"))):
        result["sha256"] = clean(raw.get("sha256")).lower()
    return result


def registry_url(path: object) -> str:
    return f"{REGISTRY_BASE_URL.rstrip('/')}/{registry_path(path)}"


def registry_http_url(value: object, field: str, *, allow_empty: bool = False) -> str:
    """Validate one absolute HTTP(S) URL from the published registry."""
    if not isinstance(value, str):
        raise ValueError(f"prompt registry {field} must be a string")
    value = value.strip()
    if not value and allow_empty:
        return ""
    parsed = urlparse(value)
    if (
        not value
        or any(char.isspace() for char in value)
        or parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not parsed.hostname
    ):
        raise ValueError(f"prompt registry {field} must be an absolute HTTP(S) URL")
    return value


def registry_source(raw: object) -> dict[str, Any]:
    """Normalize one source entry from image-prompts/dist/manifest.json."""
    if not isinstance(raw, dict):
        raise ValueError("prompt registry source must be an object")
    if set(raw) != REGISTRY_SOURCE_FIELDS:
        raise ValueError("prompt registry source fields do not match schema version 1")
    source_id = clean(raw.get("id"))
    if not re.fullmatch(r"[a-z0-9-]+", source_id):
        raise ValueError(f"invalid prompt registry source id: {source_id[:80]}")
    name = clean(raw.get("name"))
    homepage = registry_http_url(raw.get("homepage"), "source homepage")
    upstream_url = registry_http_url(raw.get("upstreamUrl"), "source upstreamUrl")
    path = registry_path(raw.get("path"))
    count = raw.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        raise ValueError(f"invalid prompt registry source count: {source_id}")
    digest = clean(raw.get("sha256")).lower()
    if not name:
        raise ValueError(f"prompt registry source is missing a name: {source_id}")
    if count < 0 or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError(f"invalid prompt registry source metadata: {source_id}")
    return {
        "id": source_id,
        "name": name[:160],
        "adapter": "registry",
        "url": upstream_url,
        "homepage": homepage,
        "registry_path": path,
        "count": count,
        "sha256": digest,
    }


def registry_source_snapshot(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize normalized source metadata in the cache's registry section."""
    return [
        {
            "id": source["id"],
            "name": source["name"],
            "homepage": source["homepage"],
            "upstreamUrl": source["url"],
            "count": source.get("count", 0),
            "path": source.get("registry_path", ""),
            "sha256": source.get("sha256", ""),
        }
        for source in sources
    ]


def parse_registry_manifest(payload: bytes) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("prompt registry manifest is not valid JSON") from exc
    if not isinstance(data, dict) or isinstance(data.get("schemaVersion"), bool) or data.get("schemaVersion") != 1:
        raise ValueError("unsupported prompt registry schema")
    if set(data) != REGISTRY_MANIFEST_FIELDS:
        raise ValueError("prompt registry manifest fields do not match schema version 1")
    revision = clean(data.get("registryHash")).lower()
    generated_at = clean(data.get("generatedAt"))
    prompts_path = registry_path(data.get("promptsPath"))
    raw_sources = data.get("sources")
    if not re.fullmatch(r"[a-f0-9]{64}", revision) or not generated_at:
        raise ValueError("prompt registry manifest is missing a valid revision")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ValueError("prompt registry manifest has no sources")
    sources = [registry_source(raw) for raw in raw_sources]
    source_ids = [source["id"] for source in sources]
    if len(source_ids) != len(set(source_ids)):
        raise ValueError("prompt registry manifest contains duplicate sources")
    total = data.get("total")
    if isinstance(total, bool) or not isinstance(total, int):
        raise ValueError("prompt registry manifest has an invalid total")
    if total < 0 or total != sum(source["count"] for source in sources):
        raise ValueError("prompt registry manifest total does not match source counts")
    return {
        "revision": revision,
        "generated_at": generated_at,
        "prompts_path": prompts_path,
        "total": total,
    }, sources, raw_sources


def registry_created_at(value: object) -> str:
    """Normalize and validate the registry's date/date-time contract."""
    if not isinstance(value, str):
        raise ValueError("prompt registry createdAt must be a string")
    value = clean(value)
    if not value:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("prompt registry createdAt has an invalid date") from exc
        return value
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value):
        raise ValueError("prompt registry createdAt must be a date or RFC 3339 date-time")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError as exc:
        raise ValueError("prompt registry createdAt has an invalid date-time") from exc
    if parsed.tzinfo is None:
        raise ValueError("prompt registry createdAt must include an explicit offset")
    return value


def normalize_registry_item(raw: object, source: dict[str, Any], index: int) -> dict[str, Any]:
    """Validate one schema-v1 registry record and map it to Prompt Studio fields.

    The registry is already normalized upstream, so this path deliberately does
    not apply the permissive aliases used by the legacy source adapters. That
    keeps a malformed or unexpectedly extended payload from silently changing
    the prompt library.
    """
    if not isinstance(raw, dict):
        raise ValueError("prompt registry item must be an object")
    keys = set(raw)
    unknown = keys - REGISTRY_ITEM_FIELDS
    missing = REGISTRY_REQUIRED_ITEM_FIELDS - keys
    if unknown:
        raise ValueError(f"prompt registry item contains unknown fields: {', '.join(sorted(map(str, unknown)))}")
    if missing:
        raise ValueError(f"prompt registry item is missing fields: {', '.join(sorted(missing))}")

    source_id = raw["sourceId"]
    item_id = raw["id"]
    if not isinstance(source_id, str) or source_id != source["id"]:
        raise ValueError("prompt registry item has an invalid sourceId")
    if not isinstance(item_id, str) or not re.fullmatch(rf"{re.escape(source_id)}:[a-f0-9]{{16}}", item_id):
        raise ValueError(f"prompt registry item has an invalid id/source pair: {str(item_id)[:120]}")

    scalar_fields = (
        "title",
        "prompt",
        "description",
        "author",
        "createdAt",
        "imageMode",
        "imageModel",
        "coverUrl",
        "sourceUrl",
    )
    for field in scalar_fields:
        if not isinstance(raw[field], str):
            raise ValueError(f"prompt registry item field {field} must be a string")
    title = clean(raw["title"])
    prompt = clean_multiline(raw["prompt"])
    description = clean_multiline(raw["description"])
    if not title or not prompt:
        raise ValueError("prompt registry item title and prompt cannot be empty")

    cover_url = registry_http_url(raw["coverUrl"], "coverUrl", allow_empty=True)
    source_url = registry_http_url(raw["sourceUrl"], "sourceUrl")
    raw_references = raw["referenceImageUrls"]
    if not isinstance(raw_references, list):
        raise ValueError("prompt registry referenceImageUrls must be an array")
    references: list[str] = []
    for value in raw_references:
        reference = registry_http_url(value, "referenceImageUrls[]")
        if reference in references:
            raise ValueError("prompt registry referenceImageUrls must be unique")
        references.append(reference)

    raw_tags = raw["tags"]
    if not isinstance(raw_tags, list):
        raise ValueError("prompt registry tags must be an array")
    tags: list[str] = []
    for value in raw_tags:
        if not isinstance(value, str):
            raise ValueError("prompt registry tags must contain strings")
        tag = clean(value)
        if not tag:
            raise ValueError("prompt registry tags cannot contain empty values")
        if tag in tags:
            raise ValueError("prompt registry tags must be unique")
        tags.append(tag)

    created_at = registry_created_at(raw["createdAt"])
    image_mode = clean(raw["imageMode"])
    if image_mode not in {"", "generate", "edit"}:
        raise ValueError("prompt registry imageMode is invalid")
    image_model = clean(raw["imageModel"])

    image_size: str | None = None
    if "imageSize" in raw:
        if not isinstance(raw["imageSize"], str):
            raise ValueError("prompt registry imageSize must be a string")
        image_size = clean(raw["imageSize"])
        if not image_size:
            raise ValueError("prompt registry imageSize cannot be empty when present")

    image_count: int | None = None
    if "imageCount" in raw:
        value = raw["imageCount"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("prompt registry imageCount must be a positive integer")
        image_count = value

    # Registry tags are the only category signal in the public contract. Keep
    # the first two labels in the legacy category fields for existing filters.
    result: dict[str, Any] = {
        "id": item_id,
        "title": title[:160],
        "description": description[:500],
        "prompt": prompt,
        "category": tags[0][:80] if tags else "",
        "sub_category": tags[1][:80] if len(tags) > 1 else "",
        "preview": cover_url[:1200],
        "author": clean(raw["author"])[:120],
        "source_id": source["id"],
        "source_name": source["name"],
        "source_homepage": source["homepage"],
        "source_url": source_url[:1200],
        "reference_image_urls": references[:12],
        "tags": tags[:24],
        # An empty imageMode is meaningful: it means the upstream source did
        # not specify whether the prompt generates or edits an image.
        "image_mode": image_mode,
        "image_model": image_model[:80],
        "created_at": created_at,
        "sort_order": index,
    }
    if image_size is not None:
        result["image_size"] = image_size[:40]
    if image_count is not None:
        result["image_count"] = image_count
    return result


class Library:
    """User-owned plain-text Prompt Library with local JSON persistence, cover uploads, and AI prompt assistant."""

    MAX_COVER_BYTES = 8 * 1024 * 1024

    def __init__(self, storage_path: Path | None = None, covers_dir: Path | None = None) -> None:
        self.lock = threading.RLock()
        self.storage_path = storage_path or CACHE_PATH
        self.covers_dir = covers_dir or PROMPT_COVERS_DIR
        self.items: list[dict[str, Any]] = []
        self.sources: list[dict[str, Any]] = self._recompute_sources([])
        self.syncing = False
        self.synced_at = ""
        self.load()

    @staticmethod
    def _starter_path() -> Path | None:
        for candidate in (
            ASSET_DIR / "prompt-showcase.json",
            ASSET_DIR.parent.parent / "web" / "public" / "prompt-showcase.json",
        ):
            if candidate.is_file():
                return candidate
        return None

    @staticmethod
    def _recompute_sources(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        counts = {"image": 0, "video": 0}
        for item in items:
            mtype = "video" if clean(item.get("media_type")).lower() == "video" or item.get("source_id") == "video" else "image"
            counts[mtype] += 1
        return [
            {"id": "image", "name": "生图提示词", "count": counts["image"], "status": "ready"},
            {"id": "video", "name": "视频运镜词", "count": counts["video"], "status": "ready"},
        ]

    @staticmethod
    def _normalize_preview(value: object) -> str:
        raw = clean(value)
        if not raw:
            return ""
        if raw.startswith(("/api/gallery/image?", "/api/prompts/cover?")):
            return raw
        if re.fullmatch(r"/prompt-covers/[A-Za-z0-9_.-]+", raw):
            return raw
        if raw.startswith(("http://", "https://")):
            return raw
        return ""

    @classmethod
    def _normalize_item(cls, raw: dict[str, Any], fallback_id: str = "") -> dict[str, Any]:
        title = clean(raw.get("title"))[:120]
        prompt = clean_multiline(raw.get("prompt"))[:20_000]
        if not title or not prompt:
            raise ValueError("提示词标题与正文不能为空")
        media_type = "video" if clean(raw.get("media_type")).lower() == "video" or clean(raw.get("source_id")) == "video" else "image"
        category = clean(raw.get("category"))[:60]
        sub_category = clean(raw.get("sub_category"))[:60]
        raw_tags = raw.get("tags")
        if isinstance(raw_tags, str):
            tags = [clean(part)[:40] for part in re.split(r"[,，、\n]+", raw_tags) if clean(part)][:10]
        elif isinstance(raw_tags, list):
            tags = [clean(part)[:40] for part in raw_tags if clean(part)][:10]
        else:
            tags = []
        now = now_iso()
        iid = clean(raw.get("id")) or fallback_id or f"prompt-{secrets.token_hex(6)}"
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", iid):
            iid = f"prompt-{secrets.token_hex(6)}"
        chash = clean(raw.get("cover_hash"))
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", chash):
            chash = ""
        cext = clean(raw.get("cover_ext")).lower()
        if cext not in {".webp", ".png", ".jpg", ".jpeg", ".gif"}:
            cext = ""
        return {
            "id": iid,
            "title": title,
            "prompt": prompt,
            "prompt_teaser": "",
            "locked": False,
            "media_type": media_type,
            "category": category,
            "sub_category": sub_category,
            "preview": cls._normalize_preview(raw.get("preview")),
            **({"cover_hash": chash, **({"cover_ext": cext} if cext else {})} if chash else {}),
            "source_id": "video" if media_type == "video" else "image",
            "source_name": "视频运镜词" if media_type == "video" else "生图提示词",
            "tags": tags,
            "image_mode": clean(raw.get("image_mode")) or "generate",
            "image_model": clean(raw.get("image_model"))[:60],
            "aspect_ratio": clean(raw.get("aspect_ratio"))[:24],
            **({"author": clean(raw.get("author"))[:60]} if clean(raw.get("author")) else {}),
            "created_at": clean(raw.get("created_at")) or now,
            "updated_at": clean(raw.get("updated_at")) or now,
        }

    def _load_starter_items(self) -> list[dict[str, Any]]:
        starter_path = self._starter_path()
        if not starter_path:
            return []
        try:
            data = json.loads(starter_path.read_text(encoding="utf-8"))
            raw_items = data.get("items", []) if isinstance(data, dict) else []
            out: list[dict[str, Any]] = []
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                try:
                    out.append(self._normalize_item(entry))
                except ValueError:
                    continue
            return out
        except (OSError, ValueError):
            return []

    def _save_unlocked(self) -> None:
        self.synced_at = now_iso()
        self.sources = self._recompute_sources(self.items)
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "custom_library": True,
            "encrypted_vault": False,
            "synced_at": self.synced_at,
            "items": self.items,
        }
        tmp = self.storage_path.with_name(f".{self.storage_path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.replace(self.storage_path)
        finally:
            tmp.unlink(missing_ok=True)

    @property
    def blobs_dir(self) -> Path:
        return self.covers_dir / "blobs"

    @staticmethod
    def _write_atomic_bytes(target: Path, payload: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_bytes(payload)
        try:
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)

    def _is_blob_hash_referenced(self, blob_hash: str, *, exclude_id: str = "") -> bool:
        if not blob_hash:
            return False
        for it in self.items:
            if exclude_id and clean(it.get("id")) == exclude_id:
                continue
            if clean(it.get("cover_hash")) == blob_hash:
                return True
        return False

    def _cleanup_blob_if_unreferenced(self, blob_hash: str, *, exclude_id: str = "") -> None:
        if not blob_hash or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", blob_hash):
            return
        if self._is_blob_hash_referenced(blob_hash, exclude_id=exclude_id) or not self.blobs_dir.is_dir():
            return
        for suffix in (".webp", ".png", ".jpg", ".jpeg", ".gif", ".thumb.webp"):
            try:
                (self.blobs_dir / f"{blob_hash}{suffix}").unlink(missing_ok=True)
            except OSError:
                pass

    def _remove_legacy_cover_files(self, item_id: str) -> None:
        if not item_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", item_id) or not self.covers_dir.is_dir():
            return
        for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            path = self.covers_dir / f"{item_id}{ext}"
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _save_cover_bytes(
        self,
        item_id: str,
        raw_bytes: bytes,
        *,
        fallback_mime: str = "",
    ) -> tuple[str, str, str, bool]:
        opt = optimize_cover_image(raw_bytes, fallback_mime=fallback_mime)
        chash = str(opt["content_hash"])
        fext = str(opt["full_ext"])
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        full_path = self.blobs_dir / f"{chash}{fext}"
        existed = full_path.is_file()
        if not existed:
            self._write_atomic_bytes(full_path, opt["full_bytes"])
        thumb_bytes = opt.get("thumb_bytes")
        thumb_ext = str(opt.get("thumb_ext") or "")
        if thumb_bytes and thumb_ext:
            thumb_path = self.blobs_dir / f"{chash}{thumb_ext}"
            if not thumb_path.is_file():
                self._write_atomic_bytes(thumb_path, thumb_bytes)
        self._remove_legacy_cover_files(item_id)
        return (
            f"/api/prompts/cover?id={quote(item_id, safe='')}&v={chash[:8]}",
            chash,
            fext,
            existed,
        )

    def _save_cover_data_url(self, item_id: str, data_url: str) -> tuple[str, str, str]:
        raw_str = str(data_url or "").strip()
        match = re.match(r"^data:(image/[a-zA-Z0-9+.-]+);base64,(.+)$", raw_str, re.DOTALL)
        if not match:
            raise ValueError("封面图片格式不正确，仅支持 PNG、JPEG、WebP 或 GIF")
        try:
            raw_bytes = base64.b64decode(match.group(2).strip(), validate=True)
        except Exception as exc:
            raise ValueError("封面图片 Base64 数据无效") from exc
        if not raw_bytes or len(raw_bytes) > self.MAX_COVER_BYTES:
            raise ValueError("封面图片大小须在 8 MiB 以内")
        url, chash, fext, _ = self._save_cover_bytes(item_id, raw_bytes, fallback_mime=match.group(1).lower())
        return url, chash, fext

    def _remove_cover_files(self, item_id: str, *, old_hash: str = "") -> None:
        self._remove_legacy_cover_files(item_id)
        if not old_hash:
            hit = next((it for it in self.items if clean(it.get("id")) == item_id), None)
            old_hash = clean(hit.get("cover_hash")) if hit else ""
        if old_hash:
            self._cleanup_blob_if_unreferenced(old_hash, exclude_id=item_id)

    def get_cover_file(self, item_id: str, variant: str = "full") -> tuple[bytes, str] | None:
        iid = clean(item_id)
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", iid) or not self.covers_dir.is_dir():
            return None
        with self.lock:
            hit = next((dict(it) for it in self.items if clean(it.get("id")) == iid), None)
        chash = clean(hit.get("cover_hash")) if hit else ""
        cext = clean(hit.get("cover_ext")).lower() if hit else ""
        if chash and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", chash) and self.blobs_dir.is_dir():
            if variant == "thumb":
                thumb_p = self.blobs_dir / f"{chash}.thumb.webp"
                if thumb_p.is_file():
                    try:
                        return thumb_p.read_bytes(), "image/webp"
                    except OSError:
                        pass
            ext_candidates: list[tuple[str, str]] = [
                (".webp", "image/webp"),
                (".png", "image/png"),
                (".jpg", "image/jpeg"),
                (".jpeg", "image/jpeg"),
                (".gif", "image/gif"),
            ]
            if cext:
                mime_map = dict(ext_candidates)
                ext_candidates = [(cext, mime_map.get(cext, "image/webp")), *[p for p in ext_candidates if p[0] != cext]]
            for ext, mime in ext_candidates:
                candidate = self.blobs_dir / f"{chash}{ext}"
                if candidate.is_file():
                    try:
                        return candidate.read_bytes(), mime
                    except OSError:
                        return None
        for ext, mime in (
            (".png", "image/png"),
            (".jpg", "image/jpeg"),
            (".jpeg", "image/jpeg"),
            (".webp", "image/webp"),
            (".gif", "image/gif"),
        ):
            candidate = self.covers_dir / f"{iid}{ext}"
            if candidate.is_file():
                try:
                    return candidate.read_bytes(), mime
                except OSError:
                    return None
        return None

    def cover_storage_stats(self) -> dict[str, int]:
        with self.lock:
            cover_items = sum(1 for it in self.items if clean(it.get("preview")).startswith("/api/prompts/cover"))
            blob_hashes = {clean(it.get("cover_hash")) for it in self.items if clean(it.get("cover_hash"))}
        blob_bytes = 0
        blob_files = 0
        legacy_bytes = 0
        legacy_files = 0
        if self.blobs_dir.is_dir():
            for f in self.blobs_dir.iterdir():
                if f.is_file() and not f.name.startswith("."):
                    blob_files += 1
                    try:
                        blob_bytes += f.stat().st_size
                    except OSError:
                        pass
        if self.covers_dir.is_dir():
            for f in self.covers_dir.iterdir():
                if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                    legacy_files += 1
                    try:
                        legacy_bytes += f.stat().st_size
                    except OSError:
                        pass
        return {
            "cover_items": cover_items,
            "unique_blobs": len(blob_hashes),
            "blob_files": blob_files,
            "legacy_files": legacy_files,
            "blob_bytes": blob_bytes,
            "legacy_bytes": legacy_bytes,
            "total_bytes": blob_bytes + legacy_bytes,
        }

    def optimize_existing_covers(self) -> dict[str, int]:
        with self.lock:
            before_bytes = self.cover_storage_stats()["total_bytes"]
            processed = 0
            optimized = 0
            deduplicated = 0
            changed = False

            for idx, it in enumerate(self.items):
                iid = clean(it.get("id"))
                preview_url = clean(it.get("preview"))
                chash = clean(it.get("cover_hash"))
                cext = clean(it.get("cover_ext")).lower()
                needs_work = False
                src_bytes: bytes | None = None
                src_mime = ""

                if chash and self.blobs_dir.is_dir():
                    thumb_exists = (self.blobs_dir / f"{chash}.thumb.webp").is_file()
                    cur_blob = self.blobs_dir / f"{chash}{cext or '.webp'}"
                    if not cur_blob.is_file():
                        for cand_ext in (".webp", ".png", ".jpg", ".jpeg", ".gif"):
                            p = self.blobs_dir / f"{chash}{cand_ext}"
                            if p.is_file():
                                cur_blob = p
                                cext = cand_ext
                                break
                    if cur_blob.is_file() and (cext not in {".webp", ".gif"} or (cext == ".webp" and not thumb_exists)):
                        needs_work = True
                        try:
                            src_bytes = cur_blob.read_bytes()
                            src_mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(cext, "")
                        except OSError:
                            src_bytes = None
                elif preview_url.startswith("/api/prompts/cover") or any(
                    (self.covers_dir / f"{iid}{ext}").is_file() for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif")
                ):
                    for ext, mime in (
                        (".png", "image/png"),
                        (".jpg", "image/jpeg"),
                        (".jpeg", "image/jpeg"),
                        (".webp", "image/webp"),
                        (".gif", "image/gif"),
                    ):
                        cand = self.covers_dir / f"{iid}{ext}"
                        if cand.is_file():
                            needs_work = True
                            try:
                                src_bytes = cand.read_bytes()
                                src_mime = mime
                            except OSError:
                                src_bytes = None
                            break

                if not needs_work or not src_bytes:
                    continue
                processed += 1
                try:
                    new_url, new_hash, new_ext, existed = self._save_cover_bytes(iid, src_bytes, fallback_mime=src_mime)
                except ValueError:
                    continue
                updated = dict(it)
                updated["preview"] = new_url
                updated["cover_hash"] = new_hash
                updated["cover_ext"] = new_ext
                updated["updated_at"] = now_iso()
                self.items[idx] = updated
                changed = True
                if existed:
                    deduplicated += 1
                else:
                    optimized += 1

            # Sweep orphan blobs no longer referenced by any item
            active_hashes = {clean(it.get("cover_hash")) for it in self.items if clean(it.get("cover_hash"))}
            removed_orphans = 0
            if self.blobs_dir.is_dir():
                for f in list(self.blobs_dir.iterdir()):
                    if not f.is_file() or f.name.startswith("."):
                        continue
                    stem = f.name.split(".", 1)[0]
                    if stem not in active_hashes:
                        try:
                            f.unlink(missing_ok=True)
                            removed_orphans += 1
                        except OSError:
                            pass

            if changed:
                self._save_unlocked()
            after_bytes = self.cover_storage_stats()["total_bytes"]
            return {
                "processed": processed,
                "optimized": optimized,
                "deduplicated": deduplicated,
                "removed_orphans": removed_orphans,
                "before_bytes": before_bytes,
                "after_bytes": after_bytes,
                "saved_bytes": max(0, before_bytes - after_bytes),
            }

    def load(self) -> None:
        with self.lock:
            if self.storage_path.is_file():
                try:
                    data = json.loads(self.storage_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("items"), list):
                        loaded: list[dict[str, Any]] = []
                        for entry in data["items"]:
                            if not isinstance(entry, dict):
                                continue
                            try:
                                loaded.append(self._normalize_item(entry))
                            except ValueError:
                                continue
                        self.items = loaded
                        self.synced_at = clean(data.get("synced_at")) or now_iso()
                        self.sources = self._recompute_sources(self.items)
                        return
                except (OSError, ValueError):
                    pass
            self.items = self._load_starter_items()
            self._save_unlocked()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "sources": self.sources,
                "syncing": False,
                "synced_at": self.synced_at,
                "prompt_count": len(self.items),
                "encrypted_vault": False,
                "custom_library": True,
            }

    def needs_registry_sync(self) -> bool:
        return False

    def sync(self, source_id: str = "") -> None:
        with self.lock:
            self.load()

    def page(self, offset: int, limit: int, keyword: str = "", source_id: str = "", category: str = "") -> dict[str, Any]:
        if offset < 0 or not 1 <= limit <= 60:
            raise ValueError("offset must be non-negative and limit must be 1-60")
        keyword = clean(keyword)[:200].casefold()
        source_id = clean(source_id)
        category = clean(category)
        valid_source_ids = {source["id"] for source in self.sources}
        if source_id and source_id not in valid_source_ids:
            raise ValueError("unknown prompt source")

        with self.lock:
            source_items = [item for item in self.items if not source_id or item.get("source_id") == source_id]
            categories = sorted({label for item in source_items if (label := item_category(item))}, key=str.casefold)
            filtered = [
                item for item in source_items
                if (not category or item_category(item) == category)
                and (
                    not keyword
                    or keyword in " ".join(
                        [clean(item.get(field)) for field in ("title", "prompt", "category", "sub_category", "source_name", "image_model")]
                        + [clean(t) for t in (item.get("tags") or []) if isinstance(t, str)]
                    ).casefold()
                )
            ]
            total = len(filtered)
            items = [dict(item) for item in filtered[offset:offset + limit]]
        return {
            "items": items,
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(items) < total,
            "categories": categories,
            "encrypted_vault": False,
        }

    def get(self, item_id: str) -> dict[str, Any] | None:
        with self.lock:
            return next((dict(item) for item in self.items if item.get("id") == item_id), None)

    def create_item(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            item_id = clean(payload.get("id")) or f"prompt-{secrets.token_hex(6)}"
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", item_id) or any(x.get("id") == item_id for x in self.items):
                item_id = f"prompt-{secrets.token_hex(6)}"
            entry = self._normalize_item({**payload, "id": item_id}, fallback_id=item_id)
            if payload.get("cover_data_url"):
                c_url, c_hash, c_ext = self._save_cover_data_url(item_id, str(payload["cover_data_url"]))
                entry["preview"] = c_url
                entry["cover_hash"] = c_hash
                entry["cover_ext"] = c_ext
            self.items.insert(0, entry)
            self._save_unlocked()
            return {"item": dict(entry), "snapshot": self.snapshot()}

    def update_item(self, payload: dict[str, Any]) -> dict[str, Any]:
        item_id = clean(payload.get("id"))
        if not item_id:
            raise ValueError("缺少提示词 ID")
        with self.lock:
            idx = next((i for i, it in enumerate(self.items) if it.get("id") == item_id), -1)
            if idx < 0:
                raise ValueError("找不到要更新的提示词模板")
            current = dict(self.items[idx])
            old_hash = clean(current.get("cover_hash"))
            merged = {
                **current,
                **{k: v for k, v in payload.items() if k not in ("cover_data_url", "clear_cover") and v is not None},
                "id": item_id,
                "created_at": current.get("created_at") or now_iso(),
                "updated_at": now_iso(),
            }
            if payload.get("clear_cover"):
                merged["preview"] = ""
                merged.pop("cover_hash", None)
                merged.pop("cover_ext", None)
                self._remove_cover_files(item_id, old_hash=old_hash)
            elif payload.get("cover_data_url"):
                c_url, c_hash, c_ext = self._save_cover_data_url(item_id, str(payload["cover_data_url"]))
                merged["preview"] = c_url
                merged["cover_hash"] = c_hash
                merged["cover_ext"] = c_ext
                if old_hash and old_hash != c_hash:
                    self._cleanup_blob_if_unreferenced(old_hash, exclude_id=item_id)
            entry = self._normalize_item(merged, fallback_id=item_id)
            self.items[idx] = entry
            self._save_unlocked()
            return {"item": dict(entry), "snapshot": self.snapshot()}

    def delete_items(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if payload.get("clear_all"):
                deleted = len(self.items)
                old_items = list(self.items)
                self.items = []
                for it in old_items:
                    self._remove_cover_files(clean(it.get("id")), old_hash=clean(it.get("cover_hash")))
                self._save_unlocked()
                return {"deleted": deleted, "snapshot": self.snapshot()}
            ids_raw = payload.get("ids") if isinstance(payload.get("ids"), list) else ([payload.get("id")] if payload.get("id") else [])
            target_ids = {clean(i) for i in ids_raw if clean(i)}
            if not target_ids:
                raise ValueError("缺少要删除的提示词 ID")
            kept: list[dict[str, Any]] = []
            removed_items: list[dict[str, Any]] = []
            for it in self.items:
                iid = clean(it.get("id"))
                if iid in target_ids:
                    removed_items.append(it)
                else:
                    kept.append(it)
            if not removed_items:
                raise ValueError("找不到要删除的提示词")
            self.items = kept
            for it in removed_items:
                self._remove_cover_files(clean(it.get("id")), old_hash=clean(it.get("cover_hash")))
            self._save_unlocked()
            return {"deleted": len(removed_items), "snapshot": self.snapshot()}

    def import_items(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_items = payload.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise ValueError("导入 JSON 须包含非空 items 数组")
        if len(raw_items) > 2000:
            raise ValueError("单次最多导入 2000 条提示词")
        mode = "replace" if clean(payload.get("mode")).lower() == "replace" else "merge"
        parsed: list[dict[str, Any]] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            try:
                parsed.append(self._normalize_item(raw))
            except ValueError:
                continue
        if not parsed:
            raise ValueError("未找到有效提示词（每条须包含非空 title 与 prompt）")
        with self.lock:
            if mode == "replace":
                old_items = list(self.items)
                self.items = parsed
                for it in old_items:
                    self._remove_cover_files(clean(it.get("id")), old_hash=clean(it.get("cover_hash")))
                imported = len(parsed)
            else:
                existing_keys = {(it["title"], it["prompt"]) for it in self.items}
                existing_ids = {it["id"] for it in self.items}
                additions: list[dict[str, Any]] = []
                for entry in parsed:
                    if (entry["title"], entry["prompt"]) in existing_keys:
                        continue
                    if entry["id"] in existing_ids:
                        entry["id"] = f"prompt-{secrets.token_hex(6)}"
                    existing_keys.add((entry["title"], entry["prompt"]))
                    existing_ids.add(entry["id"])
                    additions.append(entry)
                self.items = additions + self.items
                imported = len(additions)
            self._save_unlocked()
            return {"imported": imported, "total": len(self.items), "snapshot": self.snapshot()}

    def reset_starters(self) -> dict[str, Any]:
        starters = self._load_starter_items()
        with self.lock:
            existing_keys = {(it["title"], it["prompt"]) for it in self.items}
            existing_ids = {it["id"] for it in self.items}
            added = 0
            new_starters: list[dict[str, Any]] = []
            for entry in starters:
                if (entry["title"], entry["prompt"]) in existing_keys:
                    continue
                if entry["id"] in existing_ids:
                    entry["id"] = f"prompt-{secrets.token_hex(6)}"
                new_starters.append(entry)
                added += 1
            self.items = [*self.items, *new_starters]
            self._save_unlocked()
            return {"added": added, "snapshot": self.snapshot()}

    def export_payload(self) -> dict[str, Any]:
        with self.lock:
            return {
                "version": 1,
                "custom_library": True,
                "exported_at": now_iso(),
                "total": len(self.items),
                "items": [dict(it) for it in self.items],
            }

    @staticmethod
    def _parse_vault_completion(raw_content: str, fallback_title: str = "AI 定制提示词") -> dict[str, Any]:
        text = str(raw_content or "").strip()
        block_match = re.search(r"```(?:xiaoan-prompt|json)\s*([\s\S]*?)```", text, re.IGNORECASE)
        if block_match:
            try:
                parsed = json.loads(block_match.group(1).strip())
                if isinstance(parsed, dict) and isinstance(parsed.get("prompt"), str) and parsed["prompt"].strip():
                    refs = parsed.get("reference_image_urls")
                    raw_tags = parsed.get("tags")
                    tags = [clean(t)[:40] for t in raw_tags if clean(t)][:8] if isinstance(raw_tags, list) else []
                    return {
                        "title": clean(parsed.get("title")) or fallback_title,
                        "prompt": parsed["prompt"].strip(),
                        "aspect_ratio": clean(parsed.get("aspect_ratio")),
                        "category": clean(parsed.get("category")),
                        "tags": tags,
                        "image_model": clean(parsed.get("image_model")),
                        "reference_image_urls": [str(u) for u in refs if isinstance(u, str) and u.startswith(("http://", "https://"))] if isinstance(refs, list) else [],
                        "explanation": text.replace(block_match.group(0), "").strip(),
                    }
            except ValueError:
                pass
        clean_prompt = re.sub(r"^```[a-z-]*\n?", "", text, flags=re.IGNORECASE)
        clean_prompt = re.sub(r"\n?```$", "", clean_prompt, flags=re.IGNORECASE).strip()
        return {
            "title": fallback_title,
            "prompt": clean_prompt,
            "aspect_ratio": "",
            "category": "",
            "tags": [],
            "image_model": "",
            "reference_image_urls": [],
            "explanation": "",
        }

    def assist_via_chat(self, settings: "Settings", payload: dict[str, Any]) -> dict[str, Any]:
        item_id = clean(payload.get("item_id"))
        query = clean_multiline(payload.get("query"))
        custom_twist = clean_multiline(payload.get("custom_twist"))
        base_prompt = clean_multiline(payload.get("base_prompt"))
        media_type = "video" if clean(payload.get("media_type")).lower() == "video" else "image"
        card_meta = self.get(item_id) if item_id else None
        source_prompt = base_prompt or (clean_multiline(card_meta.get("prompt")) if card_meta else "")
        if not query and not source_prompt:
            raise ValueError("请输入创作想法或选择已有提示词进行 AI 改写")

        connection = settings.resolve(payload.get("connection_id"))
        base_url = validate_base_url(connection["base_url"])
        api_key = connection["api_key"]
        requested_model = clean(payload.get("model"))
        chat_candidates = list(connection.get("chat_models") or [])
        model_name = requested_model or (chat_candidates[0] if chat_candidates else "")
        if not model_name:
            raise ValueError("请先在「AI 配置」中为当前密钥同步或配置至少一个对话模型")

        if source_prompt:
            user_instruction = "\n".join(filter(None, [
                f"原提示词标题：{card_meta.get('title')}" if card_meta and card_meta.get("title") else "",
                f"原提示词内容：{source_prompt}",
                f"目标载体：{'视频运镜与动作提示词' if media_type == 'video' else '高精度图像生成提示词'}",
                f"改写或扩写要求：{custom_twist or query or '请保留核心意境，丰富光影、构图与质感细节。'}",
            ]))
        else:
            user_instruction = "\n".join(filter(None, [
                f"目标载体：{'视频生成提示词（含主体动作、景别推拉摇移、节奏与光影）' if media_type == 'video' else '图像生成提示词（含构图、主体细节、材质、光线与风格）'}",
                f"创作需求：{query}",
                f"补充要求：{custom_twist}" if custom_twist else "",
            ]))

        req_body = json.dumps({
            "model": model_name,
            "stream": False,
            "temperature": 0.6,
            "messages": [
                {
                    "role": "system",
                    "content": "你是用户的 AI 提示词创作助手。请根据创作需求撰写或改写高质量、可直接用于 AI 生图/生视频的完整专业提示词，并在末尾附带 ```xiaoan-prompt {\"title\":\"简短中文标题\",\"category\":\"分类\",\"tags\":[\"标签1\",\"标签2\"],\"prompt\":\"完整提示词正文\",\"aspect_ratio\":\"1:1\"} ``` 结构块。",
                },
                {"role": "user", "content": user_instruction},
            ],
        }, ensure_ascii=False).encode("utf-8")
        req = Request(
            f"{base_url.rstrip('/')}/v1/chat/completions",
            data=req_body,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": seedream.USER_AGENT,
            },
        )
        try:
            with urlopen(req, timeout=45, context=seedream._ssl_context()) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"AI 提示词助手调用失败：{exc}") from exc

        choices = resp_data.get("choices") or []
        raw_text = str(((choices[0] if choices else {}).get("message") or {}).get("content") or "").strip()
        if not raw_text:
            raise ValueError("对话模型未返回有效提示词内容")
        extracted = self._parse_vault_completion(raw_text, (card_meta or {}).get("title") or "AI 定制提示词")
        return {
            "ok": True,
            "cached": False,
            "item_id": item_id,
            "media_type": media_type,
            **extracted,
            "model_used": model_name,
            "connection_name": connection.get("name", ""),
            "usage": resp_data.get("usage"),
        }

    def unlock_via_chat(self, settings: "Settings", payload: dict[str, Any]) -> dict[str, Any]:
        return self.assist_via_chat(settings, payload)

    @staticmethod
    def download(url: str, max_bytes: int, *, timeout: int = SOURCE_TIMEOUT) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("only HTTPS prompt sources are allowed")
        try:
            address = ipaddress.ip_address(parsed.hostname)
            if address.is_private or address.is_loopback or address.is_link_local:
                raise ValueError("private prompt source addresses are not allowed")
        except ValueError as exc:
            if "does not appear" not in str(exc):
                raise
        request = Request(
            url,
            headers={
                "User-Agent": "xiaoan-prompt-studio/2.0",
                "Accept": "application/json,text/markdown,text/html,text/plain",
            },
        )
        with urlopen(request, timeout=timeout, context=seedream._ssl_context()) as response:
            payload = response.read(max_bytes + 1)
        if len(payload) > max_bytes:
            raise ValueError(f"prompt source exceeds {max_bytes} bytes")
        return payload


# Browser credentials belong only to the current operation. Agent workers explicitly inherit its context.
_browser_keys: ContextVar[dict | None] = ContextVar("studio_browser_keys", default=None)


def decode_browser_key_map(header):
    try:
        values = json.loads(base64.b64decode(header or "", validate=True).decode("utf-8"))
        if isinstance(values, dict) and all(isinstance(v, str) and v for v in values.values()):
            return values
    except (ValueError, UnicodeError):
        pass
    raise ValueError("无效的浏览器密钥请求")


def probe_connection_models(base_url: str, api_key: str, connection_id: str, name: str) -> dict[str, Any]:
    environment = os.environ.copy()
    environment["KLONG_API_KEY"] = validate_api_key(api_key)
    environment["KLONG_BASE_URL"] = base_url
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    command = [
        sys.executable,
        str(GENERATE_SCRIPT),
        "--list-models",
        "--base-url", base_url,
        "--connection-id", connection_id or "connection-test",
        "--connection-name", name or "连接测试",
        "--timeout", "30",
        "--no-progress",
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", env=environment, timeout=35, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("连接测试超时") from exc
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "连接测试失败").strip()
        raise ValueError(message[-500:])
    try:
        return json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise ValueError("模型接口返回了无法识别的数据") from exc


class Settings:
    ENVIRONMENT_ID = ENVIRONMENT_CONNECTION_ID

    def __init__(self, settings_path: Path = SETTINGS_PATH) -> None:
        self.lock = threading.RLock()
        self.settings_path = settings_path
        self.data: dict[str, Any] = {}
        self.session_api_keys: dict[str, str] = {}
        self.load()

    def load(self) -> None:
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                self.data = payload
        except (OSError, ValueError):
            self.data = {}
        self._migrate_legacy()

    def _migrate_legacy(self) -> None:
        self.data.setdefault("auto_route_groups", True)
        if isinstance(self.data.get("connections"), list):
            return
        legacy_fields = {
            "base_url",
            "default_model",
            "api_key_dpapi",
            "api_key_keybox",
            "models",
            "models_synced_at",
        }
        connection = None
        if legacy_fields.intersection(self.data) or address_keys(self.data):
            connection = {
                "id": "default",
                "name": "默认连接",
                "base_url": LEGACY_BASE_URL if needs_personal_key(self.data) else DEFAULT_BASE_URL,
                "default_model": self.data.get("default_model") or DEFAULT_MODEL,
                "models": self.data.get("models") if isinstance(self.data.get("models"), list) else [],
                "models_synced_at": self.data.get("models_synced_at", ""),
            }
            if self.data.get("api_key_dpapi"):
                connection["api_key_dpapi"] = self.data["api_key_dpapi"]
            if self.data.get("api_key_keybox"):
                connection["api_key_keybox"] = self.data["api_key_keybox"]
            # The legacy envelope now lives in the nested record and remains bound to its original site.
            addresses = address_keys(self.data)
            for key in addresses:
                connection[key] = self.data[key]
            for key in legacy_fields.union(addresses):
                self.data.pop(key, None)
        self.data["schema_version"] = 3
        self.data["connections"] = [connection] if connection else []
        if connection:
            self.data["active_connection_id"] = (
                self.ENVIRONMENT_ID if self._environment_available() else connection["id"]
            )

    def persist(self) -> None:
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.settings_path.with_name(f".{self.settings_path.name}.{secrets.token_hex(4)}.tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
            temporary.replace(self.settings_path)
        finally:
            temporary.unlink(missing_ok=True)

    def set_output_dir(self, path: Path | None) -> None:
        with self.lock:
            if path is None:
                self.data.pop("output_dir", None)
            else:
                self.data["output_dir"] = str(path.resolve())
            self.persist()

    def set_keyring_options(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if "auto_route_groups" in payload:
                self.data["auto_route_groups"] = bool(payload.get("auto_route_groups"))
            self.persist()
        return self.snapshot()

    @staticmethod
    def _connection_id(value: object) -> str:
        connection_id = clean(value)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", connection_id):
            raise ValueError("invalid connection id")
        return connection_id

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

    def _stored_connections(self) -> list[dict[str, Any]]:
        connections = self.data.get("connections", [])
        return [item for item in connections if isinstance(item, dict)] if isinstance(connections, list) else []

    def _stored_connection(self, connection_id: str) -> dict[str, Any] | None:
        return next((item for item in self._stored_connections() if clean(item.get("id")) == connection_id), None)

    def _environment_available(self) -> bool:
        return environment_connection_available()

    def _preset_env_connections(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in preset_environment_connections():
            pid = p["id"]
            p_cache = self.data.get(f"preset_cache_{pid}") if isinstance(self.data.get(f"preset_cache_{pid}"), dict) else {}
            patterns = p["allowed_models"]
            image_source = IMAGE_MODELS if p["base_url"] == DEFAULT_BASE_URL else self._models(p_cache.get("models", []))
            models = [m for m in image_source if matches_allowed_models(m, patterns)]
            cached_video = [h3_video.MODEL if h3_video.is_h3_model(m) else m for m in self._models(p_cache.get("video_models", []))]
            if p["base_url"] == DEFAULT_BASE_URL:
                for extra_vid in ("happywan", *sdj_video.JSON_MODELS, *h3_video.MODELS):
                    if extra_vid.lower() not in {x.lower() for x in cached_video}:
                        cached_video.append(extra_vid)
            cached_video = list({x.lower(): x for x in cached_video}.values())
            v_models = [m for m in cached_video if matches_allowed_models(m, patterns)]
            c_models = [m for m in self._models(p_cache.get("chat_models", [])) if matches_allowed_models(m, patterns)]
            a_models = [m for m in self._models(p_cache.get("all_models", [])) if matches_allowed_models(m, patterns)]
            out.append({
                "id": pid,
                "name": p["name"],
                "base_url": p["base_url"],
                "default_model": (models[0] if models else v_models[0] if v_models else c_models[0] if c_models else DEFAULT_MODEL)[:120],
                "models": models,
                "video_models": v_models,
                "chat_models": c_models,
                "all_models": a_models,
                "detected_groups": self._models(p_cache.get("detected_groups", []), 20),
                "m2a_protocol": False,
                "models_synced_at": clean(p_cache.get("models_synced_at")),
                "key_configured": True,
                "key_source": "preset",
                "is_preset": True,
                "key_hint": "官方内置",
                "persistent_secret_storage": True,
                "readonly": True,
            })
        return out

    def _environment_connection(self) -> dict[str, Any] | None:
        if not self._environment_available():
            return None
        key = os.environ.get("KLONG_API_KEY", "").strip()
        return {
            "id": self.ENVIRONMENT_ID,
            "name": "环境变量",
            "base_url": validate_base_url(os.environ.get("KLONG_BASE_URL") or DEFAULT_BASE_URL),
            "default_model": clean(os.environ.get("KLONG_DEFAULT_MODEL") or DEFAULT_MODEL)[:120],
            "models": self._models(self.data.get("environment_models", [])),
            "video_models": self._models(self.data.get("environment_video_models", [])),
            "chat_models": self._models(self.data.get("environment_chat_models", [])),
            "all_models": self._models(self.data.get("environment_all_models", [])),
            "detected_groups": self._models(self.data.get("environment_detected_groups", []), 20),
            "m2a_protocol": False,
            "models_synced_at": clean(self.data.get("environment_models_synced_at")),
            "key_configured": bool(key),
            "key_source": "environment",
            "key_hint": f"••••{key[-4:]}" if key else "",
            "persistent_secret_storage": True,
            "readonly": True,
        }

    def _stored_api_key(self, connection: dict[str, Any]) -> str:
        if needs_personal_key(connection):
            return ""
        connection_id = clean(connection.get("id"))
        if connection.get("key_storage") == "browser":
            entry = (_browser_keys.get() or {}).get(connection_id)
            return entry[1] if entry and entry[0] == connection.get("browser_key_ref") else ""
        session_key = self.session_api_keys.get(connection_id, "")
        if session_key:
            return session_key
        try:
            return unprotect_local_secret(connection)
        except (OSError, ValueError):
            return ""

    def _stored_snapshot(self, connection: dict[str, Any]) -> dict[str, Any]:
        if needs_personal_key(connection):
            return {
                "id": clean(connection.get("id")), "name": clean(connection.get("name")) or "未命名连接",
                "base_url": DEFAULT_BASE_URL, "default_model": DEFAULT_MODEL, "models": [], "video_models": [],
                "chat_models": [], "all_models": [], "detected_groups": [], "models_synced_at": "", "m2a_protocol": False,
                "key_configured": False, "key_source": "none", "key_hint": "", "requires_new_key": True,
                "persistent_secret_storage": persistent_storage_supported(), "readonly": False,
            }
        key = self._stored_api_key(connection)
        persisted = bool(connection.get("api_key_dpapi") or connection.get("api_key_keybox"))
        raw_models = self._models(connection.get("models", []))
        raw_chat = self._models(connection.get("chat_models", []))
        clean_image_models: list[str] = []
        displaced_chat: list[str] = []
        for m in raw_models:
            mlow = m.lower()
            if mlow.startswith("gpt-") and not mlow.startswith("gpt-image-"):
                displaced_chat.append(m)
            else:
                clean_image_models.append(m)
        for m in displaced_chat:
            if m not in raw_chat:
                raw_chat.append(m)
        return {
            "id": clean(connection.get("id")),
            "name": clean(connection.get("name")) or "未命名连接",
            "base_url": DEFAULT_BASE_URL,
            "default_model": clean(connection.get("default_model") or DEFAULT_MODEL)[:120],
            "models": clean_image_models,
            "video_models": self._models(connection.get("video_models", [])),
            "chat_models": raw_chat,
            "all_models": self._models(connection.get("all_models", [])),
            "detected_groups": self._models(connection.get("detected_groups", []), 20),
            "m2a_protocol": bool(connection.get("m2a_protocol")),
            "models_synced_at": clean(connection.get("models_synced_at")),
            "key_configured": bool(key),
            "key_storage": connection.get("key_storage", "legacy"),
            "browser_key_ref": connection.get("browser_key_ref", "") if connection.get("key_storage") == "browser" else "",
            "key_source": "browser" if connection.get("key_storage") == "browser" and key else "secure_storage" if persisted and key else "session" if key else "none",
            "key_hint": f"••••{key[-4:]}" if key else "",
            "persistent_secret_storage": connection.get("key_storage") != "browser" and persistent_storage_supported(),
            "readonly": False,
        }

    def _active_connection_id(self) -> str:
        return active_connection_id(self.data)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            user_conns = [self._stored_snapshot(item) for item in self._stored_connections()]
            preset_conns = self._preset_env_connections()
            environment = self._environment_connection() if not preset_conns else None
            connections = [*user_conns, *([environment] if environment else []), *preset_conns]
            for conn in connections:
                previous_images = set(conn["models"])
                if conn["base_url"] == DEFAULT_BASE_URL and not conn.get("is_preset"):
                    conn["models"] = list(IMAGE_MODELS)
                    conn["video_models"] = list({
                        m.lower(): (h3_video.MODEL if h3_video.is_h3_model(m) else m)
                        for m in [*conn["video_models"], "happywan", *sdj_video.JSON_MODELS, *h3_video.MODELS]
                    }.values())
                else:
                    conn["models"] = [m for m in conn["models"] if m in IMAGE_MODELS]
                    conn["video_models"] = list({
                        m.lower(): (h3_video.MODEL if h3_video.is_h3_model(m) else m)
                        for m in conn["video_models"]
                    }.values())
                conn["video_models"] = [m for m in conn["video_models"] if m not in IMAGE_MODELS]
                non_image = set(conn["video_models"]) | set(conn["chat_models"])
                def visible(m):
                    return m in IMAGE_MODELS or (fallback_model_kind(m) and (m not in previous_images or m in non_image))
                conn["all_models"] = list(dict.fromkeys([m for m in conn["all_models"] if visible(m)] + conn["models"] + conn["video_models"]))
                conn["chat_models"] = [m for m in conn["chat_models"] if m not in ("happywan", *sdj_video.JSON_MODELS) and not h3_video.is_h3_model(m) and m not in IMAGE_MODELS and fallback_model_kind(m)]
                if not visible(conn["default_model"]):
                    conn["default_model"] = DEFAULT_MODEL
            active_id = self._active_connection_id()
            if not any(item["id"] == active_id for item in connections):
                active_id = next((c["id"] for c in connections if c.get("key_configured")), connections[0]["id"] if connections else "")
            active = next((item for item in connections if item["id"] == active_id), None)
            auto_route = self.data.get("auto_route_groups", True) is not False

        fallback = {
            "id": "",
            "name": "未配置",
            "base_url": DEFAULT_BASE_URL,
            "default_model": DEFAULT_MODEL,
            "key_configured": False,
            "key_source": "none",
            "key_hint": "",
            "persistent_secret_storage": persistent_storage_supported(),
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

        # Build keyring-wide aggregated model lists for ready connections
        keyring_image_models: list[str] = []
        keyring_video_models: list[str] = []
        keyring_chat_models: list[str] = []
        model_to_connection: dict[str, dict[str, str]] = {}
        for conn in connections:
            if not conn.get("key_configured"):
                continue
            for m in conn.get("models") or []:
                if m not in keyring_image_models:
                    keyring_image_models.append(m)
                model_to_connection.setdefault(m, {"id": conn["id"], "name": conn["name"]})
            for m in conn.get("video_models") or []:
                if m not in keyring_video_models:
                    keyring_video_models.append(m)
                model_to_connection.setdefault(m, {"id": conn["id"], "name": conn["name"]})
            for m in conn.get("chat_models") or []:
                if m not in keyring_chat_models:
                    keyring_chat_models.append(m)
                model_to_connection.setdefault(m, {"id": conn["id"], "name": conn["name"]})

        # Deprioritize web-free text-only models (e.g. gpt-6 without tool support) behind full agent models
        keyring_chat_models.sort(key=lambda mid: (1 if mid.lower() == "gpt-6" else 0))

        return {
            "schema_version": 3,
            "auto_route_groups": auto_route,
            "cli_agent_paths": self.cli_agent_paths(),
            "active_connection_id": active_id,
            "active_connection": active,
            "connections": connections,
            "keyring": {
                "image_models": keyring_image_models,
                "video_models": keyring_video_models,
                "chat_models": keyring_chat_models,
                "model_owners": model_to_connection,
            },
            # Compatibility fields
            "base_url": active["base_url"],
            "default_model": active["default_model"],
            "key_configured": active["key_configured"],
            "key_source": active["key_source"],
            "key_hint": active["key_hint"],
            "persistent_secret_storage": active["persistent_secret_storage"],
            "models": active["models"],
        }

    def _write_connection(self, connection: dict[str, Any], payload: dict[str, Any]) -> None:
        require_connection_address(payload, DEFAULT_BASE_URL)
        connection_id = self._connection_id(connection.get("id"))
        api_key = str(payload.get("api_key") or "").strip()
        clear_api_key = bool(payload.get("clear_api_key"))
        browser_record = connection.get("key_storage") == "browser"
        browser_save = "key_storage" in payload or "browser_key_ref" in payload
        reference = payload.get("browser_key_ref")
        if browser_save and (payload.get("key_storage") != "browser" or not isinstance(reference, str)
                             or (reference and not re.fullmatch(r"[a-f0-9]{32}", reference))):
            raise ValueError("无效的浏览器密钥引用")
        if (browser_record or browser_save) and api_key:
            raise ValueError("请在浏览器中保存此连接的密钥")
        validate_api_key(api_key)
        if needs_personal_key(connection):
            if not api_key and not clear_api_key and not (browser_save and reference):
                raise ValueError("该个人连接的旧密钥绑定了其他接口，请重新填写小安 API Key")
            self._reset_connection_site(connection)
        connection["name"] = self._connection_name(payload.get("name") or connection.get("name"))
        connection["base_url"] = DEFAULT_BASE_URL
        default_model = clean(payload.get("default_model") or connection.get("default_model") or DEFAULT_MODEL)
        if not default_model or len(default_model) > 120:
            raise ValueError("默认模型不能为空且不能超过 120 个字符")
        connection["default_model"] = default_model
        for field, limit in (
            ("models", 300),
            ("video_models", 200),
            ("chat_models", 300),
            ("all_models", 500),
            ("detected_groups", 20),
        ):
            if field in payload:
                connection[field] = self._models(payload.get(field), limit)
            else:
                connection[field] = self._models(connection.get(field, []), limit)
        if "m2a_protocol" in payload:
            connection["m2a_protocol"] = bool(payload.get("m2a_protocol"))
        if browser_save or browser_record:
            connection["key_storage"] = "browser"
            if clear_api_key or browser_save:
                connection["browser_key_ref"] = "" if clear_api_key else reference
            for field in ("api_key", "api_key_dpapi", "api_key_keybox"):
                connection.pop(field, None)
            self.session_api_keys.pop(connection_id, None)
        elif clear_api_key:
            connection.pop("api_key_dpapi", None)
            connection.pop("api_key_keybox", None)
            self.session_api_keys.pop(connection_id, None)
        elif api_key:
            connection.pop("api_key_dpapi", None)
            connection.pop("api_key_keybox", None)
            try:
                scheme, encoded = protect_local_secret(api_key)
                connection[f"api_key_{scheme}"] = encoded
                self.session_api_keys.pop(connection_id, None)
            except OSError:
                self.session_api_keys[connection_id] = api_key

    @staticmethod
    def _reset_connection_site(connection):
        for field in (*address_keys(connection), "api_key_dpapi", "api_key_keybox", "models", "all_models",
                      "chat_models", "video_models", "detected_groups", "models_synced_at", "default_model", "m2a_protocol"):
            connection.pop(field, None)

    def cli_agent_paths(self) -> dict[str, str]:
        with self.lock:
            raw = self.data.get("cli_agent_paths")
            if not isinstance(raw, dict):
                return {}
            return {
                k: clean(raw.get(k))[:400]
                for k in ("codex", "claude", "agy")
                if clean(raw.get(k))
            }

    def set_cli_agent_paths(self, payload: dict[str, Any]) -> dict[str, str]:
        with self.lock:
            current = dict(self.data.get("cli_agent_paths") or {}) if isinstance(self.data.get("cli_agent_paths"), dict) else {}
            for k in ("codex", "claude", "agy"):
                if k in payload:
                    val = clean(payload.get(k))[:400]
                    if val:
                        current[k] = val
                    else:
                        current.pop(k, None)
            self.data["cli_agent_paths"] = current
            self.persist()
            return dict(current)

    def create(self, payload: dict[str, Any], request_headers: dict[str, str] | None = None) -> dict[str, Any]:
        with self.lock:
            connection_id = secrets.token_hex(6)
            connection = {"id": connection_id, "name": payload.get("name") or "新连接"}
            self._write_connection(connection, payload)
            connections = self._stored_connections()
            connections.append(connection)
            self.data["connections"] = connections
            self.data["schema_version"] = 3
            if payload.get("activate", True) or not self._active_connection_id():
                self.data["active_connection_id"] = connection_id
            self.persist()
        return self.snapshot()

    def update(self, connection_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        connection_id = self._connection_id(connection_id)
        if connection_id == self.ENVIRONMENT_ID or connection_id.startswith("preset-"):
            raise ValueError("内置环境变量连接为只读配置")
        with self.lock:
            connection = self._stored_connection(connection_id)
            if not connection:
                raise ValueError("连接配置不存在")
            changed = dict(connection)
            self._write_connection(changed, payload)
            connection.clear()
            connection.update(changed)
            self.persist()
        return self.snapshot()

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        connection_id = clean(payload.get("connection_id")) or self._active_connection_id()
        if connection_id and connection_id != self.ENVIRONMENT_ID and self._stored_connection(connection_id):
            return self.update(connection_id, payload)
        return self.create(payload)

    def activate(self, connection_id: str) -> dict[str, Any]:
        connection_id = self._connection_id(connection_id)
        if connection_id == self.ENVIRONMENT_ID:
            if not self._environment_available():
                raise ValueError("环境变量连接当前不可用")
        elif connection_id.startswith("preset-"):
            if not any(p["id"] == connection_id for p in preset_environment_connections()):
                raise ValueError("内置福利连接不存在")
        elif not self._stored_connection(connection_id):
            raise ValueError("连接配置不存在")
        with self.lock:
            self.data["active_connection_id"] = connection_id
            self.persist()
        return self.snapshot()

    def delete(self, connection_id: str) -> dict[str, Any]:
        connection_id = self._connection_id(connection_id)
        if connection_id == self.ENVIRONMENT_ID or connection_id.startswith("preset-"):
            raise ValueError("内置环境变量连接不能删除")
        with self.lock:
            connections = self._stored_connections()
            if not any(clean(item.get("id")) == connection_id for item in connections):
                raise ValueError("连接配置不存在")
            was_active = clean(self.data.get("active_connection_id")) == connection_id
            self.data["connections"] = [item for item in connections if clean(item.get("id")) != connection_id]
            self.session_api_keys.pop(connection_id, None)
            if was_active:
                self.data["active_connection_id"] = (
                    self.ENVIRONMENT_ID if self._environment_available()
                    else clean(self.data["connections"][0].get("id")) if self.data["connections"]
                    else ""
                )
            self.persist()
        return self.snapshot()

    @staticmethod
    def _snapshot_supports_model(conn_snapshot: dict[str, Any], target_model: str) -> bool:
        target = target_model.strip().lower()
        if not target:
            return False
        for field in ("all_models", "models", "video_models", "chat_models"):
            items = conn_snapshot.get(field) or []
            if any(clean(m).lower() == target for m in items):
                return True
        return False

    def resolve(self, connection_id: object = "", target_model: object = "") -> dict[str, Any]:
        explicit_id = clean(connection_id)
        requested_id = explicit_id or self._active_connection_id()
        model_name = clean(target_model)
        snap = self.snapshot()
        auto_route = snap.get("auto_route_groups", True) is not False
        ready_conns = [c for c in snap["connections"] if c.get("key_configured")]

        chosen_snapshot = next((c for c in ready_conns if c["id"] == requested_id), None)
        if auto_route and model_name:
            chosen_synced = bool(chosen_snapshot and (chosen_snapshot.get("all_models") or chosen_snapshot.get("models")))
            if explicit_id and chosen_snapshot and self._snapshot_supports_model(chosen_snapshot, model_name):
                pass
            elif not chosen_snapshot or (chosen_synced and not self._snapshot_supports_model(chosen_snapshot, model_name)):
                matched = next((c for c in ready_conns if self._snapshot_supports_model(c, model_name)), None)
                if matched:
                    chosen_snapshot = matched

        if not chosen_snapshot and ready_conns and not clean(connection_id):
            chosen_snapshot = ready_conns[0]

        if not chosen_snapshot:
            if not snap["connections"]:
                raise ValueError("请先在右上角「设置 → 连接」中添加小安 API Key")
            raise ValueError("请先为当前连接配置有效的 API Key")

        cid = chosen_snapshot["id"]
        if cid == self.ENVIRONMENT_ID:
            api_key = os.environ.get("KLONG_API_KEY", "").strip()
        elif cid.startswith("preset-"):
            p_hit = next((p for p in preset_environment_connections() if p["id"] == cid), None)
            if p_hit and model_name and not matches_allowed_models(model_name, p_hit["allowed_models"]):
                raise ValueError("预设连接未开放此模型")
            api_key = str(p_hit["api_key"]) if p_hit else ""
        else:
            stored = self._stored_connection(self._connection_id(cid))
            api_key = self._stored_api_key(stored) if stored else ""
        if not api_key:
            raise ValueError("请先为当前连接填写 API Key")
        return {
            "id": cid,
            "name": str(chosen_snapshot["name"]),
            "api_key": validate_api_key(api_key),
            "base_url": str(chosen_snapshot["base_url"]),
            "default_model": str(chosen_snapshot["default_model"]),
            "m2a_protocol": bool(chosen_snapshot.get("m2a_protocol")),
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
        requested_id = clean(connection_id) or self._active_connection_id()
        snapshot = self.snapshot()
        connection = next((item for item in snapshot["connections"] if item["id"] == requested_id), None)
        return str((connection or snapshot["active_connection"])["default_model"])

    def test(self, payload: dict[str, Any]) -> dict[str, Any]:
        connection_id = clean(payload.get("connection_id"))
        current: dict[str, Any] = {}
        if connection_id:
            if connection_id == self.ENVIRONMENT_ID or connection_id.startswith("preset-"):
                current = self.resolve(connection_id)
            else:
                stored = self._stored_connection(self._connection_id(connection_id))
                if not stored:
                    raise ValueError("连接配置不存在")
                if "browser_key_ref" in payload and (stored.get("key_storage") != "browser" or
                        stored.get("browser_key_ref") != payload["browser_key_ref"] or needs_personal_key(stored)):
                    raise ValueError("浏览器密钥已更换，请刷新设置")
                current = {"api_key": self._stored_api_key(stored), "base_url": DEFAULT_BASE_URL}
        base_url = current.get("base_url") or DEFAULT_BASE_URL
        require_connection_address(payload, base_url)
        api_key = str(payload.get("api_key") or "").strip() or str(current.get("api_key") or "")
        if not api_key:
            raise ValueError("请先填写 API Key")
        bundle = probe_connection_models(base_url, api_key, connection_id or "connection-test", clean(payload.get("name")) or "连接测试")

        image_models = self._models(bundle.get("models", []), 300)
        video_models = self._models(bundle.get("video_models", []), 200)
        chat_models = self._models(bundle.get("chat_models", []), 300)
        all_models = self._models(bundle.get("all_models", []), 500)
        detected_groups = self._models(bundle.get("detected_groups", []), 20)
        preset = next((p for p in preset_environment_connections() if p["id"] == connection_id), None)
        allowed = preset["allowed_models"] if preset else []
        if base_url == DEFAULT_BASE_URL:
            video_models = list({
                m.lower(): (h3_video.MODEL if h3_video.is_h3_model(m) else m)
                for m in [*video_models, "happywan", *sdj_video.JSON_MODELS, *h3_video.MODELS]
            }.values())
            image_models = [m for m in IMAGE_MODELS if matches_allowed_models(m, allowed)]
            all_models = list(dict.fromkeys([m for m in all_models if m not in IMAGE_MODELS] + image_models + video_models))
        else:
            video_models = list({
                m.lower(): (h3_video.MODEL if h3_video.is_h3_model(m) else m)
                for m in video_models
            }.values())
        if allowed:
            image_models = [m for m in image_models if matches_allowed_models(m, allowed)]
            video_models = [m for m in video_models if matches_allowed_models(m, allowed)]
            chat_models = [m for m in chat_models if matches_allowed_models(m, allowed)]
            all_models = [m for m in all_models if matches_allowed_models(m, allowed)]

        with self.lock:
            now = now_iso()
            if connection_id == self.ENVIRONMENT_ID and self._environment_available():
                self.data["environment_models"] = image_models
                self.data["environment_video_models"] = video_models
                self.data["environment_chat_models"] = chat_models
                self.data["environment_all_models"] = all_models
                self.data["environment_detected_groups"] = detected_groups
                self.data["environment_models_synced_at"] = now
                self.persist()
            elif connection_id.startswith("preset-"):
                self.data[f"preset_cache_{connection_id}"] = {
                    "models": image_models,
                    "video_models": video_models,
                    "chat_models": chat_models,
                    "all_models": all_models,
                    "detected_groups": detected_groups,
                    "models_synced_at": now,
                }
                self.persist()
            elif connection_id:
                connection = self._stored_connection(connection_id)
                if connection and (
                    connection.get("key_storage") != "browser"
                    or (connection.get("browser_key_ref") and connection.get("browser_key_ref") == payload.get("browser_key_ref"))
                ):
                    connection["models"] = image_models
                    connection["video_models"] = video_models
                    connection["chat_models"] = chat_models
                    connection["all_models"] = all_models
                    connection["detected_groups"] = detected_groups
                    connection["models_synced_at"] = now
                    self.persist()
        return {
            "ok": True,
            "models": image_models,
            "video_models": video_models,
            "chat_models": chat_models,
            "all_models": all_models,
            "detected_groups": detected_groups,
            "model_count": len(image_models),
            "total_model_count": len(all_models),
        }


class Gallery:
    SORTS = {"created_desc", "created_asc", "name_asc", "name_desc", "size_asc", "size_desc"}

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir.resolve()
        self.object_store = S3MediaStore()
        self.storage_user_id = "local"
        self.private_dir = self.output_dir / ".xiaoan"
        legacy_private_dir = self.output_dir / ".klong"
        if legacy_private_dir.is_dir() and not self.private_dir.exists():
            self.private_dir = legacy_private_dir
        self.metadata_dir = self.private_dir / "jobs"
        self.refs_dir = self.private_dir / "refs"
        self.projects_path = self.private_dir / "projects.json"
        self.lock = threading.RLock()
        # 阶段 3：作品标签（按 asset_id 存储，移动/删除时迁移与清理）
        self.tags = media_tags.TagStore(self)

    @staticmethod
    def _safe_folder_dir_name(name: str) -> str:
        cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", clean(name)).strip(" .-")[:36]
        return cleaned or "新建项目"

    def _load_projects_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {"active_project_id": "default", "folders": [], "starred": []}
        try:
            if self.projects_path.is_file():
                raw = json.loads(self.projects_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    state["active_project_id"] = clean(raw.get("active_project_id")) or "default"
                    if isinstance(raw.get("folders"), list):
                        state["folders"] = [
                            {
                                "id": clean(f.get("id")),
                                "name": clean(f.get("name"))[:36],
                                "dir_name": clean(f.get("dir_name")) or self._safe_folder_dir_name(clean(f.get("name"))),
                                "created_at": clean(f.get("created_at")) or now_iso(),
                                "updated_at": clean(f.get("updated_at")) or now_iso(),
                            }
                            for f in raw["folders"]
                            if isinstance(f, dict) and clean(f.get("id")) and clean(f.get("id")) != "default" and clean(f.get("name"))
                        ]
                    if isinstance(raw.get("starred"), list):
                        state["starred"] = [clean(x) for x in raw["starred"] if clean(x)]
        except (OSError, ValueError):
            pass

        # Auto-discover real subdirectories in output_dir (excluding .xiaoan and uploads)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        known_dirs = {f["dir_name"] for f in state["folders"]}
        changed = False
        for child in sorted(self.output_dir.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name == "uploads":
                continue
            if child.name not in known_dirs:
                digest = hashlib.sha256(child.name.encode("utf-8")).hexdigest()[:10]
                now = now_iso()
                state["folders"].append({
                    "id": f"proj_{digest}",
                    "name": child.name[:36],
                    "dir_name": child.name,
                    "created_at": now,
                    "updated_at": now,
                })
                known_dirs.add(child.name)
                changed = True
        valid_ids = {f["id"] for f in state["folders"]}
        if state["active_project_id"] != "default" and state["active_project_id"] not in valid_ids:
            state["active_project_id"] = "default"
            changed = True
        if changed:
            self._save_projects_state(state)
        return state

    def _save_projects_state(self, state: dict[str, Any]) -> None:
        self.private_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.projects_path.with_name(f".{self.projects_path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.replace(self.projects_path)
        finally:
            tmp.unlink(missing_ok=True)

    def active_project_id(self) -> str:
        with self.lock:
            return self._load_projects_state()["active_project_id"]

    def project_output_dir(self, project_id: str | None = None) -> Path:
        with self.lock:
            state = self._load_projects_state()
            pid = clean(project_id) or state["active_project_id"] or "default"
            if pid == "default":
                self.output_dir.mkdir(parents=True, exist_ok=True)
                return self.output_dir
            hit = next((f for f in state["folders"] if f["id"] == pid), None)
            if not hit:
                self.output_dir.mkdir(parents=True, exist_ok=True)
                return self.output_dir
            target = (self.output_dir / hit["dir_name"]).resolve()
            if self.output_dir not in target.parents:
                return self.output_dir
            target.mkdir(parents=True, exist_ok=True)
            return target

    def projects_snapshot(self) -> dict[str, Any]:
        with self.lock:
            state = self._load_projects_state()
            records = self._active_records("", "all", "all", False)
            counts: dict[str, list[int]] = {}
            for rec in records:
                pid = rec.get("project_id") or "default"
                pair = counts.setdefault(pid, [0, 0])
                if rec.get("media_type") == "video":
                    pair[1] += 1
                else:
                    pair[0] += 1
            def_c = counts.get("default", [0, 0])
            sorted_folders = sorted(state["folders"], key=lambda f: f.get("updated_at", ""), reverse=True)
            items = [{
                "id": "default",
                "name": "默认项目",
                "created_at": "",
                "updated_at": "",
                "image_count": def_c[0],
                "video_count": def_c[1],
            }]
            for f in sorted_folders:
                fc = counts.get(f["id"], [0, 0])
                items.append({
                    "id": f["id"],
                    "name": f["name"],
                    "created_at": f["created_at"],
                    "updated_at": f["updated_at"],
                    "image_count": fc[0],
                    "video_count": fc[1],
                })
            return {"active_project_id": state["active_project_id"], "items": items}

    def mutate_projects(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = clean(payload.get("action"))
        with self.lock:
            state = self._load_projects_state()
            if action == "create":
                name = clean(payload.get("name"))[:36]
                if not name:
                    raise ValueError("请输入文件夹名称")
                base_dir = self._safe_folder_dir_name(name)
                dir_name = base_dir
                seq = 2
                existing_dirs = {f["dir_name"] for f in state["folders"]}
                while dir_name in existing_dirs or dir_name == "uploads":
                    dir_name = f"{base_dir}-{seq}"
                    seq += 1
                (self.output_dir / dir_name).mkdir(parents=True, exist_ok=True)
                now = now_iso()
                created = {
                    "id": f"proj_{secrets.token_hex(5)}",
                    "name": name,
                    "dir_name": dir_name,
                    "created_at": now,
                    "updated_at": now,
                }
                state["folders"].insert(0, created)
                state["active_project_id"] = created["id"]
                self._save_projects_state(state)
                return {**self.projects_snapshot(), "created": created}
            if action == "select":
                target_id = clean(payload.get("id")) or "default"
                if target_id != "default" and not any(f["id"] == target_id for f in state["folders"]):
                    raise ValueError("项目文件夹不存在")
                state["active_project_id"] = target_id
                self._save_projects_state(state)
                return self.projects_snapshot()
            if action == "rename":
                target_id = clean(payload.get("id"))
                name = clean(payload.get("name"))[:36]
                if not target_id or target_id == "default":
                    raise ValueError("默认项目不可重命名")
                if not name:
                    raise ValueError("文件夹名称不能为空")
                hit = next((f for f in state["folders"] if f["id"] == target_id), None)
                if not hit:
                    raise ValueError("项目文件夹不存在")
                hit["name"] = name
                hit["updated_at"] = now_iso()
                self._save_projects_state(state)
                return self.projects_snapshot()
            if action == "delete":
                target_id = clean(payload.get("id"))
                if not target_id or target_id == "default":
                    raise ValueError("默认项目不可移除")
                hit = next((f for f in state["folders"] if f["id"] == target_id), None)
                if hit:
                    sub = (self.output_dir / hit["dir_name"]).resolve()
                    if sub.is_dir() and self.output_dir in sub.parents:
                        for item in list(sub.iterdir()):
                            if item.is_file():
                                dest = self.output_dir / item.name
                                if dest.exists():
                                    dest = self.output_dir / f"{item.stem}-{secrets.token_hex(2)}{item.suffix}"
                                try:
                                    item.rename(dest)
                                except OSError:
                                    pass
                        try:
                            sub.rmdir()
                        except OSError:
                            pass
                state["folders"] = [f for f in state["folders"] if f["id"] != target_id]
                if state["active_project_id"] == target_id:
                    state["active_project_id"] = "default"
                self._save_projects_state(state)
                return self.projects_snapshot()
            raise ValueError(f"不支持的项目文件夹操作：{action}")

    def image_id(self, path: Path) -> str:
        # 快路径：不做 resolve()。Windows 上 Path.resolve() 每调用一次都要打开文件句柄
        # (nt._getfinalpathname)，作品列表里有几百张图时就是几百次系统调用。
        try:
            relative = path.relative_to(self.output_dir).as_posix()
        except ValueError:
            relative = path.resolve().relative_to(self.output_dir).as_posix()
        return base64.urlsafe_b64encode(relative.encode("utf-8")).decode("ascii").rstrip("=")

    def thumb_cache_path(self, target: Path, width: int) -> Path:
        """缩略图磁盘缓存路径：按 相对路径 + mtime + 大小 + 宽度 做键。"""
        try:
            relative = target.relative_to(self.output_dir).as_posix()
        except ValueError:
            relative = target.name
        try:
            stat = target.stat()
            stamp = f"{stat.st_mtime_ns}:{stat.st_size}"
        except OSError:
            stamp = "0:0"
        key = hashlib.sha256(f"{relative}\n{stamp}\n{width}\nthumb-v1".encode("utf-8")).hexdigest()[:32]
        return self.private_dir / "thumbs" / f"{key}.webp"

    def persist_reference_inputs(self, data_urls: list[str], asset_paths: list[str]) -> list[str]:
        saved: list[str] = []
        blobs: list[bytes] = []
        for raw_url in data_urls[:MAX_INPUT_IMAGES]:
            if "," not in raw_url:
                continue
            _, encoded = raw_url.split(",", 1)
            try:
                content = base64.b64decode(encoded, validate=True)
                if content and len(content) <= MAX_INPUT_BYTES:
                    blobs.append(content)
            except (binascii.Error, ValueError):
                continue
        for ap in asset_paths[:MAX_INPUT_IMAGES]:
            try:
                p = Path(ap).resolve()
                if p.is_file() and p.stat().st_size <= MAX_INPUT_BYTES:
                    blobs.append(p.read_bytes())
            except OSError:
                continue
        if not blobs:
            return saved
        self.refs_dir.mkdir(parents=True, exist_ok=True)
        for content in blobs[:MAX_INPUT_IMAGES]:
            try:
                mime = image_mime(content)
            except ValueError:
                continue
            ext = ".png" if mime == "image/png" else ".webp" if mime == "image/webp" else ".jpg"
            digest = hashlib.sha256(content).hexdigest()[:20]
            fname = f"ref-{digest}{ext}"
            target = self.refs_dir / fname
            if not target.is_file():
                try:
                    target.write_bytes(content)
                except OSError:
                    continue
            saved.append(fname)
        return saved

    def hydrate_references(self, raw_files: object) -> list[dict[str, str]]:
        if not isinstance(raw_files, list):
            return []
        out: list[dict[str, str]] = []
        for raw_fn in raw_files:
            fname = clean(raw_fn)
            if not re.fullmatch(r"ref-[0-9a-f]{12,40}\.(?:png|jpg|jpeg|webp)", fname):
                continue
            if (self.refs_dir / fname).is_file():
                rid = f"ref_{fname}"
                out.append({
                    "id": rid,
                    "name": f"参考图 {len(out) + 1}",
                    "url": f"/api/gallery/image?id={rid}",
                })
        return out

    def resolve_image(self, image_id: str) -> Path:
        if image_id.startswith("ref_"):
            fname = image_id[4:]
            if not re.fullmatch(r"ref-[0-9a-f]{12,40}\.(?:png|jpg|jpeg|webp)", fname):
                raise ValueError("invalid reference id")
            ref_target = (self.refs_dir / fname).resolve()
            if ref_target.parent != self.refs_dir.resolve() or not ref_target.is_file():
                raise ValueError("reference media not found")
            return ref_target
        try:
            padding = "=" * (-len(image_id) % 4)
            relative_text = base64.urlsafe_b64decode(image_id + padding).decode("utf-8")
            relative = PurePosixPath(relative_text)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("invalid media id") from exc
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("invalid media path")
        raw_target = self.output_dir / Path(*relative.parts)
        if raw_target.is_symlink():
            raise ValueError("media not found")
        target = raw_target.resolve()
        if (
            self.output_dir not in target.parents
            or self.private_dir == target
            or self.private_dir in target.parents
            or target.is_symlink()
            or target.suffix.lower() not in MEDIA_EXTENSIONS
        ):
            raise ValueError("media not found")
        if not target.is_file():
            if not self.object_store.restore_file(self.storage_user_id, relative.as_posix(), target):
                raise ValueError("media not found")
        return target

    def _manifest_signature(self) -> tuple[int, int]:
        """作品清单目录的廉价位指纹：文件数 + 最新 mtime（纳秒）。"""
        try:
            entries = list(self.metadata_dir.glob("*.json"))
        except OSError:
            return (0, 0)
        if not entries:
            return (0, 0)
        newest = 0
        for entry in entries:
            try:
                stamp = entry.stat().st_mtime_ns
            except OSError:
                continue
            if stamp > newest:
                newest = stamp
        return (len(entries), newest)

    def _metadata(self) -> dict[str, dict[str, Any]]:
        # 清单解析（69 个 JSON ≈ 13ms）按目录指纹缓存：作品列表、筛选项、任务历史
        # 都会反复读它，之前每次请求都要重新解析一遍全部文件。
        signature = self._manifest_signature()
        cached = getattr(self, "_metadata_cache", None)
        if cached is not None and cached[0] == signature:
            return cached[1]
        mapped: dict[str, dict[str, Any]] = {}
        if not self.metadata_dir.is_dir():
            self._metadata_cache = (signature, mapped)
            return mapped
        manifests = sorted(self.metadata_dir.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        for manifest in manifests:
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                for image in data.get("images", []):
                    relative = clean(image.get("path"))
                    if relative and relative not in mapped:
                        mapped[relative] = {**data, **image, "media_type": "image"}
                for video in data.get("videos", []):
                    relative = clean(video.get("path"))
                    if relative and relative not in mapped:
                        mapped[relative] = {**data, **video, "media_type": "video"}
            except (OSError, ValueError, AttributeError):
                continue
        self._metadata_cache = (signature, mapped)
        return mapped

    def _active_records(self, keyword: str = "", media_type: str = "all", project_id: str = "all", starred_only: bool = False,
                        *, tags: list[str] | None = None, tag_mode: str = "any", models: list[str] | None = None,
                        created_after: float = 0.0, created_before: float = 0.0) -> list[dict[str, Any]]:
        keyword = clean(keyword)[:200].casefold()
        media_filter = clean(media_type).lower() or "all"
        project_filter = clean(project_id) or "all"
        tag_ids = self.tags.filter_ids(tags or [], tag_mode) if tags else None
        model_filter = {clean(item).casefold() for item in (models or []) if clean(item)}
        self.output_dir.mkdir(parents=True, exist_ok=True)
        state = self._load_projects_state()
        dir_to_proj = {f["dir_name"]: f["id"] for f in state["folders"]}
        starred_set = set(state["starred"])
        metadata = self._metadata()
        records = []
        for path in self.output_dir.rglob("*"):
            suffix = path.suffix.lower()
            if not path.is_file() or suffix not in MEDIA_EXTENSIONS or self.private_dir in path.parents:
                continue
            item_kind = "video" if suffix in VIDEO_EXTENSIONS else "image"
            if media_filter in {"image", "video"} and item_kind != media_filter:
                continue
            try:
                stat = path.stat()
                relative = path.relative_to(self.output_dir).as_posix()
            except OSError:
                continue
            parts = relative.split("/")
            item_proj = dir_to_proj.get(parts[0], "default") if len(parts) > 1 else "default"
            media_id = self.image_id(path)
            if tag_ids is not None and media_id not in tag_ids:
                continue
            if created_after and stat.st_mtime < created_after:
                continue
            if created_before and stat.st_mtime > created_before:
                continue
            is_starred = (relative in starred_set) or (media_id in starred_set)
            if starred_only and not is_starred:
                continue
            if project_filter != "all" and item_proj != project_filter:
                continue
            detail = metadata.get(relative, {})
            if model_filter and clean(detail.get("model")).casefold() not in model_filter:
                continue
            asset_tags = self.tags.get(media_id)
            haystack = " ".join(
                (path.name, clean(detail.get("prompt")), clean(detail.get("model")), " ".join(asset_tags))
            ).casefold()
            if keyword and keyword not in haystack:
                continue
            records.append({
                "id": media_id,
                "media_type": item_kind,
                "project_id": item_proj,
                "starred": is_starred,
                "tags": asset_tags,
                "name": path.name,
                "relative_path": relative,
                "bytes": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                "url": f"/api/gallery/image?id={media_id}",
                "remote_url": clean(detail.get("remote_url")),
                "prompt": clean_multiline(detail.get("prompt")),
                "model": clean(detail.get("model")),
                "protocol": clean(detail.get("protocol")),
                "mode": clean(detail.get("mode")),
                "size": clean(detail.get("size") or detail.get("resolution")),
                "resolution": clean(detail.get("resolution")),
                "aspect_ratio": clean(detail.get("aspect_ratio")),
                "seconds": detail.get("seconds"),
                "connection_id": clean(detail.get("connection_id")),
                "connection_name": clean(detail.get("connection_name")),
                "width": detail.get("width"),
                "height": detail.get("height"),
                "duration_seconds": detail.get("duration_seconds"),
                "job_id": clean(detail.get("job_id")),
                "submitted_aspect_ratio": clean(detail.get("submitted_aspect_ratio") or detail.get("aspect_ratio")),
                "submitted_image_size": clean(detail.get("submitted_image_size") or detail.get("image_size")),
                "references": self.hydrate_references(detail.get("reference_files")),
                "reference_images": detail.get("reference_images") or [],
                "provider_options": detail.get("provider_options") or {},
                "_path": path,
                "_sort_time": stat.st_mtime,
            })
        return records

    def recent_assets(self, media_type: str = "all", limit: int = 8) -> list[dict[str, Any]]:
        with self.lock:
            records = self._active_records("", media_type)
            self._sort_records(records, "created_desc")
            return [self._public(r) for r in records[:max(1, min(30, limit))]]

    def save_uploaded_image(self, data_url: str, filename: str = "", project_id: str = "") -> dict[str, Any]:
        raw = str(data_url or "").strip()
        if "," not in raw:
            raise ValueError("invalid image data URL")
        header, encoded = raw.split(",", 1)
        matched = re.fullmatch(r"data:(image/(?:png|jpeg|webp));base64", header, re.IGNORECASE)
        if not matched:
            raise ValueError("uploaded image must be PNG, JPEG, or WebP")
        expected_mime = matched.group(1).lower()
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("corrupted base64 image payload") from exc
        if not content or len(content) > MAX_INPUT_BYTES:
            raise ValueError("uploaded image must be non-empty and not exceed 30 MiB")
        actual_mime = image_mime(content)
        if actual_mime != expected_mime:
            raise ValueError("uploaded image content does not match MIME header")
        ext = ".png" if actual_mime == "image/png" else ".webp" if actual_mime == "image/webp" else ".jpg"
        raw_stem = Path(clean(filename) or "reference").stem
        safe_stem = re.sub(r"[^A-Za-z0-9._\u4e00-\u9fff-]+", "-", raw_stem).strip("-")[:48] or "reference"
        eff_proj = clean(project_id) or self.active_project_id() or "default"
        upload_dir = self.project_output_dir(eff_proj) if eff_proj != "default" else (self.output_dir / "uploads")
        upload_dir.mkdir(parents=True, exist_ok=True)
        target = upload_dir / f"{safe_stem}-{secrets.token_hex(4)}{ext}"
        target.write_bytes(content)
        relative_path = target.relative_to(self.output_dir).as_posix()
        self.object_store.put_file(self.storage_user_id, relative_path, target, actual_mime)
        stat = target.stat()
        media_id = self.image_id(target)
        return {
            "id": media_id,
            "media_type": "image",
            "project_id": eff_proj,
            "starred": False,
            "name": target.name,
            "relative_path": relative_path,
            "bytes": stat.st_size,
            "created_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            "url": f"/api/gallery/image?id={media_id}",
        }

    @staticmethod
    def _relative_from_image_id(asset_id: str) -> str:
        raw = str(asset_id or "").strip()
        if not raw or len(raw) > 4096:
            raise ValueError("invalid media id")
        try:
            relative = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
        except (ValueError, UnicodeError) as exc:
            raise ValueError("invalid media id") from exc
        pure = PurePosixPath(relative)
        if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
            raise ValueError("invalid media path")
        return pure.as_posix()

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        with self.lock:
            try:
                target = self.resolve_image(asset_id)
                relative = target.relative_to(self.output_dir).as_posix()
                detail = self._metadata().get(relative, {})
                return {
                    "id": asset_id,
                    "media_type": "video" if target.suffix.lower() in VIDEO_EXTENSIONS else "image",
                    "path": target,
                    "relative_path": relative,
                    "remote_url": clean(detail.get("remote_url")),
                    "prompt": clean_multiline(detail.get("prompt")),
                    "model": clean(detail.get("model")),
                }
            except (OSError, ValueError):
                return None

    def storage_stats(self) -> dict[str, int]:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        image_count = 0
        video_count = 0
        total_bytes = 0
        for path in self.output_dir.rglob("*"):
            suffix = path.suffix.lower()
            if not path.is_file() or suffix not in MEDIA_EXTENSIONS or self.private_dir in path.parents:
                continue
            try:
                total_bytes += path.stat().st_size
                if suffix in VIDEO_EXTENSIONS:
                    video_count += 1
                else:
                    image_count += 1
            except OSError:
                continue
        return {
            "image_count": image_count + video_count,
            "photo_count": image_count,
            "video_count": video_count,
            "total_bytes": total_bytes,
        }

    @staticmethod
    def _sort_records(records: list[dict[str, Any]], sort: str) -> None:
        if sort.startswith("name_"):
            key = lambda item: (item["name"].casefold(), item["id"])
        elif sort.startswith("size_"):
            key = lambda item: (item["bytes"], item["name"].casefold())
        else:
            key = lambda item: (item["_sort_time"], item["name"].casefold())
        records.sort(key=key, reverse=sort.endswith("_desc"))

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in record.items() if not key.startswith("_")}

    def page(
        self,
        offset: int,
        limit: int,
        keyword: str = "",
        sort: str = "created_desc",
        media_type: str = "all",
        project_id: str = "all",
        starred_only: bool = False,
        *,
        tags: list[str] | None = None,
        tag_mode: str = "any",
        models: list[str] | None = None,
        created_after: float = 0.0,
        created_before: float = 0.0,
    ) -> dict[str, Any]:
        if offset < 0 or not 1 <= limit <= 80:
            raise ValueError("offset must be non-negative and limit must be 1-80")
        sort = clean(sort) or "created_desc"
        if sort not in self.SORTS:
            raise ValueError("invalid gallery sort")
        filters = {
            "keyword": keyword,
            "media_type": media_type,
            "project_id": project_id,
            "tags": list(tags or []),
            "tag_mode": tag_mode,
            "models": list(models or []),
            "starred_only": bool(starred_only),
            "created_after": float(created_after or 0),
            "created_before": float(created_before or 0),
        }
        with self.lock:
            records = self._active_records(
                keyword, media_type, project_id, starred_only,
                tags=filters["tags"], tag_mode=tag_mode, models=filters["models"],
                created_after=filters["created_after"], created_before=filters["created_before"],
            )
            scanned = self._record_scope_count(media_type, project_id)
            self._sort_records(records, sort)
            total = len(records)
            if total and offset >= total:
                offset = ((total - 1) // limit) * limit
            items = [self._public(item) for item in records[offset:offset + limit]]
            page = offset // limit + 1
            page_count = max(1, (total + limit - 1) // limit)
            return {
                "items": items,
                "total": total,
                "offset": offset,
                "limit": limit,
                "page": page,
                "page_count": page_count,
                "has_previous": page > 1,
                "has_more": offset + len(items) < total,
                "sort": sort,
                "media_type": media_type,
                "filters": filters,
                "explain": media_tags.describe_filters(filters, matched=total, scanned=scanned),
            }

    def _record_scope_count(self, media_type: str = "all", project_id: str = "all") -> int:
        """Cheap count of files in scope (no manifest parsing) for "匹配 / 扫描" 解释。"""
        media_filter = clean(media_type).lower() or "all"
        project_filter = clean(project_id) or "all"
        state = self._load_projects_state()
        dir_to_proj = {f["dir_name"]: f["id"] for f in state["folders"]}
        count = 0
        try:
            paths = list(self.output_dir.rglob("*"))
        except OSError:
            return 0
        for path in paths:
            suffix = path.suffix.lower()
            if suffix not in MEDIA_EXTENSIONS or self.private_dir in path.parents:
                continue
            if media_filter == "image" and suffix in VIDEO_EXTENSIONS:
                continue
            if media_filter == "video" and suffix not in VIDEO_EXTENSIONS:
                continue
            if project_filter != "all":
                try:
                    relative = path.relative_to(self.output_dir).as_posix()
                except OSError:
                    continue
                parts = relative.split("/")
                item_proj = dir_to_proj.get(parts[0], "default") if len(parts) > 1 else "default"
                if item_proj != project_filter:
                    continue
            count += 1
        return count

    def facets(self, media_type: str = "all", project_id: str = "all") -> dict[str, Any]:
        """Filter option inventory so the UI never offers a filter with zero results."""
        with self.lock:
            records = self._active_records("", media_type, project_id, False)
            model_counts: dict[str, int] = {}
            project_counts: dict[str, int] = {}
            image_count = 0
            video_count = 0
            starred_count = 0
            tagged_assets = 0
            for record in records:
                model = clean(record.get("model")) or "未记录模型"
                model_counts[model] = model_counts.get(model, 0) + 1
                project = clean(record.get("project_id")) or "default"
                project_counts[project] = project_counts.get(project, 0) + 1
                if record.get("media_type") == "video":
                    video_count += 1
                else:
                    image_count += 1
                if record.get("starred"):
                    starred_count += 1
                if record.get("tags"):
                    tagged_assets += 1
            return {
                "total": len(records),
                "image_count": image_count,
                "video_count": video_count,
                "starred_count": starred_count,
                "tagged_count": tagged_assets,
                "tag_total": self.tags.tagged_count(),
                "tags": self.tags.all_tags(),
                "models": [
                    {"name": name, "count": count}
                    for name, count in sorted(model_counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))
                ],
                "projects": [
                    {"id": pid, "count": count}
                    for pid, count in sorted(project_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                ],
            }

    def similar(self, asset_id: str, limit: int = 12) -> dict[str, Any]:
        """Metadata-only candidate finder (prompt / model / tags), not visual similarity."""
        target_id = media_tags.safe_asset_id(asset_id)
        with self.lock:
            records = self._active_records()
        target = next((record for record in records if record["id"] == target_id), None)
        if target is None:
            raise ValueError("作品不存在或已被清理")
        target_tags = {str(tag).casefold() for tag in (target.get("tags") or [])}
        scored: list[dict[str, Any]] = []
        for record in records:
            if record["id"] == target_id:
                continue
            candidate_tags = {str(tag).casefold() for tag in (record.get("tags") or [])}
            score, reasons = media_tags.similarity_score(target, record, target_tags, candidate_tags)
            if score <= 1 or not reasons:
                continue
            entry = self._public(record)
            entry["score"] = score
            entry["reasons"] = reasons
            scored.append(entry)
        scored.sort(key=lambda item: (-int(item["score"]), str(item.get("created_at") or "")))
        capped = max(1, min(24, int(limit or 12)))
        return {
            "target": self._public(target),
            "items": scored[:capped],
            "total": len(scored),
            "basis": "基于提示词、模型与标签等已有元数据的候选，不代表视觉相似",
        }

    def _selection(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        scope = clean(payload.get("scope")) or "ids"
        if scope not in {"ids", "query"}:
            raise ValueError("invalid gallery selection scope")
        media_type = clean(payload.get("media_type")) or "all"
        records = self._active_records(clean(payload.get("keyword")) if scope == "query" else "", media_type if scope == "query" else "all")
        by_id = {item["id"]: item for item in records}
        raw_excluded = payload.get("exclude_ids", [])
        raw_ids = payload.get("ids", [])
        if not isinstance(raw_excluded, list) or not isinstance(raw_ids, list):
            raise ValueError("gallery ids must be arrays")
        excluded = {clean(value) for value in raw_excluded if clean(value)}
        if scope == "query":
            selected = [item for item in records if item["id"] not in excluded]
        else:
            ids = [clean(value) for value in raw_ids if clean(value)]
            selected = [by_id[image_id] for image_id in dict.fromkeys(ids) if image_id in by_id]
        if not selected:
            raise ValueError("no gallery items selected")
        if len(selected) > MAX_GALLERY_BATCH:
            raise ValueError(f"gallery action is limited to {MAX_GALLERY_BATCH} items")
        return selected

    def action(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = clean(payload.get("action"))
        with self.lock:
            if action == "star":
                records = self._selection(payload)
                state = self._load_projects_state()
                starred_set = set(state["starred"])
                next_star = (not records[0].get("starred")) if payload.get("starred") is None else bool(payload.get("starred"))
                for rec in records:
                    rel = rec["relative_path"]
                    mid = rec["id"]
                    if next_star:
                        starred_set.add(rel)
                    else:
                        starred_set.discard(rel)
                        starred_set.discard(mid)
                state["starred"] = sorted(starred_set)
                self._save_projects_state(state)
                return {"action": "star", "affected": len(records), "starred": next_star}
            if action == "move_project":
                target_proj = clean(payload.get("project_id")) or "default"
                dest_dir = self.project_output_dir(target_proj)
                records = self._selection(payload)
                affected = 0
                moved_ids: dict[str, str] = {}
                for rec in records:
                    src_path: Path = rec["_path"]
                    dest_path = dest_dir / src_path.name
                    if dest_path.resolve() == src_path.resolve():
                        continue
                    if dest_path.exists():
                        dest_path = dest_dir / f"{src_path.stem}-{secrets.token_hex(2)}{src_path.suffix}"
                    try:
                        old_rel = src_path.relative_to(self.output_dir).as_posix()
                        new_rel = dest_path.relative_to(self.output_dir).as_posix()
                        self.object_store.move(self.storage_user_id, old_rel, new_rel)
                        src_path.rename(dest_path)
                        affected += 1
                        moved_ids[str(rec["id"])] = self.image_id(dest_path)
                    except OSError:
                        pass
                if moved_ids:
                    # 阶段 3：作品移动会改变 asset_id，标签必须跟着迁移而不是丢失
                    self.tags.migrate_ids(moved_ids)
                return {"action": "move_project", "affected": affected, "project_id": target_proj}
            if action != "delete":
                raise ValueError("invalid gallery action")
            records = self._selection(payload)
            affected = 0
            failures = []
            for record in records:
                try:
                    rel = record["_path"].relative_to(self.output_dir).as_posix()
                    self.object_store.delete(self.storage_user_id, rel)
                    record["_path"].unlink(missing_ok=True)
                    affected += 1
                except OSError as exc:
                    failures.append({"id": record["id"], "error": str(exc)[:200]})
            if action == "delete":
                failed_ids = {str(item.get("id")) for item in failures}
                deleted_ids = [str(record["id"]) for record in records if str(record["id"]) not in failed_ids]
                if deleted_ids and hasattr(self, "tags"):
                    # 阶段 3：作品删除后同步清理标签，避免标签指向不存在的作品
                    self.tags.drop(deleted_ids)
            return {"action": action, "affected": affected, "failed": len(failures), "failures": failures}

    def archive(self, payload: dict[str, Any]) -> tuple[Path, int]:
        with self.lock:
            records = self._selection(payload)
            self.private_dir.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(
                prefix="gallery-archive-",
                suffix=".zip",
                dir=self.private_dir,
                delete=False,
            )
            archive_path = Path(handle.name)
            handle.close()
            names: set[str] = set()
            try:
                with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    for record in records:
                        candidate = PurePosixPath(record["relative_path"] or record["name"]).as_posix().lstrip("/")
                        if not candidate or ".." in PurePosixPath(candidate).parts:
                            candidate = record["name"]
                        arcname = candidate
                        sequence = 2
                        while arcname.casefold() in names:
                            path = PurePosixPath(candidate)
                            arcname = (path.parent / f"{path.stem}-{sequence}{path.suffix}").as_posix()
                            sequence += 1
                        names.add(arcname.casefold())
                        archive.write(record["_path"], arcname)
                return archive_path, len(records)
            except Exception:
                archive_path.unlink(missing_ok=True)
                raise

    def _decorate_media_list(
        self, raw_items: object, *, upload: bool = True, upload_batch: str = "",
    ) -> list[dict[str, Any]]:
        decorated_items: list[dict[str, Any]] = []
        if not isinstance(raw_items, list):
            return decorated_items
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                continue
            item = dict(raw_item)
            try:
                path = Path(str(item.get("output"))).resolve()
                path.relative_to(self.output_dir)
                media_id = self.image_id(path)
            except (OSError, ValueError):
                decorated_items.append(item)
                continue
            if upload and (not upload_batch or item.get("batch_id") == upload_batch):
                rel = path.relative_to(self.output_dir).as_posix()
                mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                self.object_store.put_file(self.storage_user_id, rel, path, mime)
            item.update(id=media_id, url=f"/api/gallery/image?id={media_id}")
            decorated_items.append(item)
        return decorated_items

    def record_job(self, job: dict[str, Any], payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        decorated = dict(result)
        refs = self.hydrate_references(job.get("reference_files") or payload.get("reference_files"))
        # A continuation includes already persisted images from earlier batches.
        batch_id = clean((result.get("current_batch") or {}).get("id"))
        imgs = self._decorate_media_list(result.get("images", []), upload_batch=batch_id)
        if refs:
            for it in imgs:
                it.setdefault("references", refs)
                it.setdefault("reference_count", len(refs))
        decorated["images"] = imgs
        decorated["videos"] = self._decorate_media_list(result.get("videos", []))
        with self.lock:
            record_generation_manifest(self.output_dir, job, payload, result)
        return decorated

    def _restore_manifest_media(self, raw_items: object, allowed_extensions: set[str]) -> list[dict[str, Any]]:
        restored: list[dict[str, Any]] = []
        if not isinstance(raw_items, list):
            return restored
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                continue
            entry = dict(raw_item)
            relative = clean(entry.pop("path", ""))
            try:
                path = (self.output_dir / Path(*PurePosixPath(relative).parts)).resolve()
                if (
                    self.output_dir not in path.parents
                    or self.private_dir in path.parents
                    or path.suffix.lower() not in allowed_extensions
                    or not path.is_file()
                ):
                    raise ValueError("media not found")
                media_id = self.image_id(path)
                entry.update(output=str(path), id=media_id, url=f"/api/gallery/image?id={media_id}")
            except (OSError, ValueError):
                entry["output"] = str(self.output_dir / Path(*PurePosixPath(relative).parts)) if relative else ""
            restored.append(entry)
        return restored

    def _job_from_manifest(self, data: dict[str, Any]) -> dict[str, Any] | None:
        job_id = clean(data.get("job_id"))
        if not job_id:
            return None
        media_type = clean(data.get("media_type")) or ("video" if data.get("videos") else "image")
        images = self._restore_manifest_media(data.get("images", []), IMAGE_EXTENSIONS)
        videos = self._restore_manifest_media(data.get("videos", []), VIDEO_EXTENSIONS)
        refs = self.hydrate_references(data.get("reference_files"))
        if refs:
            for it in images:
                it.setdefault("references", refs)
                it.setdefault("reference_count", len(refs))
        duration = data.get("duration_seconds")
        if duration is None:
            try:
                started = datetime.fromisoformat(str(data.get("started_at") or data.get("created_at")))
                completed = datetime.fromisoformat(str(data.get("completed_at")))
                duration = round(max(0.0, (completed - started).total_seconds()), 3)
            except (TypeError, ValueError):
                duration = 0
        default_count = len(videos) if media_type == "video" else len(images)
        result = {
            "media_type": media_type,
            "protocol": clean(data.get("protocol")),
            "mode": clean(data.get("mode")),
            "model": clean(data.get("model")),
            "remote_task_id": clean(data.get("remote_task_id")),
            "requested": int(data.get("requested", data.get("count", max(1, default_count))) or 1),
            "succeeded": int(data.get("succeeded", default_count) or 0),
            "failed": int(data.get("failed", 0) or 0),
            "duration_seconds": duration,
            "images": images,
            "videos": videos,
            "failures": data.get("failures", []),
            "batches": data.get("batches", []),
            "current_batch": data.get("current_batch"),
            **({k: data[k] for k in ("remote_status", "usage", "warning") if k in data}),
        }
        return {
            "id": job_id,
            "media_type": media_type,
            "name": clean(data.get("name")) or f"历史任务 {job_id[:6]}",
            "status": clean(data.get("status")) or "completed",
            "created_at": data.get("created_at", ""),
            "updated_at": data.get("updated_at") or data.get("completed_at") or data.get("created_at", ""),
            "started_at": data.get("started_at", ""),
            "completed_at": data.get("completed_at", ""),
            "prompt": clean_multiline(data.get("prompt")),
            "model": clean(data.get("model")),
            "connection_id": clean(data.get("connection_id")),
            "connection_name": clean(data.get("connection_name")),
            "protocol": clean(data.get("protocol")),
            "size": clean(data.get("size")),
            "aspect_ratio": clean(data.get("aspect_ratio")),
            "image_size": clean(data.get("image_size")).upper(),
            "submitted_aspect_ratio": clean(data.get("submitted_aspect_ratio") or data.get("aspect_ratio")),
            "submitted_image_size": clean(data.get("submitted_image_size") or data.get("image_size")).upper(),
            "reference_files": [clean(x) for x in (data.get("reference_files") or []) if clean(x)],
            "references": refs,
            "reference_images": data.get("reference_images") or [],
            "provider_options": data.get("provider_options") or {},
            "reference_count": len(data.get("reference_images") or refs),
            **({k: data[k] for k in (*happywan.PARAMS, "usage", "remote_status", "project_id") if k in data} if data.get("model") == "happywan" else {}),
            **({k: data[k] for k in (*sdj_video.PARAMS, "usage", "remote_status", "project_id", "video_url", "jm_video_url", "last_frame_url", "draft", "upgrade_expires_at") if k in data} if sdj_video.is_json_model(data.get("model")) else {}),
            **({k: data[k] for k in (*h3_video.PARAMS, "usage", "remote_status", "warning", "project_id") if k in data} if h3_video.is_h3_model(data.get("model")) else {}),
            "resolution": clean(data.get("resolution")),
            "seconds": int(data.get("seconds") or 0),
            "remote_task_id": clean(data.get("remote_task_id")),
            "count": int(data.get("count", max(1, default_count)) or 1),
            "concurrency": int(data.get("concurrency", 1) or 1),
            "progress": [str(line) for line in data.get("progress", [])][-80:],
            "result": result,
            "error": clean_multiline(data.get("error"))[:1000],
        }

    def historical_jobs(self) -> list[dict[str, Any]]:
        if not self.metadata_dir.is_dir():
            return []
        # 任务列表/任务中心每次轮询都会走这里；按目录指纹缓存，避免每 4 秒重解析全部清单。
        signature = self._manifest_signature()
        cached = getattr(self, "_historical_cache", None)
        if cached is not None and cached[0] == signature:
            return [dict(job) for job in cached[1]]
        jobs = []
        with self.lock:
            manifests = list(self.metadata_dir.glob("*.json"))
            manifests.sort(key=lambda path: path.stat().st_mtime, reverse=True)
            for manifest in manifests:
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    if data.get("history_hidden") is True:
                        continue
                    job = self._job_from_manifest(data)
                    if job:
                        jobs.append(job)
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
        self._historical_cache = (signature, jobs)
        return [dict(job) for job in jobs]

    def historical_job(self, job_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
            return None
        target = self.metadata_dir / f"{job_id}.json"
        try:
            with self.lock:
                data = json.loads(target.read_text(encoding="utf-8"))
            if data.get("history_hidden") is True:
                return None
            return self._job_from_manifest(data)
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def hide_job_history(self, job_id: str) -> bool:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
            raise ValueError("invalid job id")
        target = self.metadata_dir / f"{job_id}.json"
        with self.lock:
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return False
            if not isinstance(data, dict):
                raise ValueError("invalid job manifest")
            if data.get("history_hidden") is True:
                return True
            data["history_hidden"] = True
            temporary = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        return True


class ManagedGallery(Gallery):
    """Per-user Gallery synchronized with AuthDB media_assets index and retention policy."""

    def __init__(self, db: AuthDB, user_id: str, output_dir: Path) -> None:
        super().__init__(output_dir)
        self.db = db
        self.user_id = user_id
        self.storage_user_id = user_id
        self.db.reindex_user_outputs(user_id)

    def save_uploaded_image(self, data_url: str, filename: str = "", project_id: str = "") -> dict[str, Any]:
        self.db.check_user_quota(self.user_id)
        item = super().save_uploaded_image(data_url, filename, project_id)
        self.db.record_media_asset(
            user_id=self.user_id,
            asset_id=item["id"],
            project_id=item["project_id"],
            media_type="image",
            rel_path=item["relative_path"],
            name=item["name"],
            size_bytes=item["bytes"],
            starred=False,
        )
        user = self.db.get_user_by_id(self.user_id) or {"role": "user"}
        ret = self.db.asset_retention_info(
            user,
            {"media_type": "image", "created_ts": time.time(), "keep_forever": user.get("role") == "admin", "starred": False},
        )
        item.update(keep_forever=ret["keep_forever"], expires_at=ret["expires_at"], retention_days=ret["retention_days"])
        return item

    def record_job(self, job: dict[str, Any], payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        self.storage_user_id = self.user_id
        decorated = super().record_job(job, payload, result)
        proj = clean(job.get("project_id")) or "default"
        job_id = clean(job.get("id"))
        model = clean(job.get("model"))
        prompt = clean_multiline(job.get("prompt"))
        for mtype, key in (("image", "images"), ("video", "videos")):
            for entry in decorated.get(key) or []:
                if not isinstance(entry, dict) or not entry.get("id") or not entry.get("output"):
                    continue
                try:
                    p = Path(str(entry["output"])).resolve()
                    rel = p.relative_to(self.output_dir).as_posix()
                    size = int(entry.get("bytes") or (p.stat().st_size if p.is_file() else 0))
                except (OSError, ValueError):
                    continue
                self.db.record_media_asset(
                    user_id=self.user_id,
                    asset_id=str(entry["id"]),
                    project_id=proj,
                    media_type=mtype,
                    rel_path=rel,
                    name=p.name,
                    size_bytes=size,
                    job_id=job_id,
                    model=model,
                    prompt=prompt,
                )
        return decorated

    def page(
        self,
        offset: int,
        limit: int,
        keyword: str = "",
        sort: str = "created_desc",
        media_type: str = "all",
        project_id: str = "all",
        starred_only: bool = False,
        **filter_kwargs: Any,
    ) -> dict[str, Any]:
        res = super().page(offset, limit, keyword, sort, media_type, project_id, starred_only, **filter_kwargs)
        user = self.db.get_user_by_id(self.user_id) or {"role": "user"}
        settings = self.db.get_system_settings()
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                "SELECT id, media_type, starred, keep_forever, created_ts FROM media_assets WHERE user_id=?",
                (self.user_id,),
            ).fetchall()
        row_map = {r["id"]: dict(r) for r in rows}
        for item in res.get("items") or []:
            row = row_map.get(item["id"])
            if not row:
                ret = self.db.asset_retention_info(
                    user,
                    {"media_type": item.get("media_type", "image"), "starred": bool(item.get("starred")), "keep_forever": user.get("role") == "admin", "created_ts": time.time()},
                    settings,
                )
            else:
                ret = self.db.asset_retention_info(user, row, settings)
            item["keep_forever"] = ret["keep_forever"]
            item["expires_at"] = ret["expires_at"]
            item["retention_days"] = ret["retention_days"]
        return res

    def action(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = clean(payload.get("action"))
        if action == "move_project":
            target_proj = clean(payload.get("project_id")) or "default"
            with self.lock:
                dest_dir = self.project_output_dir(target_proj)
                records = self._selection(payload)
                affected = 0
                moved_ids: dict[str, str] = {}
                for rec in records:
                    src_path: Path = rec["_path"]
                    dest_path = dest_dir / src_path.name
                    if dest_path.resolve() == src_path.resolve():
                        continue
                    if dest_path.exists():
                        dest_path = dest_dir / f"{src_path.stem}-{secrets.token_hex(2)}{src_path.suffix}"
                    try:
                        src_path.rename(dest_path)
                        new_id = self.image_id(dest_path)
                        new_rel = dest_path.relative_to(self.output_dir).as_posix()
                        self.db.sync_asset_moved(self.user_id, rec["id"], new_id, new_rel, target_proj)
                        moved_ids[str(rec["id"])] = new_id
                        affected += 1
                    except OSError:
                        pass
                if moved_ids and hasattr(self, "tags"):
                    self.tags.migrate_ids(moved_ids)
                return {"action": "move_project", "affected": affected, "project_id": target_proj}

        with self.lock:
            records = self._selection(payload)
            ids = [r["id"] for r in records]
        res = super().action(payload)
        if action == "star":
            self.db.sync_asset_starred(self.user_id, ids, bool(res.get("starred")))
        elif action == "delete":
            failed_ids = {f.get("id") for f in (res.get("failures") or [])}
            self.db.delete_user_media_rows(self.user_id, [i for i in ids if i not in failed_ids])
        return res


def derive_smart_job_title(prompt: object, custom_filename: object = "", media_type: str = "image") -> str:
    raw_name = clean(custom_filename)
    generic_names = {"generated", "video", "image", "output", "agent-image", "agent-video", "创作任务", "视频任务", "未命名任务"}
    is_auto_slug = bool(re.match(r"^(generated|video|image|output|agent-image|agent-video)(?:[-_][A-Za-z0-9_-]+)+$", raw_name, re.IGNORECASE))
    if raw_name and raw_name.lower() not in generic_names and not is_auto_slug and not re.match(r"^(创作任务|视频任务|历史任务)\s+[A-Za-z0-9_-]+$", raw_name):
        return raw_name[:48]
    txt = str(prompt or "").strip()
    txt = re.sub(r"(<Picture\s*\d+>|@图\d+|\*\*|`)", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"^(请帮我|帮我|请|麻烦)?(生成|画|制作|创作|渲染|做)(一张|一幅|一个|一段|一组|只|个)?", "", txt).strip()
    first_clause = re.split(r"[\r\n，,。！？!?;；:：—|]+", txt)[0].strip()
    first_clause = re.sub(r"\s+", " ", first_clause)
    if first_clause:
        return (first_clause[:18] + "…") if len(first_clause) > 19 else first_clause
    return "首帧生视频" if media_type == "video" else "参考图创作"


class Jobs:
    def __init__(self, gallery: Gallery, settings: Settings, ephemeral_refs: EphemeralRefStore | None = None) -> None:
        self.gallery = gallery
        self.output_dir = gallery.output_dir
        self.settings = settings
        self.ephemeral_refs = ephemeral_refs or EphemeralRefStore()
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.state_path = self.gallery.private_dir / "job-state.json"
        self.retry_dir = self.gallery.private_dir / "job-payloads"
        # 阶段 1「可靠的任务中心」运行时组件
        self.gate = job_center.ConcurrencyGate()
        self.processes = job_center.ProcessRegistry()
        self.retry_policy = job_center.RetryPolicy()
        self._cancel_events: dict[str, threading.Event] = {}
        self._load_job_state()

    # -- task-center configuration ----------------------------------------------------
    def apply_runtime_limits(self, values: dict[str, Any] | None = None) -> dict[str, int]:
        """Apply per-model / per-connection / global concurrency caps.

        ``values`` comes from ``system_settings`` for managed deployments; missing or
        invalid entries fall back to the module defaults so a bad admin edit cannot
        wedge the queue.
        """
        payload = values or {}
        return self.gate.set_limits(
            max_total=payload.get("max_total", payload.get("max_job_concurrency")),
            max_per_model=payload.get("max_per_model", payload.get("max_model_concurrency")),
            max_per_connection=payload.get(
                "max_per_connection", payload.get("max_connection_concurrency")
            ),
        )

    def task_center_snapshot(self) -> dict[str, Any]:
        with self.lock:
            counts = {status: 0 for status in job_center.ALL_STATUSES}
            for job in self.jobs.values():
                counts[job_center.normalize_status(job.get("status")) or job_center.QUEUED] += 1
        return {
            "statuses": [
                {
                    "id": status,
                    "label": job_center.STATUS_LABELS[status],
                    "hint": job_center.STATUS_HINTS[status],
                    "active": status in job_center.ACTIVE_STATUSES,
                }
                for status in job_center.ALL_STATUSES
            ],
            "counts": counts,
            "concurrency": self.gate.snapshot(),
            "retry_policy": self.retry_policy.to_dict(),
            "processes": self.processes.snapshot(),
            "error_kinds": [
                {"id": kind, "label": label, "retryable": kind in job_center.RETRYABLE_ERROR_KINDS}
                for kind, label in job_center.ERROR_LABELS.items()
            ],
        }

    def _load_job_state(self) -> None:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        records = raw.get("jobs") if isinstance(raw, dict) else None
        if not isinstance(records, list):
            return
        for job in records[-200:]:
            if not isinstance(job, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", clean(job.get("id"))):
                continue
            historical = self.gallery.historical_job(job["id"]) or {}
            restored = {**historical, **job}
            if job_center.is_active(restored.get("status")):
                # 重启恢复：无法确认上游状态时标为「已中断」，绝不擅自重投。
                restored.update(
                    status=job_center.INTERRUPTED,
                    updated_at=now_iso(),
                    error="服务重启时任务中断；上游任务可能仍在生成，可用任务编号续取",
                    error_kind=job_center.ERROR_UNKNOWN,
                    retryable=False,
                    cancel_requested=False,
                    interrupted_at=now_iso(),
                )
            else:
                if clean(restored.get("status")):
                    restored["status"] = job_center.normalize_status(restored.get("status"))
                restored.setdefault("cancel_requested", False)
            self.jobs[restored["id"]] = restored

    def _persist_job_state(self) -> None:
        fields = (
            "id", "media_type", "name", "created_at", "started_at", "updated_at",
            "completed_at", "status", "prompt", "model", "connection_id",
            "connection_name", "protocol", "project_id", "aspect_ratio",
            "resolution", "seconds", "task_mode", "remote_task_id",
            "remote_status", "error", "count", "concurrency", "save_failed",
            # 任务中心字段
            "attempts", "max_attempts", "error_kind", "retryable", "resumable",
            "cancel_requested", "request_id", "queue_reason", "interrupted_at",
            "workflow_id", "workflow_step",
        )
        jobs = []
        for job in self.jobs.values():
            record = {key: job[key] for key in fields if key in job and isinstance(job[key], (str, int, float, bool, type(None)))}
            if record.get("id"):
                jobs.append(record)
        jobs = jobs[-200:]
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_name(self.state_path.name + ".tmp")
        temporary.write_text(json.dumps({"version": 2, "jobs": jobs}, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self.state_path)

    def has_active_jobs(self) -> bool:
        with self.lock:
            return any(job_center.is_active(job.get("status")) for job in self.jobs.values())

    # -- 取消 / 排队 / 退避（阶段 1 任务中心）----------------------------------------
    def _cancel_event(self, job_id: str) -> threading.Event:
        with self.lock:
            event = self._cancel_events.get(job_id)
            if event is None:
                event = threading.Event()
                self._cancel_events[job_id] = event
            return event

    def _cancel_requested(self, job_id: str) -> bool:
        with self.lock:
            event = self._cancel_events.get(job_id)
            job = self.jobs.get(job_id) or {}
        if event is not None and event.is_set():
            return True
        return bool(job.get("cancel_requested"))

    def _clear_cancel(self, job_id: str) -> None:
        with self.lock:
            self._cancel_events.pop(job_id, None)

    def _set_job_fields(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            job.update(fields)
            self._persist_job_state()
            return job

    def _mark_cancelled(self, job_id: str, note: str) -> None:
        finished_at = now_iso()
        self._set_job_fields(
            job_id,
            status=job_center.CANCELLED,
            updated_at=finished_at,
            completed_at=finished_at,
            error=note[:1000],
            error_kind=job_center.ERROR_CANCELLED,
            retryable=False,
            resumable=bool((self.jobs.get(job_id) or {}).get("remote_task_id")),
            queue_reason="",
            cancel_requested=True,
        )

    def _enter_slot(self, job_id: str, job: dict[str, Any]) -> Any:
        """Block until a concurrency slot is free; record why we are waiting."""
        model = clean(job.get("model"))
        connection_id = clean(job.get("connection_id"))
        limits = self.gate.limits()
        snapshot = self.gate.snapshot()
        blocked = ""
        if snapshot["in_flight"] >= limits["max_total"]:
            blocked = f"全局并发已达上限（{limits['max_total']}）"
        elif model and snapshot["by_model"].get(model, 0) >= limits["max_per_model"]:
            blocked = f"模型 {model} 并发已达上限（{limits['max_per_model']}）"
        elif connection_id and snapshot["by_connection"].get(connection_id, 0) >= limits["max_per_connection"]:
            blocked = f"当前连接的并发已达上限（{limits['max_per_connection']}）"
        if blocked:
            self._set_job_fields(job_id, queue_reason=blocked, updated_at=now_iso())
        release = self.gate.acquire(model, connection_id, timeout=job_center.DEFAULT_ACQUIRE_TIMEOUT)
        self._set_job_fields(job_id, queue_reason="")
        return release

    def _interruptible_sleep(self, job_id: str, seconds: float, label: str = "") -> bool:
        """Sleep in small slices so cancel stays responsive. Returns True if cancelled."""
        deadline = time.monotonic() + max(0.0, float(seconds))
        if label:
            self._set_job_fields(job_id, queue_reason=f"{label}：约 {max(1, int(seconds))} 秒后自动重试")
        while time.monotonic() < deadline:
            if self._cancel_requested(job_id):
                return True
            time.sleep(min(0.4, max(0.05, deadline - time.monotonic())))
        return self._cancel_requested(job_id)

    def _apply_retry_decision(
        self,
        job_id: str,
        message: str,
        attempt: int,
        *,
        remote_task_id: object = "",
        succeeded: object = 0,
    ) -> dict[str, Any]:
        """Record the failure and decide whether this job should try again."""
        decision = job_center.decide_retry(
            message=message,
            attempts=attempt,
            policy=self.retry_policy,
            remote_task_id=remote_task_id,
            succeeded=succeeded,
        )
        self._set_job_fields(
            job_id,
            attempts=attempt,
            max_attempts=decision["max_attempts"],
            error_kind=decision["kind"],
            retryable=bool(decision["can_retry"]),
            resumable=bool(decision["resumable"]),
        )
        return decision

    def _save_retry_spec(self, job_id: str, spec: dict[str, Any]) -> bool:
        """Persist a JSON-safe create-payload so a failed job can be resubmitted later."""
        try:
            encoded = json.dumps(spec, ensure_ascii=False)
        except (TypeError, ValueError):
            return False
        if len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
            return False
        try:
            target = self.retry_dir / f"{job_id}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_text(encoded, encoding="utf-8")
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
            temporary.replace(target)
            return True
        except OSError:
            return False

    def _load_retry_spec(self, job_id: str) -> dict[str, Any] | None:
        try:
            raw = json.loads((self.retry_dir / f"{job_id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return raw if isinstance(raw, dict) else None

    def _drop_retry_spec(self, job_id: str) -> None:
        try:
            (self.retry_dir / f"{job_id}.json").unlink(missing_ok=True)
        except OSError:
            pass

    def cancel(self, job_id: str, reason: str = "用户取消") -> dict[str, Any]:
        """Cancel a queued/running job.

        Cancellation is reported honestly in three layers: the local worker process is
        really terminated, the job is marked ``cancelled`` locally, and the upstream
        ``/v1/videos`` task is cancelled on a best-effort basis only. A gateway that
        does not expose a cancel endpoint is reported as such instead of being
        described as a successful remote stop.
        """
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", clean(job_id)):
            raise ValueError("invalid job id")
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise ValueError("任务不存在或不在当前服务进程中")
            if not job_center.can_cancel(job.get("status")):
                raise ValueError(f"任务{job_center.status_label(job.get('status'))}，无法取消")
            event = self._cancel_events.get(job_id)
            if event is None:
                event = threading.Event()
                self._cancel_events[job_id] = event
            event.set()
            job["cancel_requested"] = True
            remote_task_id = clean(job.get("remote_task_id"))
            media_type = clean(job.get("media_type")) or "image"
            connection_id = clean(job.get("connection_id"))

        process_result = self.processes.cancel(job_id)
        remote_result: dict[str, Any] = {
            "attempted": False,
            "supported": None,
            "confirmed": False,
            "detail": "该任务尚未提交到上游，无需远端取消",
        }
        if remote_task_id:
            if media_type == "video":
                try:
                    api_key = self.settings.api_key(connection_id)
                    base_url = self.settings.base_url(connection_id)
                except Exception:  # noqa: BLE001 - key may have been deleted
                    api_key, base_url = "", ""
                remote_result = job_center.cancel_upstream_video(base_url, api_key, remote_task_id)
            else:
                remote_result = {
                    "attempted": False,
                    "supported": False,
                    "confirmed": False,
                    "detail": "生图任务不支持远端取消",
                }

        if remote_result.get("confirmed"):
            note = "已取消：本地已停止，上游已确认取消"
        elif remote_task_id:
            why = remote_result.get("detail") or "上游未提供取消接口"
            note = f"已取消：本地已停止，但上游任务 {remote_task_id} 可能仍在生成（{why}）"
        else:
            note = f"已取消：{clean(reason) or '用户取消'}"

        self.processes.unregister(job_id)
        self._mark_cancelled(job_id, note)
        self.ephemeral_refs.revoke_job(job_id)
        summary = self._summary(self.jobs.get(job_id) or {})
        return {
            **summary,
            "cancelled": True,
            "process": process_result,
            "remote": remote_result,
            "note": note,
        }

    def retry(self, job_id: str, *, submit: Callable | None = None) -> dict[str, Any]:
        """Resubmit a finished job as a brand-new task using its recorded inputs."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", clean(job_id)):
            raise ValueError("invalid job id")
        with self.lock:
            job = self.jobs.get(job_id) or self.gallery.historical_job(job_id)
        if not job:
            raise ValueError("任务不存在")
        status = job_center.normalize_status(job.get("status"))
        if status in job_center.ACTIVE_STATUSES:
            raise ValueError("任务仍在进行中，无需重试")
        if status == job_center.COMPLETED:
            raise ValueError("任务已完成，无需重试")
        spec = self._load_retry_spec(job_id)
        if not spec:
            raise ValueError("该任务缺少可重投的输入快照，请在创作台按原参数重新提交")
        payload = {k: v for k, v in spec.items() if k not in {"continue_job_id", "resume_job_id", "resume_task_id"}}
        payload["retry_of"] = job_id
        payload.setdefault("media_type", clean(job.get("media_type")) or "image")
        payload["model"] = clean(job.get("model")) or clean(payload.get("model"))
        if clean(job.get("connection_id")):
            payload["connection_id"] = clean(job.get("connection_id"))
        created = (submit or self.create)(payload)
        self._set_job_fields(job_id, retried_to=created.get("id", ""), updated_at=now_iso())
        return {"retried_from": job_id, "job": created}

    def cli_agent_paths(self) -> dict[str, str]:
        with self.lock:
            raw = self.data.get("cli_agent_paths")
            if not isinstance(raw, dict):
                return {}
            return {
                k: clean(raw.get(k))[:400]
                for k in ("codex", "claude", "agy")
                if clean(raw.get(k))
            }

    def set_cli_agent_paths(self, payload: dict[str, Any]) -> dict[str, str]:
        with self.lock:
            current = dict(self.data.get("cli_agent_paths") or {}) if isinstance(self.data.get("cli_agent_paths"), dict) else {}
            for k in ("codex", "claude", "agy"):
                if k in payload:
                    val = clean(payload.get(k))[:400]
                    if val:
                        current[k] = val
                    else:
                        current.pop(k, None)
            self.data["cli_agent_paths"] = current
            self.persist()
            return dict(current)

    def create(self, payload: dict[str, Any], request_headers: dict[str, str] | None = None) -> dict[str, Any]:
        requested_media_type = clean(payload.get("media_type")).lower()
        model = clean(payload.get("model"))
        if not model:
            model = "seedance2.5" if requested_media_type == "video" else DEFAULT_MODEL
        elif h3_video.is_h3_model(model):
            model = h3_video.MODEL
        if (model == "happywan" or h3_video.is_h3_model(model)) and payload.get("resume_job_id"):
            previous = self.get(clean(payload["resume_job_id"]))
            if not previous or str(previous.get("model") or "").lower() != model.lower() or previous.get("remote_task_id") != payload.get("resume_task_id") or not previous.get("remote_task_id"):
                raise ValueError("待续取的视频任务编号不匹配")
            if previous.get("remote_status") == "failed":
                raise ValueError("上游任务已失败，请重新生成")
            # Query the same remote task using the original connection and recorded inputs.
            resume_keys = (*h3_video.PARAMS, "connection_id", "resolution", "seconds", "aspect_ratio", "project_id", "prompt") if h3_video.is_h3_model(model) else (*happywan.PARAMS, "connection_id", "resolution", "seconds", "aspect_ratio", "project_id", "prompt")
            payload = {k: previous[k] for k in resume_keys if k in previous}
            payload.update(resume_job_id=previous["id"], resume_task_id=previous["remote_task_id"],
                           filename=previous.get("name"), created_at=previous.get("created_at"))

        info = resolve_model_info(model) or {}
        media_type = requested_media_type if requested_media_type in {"image", "video"} else ("video" if info.get("kind") == "video" else "image")
        prompt = clean_multiline(payload.get("prompt"))
        grok_ref_mode = clean(payload.get("grok_ref_mode")).lower() or "auto"
        ordered_img_count = len(payload.get("ordered_reference_images") or []) if isinstance(payload.get("ordered_reference_images"), list) else 0
        legacy_img_count = sum(len(values) for values in (payload.get("reference_images"), payload.get("reference_asset_ids")) if isinstance(values, list))
        has_single_grok_ref = (
            media_type == "video"
            and model.lower() == "grok-imagine-video-1.5"
            and grok_ref_mode != "reference"
            and not clean(payload.get("last_frame"))
            and not clean(payload.get("last_frame_asset_id"))
            and (ordered_img_count if ordered_img_count > 0 else legacy_img_count) == 1
        )
        is_sdj_upgrade = (
            media_type == "video"
            and model.lower() in ("sdj-2.5", sdj_video.KLING)
            and bool(clean(payload.get("draft_task_id")))
        )
        is_h3_video = media_type == "video" and h3_video.is_h3_model(model)
        if (media_type == "video" and not prompt and not has_single_grok_ref and not is_sdj_upgrade and not is_h3_video) or len(prompt) > 100_000:
            raise ValueError("prompt is required and must not exceed 100,000 characters")
        if media_type == "image" and model not in IMAGE_MODELS:
            raise ValueError(f"不支持的生图模型：{model}")
        connection = self.settings.resolve(payload.get("connection_id"), target_model=model)
        if (model == "happywan" or sdj_video.is_json_model(model) or is_h3_video) and payload.get("resume_job_id") and connection["id"] != payload.get("connection_id"):
            raise ValueError("请使用提交该任务的原连接续取")

        if media_type == "video":
            return self._create_video_job(payload, prompt, model, connection, request_headers=request_headers)
        return self._create_image_job(payload, prompt, model, connection, request_headers=request_headers)

    @staticmethod
    def _scrub_video_payload_secrets(source: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(source)
        for frame_key in ("first_frame", "last_frame"):
            val = str(cleaned.get(frame_key) or "").strip()
            if "/api/public-ref/" in val or val.lower().startswith("data:video/") or val.lower().startswith("data:audio/"):
                cleaned[frame_key] = ""
        for list_key in ("reference_images", "reference_videos", "reference_audios"):
            raw_list = cleaned.get(list_key)
            if isinstance(raw_list, list):
                cleaned[list_key] = [
                    item
                    for item in raw_list
                    if "/api/public-ref/" not in str(item or "")
                    and not str(item or "").strip().lower().startswith(("data:video/", "data:audio/"))
                ]
        return cleaned

    def _prepare_managed_video_media(
        self,
        model: str,
        payload: dict[str, Any],
        prompt: str,
        job_id: str,
        request_headers: dict[str, str] | None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        is_happywan = model == "happywan"
        is_sdj = sdj_video.is_json_model(model)
        is_h3 = h3_video.is_h3_model(model)
        runner = happywan if is_happywan else (sdj_video if is_sdj else h3_video)
        probe_base = {**payload, "model": h3_video.MODEL if is_h3 else model, "prompt": prompt}

        if is_sdj and str(payload.get("draft_task_id") or "").strip():
            checked = runner.studio_inputs(probe_base, self.gallery)
            return checked, checked, self._scrub_video_payload_secrets(payload)

        relayed_tokens: list[str] = []
        relayed_specs: list[tuple[str, bytes, str, str]] = []
        placeholder_payload = dict(probe_base)

        def stage_item(raw_val: Any, category: str, slot_key: str) -> Any:
            text = str(raw_val or "").strip()
            if not text.lower().startswith("data:"):
                return raw_val
            if is_happywan and category == "image":
                return text
            raw_bytes, mime, ext = decode_data_url_media(text, category)
            token_tag = f"https://placeholder.example/{slot_key}-{len(relayed_specs)}{ext}"
            relayed_specs.append((token_tag, raw_bytes, mime, category))
            return token_tag

        for frame_key in ("first_frame", "last_frame"):
            if placeholder_payload.get(frame_key):
                placeholder_payload[frame_key] = stage_item(placeholder_payload[frame_key], "image", frame_key)

        for list_key, cat in (
            ("reference_images", "image"),
            ("reference_videos", "video"),
            ("reference_audios", "audio"),
        ):
            raw_list = placeholder_payload.get(list_key)
            if isinstance(raw_list, list) and raw_list:
                placeholder_payload[list_key] = [stage_item(x, cat, list_key) for x in raw_list]

        validated_probe = runner.studio_inputs(placeholder_payload, self.gallery)
        if not relayed_specs:
            return validated_probe, validated_probe, self._scrub_video_payload_secrets(payload)

        public_base = resolve_public_base_url(request_headers)
        if not public_base:
            raise ValueError(
                "当前为本机回环地址，无法将本地上传的参考素材转为上游可访问的临时公网链接。"
                "请通过公网域名部署或配置 KLONG_PUBLIC_BASE_URL，或直接填写公网 http/https 链接"
            )

        url_map: dict[str, str] = {}
        try:
            for placeholder_url, raw_bytes, mime, cat in relayed_specs:
                tok, rel_path = self.ephemeral_refs.register_media(
                    raw_bytes,
                    mime,
                    category=cat,
                    owner_job=job_id,
                )
                relayed_tokens.append(tok)
                url_map[placeholder_url] = f"{public_base}{rel_path}"

            exec_payload = dict(placeholder_payload)
            for frame_key in ("first_frame", "last_frame"):
                val = str(exec_payload.get(frame_key) or "")
                if val in url_map:
                    exec_payload[frame_key] = url_map[val]
            for list_key in ("reference_images", "reference_videos", "reference_audios"):
                raw_list = exec_payload.get(list_key)
                if isinstance(raw_list, list):
                    exec_payload[list_key] = [url_map.get(str(x), x) for x in raw_list]

            exec_bundle = runner.studio_inputs(exec_payload, self.gallery)
        except Exception:
            self.ephemeral_refs.revoke_job(job_id)
            raise

        # Never expose internal /api/public-ref/ or large raw data URLs in stored job metadata.
        public_bundle = dict(exec_bundle)
        for frame_key in ("first_frame", "last_frame"):
            val = str(public_bundle.get(frame_key) or "")
            if "/api/public-ref/" in val:
                public_bundle[frame_key] = ""
        for list_key in ("reference_images", "reference_videos", "reference_audios"):
            raw_list = public_bundle.get(list_key)
            if isinstance(raw_list, list):
                public_bundle[list_key] = [x for x in raw_list if "/api/public-ref/" not in str(x or "")]

        clean_payload = self._scrub_video_payload_secrets({**payload, **public_bundle})
        return exec_bundle, public_bundle, clean_payload

    def _create_video_job(
        self,
        payload: dict[str, Any],
        prompt: str,
        model: str,
        connection: dict[str, Any],
        request_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        spec = video_model_spec(model)
        is_happywan = model == "happywan"
        is_sdj = sdj_video.is_json_model(model)
        is_h3 = h3_video.is_h3_model(model)
        is_managed = is_happywan or is_sdj or is_h3
        job_id = payload.get("resume_job_id") if is_managed else None
        job_id = job_id or secrets.token_hex(8)
        if is_managed:
            exec_bundle, media_bundle, payload = self._prepare_managed_video_media(
                model, payload, prompt, job_id, request_headers
            )
            payload = {**payload, **media_bundle}
        else:
            media_bundle = self._legacy_video_inputs(model, payload, spec)
            exec_bundle = media_bundle
        aspect_ratio, resolution = media_bundle["aspect_ratio"], media_bundle["resolution"]
        seconds, task_mode = media_bundle["seconds"], media_bundle["task_mode"]
        seed_val = media_bundle.get("seed")
        reference_urls = media_bundle.get("reference_images", [])
        reference_videos = media_bundle.get("reference_videos", [])
        reference_audios = media_bundle.get("reference_audios", [])
        last_frame_url = media_bundle.get("last_frame") or media_bundle.get("first_frame")
        has_exec_media = any(
            exec_bundle.get(k) not in (None, "", [], {})
            for k in ("first_frame", "last_frame", "reference_images", "reference_videos", "reference_audios")
        )
        resume_task_id = clean(payload.get("resume_task_id"))
        if resume_task_id and not re.fullmatch(r"[A-Za-z0-9_.:-]{4,120}", resume_task_id):
            self.ephemeral_refs.revoke_job(job_id)
            raise ValueError("invalid resume_task_id")

        created_at = payload.get("created_at") if is_managed and payload.get("resume_job_id") else now_iso()
        mode = (
            "draft-upgrade"
            if is_sdj and media_bundle.get("draft_task_id")
            else (
                task_mode
                if task_mode != "generate"
                else (
                    "reference-to-video"
                    if (reference_videos or (reference_urls and reference_audios) or exec_bundle.get("reference_videos"))
                    else (
                        "audio-to-video"
                        if (reference_audios or exec_bundle.get("reference_audios"))
                        else ("image-to-video" if (reference_urls or last_frame_url or has_exec_media) else "text-to-video")
                    )
                )
            )
        )
        project_id = clean(payload.get("project_id")) or self.gallery.active_project_id() or "default"
        job = {
            "id": job_id,
            "media_type": "video",
            "project_id": project_id,
            "name": derive_smart_job_title(prompt or (f"样片升级 {media_bundle.get('draft_task_id')}" if is_sdj and media_bundle.get("draft_task_id") else ""), payload.get("filename"), "video"),
            "status": "queued",
            "created_at": created_at,
            "updated_at": created_at,
            "completed_at": "",
            "prompt": prompt,
            "model": model,
            "connection_id": connection["id"],
            "connection_name": connection["name"],
            "protocol": "openai-video",
            "mode": mode,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "seconds": seconds,
            "task_mode": task_mode,
            **({key: media_bundle[key] for key in happywan.PARAMS if key in media_bundle} if is_happywan else {}),
            **({key: media_bundle[key] for key in sdj_video.PARAMS if key in media_bundle} if is_sdj else {}),
            **({key: media_bundle[key] for key in h3_video.PARAMS if key in media_bundle} if is_h3 else {}),
            **({"seed": seed_val} if seed_val is not None else {}),
            "remote_task_id": resume_task_id,
            "count": 1,
            "concurrency": 1,
            "progress": [],
            "result": {
                "media_type": "video",
                "model": model,
                "protocol": "openai-video",
                "mode": mode,
                "requested": 1,
                "succeeded": 0,
                "failed": 0,
                "duration_seconds": 0,
                "videos": [],
                "images": [],
                "failures": [],
            },
            "error": "",
            "attempts": 1,
            "max_attempts": self.retry_policy.max_attempts,
            "error_kind": "",
            "retryable": False,
            "resumable": bool(resume_task_id),
            "cancel_requested": False,
            "queue_reason": "",
            "workflow_id": clean(payload.get("workflow_id")),
            "workflow_step": clean(payload.get("workflow_step")),
        }
        with self.lock:
            existing = self.jobs.get(job_id)
            if (
                is_managed
                and existing is not None
                and job_center.normalize_status(existing.get("status")) in {
                    job_center.QUEUED, job_center.RUNNING, job_center.COMPLETED,
                }
            ):
                self.ephemeral_refs.revoke_job(job_id)
                return copy.deepcopy(existing)
            self.jobs[job_id] = job
            self._persist_job_state()
        # 仅当全部参考素材都是可复用的公网链接时才保存重投快照；
        # 含本地上传/临时回源的任务无法安全重投，宁可明确拒绝也不静默丢素材。
        media_probe = json.dumps(
            {
                key: payload.get(key)
                for key in (
                    "first_frame", "last_frame", "reference_images",
                    "reference_videos", "reference_audios",
                )
            },
            ensure_ascii=False,
            default=str,
        )
        if "/api/public-ref/" not in media_probe and "data:" not in media_probe.lower():
            self._save_retry_spec(job_id, {
                "media_type": "video",
                "model": model,
                "prompt": prompt,
                "project_id": project_id,
                "resolution": resolution,
                "seconds": seconds,
                "aspect_ratio": aspect_ratio,
                "task_mode": task_mode,
                "connection_id": connection["id"],
                "filename": clean(payload.get("filename")),
                **{k: v for k, v in self._scrub_video_payload_secrets(payload).items() if k not in {
                    "api_key", "connection_id", "resume_job_id", "resume_task_id",
                }},
            })
        try:
            threading.Thread(
                target=self.run_video,
                args=(job_id, payload, connection, exec_bundle),
                daemon=True,
            ).start()
        except Exception:
            self.ephemeral_refs.revoke_job(job_id)
            raise
        return copy.deepcopy(job)

    def _legacy_video_inputs(self, model, payload, spec):
        allowed_res = [str(r).lower() for r in (spec.get("resolutions") or ["720p"])]
        resolution = clean(payload.get("resolution")).lower() or allowed_res[0]
        if resolution not in allowed_res:
            if resolution == "720p" and "768p" in allowed_res:
                resolution = "768p"
            elif resolution == "1080p" and "1088p" in allowed_res:
                resolution = "1088p"
            elif "720p" in allowed_res:
                resolution = "720p"
            elif "1080p" in allowed_res:
                resolution = "1080p"
            else:
                resolution = allowed_res[0]
        allowed_ratios = list(spec.get("ratios") or ["16:9"])
        aspect_ratio = clean(payload.get("aspect_ratio")) or allowed_ratios[0]
        if aspect_ratio not in allowed_ratios:
            aspect_ratio = allowed_ratios[0]
        min_s = int(spec.get("min_seconds") or 1)
        max_s = int(spec.get("max_seconds") or 30)
        def_s = int(spec.get("default_seconds") or 5)
        seconds = max(min_s, min(max_s, int(payload.get("seconds") or def_s)))
        task_mode = clean(payload.get("task_mode")).lower() or "generate"
        if task_mode not in {"generate", "edit", "extend"} or not model.lower().startswith("seedance"):
            task_mode = "generate"
        grok_ref_mode = clean(payload.get("grok_ref_mode")).lower() or "auto"
        if grok_ref_mode not in {"auto", "first_frame", "reference"}:
            grok_ref_mode = "auto"

        seed_val: int | None = None
        raw_seed = payload.get("seed")
        if raw_seed is not None and str(raw_seed).strip() != "":
            try:
                parsed_seed = int(str(raw_seed).strip())
                if 0 <= parsed_seed <= 2147483647:
                    seed_val = parsed_seed
            except (TypeError, ValueError):
                pass

        last_frame_url = ""
        raw_last = str(payload.get("last_frame") or "").strip()
        if raw_last.lower().startswith(("https://", "http://", "data:image/")):
            last_frame_url = raw_last
        elif clean(payload.get("last_frame_asset_id")):
            lf_asset = self.gallery.get_asset(clean(payload.get("last_frame_asset_id")))
            if lf_asset and lf_asset["media_type"] == "image":
                if lf_asset["path"].is_file():
                    last_frame_url = str(lf_asset["path"])
                elif lf_asset.get("remote_url"):
                    last_frame_url = lf_asset["remote_url"]

        max_imgs = max(1, int(spec.get("max_reference_images", 14) or 14))
        reference_urls: list[str] = []
        ordered_ref_imgs = payload.get("ordered_reference_images")
        if isinstance(ordered_ref_imgs, list) and ordered_ref_imgs:
            for entry in ordered_ref_imgs[:max_imgs]:
                if not isinstance(entry, dict):
                    continue
                kind_tag = clean(entry.get("kind")).lower()
                raw_val = str(entry.get("value") or "").strip()
                if not raw_val:
                    continue
                if kind_tag == "asset":
                    asset = self.gallery.get_asset(clean(raw_val))
                    if not asset or asset["media_type"] != "image":
                        continue
                    if asset["path"].is_file():
                        reference_urls.append(str(asset["path"]))
                    elif asset.get("remote_url"):
                        reference_urls.append(asset["remote_url"])
                elif raw_val.lower().startswith(("https://", "http://", "data:image/")):
                    reference_urls.append(raw_val)
        else:
            raw_refs = payload.get("reference_images") or []
            if isinstance(raw_refs, list):
                for item in raw_refs[:max_imgs]:
                    val = str(item or "").strip()
                    if val.lower().startswith(("https://", "http://", "data:image/")):
                        reference_urls.append(val)

            ref_asset_ids = payload.get("reference_asset_ids") or []
            if isinstance(ref_asset_ids, list):
                for asset_id in ref_asset_ids[:max_imgs]:
                    if len(reference_urls) >= max_imgs:
                        break
                    asset = self.gallery.get_asset(clean(asset_id))
                    if not asset or asset["media_type"] != "image":
                        continue
                    if asset["path"].is_file():
                        reference_urls.append(str(asset["path"]))
                    elif asset.get("remote_url"):
                        reference_urls.append(asset["remote_url"])

        max_vids = int(spec.get("max_reference_videos", 0) or 0)
        reference_videos: list[str] = []
        ordered_ref_vids = payload.get("ordered_reference_videos")
        if isinstance(ordered_ref_vids, list) and ordered_ref_vids:
            if not spec.get("supports_reference_videos"):
                raise ValueError(f"模型 {model} 不支持参考视频（请改用 Seedance 系列、wan-3.0 或 magi2）")
            for entry in ordered_ref_vids[: max(1, max_vids)]:
                if not isinstance(entry, dict):
                    continue
                kind_tag = clean(entry.get("kind")).lower()
                raw_val = str(entry.get("value") or "").strip()
                if not raw_val:
                    continue
                if kind_tag == "asset":
                    asset = self.gallery.get_asset(clean(raw_val))
                    if not asset or asset["media_type"] != "video":
                        continue
                    if asset["path"].is_file():
                        reference_videos.append(str(asset["path"]))
                    elif asset.get("remote_url"):
                        reference_videos.append(asset["remote_url"])
                elif raw_val.lower().startswith(("https://", "http://", "data:video/")):
                    reference_videos.append(raw_val)
        else:
            raw_ref_videos = payload.get("reference_videos") or []
            if isinstance(raw_ref_videos, list) and raw_ref_videos:
                if not spec.get("supports_reference_videos"):
                    raise ValueError(f"模型 {model} 不支持参考视频（请改用 Seedance 系列、wan-3.0 或 magi2）")
                for item in raw_ref_videos[: max(1, max_vids)]:
                    val = str(item or "").strip()
                    if val.lower().startswith(("https://", "http://", "data:video/")):
                        reference_videos.append(val)

            ref_vid_asset_ids = payload.get("reference_video_asset_ids") or []
            if isinstance(ref_vid_asset_ids, list) and ref_vid_asset_ids:
                if not spec.get("supports_reference_videos"):
                    raise ValueError(f"模型 {model} 不支持参考视频（请改用 Seedance 系列、wan-3.0 或 magi2）")
                for asset_id in ref_vid_asset_ids[: max(1, max_vids)]:
                    if max_vids and len(reference_videos) >= max_vids:
                        break
                    asset = self.gallery.get_asset(clean(asset_id))
                    if not asset or asset["media_type"] != "video":
                        continue
                    if asset["path"].is_file():
                        reference_videos.append(str(asset["path"]))
                    elif asset.get("remote_url"):
                        reference_videos.append(asset["remote_url"])

        max_auds = int(spec.get("max_reference_audios", 0) or 0)
        reference_audios: list[str] = []
        raw_ref_audios = payload.get("reference_audios") or []
        if isinstance(raw_ref_audios, list) and raw_ref_audios:
            if not spec.get("supports_reference_audios"):
                raise ValueError(f"模型 {model} 不支持参考音频（请改用 Seedance 系列、wan-3.0、magi2 或 minimax-h3）")
            for item in raw_ref_audios[: max(1, max_auds)]:
                val = str(item or "").strip()
                if val.lower().startswith(("https://", "http://", "data:audio/", "data:video/mp4;base64,")):
                    reference_audios.append(val)

        lower_model = model.lower()
        if lower_model.startswith("seedance") and task_mode in {"edit", "extend"}:
            if len(reference_videos) != 1 or reference_urls or reference_audios or last_frame_url:
                raise ValueError("Seedance 视频编辑与续拍延长模式必须且只能传入 1 段参考视频，不能同时混传图片或音频")
            if resolution in {"1080p", "4k"}:
                resolution = "720p"
        elif lower_model.startswith("seedance") and reference_videos and resolution in {"1080p", "4k"}:
            resolution = "720p"
        elif lower_model == "grok-imagine-video-1.5" and resolution == "1080p" and (
            last_frame_url or len(reference_urls) > 1 or (len(reference_urls) == 1 and grok_ref_mode == "reference")
        ):
            resolution = "720p"

        max_total = int(spec.get("max_total_references", 20) or 20)
        if (len(reference_urls) + len(reference_videos) + len(reference_audios)) > max_total:
            raise ValueError(f"模型 {model} 单次最多支持 {max_total} 个参考素材")

        return dict(aspect_ratio=aspect_ratio, resolution=resolution, seconds=seconds, task_mode=task_mode,
                    reference_images=reference_urls, reference_videos=reference_videos, reference_audios=reference_audios,
                    last_frame=last_frame_url, grok_ref_mode=grok_ref_mode, seed=seed_val)

    def run_video(
        self,
        job_id: str,
        payload: dict[str, Any],
        connection: dict[str, Any],
        media_bundle: dict[str, Any],
    ) -> None:
        """Drive one video job to a terminal state, retrying only when it is safe."""
        attempt = 0
        try:
            while True:
                attempt += 1
                outcome = self._run_video_attempt(job_id, payload, connection, media_bundle, attempt)
                if outcome.get("terminal") or outcome.get("cancelled"):
                    return
                delay = float(outcome.get("delay") or 0.0)
                if delay <= 0:
                    return
                if self._interruptible_sleep(job_id, delay, f"第 {attempt + 1} 次尝试"):
                    self._mark_cancelled(job_id, "自动重试等待期间用户取消")
                    return
        finally:
            self.processes.unregister(job_id)
            self.ephemeral_refs.revoke_job(job_id)
            self._clear_cancel(job_id)

    def _run_video_attempt(
        self,
        job_id: str,
        payload: dict[str, Any],
        connection: dict[str, Any],
        media_bundle: dict[str, Any],
        attempt: int,
    ) -> dict[str, Any]:
        job = self.jobs.get(job_id)
        if job is None:
            return {"terminal": True}
        if self._cancel_requested(job_id):
            self._mark_cancelled(job_id, "任务在开始前被取消")
            return {"terminal": True, "cancelled": True}
        try:
            release = self._enter_slot(job_id, job)
        except TimeoutError as exc:
            self._set_job_fields(
                job_id, status=job_center.FAILED, updated_at=now_iso(), completed_at=now_iso(),
                error=str(exc)[:1000], error_kind=job_center.ERROR_TIMEOUT, retryable=False,
                queue_reason="",
            )
            return {"terminal": True}
        payload_temp = CACHE_DIR / f".video-payload-{job_id}-{secrets.token_hex(3)}.json"
        try:
            target_dir = self.gallery.project_output_dir(job.get("project_id"))
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            stem = job_output_stem(payload.get("filename") or "video", job_id)
            output = target_dir / f"{stem}.mp4"
            command = [
                sys.executable,
                str(GENERATE_VIDEO_SCRIPT),
                "--model", job["model"],
                "--prompt", job["prompt"],
                "--seconds", str(job["seconds"]),
                "--resolution", job["resolution"],
                *(["--aspect-ratio", job["aspect_ratio"]] if job.get("aspect_ratio") else []),
                "--task-mode", job.get("task_mode", "generate"),
                "--output", str(output),
                "--job-id", job_id,
                "--name", job["name"],
                "--gallery-dir", str(self.output_dir),
                "--connection-id", job["connection_id"],
                "--connection-name", job["connection_name"],
                "--payload-json", str(payload_temp),
                "--no-history",
            ]
            if clean(job.get("remote_task_id")):
                command += ["--resume-task-id", clean(job.get("remote_task_id"))]
            vid_timeout = _nonnegative_int(payload.get("timeout"), 0)
            if vid_timeout >= 120:
                command += ["--timeout", str(min(1800, vid_timeout))]

            started_at = now_iso()
            job.update(status=job_center.RUNNING, started_at=started_at, updated_at=started_at,
                       attempts=attempt, max_attempts=self.retry_policy.max_attempts, queue_reason="")
            with self.lock:
                self._persist_job_state()
            try:
                payload_temp.write_text(json.dumps(media_bundle, ensure_ascii=False), encoding="utf-8")
                try:
                    os.chmod(payload_temp, 0o600)
                except OSError:
                    pass
                environment = os.environ.copy()
                environment["KLONG_API_KEY"] = connection["api_key"]
                environment["KLONG_BASE_URL"] = connection["base_url"]
                environment["KLONG_DEFAULT_MODEL"] = connection["default_model"]
                environment["PYTHONIOENCODING"] = "utf-8"
                environment["PYTHONUTF8"] = "1"
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=environment,
                )
                self.processes.register(job_id, process)
                assert process.stderr is not None
                for line in process.stderr:
                    stripped = line.strip()
                    with self.lock:
                        job["progress"] = (job["progress"] + [stripped])[-80:]
                        task_match = re.search(r"task_id=([A-Za-z0-9_.:-]+)", stripped)
                        if task_match:
                            job["remote_task_id"] = task_match.group(1)
                            with self.lock:
                                self._persist_job_state()
                        job["updated_at"] = now_iso()
                        if stripped.startswith("[warning] ") and h3_video.is_h3_model(job["model"]):
                            raw_warn = stripped[len("[warning] "):].strip()
                            try:
                                warn_obj = json.loads(raw_warn)
                            except ValueError:
                                warn_obj = {"code": "", "message": raw_warn}
                            job["warning"] = warn_obj
                            self.gallery.record_job(job, payload, job["result"])
                        if (job["model"] == "happywan" or sdj_video.is_json_model(job["model"]) or h3_video.is_h3_model(job["model"])) and task_match:
                            remote_status = stripped.partition("]")[0].lstrip("[")
                            if remote_status in ("queued", "in_progress", "unknown", "completed", "failed"):
                                job["remote_status"] = remote_status
                                self._persist_job_state()
                            self.gallery.record_job(job, payload, job["result"])
                stdout = process.stdout.read() if process.stdout else ""
                process.stderr.close()
                if process.stdout:
                    process.stdout.close()
                return_code = process.wait()
                self.processes.unregister(job_id)
                result = None
                try:
                    output_payload = json.loads(stdout.strip().splitlines()[-1])
                    result = output_payload.get("result", output_payload)
                    if not isinstance(result, dict):
                        result = None
                except (ValueError, IndexError):
                    result = None

                completed_at = now_iso()
                if result is None:
                    err_msg = stdout.strip() or "Video generation failed"
                    result = {
                        "media_type": "video",
                        "model": job["model"],
                        "protocol": "openai-video",
                        "mode": job["mode"],
                        "requested": 1,
                        "succeeded": 0,
                        "failed": 1,
                        "videos": [],
                        "images": [],
                        "failures": [{"error": err_msg}],
                    }
                result_error = ""
                if result.get("failures"):
                    result_error = "; ".join(clean(item.get("error")) for item in result["failures"] if clean(item.get("error")))
                if self._cancel_requested(job_id):
                    self._record_video_terminal(job, payload, result, job_center.CANCELLED, "用户取消", completed_at, keep_error=False)
                    self._mark_cancelled(job_id, "已取消：本地生成进程已停止")
                    return {"terminal": True, "cancelled": True}
                if return_code == 0:
                    self._record_video_terminal(job, payload, result, job_center.COMPLETED, "", completed_at, keep_error=False)
                    return {"terminal": True}
                error_text = result_error or "Video generation failed"
                decision = self._apply_retry_decision(
                    job_id, error_text, attempt,
                    remote_task_id=job.get("remote_task_id"),
                    succeeded=_nonnegative_int(result.get("succeeded"), 0),
                )
                if decision["can_retry"]:
                    with self.lock:
                        job.update(
                            status=job_center.QUEUED,
                            error=error_text[:1000],
                            queue_reason=f"第 {attempt + 1} 次尝试准备中",
                            updated_at=now_iso(),
                        )
                        self._persist_job_state()
                    return {"terminal": False, "delay": decision["delay_seconds"]}
                self._record_video_terminal(job, payload, result, job_center.FAILED, error_text, completed_at, keep_error=True)
                return {"terminal": True}
            except OSError as exc:
                error_text = str(exc)[:1000]
                self.processes.unregister(job_id)
                decision = self._apply_retry_decision(
                    job_id, error_text, attempt, remote_task_id=job.get("remote_task_id"), succeeded=0,
                )
                if decision["can_retry"]:
                    with self.lock:
                        job.update(
                            status=job_center.QUEUED,
                            error=error_text,
                            queue_reason=f"第 {attempt + 1} 次尝试准备中",
                            updated_at=now_iso(),
                        )
                        self._persist_job_state()
                    return {"terminal": False, "delay": decision["delay_seconds"]}
                completed_at = now_iso()
                job.update(status=job_center.FAILED, updated_at=completed_at,
                           completed_at=completed_at, error=error_text)
                with self.lock:
                    self._persist_job_state()
                return {"terminal": True}
        finally:
            payload_temp.unlink(missing_ok=True)
            release()

    def _record_video_terminal(
        self,
        job: dict[str, Any],
        payload: dict[str, Any],
        result: dict[str, Any],
        status: str,
        error: str,
        completed_at: str,
        *,
        keep_error: bool,
    ) -> None:
        finished = dict(job)
        if "remote_task_id" in result:
            finished["remote_task_id"] = clean(result.get("remote_task_id"))
        finished.update(
            status=status,
            updated_at=completed_at,
            completed_at=completed_at,
            error=error[:1000] if keep_error else "",
        )
        model = job["model"]
        managed = model == "happywan" or sdj_video.is_json_model(model) or h3_video.is_h3_model(model)
        if managed and "usage" in result:
            finished["usage"] = result["usage"]
        if managed and result.get("remote_status"):
            finished["remote_status"] = result["remote_status"]
        if h3_video.is_h3_model(model) and "warning" in result:
            finished["warning"] = result["warning"]
        if sdj_video.is_json_model(model):
            for meta_key in ("video_url", "jm_video_url", "last_frame_url", "draft", "upgrade_expires_at"):
                if meta_key in result:
                    finished[meta_key] = result[meta_key]
        finished["result"] = self.gallery.record_job(finished, payload, result)
        with self.lock:
            job.update(finished)
            self._persist_job_state()

    def _create_image_job(
        self,
        payload: dict[str, Any],
        prompt: str,
        model: str,
        connection: dict[str, Any],
        request_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        continue_job_id = clean(payload.get("continue_job_id"))
        if continue_job_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", continue_job_id):
            raise ValueError("invalid task id")
        with self.lock:
            active = self.jobs.get(continue_job_id) if continue_job_id else None
            if active and active.get("status") in {"queued", "running"}:
                raise ValueError("当前任务仍在生成，请完成后再追加")
        previous_job = self.get(continue_job_id) if continue_job_id else None
        if continue_job_id and not previous_job:
            raise ValueError("要继续的任务不存在")

        if any(payload.get(k) for k in ("input_image", "input_images", "mask_image")):
            raise ValueError("不支持的旧版参考图字段，请使用参考图片上传或链接")

        # Collect references in visual order from ordered_reference_images or legacy fields.
        raw_ordered = payload.get("ordered_reference_images")
        raw_ref_entries: list[dict[str, Any]] = []
        if isinstance(raw_ordered, list):
            for entry in raw_ordered:
                if isinstance(entry, dict):
                    raw_ref_entries.append(entry)
                elif isinstance(entry, str) and clean(entry):
                    raw_ref_entries.append({"kind": "url", "value": entry})
        else:
            raw_refs = payload.get("reference_images")
            if raw_refs is None:
                raw_refs = (previous_job or {}).get("reference_images", [])
            if not isinstance(raw_refs, list):
                raise ValueError("参考图须为数组")
            for item in raw_refs:
                if isinstance(item, str) and item.strip():
                    kind = "data_url" if item.strip().lower().startswith("data:image/") else "url"
                    raw_ref_entries.append({"kind": kind, "value": item.strip()})
            raw_asset_ids = payload.get("reference_asset_ids") or []
            if not isinstance(raw_asset_ids, list):
                raise ValueError("reference_asset_ids 须为数组")
            for asset_id in raw_asset_ids:
                if clean(asset_id):
                    raw_ref_entries.append({"kind": "asset", "asset_id": clean(asset_id)})
            if not raw_ref_entries and previous_job and previous_job.get("reference_files") and "reference_images" not in payload:
                for fn in previous_job.get("reference_files") or []:
                    fname = clean(fn)
                    if re.fullmatch(r"ref-[0-9a-f]{12,40}\.(?:png|jpg|jpeg|webp)", fname):
                        raw_ref_entries.append({"kind": "ref_file", "filename": fname})

        if len(raw_ref_entries) > 14:
            raise ValueError("最多支持 14 张参考图")

        resolved_entries: list[dict[str, Any]] = []
        public_urls_only: list[str] = []
        ref_files_ordered: list[str] = []
        for entry in raw_ref_entries:
            kind = clean(entry.get("kind")).lower() or "url"
            if kind == "url":
                url = str(entry.get("value") or "").strip()
                if url.lower().startswith("data:image/"):
                    kind = "data_url"
                else:
                    seedream._public_url(url, {"http", "https"})
                    resolved_entries.append({"kind": "url", "url": url})
                    public_urls_only.append(url)
                    continue
            if kind == "data_url":
                raw_data_url = str(entry.get("value") or "").strip()
                raw_bytes, mime = decode_data_url_image(raw_data_url)
                persisted = self.gallery.persist_reference_inputs([raw_data_url], [])
                if not persisted:
                    raise ValueError("无法保存本地参考图")
                fname = persisted[0]
                ref_files_ordered.append(fname)
                resolved_entries.append({
                    "kind": "local",
                    "bytes": raw_bytes,
                    "mime": mime,
                    "filename": fname,
                    "path": str((self.gallery.refs_dir / fname).resolve()),
                })
            elif kind == "asset":
                asset_id = clean(entry.get("asset_id"))
                asset = self.gallery.get_asset(asset_id)
                if not asset or asset.get("media_type") != "image":
                    raise ValueError("引用的参考作品不存在或非图片类型")
                remote_url = clean(asset.get("remote_url"))
                asset_path: Path | None = asset.get("path") if isinstance(asset.get("path"), Path) else None
                if remote_url:
                    try:
                        seedream._public_url(remote_url, {"http", "https"})
                        resolved_entries.append({"kind": "url", "url": remote_url})
                        public_urls_only.append(remote_url)
                        continue
                    except ValueError:
                        pass
                if not asset_path or not asset_path.is_file():
                    raise ValueError("该参考作品文件不存在，请重新选择")
                raw_bytes = asset_path.read_bytes()
                if len(raw_bytes) > 32 * 1024 * 1024:
                    raise ValueError("单张参考图大小不能超过 32 MiB")
                mime, _ = detect_image_mime(raw_bytes)
                persisted = self.gallery.persist_reference_inputs([], [str(asset_path)])
                if not persisted:
                    raise ValueError("无法读取本地参考作品")
                fname = persisted[0]
                ref_files_ordered.append(fname)
                resolved_entries.append({
                    "kind": "local",
                    "bytes": raw_bytes,
                    "mime": mime,
                    "filename": fname,
                    "path": str((self.gallery.refs_dir / fname).resolve()),
                })
            elif kind == "ref_file":
                fname = clean(entry.get("filename"))
                if not re.fullmatch(r"ref-[0-9a-f]{12,40}\.(?:png|jpg|jpeg|webp)", fname):
                    raise ValueError("无效的历史参考图引用")
                ref_path = (self.gallery.refs_dir / fname).resolve()
                if not ref_path.is_file():
                    raise ValueError("历史参考图文件已不存在，请重新添加")
                raw_bytes = ref_path.read_bytes()
                mime, _ = detect_image_mime(raw_bytes)
                ref_files_ordered.append(fname)
                resolved_entries.append({
                    "kind": "local",
                    "bytes": raw_bytes,
                    "mime": mime,
                    "filename": fname,
                    "path": str(ref_path),
                })
            else:
                raise ValueError(f"不支持的参考图来源类型：{kind}")

        has_local_refs = any(item["kind"] == "local" for item in resolved_entries)
        count = payload.get("count", 1)
        raw_options = dict(payload.get("provider_options") or {})
        for opt_key in ("quality", "background", "output_format", "frame_count", "frame_duration_ms"):
            if opt_key not in raw_options and payload.get(opt_key) not in (None, "", "auto"):
                raw_options[opt_key] = payload[opt_key]

        protocol = image_protocol(model)
        job_id = continue_job_id or secrets.token_hex(8)
        exec_refs: list[str] = []
        if protocol == "seedream":
            placeholder_refs = [
                item["url"] if item["kind"] == "url" else f"https://placeholder.example/ref-{idx}.png"
                for idx, item in enumerate(resolved_entries)
            ]
            body = task_body(model, prompt, payload.get("size") or payload.get("resolution"), count,
                             placeholder_refs, raw_options)
            if has_local_refs:
                public_base = resolve_public_base_url(request_headers)
                if not public_base:
                    raise ValueError(
                        "Seedream 仅接受公网参考图链接；当前为本机回环地址，无法生成公网临时回源链接。"
                        "请通过公网域名部署或配置 KLONG_PUBLIC_BASE_URL，或切换 OpenAI / Gemini 模型直传本地图"
                    )
                try:
                    for item in resolved_entries:
                        if item["kind"] == "url":
                            exec_refs.append(item["url"])
                        else:
                            _, rel_path = self.ephemeral_refs.register(item["bytes"], item["mime"], owner_job=job_id)
                            exec_refs.append(f"{public_base}{rel_path}")
                except Exception:
                    self.ephemeral_refs.revoke_job(job_id)
                    raise
            else:
                exec_refs = list(public_urls_only)
        else:
            exec_refs = [
                item["url"] if item["kind"] == "url" else item["path"]
                for item in resolved_entries
            ]
            body = task_body(model, prompt, payload.get("size") or payload.get("resolution"), count,
                             exec_refs, raw_options)

        size = body["resolution"]
        mode = "image-to-image" if resolved_entries else "text-to-image"
        options = body.get("provider_options", {})
        hydrated_refs = self.gallery.hydrate_references(ref_files_ordered)
        # Never expose internal /api/public-ref/ URLs in job metadata or API responses.
        payload = {**payload, "prompt": prompt, "protocol": protocol, "mode": mode, "size": size,
                   "resolution": size, "reference_images": public_urls_only, "reference_files": ref_files_ordered,
                   "provider_options": options,
                   "quality": options.get("quality", "auto"),
                   "background": options.get("background", "auto"),
                   "output_format": options.get("output_format", "auto")}
        previous_result, previous_batches = continuation_result(previous_job)
        batch_id = secrets.token_hex(8)
        created_at = now_iso()
        batch = {
            "id": batch_id, "status": "queued", "created_at": created_at, "completed_at": "",
            "prompt": prompt, "model": model, "size": size, "resolution": size,
            "quality": options.get("quality", ""), "background": options.get("background", ""),
            "output_format": options.get("output_format", ""),
            "reference_images": public_urls_only, "reference_files": ref_files_ordered,
            "provider_options": options,
            "mode": mode, "protocol": protocol, "connection_id": connection["id"],
            "connection_name": connection["name"], "count": count, "concurrency": 1,
        }
        queued_result = merge_generation_batch(previous_result, previous_batches, batch, {}, "queued")
        queued_result["media_type"] = "image"
        project_id = clean(payload.get("project_id")) or (clean(previous_job.get("project_id")) if previous_job else "") or self.gallery.active_project_id() or "default"
        job = {
            "id": job_id,
            "media_type": "image",
            "project_id": project_id,
            "batch_id": batch_id,
            "name": (
                derive_smart_job_title(prompt, previous_job.get("name"), "image")
                if previous_job
                else derive_smart_job_title(prompt, payload.get("filename"), "image")
            ),
            "status": job_center.QUEUED,
            "created_at": previous_job.get("created_at") if previous_job else created_at,
            "updated_at": created_at,
            "completed_at": "",
            "prompt": prompt,
            "model": model,
            "connection_id": connection["id"],
            "connection_name": connection["name"],
            "protocol": protocol, "mode": mode, "size": size, "resolution": size,
            "quality": options.get("quality", ""), "background": options.get("background", ""),
            "output_format": options.get("output_format", ""),
            "reference_images": public_urls_only, "reference_files": ref_files_ordered,
            "references": hydrated_refs,
            "provider_options": options, "reference_count": len(resolved_entries),
            "count": count, "concurrency": 1,
            "progress": [],
            "result": queued_result,
            "error": "",
            "attempts": 1,
            "max_attempts": self.retry_policy.max_attempts,
            "error_kind": "",
            "retryable": False,
            "resumable": False,
            "cancel_requested": False,
            "queue_reason": "",
            "workflow_id": clean(payload.get("workflow_id")),
            "workflow_step": clean(payload.get("workflow_step")),
        }
        with self.lock:
            existing_job = self.jobs.get(job_id)
            if existing_job is not None and job_center.is_active(existing_job.get("status")):
                self.ephemeral_refs.revoke_job(job_id)
                raise ValueError("当前任务仍在生成，请完成后再追加")
            self.jobs[job_id] = job
            self._persist_job_state()
        ordered_spec_refs: list[dict[str, Any]] = []
        for entry in resolved_entries:
            if entry.get("kind") == "url":
                ordered_spec_refs.append({"kind": "url", "value": entry.get("url", "")})
            elif entry.get("filename"):
                ordered_spec_refs.append({"kind": "ref_file", "filename": entry["filename"]})
        self._save_retry_spec(job_id, {
            "media_type": "image",
            "model": model,
            "prompt": prompt,
            "project_id": project_id,
            "size": size,
            "count": count,
            "provider_options": options,
            "connection_id": connection["id"],
            "filename": clean(payload.get("filename")),
            "ordered_reference_images": ordered_spec_refs,
        })
        threading.Thread(
            target=self.run,
            args=(job_id, payload, connection, previous_result, previous_batches, batch, exec_refs),
            daemon=True,
        ).start()
        return copy.deepcopy(job)

    def run(
        self,
        job_id: str,
        payload: dict[str, Any],
        connection: dict[str, Any],
        previous_result: dict[str, Any],
        previous_batches: list[dict[str, Any]],
        batch: dict[str, Any],
        exec_reference_images: list[str] | None = None,
    ) -> None:
        """Drive one image job to a terminal state, retrying only when it is safe."""
        attempt = 0
        try:
            while True:
                attempt += 1
                outcome = self._run_image_attempt(
                    job_id, payload, connection, previous_result,
                    previous_batches, batch, exec_reference_images, attempt,
                )
                if outcome.get("terminal") or outcome.get("cancelled"):
                    return
                delay = float(outcome.get("delay") or 0.0)
                if delay <= 0:
                    return
                if self._interruptible_sleep(job_id, delay, f"第 {attempt + 1} 次尝试"):
                    self._mark_cancelled(job_id, "自动重试等待期间用户取消")
                    return
        finally:
            self.processes.unregister(job_id)
            self.ephemeral_refs.revoke_job(job_id)
            self._clear_cancel(job_id)

    def _run_image_attempt(
        self,
        job_id: str,
        payload: dict[str, Any],
        connection: dict[str, Any],
        previous_result: dict[str, Any],
        previous_batches: list[dict[str, Any]],
        batch: dict[str, Any],
        exec_reference_images: list[str] | None,
        attempt: int,
    ) -> dict[str, Any]:
        job = self.jobs.get(job_id)
        if job is None:
            return {"terminal": True}
        if self._cancel_requested(job_id):
            self._mark_cancelled(job_id, "任务在开始前被取消")
            return {"terminal": True, "cancelled": True}
        try:
            release = self._enter_slot(job_id, job)
        except TimeoutError as exc:
            self._set_job_fields(
                job_id, status=job_center.FAILED, updated_at=now_iso(), completed_at=now_iso(),
                error=str(exc)[:1000], error_kind=job_center.ERROR_TIMEOUT, retryable=False,
                queue_reason="",
            )
            return {"terminal": True}
        try:
            target_dir = self.gallery.project_output_dir(job.get("project_id"))
            stem = job_output_stem(payload.get("filename"), batch["id"])
            output = target_dir / f"{stem}.png"
            command = [
                sys.executable,
                str(GENERATE_SCRIPT),
                "--model", job["model"],
                "--prompt", str(payload["prompt"]),
                "--output", str(output),
                "--count", str(batch["count"]),
                "--size", batch["size"],
                "--job-id", batch["id"],
                "--name", job["name"],
                "--gallery-dir", str(self.output_dir),
                "--connection-id", job["connection_id"],
                "--connection-name", job["connection_name"],
                "--no-history",
            ]
            for url in (exec_reference_images if exec_reference_images is not None else payload["reference_images"]):
                command.extend(["--reference-image", url])
            opts = payload["provider_options"]
            if opts.get("layer"):
                command.append("--layer")
                if "layer_max_count" in opts:
                    command.extend(["--layer-max-count", str(opts["layer_max_count"])])
            if opts.get("quality"):
                command.extend(["--quality", str(opts["quality"])])
            if opts.get("background"):
                command.extend(["--background", str(opts["background"])])
            if opts.get("output_format"):
                command.extend(["--output-format", str(opts["output_format"])])
            if "frame_count" in opts:
                command.extend(["--frame-count", str(opts["frame_count"])])
            if "frame_duration_ms" in opts:
                command.extend(["--frame-duration-ms", str(opts["frame_duration_ms"])])
            img_timeout = _nonnegative_int(payload.get("timeout"), 0)
            if img_timeout >= 120:
                command += ["--timeout", str(min(1800, img_timeout))]
            img_retries = _nonnegative_int(payload.get("retries"), -1)
            if 0 <= img_retries <= 3:
                command += ["--retries", str(img_retries)]

            def finish(batch_result: dict[str, Any], status: str, error: str = "") -> None:
                completed_at = now_iso()
                completed_batch = {**batch, "status": status, "completed_at": completed_at}
                merged = merge_generation_batch(previous_result, previous_batches, completed_batch, batch_result, status)
                merged["media_type"] = "image"
                terminal = dict(job, status=status, updated_at=completed_at, completed_at=completed_at,
                                remote_task_id=batch_result.get("remote_task_id") or job.get("remote_task_id", ""),
                                error=error[:1000], result=merged)
                # The final result can include images without a partial progress event.
                # Keep a complete local preview even if persistence later fails.
                previews = self.gallery._decorate_media_list(merged["images"], upload=False)
                with self.lock:
                    job["saving"] = bool(batch_result.get("images"))
                    job["result"] = {**merged, "images": previews}
                    job["updated_at"] = now_iso()
                try:
                    terminal["result"] = self.gallery.record_job(terminal, payload, merged)
                except Exception:
                    # A storage failure must not resubmit a paid generation.
                    self._set_job_fields(
                        job_id, status=job_center.FAILED, saving=False, save_failed=True, updated_at=now_iso(),
                        completed_at=now_iso(), retryable=False, queue_reason="",
                        error="保存生成结果失败，请检查存储服务。已生成的图片请先下载备份。",
                    )
                    return
                with self.lock:
                    job.update(terminal, saving=False)

            started_at = now_iso()
            job.update(status=job_center.RUNNING, started_at=started_at, updated_at=started_at,
                       attempts=attempt, max_attempts=self.retry_policy.max_attempts, queue_reason="")
            running_result = copy.deepcopy(job["result"])
            if running_result.get("batches"):
                running_result["batches"][-1]["status"] = "running"
            if running_result.get("current_batch"):
                running_result["current_batch"]["status"] = "running"
            job["result"] = running_result
            try:
                environment = os.environ.copy()
                environment["KLONG_API_KEY"] = connection["api_key"]
                environment["KLONG_BASE_URL"] = connection["base_url"]
                environment["KLONG_DEFAULT_MODEL"] = connection["default_model"]
                environment["PYTHONIOENCODING"] = "utf-8"
                environment["PYTHONUTF8"] = "1"
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=environment)
                self.processes.register(job_id, process)
                assert process.stderr is not None and process.stdout is not None
                output_lines: list[str] = []
                reader = threading.Thread(target=output_lines.extend, args=(process.stdout,), daemon=True)
                reader.start()
                partial_images: list[dict[str, Any]] = []
                for line in process.stderr:
                    stripped = line.strip()
                    if stripped.startswith("[partial_json] "):
                        try:
                            p_item = json.loads(stripped[len("[partial_json] "):])
                            if isinstance(p_item, dict):
                                # generate.py has saved this file locally. Publish its preview
                                # without waiting for S3 or uploading previous images again.
                                partial_images.extend(self.gallery._decorate_media_list([p_item], upload=False))
                                partial_images.sort(key=lambda x: int(x.get("index") or 0))
                                with self.lock:
                                    running_batch = {**batch, "status": "running"}
                                    live_merged = merge_generation_batch(
                                        previous_result,
                                        previous_batches,
                                        running_batch,
                                        {
                                            "media_type": "image",
                                            "model": job["model"],
                                            "requested": batch["count"],
                                            "concurrency": batch["concurrency"],
                                            "succeeded": len(partial_images),
                                            "failed": 0,
                                            "images": partial_images,
                                            "failures": [],
                                        },
                                        "running",
                                    )
                                    live_merged["media_type"] = "image"
                                    job["result"] = live_merged
                                    job["updated_at"] = now_iso()
                        except ValueError:
                            pass
                        continue
                    with self.lock:
                        if stripped.startswith("[task] "):
                            job["remote_task_id"] = stripped[7:]
                        job["progress"] = (job["progress"] + [stripped])[-80:]
                return_code = process.wait()
                reader.join()
                stdout = "".join(output_lines)
                process.stdout.close()
                process.stderr.close()
                self.processes.unregister(job_id)
                try:
                    output_payload = json.loads(stdout.strip().splitlines()[-1])
                    result = output_payload.get("result", output_payload)
                    if not isinstance(result, dict):
                        result = None
                except (ValueError, IndexError):
                    result = None
                result_error = ""
                if result and result.get("failures"):
                    result_error = "; ".join(clean(item.get("error")) for item in result["failures"] if clean(item.get("error")))
                if result is None:
                    result = {"failed": batch["count"], "failures": [{"error": stdout.strip() or "Generation failed"}]}
                if self._cancel_requested(job_id):
                    finish(result, job_center.CANCELLED, "用户取消")
                    self._mark_cancelled(job_id, "已取消：本地生成进程已停止")
                    return {"terminal": True, "cancelled": True}
                if return_code == 0:
                    finish(result, job_center.COMPLETED, "")
                    return {"terminal": True}
                error_text = result_error or stdout.strip() or "Generation failed"
                decision = self._apply_retry_decision(
                    job_id, error_text, attempt,
                    remote_task_id=job.get("remote_task_id"),
                    succeeded=_nonnegative_int(result.get("succeeded"), 0),
                )
                if decision["can_retry"]:
                    with self.lock:
                        job.update(
                            status=job_center.QUEUED,
                            error=error_text[:1000],
                            queue_reason=f"第 {attempt + 1} 次尝试准备中",
                            updated_at=now_iso(),
                        )
                        self._persist_job_state()
                    return {"terminal": False, "delay": decision["delay_seconds"]}
                finish(result, job_center.FAILED, error_text)
                return {"terminal": True}
            except OSError as exc:
                error_text = str(exc)
                self.processes.unregister(job_id)
                decision = self._apply_retry_decision(
                    job_id, error_text, attempt, remote_task_id=job.get("remote_task_id"), succeeded=0,
                )
                if decision["can_retry"]:
                    with self.lock:
                        job.update(
                            status=job_center.QUEUED,
                            error=error_text[:1000],
                            queue_reason=f"第 {attempt + 1} 次尝试准备中",
                            updated_at=now_iso(),
                        )
                        self._persist_job_state()
                    return {"terminal": False, "delay": decision["delay_seconds"]}
                try:
                    finish({"failed": batch["count"], "failures": [{"error": error_text}]}, job_center.FAILED, error_text)
                except OSError:
                    self._set_job_fields(
                        job_id, status=job_center.FAILED, updated_at=now_iso(),
                        completed_at=now_iso(), error=error_text[:1000],
                    )
                return {"terminal": True}
        finally:
            release()

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            current = copy.deepcopy(self.jobs[job_id]) if job_id in self.jobs else None
        return current or self.gallery.historical_job(job_id)

    @staticmethod
    def _poll_version(job: dict[str, Any]) -> str:
        # Ignore log timestamps and elapsed time. Only visible changes need a new payload.
        fields = ("status", "started_at", "completed_at", "queue_reason", "attempts", "error",
                  "warning", "remote_task_id", "remote_status", "saving", "save_failed")
        state = [job.get(k) for k in fields]
        result = job.get("result") or {}
        for key in ("images", "videos"):
            state.append([(item.get("url"), item.get("remote_url"), item.get("output"))
                          for item in result.get(key) or []])
        if job.get("media_type") == "video":
            for line in reversed(job.get("progress") or []):
                match = re.search(r"^\[downloading\]|progress=\d+(?:\.\d+)?%", str(line))
                if match:
                    state.append(match.group())
                    break
        return hashlib.blake2s(json.dumps(state).encode(), digest_size=8).hexdigest()

    def poll(self, ids: str) -> dict[str, Any]:
        parts = ids.split(",")
        if len(parts) > 50 or any(
            not re.fullmatch(r"[A-Za-z0-9_-]{1,80}(?::[0-9a-f]{16})?", part) for part in parts
        ):
            raise ValueError("每次须查询 1–50 个有效任务")
        versions = {}
        items = []
        with self.lock:
            for part in parts:
                jid, _, known = part.partition(":")
                job = self.jobs.get(jid)
                if job is None or jid in versions:
                    continue
                versions[jid] = self._poll_version(job)
                if versions[jid] != known:
                    items.append(copy.deepcopy(job))
        return {"items": items, "versions": versions}

    def _summary(self, job: dict[str, Any]) -> dict[str, Any]:
        result = job.get("result") or {}
        media_type = clean(job.get("media_type") or result.get("media_type")) or ("video" if result.get("videos") else "image")
        images = result.get("images") or []
        videos = result.get("videos") or []
        thumbnail_url = next((clean(image.get("url")) for image in images if clean(image.get("url"))), "")
        video_url = next((clean(video.get("url")) for video in videos if clean(video.get("url"))), "")
        status = job_center.normalize_status(job.get("status")) or job_center.QUEUED
        progress = job_center.estimate_progress({**job, "status": status})
        error_text = clean(job.get("error"))
        error_kind = clean(job.get("error_kind")) or (job_center.classify_error(error_text)["kind"] if error_text else "")
        retryable = bool(job.get("retryable"))
        return {
            "id": job.get("id", ""),
            "media_type": media_type,
            "project_id": clean(job.get("project_id")) or "default",
            "name": job.get("name", ""),
            "status": status,
            "status_label": "正在保存" if job.get("saving") else job_center.status_label(status),
            "saving": bool(job.get("saving")),
            "save_failed": bool(job.get("save_failed")),
            "status_hint": job_center.status_hint(status),
            "created_at": job.get("created_at", ""),
            "started_at": job.get("started_at", ""),
            "updated_at": job.get("updated_at") or job.get("completed_at") or job.get("created_at", ""),
            "completed_at": job.get("completed_at", ""),
            "duration_seconds": result.get("duration_seconds") or job_center.duration_seconds({**job, "status": status}),
            "progress": progress,
            "queue_reason": clean(job.get("queue_reason")),
            "attempts": _nonnegative_int(job.get("attempts"), 1) or 1,
            "max_attempts": _nonnegative_int(job.get("max_attempts"), self.retry_policy.max_attempts) or self.retry_policy.max_attempts,
            "error_kind": error_kind,
            "error_label": job_center.error_kind_label(error_kind) if error_kind else "",
            "retryable": retryable,
            "resumable": bool(job.get("resumable")),
            "can_cancel": job_center.can_cancel(status),
            "can_retry": (
                not job_center.is_active(status)
                and status != job_center.COMPLETED
                and bool(job.get("retried_to")) is False
            ),
            "retried_to": clean(job.get("retried_to")),
            "workflow_id": clean(job.get("workflow_id")),
            "workflow_step": clean(job.get("workflow_step")),
            "model": job.get("model", ""),
            "prompt": clean(job.get("prompt"))[:140],
            "full_prompt": str(job.get("prompt") or ""),
            "connection_id": job.get("connection_id", ""),
            "connection_name": job.get("connection_name", ""),
            "submitted_aspect_ratio": clean(job.get("submitted_aspect_ratio") or job.get("aspect_ratio")),
            "submitted_image_size": clean(job.get("submitted_image_size") or job.get("image_size")),
            "reference_count": int(job.get("reference_count") or len(job.get("references") or job.get("reference_files") or [])),
            "count": result.get("requested", job.get("count", 1)),
            "concurrency": job.get("concurrency", 1),
            "succeeded": result.get("succeeded", 0),
            "failed": result.get("failed", 0),
            "thumbnail_url": thumbnail_url,
            "video_url": video_url,
            **({k: job[k] for k in ("remote_status", "remote_task_id", "usage") if k in job} if job.get("model") == "happywan" else {}),
            **({k: job[k] for k in ("remote_status", "remote_task_id", "usage", "jm_video_url", "last_frame_url", "draft", "upgrade_expires_at") if k in job} if sdj_video.is_json_model(job.get("model")) else {}),
            **({k: job[k] for k in ("remote_status", "remote_task_id", "usage", "warning") if k in job} if h3_video.is_h3_model(job.get("model")) else {}),
            "error": error_text[:240],
        }

    def all_jobs(self) -> list[dict[str, Any]]:
        """Every job record we can still see: live table + persisted manifests."""
        merged = {job["id"]: job for job in self.gallery.historical_jobs() if isinstance(job, dict) and job.get("id")}
        with self.lock:
            merged.update({job_id: copy.deepcopy(job) for job_id, job in self.jobs.items()})
        return list(merged.values())

    def history(
        self,
        limit: int = 50,
        media_type: str = "all",
        project_id: str = "all",
        status: str = "all",
        keyword: str = "",
        offset: int = 0,
    ) -> dict[str, Any]:
        """Task-center listing with status / media / project / keyword filters."""
        if not 1 <= limit <= 100:
            raise ValueError("history limit must be 1-100")
        if not 0 <= offset <= 100_000:
            raise ValueError("history offset must be 0-100000")
        merged = {job["id"]: job for job in self.gallery.historical_jobs()}
        with self.lock:
            merged.update({job_id: copy.deepcopy(job) for job_id, job in self.jobs.items()})
        jobs = sorted(merged.values(), key=lambda job: str(job.get("updated_at") or job.get("created_at", "")), reverse=True)
        summaries = [self._summary(job) for job in jobs]
        if media_type in {"image", "video"}:
            summaries = [item for item in summaries if item.get("media_type") == media_type]
        if project_id and project_id != "all":
            summaries = [item for item in summaries if (item.get("project_id") or "default") == project_id]
        wanted_status = clean(status).lower()
        if wanted_status and wanted_status != "all":
            if wanted_status == "active":
                summaries = [item for item in summaries if job_center.is_active(item.get("status"))]
            else:
                canonical = job_center.normalize_status(wanted_status)
                summaries = [item for item in summaries if item.get("status") == canonical]
        needle = clean(keyword).lower()
        if needle:
            summaries = [
                item
                for item in summaries
                if needle in str(item.get("name") or "").lower()
                or needle in str(item.get("full_prompt") or "").lower()
                or needle in str(item.get("model") or "").lower()
                or needle in str(item.get("connection_name") or "").lower()
            ]
        counts = {status_id: 0 for status_id in job_center.ALL_STATUSES}
        for item in summaries:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        window = summaries[offset : offset + limit]
        return {
            "items": window,
            "total": len(summaries),
            "offset": offset,
            "limit": limit,
            "counts": counts,
            "active": sum(counts[s] for s in job_center.ACTIVE_STATUSES),
        }

    def delete_history(self, job_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
            raise ValueError("invalid job id")
        with self.lock:
            current = self.jobs.get(job_id)
            if current and job_center.is_active(current.get("status")):
                raise ValueError("生成中的任务不能删除")
            removed = self.jobs.pop(job_id, None) is not None
            if removed:
                self._persist_job_state()
        self._drop_retry_spec(job_id)
        hidden = self.gallery.hide_job_history(job_id)
        if not removed and not hidden:
            raise ValueError("任务不存在")
        return {"id": job_id, "deleted": True, "images_preserved": True}


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        library: Library,
        settings: Settings,
        gallery: Gallery,
        jobs: Jobs,
        token: str,
        storage_state: dict[str, object],
        *,
        auth_db: AuthDB | None = None,
        workspace_manager: UserWorkspaceManager | None = None,
        allow_any_host: bool = False,
    ):
        super().__init__(address, Handler)
        self.library, self.settings, self.gallery, self.jobs, self.token = library, settings, gallery, jobs, token
        self.auth_db = auth_db
        self.workspace_manager = workspace_manager
        self.allow_any_host = allow_any_host
        self.ephemeral_refs = getattr(jobs, "ephemeral_refs", None) or EphemeralRefStore()
        jobs.ephemeral_refs = self.ephemeral_refs
        self.storage_lock = threading.RLock()
        self.storage_source = str(storage_state["source"])
        self.storage_locked = bool(storage_state["locked"])
        self.default_output_dir = Path(storage_state["default_path"]).resolve()
        self.agent = AgentManager(
            self.gallery.output_dir,
            dispatch_job=self.create_job,
            list_assets=lambda mtype, limit: self.gallery.recent_assets(mtype, limit),
            resolve_chat_connection=lambda cid, model: self.settings.resolve(cid, target_model=model),
            default_image_model=self._preferred_image_model,
            default_video_model=self._preferred_video_model,
            available_image_models=lambda: self.settings.snapshot().get("keyring", {}).get("image_models") or [],
            available_video_models=lambda: self.settings.snapshot().get("keyring", {}).get("video_models") or [],
            resolve_asset_vision=self._resolve_asset_vision,
            resolve_asset_path=self._resolve_asset_path,
            search_prompts=self._search_prompts_for_agent,
            cli_agent_paths=self.settings.cli_agent_paths,
        )
        self.workflows = self._build_workflows()
        self.apply_job_runtime_limits()

    def _build_workflows(self) -> workflow_store.WorkflowStore:
        return workflow_store.WorkflowStore(
            self.gallery,
            job_lookup=self.jobs.get,
            create_job=self.create_job,
            asset_lookup=self.gallery.get_asset,
            archive_assets=lambda ids, project_id: self.gallery.action(
                {"action": "move_project", "ids": list(ids), "project_id": project_id}
            ),
            active_project_id=lambda: self.gallery.active_project_id() or "default",
        )

    def _resolve_asset_path(self, asset_id: str) -> Path | None:
        asset = self.gallery.get_asset(clean(asset_id))
        if not asset:
            return None
        p = asset.get("path")
        return p if isinstance(p, Path) and p.is_file() else None

    def _search_prompts_for_agent(self, keyword: str, category: str, limit: int) -> list[dict[str, Any]]:
        lim = max(1, min(8, int(limit or 5)))
        kw = clean(keyword)
        cat = clean(category)
        if cat.lower() == "all":
            cat = ""
        page = self.library.page(0, lim, kw, "", cat)
        items = page.get("items") or []
        if not items and cat:
            page = self.library.page(0, lim, f"{kw} {cat}".strip(), "", "")
            items = page.get("items") or []
        return [
            {
                "id": str(it.get("id") or ""),
                "title": str(it.get("title") or ""),
                "category": str(it.get("category") or ""),
                "source_name": str(it.get("source_name") or ""),
                "image_model": str(it.get("image_model") or ""),
                "prompt": str(it.get("prompt") or "")[:1800],
            }
            for it in items
        ]

    def _resolve_asset_vision(self, asset_id: str) -> tuple[str, str] | None:
        asset = self.gallery.get_asset(clean(asset_id))
        if not asset or asset.get("media_type") != "image":
            return None
        try:
            raw = asset["path"].read_bytes()
            if not raw or len(raw) > 8 * 1024 * 1024:
                return None
            mime = image_mime(raw, "image/png")
            if mime == "application/octet-stream":
                return None
            return mime, base64.b64encode(raw).decode("ascii")
        except OSError:
            return None

    def _preferred_image_model(self) -> str:
        snap = self.settings.snapshot()
        imgs = snap.get("keyring", {}).get("image_models") or []
        return DEFAULT_MODEL if DEFAULT_MODEL in imgs or not imgs else imgs[0]

    def _preferred_video_model(self) -> str:
        snap = self.settings.snapshot()
        vids = snap.get("keyring", {}).get("video_models") or []
        for candidate in ("seedance2.5", "seedance2.5-flash", "seedance2.0", "wan-3.0"):
            if candidate in vids:
                return candidate
        return vids[0] if vids else "seedance2.5"

    def catalog_snapshot(self, *, base_url: str | None = None, force: bool = False, settings: Any = None) -> dict[str, Any]:
        active_settings = settings or self.settings
        snapshot = active_settings.snapshot()
        target_base = validate_base_url(base_url or snapshot.get("base_url") or DEFAULT_BASE_URL)
        allowed = {DEFAULT_BASE_URL, *(c["base_url"] for c in snapshot["connections"] if c.get("readonly"))}
        if target_base not in allowed:
            raise ValueError("模型目录只支持工作台接口和管理员配置的连接")
        catalog = sync_pricing_catalog(target_base, force=force)
        return {
            "base_url": catalog.get("base_url", target_base),
            "fetched_at": catalog.get("fetched_at", 0),
            "groups": catalog.get("groups", {}),
            "group_ratios": catalog.get("group_ratios", {}),
            "models": list((catalog.get("models") or {}).values()),
            "video_specs": BUILTIN_VIDEO_SPECS,
        }

    def storage_snapshot(self) -> dict[str, Any]:
        stats = self.gallery.storage_stats()
        return {
            "output_dir": str(self.gallery.output_dir),
            "default_output_dir": str(self.default_output_dir),
            "source": self.storage_source,
            "locked": self.storage_locked,
            **stats,
        }

    def create_job(self, payload: dict[str, Any], request_headers: dict[str, str] | None = None) -> dict[str, Any]:
        with self.storage_lock:
            self.apply_job_runtime_limits()
            return self.jobs.create(payload, request_headers=request_headers)

    def apply_job_runtime_limits(self) -> None:
        """Local single-user mode reads the same task-center knobs managed mode uses."""
        if self.auth_db is None:
            return
        try:
            cfg = self.auth_db.get_system_settings()
        except Exception:  # noqa: BLE001 - settings must never block a submission
            return
        self.jobs.apply_runtime_limits({
            "max_total": cfg.get("max_job_concurrency"),
            "max_per_model": cfg.get("max_model_concurrency"),
            "max_per_connection": cfg.get("max_connection_concurrency"),
        })
        try:
            self.jobs.retry_policy.max_attempts = max(
                1, min(10, int(cfg.get("job_retry_max_attempts", 3) or 3))
            )
        except (TypeError, ValueError):
            pass

    def change_output_dir(self, value: object = None, reset: bool = False) -> dict[str, Any]:
        with self.storage_lock:
            if self.storage_locked:
                label = "KLONG_OUTPUT_DIR" if self.storage_source == "environment" else "--output-dir"
                raise ValueError(f"作品库位置由 {label} 控制，请修改启动配置后重启")
            if self.jobs.has_active_jobs():
                raise ValueError("有任务正在生成，完成后才能切换作品库位置")
            target = validate_output_directory(self.default_output_dir if reset else value)
            self.settings.set_output_dir(None if reset else target)
            self.gallery = Gallery(target)
            self.jobs = Jobs(self.gallery, self.settings, ephemeral_refs=self.ephemeral_refs)
            self.workflows = self._build_workflows()
            self.agent.set_output_dir(target)
            self.storage_source = "default" if reset else "saved"
            return self.storage_snapshot()


SCANNER_PROBE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\.|$)|\.git(?:/|$)|\.svn(?:/|$)|wp-admin|wp-login\.php|phpinfo|phpmyadmin|admin\.php)|(?:\.(?:db|sqlite3?|key|pem|bak)$)",
    re.IGNORECASE,
)
BAD_BOT_UA_RE = re.compile(
    r"(?:sqlmap|nikto|nmap|masscan|dirbuster|gobuster|nuclei|wpscan|acunetix|scrapy|hydra|burpsuite)",
    re.IGNORECASE,
)
DEFAULT_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' blob: https:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; "
    "connect-src 'self' https:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


class Handler(BaseHTTPRequestHandler):
    server: AppServer
    server_version = "XiaoAnStudio"
    sys_version = ""

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[studio] {self.address_string()} {fmt % args}", file=sys.stderr)

    def end_headers(self) -> None:
        raw_headers = b"".join(getattr(self, "_headers_buffer", []))
        lower_headers = raw_headers.lower()
        if b"x-content-type-options:" not in lower_headers:
            self.send_header("X-Content-Type-Options", "nosniff")
        if b"x-frame-options:" not in lower_headers:
            self.send_header("X-Frame-Options", "DENY")
        if b"referrer-policy:" not in lower_headers:
            self.send_header("Referrer-Policy", "no-referrer")
        if b"x-robots-tag:" not in lower_headers:
            self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        if b"content-security-policy:" not in lower_headers:
            self.send_header("Content-Security-Policy", DEFAULT_CSP)
        if self._is_https_request() and b"strict-transport-security:" not in lower_headers:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        super().end_headers()

    def _client_ip(self) -> str:
        peer = clean(self.client_address[0] if self.client_address else "")
        if peer in {"127.0.0.1", "::1", "::ffff:127.0.0.1"} or self.server.allow_any_host:
            for hdr in ("CF-Connecting-IP", "X-Real-IP"):
                val = clean(self.headers.get(hdr))
                if val:
                    return val[:64]
            xff = clean(self.headers.get("X-Forwarded-For"))
            if xff:
                return clean(xff.split(",", 1)[0])[:64]
        return peer[:64]

    def _is_https_request(self) -> bool:
        proto = clean(self.headers.get("X-Forwarded-Proto")).lower()
        if proto == "https":
            return True
        pub_base = resolve_public_base_url({}, os.environ.get("XIAOAN_PUBLIC_BASE_URL") or os.environ.get("KLONG_PUBLIC_BASE_URL", ""))
        return bool(pub_base and pub_base.startswith("https://"))

    def _is_scanner_probe(self, path: str) -> bool:
        return bool(SCANNER_PROBE_RE.search(path))

    def _is_blocked_user_agent(self) -> bool:
        ua = clean(self.headers.get("User-Agent"))
        return bool(ua and BAD_BOT_UA_RE.search(ua))

    def _is_cross_site_api_get(self, path: str) -> bool:
        if not path.startswith("/api/") or path.startswith("/api/public-ref/"):
            return False
        sec_site = clean(self.headers.get("Sec-Fetch-Site")).lower()
        return sec_site == "cross-site"

    @classmethod
    def _sanitize_job_for_client(cls, obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k == "output" and isinstance(v, str) and ("/" in v or "\\" in v):
                    out[k] = Path(v).name
                else:
                    out[k] = cls._sanitize_job_for_client(v)
            return out
        if isinstance(obj, list):
            return [cls._sanitize_job_for_client(item) for item in obj]
        return obj

    def _is_enum_locked(self, session: dict[str, Any] | None) -> bool:
        db = self.server.auth_db
        if db is None or not session:
            return False
        _, lock_secs = db.rate_limiter.failure_state(f"enum-miss:{session['user']['id']}")
        return lock_secs > 0

    def _record_enum_miss(self, session: dict[str, Any] | None, client_ip: str, resource: str) -> bool:
        db = self.server.auth_db
        if db is None or not session:
            return False
        uid = session["user"]["id"]
        cnt, lock_secs = db.rate_limiter.record_failure(f"enum-miss:{uid}", max_free_attempts=25)
        if lock_secs > 0:
            db.log_audit(
                uid,
                session["user"]["username"],
                "security.enum_blocked",
                resource,
                client_ip,
                {"misses": cnt, "lock_seconds": lock_secs},
            )
            return True
        return False

    def _read_cookie(self, name: str) -> str:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return ""
        for part in raw_cookie.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k.strip() == name:
                return v.strip().strip('"')
        return ""

    def _session_token_from_cookie(self) -> str:
        return self._read_cookie("xiaoan_session")

    def _session_cookie_header(self, token: str, *, clear: bool = False) -> str:
        secure = "; Secure" if self._is_https_request() else ""
        if clear:
            return f"xiaoan_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT{secure}"
        return f"xiaoan_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={AuthDB.SESSION_TTL_SECONDS}{secure}"

    def _oauth_link_ticket(self) -> str:
        return self._read_cookie("xiaoan_oauth_link")

    def _oauth_link_cookie(self, ticket: str = "") -> str:
        secure = "; Secure" if self._is_https_request() else ""
        ttl = AuthDB.OAUTH_LINK_TTL if ticket else 0
        return f"xiaoan_oauth_link={ticket}; Path=/api/auth/; HttpOnly; SameSite=Lax; Max-Age={ttl}{secure}"

    def _oauth_state_cookie_from_headers(self) -> str:
        return self._read_cookie("xiaoan_oauth_state")

    def _oauth_state_cookie_header(self, raw_state: str, *, clear: bool = False) -> str:
        secure = "; Secure" if self._is_https_request() else ""
        if clear:
            return f"xiaoan_oauth_state=; Path=/api/auth/oauth/; HttpOnly; SameSite=Lax; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT{secure}"
        return f"xiaoan_oauth_state={raw_state}; Path=/api/auth/oauth/; HttpOnly; SameSite=Lax; Max-Age=300{secure}"

    def _oauth_redirect_uri(self) -> str:
        pub = resolve_public_base_url({}, os.environ.get("XIAOAN_PUBLIC_BASE_URL") or os.environ.get("KLONG_PUBLIC_BASE_URL", ""))
        if pub:
            return f"{pub.rstrip('/')}/api/auth/oauth/callback"
        scheme = "https" if self._is_https_request() else "http"
        host = clean(self.headers.get("X-Forwarded-Host") or self.headers.get("Host")) or "127.0.0.1:8765"
        return f"{scheme}://{host}/api/auth/oauth/callback"

    def _redirect_response(self, location: str, *, cookies: list[str] | None = None) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store, private")
        for ck in (cookies or []):
            if ck:
                self.send_header("Set-Cookie", ck)
        self.end_headers()

    def _with_oauth_access_token(self, db: AuthDB, user_id: str, fn: Any) -> Any:
        cfg = db.get_oauth_config(include_secret=True)
        if not cfg.get("oauth_enabled"):
            raise ValueError("管理员尚未启用主站 OAuth 授权功能")
        endpoints = cfg["derived_endpoints"]
        ident = db.get_user_oauth_identity(user_id, include_tokens=True)
        if not ident or not ident.get("access_token"):
            raise ValueError("当前账号尚未绑定主站 OAuth，请先授权绑定")
        access_tok = ident["access_token"]
        if ident["token_expires_at"] <= time.time() + 60 and ident.get("refresh_token"):
            ref_res = refresh_oauth_token(
                token_url=endpoints["token_url"],
                client_id=cfg["oauth_client_id"],
                client_secret=cfg.get("oauth_client_secret", ""),
                refresh_token=ident["refresh_token"],
            )
            access_tok = str(ref_res["access_token"])
            db.update_user_oauth_tokens(
                user_id,
                access_token=access_tok,
                refresh_token=str(ref_res.get("refresh_token") or ""),
                expires_in=int(ref_res.get("expires_in") or 86400),
            )
        try:
            return fn(access_tok, endpoints, cfg)
        except OAuthRemoteError as exc:
            if exc.status == 401 and ident.get("refresh_token"):
                ref_res = refresh_oauth_token(
                    token_url=endpoints["token_url"],
                    client_id=cfg["oauth_client_id"],
                    client_secret=cfg.get("oauth_client_secret", ""),
                    refresh_token=ident["refresh_token"],
                )
                new_tok = str(ref_res["access_token"])
                db.update_user_oauth_tokens(
                    user_id,
                    access_token=new_tok,
                    refresh_token=str(ref_res.get("refresh_token") or ""),
                    expires_in=int(ref_res.get("expires_in") or 86400),
                )
                return fn(new_tok, endpoints, cfg)
            raise

    def _current_session(self) -> dict[str, Any] | None:
        if self.server.auth_db is None:
            return None
        token = self._session_token_from_cookie()
        return self.server.auth_db.get_session(token) if token else None

    def _workspace(self, session: dict[str, Any] | None) -> Any:
        if self.server.auth_db is not None and self.server.workspace_manager is not None and session:
            return self.server.workspace_manager.for_user(session["user"]["id"])
        return self.server

    def _audio_store(self, ws: Any) -> xiaoan_tts.AudioJobStore:
        store = getattr(ws, "_audio_store_instance", None)
        if store is None:
            audio_dir = Path(ws.gallery.output_dir) / "audio"
            store = xiaoan_tts.AudioJobStore(audio_dir)
            setattr(ws, "_audio_store_instance", store)
        return store

    def _audio_retention_days(self, session: dict[str, Any] | None) -> int | None:
        if self.server.auth_db is None or not session:
            return None
        user = session.get("user") or {}
        if user.get("role") == "admin":
            return None
        try:
            days = int(user.get("retention_days") or 2)
            return days if days > 0 else 2
        except (TypeError, ValueError):
            return 2

    def _check_origin_for_write(self) -> bool:
        sec_site = clean(self.headers.get("Sec-Fetch-Site")).lower()
        if sec_site and sec_site not in {"same-origin", "none"}:
            return False
        origin = clean(self.headers.get("Origin"))
        if origin:
            o_host = (urlparse(origin).hostname or "").strip("[]").lower()
            req_host = clean(self.headers.get("X-Forwarded-Host") or self.headers.get("Host")).split(":", 1)[0].strip("[]").lower()
            if req_host and o_host and o_host != req_host:
                return False
        return True

    def allowed_host(self) -> bool:
        if self.server.allow_any_host:
            return True
        host = self.headers.get("Host", "").split(":", 1)[0].strip("[]").lower()
        if host in {"127.0.0.1", "localhost", "::1"}:
            return True
        pub_base = resolve_public_base_url({}, os.environ.get("XIAOAN_PUBLIC_BASE_URL") or os.environ.get("KLONG_PUBLIC_BASE_URL", ""))
        if pub_base:
            pub_host = urlparse(pub_base).hostname or ""
            return bool(pub_host and host == pub_host.lower())
        return False

    def public_ref_response(self, token_with_ext: str, *, head_only: bool = False) -> None:
        db = self.server.auth_db
        client_ip = self._client_ip()
        if db is not None:
            _, lock_secs = db.rate_limiter.failure_state(f"public-ref-miss:{client_ip}")
            if lock_secs > 0:
                self.send_error(HTTPStatus.TOO_MANY_REQUESTS, "too many invalid reference lookups")
                return
        item = self.server.ephemeral_refs.fetch(token_with_ext, consume=not head_only)
        if not item:
            if db is not None:
                _, lock_secs = db.rate_limiter.record_failure(f"public-ref-miss:{client_ip}", max_free_attempts=30)
                if lock_secs > 0:
                    self.send_error(HTTPStatus.TOO_MANY_REQUESTS, "too many invalid reference lookups")
                    return
            self.send_error(HTTPStatus.NOT_FOUND, "reference not found")
            return
        data, mime = item
        total = len(data)
        range_hdr = self.headers.get("Range", "").strip()
        if range_hdr and not head_only:
            byte_range = parse_byte_range(range_hdr, total)
            if byte_range is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store, private, max-age=0")
                self.send_header("X-Robots-Tag", "noindex, nofollow")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                return
            start, end = byte_range
            chunk = data[start : end + 1]
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Cache-Control", "no-store, private, max-age=0")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(chunk)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total))
        self.send_header("Cache-Control", "no-store, private, max-age=0")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        parsed_path = urlparse(self.path)
        if self._is_blocked_user_agent() or self._is_scanner_probe(parsed_path.path):
            self.send_error(HTTPStatus.FORBIDDEN); return
        if parsed_path.path.startswith("/api/public-ref/"):
            token_part = parsed_path.path[len("/api/public-ref/"):]
            self.public_ref_response(token_part, head_only=True)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def json_response(self, payload: object, status: int = 200, *, set_cookie: str | list[str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, private")
        if set_cookie:
            for cookie in ([set_cookie] if isinstance(set_cookie, str) else set_cookie):
                self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _serve_raw_media_file(self, target: Path, download: bool = False) -> None:
        size = target.stat().st_size
        with target.open("rb") as handle:
            guessed = mimetypes.guess_type(target.name)[0] or ("video/mp4" if target.suffix.lower() == ".mp4" else "")
            mime = media_mime(handle.read(64), guessed)
            if mime == "application/octet-stream":
                raise ValueError("unsupported media format")

            range_header = self.headers.get("Range", "")
            start, end = 0, size - 1
            is_partial = False
            if range_header.startswith("bytes=") and not download and size > 0:
                match = re.match(r"bytes=(\d*)-(\d*)", range_header)
                if match:
                    s_raw, e_raw = match.groups()
                    if not s_raw and e_raw:
                        suffix_len = int(e_raw)
                        if suffix_len > 0:
                            start = max(0, size - suffix_len)
                            end = size - 1
                            is_partial = True
                    elif s_raw:
                        start = min(size - 1, int(s_raw))
                        if e_raw:
                            end = min(size - 1, int(e_raw))
                        if start <= end:
                            is_partial = True

            length = max(0, end - start + 1) if size > 0 else 0
            handle.seek(start)
            self.send_response(HTTPStatus.PARTIAL_CONTENT if is_partial else HTTPStatus.OK)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            if is_partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            if self.server.auth_db is not None:
                self.send_header("Cache-Control", "private, no-store, max-age=0")
                self.send_header("Vary", "Cookie")
            else:
                self.send_header("Cache-Control", "private, max-age=86400")
            if mime == "image/svg+xml":
                self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            if download:
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", target.name) or "media"
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.end_headers()

            remaining = length
            while remaining > 0:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def cover_response(self, item_id: str, variant: str = "full") -> None:
        loaded = self.server.library.get_cover_file(item_id, variant=variant)
        if not loaded:
            self.send_error(HTTPStatus.NOT_FOUND, "prompt cover not found")
            return
        payload, mime = loaded
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "private, max-age=86400")
        if self.server.auth_db is not None:
            self.send_header("Vary", "Cookie")
        self.end_headers()
        self.wfile.write(payload)

    def preview_response(self, item_id: str) -> None:
        item = self.server.library.get(item_id)
        if not item:
            self.send_error(HTTPStatus.NOT_FOUND, "prompt not found")
            return
        preview_url = clean(item.get("preview"))
        if not preview_url:
            self.send_error(HTTPStatus.NOT_FOUND, "prompt has no preview")
            return

        cache_key = hashlib.sha256(f"{item_id}\n{preview_url}".encode()).hexdigest()
        cache_path = PREVIEW_CACHE_DIR / f"{cache_key}.img"
        try:
            if cache_path.is_file():
                payload = cache_path.read_bytes()
            else:
                validate_public_https_url(preview_url)
                request = Request(
                    preview_url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
                        "Accept": "image/avif,image/webp,image/png,image/jpeg,image/gif;q=0.9,*/*;q=0.1",
                    },
                )
                opener = build_opener(PublicHttpsRedirectHandler(), seedream._ResilientHTTPSHandler())
                with opener.open(request, timeout=SOURCE_TIMEOUT) as response:
                    validate_public_https_url(response.geturl())
                    fallback_mime = response.headers.get_content_type()
                    payload = response.read(MAX_PREVIEW_BYTES + 1)
                if len(payload) > MAX_PREVIEW_BYTES:
                    raise ValueError("preview image exceeds 12 MiB")
                if image_mime(payload, fallback_mime) == "application/octet-stream":
                    raise ValueError("preview response is not a supported image")
                PREVIEW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                temporary_path = PREVIEW_CACHE_DIR / f".{cache_key}.{secrets.token_hex(4)}.tmp"
                temporary_path.write_bytes(payload)
                try:
                    temporary_path.replace(cache_path)
                finally:
                    temporary_path.unlink(missing_ok=True)

            mime = image_mime(payload)
            if mime == "application/octet-stream":
                raise ValueError("cached preview is not a supported image")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "private, max-age=86400")
            if self.server.auth_db is not None:
                self.send_header("Vary", "Cookie")
            self.end_headers()
            self.wfile.write(payload)
        except (OSError, ValueError, HTTPError, URLError, socket.gaierror):
            self.send_error(HTTPStatus.BAD_GATEWAY, "preview unavailable")

    @staticmethod
    def _trim_thumb_cache(directory: Path) -> None:
        try:
            entries = [item for item in directory.glob("*.webp") if item.is_file()]
        except OSError:
            return
        if len(entries) <= THUMB_MAX_CACHE_FILES:
            return
        stamps: list[tuple[float, Path]] = []
        for item in entries:
            try:
                stamps.append((item.stat().st_mtime, item))
            except OSError:
                continue
        stamps.sort(key=lambda pair: pair[0])
        for _, stale in stamps[: max(0, len(stamps) - THUMB_MAX_CACHE_FILES)]:
            try:
                stale.unlink()
            except OSError:
                pass

    def gallery_thumb_response(self, gallery: Gallery, image_id: str, width: int) -> None:
        """作品墙用的缩略图：把 20–35 MB 的原图缩成几十 KB 的 WebP。"""
        target = gallery.resolve_image(image_id)
        if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
            self._serve_raw_media_file(target)
            return
        clamped = max(120, min(THUMB_MAX_WIDTH, int(width or THUMB_DEFAULT_WIDTH)))
        cache_path = gallery.thumb_cache_path(target, clamped)
        payload: bytes | None = None
        try:
            if cache_path.is_file():
                payload = cache_path.read_bytes()
        except OSError:
            payload = None
        if not payload:
            with THUMB_RENDER_LOCK:
                payload = make_thumbnail(target, clamped)
            if payload:
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_bytes(payload)
                    self._trim_thumb_cache(cache_path.parent)
                except OSError:
                    pass
        if not payload:
            self._serve_raw_media_file(target)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/webp")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("Vary", "Cookie")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def gallery_image_response(self, image_id: str, download: bool = False, *, gallery: Gallery | None = None) -> None:
        try:
            target = (gallery or self.server.gallery).resolve_image(image_id)
            self._serve_raw_media_file(target, download=download)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, ValueError):
            self.send_error(HTTPStatus.NOT_FOUND, "media not found")

    def remote_download_response(self, remote_url: str, suggested_name: str) -> None:
        try:
            validate_public_https_url(remote_url)
            pub_base = resolve_public_base_url({}, os.environ.get("XIAOAN_PUBLIC_BASE_URL") or os.environ.get("KLONG_PUBLIC_BASE_URL", ""))
            if pub_base:
                pub_host = (urlparse(pub_base).hostname or "").lower()
                u_parsed = urlparse(remote_url)
                if pub_host and (u_parsed.hostname or "").lower() == pub_host and u_parsed.path.startswith("/api/"):
                    raise ValueError("forbidden internal api target")
            req = Request(
                remote_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126 Safari/537.36",
                    "Accept": "*/*",
                },
            )
            opener = build_opener(PublicHttpsRedirectHandler(), seedream._ResilientHTTPSHandler())
            with opener.open(req, timeout=120) as upstream:
                validate_public_https_url(upstream.geturl())
                content_type = upstream.headers.get_content_type() or "application/octet-stream"
                raw_len = upstream.headers.get("Content-Length", "")
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", suggested_name).strip("-") or "xiaoan-media"
                if "." not in safe_name:
                    ext = ".mp4" if "video" in content_type else (".webp" if "webp" in content_type else (".jpg" if "jpeg" in content_type else ".png"))
                    safe_name += ext
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                if raw_len.isdigit():
                    self.send_header("Content-Length", raw_len)
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                streamed = 0
                max_bytes = 320 * 1024 * 1024
                while True:
                    chunk = upstream.read(512 * 1024)
                    if not chunk:
                        break
                    streamed += len(chunk)
                    if streamed > max_bytes:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, ValueError, HTTPError, URLError, socket.gaierror):
            self.send_error(HTTPStatus.BAD_GATEWAY, "remote download failed")

    def gallery_archive_response(self, payload: dict[str, Any], *, gallery: Gallery | None = None) -> None:
        archive_path: Path | None = None
        try:
            archive_path, count = (gallery or self.server.gallery).archive(payload)
            size = archive_path.stat().st_size
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="xiaoan-studio-{count}.zip"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with archive_path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    self.wfile.write(chunk)
        finally:
            if archive_path:
                archive_path.unlink(missing_ok=True)

    def _require_auth_and_csrf(self) -> tuple[dict[str, Any] | None, Any]:
        db = self.server.auth_db
        if db is None:
            return None, self.server
        session = self._current_session()
        if not session:
            self.json_response({"error": "请先登录后再继续操作", "code": "UNAUTHORIZED"}, HTTPStatus.UNAUTHORIZED)
            return None, None
        return session, self._workspace(session)

    def do_GET(self) -> None:
        parsed_path = urlparse(self.path)
        if self._is_blocked_user_agent() or self._is_scanner_probe(parsed_path.path):
            self.send_error(HTTPStatus.FORBIDDEN); return
        if self._is_cross_site_api_get(parsed_path.path):
            self.json_response({"error": "cross-site request blocked", "code": "FORBIDDEN_ORIGIN"}, HTTPStatus.FORBIDDEN); return
        if parsed_path.path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /\n"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed_path.path.startswith("/api/public-ref/"):
            token_part = parsed_path.path[len("/api/public-ref/"):]
            self.public_ref_response(token_part, head_only=False)
            return
        if not self.allowed_host():
            self.send_error(HTTPStatus.FORBIDDEN); return

        db = self.server.auth_db
        if parsed_path.path == "/api/health":
            self.json_response({
                "ok": True,
                "version": current_version(),
                "mode": "server" if db is not None else "local",
                "auth_required": db is not None,
            })
            return

        if db is not None:
            client_ip = self._client_ip()
            if parsed_path.path == "/api/auth/status":
                q = parse_qs(parsed_path.query)
                hint_user = clean(q.get("username", [""])[0])
                status = db.public_auth_status(client_ip=client_ip, username=hint_user)
                session = self._current_session()
                if session:
                    pending = len(db.list_submissions(status="pending")) if session["user"]["role"] == "admin" else 0
                    status.update({
                        "authenticated": True,
                        "user": session["user"],
                        "csrf_token": session["csrf_token"],
                        "pending_submissions": pending,
                    })
                else:
                    status.update({"authenticated": False, "user": None, "csrf_token": ""})
                    if status["oauth_enabled"]:
                        pending, reason = db.oauth_link_status(self._oauth_link_ticket())
                        status["oauth_pending"] = pending
                        if reason:
                            status["oauth_link_error"] = reason
                self.json_response(status); return

            if parsed_path.path == "/api/auth/captcha":
                if not db.rate_limiter.allow(f"captcha:{client_ip}", 30, 300):
                    self.json_response({"error": "验证码获取过于频繁"}, HTTPStatus.TOO_MANY_REQUESTS); return
                self.json_response(db.captchas.issue()); return

            if parsed_path.path == "/api/auth/oauth/start":
                if not db.rate_limiter.allow(f"oauth-start:{client_ip}", 30, 300):
                    self.json_response({"error": "授权请求过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                q = parse_qs(parsed_path.query)
                action = "bind" if clean(q.get("action", ["login"])[0]).lower() == "bind" else "login"
                cur_sess = self._current_session()
                if action == "bind" and not cur_sess:
                    self.json_response({"error": "请先登录后再绑定主站 OAuth"}, HTTPStatus.UNAUTHORIZED); return
                cfg = db.get_oauth_config(include_secret=True)
                if not cfg["oauth_enabled"] or not cfg["oauth_client_id"] or not cfg["has_client_secret"]:
                    self.json_response({"error": "管理员尚未启用或完整配置主站 OAuth 授权登录"}, HTTPStatus.BAD_REQUEST); return
                endpoints = cfg["derived_endpoints"]
                verifier, challenge = generate_pkce_pair()
                redirect_uri = self._oauth_redirect_uri()
                raw_state = db.create_oauth_state(
                    provider="newapi",
                    action=action,
                    bind_user_id=(cur_sess["user"]["id"] if action == "bind" and cur_sess else ""),
                    code_verifier=verifier,
                    redirect_uri=redirect_uri,
                )
                target_url = build_authorize_url(
                    authorize_url=endpoints["authorize_url"],
                    client_id=cfg["oauth_client_id"],
                    redirect_uri=redirect_uri,
                    state=raw_state,
                    code_challenge=challenge,
                    scopes=cfg["oauth_scopes"],
                )
                db.cancel_oauth_link(self._oauth_link_ticket())
                self._redirect_response(target_url, cookies=[
                    self._oauth_link_cookie(), self._oauth_state_cookie_header(raw_state)
                ])
                return

            if parsed_path.path == "/api/auth/oauth/callback":
                if not db.rate_limiter.allow(f"oauth-cb:{client_ip}", 30, 300):
                    self.json_response({"error": "授权回调请求过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                q = parse_qs(parsed_path.query)
                raw_state = clean(q.get("state", [""])[0])
                code = clean(q.get("code", [""])[0])
                err_code = clean(q.get("error", [""])[0])
                err_desc = clean(q.get("error_description", [""])[0])
                cookie_state = self._oauth_state_cookie_from_headers()
                clear_state_ck = self._oauth_state_cookie_header("", clear=True)
                state_ctx = db.consume_oauth_state(raw_state) if raw_state else None

                if not state_ctx or not cookie_state or not hmac.compare_digest(raw_state, cookie_state):
                    self._redirect_response(
                        f"/#/agent?oauth_error={quote('OAuth 安全状态校验失败或已过期，请重新登录', safe='')}",
                        cookies=[clear_state_ck],
                    )
                    return

                dest_hash = "#/profile" if state_ctx["action"] == "bind" else "#/agent"
                if err_code or not code:
                    msg = err_desc or ("已取消主站 OAuth 授权" if err_code == "access_denied" else (err_code or "授权失败"))
                    self._redirect_response(f"/{dest_hash}?oauth_error={quote(msg, safe='')}", cookies=[clear_state_ck])
                    return

                try:
                    cfg = db.get_oauth_config(include_secret=True)
                    if not cfg["oauth_enabled"] or not cfg["has_client_secret"]:
                        raise ValueError("主站授权登录已关闭")
                    endpoints = cfg["derived_endpoints"]
                    tok_res = exchange_code_for_token(
                        token_url=endpoints["token_url"],
                        client_id=cfg["oauth_client_id"],
                        client_secret=cfg.get("oauth_client_secret", ""),
                        code=code,
                        redirect_uri=state_ctx["redirect_uri"],
                        code_verifier=state_ctx["code_verifier"],
                    )
                    access_tok = str(tok_res["access_token"])
                    uinfo = fetch_oauth_userinfo(endpoints["userinfo_url"], access_tok)
                    quota_snap = None
                    if endpoints.get("quota_url"):
                        try:
                            quota_snap = fetch_oauth_quota(endpoints["quota_url"], access_tok)
                        except Exception:
                            quota_snap = None

                    if state_ctx["action"] == "bind":
                        cur_sess = self._current_session()
                        if not cur_sess or cur_sess["user"]["id"] != state_ctx["bind_user_id"]:
                            raise ValueError("当前登录会话与发起绑定的账号不一致，请重新操作")
                        db.complete_oauth_login_or_bind(
                            provider=state_ctx["provider"],
                            action="bind",
                            bind_user_id=cur_sess["user"]["id"],
                            userinfo=uinfo,
                            token_payload=tok_res,
                            quota_snapshot=quota_snap,
                            ip=client_ip,
                        )
                        self._redirect_response("/#/profile?oauth_bound=1", cookies=[clear_state_ck])
                        return

                    ticket = db.prepare_oauth_link(
                        provider=state_ctx["provider"], userinfo=uinfo, token_payload=tok_res,
                        quota_snapshot=quota_snap, cfg=cfg,
                    )
                    if ticket:
                        if self._current_session():
                            db.cancel_oauth_link(ticket)
                            raise ValueError("当前已登录，请从个人资料页发起绑定")
                        self._redirect_response(
                            "/#/agent?oauth_link=1",
                            cookies=[clear_state_ck, self._oauth_link_cookie(ticket)],
                        )
                        return

                    user_obj = db.complete_oauth_login_or_bind(
                        provider=state_ctx["provider"],
                        action="login",
                        bind_user_id="",
                        userinfo=uinfo,
                        token_payload=tok_res,
                        quota_snapshot=quota_snap,
                        ip=client_ip,
                    )
                    new_sess = db.create_session(user_obj["id"], ip=client_ip, user_agent=self.headers.get("User-Agent", ""))
                    self._redirect_response(
                        "/#/agent",
                        cookies=[clear_state_ck, self._session_cookie_header(new_sess["token"])],
                    )
                    return
                except Exception as exc:
                    self._redirect_response(
                        f"/{dest_hash}?oauth_error={quote(str(exc)[:180], safe='')}",
                        cookies=[clear_state_ck],
                    )
                    return

        if parsed_path.path == "/api/token":
            if db is not None:
                session = self._current_session()
                if not session:
                    self.json_response({"error": "unauthorized", "code": "UNAUTHORIZED"}, HTTPStatus.UNAUTHORIZED); return
                self.json_response({"token": session["csrf_token"]}); return
            sec_site = self.headers.get("Sec-Fetch-Site", "").lower()
            origin = self.headers.get("Origin", "").lower()
            if sec_site and sec_site not in {"same-origin", "none"}:
                self.json_response({"error": "cross-site forbidden"}, HTTPStatus.FORBIDDEN); return
            if origin and urlparse(origin).hostname not in {"127.0.0.1", "localhost", "::1"}:
                self.json_response({"error": "origin forbidden"}, HTTPStatus.FORBIDDEN); return
            self.json_response({"token": self.server.token}); return

        if parsed_path.path.startswith("/api/"):
            session: dict[str, Any] | None = None
            ws: Any = self.server
            if db is not None:
                session, ws = self._require_auth_and_csrf()
                if session is None:
                    return
                if not db.rate_limiter.allow(f"api-read:{session['user']['id']}", 360, 60):
                    self.json_response({"error": "请求过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return

            if db is not None and parsed_path.path == "/api/auth/me":
                assert session is not None
                self.json_response({"user": session["user"], "csrf_token": session["csrf_token"]}); return
            if db is not None and parsed_path.path == "/api/auth/sessions":
                assert session is not None
                self.json_response({"sessions": db.list_user_sessions(session["user"]["id"], session["token_hash"])}); return
            if db is not None and parsed_path.path == "/api/user/preferences":
                assert session is not None
                self.json_response(db.get_user_preferences(session["user"]["id"])); return
            if db is not None and parsed_path.path == "/api/user/profile":
                assert session is not None
                self.json_response(db.get_user_profile(session["user"]["id"])); return
            if db is not None and parsed_path.path == "/api/user/avatar":
                assert session is not None
                target = db.get_user_avatar_file(session["user"]["id"])
                if not target:
                    self.send_error(HTTPStatus.NOT_FOUND); return
                self._serve_raw_media_file(target); return
            if db is not None and parsed_path.path == "/api/user/newapi/quota":
                assert session is not None
                q = parse_qs(parsed_path.query)
                force_refresh = q.get("refresh", ["0"])[0] == "1"
                uid = session["user"]["id"]
                ident = db.get_user_oauth_identity(uid, include_tokens=False)
                if not ident:
                    self.json_response({"bound": False, "quota": None}); return
                if force_refresh or not ident.get("quota"):
                    if force_refresh and not db.rate_limiter.allow(f"oauth-quota:{uid}", 30, 60):
                        self.json_response({"error": "主站额度查询过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    try:
                        q_data = self._with_oauth_access_token(
                            db,
                            uid,
                            lambda tok, eps, _cfg: fetch_oauth_quota(eps["quota_url"], tok),
                        )
                        db.update_user_oauth_quota_cache(uid, q_data)
                        self.json_response({"bound": True, "quota": q_data, "updated_at": now_iso()}); return
                    except Exception as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_GATEWAY); return
                self.json_response({"bound": True, "quota": ident["quota"], "updated_at": ident["quota_updated_at"]}); return
            if db is not None and parsed_path.path == "/api/user/newapi/tokens":
                assert session is not None
                uid = session["user"]["id"]
                cfg = db.get_oauth_config(include_secret=False)
                if not cfg.get("oauth_allow_token_sync", True):
                    self.json_response({"error": "管理员暂未开放主站 API Key 拉取功能"}, HTTPStatus.FORBIDDEN); return
                if not db.rate_limiter.allow(f"oauth-tokens:{uid}", 30, 60):
                    self.json_response({"error": "主站密钥列表查询过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                try:
                    remote_items = self._with_oauth_access_token(
                        db,
                        uid,
                        lambda tok, eps, _cfg: fetch_oauth_tokens(eps["tokens_url"], tok),
                    )
                    imported_map = {
                        clean(c.get("remote_token_id")): c
                        for c in db.list_user_connections(uid)
                        if clean(c.get("remote_token_id"))
                    }
                    safe_items = []
                    for it in remote_items:
                        tid = str(it.get("id") or "")
                        if not tid:
                            continue
                        local_conn = imported_map.get(tid)
                        safe_items.append({
                            "id": tid,
                            "name": clean(it.get("name") or f"Token #{tid}"),
                            "masked_key": clean(it.get("masked_key") or it.get("key") or "sk-****"),
                            "status": int(it.get("status") or 0),
                            "remain_quota": int(it.get("remain_quota") or 0),
                            "used_quota": int(it.get("used_quota") or 0),
                            "unlimited_quota": bool(it.get("unlimited_quota")),
                            "expired_time": int(it.get("expired_time") or -1),
                            "group": clean(it.get("group") or ""),
                            "models": clean(it.get("models") or ""),
                            "imported": bool(local_conn),
                            "local_connection_id": local_conn["id"] if local_conn else "",
                        })
                    self.json_response({"items": safe_items}); return
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                except Exception as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_GATEWAY); return

            if db is not None and parsed_path.path == "/api/prompts/submissions":
                assert session is not None
                q = parse_qs(parsed_path.query)
                status_filter = clean(q.get("status", ["all"])[0]) or "all"
                mine_only = q.get("mine", ["0"])[0] == "1"
                uid = None if (session["user"]["role"] == "admin" and not mine_only) else session["user"]["id"]
                self.json_response({"items": db.list_submissions(user_id=uid, status=status_filter)}); return

            if db is not None and parsed_path.path == "/api/prompts/submissions/cover":
                assert session is not None
                if self._is_enum_locked(session):
                    self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                sub_id = clean(parse_qs(parsed_path.query).get("id", [""])[0])
                sub = db.get_submission(sub_id)
                if not sub or (sub["user_id"] != session["user"]["id"] and session["user"]["role"] != "admin"):
                    if self._record_enum_miss(session, client_ip, f"submission-cover:{sub_id}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.send_error(HTTPStatus.NOT_FOUND); return
                target = db.get_submission_cover_file(sub_id)
                if not target:
                    if self._record_enum_miss(session, client_ip, f"submission-cover:{sub_id}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.send_error(HTTPStatus.NOT_FOUND); return
                self._serve_raw_media_file(target); return

            if parsed_path.path.startswith("/api/admin/"):
                if db is None or not session or session["user"]["role"] != "admin":
                    if db is not None and session is not None:
                        if self._record_enum_miss(session, client_ip, parsed_path.path):
                            self.json_response({"error": "越权尝试过多，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.json_response({"error": "需要管理员权限"}, HTTPStatus.FORBIDDEN); return
                q = parse_qs(parsed_path.query)
                if parsed_path.path == "/api/admin/dashboard":
                    self.json_response(db.dashboard_stats()); return
                if parsed_path.path == "/api/admin/users":
                    self.json_response({"items": db.list_users(q.get("keyword", [""])[0], q.get("role", ["all"])[0])}); return
                if parsed_path.path == "/api/admin/invites":
                    self.json_response({"items": db.list_invites()}); return
                if parsed_path.path == "/api/admin/settings":
                    self.json_response(db.get_system_settings()); return
                if parsed_path.path == "/api/admin/cleanup/preview":
                    self.json_response(db.run_cleanup(dry_run=True)); return
                if parsed_path.path == "/api/admin/media":
                    self.json_response(db.list_all_media(
                        user_id=clean(q.get("user_id", [""])[0]),
                        media_type=clean(q.get("media_type", ["all"])[0]) or "all",
                        limit=int(q.get("limit", ["120"])[0]),
                        offset=int(q.get("offset", ["0"])[0]),
                    )); return
                if parsed_path.path == "/api/admin/media/file":
                    uid = clean(q.get("user_id", [""])[0])
                    aid = clean(q.get("id", [""])[0])
                    target = db.resolve_admin_media_file(uid, aid)
                    if not target:
                        self.send_error(HTTPStatus.NOT_FOUND); return
                    self._serve_raw_media_file(target, download=q.get("download", ["0"])[0] == "1"); return
                if parsed_path.path == "/api/admin/audit":
                    self.json_response({"items": db.list_audit_logs(int(q.get("limit", ["100"])[0]))}); return
                if parsed_path.path == "/api/admin/prompts/cover-stats":
                    self.json_response(self.server.library.cover_storage_stats()); return
                if parsed_path.path == "/api/admin/oauth-config":
                    self.json_response(db.get_oauth_config(include_secret=False)); return
                if parsed_path.path == "/api/admin/backup":
                    raw_db = db.backup_database_bytes()
                    db.log_audit(session["user"]["id"], session["user"]["username"], "admin.backup", "studio.db", self._client_ip(), {"bytes": len(raw_db)})
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw_db)))
                    self.send_header("Content-Disposition", 'attachment; filename="xiaoan-studio-backup.db"')
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw_db); return
                self.json_response({"error": "not found"}, 404); return

            if parsed_path.path == "/api/catalog":
                q_params = parse_qs(parsed_path.query)
                try:
                    sites = {validate_base_url(value) for k in address_keys(q_params) for value in q_params[k]}
                    if len(sites) > 1:
                        raise ValueError("模型目录的接口地址不一致")
                    q_force = q_params.get("refresh", ["0"])[0] == "1"
                    self.json_response(self.server.catalog_snapshot(base_url=next(iter(sites), None), force=q_force, settings=ws.settings))
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed_path.path == "/api/system/update":
                if db is None:
                    self.json_response({"error": "在线更新仅允许已登录管理员使用"}, HTTPStatus.FORBIDDEN); return
                update_session = self._current_session()
                if not update_session:
                    self.json_response({"error": "请先登录后再操作", "code": "UNAUTHORIZED"}, HTTPStatus.UNAUTHORIZED); return
                if update_session["user"]["role"] != "admin":
                    self.json_response({"error": "仅管理员可检查和触发在线更新"}, HTTPStatus.FORBIDDEN); return
                try:
                    self.json_response(fetch_latest_tag())
                except Exception as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
                return
            if parsed_path.path == "/api/agent/runtimes":
                force = parse_qs(parsed_path.query).get("refresh", ["0"])[0] == "1"
                self.json_response({
                    "runtimes": ws.agent.list_runtimes(force=force),
                    "setup_prompts": ws.agent.setup_prompts(),
                }); return
            if parsed_path.path == "/api/agent/sessions":
                self.json_response(ws.agent.list_sessions()); return
            if parsed_path.path.startswith("/api/agent/sessions/"):
                if db is not None and self._is_enum_locked(session):
                    self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                sid = parsed_path.path.rsplit("/", 1)[-1]
                sess = ws.agent.get_session(sid)
                if not sess:
                    if db is not None and self._record_enum_miss(session, client_ip, f"agent-session:{sid}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.json_response({"error": "session not found"}, 404); return
                self.json_response(sess); return
            if parsed_path.path == "/api/library":
                self.json_response(self.server.library.snapshot()); return
            if parsed_path.path == "/api/projects":
                self.json_response(ws.gallery.projects_snapshot()); return
            if parsed_path.path == "/api/settings":
                self.json_response(ws.settings.snapshot()); return
            if parsed_path.path == "/api/storage":
                self.json_response(ws.storage_snapshot()); return
            if parsed_path.path == "/api/prompts/export":
                if db is not None and session and session["user"]["role"] != "admin":
                    self.json_response({"error": "仅管理员可导出全站提示词模板"}, HTTPStatus.FORBIDDEN); return
                self.json_response(self.server.library.export_payload()); return
            if parsed_path.path == "/api/prompts/cover":
                q_cover = parse_qs(parsed_path.query)
                item_id = clean(q_cover.get("id", [""])[0])
                variant = clean(q_cover.get("variant", ["full"])[0]).lower()
                if not item_id:
                    self.send_error(HTTPStatus.BAD_REQUEST, "missing prompt id"); return
                self.cover_response(item_id, variant="thumb" if variant == "thumb" else "full"); return
            if parsed_path.path == "/api/prompts":
                if db is not None and session is not None and not db.rate_limiter.allow(f"prompts-read:{session['user']['id']}", 60, 60):
                    self.json_response({"error": "提示词检索过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                query = parse_qs(parsed_path.query)
                try:
                    offset = int(query.get("offset", ["0"])[0])
                    limit = int(query.get("limit", ["24"])[0])
                    page_data = self.server.library.page(
                        offset,
                        limit,
                        query.get("keyword", [""])[0],
                        query.get("source", [""])[0],
                        query.get("category", [""])[0],
                    )
                    self.json_response(page_data)
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed_path.path == "/api/download-remote":
                if db is not None and session is not None and not db.rate_limiter.allow(f"dl-remote:{session['user']['id']}", 20, 60):
                    self.json_response({"error": "远程下载请求过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                query = parse_qs(parsed_path.query)
                remote_u = clean(query.get("url", [""])[0])
                fname = clean(query.get("name", ["xiaoan-media"])[0])
                if not remote_u:
                    self.send_error(HTTPStatus.BAD_REQUEST, "missing url"); return
                self.remote_download_response(remote_u, fname); return
            if parsed_path.path == "/api/preview":
                item_id = clean(parse_qs(parsed_path.query).get("id", [""])[0])
                if not item_id:
                    self.send_error(HTTPStatus.BAD_REQUEST, "missing prompt id"); return
                self.preview_response(item_id); return
            if parsed_path.path == "/api/gallery":
                query = parse_qs(parsed_path.query)
                try:
                    filters = media_tags.parse_filter_request({}, query.get)
                    self.json_response(ws.gallery.page(
                        int(query.get("offset", ["0"])[0]),
                        int(query.get("limit", ["24"])[0]),
                        filters["keyword"],
                        query.get("sort", ["created_desc"])[0],
                        filters["media_type"],
                        filters["project_id"],
                        filters["starred_only"],
                        tags=filters["tags"],
                        tag_mode=filters["tag_mode"],
                        models=filters["models"],
                        created_after=filters["created_after"],
                        created_before=filters["created_before"],
                    ))
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed_path.path == "/api/gallery/facets":
                query = parse_qs(parsed_path.query)
                try:
                    self.json_response(ws.gallery.facets(
                        clean(query.get("media_type", ["all"])[0]) or "all",
                        clean(query.get("project_id", ["all"])[0]) or "all",
                    ))
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed_path.path == "/api/gallery/tags":
                snap = ws.gallery.tags
                self.json_response({
                    "tags": snap.all_tags(),
                    "tagged_count": snap.tagged_count(),
                })
                return
            if parsed_path.path == "/api/gallery/similar":
                query = parse_qs(parsed_path.query)
                try:
                    self.json_response(ws.gallery.similar(
                        clean(query.get("id", [""])[0]),
                        int(query.get("limit", ["12"])[0]),
                    ))
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed_path.path == "/api/gallery/thumb":
                if db is not None and self._is_enum_locked(session):
                    self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                query = parse_qs(parsed_path.query)
                image_id = clean(query.get("id", [""])[0])
                if not image_id:
                    self.send_error(HTTPStatus.BAD_REQUEST, "missing media id"); return
                try:
                    thumb_width = int(query.get("w", [str(THUMB_DEFAULT_WIDTH)])[0])
                except (TypeError, ValueError):
                    thumb_width = THUMB_DEFAULT_WIDTH
                try:
                    self.gallery_thumb_response(ws.gallery, image_id, thumb_width)
                except (BrokenPipeError, ConnectionResetError):
                    return
                except (OSError, ValueError):
                    if db is not None and self._record_enum_miss(session, client_ip, f"gallery-thumb:{image_id[:32]}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.send_error(HTTPStatus.NOT_FOUND, "media not found")
                return
            if parsed_path.path in {"/api/gallery/image", "/api/gallery/media"}:
                if db is not None and self._is_enum_locked(session):
                    self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                query = parse_qs(parsed_path.query)
                image_id = clean(query.get("id", [""])[0])
                if not image_id:
                    self.send_error(HTTPStatus.BAD_REQUEST, "missing media id"); return
                try:
                    target = ws.gallery.resolve_image(image_id)
                except (OSError, ValueError):
                    if db is not None and self._record_enum_miss(session, client_ip, f"gallery-media:{image_id[:32]}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.send_error(HTTPStatus.NOT_FOUND, "media not found"); return
                try:
                    self._serve_raw_media_file(target, download=query.get("download", ["0"])[0] == "1")
                except (BrokenPipeError, ConnectionResetError):
                    return
                except (OSError, ValueError):
                    self.send_error(HTTPStatus.NOT_FOUND, "media not found")
                return
            if parsed_path.path == "/api/jobs":
                query = parse_qs(parsed_path.query)
                try:
                    hist = ws.jobs.history(
                        int(query.get("limit", ["50"])[0]),
                        query.get("media_type", ["all"])[0],
                        query.get("project_id", ["all"])[0],
                        query.get("status", ["all"])[0],
                        query.get("keyword", [""])[0],
                        int(query.get("offset", ["0"])[0]),
                    )
                    if db is not None:
                        hist = self._sanitize_job_for_client(hist)
                    self.json_response(hist)
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed_path.path == "/api/jobs/center":
                snapshot = ws.jobs.task_center_snapshot()
                if db is not None:
                    snapshot = self._sanitize_job_for_client(snapshot)
                self.json_response(snapshot)
                return
            if parsed_path.path == "/api/jobs/center/limits":
                if db is not None and (not session or session["user"]["role"] != "admin"):
                    self.json_response({"error": "仅管理员可修改并发限制"}, HTTPStatus.FORBIDDEN)
                    return
                query = parse_qs(parsed_path.query)
                try:
                    limits = ws.jobs.apply_runtime_limits({
                        "max_total": query.get("max_total", [None])[0],
                        "max_per_model": query.get("max_per_model", [None])[0],
                        "max_per_connection": query.get("max_per_connection", [None])[0],
                    })
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self.json_response({"ok": True, "limits": limits})
                return
            if parsed_path.path.startswith("/api/jobs/"):
                if db is not None and self._is_enum_locked(session):
                    self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                if parsed_path.path == "/api/jobs/poll":
                    ids = parse_qs(parsed_path.query).get("ids", [""])[0]
                    try:
                        changes = ws.jobs.poll(ids)
                    except ValueError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    if db is not None:
                        if any(part.partition(":")[0] not in changes["versions"] for part in ids.split(",")):
                            if self._record_enum_miss(session, client_ip, "job:poll"):
                                self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS)
                                return
                        changes = self._sanitize_job_for_client(changes)
                    self.json_response(changes)
                    return
                jid = parsed_path.path.rsplit("/", 1)[-1]
                job = ws.jobs.get(jid)
                if not job:
                    if db is not None and self._record_enum_miss(session, client_ip, f"job:{jid}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.json_response({"error": "job not found"}, 404); return
                if db is not None:
                    job = self._sanitize_job_for_client(job)
                self.json_response(job); return
            if parsed_path.path == "/api/workflows":
                store = getattr(ws, "workflows", None)
                if store is None:
                    self.json_response({"error": "当前运行模式不支持创作流程"}, HTTPStatus.NOT_FOUND); return
                try:
                    store.sync_step_outcomes()
                    payload = store.snapshot()
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                self.json_response(payload); return
            workflow_get_match = re.fullmatch(r"/api/workflows/([A-Za-z0-9_-]{1,80})", parsed_path.path)
            if workflow_get_match:
                store = getattr(ws, "workflows", None)
                if store is None:
                    self.json_response({"error": "当前运行模式不支持创作流程"}, HTTPStatus.NOT_FOUND); return
                try:
                    detail = store.get(workflow_get_match.group(1))
                except ValueError as exc:
                    if db is not None and self._record_enum_miss(session, client_ip, f"workflow:{workflow_get_match.group(1)}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.json_response({"error": str(exc)}, HTTPStatus.NOT_FOUND); return
                if db is not None:
                    detail = self._sanitize_job_for_client(detail)
                self.json_response(detail); return

            # ---- 阶段 4：团队协作空间 --------------------------------------------
            if parsed_path.path == "/api/teams":
                if db is None or session is None:
                    self.json_response({"error": "当前部署未启用多用户，团队功能不可用"}, HTTPStatus.NOT_FOUND); return
                actor = session["user"]
                self.json_response({
                    "teams": db.teams.user_teams(actor["id"]),
                    "permissions": team_store.permission_matrix(),
                    "roles": [
                        {"id": role, "label": team_store.ROLE_LABELS[role], "rank": team_store.ROLE_RANK[role]}
                        for role in team_store.ROLES
                    ],
                })
                return
            if db is not None and session is not None:
                team_get = re.fullmatch(r"/api/teams/([A-Za-z0-9_-]{1,80})(?:/prompts/([A-Za-z0-9_-]{1,80}))?", parsed_path.path)
                if team_get:
                    team_id, prompt_id = team_get.groups()
                    actor = session["user"]
                    try:
                        if prompt_id:
                            payload_obj = db.teams.get_prompt(team_id, actor, prompt_id)
                        else:
                            payload_obj = db.teams.team_detail(team_id, actor["id"])
                    except PermissionError as exc:
                        if self._record_enum_miss(session, client_ip, f"team:{team_id}"):
                            self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                        self.json_response({"error": str(exc)}, HTTPStatus.FORBIDDEN); return
                    except ValueError as exc:
                        if self._record_enum_miss(session, client_ip, f"team:{team_id}"):
                            self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                        self.json_response({"error": str(exc)}, HTTPStatus.NOT_FOUND); return
                    self.json_response(payload_obj)
                    return
                if parsed_path.path == "/api/submissions/history":
                    query = parse_qs(parsed_path.query)
                    target = clean(query.get("id", [""])[0])
                    if not target:
                        self.json_response({"error": "缺少投稿编号"}, HTTPStatus.BAD_REQUEST); return
                    actor = session["user"]
                    submission = db.get_submission(target)
                    if not session["user"].get("role") == "admin" and (
                        not submission or submission.get("user_id") != actor["id"]
                    ):
                        self.json_response({"error": "记录不存在"}, HTTPStatus.NOT_FOUND); return
                    self.json_response({
                        "target_id": target,
                        "items": db.teams.review_history("submission", target),
                    })
                    return

            # ---- 阶段 5：运行与用量分析 ------------------------------------------
            if parsed_path.path == "/api/analytics":
                query = parse_qs(parsed_path.query)
                try:
                    days = int(query.get("days", [str(analytics.DEFAULT_DAYS)])[0])
                    model = clean(query.get("model", ["all"])[0]) or "all"
                    media = clean(query.get("media_type", ["all"])[0]).lower() or "all"
                    job_list = ws.jobs.all_jobs()
                    try:
                        asset_count = len(ws.gallery._active_records())
                    except (OSError, ValueError):
                        asset_count = None
                    report = analytics.build_report(
                        job_list, days=days, model=model, media_type=media, asset_count=asset_count,
                    )
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                output_format = clean(query.get("format", ["json"])[0]).lower()
                if output_format == "csv":
                    body = analytics.to_csv(report).encode("utf-8-sig")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header(
                        "Content-Disposition",
                        f'attachment; filename="xiaoan-analytics-{report["range"]["days"]}d.csv"',
                    )
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "private, no-store, max-age=0")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.json_response(report)
                return
            if parsed_path.path == "/api/tts/voices":
                self.json_response(xiaoan_tts.public_catalog())
                return
            if parsed_path.path == "/api/tts/jobs":
                retention_days = self._audio_retention_days(session)
                self.json_response({"items": self._audio_store(ws).list_jobs(retention_days=retention_days)})
                return
            if parsed_path.path == "/api/tts/audio":
                if db is not None and self._is_enum_locked(session):
                    self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                query = parse_qs(parsed_path.query)
                audio_id = clean(query.get("id", [""])[0])
                if not audio_id:
                    self.send_error(HTTPStatus.BAD_REQUEST, "missing audio id"); return
                try:
                    target = self._audio_store(ws).resolve_audio_file(audio_id)
                except (OSError, ValueError):
                    if db is not None and self._record_enum_miss(session, client_ip, f"tts-audio:{audio_id[:32]}"):
                        self.json_response({"error": "异常枚举请求过于频繁，已被临时限制"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    self.send_error(HTTPStatus.NOT_FOUND, "audio not found"); return
                try:
                    self._serve_raw_media_file(target, download=query.get("download", ["0"])[0] == "1")
                except (BrokenPipeError, ConnectionResetError):
                    return
                except (OSError, ValueError):
                    self.send_error(HTTPStatus.NOT_FOUND, "audio not found")
                return
            self.json_response({"error": "not found"}, 404); return

        path = "index.html" if parsed_path.path in {"/", "/index.html"} else parsed_path.path.lstrip("/")
        target = (ASSET_DIR / path).resolve()
        if ASSET_DIR.resolve() not in target.parents and target != ASSET_DIR.resolve():
            self.send_error(HTTPStatus.FORBIDDEN); return
        try:
            body = target.read_bytes()
            if target.name == "index.html":
                session = self._current_session() if db is not None else None
                page_token = session["csrf_token"] if session else ("" if db is not None else self.server.token)
                body = body.replace(b"__XIAOAN_TOKEN__", page_token.encode())
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(target.name)[0] or "application/octet-stream") + ("; charset=utf-8" if target.suffix in {".html", ".css", ".js"} else ""))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store" if target.name == "index.html" else "public, max-age=3600")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)

    def _submission_cover_bytes(self, ws: Any, payload: dict[str, Any]) -> tuple[bytes | None, str, str]:
        src_asset_id = clean(payload.get("source_asset_id"))
        if src_asset_id:
            asset = ws.gallery.get_asset(src_asset_id)
            if not asset or asset.get("media_type") != "image":
                raise ValueError("只能选择您自己图库中的图片作为投稿封面")
            p: Path = asset["path"]
            raw = p.read_bytes()
            if len(raw) > Library.MAX_COVER_BYTES:
                raise ValueError("封面图片大小须在 8 MiB 以内")
            mime = image_mime(raw)
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(mime)
            if not ext:
                raise ValueError("仅支持 PNG、JPEG、WebP 或 GIF 封面")
            return raw, ext, src_asset_id

        raw_str = str(payload.get("cover_data_url") or "").strip()
        if not raw_str:
            return None, ".png", ""
        match = re.match(r"^data:(image/[a-zA-Z0-9+.-]+);base64,(.+)$", raw_str, re.DOTALL)
        if not match:
            raise ValueError("封面图片格式不正确，仅支持 PNG、JPEG、WebP 或 GIF")
        try:
            raw_bytes = base64.b64decode(match.group(2).strip(), validate=True)
        except Exception as exc:
            raise ValueError("封面图片 Base64 数据无效") from exc
        if not raw_bytes or len(raw_bytes) > Library.MAX_COVER_BYTES:
            raise ValueError("封面图片大小须在 8 MiB 以内")
        mime = image_mime(raw_bytes)
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(mime)
        if not ext:
            raise ValueError("封面图片仅支持 PNG、JPEG、WebP 或 GIF")
        return raw_bytes, ext, ""

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if self._is_blocked_user_agent() or self._is_scanner_probe(path):
            self.json_response({"error": "forbidden"}, HTTPStatus.FORBIDDEN); return
        if not self.allowed_host():
            self.json_response({"error": "forbidden host", "code": "FORBIDDEN_HOST"}, HTTPStatus.FORBIDDEN); return

        db = self.server.auth_db
        client_ip = self._client_ip()
        key_context = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_BODY_BYTES:
                raise ValueError("request body too large")
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("request body must be a JSON object")

            if db is not None:
                if not self._check_origin_for_write():
                    self.json_response({"error": "cross-site request blocked", "code": "FORBIDDEN_ORIGIN"}, HTTPStatus.FORBIDDEN); return
                if not verify_request_timestamp(self.headers.get("X-Request-Timestamp")):
                    self.json_response({"error": "请求时间戳已过期，请刷新后重试", "code": "REPLAY_REJECTED"}, HTTPStatus.FORBIDDEN); return

                # Anonymous auth endpoints
                if path == "/api/auth/setup":
                    if not db.rate_limiter.allow(f"setup:{client_ip}", 10, 600):
                        self.json_response({"error": "操作过于频繁"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    user = db.setup_initial_admin(
                        payload.get("username"),
                        payload.get("password"),
                        legacy_gallery_dir=Path(self.server.default_output_dir),
                        legacy_settings_path=SETTINGS_PATH,
                        legacy_prompt_cache=CACHE_PATH,
                        legacy_prompt_covers=PROMPT_COVERS_DIR,
                        library=self.server.library,
                        ip=client_ip,
                    )
                    sess = db.create_session(user["id"], ip=client_ip, user_agent=self.headers.get("User-Agent", ""))
                    self.json_response(
                        {"user": user, "csrf_token": sess["csrf_token"]},
                        HTTPStatus.CREATED,
                        set_cookie=self._session_cookie_header(sess["token"]),
                    ); return

                if path == "/api/auth/oauth/cancel":
                    db.cancel_oauth_link(self._oauth_link_ticket())
                    self.json_response({"ok": True}, set_cookie=self._oauth_link_cookie())
                    return

                oauth_link = None
                if path in {"/api/auth/login", "/api/auth/register"}:
                    ticket = self._oauth_link_ticket()
                    if "oauth_link_id" in payload:
                        request_id = clean(payload.get("oauth_link_id"))
                        if not ticket or not request_id:
                            raise ValueError("未收到完整的绑定信息，请在同一浏览器重新使用主站登录")
                        if self._current_session():
                            raise ValueError("当前已登录，请刷新后从个人资料页绑定")
                        oauth_link = (ticket, request_id)
                    elif db.pending_oauth_link(ticket):
                        raise ValueError("主站授权待确认，请刷新页面完成绑定或取消授权")

                if path == "/api/auth/login":
                    user = db.authenticate(
                        username=payload.get("username"),
                        password=payload.get("password"),
                        captcha_id=payload.get("captcha_id", ""),
                        captcha_answer=payload.get("captcha_answer", ""),
                        ip=client_ip,
                    )
                    if oauth_link:
                        user = db.link_authenticated_user(user["id"], *oauth_link, ip=client_ip)
                    sess = db.create_session(user["id"], ip=client_ip, user_agent=self.headers.get("User-Agent", ""))
                    self.json_response(
                        {"user": user, "csrf_token": sess["csrf_token"]},
                        set_cookie=[self._oauth_link_cookie(), self._session_cookie_header(sess["token"])],
                    ); return

                if path == "/api/auth/register":
                    user = db.register_user(
                        username=payload.get("username"),
                        password=payload.get("password"),
                        invite_code=payload.get("invite_code", ""),
                        oauth_link=oauth_link,
                        use_oauth_profile=payload.get("use_oauth_profile") is True,
                        captcha_id=payload.get("captcha_id", ""),
                        captcha_answer=payload.get("captcha_answer", ""),
                        ip=client_ip,
                    )
                    sess = db.create_session(user["id"], ip=client_ip, user_agent=self.headers.get("User-Agent", ""))
                    self.json_response(
                        {"user": user, "csrf_token": sess["csrf_token"]},
                        HTTPStatus.CREATED,
                        set_cookie=[self._oauth_link_cookie(), self._session_cookie_header(sess["token"])],
                    ); return

                if path == "/api/auth/logout":
                    raw_tok = self._session_token_from_cookie()
                    if raw_tok:
                        db.revoke_session_by_token(raw_tok)
                    self.json_response({"ok": True}, set_cookie=self._session_cookie_header("", clear=True)); return

                # All remaining POST endpoints require valid Session + CSRF token
                session = self._current_session()
                if not session:
                    self.json_response({"error": "请先登录后再操作", "code": "UNAUTHORIZED"}, HTTPStatus.UNAUTHORIZED); return
                supplied_csrf = self.headers.get("X-CSRF-Token") or self.headers.get("X-Klong-Token") or ""
                if not supplied_csrf or not hmac.compare_digest(supplied_csrf, session["csrf_token"]):
                    self.json_response({"error": "安全令牌无效，请刷新页面后重试", "code": "TOKEN_EXPIRED"}, HTTPStatus.FORBIDDEN); return
                if not db.rate_limiter.allow(f"api-write:{session['user']['id']}", 120, 60):
                    self.json_response({"error": "操作过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                ws: Any = self._workspace(session)
            else:
                if not secrets.compare_digest(self.headers.get("X-Klong-Token", ""), self.server.token):
                    self.json_response({"error": "本地会话令牌已更新，正在同步，请重试", "code": "TOKEN_EXPIRED"}, HTTPStatus.FORBIDDEN); return
                session = None
                ws = self.server
                key_header = self.headers.get("X-Studio-Browser-Keys")
                refs_header = self.headers.get("X-Studio-Browser-Key-Refs")
                if key_header is not None or refs_header is not None:
                    if (path not in ("/api/jobs", "/api/tts/generate", "/api/agent/chat", "/api/prompts/assist", "/api/library/unlock", "/api/settings/test")
                            and not re.fullmatch(r"/api/agent/sessions/[A-Za-z0-9_-]+/approve", path)):
                        raise ValueError("此操作不接收浏览器密钥")
                    keys = decode_browser_key_map(key_header)
                    refs = decode_browser_key_map(refs_header)
                    if keys.keys() != refs.keys():
                        raise ValueError("浏览器密钥引用不匹配")
                    with self.server.settings.lock:
                        for cid, reference in refs.items():
                            record = self.server.settings._stored_connection(cid)
                            if (not record or record.get("key_storage") != "browser" or needs_personal_key(record)
                                    or not re.fullmatch(r"[a-f0-9]{32}", reference) or record.get("browser_key_ref") != reference):
                                raise ValueError("浏览器密钥已更换，请刷新设置")
                    key_context = _browser_keys.set({cid: (refs[cid], key) for cid, key in keys.items()})

            # Auth-only account management POST endpoints
            if db is not None and session is not None:
                user = session["user"]
                is_admin = user["role"] == "admin"

                if path == "/api/auth/password":
                    db.change_password(
                        user["id"],
                        str(payload.get("old_password") or ""),
                        str(payload.get("new_password") or ""),
                        except_token_hash=session["token_hash"],
                        ip=client_ip,
                    )
                    self.json_response({"ok": True}); return
                if path == "/api/auth/sessions/revoke":
                    if payload.get("all_other"):
                        cnt = db.revoke_user_sessions(user["id"], except_token_hash=session["token_hash"])
                        self.json_response({"revoked": cnt}); return
                    th = clean(payload.get("token_hash"))
                    ok = db.revoke_session_by_hash(user["id"], th)
                    self.json_response({"revoked": 1 if ok else 0}); return
                if path == "/api/user/preferences":
                    prefs = db.update_user_preferences(
                        user["id"],
                        auto_route_groups=payload.get("auto_route_groups"),
                        preferences=payload.get("preferences") if isinstance(payload.get("preferences"), dict) else payload,
                    )
                    self.json_response(prefs); return
                if path == "/api/user/profile":
                    self.json_response(db.update_user_profile(user["id"], payload, ip=client_ip)); return
                if path == "/api/user/profile/avatar":
                    raw_str = str(payload.get("data_url") or "").strip()
                    m_av = re.match(r"^data:(image/[a-zA-Z0-9+.-]+);base64,(.+)$", raw_str, re.DOTALL)
                    if not m_av:
                        raise ValueError("头像图片格式无效")
                    av_bytes = base64.b64decode(m_av.group(2).strip(), validate=True)
                    if not av_bytes or len(av_bytes) > 6 * 1024 * 1024:
                        raise ValueError("头像文件不能超过 6 MiB")
                    self.json_response(db.set_user_avatar(user["id"], av_bytes, mime_hint=m_av.group(1).lower(), ip=client_ip)); return
                if path == "/api/user/oauth/unbind":
                    self.json_response(db.unbind_user_oauth(user["id"], ip=client_ip)); return
                if path == "/api/user/newapi/tokens/import":
                    cfg = db.get_oauth_config(include_secret=False)
                    if not cfg.get("oauth_allow_token_sync", True):
                        self.json_response({"error": "管理员暂未开放主站 API Key 拉取功能"}, HTTPStatus.FORBIDDEN); return
                    uid = user["id"]
                    if not db.rate_limiter.allow(f"oauth-import:{uid}", 15, 300):
                        self.json_response({"error": "主站密钥同步过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                    sync_all = bool(payload.get("sync_all_enabled"))
                    raw_ids = payload.get("token_ids")
                    target_ids = [clean(x) for x in raw_ids if clean(x)] if isinstance(raw_ids, list) else []
                    if not sync_all and not target_ids:
                        raise ValueError("请选择要导入的主站 Key")

                    def _do_import(tok: str, eps: dict[str, str], full_cfg: dict[str, Any]) -> dict[str, Any]:
                        remote_list = fetch_oauth_tokens(eps["tokens_url"], tok)
                        if sync_all:
                            chosen = [it for it in remote_list if int(it.get("status") or 0) == 1][:20]
                        else:
                            wanted = set(target_ids[:20])
                            chosen = [it for it in remote_list if str(it.get("id") or "") in wanted]
                        if not chosen:
                            raise ValueError("未找到符合条件的主站启用中 API Key")
                        imported_conns: list[dict[str, str]] = []
                        skipped: list[str] = []
                        csec = str(full_cfg.get("oauth_client_secret") or "")
                        for idx_t, it in enumerate(chosen):
                            tid = str(it.get("id") or "")
                            try:
                                rev = reveal_oauth_token(
                                    eps["token_reveal_url"],
                                    tok,
                                    client_secret=csec,
                                    token_id=tid,
                                )
                                raw_sk = str(rev.get("key") or "").strip()
                                if not raw_sk:
                                    skipped.append(tid)
                                    continue
                                r_name = clean(rev.get("name") or it.get("name") or f"主站密钥 #{tid}")
                                cid = db.import_remote_user_connection(
                                    uid,
                                    remote_token_id=tid,
                                    name=r_name,
                                    raw_api_key=raw_sk,
                                    remote_group=clean(rev.get("group") or it.get("group") or ""),
                                    remote_remain_quota=int(rev.get("remain_quota") if rev.get("remain_quota") is not None else (it.get("remain_quota") or 0)),
                                    remote_unlimited_quota=bool(rev.get("unlimited_quota") or it.get("unlimited_quota")),
                                    make_active=(idx_t == 0 and bool(payload.get("activate_first", False))),
                                )
                                imported_conns.append({"id": cid, "remote_token_id": tid, "name": r_name})
                            except Exception:
                                skipped.append(tid)
                        db.log_audit(uid, user["username"], "user.newapi.tokens_import", f"{len(imported_conns)} keys", client_ip, {"imported": imported_conns})
                        return {
                            "imported_count": len(imported_conns),
                            "imported": imported_conns,
                            "skipped": skipped,
                            "settings": ws.settings.snapshot(),
                        }

                    self.json_response(self._with_oauth_access_token(db, uid, _do_import)); return
                if path == "/api/prompts/submissions":
                    c_bytes, c_ext, src_id = self._submission_cover_bytes(ws, payload)
                    sub = db.create_submission(user, payload, cover_bytes=c_bytes, cover_ext=c_ext, source_asset_id=src_id)
                    self.json_response({"submission": sub}, HTTPStatus.CREATED); return
                if path == "/api/prompts/submissions/withdraw":
                    sub = db.withdraw_submission(user, clean(payload.get("id")), ip=client_ip)
                    self.json_response({"submission": sub}); return

                # Admin-only endpoints
                if path.startswith("/api/admin/"):
                    if not is_admin:
                        self.json_response({"error": "需要管理员权限"}, HTTPStatus.FORBIDDEN); return
                    if path == "/api/admin/submissions/approve":
                        out = db.approve_submission(user, clean(payload.get("id")), self.server.library, payload, ip=client_ip)
                        self.json_response(out); return
                    if path == "/api/admin/submissions/reject":
                        sub = db.reject_submission(user, clean(payload.get("id")), payload.get("review_note"), ip=client_ip)
                        self.json_response({"submission": sub}); return
                    if path == "/api/admin/users/create":
                        created = db.create_user_by_admin(user, payload, ip=client_ip)
                        self.json_response({"user": created}, HTTPStatus.CREATED); return
                    if path == "/api/admin/users/update":
                        target_uid = clean(payload.get("id"))
                        updated = db.update_user_by_admin(user, target_uid, payload, ip=client_ip)
                        if self.server.workspace_manager is not None and target_uid:
                            self.server.workspace_manager.evict_user(target_uid)
                        self.json_response({"user": updated}); return
                    if path == "/api/admin/users/delete":
                        target_uid = clean(payload.get("id"))
                        res = db.delete_user_by_admin(user, target_uid, delete_files=bool(payload.get("delete_files", True)), ip=client_ip)
                        if self.server.workspace_manager is not None and target_uid:
                            self.server.workspace_manager.evict_user(target_uid)
                        self.json_response(res); return
                    if path == "/api/admin/invites/create":
                        inv = db.create_invite(user, payload, ip=client_ip)
                        self.json_response({"invite": inv}, HTTPStatus.CREATED); return
                    if path == "/api/admin/invites/disable":
                        self.json_response(db.disable_invite(user, clean(payload.get("code")), ip=client_ip)); return
                    if path == "/api/admin/settings":
                        settings = db.update_system_settings(user, payload, ip=client_ip)
                        if (
                            any(
                                k in payload
                                for k in (
                                    "max_user_concurrency",
                                    "max_job_concurrency",
                                    "max_model_concurrency",
                                    "max_connection_concurrency",
                                )
                            )
                            and self.server.workspace_manager is not None
                        ):
                            self.server.workspace_manager.refresh_user_limits()
                        self.json_response(settings); return
                    if path == "/api/admin/cleanup/run":
                        self.json_response(db.run_cleanup(
                            dry_run=bool(payload.get("dry_run")),
                            trigger_type="manual",
                            actor_user_id=user["id"],
                            actor_username=user["username"],
                            ip=client_ip,
                        )); return
                    if path == "/api/admin/media/pin":
                        self.json_response(db.set_media_keep_forever(
                            user, clean(payload.get("user_id")), clean(payload.get("id")), bool(payload.get("keep_forever")), ip=client_ip
                        )); return
                    if path == "/api/admin/media/delete":
                        items = payload.get("items") if isinstance(payload.get("items"), list) else []
                        self.json_response(db.delete_media_by_admin(user, items, ip=client_ip)); return
                    if path == "/api/admin/prompts/optimize-covers":
                        res = self.server.library.optimize_existing_covers()
                        db.log_audit(user["id"], user["username"], "admin.prompts.optimize_covers", "prompt-covers", client_ip, res)
                        self.json_response(res); return
                    if path == "/api/admin/oauth-config":
                        self.json_response(db.update_oauth_config(user, payload, ip=client_ip)); return
                    self.json_response({"error": "not found"}, 404); return

                # Enforce admin-only direct Prompt Library mutations
                if path in {"/api/prompts", "/api/prompts/update", "/api/prompts/delete", "/api/prompts/import", "/api/prompts/reset-starters", "/api/system/update"}:
                    if not is_admin:
                        self.json_response({"error": "仅管理员可直接修改提示词模板，普通用户请点击「投稿模板」提交审核"}, HTTPStatus.FORBIDDEN); return

            if path == "/api/refresh":
                self.server.library.load()
                self.json_response({"accepted": True}); return
            if path == "/api/prompts":
                if db is not None and session is not None and not clean(payload.get("author")):
                    payload = {**payload, "author": session["user"]["username"]}
                self.json_response(self.server.library.create_item(payload), HTTPStatus.CREATED); return
            if path == "/api/prompts/update":
                self.json_response(self.server.library.update_item(payload)); return
            if path == "/api/prompts/delete":
                self.json_response(self.server.library.delete_items(payload)); return
            if path == "/api/prompts/import":
                self.json_response(self.server.library.import_items(payload)); return
            if path == "/api/prompts/reset-starters":
                self.json_response(self.server.library.reset_starters()); return
            if path in ("/api/prompts/assist", "/api/library/unlock"):
                self.json_response(self.server.library.assist_via_chat(ws.settings, payload)); return
            if path == "/api/projects":
                self.json_response(ws.gallery.mutate_projects(payload)); return
            if path == "/api/catalog/sync":
                sites = {validate_base_url(payload[key]) for key in address_keys(payload)}
                if len(sites) > 1:
                    raise ValueError("模型目录的接口地址不一致")
                self.json_response(self.server.catalog_snapshot(base_url=next(iter(sites), None), force=True, settings=ws.settings)); return
            if path == "/api/settings/keyring":
                self.json_response(ws.settings.set_keyring_options(payload)); return
            if path == "/api/system/update":
                if db is None or session is None or session["user"]["role"] != "admin":
                    self.json_response({"error": "仅管理员可触发在线更新"}, HTTPStatus.FORBIDDEN); return
                if ws.jobs.has_active_jobs() and not payload.get("force"):
                    raise ValueError("当前有正在执行的生成任务，请等待任务完成后再一键更新")
                self.json_response(perform_update(clean(payload.get("target_version")), schedule_restart=True)); return
            if path == "/api/agent/runtimes":
                if db is not None and session and session["user"]["role"] != "admin":
                    self.json_response({"error": "仅管理员可修改本机 CLI 运行时路径"}, HTTPStatus.FORBIDDEN); return
                ws.settings.set_cli_agent_paths(payload)
                self.json_response({
                    "runtimes": ws.agent.list_runtimes(force=True),
                    "setup_prompts": ws.agent.setup_prompts(),
                }); return
            if path == "/api/agent/runtimes/install":
                if db is not None and session and session["user"]["role"] != "admin":
                    self.json_response({"error": "仅管理员可在本机安装 CLI"}, HTTPStatus.FORBIDDEN); return
                self.json_response(ws.agent.install_runtime(clean(payload.get("engine")))); return
            if path == "/api/agent/chat":
                self.json_response(ws.agent.send_message(payload), 202); return
            agent_act = re.fullmatch(r"/api/agent/sessions/([A-Za-z0-9_-]{1,80})/(delete|cancel|approve)", path)
            if agent_act:
                sid, act = agent_act.groups()
                if act == "approve":
                    self.json_response(ws.agent.approve_tool_call(sid, payload)); return
                if act == "cancel":
                    self.json_response(ws.agent.cancel_session(sid)); return
                self.json_response(ws.agent.delete_session(sid)); return
            if path == "/api/settings":
                self.json_response(ws.settings.save(payload)); return
            if path == "/api/settings/test":
                self.json_response(ws.settings.test(payload)); return
            if path == "/api/storage":
                if db is not None:
                    self.json_response(ws.storage_snapshot()); return
                action = clean(payload.get("action")) or "set"
                if action == "set":
                    self.json_response(self.server.change_output_dir(payload.get("output_dir"))); return
                if action == "reset":
                    self.json_response(self.server.change_output_dir(reset=True)); return
                if action == "pick":
                    selected = choose_output_directory(self.server.gallery.output_dir)
                    self.json_response({**self.server.storage_snapshot(), "selected_path": selected}); return
                if action == "open":
                    open_output_directory(self.server.gallery.output_dir)
                    self.json_response({**self.server.storage_snapshot(), "opened": True}); return
                raise ValueError("unknown storage action")
            if path == "/api/connections":
                self.json_response(ws.settings.create(payload), HTTPStatus.CREATED); return
            connection_match = re.fullmatch(r"/api/connections/([A-Za-z0-9_-]{1,80})(?:/(activate|delete))?", path)
            if connection_match:
                connection_id, action = connection_match.groups()
                if action == "activate":
                    self.json_response(ws.settings.activate(connection_id)); return
                if action == "delete":
                    self.json_response(ws.settings.delete(connection_id)); return
                self.json_response(ws.settings.update(connection_id, payload)); return
            if path == "/api/jobs":
                created_job = ws.create_job(payload, dict(self.headers))
                if payload.get("session_id") and payload.get("replace_job_id"):
                    ws.agent.replace_session_job(
                        str(payload.get("session_id")),
                        str(payload.get("replace_job_id")),
                        created_job,
                    )
                if db is not None:
                    created_job = self._sanitize_job_for_client(created_job)
                self.json_response(created_job, 202); return
            job_delete_match = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]{1,80})/delete", path)
            if job_delete_match:
                self.json_response(ws.jobs.delete_history(job_delete_match.group(1))); return
            job_cancel_match = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]{1,80})/cancel", path)
            if job_cancel_match:
                try:
                    cancelled = ws.jobs.cancel(
                        job_cancel_match.group(1),
                        clean(payload.get("reason")) or "用户取消",
                    )
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                if db is not None:
                    cancelled = self._sanitize_job_for_client(cancelled)
                self.json_response(cancelled); return
            job_retry_match = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]{1,80})/retry", path)
            if job_retry_match:
                try:
                    retried = ws.jobs.retry(job_retry_match.group(1), submit=ws.create_job)
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                if db is not None:
                    retried = self._sanitize_job_for_client(retried)
                self.json_response(retried, HTTPStatus.ACCEPTED); return

            # ---- 阶段 2：可视化创作流程 ------------------------------------------
            workflow_store_obj = getattr(ws, "workflows", None)

            def _workflow_unavailable() -> None:
                self.json_response({"error": "当前运行模式不支持创作流程"}, HTTPStatus.NOT_FOUND)

            def _workflow_emit(payload_obj: Any, status_code: int) -> None:
                if db is not None:
                    payload_obj = self._sanitize_job_for_client(payload_obj)
                self.json_response(payload_obj, status_code)

            if path == "/api/workflows":
                if workflow_store_obj is None:
                    _workflow_unavailable(); return
                try:
                    created_workflow = workflow_store_obj.create(payload)
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                _workflow_emit(created_workflow, HTTPStatus.CREATED); return
            if path == "/api/workflows/templates/delete":
                if workflow_store_obj is None:
                    _workflow_unavailable(); return
                try:
                    removed_template = workflow_store_obj.delete_template(clean(payload.get("id")))
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                _workflow_emit(removed_template, HTTPStatus.OK); return
            if workflow_store_obj is not None:
                step_route = re.fullmatch(
                    r"/api/workflows/([A-Za-z0-9_-]{1,80})/steps/([A-Za-z0-9_-]{1,40})/(run|retry|skip)",
                    path,
                )
                if step_route:
                    wf_id, step_id, step_action = step_route.groups()
                    try:
                        if step_action == "run":
                            step_result = workflow_store_obj.run_step(wf_id, step_id, payload)
                        elif step_action == "retry":
                            step_result = workflow_store_obj.retry_step(wf_id, step_id, payload)
                        else:
                            step_result = workflow_store_obj.skip_step(wf_id, step_id)
                    except ValueError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                    _workflow_emit(step_result, HTTPStatus.OK if step_action == "skip" else HTTPStatus.ACCEPTED)
                    return
                action_route = re.fullmatch(
                    r"/api/workflows/([A-Za-z0-9_-]{1,80})/(update|delete|activate|duplicate|template)",
                    path,
                )
                if action_route:
                    wf_id, wf_action = action_route.groups()
                    try:
                        if wf_action == "update":
                            action_result = workflow_store_obj.update(wf_id, payload)
                        elif wf_action == "delete":
                            action_result = workflow_store_obj.delete(wf_id)
                        elif wf_action == "activate":
                            action_result = workflow_store_obj.activate(wf_id)
                        elif wf_action == "duplicate":
                            action_result = workflow_store_obj.duplicate(wf_id)
                        else:
                            action_result = workflow_store_obj.save_template(wf_id, payload)
                    except ValueError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                    _workflow_emit(action_result, HTTPStatus.OK); return
            # ---- 阶段 4：团队协作空间 --------------------------------------------
            if path == "/api/teams":
                if db is None or session is None:
                    self.json_response({"error": "当前部署未启用多用户，团队功能不可用"}, HTTPStatus.NOT_FOUND); return
                try:
                    team_created = db.teams.create_team(session["user"], payload)
                except PermissionError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.FORBIDDEN); return
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                self.json_response(team_created, HTTPStatus.CREATED); return
            if db is not None and session is not None:
                team_action = re.fullmatch(
                    r"/api/teams/([A-Za-z0-9_-]{1,80})/(rename|delete|transfer|invite|accept|leave|role|remove)",
                    path,
                )
                if team_action:
                    team_id, action = team_action.groups()
                    actor = session["user"]
                    try:
                        if action == "rename":
                            result = db.teams.rename_team(team_id, actor, payload)
                        elif action == "delete":
                            result = db.teams.delete_team(team_id, actor)
                        elif action == "transfer":
                            result = db.teams.transfer_owner(team_id, actor, payload)
                        elif action == "invite":
                            result = db.teams.invite_member(team_id, actor, payload)
                        elif action == "accept":
                            result = db.teams.accept_invite(team_id, actor)
                        elif action == "leave":
                            result = db.teams.leave_team(team_id, actor)
                        elif action == "role":
                            result = db.teams.update_member_role(team_id, actor, payload)
                        else:
                            result = db.teams.remove_member(team_id, actor, payload)
                    except PermissionError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.FORBIDDEN); return
                    except ValueError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                    self.json_response(result); return
                if path == "/api/teams/accept":
                    try:
                        result = db.teams.accept_invite(clean(payload.get("team_id")), session["user"])
                    except PermissionError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.FORBIDDEN); return
                    except ValueError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                    self.json_response(result); return
                team_prompt = re.fullmatch(
                    r"/api/teams/([A-Za-z0-9_-]{1,80})/prompts(?:/([A-Za-z0-9_-]{1,80})(?:/(update|delete|restore|review))?)?",
                    path,
                )
                if team_prompt:
                    team_id, prompt_id, action = team_prompt.groups()
                    actor = session["user"]
                    try:
                        if not prompt_id:
                            result = db.teams.create_prompt(team_id, actor, payload)
                        elif action == "update":
                            result = db.teams.update_prompt(team_id, actor, prompt_id, payload)
                        elif action == "delete":
                            result = db.teams.delete_prompt(team_id, actor, prompt_id)
                        elif action == "restore":
                            result = db.teams.restore_version(team_id, actor, prompt_id, payload)
                        elif action == "review":
                            result = db.teams.review_prompt(team_id, actor, prompt_id, payload)
                        else:
                            result = db.teams.get_prompt(team_id, actor, prompt_id)
                    except PermissionError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.FORBIDDEN); return
                    except ValueError as exc:
                        self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                    self.json_response(result, HTTPStatus.CREATED if not prompt_id else HTTPStatus.OK)
                    return
            if path == "/api/tts/generate":
                try:
                    tts_payload = xiaoan_tts.build_payload(
                        model=clean(payload.get("model")),
                        prompt=payload.get("prompt") if isinstance(payload.get("prompt"), str) else "",
                        voice_id=payload.get("voice_id", ""),
                        scenario=clean(payload.get("scenario")),
                        image_urls=payload.get("image_urls"),
                        audio_urls=payload.get("audio_urls"),
                        video_urls=payload.get("video_urls"),
                    )
                    conn = ws.settings.resolve(clean(payload.get("connection_id")), target_model=tts_payload["model"])
                    job = self._audio_store(ws).start_job(
                        base_url=str(conn["base_url"]),
                        api_key=str(conn["api_key"]),
                        payload=tts_payload,
                        retention_days=self._audio_retention_days(session),
                    )
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                except RuntimeError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_GATEWAY); return
                self.json_response(job, HTTPStatus.ACCEPTED)
                return
            if path == "/api/tts/jobs/delete":
                audio_id = clean(payload.get("id"))
                try:
                    deleted = self._audio_store(ws).delete_job(audio_id)
                except ValueError as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                self.json_response({"ok": deleted})
                return
            if path == "/api/gallery/upload":
                self.json_response(
                    ws.gallery.save_uploaded_image(
                        str(payload.get("data_url") or ""),
                        clean(payload.get("name")),
                        clean(payload.get("project_id")),
                    ),
                    HTTPStatus.CREATED,
                )
                return
            if path == "/api/gallery/action":
                self.json_response(ws.gallery.action(payload)); return
            if path == "/api/gallery/tags":
                try:
                    result = ws.gallery.tags.mutate(payload)
                except (TypeError, ValueError) as exc:
                    self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST); return
                result["tags"] = ws.gallery.tags.all_tags()
                result["tagged_count"] = ws.gallery.tags.tagged_count()
                self.json_response(result); return
            if path == "/api/gallery/archive":
                if db is not None and session is not None and not db.rate_limiter.allow(f"archive-dl:{session['user']['id']}", 10, 300):
                    self.json_response({"error": "打包导出过于频繁，请稍后再试"}, HTTPStatus.TOO_MANY_REQUESTS); return
                self.gallery_archive_response(payload, gallery=ws.gallery); return
            self.json_response({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.json_response({"error": str(exc)}, 400)
        except OSError:
            self.json_response({"error": "服务内部处理失败，请稍后重试"}, 500)
        finally:
            if key_context is not None:
                _browser_keys.reset(key_context)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Gallery and generation directory. Overrides KLONG_OUTPUT_DIR and the saved Studio location.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Persistent SQLite vault and multi-user workspace directory (default ./data).",
    )
    parser.add_argument("--no-auth", action="store_true", help="Disable login and multi-user isolation (single-user legacy local mode).")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--refresh", action="store_true", help="Refresh all prompt sources even when a cache exists.")
    return parser.parse_args()


def _port_already_listening(host: str, port: int) -> bool:
    """检测端口上是否已有实例在监听。

    `AppServer.allow_reuse_address = True` 在 Windows 上允许多个进程同时绑定同一端口，
    结果是新旧两个进程一起接请求：新代码的接口在旧进程里 404，表现为"页面突然全坏"。
    启动前显式拒绝重复实例，比让它悄悄双绑安全得多。
    """
    probe_host = "127.0.0.1" if host in {"0.0.0.0", "localhost"} else host
    try:
        with socket.create_connection((probe_host, int(port)), timeout=0.6):
            return True
    except OSError:
        return False


def main() -> int:
    args = parse_args()
    if _port_already_listening(args.host, args.port):
        print(
            f"[studio] 端口 {args.port} 已被另一个小安工作台实例占用。"
            f"请先关闭旧进程，或用 --port 换一个端口。",
            file=sys.stderr,
        )
        return 2
    settings = Settings()
    storage_state = resolve_output_directory(settings.settings_path, explicit=args.output_dir)
    ephemeral_refs = EphemeralRefStore()

    if args.no_auth:
        library = Library()
        gallery = Gallery(Path(storage_state["path"]))
        jobs = Jobs(gallery, settings, ephemeral_refs=ephemeral_refs)
        auth_db = None
        ws_manager = None
    else:
        default_data = Path(__file__).resolve().parents[3] / "data" if len(Path(__file__).resolve().parents) >= 4 else (Path.cwd() / "data")
        data_dir = Path(args.data_dir or os.environ.get("XIAOAN_DATA_DIR") or default_data).expanduser().resolve()
        auth_db = AuthDB(data_dir)
        prompts_dir = data_dir / "prompts"
        library = Library(
            storage_path=prompts_dir / "my-prompts.json",
            covers_dir=prompts_dir / "prompt-covers",
        )
        # Keep fallback single-user gallery only for structural compatibility
        gallery = Gallery(Path(storage_state["path"]))
        jobs = Jobs(gallery, settings, ephemeral_refs=ephemeral_refs)

        def _search_prompts(keyword: str, category: str, limit: int) -> list[dict[str, Any]]:
            lim = max(1, min(8, int(limit or 5)))
            page = library.page(0, lim, clean(keyword), "", clean(category) if clean(category).lower() != "all" else "")
            return [
                {
                    "id": str(it.get("id") or ""),
                    "title": str(it.get("title") or ""),
                    "category": str(it.get("category") or ""),
                    "source_name": str(it.get("source_name") or ""),
                    "image_model": str(it.get("image_model") or ""),
                    "prompt": str(it.get("prompt") or "")[:1800],
                }
                for it in (page.get("items") or [])
            ]

        ws_manager = UserWorkspaceManager(
            auth_db,
            library=library,
            ephemeral_refs=ephemeral_refs,
            gallery_factory=lambda db_, uid, out_dir: ManagedGallery(db_, uid, out_dir),
            jobs_factory=lambda gal, st, eph: Jobs(gal, st, ephemeral_refs=eph),
            probe_models_fn=probe_connection_models,
            fallback_model_kind_fn=fallback_model_kind,
            image_mime_fn=image_mime,
            search_prompts_fn=_search_prompts,
        )
        ws_manager.start_retention_worker()

    allow_any_host = args.host == "0.0.0.0" or os.environ.get("XIAOAN_TRUST_PROXY") == "1"
    server = AppServer(
        (args.host, args.port),
        library,
        settings,
        gallery,
        jobs,
        load_or_create_studio_token(),
        storage_state,
        auth_db=auth_db,
        workspace_manager=ws_manager,
        allow_any_host=allow_any_host,
    )
    threading.Thread(target=server.catalog_snapshot, kwargs={"force": False}, daemon=True).start()
    if not library.items or args.refresh or library.needs_registry_sync():
        threading.Thread(target=library.sync, daemon=True).start()
    display_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    url = f"http://{display_host}:{server.server_address[1]}"
    print(f"小安工作台: {url}", flush=True)
    print(f"Prompt cache: {library.storage_path}", flush=True)
    if auth_db is not None:
        print(f"Multi-user vault: {auth_db.db_path}", flush=True)
    else:
        print(f"Studio assets: {jobs.output_dir}", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭小安工作台。")
    finally:
        if ws_manager is not None:
            ws_manager.stop_retention_worker()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
