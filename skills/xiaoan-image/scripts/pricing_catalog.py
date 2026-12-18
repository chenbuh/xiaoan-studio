"""Dynamic model, group, and protocol catalog synced from Klong /api/pricing with offline fallbacks."""

from __future__ import annotations

import json
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from image_relay import MODELS as IMAGE_MODELS, image_protocol
from connection_store import CACHE_DIR, DEFAULT_BASE_URL, validate_base_url

PRICING_CACHE_PATH = CACHE_DIR / "pricing-cache.json"
PRICING_CACHE_TTL_SECONDS = 3600
PRICING_MAX_BYTES = 8 * 1024 * 1024
MODEL_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,119}$")

BUILTIN_VIDEO_SPECS: dict[str, dict[str, Any]] = {
    "seedance2.5": {
        "label": "Seedance 2.5",
        "resolutions": ["480p", "720p", "1080p", "4k"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 30,
        "supports_reference_videos": True,
        "max_reference_videos": 10,
        "supports_reference_audios": True,
        "max_reference_audios": 10,
        "max_total_references": 50,
        "billing": "per_second",
    },
    "seedance2.5-flash": {
        "label": "Seedance 2.5 Flash",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 30,
        "supports_reference_videos": True,
        "max_reference_videos": 10,
        "supports_reference_audios": True,
        "max_reference_audios": 10,
        "max_total_references": 50,
        "billing": "per_second",
    },
    "seedance2.5-flash-fixed": {
        "label": "Seedance 2.5 Flash Fixed",
        "resolutions": ["720p"],
        "ratios": ["16:9", "9:16", "4:3", "3:4", "1:1"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": True,
        "max_reference_videos": 5,
        "supports_reference_audios": True,
        "max_reference_audios": 5,
        "max_total_references": 20,
        "supports_last_frame": True,
        "billing": "per_request",
    },
    "seedance2.0": {
        "label": "Seedance 2.0",
        "resolutions": ["480p", "720p", "1080p", "4k"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 12,
        "supports_last_frame": True,
        "billing": "per_second",
    },
    "seedance2.0-fast": {
        "label": "Seedance 2.0 Fast",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 12,
        "billing": "per_second",
    },
    "seedance2.0-mini": {
        "label": "Seedance 2.0 Mini",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 12,
        "billing": "per_second",
    },
    "seedance2.0-fixed": {
        "label": "Seedance 2.0 Fixed",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 12,
        "supports_last_frame": True,
        "billing": "per_request",
    },
    "seedance2.0-fast-fixed": {
        "label": "Seedance 2.0 Fast Fixed",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 12,
        "billing": "per_request",
    },
    "happywan": {
        "label": "HappyWan",
        "resolutions": ["480p", "720p", "1080p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 45,
        "default_seconds": 5,
        "modes": ["generate", "reference", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 50,
        "supports_reference_videos": True,
        "max_reference_videos": 10,
        "supports_reference_audios": True,
        "max_reference_audios": 10,
        "max_total_references": 70,
        "default_resolution": "720p",
        "supports_last_frame": True,
        "supports_seed": True,
        "billing": "per_second",
    },
    "happywan-fixed": {
        "label": "HappyWan Fixed",
        "resolutions": ["480p", "720p", "1080p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 2,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": True,
        "max_reference_videos": 5,
        "supports_reference_audios": True,
        "max_reference_audios": 5,
        "max_total_references": 20,
        "billing": "per_request",
    },
    "sdj-2.6-flash": {
        "label": "SDJ 2.6 Flash",
        "resolutions": ["720p", "1080p"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate", "reference", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": True,
        "max_reference_videos": 5,
        "supports_reference_audios": True,
        "max_reference_audios": 5,
        "max_total_references": 20,
        "supports_last_frame": True,
        "supports_seed": False,
        "billing": "per_second",
    },
    "sdj-2.6": {
        "label": "SDJ 2.6",
        "resolutions": ["720p", "1080p", "4k"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 30,
        "supports_reference_videos": True,
        "max_reference_videos": 10,
        "supports_reference_audios": True,
        "max_reference_audios": 10,
        "max_total_references": 50,
        "supports_last_frame": True,
        "supports_seed": False,
        "billing": "per_second",
    },
    "kling-4.5-preview": {
        "label": "Kling 4.5 Preview",
        "resolutions": ["1080p", "480p"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 45,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": False,
        "max_reference_images": 0,
        "supports_reference_videos": False,
        "max_reference_videos": 0,
        "supports_reference_audios": False,
        "max_reference_audios": 0,
        "max_total_references": 0,
        "supports_last_frame": True,
        "supports_seed": False,
        "billing": "per_second",
    },
    "gemini-omni-1.2-flash": {
        "label": "Gemini Omni 1.2 Flash",
        "resolutions": ["720p", "360p", "1080p", "4k"],
        "ratios": ["16:9", "9:16"],
        "min_seconds": 3,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 7,
        "supports_reference_videos": False,
        "max_reference_videos": 0,
        "supports_reference_audios": False,
        "max_reference_audios": 0,
        "max_total_references": 7,
        "supports_last_frame": False,
        "supports_seed": False,
        "billing": "per_second",
    },
    "sdj-2.0": {
        "label": "SDJ 2.0",
        "resolutions": ["480p", "720p", "1080p", "4k"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 15,
        "supports_last_frame": True,
        "supports_seed": True,
        "billing": "per_second",
    },
    "sdj-2.0-fast": {
        "label": "SDJ 2.0 Fast",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 15,
        "supports_last_frame": True,
        "supports_seed": True,
        "billing": "per_second",
    },
    "sdj-2.0-mini": {
        "label": "SDJ 2.0 Mini",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 15,
        "supports_last_frame": True,
        "supports_seed": True,
        "billing": "per_second",
    },
    "sdj-2.5": {
        "label": "SDJ 2.5",
        "resolutions": ["480p", "720p", "1080p", "4k"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate", "reference", "edit", "extend"],
        "supports_reference_images": True,
        "max_reference_images": 30,
        "supports_reference_videos": True,
        "max_reference_videos": 10,
        "supports_reference_audios": True,
        "max_reference_audios": 10,
        "max_total_references": 50,
        "supports_last_frame": True,
        "supports_seed": True,
        "billing": "per_second",
    },
    "sdj-2.5-flash": {
        "label": "SDJ 2.5 Flash",
        "resolutions": ["480p", "720p"],
        "ratios": ["16:9", "4:3", "1:1", "3:4", "9:16", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 30,
        "supports_reference_videos": True,
        "max_reference_videos": 5,
        "supports_reference_audios": True,
        "max_reference_audios": 10,
        "max_total_references": 40,
        "supports_last_frame": True,
        "supports_seed": True,
        "billing": "per_second",
    },
    "grok-imagine-video-1.5": {
        "label": "Grok Imagine Video 1.5",
        "resolutions": ["480p", "720p", "1080p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3"],
        "min_seconds": 1,
        "max_seconds": 15,
        "default_seconds": 6,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 14,
        "supports_reference_videos": False,
        "max_reference_videos": 0,
        "supports_reference_audios": False,
        "max_reference_audios": 0,
        "max_total_references": 14,
        "supports_last_frame": True,
        "billing": "per_second",
    },
    "wan-3.0": {
        "label": "Wan 3.0",
        "resolutions": ["480p", "720p", "1080p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 2,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": True,
        "max_reference_videos": 5,
        "supports_reference_audios": True,
        "max_reference_audios": 5,
        "max_total_references": 20,
        "billing": "per_second",
    },
    "magi2": {
        "label": "MAGI-2",
        "resolutions": ["1080p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": True,
        "max_reference_videos": 5,
        "supports_reference_audios": True,
        "max_reference_audios": 5,
        "max_total_references": 20,
        "billing": "per_request",
    },
    "minimax-h3": {
        "label": "MiniMax-H3",
        "resolutions": ["720p", "1080P", "2K", "4K"],
        "ratios": ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
        "min_seconds": 4,
        "max_seconds": 30,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_last_frame": True,
        "supports_reference_images": True,
        "max_reference_images": 9,
        "supports_reference_videos": True,
        "max_reference_videos": 3,
        "supports_reference_audios": True,
        "max_reference_audios": 3,
        "max_total_references": 12,
        "supports_use_context_ir": True,
        "context_ir_max_seconds": 15,
        "supports_mute_audio": True,
        "supports_aigc_watermark": True,
        "supports_seed": False,
        "billing": "per_second",
    },
    "muse-video": {
        "label": "Muse Video",
        "resolutions": ["720p", "1080p"],
        "ratios": ["16:9", "9:16"],
        "min_seconds": 1,
        "max_seconds": 30,
        "default_seconds": 6,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": False,
        "max_reference_videos": 0,
        "supports_reference_audios": False,
        "max_reference_audios": 0,
        "max_total_references": 10,
        "billing": "per_request",
    },
}


def _clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def fallback_model_kind(model_id: object) -> str | None:
    """Classify a model ID using family conventions when /api/pricing is unavailable."""
    model = _clean(model_id).lower()
    if model in IMAGE_MODELS:
        return "image"
    if not MODEL_ID_PATTERN.fullmatch(model):
        return None
    if model in BUILTIN_VIDEO_SPECS or any(
        model.startswith(prefix)
        for prefix in ("seedance", "sdj-", "grok-imagine-video", "wan-", "magi", "minimax-h", "muse-video", "sora", "veo", "kling", "vidu")
    ):
        return "video"
    if (model.startswith(("gpt-image-", "nano-banana", "nana-banana", "seedream", "grok-imagine-image"))
            or model.startswith("gemini-") and ("image" in model or "banana" in model)):
        return None
    return "chat"


def fallback_image_protocol(model_id: object) -> str | None:
    model = _clean(model_id).lower()
    return image_protocol(model) if model in IMAGE_MODELS else None


def _image_entries() -> dict[str, dict[str, Any]]:
    return {model: {"id": model, "kind": "image", "protocol": image_protocol(model), "groups": [],
                    "endpoints": ["image-generation"], "tags": ["生图"], "description": ""}
            for model in IMAGE_MODELS}


def video_model_spec(model_id: object) -> dict[str, Any]:
    model = _clean(model_id).lower()
    if model in BUILTIN_VIDEO_SPECS:
        return dict(BUILTIN_VIDEO_SPECS[model])
    if model.startswith("seedance2.5"):
        return dict(BUILTIN_VIDEO_SPECS["seedance2.5"])
    if model.startswith("seedance"):
        return dict(BUILTIN_VIDEO_SPECS["seedance2.0"])
    if model.startswith("sdj-2.5"):
        return dict(BUILTIN_VIDEO_SPECS["sdj-2.5"])
    if model.startswith("sdj-"):
        return dict(BUILTIN_VIDEO_SPECS["sdj-2.0"])
    if model.startswith("grok-imagine-video"):
        return dict(BUILTIN_VIDEO_SPECS["grok-imagine-video-1.5"])
    if model.startswith("wan-"):
        return dict(BUILTIN_VIDEO_SPECS["wan-3.0"])
    return {
        "label": _clean(model_id) or "Video Model",
        "resolutions": ["480p", "720p", "1080p"],
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
        "min_seconds": 4,
        "max_seconds": 15,
        "default_seconds": 5,
        "modes": ["generate"],
        "supports_reference_images": True,
        "max_reference_images": 10,
        "supports_reference_videos": False,
        "max_reference_videos": 0,
        "supports_reference_audios": False,
        "max_reference_audios": 0,
        "max_total_references": 10,
    }


def _classify_pricing_entry(raw: dict[str, Any]) -> dict[str, Any] | None:
    model_id = _clean(raw.get("model_name"))
    if model_id.lower() not in IMAGE_MODELS and not MODEL_ID_PATTERN.fullmatch(model_id.lower()):
        return None
    lower = model_id.lower()
    tags_raw = _clean(raw.get("tags"))
    tags = [t.strip() for t in re.split(r"[,，/]+", tags_raw) if t.strip()]
    endpoints = [_clean(ep).lower() for ep in (raw.get("supported_endpoint_types") or []) if _clean(ep)]
    groups = [_clean(g) for g in (raw.get("enable_groups") or []) if _clean(g)]
    description = _clean(raw.get("description"))

    is_video = (
        any("视频" in tag or "video" in tag.lower() for tag in tags)
        or any(g == "视频分组" or "视频" in g for g in groups)
        or fallback_model_kind(lower) == "video"
    )
    text_only_model = (
        "仅支持文本" in description
        or (lower.startswith("gpt-") and not lower.startswith("gpt-image-") and "image-generation" not in endpoints)
    )
    is_image = not is_video and not text_only_model and (
        any("画图" in tag or "生图" in tag or "image" in tag.lower() for tag in tags)
        or "image-generation" in endpoints
        or "image-edits" in endpoints
        or fallback_model_kind(lower) == "image"
    )

    if lower in IMAGE_MODELS:
        kind = "image"
        protocol = image_protocol(lower)
    elif is_video:
        kind = "video"
        protocol = "openai-video"
    elif is_image or fallback_model_kind(lower) is None:
        return None
    else:
        kind = "chat"
        if "anthropic" in endpoints and "openai" not in endpoints:
            protocol = "anthropic"
        elif "openai-response" in endpoints and "openai" not in endpoints:
            protocol = "responses"
        else:
            protocol = "openai"

    raw_variants = raw.get("billing_plugin_variants")
    variants: list[dict[str, Any]] = []
    if isinstance(raw_variants, list):
        for v in raw_variants[:4]:
            if isinstance(v, dict) and _clean(v.get("billing_expr")):
                variants.append({
                    "plugin_key": _clean(v.get("plugin_key")),
                    "plugin_name": _clean(v.get("plugin_name")),
                    "billing_mode": _clean(v.get("billing_mode")),
                    "billing_expr": _clean(v.get("billing_expr")),
                })

    entry: dict[str, Any] = {
        "id": model_id,
        "kind": kind,
        "protocol": protocol,
        "groups": groups,
        "endpoints": endpoints,
        "tags": tags,
        "description": description[:240],
        "quota_type": int(raw.get("quota_type") or 0),
        "model_price": float(raw.get("model_price") or 0),
        "model_ratio": float(raw.get("model_ratio") or 0),
        "completion_ratio": float(raw.get("completion_ratio") or 0),
        "billing_mode": _clean(raw.get("billing_mode")),
        "billing_expr": _clean(raw.get("billing_expr")),
    }
    if variants:
        entry["billing_plugin_variants"] = variants
    if kind == "video":
        entry["video_spec"] = video_model_spec(model_id)
    return entry


def _normalize_pricing_response(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    raw_groups = payload.get("usable_group") if isinstance(payload.get("usable_group"), dict) else {}
    groups: dict[str, str] = {}
    for key, desc in raw_groups.items():
        name = _clean(key)
        if name and name.lower() != "auto":
            groups[name] = _clean(desc)[:240]

    raw_ratios = payload.get("group_ratio") if isinstance(payload.get("group_ratio"), dict) else {}
    group_ratios: dict[str, float] = {}
    for key, val in raw_ratios.items():
        name = _clean(key)
        if name and isinstance(val, (int, float)):
            group_ratios[name] = float(val)

    raw_data = payload.get("data") if isinstance(payload.get("data"), list) else []
    models = _image_entries()
    if base_url == DEFAULT_BASE_URL:
        models["happywan"] = _classify_pricing_entry({"model_name": "happywan"})
    for item in raw_data:
        if not isinstance(item, dict):
            continue
        parsed = _classify_pricing_entry(item)
        if parsed:
            models[parsed["id"]] = parsed
            for group_name in parsed["groups"]:
                groups.setdefault(group_name, "")

    return {
        "base_url": base_url,
        "fetched_at": time.time(),
        "groups": groups,
        "group_ratios": group_ratios,
        "models": models,
    }


def load_cached_catalog(base_url: str = DEFAULT_BASE_URL) -> dict[str, Any] | None:
    canonical = validate_base_url(base_url or DEFAULT_BASE_URL)
    try:
        raw = json.loads(PRICING_CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("sites"), dict):
            site = raw["sites"].get(canonical)
            if isinstance(site, dict) and isinstance(site.get("models"), dict) and "group_ratios" in site:
                for mid, minfo in list(site["models"].items()):
                    if not isinstance(minfo, dict):
                        continue
                    mlow = mid.lower()
                    desc = str(minfo.get("description") or "")
                    eps = minfo.get("endpoints") or []
                    if mlow == "happywan":
                        minfo.update(kind="video", protocol="openai-video", video_spec=video_model_spec(mid))
                    elif mlow in IMAGE_MODELS:
                        minfo.update(kind="image", protocol=image_protocol(mlow))
                    elif minfo.get("kind") == "image" and (
                        "仅支持文本" in desc
                        or (mlow.startswith("gpt-") and not mlow.startswith("gpt-image-") and "image-generation" not in eps)
                    ):
                        minfo["kind"] = "chat"
                        minfo["protocol"] = "openai"
                    elif minfo.get("kind") == "image" or fallback_model_kind(mid) is None:
                        del site["models"][mid]
                    elif minfo.get("kind") == "video":
                        minfo["video_spec"] = video_model_spec(mid)
                site["models"] = {**_image_entries(), **site["models"]}
                if canonical == DEFAULT_BASE_URL:
                    site["models"].setdefault("happywan", _classify_pricing_entry({"model_name": "happywan"}))
                return site
    except (OSError, ValueError):
        return None
    return None


def sync_pricing_catalog(base_url: str = DEFAULT_BASE_URL, *, force: bool = False, timeout: int = 12) -> dict[str, Any]:
    canonical = validate_base_url(base_url or DEFAULT_BASE_URL)
    cached = load_cached_catalog(canonical)
    if cached and not force and (time.time() - float(cached.get("fetched_at") or 0)) < PRICING_CACHE_TTL_SECONDS:
        return cached

    url = f"{canonical}/api/pricing"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "xiaoan-studio/1.0",
            "Accept": "application/json",
        },
    )
    try:
        ssl_ctx = ssl.create_default_context()
        ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if ignore_eof:
            ssl_ctx.options |= ignore_eof
        with urllib.request.urlopen(request, timeout=timeout, context=ssl_ctx) as response:
            body = response.read(PRICING_MAX_BYTES + 1)
        if len(body) > PRICING_MAX_BYTES:
            raise ValueError("pricing payload exceeded safety limit")
        payload = json.loads(body.decode("utf-8", errors="replace"))
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("pricing endpoint did not return model list")
        normalized = _normalize_pricing_entry_bundle(canonical, payload)
        _save_cached_catalog(canonical, normalized)
        return normalized
    except (OSError, ValueError, urllib.error.URLError):
        if cached:
            return cached
        return _builtin_fallback_catalog(canonical)


def _normalize_pricing_entry_bundle(canonical: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _normalize_pricing_response(canonical, payload)


def _save_cached_catalog(canonical: str, site_data: dict[str, Any]) -> None:
    try:
        existing = json.loads(PRICING_CACHE_PATH.read_text(encoding="utf-8"))
        sites = existing.get("sites") if isinstance(existing, dict) and isinstance(existing.get("sites"), dict) else {}
    except (OSError, ValueError):
        sites = {}
    sites[canonical] = site_data
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    temp = PRICING_CACHE_PATH.with_name(f".{PRICING_CACHE_PATH.name}.{secrets.token_hex(4)}.tmp")
    temp.write_text(json.dumps({"sites": sites}, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(temp, 0o600)
        temp.replace(PRICING_CACHE_PATH)
    finally:
        temp.unlink(missing_ok=True)


def _builtin_fallback_catalog(base_url: str) -> dict[str, Any]:
    models = _image_entries()
    for video_id, spec in BUILTIN_VIDEO_SPECS.items():
        models[video_id] = {
            "id": video_id,
            "kind": "video",
            "protocol": "openai-video",
            "groups": ["视频分组"],
            "endpoints": ["openai"],
            "tags": ["文生视频", "图生视频"],
            "description": spec["label"],
            "video_spec": dict(spec),
        }
    return {
        "base_url": base_url,
        "fetched_at": 0,
        "groups": {
            "视频分组": "视频生成分组（Seedance / Wan 3.0 / MAGI-2 / MiniMax H3 / Muse）",
            "codex-pro-max": "Codex / OpenAI 高稳对话分组",
            "cc max": "Claude 对话分组",
        },
        "group_ratios": {"视频分组": 1.0},
        "models": models,
    }


def resolve_model_info(model_id: object, base_url: str = DEFAULT_BASE_URL) -> dict[str, Any] | None:
    model = _clean(model_id)
    if not model:
        return None
    catalog = load_cached_catalog(base_url) or _builtin_fallback_catalog(validate_base_url(base_url or DEFAULT_BASE_URL))
    models = catalog.get("models") or {}
    if model in models:
        return dict(models[model])
    lower = model.lower()
    for key, info in models.items():
        if key.lower() == lower:
            return dict(info)
    kind = fallback_model_kind(lower)
    if not kind:
        return None
    protocol = (
        fallback_image_protocol(lower) or "openai"
        if kind == "image"
        else "openai-video"
        if kind == "video"
        else "anthropic"
        if lower.startswith("claude-")
        else "openai"
    )
    result: dict[str, Any] = {
        "id": model,
        "kind": kind,
        "protocol": protocol,
        "groups": [],
        "endpoints": [],
        "tags": [],
        "description": "",
    }
    if kind == "video":
        result["video_spec"] = video_model_spec(model)
    return result


def classify_models_for_connection(raw_model_ids: list[str], base_url: str = DEFAULT_BASE_URL) -> dict[str, Any]:
    """Partition /v1/models output into image, video, chat models and infer Klong token groups."""
    catalog = sync_pricing_catalog(base_url, force=False)
    catalog_models: dict[str, dict[str, Any]] = catalog.get("models") or {}
    lower_lookup = {k.lower(): v for k, v in catalog_models.items()}

    image_models: list[str] = []
    video_models: list[str] = []
    chat_models: list[str] = []
    all_models: list[str] = []
    group_votes: dict[str, int] = {}
    group_totals: dict[str, int] = {}

    for info in catalog_models.values():
        for g in info.get("groups") or []:
            group_totals[g] = group_totals.get(g, 0) + 1

    seen: set[str] = set()
    known_catalog_count = 0
    for raw in raw_model_ids:
        model = _clean(raw)
        if not model or model in seen:
            continue
        seen.add(model)
        info = catalog_models.get(model) or lower_lookup.get(model.lower())
        if info:
            known_catalog_count += 1
            kind = info.get("kind")
            for g in info.get("groups") or []:
                group_votes[g] = group_votes.get(g, 0) + 1
        else:
            kind = fallback_model_kind(model)

        if not kind or (kind == "image" and model not in IMAGE_MODELS):
            continue
        all_models.append(model)
        if kind == "image":
            image_models.append(model)
        elif kind == "video":
            video_models.append(model)
        elif kind == "chat":
            chat_models.append(model)

    exact_matches: list[tuple[float, int, str]] = []
    if known_catalog_count > 0 and group_totals:
        for group_name, hits in group_votes.items():
            g_total = group_totals.get(group_name, 0)
            if not g_total:
                continue
            union = g_total + known_catalog_count - hits
            jaccard = (hits / union) if union > 0 else 0.0
            if jaccard >= 0.88:
                exact_matches.append((jaccard, hits, group_name))

    if exact_matches:
        exact_matches.sort(reverse=True)
        detected_groups = [name for _, _, name in exact_matches[:4]]
    else:
        # Infer the most likely group(s) for this API key by coverage & vote count
        scored_groups: list[tuple[float, int, str]] = []
        for group_name, hits in group_votes.items():
            total_in_group = max(1, group_totals.get(group_name, 1))
            coverage = hits / total_in_group
            if coverage >= 0.45 or (hits >= 2 and hits >= len(all_models) * 0.5):
                scored_groups.append((coverage, hits, group_name))
        scored_groups.sort(reverse=True)
        detected_groups = [name for _, _, name in scored_groups[:4]]
        if not detected_groups and group_votes:
            best = max(group_votes.items(), key=lambda kv: kv[1])[0]
            detected_groups = [best]

    return {
        "all_models": all_models[:500],
        "image_models": image_models[:300],
        "video_models": video_models[:200],
        "chat_models": chat_models[:300],
        "detected_groups": detected_groups,
    }
