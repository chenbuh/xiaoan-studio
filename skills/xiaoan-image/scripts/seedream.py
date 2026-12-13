"""Seedream asynchronous image task protocol."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

MODELS = ("seedream-5.0-flash", "seedream-5.0-lite", "seedream-5.0-pro", "seedream-5.5")
DEFAULT_MODEL = "seedream-5.5"
TASK_PATH = "/xiaoan-seedream/v1/images/tasks"
USER_AGENT = "xiaoan-studio/1.0"


def _public_url(url, schemes):
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f]", url):
        raise ValueError("请使用公网图片链接")
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme not in schemes or not host or parsed.username is not None
            or parsed.password is not None or host.rstrip(".").lower().endswith((".localhost", ".local", ".internal"))):
        raise ValueError("请使用可公开访问的 HTTP(S) 图片链接")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host.rstrip(".") or re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*", host, re.I):
            raise ValueError("请使用公网图片链接")
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("请使用公网图片链接")
    if parsed.port is not None and parsed.port == 0:
        raise ValueError("图片链接端口无效")
    return url


def task_body(model, prompt, size=None, count=1, reference_images=None, provider_options=None):
    if model not in MODELS:
        raise ValueError("不支持的生图模型：" + str(model))
    if type(count) is not int or not 1 <= count <= 16:
        raise ValueError("生成张数须为 1–16")
    refs = [] if reference_images is None else reference_images
    if not isinstance(refs, list) or len(refs) > 14:
        raise ValueError("最多支持 14 个公网参考图链接")
    refs = [_public_url(url, {"http", "https"}) for url in refs]
    opts = {} if provider_options is None else provider_options
    if not isinstance(opts, dict) or set(opts) - {"layer", "layer_max_count"}:
        raise ValueError("无效的 Seedream provider_options")
    layer = opts.get("layer", False)
    if not isinstance(layer, bool):
        raise ValueError("layer 必须为布尔值")
    lite = model == "seedream-5.0-lite"
    if layer and (lite or count != 1 or len(refs) != 1):
        raise ValueError("拆层需要一个参考图且 n=1，Lite 不支持拆层")
    if "layer_max_count" in opts:
        k = opts["layer_max_count"]
        if not layer or model != "seedream-5.5" or type(k) is not int or not 2 <= k <= 30:
            raise ValueError("仅 Seedream 5.5 拆层支持 layer_max_count，范围为 2–30")
    if not isinstance(prompt, str) or (not prompt.strip() and not layer):
        raise ValueError("普通生成任务需要提示词")
    presets = ("2K", "3K", "4K") if lite else ("1K", "1.5K", "2K")
    resolution = str(size or presets[0]).strip().upper()
    if resolution == "AUTO" and layer and model == "seedream-5.5":
        resolution = "auto"
    elif resolution not in presets:
        dims = re.fullmatch(r"([0-9]{1,6})\s*[X×]\s*([0-9]{1,6})", resolution)
        if not dims or (layer and model == "seedream-5.5"):
            raise ValueError(f"{model} 不支持分辨率 {resolution}")
        w, h = map(int, dims.groups())
        low, high = (3686400, 16777216) if lite else (921600, 4624220)
        if not low <= w * h <= high or w > h * 16 or h > w * 16:
            raise ValueError(f"{model} 像素数须为 {low}–{high}，宽高比须在 1:16–16:1")
        resolution = f"{w}x{h}"
    body = {"model": model, "resolution": resolution, "n": count}
    if prompt.strip():
        body["prompt"] = prompt.strip()
    if refs:
        body["reference_images"] = refs
    if opts:
        body["provider_options"] = dict(opts)
    return body


class _RedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Replaying a POST or redirecting an authenticated artifact request may
        # duplicate a paid task or disclose its token.
        if req.data is not None or req.get_header("Authorization"):
            raise ValueError(f"服务端意外重定向 (HTTP {code})")
        _public_url(newurl, {"https"})
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class TransientError(RuntimeError):
    pass


def _ssl_context():
    ctx = ssl.create_default_context()
    ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    if ignore_eof:
        ctx.options |= ignore_eof
    return ctx


class _ResilientHTTPSConnection(http.client.HTTPSConnection):
    """Retry transient TCP/TLS handshake drops before any HTTP bytes are sent."""

    def connect(self):
        for attempt in range(3):
            try:
                return super().connect()
            except ssl.SSLCertVerificationError:
                raise
            except (ssl.SSLError, ConnectionResetError, BrokenPipeError, TimeoutError, OSError):
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                    self.sock = None
                if attempt >= 2:
                    raise
                time.sleep(0.35 * (attempt + 1))


class _ResilientHTTPSHandler(HTTPSHandler):
    def __init__(self, context=None):
        super().__init__(context=context or _ssl_context())

    def https_open(self, req):
        return self.do_open(_ResilientHTTPSConnection, req, context=self._context)


def _read(req, timeout, limit, *, with_metadata=False):
    if not req.has_header("User-agent"):
        req.add_header("User-Agent", USER_AGENT)
    if not req.has_header("Connection"):
        req.add_header("Connection", "close")
    try:
        with build_opener(_RedirectHandler(), _ResilientHTTPSHandler()).open(req, timeout=timeout) as response:
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("服务器响应超出大小限制")
            if with_metadata:
                return data, response.status, response.headers.get("Retry-After")
            return data, response.headers.get_content_type()
    except HTTPError as exc:
        with exc:
            detail = exc.read(2048).decode("utf-8", "replace")
        if exc.code == 403:
            try:
                problem = json.loads(detail)
            except ValueError:
                problem = None
            if (isinstance(problem, dict) and str(problem.get("error_code")) == "1010"
                    and (problem.get("cloudflare_error") is True or problem.get("error_name") == "browser_signature_banned")):
                ray = problem.get("ray_id") or exc.headers.get("CF-Ray", "")
                suffix = f"（Ray ID {ray}）" if isinstance(ray, str) and re.fullmatch(r"[0-9A-Fa-f]{16,32}(?:-[A-Za-z]{3})?", ray) else ""
                raise RuntimeError(f"Cloudflare 1010：站点已拒绝此客户端，请联系站点管理员{suffix}") from exc
        error = TransientError if exc.code in (408, 429) or exc.code >= 500 else RuntimeError
        raise error(f"HTTP {exc.code}: {detail}") from exc
    except (URLError, http.client.HTTPException, OSError) as exc:
        raise TransientError(str(exc)) from exc


def request_json(url, key, payload, timeout):
    headers = {"Accept": "application/json", "Authorization": "Bearer " + key, "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers)
    content, _ = _read(req, timeout, 4 * 1024 * 1024)
    return json.loads(content)


def _retry_read(fn, retries, deadline):
    for attempt in range(retries + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("请求超时")
        try:
            return fn(remaining)
        except TransientError:
            if attempt >= retries:
                raise
            time.sleep(min(2 ** attempt, 5, remaining))


def run_task(base, key, payload, timeout, retries, progress_callback):
    endpoint = base.rstrip("/") + TASK_PATH
    deadline = time.monotonic() + timeout
    # Never retry creation. A transport failure may follow a successful enqueue.
    result = request_json(endpoint, key, payload, timeout)
    task_id = result.get("task_id") or result.get("id") if isinstance(result, dict) else None
    if not isinstance(task_id, str) or not task_id or task_id in {".", ".."}:
        raise RuntimeError("Seedream 创建任务响应缺少有效 task_id")
    progress_callback(f"[task] {task_id}")
    encoded = quote(task_id, safe="")
    try:
        while True:
            status = str(result.get("status") or "").lower()
            if status == "completed":
                for field in ("images", "data", "urls"):
                    items = result.get(field)
                    if isinstance(items, list) and items:
                        return task_id, items
                raise RuntimeError("已完成任务缺少结果图片")
            if status == "failed":
                err = result.get("error") or result.get("message") or status
                raise RuntimeError(err.get("message") or str(err) if isinstance(err, dict) else str(err))
            if status not in ("", "queued", "in_progress"):
                raise RuntimeError(f"未知的任务状态 {status}")
            result = _retry_read(lambda t: request_json(endpoint + "/" + encoded, key, None, t), retries, deadline)
            if not isinstance(result, dict) or not result.get("status"):
                raise RuntimeError("查询响应缺少任务状态")
            if result["status"] in ("queued", "in_progress"):
                time.sleep(min(2, max(0, deadline - time.monotonic())))
    except (ValueError, RuntimeError, OSError) as exc:
        raise RuntimeError(f"Seedream 任务 {task_id}: {exc}") from exc


def artifact_request(base, key, task_id, index, url):
    if not isinstance(url, str) or not url:
        raise ValueError(f"第 {index + 1} 项缺少图片链接")
    if url.startswith("/"):
        parsed = urlsplit(url)
        prefix = "/v1/tasks/" + quote(task_id, safe="") + "/artifacts/"
        if (not parsed.path.startswith(prefix) or parsed.path[len(prefix):] != f"image-{index}/content"
                or parsed.netloc or parsed.fragment or re.search(r"[\s\\\x00-\x1f]", url)):
            raise ValueError("无效的 Seedream 下载路径")
        origin = urlsplit(base)
        return Request(f"{origin.scheme}://{origin.netloc}" + url, headers={"Authorization": "Bearer " + key, "User-Agent": USER_AGENT})
    return Request(_public_url(url, {"https"}), headers={"User-Agent": USER_AGENT})


def download_artifact(request, timeout, retries):
    return _retry_read(lambda t: _read(request, t, 64 * 1024 * 1024), retries, time.monotonic() + timeout)

