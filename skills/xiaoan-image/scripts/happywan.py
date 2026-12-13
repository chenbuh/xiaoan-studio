"""HappyWan request validation and authenticated video task transport."""
import base64
import re
import time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from image_relay import public_image
from seedream import USER_AGENT, _public_url, request_json, TransientError

RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
PARAMS = ("task_mode", "first_frame", "last_frame", "reference_images", "reference_videos",
          "reference_audios", "generate_audio", "watermark", "seed")


def media(value, kind):
    if isinstance(value, str) and kind == "image" and value.startswith("data:image/"):
        header, sep, encoded = value.partition(",")
        if (not sep or not re.fullmatch(r"data:image/(?:png|jpe?g|webp|gif);base64", header, re.I)
                or not encoded or len(encoded) > 40_000_000):
            raise ValueError("参考图片须为有效的图片数据地址，且不超过 30 MB")
        raw = base64.b64decode(encoded, validate=True)
        if not raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")) and not (
                raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
            raise ValueError("无效的参考图片内容")
        return value
    return _public_url(value, {"https", "http"})


def body(payload):
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20_000:
        raise ValueError("HappyWan 需要 1 至 20,000 字符的提示词")
    seconds = payload.get("seconds", 5)
    resolution = payload.get("resolution") or "720p"
    if type(seconds) is not int or not 4 <= seconds <= 45:
        raise ValueError("HappyWan 视频时长须为 4 至 45 的整数秒")
    if resolution not in ("480p", "720p", "1080p"):
        raise ValueError("HappyWan 支持 480p、720p、1080p")
    result = {"model": "happywan", "prompt": prompt.strip(), "duration": seconds, "resolution": resolution}
    mode = payload.get("task_mode") or "generate"
    if mode not in ("generate", "reference", "edit", "extend"):
        raise ValueError("未知的 HappyWan 任务模式")
    result["omni_reference_task_type"] = "auto" if mode == "generate" else mode
    for kind, max_count in (("image", 50), ("video", 10), ("audio", 10)):
        field = f"reference_{kind}s"
        values = payload.get(field, [])
        if not isinstance(values, list) or len(values) > max_count:
            raise ValueError(f"HappyWan 的 {field} 须为最多 {max_count} 项的数组")
        if values:
            result[field] = [media(value, kind) for value in values]
    for field in ("first_frame", "last_frame"):
        if payload.get(field):
            result[field] = media(payload[field], "image")
    videos = bool(result.get("reference_videos"))
    has_refs = videos or bool(result.get("reference_images"))
    ratio = payload.get("aspect_ratio") or ("adaptive" if videos else "16:9")
    if ratio not in RATIOS and not (ratio == "adaptive" and videos):
        raise ValueError("请选择固定画幅，或提供参考视频后使用 adaptive")
    result["ratio"] = ratio
    if mode in ("edit", "extend") and not videos:
        raise ValueError("HappyWan 视频编辑、延长需要参考视频")
    if mode == "reference" and not has_refs:
        raise ValueError("HappyWan 参考模式需要参考图或视频")
    if result.get("reference_audios") and not has_refs:
        raise ValueError("参考音频须搭配参考图或参考视频")
    if "last_frame" in result and "first_frame" not in result:
        raise ValueError("提供尾帧时必须提供首帧")
    if "first_frame" in result and (has_refs or result.get("reference_audios") or mode != "generate"):
        raise ValueError("首尾帧需独立使用，并选择普通生成和固定画幅")
    for option in ("generate_audio", "watermark"):
        if payload.get(option) is not None:
            if type(payload[option]) is not bool:
                raise ValueError(f"{option} 必须是布尔值")
            result[option] = payload[option]
    if payload.get("seed") is not None:
        if type(payload["seed"]) is not int:
            raise ValueError("seed 必须是整数")
        result["seed"] = payload["seed"]
    return result


def studio_inputs(payload, gallery):
    """Resolve gallery IDs to public video URLs or validated image data."""
    data = {key: payload[key] for key in ("prompt", "resolution", "aspect_ratio", "seconds", *PARAMS) if key in payload}

    def asset(id_, kind):
        item = gallery.get_asset(id_)
        if not item or item.get("media_type") != kind:
            raise ValueError("找不到参考素材")
        if kind == "image" and item["path"].is_file():
            path = item["path"]
            if path.stat().st_size > 30_000_000:
                raise ValueError("参考图片超过 30 MB")
            mime = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".gif": "gif"}.get(path.suffix.lower())
            if mime:
                return f"data:image/{mime};base64," + base64.b64encode(path.read_bytes()).decode()
        url = item.get("remote_url")
        if not url or (kind == "video" and re.search(r"/v1/videos/[^/]+/content$", urlsplit(url).path)):
            raise ValueError("该素材需要提供可匿名下载的公网地址")
        return url

    for kind, id_key, limit in (("image", "reference_asset_ids", 50), ("video", "reference_video_asset_ids", 10)):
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
    validated = body(data)
    return {**{k: v for k, v in data.items() if k in PARAMS and v is not None},
            "task_mode": data.get("task_mode") or "generate", "seconds": validated["duration"],
            "resolution": validated["resolution"], "aspect_ratio": validated["ratio"]}


def task_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,119}", value):
        raise ValueError("HappyWan 返回的任务 ID 无效")
    return value


def run(base, key, payload, resume_id, timeout, interval, notify):
    endpoint = base.rstrip("/") + "/v1/videos"
    deadline = time.monotonic() + timeout
    if resume_id:
        remote = task_id(resume_id)
        notify("resumed", remote)
        state = request_json(f"{endpoint}/{remote}", key, None, min(35, timeout))
    else:
        state = request_json(endpoint, key, payload, min(120, timeout))
        remote = task_id(state.get("id") if isinstance(state, dict) else None)
        notify("submitted", remote)
    delay = max(5, min(10, interval))
    while True:
        if isinstance(state, dict) and "id" in state and state["id"] != remote:
            raise RuntimeError(f"HappyWan {remote}: 查询响应的任务编号不匹配")
        status = state.get("status") if isinstance(state, dict) else None
        if status in ("queued", "in_progress", "completed", "failed"):
            notify(status, remote)
        if status == "completed":
            return remote, state
        if status == "failed":
            error = state.get("error") or "生成失败"
            raise RuntimeError(f"HappyWan {remote}: {error.get('message', error) if isinstance(error, dict) else error}")
        if status not in ("queued", "in_progress"):
            raise RuntimeError(f"HappyWan {remote}: 未知状态 {status}")
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"HappyWan {remote}: 查询超时")
        try:
            state = request_json(f"{endpoint}/{remote}", key, None, min(35, remaining))
        except TransientError:
            continue


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download(base, key, remote, url, timeout, limit):
    path = "/v1/videos/" + task_id(remote) + "/content"
    expected = base.rstrip("/") + path
    if not isinstance(url, str) or not url or re.search(r"[\s\\\x00-\x1f#]", url):
        raise ValueError("HappyWan 成片地址无效")
    value = urlsplit(url)
    if value.path == path and not value.scheme and not value.netloc:
        actual = base.rstrip("/") + url
    elif value._replace(query="").geturl() == expected:
        actual = url
    elif url.startswith("https://") and value.netloc != urlsplit(base).netloc:
        data, _ = public_image(url, timeout, limit, accept="video/*")
        return checked_mp4(data, limit), "video/mp4", url
    else:
        raise ValueError("HappyWan 成片地址与当前任务不符")
    req = Request(actual, headers={"Authorization": "Bearer " + key, "User-Agent": USER_AGENT})
    try:
        with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            data = response.read(limit + 1)
    except HTTPError as exc:
        with exc:
            redirect = exc.headers.get("Location")
            if exc.code not in (301, 302, 303, 307, 308) or not redirect:
                raise RuntimeError(f"HappyWan 下载失败 HTTP {exc.code}") from exc
        data, _ = public_image(urljoin(actual, redirect), timeout, limit, accept="video/*")
    return checked_mp4(data, limit), "video/mp4", actual


def checked_mp4(data, limit):
    if len(data) > limit or len(data) < 12 or data[4:8] != b"ftyp":
        raise ValueError("成片不是有效 MP4 或超出大小限制")
    return data
