"""MiniMax-H3 (/v1/videos) official JSON request, polling, warning, and download helpers."""
from __future__ import annotations

import json
import time
from typing import Any, Callable
from urllib.parse import urljoin

import happywan
import seedream

MODEL = "MiniMax-H3"
MODELS = (MODEL,)
RESOLUTIONS = ("720p", "1080P", "2K", "4K")
RESOLUTION_ALIASES = {
    "720": "720p",
    "720p": "720p",
    "768p": "720p",
    "1080p": "1080P",
    "2k": "2K",
    "4k": "4K",
}
RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
POLL_STATES = {"queued", "in_progress", "unknown"}
FAILURE_STATES = {"failed", "error", "cancelled", "canceled", "rejected"}
SUCCESS_STATES = {"completed", "succeeded"}
FORBIDDEN_FIELDS = ("callback_url", "callback_token")
PARAMS = (
    "ratio",
    "use_context_ir",
    "skill_id",
    "mute_audio",
    "aigc_watermark",
    "first_frame",
    "last_frame",
    "reference_images",
    "reference_videos",
    "reference_audios",
)


def is_h3_model(model: object) -> bool:
    return str(model or "").strip().lower() == "minimax-h3"


def normalize_resolution(value: object) -> str:
    raw = str(value if value not in (None, "") else "720p").strip()
    mapped = RESOLUTION_ALIASES.get(raw.lower())
    if mapped is None:
        raise ValueError(f"MiniMax-H3 仅支持分辨率: {', '.join(RESOLUTIONS)}")
    return mapped


def _public_media_url(value: object, label: str = "素材链接") -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("data:"):
        raise ValueError(f"MiniMax-H3 {label}不支持 data: URL 或本地文件上传，请提供公网可访问的 http/https 链接")
    if not raw.lower().startswith(("http://", "https://")):
        raise ValueError(f"MiniMax-H3 {label}仅支持公网 http/https URL（不支持本地文件路径）")
    try:
        return seedream._public_url(raw, {"http", "https"})
    except ValueError as exc:
        raise ValueError(f"MiniMax-H3 {label}无效或属于内网/本机地址: {exc}") from exc


def _parse_bool(value: object, field: str, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"{field} 必须是布尔值")


def _parse_int(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是整数")
    try:
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须是整数") from exc


def extract_warning(payload: object) -> dict[str, str] | None:
    if not isinstance(payload, dict):
        return None
    raw = payload.get("warning")
    if raw is None and isinstance(payload.get("metadata"), dict):
        raw = payload["metadata"].get("warning")
    if isinstance(raw, dict):
        code = str(raw.get("code") or "").strip()
        message = str(raw.get("message") or raw.get("msg") or "").strip()
        if code or message:
            return {"code": code, "message": message or code}
    elif isinstance(raw, str) and raw.strip():
        return {"code": "", "message": raw.strip()}
    return None


def _format_error_item(item: object) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ("message", "msg", "detail", "error", "reason"):
            val = item.get(key)
            if val is not None:
                text = _format_error_item(val)
                if text:
                    return text
        return json.dumps(item, ensure_ascii=False)
    if isinstance(item, list):
        parts = [_format_error_item(x) for x in item]
        return "; ".join(p for p in parts if p)
    return str(item or "").strip()


def extract_error(payload: object, default: str = "") -> str:
    if not isinstance(payload, dict):
        return _format_error_item(payload) or default
    for key in ("error", "errors", "detail", "fail_reason", "message"):
        val = payload.get(key)
        if val not in (None, "", [], {}):
            formatted = _format_error_item(val)
            if formatted:
                return formatted
    return default


def _extract_media_from_content(
    content: list[Any],
) -> tuple[str, str, str, list[str], list[str], list[str]]:
    texts: list[str] = []
    first_frame = ""
    last_frame = ""
    ref_images: list[str] = []
    ref_videos: list[str] = []
    ref_audios: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            raise ValueError("content 数组元素必须是对象")
        item_type = str(item.get("type") or "").strip()
        role = str(item.get("role") or "").strip()
        if item_type == "text":
            if role:
                raise ValueError("content 中 text 元素不能设置 role")
            txt = str(item.get("text") or "").strip()
            if txt:
                texts.append(txt)
        elif item_type == "image_url":
            url_obj = item.get("image_url")
            url = url_obj.get("url") if isinstance(url_obj, dict) else url_obj
            clean_url = _public_media_url(url, "图片链接")
            if role == "first_frame":
                if first_frame:
                    raise ValueError("first_frame 最多只能传入 1 张图片")
                first_frame = clean_url
            elif role == "last_frame":
                if last_frame:
                    raise ValueError("last_frame 最多只能传入 1 张图片")
                last_frame = clean_url
            elif role in ("", "reference_image"):
                ref_images.append(clean_url)
            else:
                raise ValueError(f"image_url 不支持 role={role}")
        elif item_type == "video_url":
            url_obj = item.get("video_url")
            url = url_obj.get("url") if isinstance(url_obj, dict) else url_obj
            clean_url = _public_media_url(url, "视频链接")
            if role not in ("", "reference_video"):
                raise ValueError(f"video_url 不支持 role={role}")
            ref_videos.append(clean_url)
        elif item_type == "audio_url":
            url_obj = item.get("audio_url")
            url = url_obj.get("url") if isinstance(url_obj, dict) else url_obj
            clean_url = _public_media_url(url, "音频链接")
            if role not in ("", "reference_audio"):
                raise ValueError(f"audio_url 不支持 role={role}")
            ref_audios.append(clean_url)
        else:
            raise ValueError(f"content 不支持的 type={item_type}")
    return "\n".join(texts), first_frame, last_frame, ref_images, ref_videos, ref_audios


def body(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")
    if not is_h3_model(payload.get("model")):
        raise ValueError(f"不支持的 MiniMax-H3 模型：{payload.get('model')}")

    for bad_key in FORBIDDEN_FIELDS:
        if payload.get(bad_key) not in (None, "", {}, []):
            raise ValueError(f"MiniMax-H3 接口不支持传入 {bad_key}")

    raw_meta = payload.get("metadata")
    if raw_meta is not None and not isinstance(raw_meta, dict):
        raise ValueError("metadata 必须是 JSON 对象")
    meta: dict[str, Any] = raw_meta or {}
    for bad_key in FORBIDDEN_FIELDS:
        if meta.get(bad_key) not in (None, "", {}, []):
            raise ValueError(f"MiniMax-H3 metadata 不支持传入 {bad_key}")

    def resolve_option(key: str) -> Any:
        if key in payload and payload[key] is not None and payload[key] != "":
            return payload[key]
        return meta.get(key)

    use_context_ir = _parse_bool(resolve_option("use_context_ir"), "use_context_ir", False)
    skill_id = str(resolve_option("skill_id") or "").strip()
    if skill_id and not use_context_ir:
        raise ValueError("skill_id 仅在开启 use_context_ir=true 时可用")
    mute_audio = _parse_bool(resolve_option("mute_audio"), "mute_audio", False)
    aigc_watermark = _parse_bool(resolve_option("aigc_watermark"), "aigc_watermark", False)

    has_duration = payload.get("duration") is not None and payload.get("duration") != ""
    has_seconds = payload.get("seconds") is not None and payload.get("seconds") != ""
    if has_duration and has_seconds:
        d_val = _parse_int(payload["duration"], "duration")
        s_val = _parse_int(payload["seconds"], "seconds")
        if d_val != s_val:
            raise ValueError("duration 与 seconds 同时传入时必须一致")
        duration = d_val
    elif has_duration:
        duration = _parse_int(payload["duration"], "duration")
    elif has_seconds:
        duration = _parse_int(payload["seconds"], "seconds")
    else:
        duration = 5

    max_duration = 15 if use_context_ir else 30
    if not (4 <= duration <= max_duration):
        if use_context_ir:
            raise ValueError("开启 use_context_ir 时，MiniMax-H3 视频时长仅支持 4-15 秒")
        raise ValueError("MiniMax-H3 视频时长仅支持 4-30 秒")

    resolution = normalize_resolution(payload.get("resolution"))
    ratio = str(payload.get("ratio") or payload.get("aspect_ratio") or "16:9").strip()
    if ratio not in RATIOS:
        raise ValueError(f"MiniMax-H3 仅支持画幅比例: {', '.join(RATIOS)}")

    first_frame = _public_media_url(payload["first_frame"], "首帧图片") if payload.get("first_frame") else ""
    last_frame = _public_media_url(payload["last_frame"], "尾帧图片") if payload.get("last_frame") else ""

    def read_url_list(field: str, label: str) -> list[str]:
        raw = payload.get(field)
        if raw is None or raw == "":
            return []
        if not isinstance(raw, list):
            raise ValueError(f"{field} 必须是数组")
        return [_public_media_url(item, label) for item in raw if str(item or "").strip()]

    ref_images = read_url_list("reference_images", "参考图片")
    ref_videos = read_url_list("reference_videos", "参考视频")
    ref_audios = read_url_list("reference_audios", "参考音频")

    prompt_text = str(payload.get("prompt") or "").strip()
    if isinstance(payload.get("content"), list) and not any((first_frame, last_frame, ref_images, ref_videos, ref_audios)):
        c_text, c_first, c_last, c_imgs, c_vids, c_auds = _extract_media_from_content(payload["content"])
        if not prompt_text and c_text:
            prompt_text = c_text
        first_frame, last_frame = c_first, c_last
        ref_images, ref_videos, ref_audios = c_imgs, c_vids, c_auds

    if len(ref_images) > 9:
        raise ValueError("MiniMax-H3 最多支持 9 张参考图片")
    if len(ref_videos) > 3:
        raise ValueError("MiniMax-H3 最多支持 3 段参考视频")
    if len(ref_audios) > 3:
        raise ValueError("MiniMax-H3 最多支持 3 段参考音频")
    if len(ref_images) + len(ref_videos) + len(ref_audios) > 12:
        raise ValueError("MiniMax-H3 参考素材总数（图片 + 视频 + 音频）最多 12 个")
    if (first_frame or last_frame) and (ref_images or ref_videos or ref_audios):
        raise ValueError("MiniMax-H3 首尾帧（first_frame/last_frame）不能与参考素材（reference_image/video/audio）混用")
    if ref_audios and not (ref_images or ref_videos):
        raise ValueError("MiniMax-H3 不支持单独使用参考音频，请至少配合 1 张参考图片或 1 段参考视频")

    if len(prompt_text) > 7000:
        raise ValueError("MiniMax-H3 提示词长度不能超过 7000 字符")

    has_media = bool(first_frame or last_frame or ref_images or ref_videos or ref_audios)
    if not prompt_text and not has_media:
        raise ValueError("纯文生视频模式下 prompt 必填")

    result: dict[str, Any] = {
        "model": MODEL,
        "duration": duration,
        "resolution": resolution,
        "ratio": ratio,
    }
    if use_context_ir:
        result["use_context_ir"] = True
    if skill_id:
        result["skill_id"] = skill_id
    if mute_audio:
        result["mute_audio"] = True
    if aigc_watermark:
        result["aigc_watermark"] = True

    if has_media:
        content: list[dict[str, Any]] = []
        if prompt_text:
            content.append({"type": "text", "text": prompt_text})
        if first_frame:
            content.append({"type": "image_url", "image_url": {"url": first_frame}, "role": "first_frame"})
        if last_frame:
            content.append({"type": "image_url", "image_url": {"url": last_frame}, "role": "last_frame"})
        for url in ref_images:
            content.append({"type": "image_url", "image_url": {"url": url}, "role": "reference_image"})
        for url in ref_videos:
            content.append({"type": "video_url", "video_url": {"url": url}, "role": "reference_video"})
        for url in ref_audios:
            content.append({"type": "audio_url", "audio_url": {"url": url}, "role": "reference_audio"})
        result["content"] = content
    else:
        result["prompt"] = prompt_text

    return result


def studio_inputs(payload: dict[str, Any], _gallery: Any = None) -> dict[str, Any]:
    for local_field in ("first_frame_asset_id", "last_frame_asset_id", "reference_asset_ids", "ordered_reference_images"):
        val = payload.get(local_field)
        if val not in (None, "", [], {}):
            raise ValueError("MiniMax-H3 仅支持公网可访问的 http/https 素材链接，不支持本地作品或文件上传")

    raw_images = [str(x or "").strip() for x in (payload.get("reference_images") or []) if str(x or "").strip()]
    raw_videos = [str(x or "").strip() for x in (payload.get("reference_videos") or []) if str(x or "").strip()]
    raw_audios = [str(x or "").strip() for x in (payload.get("reference_audios") or []) if str(x or "").strip()]
    first_frame = str(payload.get("first_frame") or "").strip()
    last_frame = str(payload.get("last_frame") or "").strip()

    probe = {
        **payload,
        "model": MODEL,
        "prompt": str(payload.get("prompt") or "").strip(),
        "ratio": payload.get("ratio") or payload.get("aspect_ratio") or "16:9",
        "first_frame": first_frame,
        "last_frame": last_frame,
        "reference_images": raw_images,
        "reference_videos": raw_videos,
        "reference_audios": raw_audios,
    }
    checked = body(probe)
    return {
        "model": MODEL,
        "prompt": str(payload.get("prompt") or "").strip(),
        "aspect_ratio": checked["ratio"],
        "ratio": checked["ratio"],
        "resolution": checked["resolution"],
        "seconds": checked["duration"],
        "duration": checked["duration"],
        "task_mode": "generate",
        "first_frame": first_frame,
        "last_frame": last_frame,
        "reference_images": raw_images,
        "reference_videos": raw_videos,
        "reference_audios": raw_audios,
        "use_context_ir": bool(checked.get("use_context_ir", False)),
        "skill_id": str(checked.get("skill_id") or ""),
        "mute_audio": bool(checked.get("mute_audio", False)),
        "aigc_watermark": bool(checked.get("aigc_watermark", False)),
    }


def _emit_warning_if_new(
    status_payload: dict[str, Any],
    last_warning: list[str],
    emit_event: Callable[[str, str], None] | None,
) -> None:
    warning = extract_warning(status_payload)
    if not warning or emit_event is None:
        return
    serialized = json.dumps(warning, ensure_ascii=False, sort_keys=True)
    if serialized != last_warning[0]:
        last_warning[0] = serialized
        emit_event("warning", json.dumps(warning, ensure_ascii=False))


def run(
    base_url: str,
    api_key: str,
    submit_body: dict[str, Any],
    resume_task_id: str = "",
    timeout: float = 1800,
    poll_interval: float = 5.0,
    emit_event: Callable[[str, str], None] | None = None,
) -> tuple[str, dict[str, Any]]:
    started = time.monotonic()
    deadline = started + max(60.0, float(timeout or 1800))
    endpoint = base_url.rstrip("/") + "/v1/videos"
    last_warning = [""]

    if resume_task_id:
        remote_id = happywan.task_id(resume_task_id)
        if emit_event:
            emit_event("resumed", remote_id)
        status_payload = seedream.request_json(
            f"{endpoint}/{remote_id}",
            api_key,
            None,
            min(35, max(5.0, deadline - time.monotonic())),
        )
    else:
        created = seedream.request_json(
            endpoint,
            api_key,
            submit_body,
            min(120, max(10.0, deadline - time.monotonic())),
        )
        remote_id = happywan.task_id(
            created.get("id") or created.get("task_id") or (created.get("data") or {}).get("id") or ""
        )
        if emit_event:
            emit_event("submitted", remote_id)
        status_payload = created

    _emit_warning_if_new(status_payload, last_warning, emit_event)
    sleep_seconds = max(5.0, float(poll_interval or 5.0))
    consecutive_errors = 0

    while True:
        if isinstance(status_payload, dict) and "id" in status_payload and status_payload["id"] != remote_id:
            raise RuntimeError(f"MiniMax-H3 {remote_id}: 查询响应的任务编号不匹配")
        raw_status = str(status_payload.get("status") or status_payload.get("state") or "").strip().lower()
        if raw_status in SUCCESS_STATES:
            if emit_event:
                emit_event("completed", remote_id)
            return remote_id, status_payload
        if raw_status in FAILURE_STATES:
            if emit_event:
                emit_event("failed", remote_id)
            raise RuntimeError(extract_error(status_payload, f"MiniMax-H3 任务失败 (status={raw_status})"))

        if raw_status in POLL_STATES and emit_event:
            emit_event(raw_status, remote_id)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"MiniMax-H3 任务 {remote_id} 轮询超时 ({timeout}s, last status={raw_status or 'queued'})")

        time.sleep(min(sleep_seconds, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"MiniMax-H3 任务 {remote_id} 轮询超时 ({timeout}s, last status={raw_status or 'queued'})")
        try:
            status_payload = seedream.request_json(
                f"{endpoint}/{remote_id}",
                api_key,
                None,
                min(35, remaining),
            )
            consecutive_errors = 0
            _emit_warning_if_new(status_payload, last_warning, emit_event)
        except seedream.TransientError as exc:
            consecutive_errors += 1
            if consecutive_errors >= 12:
                raise RuntimeError(str(exc)) from exc


def extract_video_url(status_payload: object) -> str:
    if isinstance(status_payload, str):
        return status_payload.strip()
    if not isinstance(status_payload, dict):
        return ""
    for candidate in (
        status_payload.get("video_url"),
        status_payload.get("url"),
        (status_payload.get("metadata") or {}).get("url") if isinstance(status_payload.get("metadata"), dict) else None,
        (status_payload.get("result") or {}).get("video_url") if isinstance(status_payload.get("result"), dict) else None,
        (status_payload.get("result") or {}).get("url") if isinstance(status_payload.get("result"), dict) else None,
    ):
        val = str(candidate or "").strip()
        if val:
            return val
    return ""


def download(
    base_url: str,
    api_key: str,
    remote_task_id: str,
    status_or_url: object,
    timeout: int = 180,
    limit: int = 512 * 1024 * 1024,
) -> tuple[bytes, str, str]:
    clean_id = happywan.task_id(remote_task_id)
    default_path = f"/v1/videos/{clean_id}/content"
    raw_url = extract_video_url(status_or_url)
    if not raw_url:
        target = default_path
    elif raw_url.startswith("/"):
        if raw_url == default_path or raw_url.startswith(default_path + "?"):
            target = raw_url
        else:
            target = urljoin(base_url.rstrip("/") + "/", raw_url)
    else:
        target = raw_url
    return happywan.download(base_url, api_key, clean_id, target, timeout, limit)
