"""Shared /v1/videos transport and model validation for SDJ, Kling and Gemini Omni."""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

import happywan
from pricing_catalog import BUILTIN_VIDEO_SPECS
from seedream import TransientError, _public_url, request_json

MODELS = ("sdj-2.0", "sdj-2.0-fast", "sdj-2.0-mini", "sdj-2.5", "sdj-2.5-flash", "sdj-2.6-flash", "sdj-2.6")
KLING = "kling-4.5-preview"
OMNI = "gemini-omni-1.2-flash"
JSON_MODELS = (*MODELS, KLING, OMNI)
FIXED_SPECS = ("sdj-2.6", "sdj-2.6-flash", KLING, OMNI)
RATIOS = ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9")
PARAMS = (
    "task_mode",
    "first_frame",
    "last_frame",
    "reference_images",
    "reference_videos",
    "reference_audios",
    "generate_audio",
    "return_last_frame",
    "watermark",
    "camera_fixed",
    "prompt_extend",
    "seed",
    "negative_prompt",
    "frames",
    "fps",
    "service_tier",
    "execution_expires_after",
    "priority",
    "output_format",
    "draft",
    "draft_task_id",
)
FORBIDDEN_FIELDS = ("callback_url", "metadata", "extra", "tools", "size")

FIRST_FRAME_ALIASES = ("first_frame", "first_image", "start_frame", "image")
LAST_FRAME_ALIASES = ("last_frame", "last_image", "end_frame")
REF_IMAGE_ALIASES = ("reference_images", "referenceImages")
REF_VIDEO_ALIASES = ("reference_videos", "referenceVideos")
REF_AUDIO_ALIASES = ("reference_audios", "referenceAudios")
SHORTCUT_MEDIA_KEYS = (
    *FIRST_FRAME_ALIASES,
    *LAST_FRAME_ALIASES,
    *REF_IMAGE_ALIASES,
    *REF_VIDEO_ALIASES,
    *REF_AUDIO_ALIASES,
)

MODEL_RULES = {
    "sdj-2.0": {
        "resolutions": ("480p", "720p", "1080p", "4k"),
        "min_seconds": 4,
        "max_seconds": 15,
        "min_seconds_with_video": 4,
        "max_images": 9,
        "max_videos": 3,
        "max_audios": 3,
        "modes": ("generate",),
        "supports_draft": False,
    },
    "sdj-2.0-fast": {
        "resolutions": ("480p", "720p"),
        "min_seconds": 4,
        "max_seconds": 15,
        "min_seconds_with_video": 4,
        "max_images": 9,
        "max_videos": 3,
        "max_audios": 3,
        "modes": ("generate",),
        "supports_draft": False,
    },
    "sdj-2.0-mini": {
        "resolutions": ("480p", "720p"),
        "min_seconds": 4,
        "max_seconds": 15,
        "min_seconds_with_video": 5,
        "max_images": 9,
        "max_videos": 3,
        "max_audios": 3,
        "modes": ("generate",),
        "supports_draft": False,
    },
    "sdj-2.5": {
        "resolutions": ("480p", "720p", "1080p", "4k"),
        "min_seconds": 4,
        "max_seconds": 30,
        "min_seconds_with_video": 4,
        "max_images": 30,
        "max_videos": 10,
        "max_audios": 10,
        "modes": ("generate", "reference", "edit", "extend"),
        "supports_draft": True,
    },
    "sdj-2.5-flash": {
        "resolutions": ("480p", "720p"),
        "min_seconds": 4,
        "max_seconds": 30,
        "min_seconds_with_video": 4,
        "max_images": 30,
        "max_videos": 5,
        "max_audios": 10,
        "modes": ("generate",),
        "supports_draft": False,
    },
}


# Use the same limits as the model catalog for the fixed-preset APIs.
for _name in FIXED_SPECS:
    _spec = BUILTIN_VIDEO_SPECS[_name]
    MODEL_RULES[_name] = {
        "resolutions": _spec["resolutions"],
        "min_seconds": _spec["min_seconds"],
        "min_seconds_with_video": _spec["min_seconds"],
        "max_seconds": _spec["max_seconds"],
        "max_images": _spec["max_reference_images"],
        "max_videos": _spec["max_reference_videos"],
        "max_audios": _spec["max_reference_audios"],
        "modes": _spec["modes"],
        "supports_draft": _name == KLING,
    }


def is_sdj_model(model: object) -> bool:
    return str(model or "").strip().lower() in MODELS


def is_json_model(model: object) -> bool:
    return str(model or "").strip().lower() in MODEL_RULES


def _first_present(payload: dict, keys: tuple[str, ...]):
    for key in keys:
        if key in payload and payload[key] is not None:
            val = payload[key]
            if isinstance(val, str) and not val.strip():
                continue
            if isinstance(val, list) and not val:
                continue
            return val
    return None


def _has_any_present(payload: dict, keys: tuple[str, ...]) -> bool:
    return _first_present(payload, keys) is not None


def _public_media_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("参考素材地址不能为空")
    raw = value.strip()
    if raw.lower().startswith("data:"):
        raise ValueError("xiaoan-sdj 参考素材仅支持可匿名下载的公网 HTTP(S) 直链")
    return _public_url(raw, {"http", "https"})


def _resolution_tier(raw: str) -> str:
    low = str(raw or "720p").strip().lower()
    if low in ("480p", "720p", "1080p", "4k"):
        return low
    dims = re.fullmatch(r"([1-9]\d{1,4})[xX×]([1-9]\d{1,4})", low)
    if not dims:
        raise ValueError("分辨率须为 480p、720p、1080p、4k 或 宽x高 像素（如 1280x720）")
    height = int(dims.group(2))
    if height <= 480:
        return "480p"
    if height <= 720:
        return "720p"
    if height <= 1080:
        return "1080p"
    return "4k"


def _normalize_resolution(model: str, raw: object) -> str:
    text = str(raw or "720p").strip()
    allowed = MODEL_RULES[model]["resolutions"]
    tier = text.lower() if model in FIXED_SPECS else _resolution_tier(text)
    if tier not in allowed:
        raise ValueError(f"{model} 支持的分辨率为 {', '.join(allowed)}")
    return tier if text.lower() in allowed else text.lower()


def _extract_content_media_url(item: dict, field: str) -> str:
    nested = item.get(field)
    if isinstance(nested, dict) and nested.get("url") is not None:
        return _public_media_url(nested.get("url"))
    if isinstance(nested, str):
        return _public_media_url(nested)
    if item.get("url") is not None:
        return _public_media_url(item.get("url"))
    raise ValueError(f"content 中 {field} 缺少有效的 url 字段")


def _extract_draft_task_id(item: dict) -> str:
    raw = item.get("draft_task")
    if isinstance(raw, dict):
        return str(raw.get("id") or raw.get("task_id") or "").strip()
    if isinstance(raw, str):
        return raw.strip()
    return str(item.get("draft_task_id") or item.get("id") or "").strip()


def _validate_upgrade_request(
    model: str,
    rules: dict,
    resolution: str,
    tier: str,
    draft_task_id: str,
    payload: dict,
    *,
    normalized_content: list[dict] | None = None,
) -> dict:
    if not rules["supports_draft"]:
        raise ValueError(f"{model} 不支持样片升级，请使用 sdj-2.5")
    happywan.task_id(draft_task_id)
    if model == KLING and tier != "1080p":
        raise ValueError("Kling 样片只能升级为 1080p")
    if tier not in ("1080p", "4k"):
        raise ValueError("样片升级正片仅支持 1080p 或 4k 分辨率")
    if payload.get("draft"):
        raise ValueError("样片升级请求不能同时传入 draft=true")
    if str(payload.get("omni_reference_task_type") or "").strip() or str(payload.get("task_mode") or "").strip() not in ("", "generate"):
        raise ValueError("样片升级请求不能传 omni_reference_task_type")
    raw_ratio = str(payload.get("ratio") or payload.get("aspect_ratio") or "").strip()
    if raw_ratio and raw_ratio.lower() != "auto":
        raise ValueError("样片升级请求会继承样片画幅，不能传入 ratio")
    if normalized_content is None and payload.get("content") not in (None, []):
        raise ValueError("样片升级请求不能同时传入 draft_task_id 与 content")
    if (
        str(payload.get("prompt") or "").strip()
        or _has_any_present(payload, SHORTCUT_MEDIA_KEYS)
        or payload.get("duration") is not None
        or payload.get("seconds") is not None
        or (payload.get("frames") is not None and str(payload.get("frames")).strip() != "")
        or _first_present(payload, ("generate_audio", "generateAudio", "audio")) is not None
    ):
        raise ValueError("样片升级请求会继承样片参数，不能同时传入提示词、素材、时长、画幅或音频开关")
    if normalized_content is not None:
        return {"model": model, "content": normalized_content, "resolution": resolution}
    return {"model": model, "draft_task_id": draft_task_id, "resolution": resolution}


def _validated_inputs(payload: dict) -> dict:
    model = str(payload.get("model") or "").strip().lower()
    if model not in MODEL_RULES:
        raise ValueError(f"不支持的 xiaoan-sdj 模型：{model}")
    rules = MODEL_RULES[model]

    for bad_key in FORBIDDEN_FIELDS:
        if payload.get(bad_key) not in (None, "", {}, []):
            raise ValueError(f"xiaoan-sdj 接口不开放 {bad_key} 字段")

    default_res = ("480p" if payload.get("draft") else "1080p") if model == KLING else "720p"
    raw_res = payload.get("resolution") or default_res
    resolution = _normalize_resolution(model, raw_res)
    tier = resolution if model in FIXED_SPECS else _resolution_tier(resolution)

    raw_omni = str(payload.get("omni_reference_task_type") or "").strip()
    if model in FIXED_SPECS:
        forbidden = ["seed", "frames", "fps", "camera_fixed", "prompt_extend", "service_tier",
                     "execution_expires_after", "priority", "output_format", "video_format"]
        if model != OMNI:
            forbidden.append("negative_prompt")
        if model != KLING:
            forbidden.extend(("generate_audio", "generateAudio", "audio", "return_last_frame", "watermark"))
        for field in forbidden:
            if _first_present(payload, (field,)) is not None:
                raise ValueError(f"{model} 不支持 {field}")
        if model == OMNI and payload.get("content"):
            raise ValueError("Gemini Omni 请使用提示词与首帧或参考图")
        if raw_omni and model == "sdj-2.6-flash" and raw_omni not in ("reference", "edit", "extend"):
            raise ValueError("Flash 只支持 reference、edit、extend")
    if raw_omni and model not in ("sdj-2.5", "sdj-2.6-flash"):
        raise ValueError(f"{model} 不支持 omni_reference_task_type 参数")

    raw_content = payload.get("content")
    has_content = raw_content is not None and raw_content != []

    draft_task_id = str(payload.get("draft_task_id") or "").strip()
    if draft_task_id:
        return _validate_upgrade_request(model, rules, resolution, tier, draft_task_id, payload)

    images: list[str] = []
    videos: list[str] = []
    audios: list[str] = []
    first_frame = ""
    last_frame = ""
    normalized_content: list[dict] = []
    prompt_text = ""

    if has_content:
        if not isinstance(raw_content, list):
            raise ValueError("content 须为对象数组")
        if isinstance(payload.get("prompt"), str) and payload["prompt"].strip():
            raise ValueError("prompt 与 content 不能同时传入")
        if _has_any_present(payload, SHORTCUT_MEDIA_KEYS):
            raise ValueError("同一份素材不要同时使用 content 与快捷字段")

        draft_items: list[dict] = []
        text_parts: list[str] = []
        for entry in raw_content:
            if not isinstance(entry, dict):
                raise ValueError("content 数组元素须为 JSON 对象")
            item_type = str(entry.get("type") or "").strip()
            if item_type == "draft_task":
                dt_id = _extract_draft_task_id(entry)
                if not dt_id:
                    raise ValueError("content 中 draft_task 缺少有效的任务 ID")
                draft_items.append({"type": "draft_task", "draft_task": {"id": dt_id}})
            elif item_type == "text":
                txt = entry.get("text")
                if not isinstance(txt, str) or not txt.strip():
                    raise ValueError("content 中 text 元素不能为空")
                text_parts.append(txt.strip())
                normalized_content.append({"type": "text", "text": txt.strip()})
            elif item_type == "image_url":
                url = _extract_content_media_url(entry, "image_url")
                role = str(entry.get("role") or "reference_image").strip()
                if role == "first_frame":
                    if first_frame:
                        raise ValueError("首帧图片最多只能传入 1 张")
                    first_frame = url
                elif role == "last_frame":
                    if last_frame:
                        raise ValueError("尾帧图片最多只能传入 1 张")
                    last_frame = url
                elif role in ("reference_image", ""):
                    role = "reference_image"
                    images.append(url)
                else:
                    raise ValueError(f"不支持的 image_url role：{role}")
                normalized_content.append({"type": "image_url", "role": role, "image_url": {"url": url}})
            elif item_type == "video_url":
                url = _extract_content_media_url(entry, "video_url")
                role = str(entry.get("role") or "reference_video").strip()
                if role not in ("reference_video", ""):
                    raise ValueError(f"不支持的 video_url role：{role}")
                videos.append(url)
                normalized_content.append({"type": "video_url", "role": "reference_video", "video_url": {"url": url}})
            elif item_type == "audio_url":
                url = _extract_content_media_url(entry, "audio_url")
                role = str(entry.get("role") or "reference_audio").strip()
                if role not in ("reference_audio", ""):
                    raise ValueError(f"不支持的 audio_url role：{role}")
                audios.append(url)
                normalized_content.append({"type": "audio_url", "role": "reference_audio", "audio_url": {"url": url}})
            else:
                raise ValueError(f"content 不支持的元素类型：{item_type}")

        if draft_items:
            if len(raw_content) != 1:
                raise ValueError("draft_task 样片升级请求不能与其他 content 元素混传")
            dt_id = draft_items[0]["draft_task"]["id"]
            return _validate_upgrade_request(
                model, rules, resolution, tier, dt_id, payload, normalized_content=draft_items
            )

        prompt_text = "\n".join(text_parts).strip()
        if not prompt_text or len(prompt_text) > 20_000:
            raise ValueError("xiaoan-sdj content 中需要 1 至 20,000 字符的 text 描述")
    else:
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20_000:
            raise ValueError("xiaoan-sdj 需要 1 至 20,000 字符的提示词")
        prompt_text = prompt.strip()

        for keys, target, label in (
            (REF_IMAGE_ALIASES, images, "reference_images"),
            (REF_VIDEO_ALIASES, videos, "reference_videos"),
            (REF_AUDIO_ALIASES, audios, "reference_audios"),
        ):
            raw_list = _first_present(payload, keys)
            if raw_list is None:
                raw_list = []
            if not isinstance(raw_list, list):
                raise ValueError(f"{label} 须为数组")
            for item in raw_list:
                target.append(_public_media_url(item))

        raw_first = _first_present(payload, FIRST_FRAME_ALIASES)
        raw_last = _first_present(payload, LAST_FRAME_ALIASES)
        first_frame = _public_media_url(raw_first) if raw_first else ""
        last_frame = _public_media_url(raw_last) if raw_last else ""

    draft = payload.get("draft")
    if model == KLING and tier == "480p" and not draft:
        raise ValueError("Kling 480p 仅用于样片")
    if model == OMNI and last_frame:
        raise ValueError("Gemini Omni 不支持尾帧")
    if draft is not None and type(draft) is not bool:
        raise ValueError("draft 必须是布尔值")
    if draft:
        if not rules["supports_draft"]:
            raise ValueError(f"{model} 不支持生成样片，请使用 sdj-2.5")
        if tier != "480p":
            raise ValueError(f"{model} 生成样片必须选择 480p 分辨率")

    has_duration = payload.get("duration") is not None or payload.get("seconds") is not None
    has_frames = payload.get("frames") is not None and str(payload.get("frames")).strip() != ""
    if has_duration and has_frames:
        raise ValueError("frames 与 duration 不能同时传入")

    result: dict = {"model": model, "resolution": resolution}
    if has_content:
        result["content"] = normalized_content
    else:
        result["prompt"] = prompt_text
    if draft:
        result["draft"] = True

    mode = str(payload.get("task_mode") or raw_omni or "generate").strip().lower()
    if mode == "auto":
        mode = "generate"
    if mode not in rules["modes"]:
        raise ValueError(f"{model} 不支持 {mode} 任务模式")
    if model == "sdj-2.5":
        result["omni_reference_task_type"] = "auto" if mode == "generate" else mode

    if model == "sdj-2.6-flash" and mode != "generate":
        if not (images or videos or audios):
            raise ValueError("参考、编辑或延长需要参考素材")
        result["omni_reference_task_type"] = mode
    if model in FIXED_SPECS and first_frame and (videos or audios):
        raise ValueError("首尾帧和参考素材不能混用")

    all_urls = [*images, *videos, *audios, *([first_frame] if first_frame else []), *([last_frame] if last_frame else [])]
    if len(all_urls) != len(set(all_urls)):
        raise ValueError("同一请求内不能重复提交相同的素材链接")

    if last_frame and not first_frame:
        raise ValueError("提供尾帧时必须同时提供首帧")
    if (first_frame or last_frame) and images:
        raise ValueError("首帧 / 首尾帧模式不能与 reference_images 混用")

    ratio_raw = str(payload.get("ratio") or payload.get("aspect_ratio") or "").strip()
    if model in FIXED_SPECS:
        ratio_raw = ratio_raw or "16:9"
        if ratio_raw not in BUILTIN_VIDEO_SPECS[model]["ratios"]:
            raise ValueError(f"{model} 不支持画幅 {ratio_raw}")
    ratio = "" if ratio_raw.lower() == "auto" else ratio_raw
    if ratio == "adaptive":
        raise ValueError("xiaoan-sdj 不支持 adaptive 画幅，请选择 16:9、4:3、1:1、3:4、9:16 或 21:9")
    if ratio:
        if ratio not in RATIOS:
            raise ValueError(f"xiaoan-sdj 支持的画幅为 {', '.join(RATIOS)}")
        result["ratio"] = ratio
    elif first_frame or last_frame:
        raise ValueError("首帧 / 首尾帧模式必须显式传入画幅 ratio")

    if model == "sdj-2.5-flash":
        img_limit, vid_limit, aud_limit = (10, 5, 5) if videos else (30, 0, 10)
    else:
        img_limit, vid_limit, aud_limit = rules["max_images"], rules["max_videos"], rules["max_audios"]

    if len(images) > img_limit:
        raise ValueError(f"{model} 当前模式最多支持 {img_limit} 张参考图")
    if len(videos) > vid_limit:
        raise ValueError(f"{model} 当前模式最多支持 {vid_limit} 段参考视频")
    if len(audios) > aud_limit:
        raise ValueError(f"{model} 当前模式最多支持 {aud_limit} 段参考音频")

    if mode in ("edit", "extend") and not videos:
        raise ValueError(f"{model} 视频编辑或延长模式必须至少传入 1 段参考视频")

    if has_frames:
        frames = payload["frames"]
        if type(frames) is not int or frames <= 0:
            raise ValueError("frames 须为正整数")
        result["frames"] = frames
    else:
        raw_dur = payload.get("duration") if payload.get("duration") is not None else payload.get("seconds", 5)
        min_sec = rules["min_seconds_with_video"] if videos else rules["min_seconds"]
        max_sec = rules["max_seconds"]
        if type(raw_dur) is not int or not min_sec <= raw_dur <= max_sec:
            if model == "sdj-2.0-mini" and videos and raw_dur == 4:
                raise ValueError("sdj-2.0-mini 携带参考视频时时长须为 5 至 15 秒")
            raise ValueError(f"{model} 视频时长须为 {min_sec} 至 {max_sec} 的整数秒")
        result["duration"] = raw_dur

    if not has_content:
        if images:
            result["reference_images"] = images
        if videos:
            result["reference_videos"] = videos
        if audios:
            result["reference_audios"] = audios
        if first_frame:
            result["first_frame"] = first_frame
        if last_frame:
            result["last_frame"] = last_frame

    gen_audio = _first_present(payload, ("generate_audio", "generateAudio", "audio"))
    if gen_audio is not None:
        if type(gen_audio) is not bool:
            raise ValueError("generate_audio 必须是布尔值")
        result["generate_audio"] = gen_audio

    for opt in ("return_last_frame", "watermark", "camera_fixed", "prompt_extend"):
        if payload.get(opt) is not None:
            if type(payload[opt]) is not bool:
                raise ValueError(f"{opt} 必须是布尔值")
            result[opt] = payload[opt]

    if payload.get("seed") is not None and str(payload.get("seed")).strip() != "":
        seed = payload["seed"]
        if type(seed) is not int:
            raise ValueError("seed 必须是整数")
        result["seed"] = seed

    if payload.get("negative_prompt") is not None and str(payload.get("negative_prompt")).strip() != "":
        neg = str(payload["negative_prompt"]).strip()
        if len(neg) > 2000:
            raise ValueError("negative_prompt 最多 2000 字符")
        result["negative_prompt"] = neg

    for int_field, low, high in (
        ("fps", 1, 120),
        ("execution_expires_after", 1, 86400),
        ("priority", 0, 1000),
    ):
        if payload.get(int_field) is not None and str(payload.get(int_field)).strip() != "":
            val = payload[int_field]
            if type(val) is not int or not low <= val <= high:
                raise ValueError(f"{int_field} 须为 {low} 至 {high} 的整数")
            result[int_field] = val

    if payload.get("service_tier") is not None and str(payload.get("service_tier")).strip() != "":
        tier_val = str(payload["service_tier"]).strip()
        if len(tier_val) > 32:
            raise ValueError("service_tier 最多 32 字符")
        result["service_tier"] = tier_val

    raw_fmt = _first_present(payload, ("output_format", "video_format"))
    if raw_fmt is not None and str(raw_fmt).strip() != "":
        fmt = str(raw_fmt).strip().lower()
        if fmt != "mp4":
            raise ValueError("xiaoan-sdj 的 output_format 目前仅支持 mp4")
        result["output_format"] = fmt

    return result


def body(payload: dict) -> dict:
    """Translate validated workspace fields only at the upstream boundary."""
    out = _validated_inputs(payload)
    model = out["model"]
    if model == OMNI:
        out["seconds"] = out.pop("duration")
        out["aspect_ratio"] = out.pop("ratio")
        if "first_frame" in out:
            out["input_reference"] = out.pop("first_frame")
    elif model in ("sdj-2.6", "sdj-2.6-flash") and "content" not in out:
        content = [{"type": "text", "text": out.pop("prompt")}]
        for field, kind in (("first_frame", "image"), ("last_frame", "image"),
                            ("reference_images", "image"), ("reference_videos", "video"),
                            ("reference_audios", "audio")):
            items = out.pop(field, [])
            key = kind + "_url"
            for url in items if isinstance(items, list) else [items]:
                content.append({"type": key, "role": field.rstrip("s"), key: {"url": url}})
        out["content"] = content
    return out


def studio_inputs(payload: dict, gallery) -> dict:
    """Resolve gallery asset IDs to anonymous public URLs and validate xiaoan-sdj inputs."""
    model = str(payload.get("model") or "").strip().lower()
    if model not in MODEL_RULES:
        raise ValueError(f"不支持的 xiaoan-sdj 模型：{model}")
    rules = MODEL_RULES[model]

    data = {
        key: payload[key]
        for key in (
            "model",
            "prompt",
            "content",
            "resolution",
            "aspect_ratio",
            "ratio",
            "seconds",
            "duration",
            "omni_reference_task_type",
            *PARAMS,
        )
        if key in payload and payload[key] not in (None, "")
    }
    data["model"] = model
    for alias_group in (
        FIRST_FRAME_ALIASES[1:],
        LAST_FRAME_ALIASES[1:],
        REF_IMAGE_ALIASES[1:],
        REF_VIDEO_ALIASES[1:],
        REF_AUDIO_ALIASES[1:],
        ("generateAudio", "audio", "video_format"),
    ):
        for k in alias_group:
            if k in payload and payload[k] not in (None, ""):
                data[k] = payload[k]

    if str(data.get("draft_task_id") or "").strip():
        # Strip implicit UI defaults when upgrading a 480p draft to 1080p/4k.
        upgrade_payload = {
            "model": model,
            "draft_task_id": str(data["draft_task_id"]).strip(),
            "resolution": data.get("resolution") or "1080p",
        }
        validated = body(upgrade_payload)
        return {
            "draft_task_id": validated.get("draft_task_id") or str(data["draft_task_id"]).strip(),
            "resolution": validated["resolution"],
            "aspect_ratio": "",
            "seconds": int(payload.get("seconds") or 5),
            "task_mode": "generate",
        }

    def asset(id_: object, kind: str) -> str:
        item = gallery.get_asset(id_)
        if not item or item.get("media_type") != kind:
            raise ValueError("找不到参考素材")
        url = str(item.get("remote_url") or "").strip()
        if not url or (kind == "video" and re.search(r"/v1/videos/[^/]+/content$", urlsplit(url).path)):
            raise ValueError("xiaoan-sdj 参考素材须提供可匿名下载的公网 HTTP(S) 链接")
        return url

    for kind, id_key, limit in (("image", "reference_asset_ids", rules["max_images"]), ("video", "reference_video_asset_ids", rules["max_videos"])):
        key = f"reference_{kind}s"
        ordered = payload.get("ordered_" + key)
        if ordered:
            if not isinstance(ordered, list) or len(ordered) > limit:
                raise ValueError(f"{key} 最多 {limit} 项")
            values = []
            for entry in ordered:
                if not isinstance(entry, dict):
                    raise ValueError("参考素材格式错误")
                values.append(asset(entry.get("value"), kind) if entry.get("kind") == "asset" else entry.get("value"))
            data[key] = values
        elif payload.get(id_key):
            urls, ids = data.get(key, []), payload[id_key]
            if not isinstance(urls, list) or not isinstance(ids, list) or len(urls) + len(ids) > limit:
                raise ValueError(f"{key} 最多 {limit} 项")
            data[key] = urls + [asset(id_, kind) for id_ in ids]

    for key in ("first_frame", "last_frame"):
        if not data.get(key) and payload.get(key + "_asset_id"):
            data[key] = asset(payload[key + "_asset_id"], "image")

    if data.get("frames") is not None:
        data.pop("duration", None)
        data.pop("seconds", None)

    for ratio_key in (() if model in FIXED_SPECS else ("ratio", "aspect_ratio")):
        if str(data.get(ratio_key) or "").strip().lower() == "auto":
            data[ratio_key] = ""

    validated = _validated_inputs(data)
    out = {k: validated[k] if k in validated else data[k] for k in PARAMS if k in validated or (k in data and data[k] is not None)}
    if "content" in validated:
        out["content"] = validated["content"]
    out["task_mode"] = data.get("task_mode") or "generate"
    out["resolution"] = validated["resolution"]
    out["aspect_ratio"] = validated.get("ratio") or ""
    out["seconds"] = validated.get("duration") or max(1, round(validated.get("frames", 120) / 24))
    return out


def extract_video_url(state: object) -> str:
    """Return direct video_url (or compatible url) from a completed xiaoan-sdj response."""
    if not isinstance(state, dict):
        return ""
    for key in ("video_url", "url"):
        val = state.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_last_frame_url(state: object) -> str:
    """Return optional direct last_frame_url from a completed xiaoan-sdj response."""
    if not isinstance(state, dict):
        return ""
    val = state.get("last_frame_url")
    return val.strip() if isinstance(val, str) and val.strip() else ""


def run(base: str, key: str, payload: dict, resume_id: str, timeout: float, interval: float, notify):
    endpoint = base.rstrip("/") + "/v1/videos"
    deadline = time.monotonic() + timeout
    if resume_id:
        remote = happywan.task_id(resume_id)
        notify("resumed", remote)
        state = request_json(f"{endpoint}/{remote}", key, None, min(35, timeout))
    else:
        state = request_json(endpoint, key, payload, min(120, timeout))
        remote = happywan.task_id(state.get("id") if isinstance(state, dict) else None)
        notify("submitted", remote)
    delay = max(5, min(10, interval))
    while True:
        if isinstance(state, dict) and "id" in state and state["id"] != remote:
            raise RuntimeError(f"视频任务 {remote}: 查询响应的任务编号不匹配")
        status = state.get("status") if isinstance(state, dict) else None
        if status in ("queued", "in_progress", "completed", "failed"):
            notify(status, remote)
        if status == "completed":
            return remote, state
        if status == "failed":
            error = state.get("error") or "生成失败"
            raise RuntimeError(f"视频任务 {remote}: {error.get('message', error) if isinstance(error, dict) else error}")
        if status not in ("queued", "in_progress"):
            raise RuntimeError(f"视频任务 {remote}: 未知状态 {status}")
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"视频任务 {remote}: 查询超时")
        try:
            state = request_json(f"{endpoint}/{remote}", key, None, min(35, remaining))
        except TransientError:
            continue


def download(base: str, key: str, remote: str, status_or_url: object, timeout: float, limit: int):
    """Download xiaoan-sdj video via direct signed HTTPS link (no Bearer token) or /v1/videos/{id}/content."""
    content_path = "/v1/videos/" + happywan.task_id(remote) + "/content"
    expected_content = base.rstrip("/") + content_path
    link = extract_video_url(status_or_url) if isinstance(status_or_url, dict) else str(status_or_url or "").strip()
    if not link:
        link = content_path

    if re.search(r"[\s\\\x00-\x1f#]", link):
        raise ValueError("xiaoan-sdj 成片地址无效")

    parsed = urlsplit(link)
    is_site_content = (
        (parsed.path == content_path and not parsed.scheme and not parsed.netloc)
        or (parsed._replace(query="").geturl() == expected_content)
    )
    if is_site_content:
        return happywan.download(base, key, remote, link, timeout, limit)

    if link.startswith("https://"):
        _public_url(link, {"https"})
        try:
            data, _ = happywan.public_image(link, timeout, limit, accept="video/*")
            return happywan.checked_mp4(data, limit), "video/mp4", link
        except (RuntimeError, ValueError, OSError, TransientError):
            return happywan.download(base, key, remote, content_path, timeout, limit)

    raise ValueError("xiaoan-sdj 成片地址无效")
