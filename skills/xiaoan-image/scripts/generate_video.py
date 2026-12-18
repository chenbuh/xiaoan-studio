#!/usr/bin/env python3
"""Generate videos through Klong's OpenAI-compatible async /v1/videos task API."""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import mimetypes
import re
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

import happywan
import h3_video
import sdj_video
from connection_store import DEFAULT_BASE_URL, resolve_cli_connection, resolve_output_directory, validate_base_url
from generation_manifest import now_iso, record_generation_manifest, validate_job_id
from pricing_catalog import video_model_spec

DEFAULT_VIDEO_MODEL = "seedance2.5"
MAX_VIDEO_BYTES = 512 * 1024 * 1024
MAX_UPLOAD_IMAGE_BYTES = 30 * 1024 * 1024
MAX_UPLOAD_VIDEO_BYTES = 256 * 1024 * 1024
MAX_UPLOAD_AUDIO_BYTES = 30 * 1024 * 1024
MAX_UPLOAD_TOTAL_BYTES = 480 * 1024 * 1024
USER_AGENT = "xiaoan-studio-video/1.2"
DEFAULT_OUTPUT_DIR = Path(resolve_output_directory()["path"])
TERMINAL_SUCCESS = {"completed", "succeeded", "success", "done", "finished"}
TERMINAL_FAILURE = {"failed", "error", "cancelled", "canceled", "expired", "rejected"}
TRANSIENT_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


def _guess_media_mime(path: Path, raw: bytes, category: str) -> str:
    if category == "image":
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if raw.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            return "image/webp"
        if raw.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
        guessed, _ = mimetypes.guess_type(path.name)
        return guessed if guessed and guessed.startswith("image/") else "image/png"
    if category == "video":
        ext = path.suffix.lower()
        if ext == ".mov":
            return "video/quicktime"
        if ext == ".webm" or raw.startswith(b"\x1a\x45\xdf\xa3"):
            return "video/webm"
        guessed, _ = mimetypes.guess_type(path.name)
        return guessed if guessed and guessed.startswith("video/") else "video/mp4"
    ext = path.suffix.lower()
    if ext == ".wav" or (raw.startswith(b"RIFF") and raw[8:12] == b"WAVE"):
        return "audio/wav"
    if ext == ".m4a":
        return "audio/mp4"
    if ext == ".aac":
        return "audio/aac"
    if ext == ".ogg":
        return "audio/ogg"
    if ext == ".flac":
        return "audio/flac"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed if guessed and guessed.startswith("audio/") else "audio/mpeg"


def _estimate_data_url_bytes(val: str) -> int:
    idx = val.find(";base64,")
    if idx < 0:
        return 0
    b64_len = max(0, len(val) - idx - 8)
    return (b64_len * 3) // 4


def _normalize_media_ref(raw_value: str, category: str, limit_bytes: int, total_tracker: list[int]) -> str:
    val = str(raw_value or "").strip()
    if not val:
        return ""
    low = val.lower()
    if low.startswith(("https://", "http://")):
        return val
    if low.startswith(f"data:{category}/") or (category == "audio" and low.startswith("data:video/mp4;base64,")):
        approx = _estimate_data_url_bytes(val)
        if approx > limit_bytes:
            raise ValueError(f"上传的 {category} 素材超过单文件上限 ({limit_bytes // (1024 * 1024)} MiB)")
        total_tracker[0] += approx
        if total_tracker[0] > MAX_UPLOAD_TOTAL_BYTES:
            raise ValueError("单次请求上传的参考素材总大小不能超过 100 MiB")
        return val
    path = Path(val).expanduser()
    if not path.is_file():
        raise ValueError(f"无效的 {category} 参考地址或本地文件不存在: {val[:120]}")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError(f"本地 {category} 参考文件为空: {path.name}")
    if size > limit_bytes:
        raise ValueError(f"本地 {category} 文件 {path.name} 超过上限 ({limit_bytes // (1024 * 1024)} MiB)")
    total_tracker[0] += size
    if total_tracker[0] > MAX_UPLOAD_TOTAL_BYTES:
        raise ValueError("单次请求上传的参考素材总大小不能超过 100 MiB")
    raw_bytes = path.read_bytes()
    mime = _guess_media_mime(path, raw_bytes, category)
    return f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


def build_video_submit_body(
    *,
    model: str,
    prompt: str,
    seconds: int,
    resolution: str,
    aspect_ratio: str,
    task_mode: str,
    ref_images: list[str],
    ref_videos: list[str],
    ref_audios: list[str],
    last_frame: str,
    grok_ref_mode: str = "auto",
    style: int = 0,
    seed: int | None = None,
    spec: dict[str, Any] | None = None,
    first_frame: str = "",
    generate_audio: bool | None = None,
    watermark: bool | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Construct an upstream-compliant /v1/videos JSON request body and return (body, effective_resolution, effective_mode)."""
    if model == "happywan":
        data = happywan.body({"prompt": prompt, "resolution": resolution, "seconds": seconds, "aspect_ratio": aspect_ratio,
                              "task_mode": task_mode, "reference_images": ref_images, "reference_videos": ref_videos,
                              "reference_audios": ref_audios, "first_frame": first_frame, "last_frame": last_frame,
                              "seed": seed, "generate_audio": generate_audio, "watermark": watermark})
        return data, data["resolution"], task_mode
    if h3_video.is_h3_model(model):
        data = h3_video.body({
            "model": h3_video.MODEL,
            "prompt": prompt,
            "duration": seconds,
            "resolution": resolution,
            "ratio": aspect_ratio,
            "first_frame": first_frame,
            "last_frame": last_frame,
            "reference_images": ref_images,
            "reference_videos": ref_videos,
            "reference_audios": ref_audios,
        })
        eff_mode = "image-to-video" if (first_frame or last_frame) else ("reference-to-video" if (ref_images or ref_videos) else "text-to-video")
        return data, data["resolution"], eff_mode
    spec_data = spec or video_model_spec(model)
    lower_model = model.lower()
    is_seedance = lower_model.startswith("seedance")
    clean_prompt = str(prompt or "").strip()
    eff_task_mode = task_mode if (is_seedance and task_mode in {"generate", "edit", "extend"}) else "generate"
    last_frame_val = str(last_frame or "").strip() if spec_data.get("supports_last_frame") else ""

    max_imgs = int(spec_data.get("max_reference_images", 10) or 0)
    max_vids = int(spec_data.get("max_reference_videos", 0) or 0)
    max_auds = int(spec_data.get("max_reference_audios", 0) or 0)
    max_total = int(spec_data.get("max_total_references", 20) or 20)

    if ref_videos and not spec_data.get("supports_reference_videos"):
        raise ValueError(f"模型 {model} 不支持参考视频（请改用 Seedance 系列、wan-3.0 或 magi2）")
    if ref_audios and not spec_data.get("supports_reference_audios"):
        raise ValueError(f"模型 {model} 不支持参考音频（请改用 Seedance 系列、wan-3.0、magi2 或 minimax-h3）")
    if max_imgs and len(ref_images) > max_imgs:
        raise ValueError(f"模型 {model} 最多支持 {max_imgs} 张参考图片（当前传入 {len(ref_images)} 张）")
    if max_vids and len(ref_videos) > max_vids:
        raise ValueError(f"模型 {model} 最多支持 {max_vids} 段参考视频（当前传入 {len(ref_videos)} 段）")
    if max_auds and len(ref_audios) > max_auds:
        raise ValueError(f"模型 {model} 最多支持 {max_auds} 段参考音频（当前传入 {len(ref_audios)} 段）")
    if (len(ref_images) + len(ref_videos) + len(ref_audios)) > max_total:
        raise ValueError(f"模型 {model} 单次最多支持 {max_total} 个多模态参考素材")

    eff_resolution = resolution.lower()
    if is_seedance and eff_task_mode in {"edit", "extend"}:
        if len(ref_videos) != 1 or ref_images or ref_audios or last_frame_val:
            raise ValueError("Seedance 视频编辑（edit）与续拍延长（extend）模式必须且只能传入 1 段参考视频，不能同时混传图片或音频")
        if eff_resolution in {"1080p", "4k"}:
            eff_resolution = "720p"
    elif is_seedance and ref_videos and eff_resolution in {"1080p", "4k"}:
        eff_resolution = "720p"

    is_grok = lower_model == "grok-imagine-video-1.5"
    grok_single_first = is_grok and len(ref_images) == 1 and not last_frame_val and grok_ref_mode != "reference"
    if is_grok and eff_resolution == "1080p" and (last_frame_val or len(ref_images) > 1 or (len(ref_images) == 1 and grok_ref_mode == "reference")):
        eff_resolution = "720p"

    if not clean_prompt and not grok_single_first:
        raise ValueError("请输入视频提示词（仅 grok-imagine-video-1.5 单张首帧模式可省略提示词）")

    body: dict[str, Any] = {
        "model": model,
        "seconds": seconds,
        "resolution": eff_resolution,
        "aspect_ratio": aspect_ratio,
    }
    if clean_prompt:
        body["prompt"] = clean_prompt

    if lower_model == "muse-video":
        if ref_images:
            body["reference_images"] = ref_images
        eff_mode = "image-to-video" if ref_images else "text-to-video"
        return body, eff_resolution, eff_mode

    if is_grok:
        if last_frame_val:
            body["last_frame"] = last_frame_val
            if len(ref_images) == 1:
                body["input_reference"] = ref_images[0]
            elif len(ref_images) > 1:
                body["input_reference"] = ref_images[0]
                body["reference_images"] = ref_images[1:]
        elif grok_single_first:
            body["input_reference"] = ref_images[0]
        elif ref_images:
            body["reference_images"] = ref_images
        eff_mode = "image-to-video" if (ref_images or last_frame_val) else "text-to-video"
        return body, eff_resolution, eff_mode

    if is_seedance:
        if eff_task_mode in {"edit", "extend"}:
            body["task_mode"] = eff_task_mode
            body["references"] = [{"type": "video", "source": ref_videos[0]}]
            return body, eff_resolution, eff_task_mode
        if last_frame_val:
            if ref_videos or ref_audios:
                raise ValueError("使用尾帧（last_frame）过渡控制时不能同时混传参考视频或参考音频")
            body["last_frame"] = last_frame_val
            if len(ref_images) == 1:
                body["first_frame"] = ref_images[0]
            elif len(ref_images) > 1:
                raise ValueError("Seedance 首尾帧过渡控制最多传入 1 张首帧图片 + 1 张尾帧图片")
            return body, eff_resolution, "image-to-video"
        if ref_videos or ref_audios:
            unified_refs: list[dict[str, str]] = []
            for src in ref_images:
                unified_refs.append({"type": "image", "role": "reference", "source": src})
            for src in ref_videos:
                unified_refs.append({"type": "video", "role": "reference", "source": src})
            for src in ref_audios:
                unified_refs.append({"type": "audio", "role": "reference", "source": src})
            body["references"] = unified_refs
            return body, eff_resolution, "reference-to-video"
        if ref_images:
            body["reference_images"] = ref_images
            return body, eff_resolution, "image-to-video"
        return body, eff_resolution, "text-to-video"

    # Wan 3.0, MAGI-2, and other multimodal OpenAI-video models
    active_modalities = (1 if ref_images else 0) + (1 if ref_videos else 0) + (1 if ref_audios else 0)
    if active_modalities >= 2:
        unified_mm: list[dict[str, str]] = []
        for src in ref_images:
            unified_mm.append({"type": "image", "source": src})
        for src in ref_videos:
            unified_mm.append({"type": "video", "source": src})
        for src in ref_audios:
            unified_mm.append({"type": "audio", "source": src})
        body["references"] = unified_mm
        eff_mode = "reference-to-video"
    elif ref_videos:
        body["reference_videos"] = ref_videos
        eff_mode = "reference-to-video"
    elif ref_audios:
        body["reference_audios"] = ref_audios
        eff_mode = "audio-to-video"
    elif ref_images:
        body["reference_images"] = ref_images
        eff_mode = "image-to-video"
    else:
        eff_mode = "text-to-video"
    return body, eff_resolution, eff_mode


class TransientVideoError(RuntimeError):
    """Temporary network or edge gateway error safe to retry."""


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    if ignore_eof:
        ctx.options |= ignore_eof
    return ctx


def api_endpoint(base_url: str, path: str) -> str:
    if not path.startswith("/"):
        raise ValueError("API endpoint path must start with /")
    return f"{validate_base_url(base_url)}{path}"


def read_limited(stream: BinaryIO, limit: int = MAX_VIDEO_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(min(1024 * 1024, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise RuntimeError(f"Video response exceeded {limit // (1024 * 1024)} MiB safety limit")
    return b"".join(chunks)


def request_json(url: str, api_key: str, payload: dict[str, Any] | None, timeout: int, *, retries: int = 3) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_exc: Exception | None = None
    ctx = _ssl_context()

    for attempt in range(max(1, retries)):
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "Connection": "close",
                "User-Agent": USER_AGENT,
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
            method="GET" if data is None else "POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read(4 * 1024 * 1024)
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                if not isinstance(parsed, dict):
                    raise RuntimeError("Video API response was not a JSON object")
                return parsed
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")
            msg = f"HTTP {exc.code}: {detail[:1000]}"
            if exc.code in TRANSIENT_HTTP_CODES:
                last_exc = TransientVideoError(msg)
                if attempt + 1 < retries:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                raise last_exc from exc
            raise RuntimeError(msg) from exc
        except (
            urllib.error.URLError,
            ssl.SSLError,
            http.client.HTTPException,
            ConnectionError,
            TimeoutError,
            OSError,
        ) as exc:
            reason = getattr(exc, "reason", exc)
            last_exc = TransientVideoError(f"Network error: {reason}")
            if attempt + 1 < retries:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise last_exc from exc

    assert last_exc is not None
    raise last_exc


def _decode_data_url_bytes(val: str, prefix: str) -> tuple[str, bytes, str] | None:
    m = re.match(r"^data:([a-z0-9.+-]+/[a-z0-9.+-]+)(?:;[^,]*)?;base64,([\s\S]+)$", val.strip(), re.IGNORECASE)
    if not m:
        return None
    mime = m.group(1).lower()
    raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)))
    ext = "bin"
    if "jpeg" in mime or "jpg" in mime:
        ext = "jpg"
    elif "webp" in mime:
        ext = "webp"
    elif "gif" in mime:
        ext = "gif"
    elif mime.startswith("image/"):
        ext = "png"
    elif "quicktime" in mime:
        ext = "mov"
    elif "webm" in mime:
        ext = "webm"
    elif mime.startswith("video/"):
        ext = "mp4"
    elif "wav" in mime:
        ext = "wav"
    elif "m4a" in mime or mime == "audio/mp4":
        ext = "m4a"
    elif "aac" in mime:
        ext = "aac"
    elif "ogg" in mime:
        ext = "ogg"
    elif "flac" in mime:
        ext = "flac"
    elif mime.startswith("audio/"):
        ext = "mp3"
    return f"{prefix}.{ext}", raw, mime


def build_video_multipart_body(
    *,
    model: str,
    prompt: str,
    seconds: int,
    effective_res: str,
    aspect_ratio: str,
    task_mode: str,
    ref_images: list[str],
    ref_videos: list[str],
    ref_audios: list[str],
    last_frame: str,
    grok_ref_mode: str = "auto",
    style: int = 0,
    seed: int | None = None,
    spec: dict[str, Any] | None = None,
) -> tuple[bytes, str] | None:
    """Encode binary data-URL references as native multipart/form-data to bypass New API JS VM decode limits."""
    all_refs = [*ref_images, *ref_videos, *ref_audios, *([last_frame] if last_frame else [])]
    if not any(str(v or "").strip().lower().startswith("data:") for v in all_refs):
        return None

    spec_data = spec or video_model_spec(model)
    lower_model = model.lower()
    is_seedance = lower_model.startswith("seedance")
    is_grok = lower_model == "grok-imagine-video-1.5"
    eff_task_mode = task_mode if (is_seedance and task_mode in {"generate", "edit", "extend"}) else "generate"
    safe_last_frame = str(last_frame or "").strip() if spec_data.get("supports_last_frame") else ""
    grok_single_first = is_grok and len(ref_images) == 1 and not safe_last_frame and grok_ref_mode != "reference"

    if h3_video.is_h3_model(model):
        return None
    if lower_model == "muse-video" and any(str(v or "").strip().lower().startswith(("http://", "https://")) for v in ref_images):
        return None

    text_parts: list[tuple[str, str]] = [("model", model)]
    clean_prompt = str(prompt or "").strip()
    if clean_prompt:
        text_parts.append(("prompt", clean_prompt))
    text_parts.append(("seconds", str(seconds)))
    text_parts.append(("resolution", effective_res))
    text_parts.append(("aspect_ratio", aspect_ratio))
    if is_seedance and eff_task_mode in {"edit", "extend"}:
        text_parts.append(("task_mode", eff_task_mode))

    file_parts: list[tuple[str, str, bytes, str]] = []

    def add_item(field: str, val: str, prefix: str) -> None:
        decoded = _decode_data_url_bytes(val, prefix)
        if decoded is not None:
            fname, raw_b, mime = decoded
            file_parts.append((field, fname, raw_b, mime))
        elif val.strip():
            text_parts.append((field, val.strip()))

    if lower_model == "muse-video":
        for idx, item in enumerate(ref_images, 1):
            add_item("input_reference", item, f"ref-image-{idx}")
    elif is_grok:
        if safe_last_frame:
            add_item("last_frame", safe_last_frame, "last-frame")
            if len(ref_images) >= 1:
                add_item("input_reference", ref_images[0], "first-frame")
            for idx, item in enumerate(ref_images[1:], 1):
                add_item("reference_images", item, f"ref-image-{idx}")
        elif grok_single_first:
            add_item("input_reference", ref_images[0], "first-frame")
        else:
            for idx, item in enumerate(ref_images, 1):
                add_item("reference_images", item, f"ref-image-{idx}")
    elif is_seedance and eff_task_mode in {"edit", "extend"}:
        add_item("reference_videos", ref_videos[0], "source-video")
    elif is_seedance and safe_last_frame:
        add_item("last_frame", safe_last_frame, "last-frame")
        if len(ref_images) == 1:
            add_item("first_frame", ref_images[0], "first-frame")
    else:
        for idx, item in enumerate(ref_images, 1):
            add_item("reference_images", item, f"ref-image-{idx}")
        for idx, item in enumerate(ref_videos, 1):
            add_item("reference_videos", item, f"ref-video-{idx}")
        for idx, item in enumerate(ref_audios, 1):
            add_item("reference_audios", item, f"ref-audio-{idx}")

    boundary = f"xiaoan-video-{secrets.token_hex(16)}"
    chunks: list[bytes] = []
    for name, value in text_parts:
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )
    for field_name, filename, content, mime_type in file_parts:
        safe_fn = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8")
        )
        chunks.extend((content, b"\r\n"))
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), boundary


def request_multipart_json(url: str, api_key: str, body: bytes, boundary: str, timeout: int, *, retries: int = 3) -> dict[str, Any]:
    last_exc: Exception | None = None
    ctx = _ssl_context()
    for attempt in range(max(1, retries)):
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "Connection": "close",
                "User-Agent": USER_AGENT,
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read(4 * 1024 * 1024)
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                if not isinstance(parsed, dict):
                    raise RuntimeError("Video API response was not a JSON object")
                return parsed
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")
            msg = f"HTTP {exc.code}: {detail[:1000]}"
            if exc.code in TRANSIENT_HTTP_CODES:
                last_exc = TransientVideoError(msg)
                if attempt + 1 < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_exc from exc
            raise RuntimeError(msg) from exc
        except (
            urllib.error.URLError,
            ssl.SSLError,
            http.client.HTTPException,
            ConnectionError,
            TimeoutError,
            OSError,
        ) as exc:
            reason = getattr(exc, "reason", exc)
            last_exc = TransientVideoError(f"Network error: {reason}")
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise last_exc from exc
    assert last_exc is not None
    raise last_exc


def validate_video_bytes(content: bytes) -> str:
    if len(content) >= 12 and content[4:8] == b"ftyp":
        return "video/mp4"
    if content.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    raise RuntimeError("Downloaded payload is not a valid MP4 or WebM video file")


def video_extension(mime_type: str) -> str:
    return ".webm" if "webm" in mime_type.lower() else ".mp4"


def extract_video_url(status_payload: dict[str, Any]) -> str:
    for key in ("video_url", "url", "download_url", "content_url"):
        val = status_payload.get(key)
        if isinstance(val, str) and val.lower().startswith(("https://", "http://")):
            return val.strip()
    output = status_payload.get("output")
    if isinstance(output, dict):
        for key in ("video_url", "url"):
            val = output.get(key)
            if isinstance(val, str) and val.lower().startswith(("https://", "http://")):
                return val.strip()
    data = status_payload.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        val = data[0].get("url") or data[0].get("video_url")
        if isinstance(val, str) and val.lower().startswith(("https://", "http://")):
            return val.strip()
    elif isinstance(data, dict):
        val = data.get("url") or data.get("video_url")
        if isinstance(val, str) and val.lower().startswith(("https://", "http://")):
            return val.strip()
    return ""


def download_video_content(base_url: str, api_key: str, task_id: str, direct_url: str, timeout: int) -> tuple[bytes, str, str]:
    targets: list[tuple[str, dict[str, str]]] = []
    base_host = urllib.parse.urlparse(validate_base_url(base_url)).netloc.lower()
    if direct_url:
        direct_host = urllib.parse.urlparse(direct_url).netloc.lower()
        same_gateway = bool(base_host and direct_host == base_host) or "/v1/videos/" in direct_url
        direct_headers = {"User-Agent": USER_AGENT, "Connection": "close"}
        if same_gateway:
            direct_headers["Authorization"] = f"Bearer {api_key}"
        targets.append((direct_url, direct_headers))
    content_endpoint = api_endpoint(base_url, f"/v1/videos/{task_id}/content")
    if not direct_url or direct_url.rstrip("/") != content_endpoint.rstrip("/"):
        targets.append((content_endpoint, {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT, "Connection": "close"}))

    ctx = _ssl_context()
    last_error: Exception | None = None
    for url, headers in targets:
        for attempt in range(5):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                    body = read_limited(resp)
                    mime = validate_video_bytes(body)
                    return body, mime, direct_url or url
            except Exception as exc:
                last_error = exc
                if attempt < 4:
                    time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to download completed video: {last_error}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_VIDEO_MODEL, help="Video model ID (e.g. seedance2.5, wan-3.0).")
    parser.add_argument("--prompt", default="", help="Video generation prompt.")
    parser.add_argument("--seconds", type=int, default=5, help="Duration in seconds (2-30).")
    parser.add_argument("--resolution", default="720p", help="Resolution preset (e.g. 480p, 720p, 1080p, 2K, 4k) or pixel dimensions (e.g. 1280x720 for xiaoan-sdj).")
    parser.add_argument("--aspect-ratio", default=None, help="Aspect ratio, e.g. 16:9, 9:16, 1:1.")
    parser.add_argument("--task-mode", default="generate", choices=("generate", "reference", "edit", "extend"))
    parser.add_argument("--style", type=int, default=0, help="Deprecated legacy style option.")
    parser.add_argument("--seed", type=int, default=None, help="Optional random seed.")
    parser.add_argument("--generate-audio", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--use-context-ir", action=argparse.BooleanOptionalAction, default=None, help="Enable context IR (MiniMax-H3, caps duration to 4-15s).")
    parser.add_argument("--skill-id", default="", help="Optional skill ID (MiniMax-H3, requires --use-context-ir).")
    parser.add_argument("--mute-audio", action=argparse.BooleanOptionalAction, default=None, help="Mute generated audio (MiniMax-H3).")
    parser.add_argument("--aigc-watermark", action=argparse.BooleanOptionalAction, default=None, help="Add AIGC watermark (MiniMax-H3).")
    parser.add_argument("--return-last-frame", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--watermark", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--camera-fixed", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--prompt-extend", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--negative-prompt", default="")
    parser.add_argument("--frames", type=int, default=None)
    parser.add_argument("--fps", type=int, default=None)
    parser.add_argument("--service-tier", default="")
    parser.add_argument("--execution-expires-after", type=int, default=None)
    parser.add_argument("--priority", type=int, default=None)
    parser.add_argument("--output-format", default="")
    parser.add_argument("--draft", action="store_true")
    parser.add_argument("--draft-task-id", default="")
    parser.add_argument("--grok-ref-mode", default="auto", choices=("auto", "first_frame", "reference"), help="Grok single-image reference mode.")
    parser.add_argument("--first-frame", default="", help="Optional starting frame HTTPS URL, data URL, or local image file.")
    parser.add_argument("--reference-image", action="append", default=[], help="Reference image HTTPS URL, data URL, or local file (repeatable).")
    parser.add_argument("--reference-video", "--video-url", dest="reference_video", action="append", default=[], help="Reference video HTTPS URL, data URL, or local .mp4/.mov/.webm file (repeatable).")
    parser.add_argument("--reference-audio", action="append", default=[], help="Reference audio HTTPS URL, data URL, or local .mp3/.wav/.m4a file (repeatable).")
    parser.add_argument("--last-frame", default="", help="Optional ending frame HTTPS URL, data URL, or local image file.")
    parser.add_argument("--payload-json", default="", help=argparse.SUPPRESS)
    parser.add_argument("--resume-task-id", default="", help="Resume polling/downloading an existing remote task_id.")
    parser.add_argument("--output", help="Output video path (.mp4).")
    parser.add_argument("--name", help="Task name shown in Studio history.")
    parser.add_argument("--job-id", help="Stable task ID used by Studio history.")
    parser.add_argument("--gallery-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--no-history", action="store_true")
    parser.add_argument("--connection-id", default="", help=argparse.SUPPRESS)
    parser.add_argument("--connection-name", default="", help=argparse.SUPPRESS)
    parser.add_argument("--base-url", help="Override API base URL.")
    parser.add_argument("--timeout", type=int, default=900, help="Max total wait seconds (default 900).")
    parser.add_argument("--poll-interval", type=float, default=4.0, help="Poll interval seconds.")
    parser.add_argument("--no-progress", action="store_true")
    args = parser.parse_args()
    if args.task_mode == "reference" and args.model not in ("happywan", "sdj-2.5", "sdj-2.6-flash"):
        parser.error("reference 任务模式适用于 HappyWan、sdj-2.5 或 sdj-2.6-flash")
    if not args.output:
        filename = datetime.now().strftime("video-%Y%m%d-%H%M%S-%f.mp4")
        args.output = str(DEFAULT_OUTPUT_DIR / filename)
    if args.job_id:
        args.job_id = validate_job_id(args.job_id)
    if not 1 <= args.seconds <= 60:
        parser.error("--seconds must be between 1 and 60")
    return args


def main() -> int:
    args = parse_args()
    is_happywan = args.model == "happywan"
    is_sdj = sdj_video.is_json_model(args.model)
    is_h3 = h3_video.is_h3_model(args.model)
    if is_h3:
        args.model = h3_video.MODEL
    is_managed = is_happywan or is_sdj or is_h3
    if not is_sdj and args.resolution not in ("480p", "720", "720p", "720P", "768p", "768P", "1080p", "1080P", "1088p", "1440p", "2k", "2K", "4k", "4K"):
        print(f"不支持的分辨率：{args.resolution}", file=sys.stderr)
        return 2
    if args.aspect_ratio is None and not is_managed:
        args.aspect_ratio = "16:9"
    messages: list[str] = []

    def emit(line: str) -> None:
        messages.append(line)
        del messages[:-80]
        if not args.no_progress:
            print(line, file=sys.stderr, flush=True)

    try:
        connection = resolve_cli_connection(
            process_connection_id=args.connection_id,
            process_connection_name=args.connection_name,
            target_model=args.model,
        )
        base_url = validate_base_url(args.base_url or connection.get("base_url")).rstrip("/")
        api_key = connection["api_key"]
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    output = Path(args.output).expanduser().resolve()
    gallery_dir = Path(args.gallery_dir).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    spec = video_model_spec(args.model)
    seconds = args.seconds if is_managed else max(int(spec.get("min_seconds", 1)), min(int(spec.get("max_seconds", 30)), int(args.seconds)))

    extra_payload: dict[str, Any] = {}
    if args.payload_json:
        try:
            loaded = json.loads(Path(args.payload_json).read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                extra_payload = loaded
        except (OSError, ValueError) as exc:
            print(f"Failed to read payload JSON: {exc}", file=sys.stderr)
            return 2

    raw_first = str(extra_payload.get("first_frame") or args.first_frame or "").strip()
    raw_images = ([raw_first] if raw_first and not is_managed else []) + list(args.reference_image or []) + list(extra_payload.get("reference_images") or [])
    raw_videos = list(args.reference_video or []) + list(extra_payload.get("reference_videos") or [])
    raw_audios = list(args.reference_audio or []) + list(extra_payload.get("reference_audios") or [])
    raw_last = str(extra_payload.get("last_frame") or args.last_frame or "").strip()
    grok_ref_mode = str(extra_payload.get("grok_ref_mode") or args.grok_ref_mode or "auto").strip().lower()
    seed_val = extra_payload.get("seed") if extra_payload.get("seed") is not None else args.seed
    if seed_val is not None and not is_managed:
        try:
            seed_val = int(seed_val)
        except (TypeError, ValueError):
            seed_val = None

    total_upload_tracker = [0]
    try:
        if is_happywan and args.resume_task_id:
            happywan.task_id(args.resume_task_id)
            refs, ref_videos, ref_audios, last_frame_norm = raw_images, raw_videos, raw_audios, raw_last
            submit_body = {**extra_payload, "ratio": args.aspect_ratio or ("adaptive" if raw_videos else "16:9")}
            args.aspect_ratio = submit_body["ratio"]
        elif is_happywan:
            # Only direct CLI image arguments may be local paths. Studio passes validated URLs or gallery image bytes.
            def picture(value):
                if not value or str(value).startswith(("http://", "https://", "data:")):
                    return value
                return _normalize_media_ref(value, "image", MAX_UPLOAD_IMAGE_BYTES, total_upload_tracker)
            refs = [picture(value) for value in raw_images]
            ref_videos, ref_audios = raw_videos, raw_audios
            last_frame_norm = picture(raw_last)
            submit_body, _, _ = build_video_submit_body(model=args.model, prompt=args.prompt, seconds=seconds,
                resolution=args.resolution, aspect_ratio=args.aspect_ratio, task_mode=args.task_mode,
                ref_images=refs, ref_videos=ref_videos, ref_audios=ref_audios, first_frame=picture(raw_first),
                last_frame=last_frame_norm, seed=seed_val, generate_audio=extra_payload.get("generate_audio", args.generate_audio),
                watermark=extra_payload.get("watermark", args.watermark))
            args.aspect_ratio = submit_body["ratio"]
        elif is_sdj and args.resume_task_id:
            happywan.task_id(args.resume_task_id)
            refs, ref_videos, ref_audios, last_frame_norm = raw_images, raw_videos, raw_audios, raw_last
            submit_body = {**extra_payload}
            if args.aspect_ratio is None:
                args.aspect_ratio = str(extra_payload.get("aspect_ratio") or extra_payload.get("ratio") or "")
        elif is_sdj:
            refs, ref_videos, ref_audios, last_frame_norm = raw_images, raw_videos, raw_audios, raw_last
            draft_task = str(extra_payload.get("draft_task_id") or args.draft_task_id or "").strip()
            frames_val = extra_payload.get("frames") if extra_payload.get("frames") is not None else args.frames
            if draft_task:
                sdj_payload = {
                    "model": args.model,
                    "draft_task_id": draft_task,
                    "resolution": extra_payload.get("resolution") or args.resolution,
                }
            else:
                sdj_payload = {
                    "model": args.model,
                    "prompt": args.prompt,
                    "resolution": extra_payload.get("resolution") or args.resolution,
                    "ratio": extra_payload.get("ratio") or extra_payload.get("aspect_ratio") or args.aspect_ratio or "",
                    "task_mode": extra_payload.get("task_mode", args.task_mode),
                    "reference_images": refs,
                    "reference_videos": ref_videos,
                    "reference_audios": ref_audios,
                    "first_frame": raw_first,
                    "last_frame": last_frame_norm,
                    "seed": seed_val,
                    "generate_audio": extra_payload.get("generate_audio", args.generate_audio),
                    "return_last_frame": extra_payload.get("return_last_frame", args.return_last_frame),
                    "watermark": extra_payload.get("watermark", args.watermark),
                    "camera_fixed": extra_payload.get("camera_fixed", args.camera_fixed),
                    "prompt_extend": extra_payload.get("prompt_extend", args.prompt_extend),
                    "negative_prompt": extra_payload.get("negative_prompt", args.negative_prompt),
                    "fps": extra_payload.get("fps") if extra_payload.get("fps") is not None else args.fps,
                    "service_tier": extra_payload.get("service_tier") or args.service_tier or None,
                    "execution_expires_after": extra_payload.get("execution_expires_after") if extra_payload.get("execution_expires_after") is not None else args.execution_expires_after,
                    "priority": extra_payload.get("priority") if extra_payload.get("priority") is not None else args.priority,
                    "output_format": extra_payload.get("output_format") or args.output_format or None,
                    "draft": extra_payload.get("draft", args.draft or None),
                }
                if "content" in extra_payload and extra_payload["content"]:
                    sdj_payload["content"] = extra_payload["content"]
                    sdj_payload.pop("prompt", None)
                if frames_val is not None and str(frames_val).strip() != "":
                    sdj_payload["frames"] = int(frames_val)
                else:
                    sdj_payload["duration"] = extra_payload.get("duration") if extra_payload.get("duration") is not None else seconds
            submit_body = sdj_video.body(sdj_payload)
            args.resolution = submit_body.get("resolution", args.resolution)
            args.aspect_ratio = submit_body.get("ratio") or submit_body.get("aspect_ratio") or ""
            seconds = submit_body.get("duration") or (max(1, round(submit_body["frames"] / 24)) if "frames" in submit_body else seconds)
        elif is_h3 and args.resume_task_id:
            happywan.task_id(args.resume_task_id)
            refs, ref_videos, ref_audios, last_frame_norm = raw_images, raw_videos, raw_audios, raw_last
            submit_body = {**extra_payload}
            if args.aspect_ratio is None:
                args.aspect_ratio = str(extra_payload.get("ratio") or extra_payload.get("aspect_ratio") or "16:9")
        elif is_h3:
            refs, ref_videos, ref_audios, last_frame_norm = raw_images, raw_videos, raw_audios, raw_last
            h3_payload: dict[str, Any] = {
                "model": h3_video.MODEL,
                "prompt": extra_payload.get("prompt") if extra_payload.get("prompt") is not None else args.prompt,
                "resolution": extra_payload.get("resolution") or args.resolution,
                "ratio": extra_payload.get("ratio") or extra_payload.get("aspect_ratio") or args.aspect_ratio or "16:9",
                "first_frame": raw_first,
                "last_frame": last_frame_norm,
                "reference_images": refs,
                "reference_videos": ref_videos,
                "reference_audios": ref_audios,
                "use_context_ir": extra_payload.get("use_context_ir", args.use_context_ir),
                "skill_id": extra_payload.get("skill_id") or args.skill_id,
                "mute_audio": extra_payload.get("mute_audio", args.mute_audio),
                "aigc_watermark": extra_payload.get("aigc_watermark", args.aigc_watermark),
            }
            if "duration" in extra_payload:
                h3_payload["duration"] = extra_payload["duration"]
            if "seconds" in extra_payload:
                h3_payload["seconds"] = extra_payload["seconds"]
            if "duration" not in extra_payload and "seconds" not in extra_payload:
                h3_payload["duration"] = seconds
            for passthrough in ("metadata", "content", "callback_url", "callback_token"):
                if passthrough in extra_payload:
                    h3_payload[passthrough] = extra_payload[passthrough]
            submit_body = h3_video.body(h3_payload)
            args.model = submit_body["model"]
            args.resolution = submit_body["resolution"]
            args.aspect_ratio = submit_body["ratio"]
            seconds = submit_body["duration"]
        else:
            refs = [
                _normalize_media_ref(u, "image", MAX_UPLOAD_IMAGE_BYTES, total_upload_tracker)
                for u in raw_images
                if str(u or "").strip()
            ]
            ref_videos = [
                _normalize_media_ref(u, "video", MAX_UPLOAD_VIDEO_BYTES, total_upload_tracker)
                for u in raw_videos
                if str(u or "").strip()
            ]
            ref_audios = [
                _normalize_media_ref(u, "audio", MAX_UPLOAD_AUDIO_BYTES, total_upload_tracker)
                for u in raw_audios
                if str(u or "").strip()
            ]
            last_frame_norm = (
                _normalize_media_ref(raw_last, "image", MAX_UPLOAD_IMAGE_BYTES, total_upload_tracker)
                if raw_last
                else ""
            )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    mode = (
        args.task_mode
        if args.task_mode in {"edit", "extend"}
        else ("reference-to-video" if (ref_videos or (refs and ref_audios)) else ("audio-to-video" if ref_audios else ("image-to-video" if (refs or last_frame_norm) else "text-to-video")))
    )
    job_id = args.job_id or f"video-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"
    job_name = str(args.name or output.stem).strip()[:120] or output.stem
    created_at = now_iso()
    started_mono = time.monotonic()

    history_enabled = not args.no_history
    if history_enabled:
        try:
            output.relative_to(gallery_dir)
        except ValueError:
            history_enabled = False

    manifest_payload = {
        "media_type": "video",
        "prompt": args.prompt,
        "protocol": "openai-video",
        "mode": mode,
        "aspect_ratio": args.aspect_ratio,
        "resolution": args.resolution,
        "seconds": seconds,
    }
    if is_happywan:
        manifest_payload.update({field: submit_body[field] for field in happywan.PARAMS if field in submit_body})
        manifest_payload["task_mode"] = args.task_mode
        if args.task_mode != "generate":
            mode = args.task_mode
        elif raw_first:
            mode = "image-to-video"
        manifest_payload["mode"] = mode
    elif is_sdj:
        manifest_payload.update({field: submit_body[field] for field in sdj_video.PARAMS if field in submit_body})
        manifest_payload["task_mode"] = args.task_mode
        if submit_body.get("draft_task_id"):
            mode = "draft-upgrade"
        elif args.task_mode != "generate":
            mode = args.task_mode
        elif raw_first:
            mode = "image-to-video"
        manifest_payload["mode"] = mode
    elif is_h3:
        manifest_payload.update({field: submit_body[field] for field in h3_video.PARAMS if field in submit_body})
        if raw_first or last_frame_norm:
            mode = "image-to-video"
        elif refs or ref_videos or ref_audios:
            mode = "reference-to-video"
        manifest_payload["mode"] = mode
    job_context = {
        "id": job_id,
        "media_type": "video",
        "name": job_name,
        "created_at": created_at,
        "started_at": created_at,
        "prompt": args.prompt,
        "model": args.model,
        "connection_id": connection["id"],
        "connection_name": connection["name"],
        "protocol": "openai-video",
        "aspect_ratio": args.aspect_ratio,
        "resolution": args.resolution,
        "seconds": seconds,
        "count": 1,
        "concurrency": 1,
    }

    history_manifest = None

    def persist(status: str, result: dict[str, Any], error: str = "", completed_at: str = "") -> None:
        nonlocal history_manifest
        if not history_enabled:
            return
        job_doc = {
            **job_context,
            "status": status,
            "completed_at": completed_at,
            "progress": list(messages),
            "error": error,
        }
        try:
            _, target = record_generation_manifest(gallery_dir, job_doc, manifest_payload, result)
            history_manifest = str(target)
        except (OSError, TypeError, ValueError):
            pass

    emit(f"[start] model={args.model} mode={mode} seconds={seconds}s resolution={args.resolution} ratio={args.aspect_ratio}")
    persist("running", {"media_type": "video", "model": args.model, "mode": mode})

    try:
        resume_id = str(args.resume_task_id or "").strip()
        if is_managed:
            def task_event(event, remote):
                if event == "warning":
                    try:
                        warn_obj = json.loads(remote)
                    except ValueError:
                        warn_obj = {"code": "", "message": str(remote)}
                    job_context["warning"] = warn_obj
                    emit(f"[warning] {json.dumps(warn_obj, ensure_ascii=False)}")
                    persist("running", {"media_type": "video", "mode": mode, "remote_task_id": job_context.get("remote_task_id", ""), "warning": warn_obj})
                    return
                emit(f"[{event}] task_id={remote}")
                job_context["remote_task_id"] = remote
                if event in ("queued", "in_progress", "unknown", "completed", "failed"):
                    job_context["remote_status"] = event
                persist("running", {"media_type": "video", "mode": mode, "remote_task_id": remote})
            runner = happywan if is_happywan else (sdj_video if is_sdj else h3_video)
            remote_task_id, status_payload = runner.run(base_url, api_key, submit_body, resume_id,
                                                        args.timeout, args.poll_interval, task_event)
            if isinstance(status_payload.get("usage"), dict):
                job_context["usage"] = status_payload["usage"]
            if is_sdj:
                direct_url = sdj_video.extract_video_url(status_payload)
                if direct_url.startswith("https://") and not re.search(rf"/v1/videos/{re.escape(remote_task_id)}/content(?:\?|$)", direct_url):
                    job_context["video_url"] = direct_url
                jm_url = str(status_payload.get("jm_video_url") or (status_payload.get("result") or {}).get("jm_video_url") or "").strip()
                if jm_url.startswith("https://"):
                    job_context["jm_video_url"] = jm_url
                last_frame_dl = sdj_video.extract_last_frame_url(status_payload)
                if last_frame_dl:
                    job_context["last_frame_url"] = last_frame_dl
                if status_payload.get("draft") is True:
                    job_context["draft"] = True
                if status_payload.get("upgrade_expires_at"):
                    job_context["upgrade_expires_at"] = status_payload["upgrade_expires_at"]
            if is_h3:
                final_warn = h3_video.extract_warning(status_payload)
                if final_warn:
                    job_context["warning"] = final_warn
            download_target = status_payload if (is_h3 or is_sdj) else status_payload.get("video_url")
            video_bytes, mime_type, remote_url = runner.download(base_url, api_key, remote_task_id,
                download_target, 180, MAX_VIDEO_BYTES)
        else:
            if resume_id:
                remote_task_id = resume_id
                job_context["remote_task_id"] = remote_task_id
                emit(f"[resumed] task_id={remote_task_id}")
                status_payload = request_json(
                    api_endpoint(base_url, f"/v1/videos/{remote_task_id}"),
                    api_key,
                    None,
                    timeout=35,
                    retries=4,
                )
                elapsed = time.monotonic() - started_mono
                cur = str(status_payload.get("status") or status_payload.get("state") or "processing").lower()
                pct = status_payload.get("progress")
                pct_str = f" progress={pct}%" if isinstance(pct, (int, float)) else ""
                emit(f"[polling] task_id={remote_task_id} status={cur}{pct_str} elapsed={elapsed:.1f}s")
            else:
                submit_body, eff_resolution, eff_mode = build_video_submit_body(
                    model=args.model,
                    prompt=args.prompt,
                    seconds=seconds,
                    resolution=args.resolution,
                    aspect_ratio=args.aspect_ratio,
                    task_mode=args.task_mode,
                    ref_images=refs,
                    ref_videos=ref_videos,
                    ref_audios=ref_audios,
                    last_frame=last_frame_norm,
                    grok_ref_mode=grok_ref_mode,
                    style=int(getattr(args, "style", 0) or 0),
                    seed=seed_val,
                    spec=spec,
                )
                mode = eff_mode
                manifest_payload["mode"] = eff_mode
                manifest_payload["resolution"] = eff_resolution
                job_context["resolution"] = eff_resolution

                multipart_payload = build_video_multipart_body(
                    model=args.model,
                    prompt=args.prompt,
                    seconds=seconds,
                    effective_res=eff_resolution,
                    aspect_ratio=args.aspect_ratio,
                    task_mode=args.task_mode,
                    ref_images=refs,
                    ref_videos=ref_videos,
                    ref_audios=ref_audios,
                    last_frame=last_frame_norm,
                    grok_ref_mode=grok_ref_mode,
                    style=int(getattr(args, "style", 0) or 0),
                    seed=seed_val,
                    spec=spec,
                )
                if multipart_payload is not None:
                    mp_bytes, mp_boundary = multipart_payload
                    created = request_multipart_json(api_endpoint(base_url, "/v1/videos"), api_key, mp_bytes, mp_boundary, timeout=180, retries=3)
                else:
                    created = request_json(api_endpoint(base_url, "/v1/videos"), api_key, submit_body, timeout=120, retries=3)
                remote_task_id = str(created.get("id") or created.get("task_id") or (created.get("data") or {}).get("id") or "").strip()
                if not remote_task_id:
                    raise RuntimeError(f"Video submit response did not include a task id: {json.dumps(created, ensure_ascii=False)[:300]}")
                job_context["remote_task_id"] = remote_task_id
                emit(f"[submitted] task_id={remote_task_id}")
                persist("running", {"media_type": "video", "model": args.model, "mode": mode, "remote_task_id": remote_task_id})
                status_payload = created

            deadline = started_mono + max(60, args.timeout)
            consecutive_poll_errors = 0
            while True:
                muse_st = str(status_payload.get("muse_status") or "").strip().lower()
                if muse_st in {"unknown", "needs_review"}:
                    raise RuntimeError(
                        f"Muse 视频任务状态待确认 (muse_status={muse_st}, task_id={remote_task_id})，上游仍在核实或审核中，请勿盲目重复提交以免重复扣费"
                    )
                raw_status = str(status_payload.get("status") or status_payload.get("state") or "").strip().lower()
                if raw_status in TERMINAL_SUCCESS:
                    break
                if raw_status in TERMINAL_FAILURE:
                    err_detail = (
                        status_payload.get("error")
                        or status_payload.get("fail_reason")
                        or status_payload.get("message")
                        or f"Upstream video task ended with status={raw_status}"
                    )
                    if isinstance(err_detail, dict):
                        err_detail = err_detail.get("message") or json.dumps(err_detail, ensure_ascii=False)
                    raise RuntimeError(str(err_detail))

                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Video task {remote_task_id} timed out after {args.timeout}s (last status={raw_status or 'running'})")

                time.sleep(max(1.5, args.poll_interval))
                try:
                    status_payload = request_json(
                        api_endpoint(base_url, f"/v1/videos/{remote_task_id}"),
                        api_key,
                        None,
                        timeout=35,
                        retries=3,
                    )
                    consecutive_poll_errors = 0
                except TransientVideoError as poll_exc:
                    consecutive_poll_errors += 1
                    elapsed = time.monotonic() - started_mono
                    emit(f"[polling-retry] task_id={remote_task_id} retry={consecutive_poll_errors}/12 elapsed={elapsed:.1f}s")
                    if consecutive_poll_errors >= 12:
                        raise poll_exc
                    continue

                elapsed = time.monotonic() - started_mono
                cur = str(status_payload.get("status") or status_payload.get("state") or "processing").lower()
                pct = status_payload.get("progress")
                pct_str = f" progress={pct}%" if isinstance(pct, (int, float)) else ""
                emit(f"[polling] task_id={remote_task_id} status={cur}{pct_str} elapsed={elapsed:.1f}s")

            direct_url = extract_video_url(status_payload)
            emit(f"[downloading] task_id={remote_task_id}")
            video_bytes, mime_type, remote_url = download_video_content(
                base_url, api_key, remote_task_id, direct_url, timeout=180
            )
        final_output = output.with_suffix(video_extension(mime_type))
        if is_managed:
            temp_output = final_output.with_name(f".{final_output.name}.{secrets.token_hex(5)}.tmp")
            try:
                temp_output.write_bytes(video_bytes)
                temp_output.replace(final_output)
            finally:
                temp_output.unlink(missing_ok=True)
        else:
            final_output.write_bytes(video_bytes)
        total_duration = round(time.monotonic() - started_mono, 3)
        emit(f"[complete] duration={total_duration:.1f}s size={len(video_bytes) / (1024 * 1024):.2f}MiB output={final_output.name}")

        video_entry: dict[str, Any] = {
            "index": 1,
            "bytes": len(video_bytes),
            "mime_type": mime_type,
            "seconds": seconds,
            "resolution": args.resolution,
            "aspect_ratio": args.aspect_ratio,
            "duration_seconds": total_duration,
            "remote_task_id": remote_task_id,
            "output": str(final_output),
        }
        if remote_url:
            video_entry["remote_url"] = remote_url

        completed_at = now_iso()
        result = {
            "media_type": "video",
            "model": args.model,
            "protocol": "openai-video",
            "mode": mode,
            "remote_task_id": remote_task_id,
            "requested": 1,
            "concurrency": 1,
            "succeeded": 1,
            "failed": 0,
            "duration_seconds": total_duration,
            "videos": [video_entry],
            "images": [],
            "failures": [],
        }
        if is_managed and isinstance(status_payload.get("usage"), dict):
            result["usage"] = status_payload["usage"]
            video_entry["usage"] = status_payload["usage"]
        if is_managed:
            result["remote_status"] = "completed"
        if is_h3 and isinstance(job_context.get("warning"), dict):
            result["warning"] = job_context["warning"]
        if is_sdj:
            for meta_key in ("video_url", "jm_video_url", "last_frame_url", "draft", "upgrade_expires_at"):
                if meta_key in job_context:
                    result[meta_key] = job_context[meta_key]
                    video_entry[meta_key] = job_context[meta_key]
        persist("completed", result, "", completed_at)
        print(json.dumps({
            **job_context,
            "status": "completed",
            "completed_at": completed_at,
            "progress": list(messages),
            "error": "",
            "history_manifest": history_manifest,
            "result": result,
        }, ensure_ascii=False))
        return 0
    except (RuntimeError, ValueError, OSError) as exc:
        completed_at = now_iso()
        total_duration = round(max(0.0, time.monotonic() - started_mono), 3)
        err_text = str(exc)
        recoverable = (
            is_managed or isinstance(exc, TransientVideoError)
            or "timed out" in err_text.lower()
            or "failed to download completed video" in err_text.lower()
            or "muse_status=" in err_text.lower()
        )
        saved_task_id = job_context.get("remote_task_id", "") if recoverable else ""
        if not recoverable:
            job_context.pop("remote_task_id", None)
        emit(f"[failed] duration={total_duration:.1f}s reason={exc}")
        result = {
            "media_type": "video",
            "model": args.model,
            "protocol": "openai-video",
            "mode": mode,
            "remote_task_id": saved_task_id,
            **({"remote_status": job_context.get("remote_status", "")} if is_managed else {}),
            "requested": 1,
            "concurrency": 1,
            "succeeded": 0,
            "failed": 1,
            "duration_seconds": total_duration,
            "videos": [],
            "images": [],
            "failures": [{"index": 1, "error": err_text, "duration_seconds": total_duration}],
        }
        if is_managed and isinstance(job_context.get("usage"), dict):
            result["usage"] = job_context["usage"]
        persist("failed", result, err_text, completed_at)
        print(json.dumps({
            **job_context,
            "status": "failed",
            "completed_at": completed_at,
            "progress": list(messages),
            "error": str(exc),
            "history_manifest": history_manifest,
            "result": result,
        }, ensure_ascii=False))
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
