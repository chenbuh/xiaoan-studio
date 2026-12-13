#!/usr/bin/env python3
"""Generate images using Seedream, OpenAI or Gemini and save the returned artifacts."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import struct
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from connection_store import resolve_cli_connection, resolve_output_directory, validate_base_url
from generation_manifest import now_iso, record_generation_manifest, validate_job_id
from pricing_catalog import classify_models_for_connection
from seedream import DEFAULT_MODEL, request_json
from image_relay import MODELS, artifact_bytes, image_protocol, run_task, task_body


def _is_svg_bytes(content: bytes) -> bool:
    head = content[:2048].lstrip()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    low = head.lower()
    return low.startswith(b"<svg") or (low.startswith(b"<?xml") and b"<svg" in low)


def validate_image(content: bytes) -> None:
    signatures = (
        b"\x89PNG\r\n\x1a\n",
        b"\xff\xd8\xff",
        b"GIF87a",
        b"GIF89a",
    )
    is_webp = len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    if not is_webp and not _is_svg_bytes(content) and not any(content.startswith(signature) for signature in signatures):
        raise RuntimeError("The API response is not a supported PNG, JPEG, GIF, WebP, or SVG image")


def output_image_mime(content: bytes, fallback: str = "") -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if _is_svg_bytes(content):
        return "image/svg+xml"
    normalized = str(fallback or "").split(";", 1)[0].strip().lower()
    return normalized if normalized.startswith("image/") else "application/octet-stream"


def image_extension(mime_type: str) -> str:
    return {
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/svg+xml": ".svg",
    }.get(str(mime_type).split(";", 1)[0].lower(), ".png")


def image_dimensions(content: bytes) -> tuple[int | None, int | None]:
    if content.startswith(b"\x89PNG\r\n\x1a\n") and len(content) >= 24:
        return struct.unpack(">II", content[16:24])
    if content.startswith((b"GIF87a", b"GIF89a")) and len(content) >= 10:
        return struct.unpack("<HH", content[6:10])
    if content.startswith(b"\xff\xd8"):
        offset = 2
        start_of_frame = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while offset + 9 <= len(content):
            if content[offset] != 0xFF:
                offset += 1
                continue
            marker = content[offset + 1]
            if marker in start_of_frame:
                height, width = struct.unpack(">HH", content[offset + 5:offset + 9])
                return width, height
            if marker in {0xD8, 0xD9}:
                offset += 2
                continue
            if offset + 4 > len(content):
                break
            segment_length = struct.unpack(">H", content[offset + 2:offset + 4])[0]
            if segment_length < 2:
                break
            offset += 2 + segment_length
    if len(content) >= 30 and content[:4] == b"RIFF" and content[8:16] == b"WEBPVP8X":
        width = int.from_bytes(content[24:27], "little") + 1
        height = int.from_bytes(content[27:30], "little") + 1
        return width, height
    return None, None


def fetch_raw_models(base_url: str, api_key: str, timeout: int) -> list[str]:
    result = request_json(
        base_url.rstrip("/") + "/v1/models",
        api_key,
        None,
        timeout,
    )
    if isinstance(result, list):
        raw_models = result
    elif isinstance(result, dict):
        if isinstance(result.get("data"), list):
            raw_models = result["data"]
        elif isinstance(result.get("models"), list):
            raw_models = result["models"]
        else:
            raise RuntimeError("Model API response did not contain a model array")
    else:
        raise RuntimeError("Model API response did not contain a model array")

    models: list[str] = []
    seen: set[str] = set()
    for item in raw_models:
        model = item if isinstance(item, str) else item.get("id") if isinstance(item, dict) else ""
        model = str(model or "").strip()
        if model and model not in seen:
            seen.add(model)
            models.append(model)
    return models


def list_models_bundle(base_url: str, api_key: str, timeout: int) -> dict[str, Any]:
    raw_ids = fetch_raw_models(base_url, api_key, timeout)
    classified = classify_models_for_connection(raw_ids, base_url)
    return {
        "models": classified["image_models"],
        "video_models": classified["video_models"],
        "chat_models": classified["chat_models"],
        "all_models": classified["all_models"],
        "detected_groups": classified["detected_groups"],
    }


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODELS)
    parser.add_argument("--prompt", default="", help="图像生成提示词。拆层时可留空。")
    parser.add_argument("--size", "--resolution", help="分辨率预设或 WIDTHxHEIGHT")
    parser.add_argument("--count", type=int, default=1, help="一次任务的图片数量（Seedream 1–16，GPT 1–10，Gemini 1）")
    parser.add_argument("--reference-image", "--input-image", action="append", default=[], metavar="URL_OR_PATH",
                        help="可重复传入最多 14 张公开 HTTP(S) 参考图或本地 PNG/JPEG/WebP 文件（OpenAI/Gemini 支持直传）")
    parser.add_argument("--layer", action="store_true", help="拆层，需要一张参考图")
    parser.add_argument("--layer-max-count", type=int, help="Seedream 5.5 拆层上限（2–30）")
    parser.add_argument("--quality", choices=("auto", "low", "medium", "high", "xhigh", "max"), help="OpenAI 质量档位")
    parser.add_argument("--background", choices=("auto", "transparent", "opaque"), help="OpenAI 背景模式")
    parser.add_argument("--output-format", choices=("auto", "png", "jpeg", "webp", "gif", "svg"), help="OpenAI 输出格式")
    parser.add_argument("--frame-count", type=int, help="OpenAI GIF 总帧数（2–16）")
    parser.add_argument("--frame-duration-ms", type=int, help="OpenAI GIF 单帧间隔毫秒（20–2000）")
    parser.add_argument("--base-url")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--retries", type=int, choices=range(6), default=2, help="查询和下载的重试次数")
    parser.add_argument("--protocol", choices=("auto", "seedream", "openai", "gemini"), default="auto", help=argparse.SUPPRESS)
    parser.add_argument("--output", help="目标文件名，多张图片自动添加序号")
    parser.add_argument("--name", help="工作台中的任务名称")
    parser.add_argument("--job-id")
    parser.add_argument("--gallery-dir", default=resolve_output_directory()["path"])
    parser.add_argument("--connection-id", default="", help=argparse.SUPPRESS)
    parser.add_argument("--connection-name", default="", help=argparse.SUPPRESS)
    parser.add_argument("--no-progress", action="store_true")
    parser.add_argument("--no-history", action="store_true")
    parser.add_argument("--check", action="store_true", help="查询指定模型是否在服务端模型列表中")
    parser.add_argument("--list-models", action="store_true", help="同步生图、视频和对话模型")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")
    return args


def save_image(data, mime, output):
    validate_image(data)
    mime = output_image_mime(data, mime)
    width, height = image_dimensions(data)
    path = output.with_suffix(image_extension(mime))
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(5)}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"output": str(path), "width": width, "height": height, "bytes": len(data), "mime_type": mime}


def main():
    args = parse_args()
    try:
        conn = resolve_cli_connection(process_connection_id=args.connection_id, process_connection_name=args.connection_name,
                                      target_model=args.model or "")
        base = validate_base_url(args.base_url or conn["base_url"])
        key = conn["api_key"]
        default = conn.get("default_model")
        model = args.model or (default if default in MODELS else DEFAULT_MODEL)
        protocol = image_protocol(model)
        if args.protocol not in ("auto", protocol):
            raise ValueError("所选协议与模型不匹配")
        if args.check or args.list_models:
            bundle = list_models_bundle(base, key, args.timeout)
            if args.check:
                if model not in bundle["models"]:
                    raise ValueError(f"当前密钥未列出 {model}")
                bundle = {"available": True, "model": model, "protocol": protocol}
            print(json.dumps(bundle, ensure_ascii=False))
            return 0
        opts = {"layer": True} if args.layer else {}
        if args.layer_max_count is not None:
            opts["layer_max_count"] = args.layer_max_count
        if args.quality and args.quality != "auto":
            opts["quality"] = args.quality
        if args.background and args.background != "auto":
            opts["background"] = args.background
        if args.output_format and args.output_format != "auto":
            opts["output_format"] = args.output_format
        if args.frame_count is not None:
            opts["frame_count"] = args.frame_count
        if args.frame_duration_ms is not None:
            opts["frame_duration_ms"] = args.frame_duration_ms
        body = task_body(model, args.prompt, args.size, args.count, args.reference_image, opts)
        gallery = Path(args.gallery_dir).expanduser().resolve()
        output = (Path(args.output).expanduser().resolve() if args.output else
                  gallery / datetime.now().strftime("generated-%Y%m%d-%H%M%S-%f.png"))
        job_id = validate_job_id(args.job_id or f"studio-{secrets.token_hex(8)}")
        output.parent.mkdir(parents=True, exist_ok=True)
    except (ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    started = time.monotonic()
    job = {"id": job_id, "name": args.name or output.stem, "model": model, "media_type": "image",
           "created_at": now_iso(), "started_at": now_iso(), "status": "running", "protocol": protocol,
           "connection_id": conn["id"], "connection_name": conn["name"], "prompt": args.prompt,
           "mode": "image-to-image" if args.reference_image else "text-to-image", "size": body["resolution"],
           "count": args.count, "concurrency": 1, "reference_images": args.reference_image,
           "provider_options": opts, "progress": []}
    result = {"media_type": "image", "model": model, "protocol": protocol, "mode": job["mode"],
              "requested": args.count, "concurrency": 1, "images": [], "failures": [], "failed": 0, "succeeded": 0}
    history_path = None

    def progress(line):
        job["progress"].append(line)
        if not args.no_progress:
            print(line, file=sys.stderr, flush=True)

    def history():
        nonlocal history_path
        if not args.no_history and output.is_relative_to(gallery):
            _, path = record_generation_manifest(gallery, job, job, result)
            history_path = str(path)

    def upstream_progress(line):
        progress(line)
        if line.startswith("[task] "):
            job["remote_task_id"] = line[7:]
            result["remote_task_id"] = job["remote_task_id"]
            history()

    try:
        history()
        task_id, items = run_task(base, key, body, args.timeout, args.retries, upstream_progress)
        for index, item in enumerate(items, 1):
            url = item.get("url") if isinstance(item, dict) else item
            try:
                data, mime = artifact_bytes(base, key, model, task_id, index - 1, item, args.timeout, args.retries)
                path = output if max(len(items), args.count) == 1 else output.with_name(f"{output.stem}-{index:03d}{output.suffix}")
                image = {"index": index, **save_image(data, mime, path)}
                if isinstance(item, dict):
                    if isinstance(item.get("size"), str) and item["size"]:
                        image["size"] = item["size"]
                    if isinstance(item.get("layer"), dict):
                        image["layer"] = item["layer"]
                if isinstance(url, str) and url.startswith("https://"):
                    image["remote_url"] = url
                result["images"].append(image)
                if not args.no_progress:
                    print("[partial_json] " + json.dumps(image, ensure_ascii=False), file=sys.stderr, flush=True)
            except (RuntimeError, ValueError, OSError) as exc:
                result["failures"].append({"index": index, "error": f"{task_id}: {exc}"})
        for index in range(len(items) + 1, args.count + 1):
            result["failures"].append({"index": index, "error": f"{task_id}: 任务未返回第 {index} 张图片"})
        result["failed"] = len(result["failures"])
    except (ValueError, RuntimeError, OSError) as exc:
        result["failed"] = args.count
        result["failures"].append({"error": str(exc)})
    result["succeeded"] = len(result["images"])
    result["duration_seconds"] = round(time.monotonic() - started, 3)
    job.update(status="failed" if result["failed"] else "completed", completed_at=now_iso(),
               error="; ".join(f["error"] for f in result["failures"]))
    if job["error"]:
        progress(job["error"])
    history()
    print(json.dumps({**job, "history_manifest": history_path, "result": result}, ensure_ascii=False))
    return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
