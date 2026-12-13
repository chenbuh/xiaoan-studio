"""Ephemeral in-memory public reference image store for Seedream generation jobs."""
from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
import threading
import time
from typing import Mapping
from urllib.parse import urlsplit, urlunsplit

import seedream

MAX_SINGLE_REF_BYTES = 32 * 1024 * 1024
MAX_SINGLE_IMAGE_BYTES = MAX_SINGLE_REF_BYTES
MAX_SINGLE_VIDEO_BYTES = 200 * 1024 * 1024
MAX_SINGLE_AUDIO_BYTES = 32 * 1024 * 1024
MAX_STORE_BYTES = 512 * 1024 * 1024
MIN_STORE_BYTES = 64 * 1024 * 1024
DEFAULT_REF_TTL = 300
MIN_REF_TTL = 30
MAX_REF_TTL = 600
DEFAULT_MAX_DOWNLOADS = 6
DEFAULT_VIDEO_MAX_DOWNLOADS = 24

DATA_IMAGE_URL_RE = re.compile(
    r"^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\r\n]+)$",
    re.IGNORECASE,
)
DATA_MEDIA_URL_RE = re.compile(
    r"^data:([a-z0-9.+-]+/[a-z0-9.+-]+)(?:;[a-z0-9.=_-]+)*;base64,([A-Za-z0-9+/=\r\n]+)$",
    re.IGNORECASE,
)
PUBLIC_REF_TOKEN_RE = re.compile(
    r"^([a-f0-9]{32,64})\.(png|jpg|webp|gif|mp4|mov|webm|mp3|wav|m4a|ogg|flac)$"
)


def detect_image_mime(data: bytes) -> tuple[str, str]:
    """Validate magic bytes of PNG/JPEG/WebP and return (mime_type, ext_with_dot)."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("参考图不能为空")
    raw = bytes(data)
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ValueError("参考图须为 PNG、JPEG 或 WebP 格式")


def _category_limit(category: str) -> int:
    if category == "video":
        return MAX_SINGLE_VIDEO_BYTES
    if category == "audio":
        return MAX_SINGLE_AUDIO_BYTES
    return MAX_SINGLE_IMAGE_BYTES


def detect_media_mime(data: bytes, category: str = "image") -> tuple[str, str]:
    """Validate magic bytes for image/video/audio media and return (mime_type, ext_with_dot)."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("参考素材不能为空")
    raw = bytes(data)
    cat = str(category or "image").strip().lower()
    if cat == "image":
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png", ".png"
        if raw.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", ".jpg"
        if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return "image/webp", ".webp"
        if raw.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif", ".gif"
        raise ValueError("参考图须为 PNG、JPEG、WebP 或 GIF 格式")
    if cat == "video":
        if raw.startswith(b"\x1a\x45\xdf\xa3"):
            return "video/webm", ".webm"
        if (len(raw) >= 12 and raw[4:12] == b"ftypqt  ") or (
            len(raw) >= 8 and raw[4:8] in (b"moov", b"wide", b"mdat", b"free")
        ):
            return "video/quicktime", ".mov"
        if len(raw) >= 12 and raw[4:8] == b"ftyp":
            return "video/mp4", ".mp4"
        raise ValueError("参考视频须为 MP4、MOV 或 WebM 格式")
    if cat == "audio":
        if raw.startswith(b"ID3") or (len(raw) >= 2 and raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0):
            return "audio/mpeg", ".mp3"
        if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
            return "audio/wav", ".wav"
        if raw.startswith(b"OggS"):
            return "audio/ogg", ".ogg"
        if raw.startswith(b"fLaC"):
            return "audio/flac", ".flac"
        if len(raw) >= 12 and raw[4:8] == b"ftyp":
            return "audio/mp4", ".m4a"
        raise ValueError("参考音频须为 MP3、WAV、M4A、OGG 或 FLAC 格式")
    raise ValueError(f"不支持的参考素材类别：{category}")


def _compatible_mime(declared: str, actual: str) -> bool:
    aliases = {
        "image/jpg": "image/jpeg",
        "audio/mp3": "audio/mpeg",
        "audio/x-mpeg": "audio/mpeg",
        "audio/x-wav": "audio/wav",
        "audio/wave": "audio/wav",
        "audio/x-m4a": "audio/mp4",
        "audio/aac": "audio/mp4",
        "video/x-m4v": "video/mp4",
    }
    norm_dec = aliases.get(declared.lower(), declared.lower())
    norm_act = aliases.get(actual.lower(), actual.lower())
    if norm_dec == norm_act:
        return True
    if norm_dec in {"video/mp4", "video/quicktime"} and norm_act in {"video/mp4", "video/quicktime"}:
        return True
    if norm_dec == "video/mp4" and norm_act == "audio/mp4":
        return True
    return False


def decode_data_url_media(value: str, category: str = "image", limit: int | None = None) -> tuple[bytes, str, str]:
    """Decode and validate a base64 data URL for image/video/audio."""
    cat = str(category or "image").strip().lower()
    cap = int(limit) if limit is not None else _category_limit(cat)
    raw_str = str(value or "").strip()
    match = DATA_MEDIA_URL_RE.fullmatch(raw_str)
    if not match:
        raise ValueError(f"本地参考{cat} Data URL 格式无效")
    declared_mime = match.group(1).lower()
    b64_payload = re.sub(r"\s+", "", match.group(2))
    if len(b64_payload) > ((cap + 2) // 3 * 4 + 4):
        raise ValueError(f"单个参考文件大小不能超过 {cap // (1024 * 1024)} MiB")
    try:
        content = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("参考文件 Base64 编码无效") from exc
    if not content or len(content) > cap:
        raise ValueError(f"单个参考文件须非空且不超过 {cap // (1024 * 1024)} MiB")
    actual_mime, ext = detect_media_mime(content, cat)
    if not _compatible_mime(declared_mime, actual_mime):
        raise ValueError("参考文件头与 MIME 类型不一致")
    return content, actual_mime, ext


def parse_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None:
    """Parse single HTTP Range header into inclusive (start, end) or None."""
    if total_size <= 0:
        return None
    raw = str(range_header or "").strip()
    if not raw.lower().startswith("bytes=") or "," in raw:
        return None
    spec = raw[6:].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start_s, end_s = start_s.strip(), end_s.strip()
    try:
        if not start_s:
            if not end_s:
                return None
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, total_size - suffix)
            return start, total_size - 1
        start = int(start_s)
        if start < 0 or start >= total_size:
            return None
        if not end_s:
            return start, total_size - 1
        end = int(end_s)
        if end < start:
            return None
        return start, min(end, total_size - 1)
    except ValueError:
        return None


def decode_data_url_image(value: str, limit: int = MAX_SINGLE_REF_BYTES) -> tuple[bytes, str]:
    """Decode and validate a base64 data:image/(png|jpeg|webp) URL."""
    raw_str = str(value or "").strip()
    match = DATA_IMAGE_URL_RE.fullmatch(raw_str)
    if not match:
        raise ValueError("本地参考图格式须为 PNG、JPEG 或 WebP")
    declared_mime = match.group(1).lower()
    if declared_mime == "image/jpg":
        declared_mime = "image/jpeg"
    b64_payload = re.sub(r"\s+", "", match.group(2))
    # Quick upper-bound check before allocating decoded buffer
    if len(b64_payload) > ((limit + 2) // 3 * 4 + 4):
        raise ValueError("单张参考图大小不能超过 32 MiB")
    try:
        content = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("参考图 Base64 编码无效") from exc
    if not content or len(content) > limit:
        raise ValueError("单张参考图须非空且不超过 32 MiB")
    actual_mime, _ = detect_image_mime(content)
    if actual_mime != declared_mime:
        raise ValueError("参考图文件头与 MIME 类型不一致")
    return content, actual_mime


def _normalize_public_base(raw: str) -> str:
    candidate = str(raw or "").strip().rstrip("/")
    if not candidate:
        return ""
    try:
        seedream._public_url(candidate + "/", {"http", "https"})
    except ValueError:
        return ""
    parsed = urlsplit(candidate)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path.rstrip("/"), "", ""))


def resolve_public_base_url(headers: Mapping[str, str] | None = None, env_public_base: str = "") -> str:
    """Resolve a public HTTP(S) origin for Seedream origin fetches, rejecting loopback/private hosts."""
    configured = env_public_base or os.environ.get("XIAOAN_PUBLIC_BASE_URL") or os.environ.get("KLONG_PUBLIC_BASE_URL", "")
    if configured.strip():
        resolved = _normalize_public_base(configured)
        if resolved:
            return resolved
        return ""
    hdr = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
    origin = hdr.get("origin", "")
    if origin and origin.lower() != "null":
        resolved = _normalize_public_base(origin)
        if resolved:
            return resolved
    xf_host = hdr.get("x-forwarded-host", "").split(",", 1)[0].strip()
    host = xf_host or hdr.get("host", "").split(",", 1)[0].strip()
    if host:
        xf_proto = hdr.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        scheme = xf_proto if xf_proto in {"http", "https"} else "https"
        resolved = _normalize_public_base(f"{scheme}://{host}")
        if resolved:
            return resolved
    return ""


def _configured_ttl() -> int:
    raw = os.environ.get("XIAOAN_PUBLIC_REF_TTL") or os.environ.get("KLONG_PUBLIC_REF_TTL", "").strip()
    if raw:
        try:
            return max(MIN_REF_TTL, min(MAX_REF_TTL, int(raw)))
        except ValueError:
            pass
    return DEFAULT_REF_TTL


def _configured_max_store_bytes() -> int:
    raw = os.environ.get("XIAOAN_PUBLIC_REF_MAX_BYTES") or os.environ.get("KLONG_PUBLIC_REF_MAX_BYTES", "").strip()
    if raw:
        try:
            return max(MIN_STORE_BYTES, int(raw))
        except ValueError:
            pass
    return MAX_STORE_BYTES


class EphemeralRefStore:
    """Thread-safe, short-lived, single-job in-memory media store for upstream origin fetches."""

    def __init__(self, max_total_bytes: int | None = None) -> None:
        self._max_total_bytes = _configured_max_store_bytes() if max_total_bytes is None else max_total_bytes
        self._lock = threading.Lock()
        self._entries: dict[str, dict] = {}
        self._total_bytes = 0

    def _purge_expired_locked(self, now: float) -> None:
        expired = [tok for tok, item in self._entries.items() if item["expires_at"] <= now or item["remaining"] <= 0]
        for tok in expired:
            removed = self._entries.pop(tok, None)
            if removed:
                self._total_bytes = max(0, self._total_bytes - removed["size"])

    def register_media(
        self,
        data: bytes,
        mime: str = "",
        *,
        category: str = "image",
        owner_job: str = "",
        ttl: int | None = None,
        max_downloads: int | None = None,
    ) -> tuple[str, str]:
        cat = str(category or "image").strip().lower()
        actual_mime, ext = detect_media_mime(data, cat)
        if mime and not _compatible_mime(mime, actual_mime):
            raise ValueError("参考素材格式不匹配")
        raw = bytes(data)
        cap = _category_limit(cat)
        if len(raw) > cap:
            raise ValueError(f"单个参考文件大小不能超过 {cap // (1024 * 1024)} MiB")
        effective_ttl = max(MIN_REF_TTL, min(MAX_REF_TTL, int(ttl))) if ttl is not None else _configured_ttl()
        default_dl = DEFAULT_VIDEO_MAX_DOWNLOADS if cat == "video" else DEFAULT_MAX_DOWNLOADS
        effective_downloads = max(1, min(64, int(default_dl if max_downloads is None else max_downloads)))
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            if self._total_bytes + len(raw) > self._max_total_bytes:
                raise ValueError("临时参考素材缓存容量已满，请稍后再试")
            token = secrets.token_hex(32)
            filename = f"{token}{ext}"
            self._entries[filename] = {
                "token": filename,
                "data": raw,
                "mime": actual_mime,
                "size": len(raw),
                "owner_job": str(owner_job or ""),
                "expires_at": now + effective_ttl,
                "remaining": effective_downloads,
            }
            self._total_bytes += len(raw)
            return filename, f"/api/public-ref/{filename}"

    def register(
        self,
        data: bytes,
        mime: str = "",
        *,
        owner_job: str = "",
        ttl: int | None = None,
        max_downloads: int = DEFAULT_MAX_DOWNLOADS,
    ) -> tuple[str, str]:
        actual_mime, _ = detect_image_mime(data)
        if mime and mime.lower() != actual_mime:
            raise ValueError("参考图格式不匹配")
        return self.register_media(
            data,
            actual_mime,
            category="image",
            owner_job=owner_job,
            ttl=ttl,
            max_downloads=max_downloads,
        )

    def fetch(self, token_with_ext: str, *, consume: bool = True) -> tuple[bytes, str] | None:
        name = str(token_with_ext or "").strip().lower()
        if not PUBLIC_REF_TOKEN_RE.fullmatch(name):
            return None
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            item = self._entries.get(name)
            if not item or item["expires_at"] <= now or item["remaining"] <= 0:
                return None
            data = item["data"]
            mime = item["mime"]
            if consume:
                item["remaining"] -= 1
                if item["remaining"] <= 0:
                    removed = self._entries.pop(name, None)
                    if removed:
                        self._total_bytes = max(0, self._total_bytes - removed["size"])
            return data, mime

    def bind_job(self, tokens: list[str], owner_job: str) -> None:
        job_key = str(owner_job or "").strip()
        if not job_key or not tokens:
            return
        with self._lock:
            for tok in tokens:
                item = self._entries.get(str(tok or "").strip().lower())
                if item:
                    item["owner_job"] = job_key

    def revoke_tokens(self, tokens: list[str]) -> int:
        if not tokens:
            return 0
        removed_count = 0
        with self._lock:
            for tok in tokens:
                removed = self._entries.pop(str(tok or "").strip().lower(), None)
                if removed:
                    self._total_bytes = max(0, self._total_bytes - removed["size"])
                    removed_count += 1
        return removed_count

    def revoke_job(self, owner_job: str) -> int:
        job_key = str(owner_job or "").strip()
        if not job_key:
            return 0
        removed_count = 0
        with self._lock:
            targets = [tok for tok, item in self._entries.items() if item.get("owner_job") == job_key]
            for tok in targets:
                removed = self._entries.pop(tok, None)
                if removed:
                    self._total_bytes = max(0, self._total_bytes - removed["size"])
                    removed_count += 1
        return removed_count

    def active_count(self) -> int:
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            return len(self._entries)
