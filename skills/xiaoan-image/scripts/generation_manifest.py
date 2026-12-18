"""Build and persist generation manifests shared by the CLI and Xiaoan Studio (images and videos)."""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


import sdj_video
from happywan import PARAMS as HAPPYWAN_PARAMS


JOB_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,80}")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def clean_multiline(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def validate_job_id(value: object) -> str:
    job_id = clean(value)
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise ValueError("job id must contain only letters, numbers, underscores, or hyphens")
    return job_id


def _manifest_media_items(output_dir: Path, raw_items: object) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return items
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        entry = dict(raw_item)
        try:
            path = Path(str(entry.get("output"))).expanduser().resolve()
            relative = path.relative_to(output_dir).as_posix()
        except (OSError, ValueError):
            continue
        items.append({
            **{key: value for key, value in entry.items() if key not in {"output", "url", "id"}},
            "path": relative,
        })
    return items


def build_generation_manifest(
    output_dir: Path,
    job: dict[str, Any],
    payload: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    output_dir = output_dir.expanduser().resolve()
    job_id = validate_job_id(job.get("id"))
    media_type = clean(job.get("media_type") or result.get("media_type") or payload.get("media_type")) or "image"
    images = _manifest_media_items(output_dir, result.get("images", []))
    videos = _manifest_media_items(output_dir, result.get("videos", []))
    succeeded_default = len(videos) if media_type == "video" else len(images)
    status = clean(job.get("status")) or "completed"
    completed_at = job.get("completed_at", "")
    if not completed_at and status in {"completed", "failed"}:
        completed_at = now_iso()
    manifest: dict[str, Any] = {
        "job_id": job_id,
        "media_type": media_type,
        "name": clean(job.get("name")),
        "status": status,
        "created_at": job.get("created_at") or now_iso(),
        "updated_at": job.get("updated_at") or completed_at or job.get("started_at") or job.get("created_at") or now_iso(),
        "started_at": job.get("started_at", ""),
        "completed_at": completed_at,
        "prompt": clean_multiline(payload.get("prompt")),
        "model": clean(job.get("model")),
        "connection_id": clean(job.get("connection_id")),
        "connection_name": clean(job.get("connection_name")),
        "protocol": clean(result.get("protocol") or payload.get("protocol")),
        "mode": clean(result.get("mode") or payload.get("mode")),
        "size": clean(payload.get("size")),
        "aspect_ratio": clean(payload.get("aspect_ratio") or job.get("aspect_ratio")),
        "image_size": clean(payload.get("image_size") or job.get("image_size")).upper(),
        "submitted_aspect_ratio": clean(payload.get("submitted_aspect_ratio") or job.get("submitted_aspect_ratio") or payload.get("aspect_ratio") or job.get("aspect_ratio")),
        "submitted_image_size": clean(payload.get("submitted_image_size") or job.get("submitted_image_size") or payload.get("image_size") or job.get("image_size")).upper(),
        "reference_images": payload.get("reference_images") or job.get("reference_images") or [] if media_type == "image" else [],
        "provider_options": payload.get("provider_options") or job.get("provider_options") or {} if media_type == "image" else {},
        "quality": clean((payload.get("provider_options") or {}).get("quality") or payload.get("quality") or job.get("quality")),
        "background": clean((payload.get("provider_options") or {}).get("background") or payload.get("background") or job.get("background")),
        "output_format": clean((payload.get("provider_options") or {}).get("output_format") or payload.get("output_format") or job.get("output_format")),
        "reference_files": [clean(x) for x in (payload.get("reference_files") or job.get("reference_files") or []) if clean(x)],
        "resolution": clean(payload.get("resolution") or job.get("resolution")),
        "seconds": int(payload.get("seconds") or job.get("seconds") or 0),
        "remote_task_id": clean(result.get("remote_task_id") or job.get("remote_task_id")),
        "count": int(job.get("count", 1) or 1),
        "requested": int(result.get("requested", job.get("count", 1)) or 1),
        "concurrency": int(job.get("concurrency", 1) or 1),
        "succeeded": int(result.get("succeeded", succeeded_default) or 0),
        "failed": int(result.get("failed", 0) or 0),
        "duration_seconds": result.get("duration_seconds"),
        "failures": result.get("failures", []),
        "progress": [str(line) for line in job.get("progress", [])][-80:],
        "error": clean_multiline(job.get("error"))[:1000],
        "batches": result.get("batches", []),
        "current_batch": result.get("current_batch"),
        "images": images,
        "videos": videos,
    }
    if job.get("model") == "happywan":
        manifest["remote_status"] = result.get("remote_status") or job.get("remote_status", "")
        manifest["project_id"] = job.get("project_id", "default")
        for key in HAPPYWAN_PARAMS:
            if key in job or key in payload:
                manifest[key] = job[key] if key in job else payload[key]
        if isinstance(result.get("usage"), dict):
            manifest["usage"] = result["usage"]
    elif sdj_video.is_json_model(job.get("model")):
        manifest["remote_status"] = result.get("remote_status") or job.get("remote_status", "")
        manifest["project_id"] = job.get("project_id", "default")
        for key in sdj_video.PARAMS:
            if key in job or key in payload:
                manifest[key] = job[key] if key in job else payload[key]
        if isinstance(result.get("usage"), dict):
            manifest["usage"] = result["usage"]
        for meta_key in ("video_url", "jm_video_url", "last_frame_url", "draft", "upgrade_expires_at"):
            if meta_key in result:
                manifest[meta_key] = result[meta_key]
            elif meta_key in job:
                manifest[meta_key] = job[meta_key]
    return manifest


def write_generation_manifest(output_dir: Path, manifest: dict[str, Any]) -> Path:
    output_dir = output_dir.expanduser().resolve()
    job_id = validate_job_id(manifest.get("job_id"))
    metadata_dir = output_dir / ".xiaoan" / "jobs"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    target = metadata_dir / f"{job_id}.json"
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def record_generation_manifest(
    output_dir: Path,
    job: dict[str, Any],
    payload: dict[str, Any],
    result: dict[str, Any],
) -> tuple[dict[str, Any], Path]:
    manifest = build_generation_manifest(output_dir, job, payload, result)
    return manifest, write_generation_manifest(output_dir, manifest)
