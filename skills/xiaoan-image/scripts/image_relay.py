"""Supported image models and the OpenAI/Gemini async image relay."""
import base64
import http.client
import ipaddress
import json
import math
import re
import secrets
import socket
import time
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.request import Request

import seedream
from ephemeral_refs import decode_data_url_image, detect_image_mime

GPT_NAMES = ("gpt-image-2", "gpt-image-2.5-flare", "gpt-image-2.5-sunburst",
             "gpt-image-2.6-flare", "gpt-image-2.6-sunburst")
GPT_MODELS = GPT_NAMES + tuple("[官渠]" + name for name in GPT_NAMES)
GEMINI_MODELS = ("gemini-3.1-flash-lite-image", "gemini-nano-banana-2.1", "gemini-3-pro-image-preview", "gemini-nano-banana-3")
MODELS = seedream.MODELS + GPT_MODELS + GEMINI_MODELS
GPT_SIZES = ("auto", "1024x1024", "1536x1024", "1024x1536")
GEMINI_SIZES = ("auto", "1K", "2K", "4K")
GEMINI_8K_MODELS = ("gemini-nano-banana-3",)
GEMINI_8K_SIZES = ("auto", "1K", "2K", "4K", "8K")
GEMINI_BASE_SIZES = {
    "1:1": (1024, 1024),
    "16:9": (1376, 768),
    "9:16": (768, 1376),
    "4:3": (1200, 896),
    "3:4": (896, 1200),
    "3:2": (1264, 848),
    "2:3": (848, 1264),
    "21:9": (1584, 672),
    "5:4": (1152, 928),
    "4:5": (928, 1152),
    "3:1": (1536, 512),
    "1:3": (512, 1536),
}
GEMINI_ASPECT_RATIOS = (*GEMINI_BASE_SIZES.keys(), "4:1", "1:4", "8:1", "1:8")
OPENAI_BACKGROUNDS = ("auto", "transparent", "opaque")
OPENAI_QUALITIES_2 = ("auto", "low", "medium", "high")
OPENAI_QUALITIES_25 = ("auto", "low", "medium", "high", "xhigh", "max")
OPENAI_FORMATS_BASE = ("auto", "png", "jpeg", "webp")
OPENAI_FORMATS_26 = ("auto", "png", "jpeg", "webp", "gif", "svg")
OPENAI_OPTION_KEYS = {"quality", "background", "output_format", "frame_count", "frame_duration_ms"}
RESULT_LIMIT = 64 * 1024 * 1024
REFERENCE_LIMIT = 32 * 1024 * 1024
TASKS = "/v1/images/generations"


def _base_openai_model(model):
    name = str(model or "").strip().lower()
    return name[4:] if name.startswith("[官渠]") else name


def openai_quality_options(model):
    return OPENAI_QUALITIES_2 if _base_openai_model(model) == "gpt-image-2" else OPENAI_QUALITIES_25


def openai_output_formats(model):
    return OPENAI_FORMATS_26 if _base_openai_model(model).startswith("gpt-image-2.6") else OPENAI_FORMATS_BASE


def validate_openai_size(size):
    raw = str(size or "auto").strip()
    if not raw or raw.lower() == "auto":
        return "auto"
    dims = re.fullmatch(r"(\d+)\s*[xX×]\s*(\d+)", raw)
    if not dims:
        raise ValueError("OpenAI 尺寸须为 auto 或宽x高像素（如 1024x1024、1280x720）")
    w, h = int(dims.group(1)), int(dims.group(2))
    if w <= 0 or h <= 0:
        raise ValueError("宽高须为正整数")
    if w % 16 != 0 or h % 16 != 0:
        raise ValueError("OpenAI 自定义尺寸的宽和高都必须为 16 的倍数")
    if max(w, h) > 3840:
        raise ValueError("OpenAI 自定义尺寸单边不能超过 3840 像素")
    pixels = w * h
    if not 655_360 <= pixels <= 8_294_400:
        raise ValueError("OpenAI 自定义尺寸总像素须在 655,360 至 8,294,400 之间")
    if w > h * 3 or h > w * 3:
        raise ValueError("OpenAI 自定义尺寸宽高比须在 1:3 至 3:1 之间")
    return f"{w}x{h}"


def gemini_supports_8k(model=None):
    return str(model or "").strip().lower() in GEMINI_8K_MODELS


def validate_gemini_size(size, model=None):
    raw = str(size or "auto").strip()
    if not raw or raw.lower() == "auto":
        return "auto"
    supports_8k = gemini_supports_8k(model)
    allowed_tiers = ("1K", "2K", "4K", "8K") if supports_8k else ("1K", "2K", "4K")
    max_edge = 16384 if supports_8k else 8192
    upper = raw.upper()
    if upper in allowed_tiers:
        return upper
    dims = re.fullmatch(r"(\d+)\s*[xX×]\s*(\d+)", raw)
    if dims:
        w, h = int(dims.group(1)), int(dims.group(2))
        if 64 <= w <= max_edge and 64 <= h <= max_edge and w <= h * 8 and h <= w * 8:
            return f"{w}x{h}"
        raise ValueError(f"Gemini 自定义尺寸宽高须在 64–{max_edge} 像素且比例在 1:8–8:1 之间")
    tier_text = "、".join(allowed_tiers)
    raise ValueError(f"Gemini 尺寸须为 auto、{tier_text} 或宽x高像素（如 1920x1080）")


def gemini_image_config(size, model=None):
    normalized = validate_gemini_size(size, model=model)
    if normalized == "auto":
        return {}
    if normalized in ("1K", "2K", "4K", "8K"):
        return {"imageSize": normalized}
    supports_8k = gemini_supports_8k(model)
    w, h = map(int, normalized.split("x"))
    multipliers = ((1, "1K"), (2, "2K"), (4, "4K"), (8, "8K")) if supports_8k else ((1, "1K"), (2, "2K"), (4, "4K"))
    for ratio, (bw, bh) in GEMINI_BASE_SIZES.items():
        for mult, tier in multipliers:
            if bw * mult == w and bh * mult == h:
                return {"aspectRatio": ratio, "imageSize": tier}
    best_ratio = min(
        GEMINI_ASPECT_RATIOS,
        key=lambda r: abs(math.log((w / h) / (int(r.split(":")[0]) / int(r.split(":")[1])))),
    )
    pixels = w * h
    if max(w, h) <= 1600 and pixels <= 1_800_000:
        tier = "1K"
    elif max(w, h) <= 3200 and pixels <= 5_500_000:
        tier = "2K"
    elif not supports_8k or (max(w, h) <= 6400 and pixels <= 20_000_000):
        tier = "4K"
    else:
        tier = "8K"
    return {"aspectRatio": best_ratio, "imageSize": tier}


def image_protocol(model):
    if model in GPT_MODELS:
        return "openai"
    if model in GEMINI_MODELS:
        return "gemini"
    if model in seedream.MODELS:
        return "seedream"
    raise ValueError(f"不支持的生图模型：{model}")


def default_size(model):
    if image_protocol(model) == "seedream":
        return "2K" if model == "seedream-5.0-lite" else "1K"
    return "auto"


def _normalize_reference_item(ref):
    raw = str(ref or "").strip()
    if not raw:
        raise ValueError("参考图不能为空")
    if raw.lower().startswith("data:image/"):
        decode_data_url_image(raw, REFERENCE_LIMIT)
        return raw
    if not raw.lower().startswith(("http://", "https://")):
        path = Path(raw).expanduser()
        if path.is_file():
            size = path.stat().st_size
            if size <= 0 or size > REFERENCE_LIMIT:
                raise ValueError("单张本地参考图须非空且不超过 32 MiB")
            detect_image_mime(path.read_bytes())
            return str(path.resolve())
    return seedream._public_url(raw, {"http", "https"})


def task_body(model, prompt, size=None, count=1, reference_images=None, provider_options=None):
    protocol = image_protocol(model)
    if protocol == "seedream":
        return seedream.task_body(model, prompt, size, count, reference_images, provider_options)
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100_000:
        raise ValueError("需要 1 至 100,000 个字符的提示词")
    if provider_options is not None and not isinstance(provider_options, dict):
        raise ValueError("无效的 provider_options")
    raw_opts = dict(provider_options or {})
    if raw_opts.get("layer") or "layer_max_count" in raw_opts:
        raise ValueError("仅部分 Seedream 模型支持拆层选项")
    raw_opts.pop("layer", None)
    limit = 10 if protocol == "openai" else 1
    if type(count) is not int or not 1 <= count <= limit:
        raise ValueError(f"{model} 生成张数须为 1 至 {limit} 的整数")
    refs = [] if reference_images is None else reference_images
    if not isinstance(refs, list) or len(refs) > 14:
        raise ValueError("最多支持 14 张参考图")
    normalized_refs = [_normalize_reference_item(ref) for ref in refs]
    if protocol == "gemini":
        if raw_opts:
            raise ValueError("仅部分 Seedream 模型支持拆层选项")
        resolution = validate_gemini_size(size, model=model)
        return {"model": model, "prompt": prompt.strip(), "resolution": resolution, "n": count,
                "reference_images": normalized_refs}

    unknown = set(raw_opts) - OPENAI_OPTION_KEYS
    if unknown:
        raise ValueError(f"不支持的 OpenAI 生图参数：{', '.join(sorted(unknown))}")
    resolution = validate_openai_size(size)
    normalized_opts = {}

    quality = str(raw_opts.get("quality") or "auto").strip().lower()
    allowed_qualities = openai_quality_options(model)
    if quality not in allowed_qualities:
        raise ValueError(f"{model} 支持的质量档位为 {', '.join(allowed_qualities)}")
    if quality != "auto":
        normalized_opts["quality"] = quality

    background = str(raw_opts.get("background") or "auto").strip().lower()
    if background not in OPENAI_BACKGROUNDS:
        raise ValueError("OpenAI 背景仅支持 auto、transparent、opaque")
    if background != "auto":
        normalized_opts["background"] = background

    output_format = str(raw_opts.get("output_format") or "auto").strip().lower()
    allowed_formats = openai_output_formats(model)
    if output_format not in allowed_formats:
        raise ValueError(f"{model} 支持的输出格式为 {', '.join(allowed_formats)}")
    if output_format != "auto":
        normalized_opts["output_format"] = output_format

    if background == "transparent" and output_format in ("jpeg", "svg"):
        raise ValueError("透明背景仅支持 PNG、WebP、GIF 或自动输出格式")
    if output_format == "svg" and (count != 1 or normalized_refs):
        raise ValueError("SVG 矢量输出仅支持文生图且单次生成 1 张")

    for key, low, high, label in (
        ("frame_count", 2, 16, "GIF 总帧数须为 2 至 16 的整数"),
        ("frame_duration_ms", 20, 2000, "GIF 单帧间隔须为 20 至 2000 毫秒的整数"),
    ):
        if key in raw_opts and raw_opts[key] not in (None, ""):
            if output_format != "gif":
                raise ValueError("仅 GIF 动图模式支持设置帧数与帧间隔")
            val = raw_opts[key]
            if type(val) is not int or not low <= val <= high:
                raise ValueError(label)
            normalized_opts[key] = val

    result = {"model": model, "prompt": prompt.strip(), "resolution": resolution, "n": count,
              "reference_images": normalized_refs}
    if normalized_opts:
        result["provider_options"] = normalized_opts
    return result


def _public_socket(address, timeout, source_address=None):
    host, port = address
    endpoints = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for *_, sockaddr in endpoints:
        ip = ipaddress.ip_address(sockaddr[0])
        if not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
            raise ValueError("图片域名解析到了非公网地址")
    last_error = OSError("图片域名没有可用地址")
    for family, socktype, proto, _, sockaddr in endpoints:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
    raise last_error


def public_image(url, timeout, limit, *, schemes=("https",), accept="image/*"):
    """Resolve, vet and connect to the same address; repeat for each redirect. No credentials."""
    deadline = time.monotonic() + timeout
    for _ in range(5):
        parsed = urlsplit(seedream._public_url(url, schemes))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("图片下载超时")
        connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = connection_type(parsed.hostname, parsed.port, timeout=remaining)
        # HTTPConnection retains its original hostname for Host, SNI and certificate verification.
        conn._create_connection = _public_socket
        try:
            path = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
            conn.request("GET", path, headers={"Accept": accept, "User-Agent": seedream.USER_AGENT})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    redirect = response.getheader("Location")
                    if not redirect:
                        raise ValueError("图片重定向缺少地址")
                    url = urljoin(url, redirect)
                    continue
                if response.status != 200:
                    raise RuntimeError(f"图片下载失败 HTTP {response.status}")
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise ValueError("图片超出大小限制")
                return data, response.headers.get_content_type()
        except http.client.HTTPException as exc:
            raise RuntimeError(f"图片下载失败：{exc}") from exc
        finally:
            conn.close()
    raise ValueError("图片重定向次数过多")


def _references(urls, timeout):
    remaining = REFERENCE_LIMIT
    images = []
    for url in urls:
        raw = str(url or "").strip()
        if raw.lower().startswith("data:image/"):
            data, mime = decode_data_url_image(raw, remaining)
        elif not raw.lower().startswith(("http://", "https://")) and Path(raw).expanduser().is_file():
            path = Path(raw).expanduser().resolve()
            size = path.stat().st_size
            if size <= 0 or size > remaining:
                raise ValueError("参考图超出大小限制")
            data = path.read_bytes()
            mime, _ = detect_image_mime(data)
        else:
            data, _ = public_image(raw, timeout, remaining, schemes=("http", "https"))
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                mime = "image/png"
            elif data.startswith(b"\xff\xd8\xff"):
                mime = "image/jpeg"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                mime = "image/webp"
            else:
                raise ValueError("参考图须为 PNG、JPEG 或 WebP")
        remaining -= len(data)
        images.append((data, mime))
    return images


def _multipart(fields, images):
    boundary = "image-" + secrets.token_hex(16)
    chunks = []
    for name, value in fields.items():
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    name = "image" if len(images) == 1 else "image[]"
    for i, (data, mime) in enumerate(images):
        ext = mime.split("/")[1]
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="ref-{i}.{ext}"\r\n'
                      f'Content-Type: {mime}\r\n\r\n'.encode())
        chunks.extend((data, b"\r\n"))
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), "multipart/form-data; boundary=" + boundary


def submit_request(base, key, body, timeout):
    model, prompt, size = body["model"], body["prompt"], body["resolution"]
    images = _references(body["reference_images"], timeout)
    content_type = "application/json"
    if image_protocol(model) == "openai":
        fields = {"model": model, "prompt": prompt, "size": size, "n": body["n"]}
        opts = body.get("provider_options") or {}
        for key_name in ("quality", "background", "output_format", "frame_count", "frame_duration_ms"):
            if key_name in opts and opts[key_name] not in (None, "", "auto"):
                fields[key_name] = opts[key_name]
        path = ("/v1/images/edits" if images else TASKS) + "?async=true"
        if images:
            data, content_type = _multipart(fields, images)
        else:
            data = json.dumps(fields, ensure_ascii=False).encode()
    else:
        path = "/v1beta/models/" + quote(model, safe="") + ":generateContent"
        parts = [{"text": prompt}, *({"inlineData": {"mimeType": mime, "data": base64.b64encode(raw).decode()}}
                                     for raw, mime in images)]
        config = {"responseModalities": ["TEXT", "IMAGE"]}
        image_cfg = gemini_image_config(size, model=model)
        if image_cfg:
            config["imageConfig"] = image_cfg
        data = json.dumps({"contents": [{"role": "user", "parts": parts}], "generationConfig": config}).encode()
    return Request(base.rstrip("/") + path, data=data, headers={
        "Authorization": "Bearer " + key, "Content-Type": content_type, "Accept": "application/json",
        "User-Agent": seedream.USER_AGENT})


def _json_response(req, timeout):
    data, code, retry = seedream._read(req, timeout, RESULT_LIMIT * 2, with_metadata=True)
    result = json.loads(data)
    if not isinstance(result, dict):
        raise RuntimeError("图片接口响应应为 JSON 对象")
    delay = float(retry) if retry and re.fullmatch(r"\d{1,10}(?:\.\d{1,3})?", retry) else 2
    return result, code, delay


def _outputs(result):
    if isinstance(result, dict):
        images = result.get("data")
        if isinstance(images, list) and images:
            return images
        images = []
        candidates = result.get("candidates")
        if not isinstance(candidates, list):
            raise RuntimeError("任务结果缺少图片")
        for candidate in candidates:
            content = candidate.get("content") if isinstance(candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(parts, list):
                continue
            for part in parts:
                item = part.get("inlineData") if isinstance(part, dict) else None
                if (isinstance(item, dict) and isinstance(item.get("data"), str) and item["data"]
                        and isinstance(item.get("mimeType"), str) and item["mimeType"].startswith("image/")):
                    images.append({"b64_json": item["data"], "mime": item["mimeType"]})
        if images:
            return images
    raise RuntimeError("任务结果缺少图片")


def run_task(base, key, body, timeout, retries, progress):
    if image_protocol(body["model"]) == "seedream":
        return seedream.run_task(base, key, body, timeout, retries, progress)
    req = submit_request(base, key, body, timeout)
    deadline = time.monotonic() + timeout
    state, code, delay = _json_response(req, timeout)
    if code == 200 and image_protocol(body["model"]) == "gemini" and not state.get("status"):
        return "", _outputs(state)
    task = state.get("id")
    if code != 202 or not isinstance(task, str) or not re.fullmatch(r"[\w.-]{1,200}", task) or task in (".", ".."):
        raise RuntimeError("提交响应缺少有效的异步任务编号")
    progress("[task] " + task)
    poll = Request(base.rstrip("/") + TASKS + "/" + quote(task, safe=""),
                   headers={"Authorization": "Bearer " + key, "Accept": "application/json",
                            "User-Agent": seedream.USER_AGENT})
    while True:
        if state.get("id", task) != task:
            raise RuntimeError(f"任务 {task} 返回了其他任务的结果")
        status = state.get("status")
        if status == "completed":
            return task, _outputs(state.get("result"))
        if status == "failed":
            problem = state.get("error") or "生成失败"
            detail = problem.get("message") or str(problem) if isinstance(problem, dict) else str(problem)
            raise RuntimeError(f"任务 {task}：{detail}")
        if status not in ("queued", "in_progress"):
            raise RuntimeError(f"任务 {task} 返回未知状态 {status}")
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        state, _, delay = seedream._retry_read(lambda t: _json_response(poll, t), retries, deadline)


def artifact_bytes(base, key, model, task, index, item, timeout, retries):
    url = item.get("url") if isinstance(item, dict) else item
    if image_protocol(model) == "seedream":
        req = seedream.artifact_request(base, key, task, index, url)
        if req.get_header("Authorization"):
            return seedream.download_artifact(req, timeout, retries)
        return public_image(req.full_url, timeout, RESULT_LIMIT)
    if isinstance(url, str) and url:
        return public_image(url, timeout, RESULT_LIMIT)
    data = item.get("b64_json") if isinstance(item, dict) else None
    if not isinstance(data, str) or not data or len(data) > (RESULT_LIMIT + 2) // 3 * 4:
        raise ValueError("图片无有效下载地址或 base64 数据")
    return base64.b64decode(data, validate=True), item.get("mime", "")
