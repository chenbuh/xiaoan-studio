"""XiaoAn TTS & omni-dubbing helper module (seed-tts-3.0 / seed-audio-1.5).

Implements the XiaoAn Audio API contract (https://docs.22codex.xyz/xiaoan-tts):
- Create:   POST {BASE_URL}/v1/audio/generations
- Poll:     GET  {BASE_URL}/v1/audio/tasks/{task_id}
- Download: External signed URLs (http/https) are fetched as-is WITHOUT Authorization;
            relative paths (/v1/audio/tasks/{task_id}/content) are fetched WITH Bearer key.

Security & precision invariants:
- `voice_id` is strictly a string everywhere (19-digit IDs lose precision as JS numbers).
- For `seed-tts-3.0`, forbidden fields (`scenario`, `callback_url`, `image_urls`,
  `audio_urls`, `video_urls`) are strictly omitted (no null / empty array).
- API keys are never persisted in job records or logged.
- Zero MD5 / SHA-1 usage.
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

try:
    from seedream import _public_url
except ImportError:  # pragma: no cover - fallback when imported standalone
    import ipaddress

    def _public_url(url: str, schemes: set[str]) -> str:
        if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f]", url):
            raise ValueError("请使用公网媒体链接")
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme not in schemes
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or host.rstrip(".").lower().endswith((".localhost", ".local", ".internal"))
        ):
            raise ValueError("请使用可公开访问的 HTTP(S) 媒体链接")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host.rstrip(".") or re.fullmatch(
                r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*", host, re.I
            ):
                raise ValueError("请使用公网媒体链接")
        else:
            if not address.is_global or address.is_multicast:
                raise ValueError("请使用公网媒体链接")
        return url


TTS_MODEL_30 = "seed-tts-3.0"
AUDIO_MODEL_15 = "seed-audio-1.5"
MODELS: tuple[str, ...] = (TTS_MODEL_30, AUDIO_MODEL_15)
SCENARIOS: tuple[str, ...] = ("text-reading", "omni-dubbing")

FORBIDDEN_TTS_30_FIELDS: frozenset[str] = frozenset(
    {"scenario", "callback_url", "image_urls", "audio_urls", "video_urls"}
)

MAX_PROMPT_TTS_30 = 10_000
MAX_PROMPT_AUDIO_15_READING = 300
MAX_PROMPT_AUDIO_15_DUBBING = 10_000
MAX_IMAGE_URLS = 1
MAX_AUDIO_URLS = 6
MAX_VIDEO_URLS = 1

DEFAULT_POLL_INTERVAL = 3.0
DEFAULT_POLL_TIMEOUT = 300.0
MAX_AUDIO_BYTES = 100 * 1024 * 1024  # 100 MiB safety cap

# All 50 official seed-tts-3.0 voices (name, voice_id string).
# Duplicate names are preserved and disambiguated by voice_id.
TTS_30_VOICES: tuple[tuple[str, str], ...] = (
    ("动漫海绵", "6954271730848240136"),
    ("天津小哥", "7023305056589976095"),
    ("黛玉", "7203252693555483196"),
    ("台湾男生", "7200262470802346557"),
    ("懒小羊", "7236944067072889405"),
    ("猴哥", "7236944659547689531"),
    ("活泼女声", "7366933865698431515"),
    ("开朗学长", "7382879228393427493"),
    ("紫薇", "7281175385486660155"),
    ("华妃", "7360900412167164470"),
    ("妩媚女声", "7459778019725414962"),
    ("活泼女孩", "7462472428438950452"),
    ("生动解说", "7592679314714268186"),
    ("精品有声书", "7592679474223649318"),
    ("桃花庵主", "7595496872207192627"),
    ("猪猪侠", "7595864865109971499"),
    ("灵动女声", "7595874585833116170"),
    ("苏感低音", "7595864590013960747"),
    ("乌萨七", "7595864815097090566"),
    ("唐僧", "7595864466315547142"),
    ("厚实男声", "7595864918235025961"),
    ("阳光美眉", "7595864529204941348"),
    ("和蔼奶奶", "7595874438051009050"),
    ("派星星", "7595861679376699931"),
    ("佩奇猪", "7595861557599277618"),
    ("萌娃百科", "7595860804197421594"),
    ("磁性男主播", "7595862660667675178"),
    ("清醒语录", "7595863083214443014"),
    ("甜美软妹", "7595864041617101353"),
    ("小八酱", "7595864734746808895"),
    ("如来", "7595860952910664219"),
    ("天津小哥", "7595861929160086062"),
    ("沉稳解说Pro", "7595864320450236969"),
    ("文静学姐", "7595864392411910710"),
    ("做作夹子音", "7595860655865860658"),
    ("暖心学姐", "7595863981525307945"),
    ("雄厚配音", "7595863434084749830"),
    ("猴哥", "7595861617552658970"),
    ("端庄女声", "7595863846460330550"),
    ("开朗学长", "7595864247540650539"),
    ("熊爸爸讲故事", "7595862889072693802"),
    ("皇上", "7595861870636962350"),
    ("奶萌男宝", "7595863496596656659"),
    ("调皮公主", "7595864107316679222"),
    ("温柔女声", "7595874500562915867"),
    ("流畅女声", "7595863207604916772"),
    ("活泼女孩", "7595874379712434715"),
    ("春日部姐姐", "7595860875005661747"),
    ("台湾腔甜妹", "7595862579407229467"),
    ("知性熟女", "7595863924013011498"),
)

# 6 common seed-audio-1.5 voices.
AUDIO_15_VOICES: tuple[tuple[str, str], ...] = (
    ("动漫海绵", "6954271730848240136"),
    ("天津小哥", "7023305056589976095"),
    ("黛玉", "7203252693555483196"),
    ("台湾男生", "7200262470802346557"),
    ("开朗学长", "7382879228393427493"),
    ("生动解说", "7592679314714268186"),
)

VOICE_NAME_BY_ID: dict[str, str] = {vid: name for name, vid in TTS_30_VOICES}
_JOB_ID_RE = re.compile(r"^tts-[0-9a-f]{16,32}$")
_AUDIO_FILENAME_RE = re.compile(r"^tts-[0-9a-f]{16,32}\.(?:mp3|wav|ogg|m4a)$")


def is_tts_model(model: str) -> bool:
    return (model or "").strip().lower() in MODELS


def count_code_points(text: str) -> int:
    """Count exact Unicode code points (supplementary plane emoji = 1)."""
    return len(text or "")


def estimate_tts_30_units(prompt: str) -> int:
    """Estimate seed-tts-3.0 billing units: ceil(code_points / 1000)."""
    chars = count_code_points(prompt)
    return max(0, math.ceil(chars / 1000)) if chars > 0 else 0


def public_catalog() -> dict[str, Any]:
    counts = Counter(name for name, _ in TTS_30_VOICES)

    def _pack(entries: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for name, vid in entries:
            out.append(
                {
                    "name": name,
                    "voice_id": str(vid),
                    "duplicate": counts[name] > 1,
                }
            )
        return out

    return {
        "models": [
            {
                "id": TTS_MODEL_30,
                "label": "seed-tts-3.0",
                "description": "高质量文本朗读，支持 50 款音色，按千字符阶梯计费。",
                "max_prompt_chars": MAX_PROMPT_TTS_30,
                "requires_voice_id": True,
                "supports_scenarios": False,
                "supports_media": False,
                "billing": "per_1000_chars",
            },
            {
                "id": AUDIO_MODEL_15,
                "label": "seed-audio-1.5",
                "description": "支持短文本朗读与全能音视频配音（图/音/视频参考），按输出秒数计费。",
                "max_prompt_chars": MAX_PROMPT_AUDIO_15_DUBBING,
                "max_prompt_chars_reading": MAX_PROMPT_AUDIO_15_READING,
                "requires_voice_id": False,
                "supports_scenarios": True,
                "scenarios": [
                    {
                        "id": "text-reading",
                        "label": "文本朗读",
                        "max_prompt_chars": MAX_PROMPT_AUDIO_15_READING,
                        "requires_voice_id": True,
                        "supports_media": False,
                    },
                    {
                        "id": "omni-dubbing",
                        "label": "全能配音",
                        "max_prompt_chars": MAX_PROMPT_AUDIO_15_DUBBING,
                        "requires_voice_id": False,
                        "supports_media": True,
                        "max_image_urls": MAX_IMAGE_URLS,
                        "max_audio_urls": MAX_AUDIO_URLS,
                        "max_video_urls": MAX_VIDEO_URLS,
                    },
                ],
                "billing": "per_second",
            },
        ],
        "tts_30_voices": _pack(TTS_30_VOICES),
        "audio_15_voices": _pack(AUDIO_15_VOICES),
    }


def _clean_voice_id(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        raise ValueError("voice_id 必须是字符串，避免大整数精度丢失")
    text = str(raw).strip()
    if not text:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", text):
        raise ValueError("voice_id 格式无效")
    return text


def _normalize_media_urls(raw: Any, label: str, max_count: int) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        items = [line.strip() for line in raw.splitlines() if line.strip()]
    elif isinstance(raw, list):
        items = [str(item).strip() for item in raw if str(item or "").strip()]
    else:
        raise ValueError(f"{label} 必须是公网 URL 列表")
    if len(items) > max_count:
        raise ValueError(f"{label} 最多支持 {max_count} 个链接")
    cleaned: list[str] = []
    for url in items:
        try:
            cleaned.append(_public_url(url, {"http", "https"}))
        except ValueError as exc:
            raise ValueError(f"{label} 必须为可公开访问的 HTTP(S) 链接") from exc
    return cleaned


def build_payload(
    *,
    model: str,
    prompt: str,
    voice_id: Any = "",
    scenario: str = "",
    image_urls: Any = None,
    audio_urls: Any = None,
    video_urls: Any = None,
) -> dict[str, Any]:
    """Validate inputs and construct a strict XiaoAn Audio API request payload."""
    model_id = (model or "").strip()
    if model_id not in MODELS:
        raise ValueError(f"不支持的语音模型：{model_id or '空'}，仅支持 {', '.join(MODELS)}")

    text = prompt if isinstance(prompt, str) else ""
    if not text.strip():
        raise ValueError("请输入需要合成或配音的文本内容")
    char_count = count_code_points(text)
    vid = _clean_voice_id(voice_id)

    if model_id == TTS_MODEL_30:
        if not vid:
            raise ValueError("seed-tts-3.0 必须选择或填写 voice_id")
        if char_count > MAX_PROMPT_TTS_30:
            raise ValueError(f"seed-tts-3.0 文本不能超过 {MAX_PROMPT_TTS_30} 个字符（当前 {char_count}）")
        # Strictly omit scenario, callback_url, image_urls, audio_urls, video_urls
        payload: dict[str, Any] = {
            "model": TTS_MODEL_30,
            "voice_id": vid,
            "prompt": text,
        }
        return payload

    # seed-audio-1.5
    sc = (scenario or "").strip()
    if sc not in SCENARIOS:
        raise ValueError("seed-audio-1.5 必须指定 scenario（text-reading 或 omni-dubbing）")

    if sc == "text-reading":
        if not vid:
            raise ValueError("seed-audio-1.5 的 text-reading 模式必须选择或填写 voice_id")
        if char_count > MAX_PROMPT_AUDIO_15_READING:
            raise ValueError(
                f"seed-audio-1.5 的 text-reading 模式文本不能超过 {MAX_PROMPT_AUDIO_15_READING} 个字符（当前 {char_count}）"
            )
        return {
            "model": AUDIO_MODEL_15,
            "scenario": "text-reading",
            "voice_id": vid,
            "prompt": text,
        }

    # omni-dubbing
    if char_count > MAX_PROMPT_AUDIO_15_DUBBING:
        raise ValueError(
            f"seed-audio-1.5 的 omni-dubbing 模式文本不能超过 {MAX_PROMPT_AUDIO_15_DUBBING} 个字符（当前 {char_count}）"
        )
    imgs = _normalize_media_urls(image_urls, "参考图片 image_urls", MAX_IMAGE_URLS)
    auds = _normalize_media_urls(audio_urls, "参考音频 audio_urls", MAX_AUDIO_URLS)
    vids = _normalize_media_urls(video_urls, "参考视频 video_urls", MAX_VIDEO_URLS)

    payload = {
        "model": AUDIO_MODEL_15,
        "scenario": "omni-dubbing",
        "prompt": text,
    }
    if vid:
        payload["voice_id"] = vid
    if imgs:
        payload["image_urls"] = imgs
    if auds:
        payload["audio_urls"] = auds
    if vids:
        payload["video_urls"] = vids
    return payload


def _normalize_base_url(base_url: str) -> str:
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        raise ValueError("未配置接口 Base URL")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("接口 Base URL 格式无效")
    # Strip trailing /v1 if the user configured it, so we never produce /v1/v1/audio/...
    if raw.endswith("/v1"):
        raw = raw[:-3].rstrip("/")
    return raw


def _read_http_error(exc: HTTPError) -> str:
    try:
        raw = exc.read(4096).decode("utf-8", errors="replace").strip()
    except Exception:
        raw = ""
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                err = data.get("error")
                if isinstance(err, dict) and err.get("message"):
                    return str(err["message"])
                if isinstance(err, str) and err:
                    return err
                if data.get("message"):
                    return str(data["message"])
        except ValueError:
            pass
        return f"HTTP {exc.code}: {raw[:240]}"
    return f"HTTP {exc.code}: {exc.reason}"


def submit_task(base_url: str, api_key: str, payload: dict[str, Any], *, timeout: int = 60) -> str:
    """POST /v1/audio/generations and return the task_id."""
    if not api_key:
        raise ValueError("未配置 API Key")
    url = f"{_normalize_base_url(base_url)}/v1/audio/generations"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
    except HTTPError as exc:
        raise RuntimeError(f"语音任务提交失败：{_read_http_error(exc)}") from exc
    except URLError as exc:
        raise RuntimeError(f"语音接口网络异常：{exc.reason}") from exc

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"语音接口返回了非 JSON 内容：{raw[:180]}") from exc

    task_id = ""
    if isinstance(data, dict):
        items = data.get("data")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            task_id = str(items[0].get("task_id") or "").strip()
        elif isinstance(items, dict):
            task_id = str(items.get("task_id") or "").strip()
        if not task_id and data.get("task_id"):
            task_id = str(data.get("task_id") or "").strip()
    if not task_id:
        raise RuntimeError("语音接口未返回有效的 task_id")
    return task_id


def poll_task(base_url: str, api_key: str, task_id: str, *, timeout: int = 30) -> dict[str, Any]:
    """GET /v1/audio/tasks/{task_id} and return normalized status dict."""
    if not api_key:
        raise ValueError("未配置 API Key")
    tid = (task_id or "").strip()
    if not tid or re.search(r"[\s/\\]", tid):
        raise ValueError("task_id 无效")
    url = f"{_normalize_base_url(base_url)}/v1/audio/tasks/{tid}"
    req = Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
    except HTTPError as exc:
        raise RuntimeError(f"语音任务查询失败：{_read_http_error(exc)}") from exc
    except URLError as exc:
        raise RuntimeError(f"语音查询网络异常：{exc.reason}") from exc

    try:
        envelope = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError("语音查询接口返回了非 JSON 内容") from exc

    body = envelope.get("data") if isinstance(envelope, dict) and isinstance(envelope.get("data"), dict) else envelope
    if not isinstance(body, dict):
        raise RuntimeError("语音查询响应格式无效")

    status = str(body.get("status") or "pending").strip().lower()
    result = body.get("result") if isinstance(body.get("result"), dict) else {}
    audios = result.get("audios") if isinstance(result.get("audios"), list) else []
    audio_entry = audios[0] if audios and isinstance(audios[0], dict) else {}
    audio_url = str(audio_entry.get("url") or "").strip()
    duration = audio_entry.get("duration")
    try:
        duration_val = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_val = None

    err_obj = body.get("error")
    err_msg = ""
    if isinstance(err_obj, dict):
        err_msg = str(err_obj.get("message") or err_obj.get("code") or "").strip()
    elif isinstance(err_obj, str):
        err_msg = err_obj.strip()

    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return {
        "status": status,
        "audio_url": audio_url,
        "duration": duration_val,
        "usage": usage,
        "error": err_msg,
    }


def _guess_audio_ext(content_type: str, audio_url: str) -> str:
    ct = (content_type or "").lower()
    if "wav" in ct:
        return ".wav"
    if "ogg" in ct:
        return ".ogg"
    if "m4a" in ct or "mp4" in ct or "aac" in ct:
        return ".m4a"
    path_lower = urlsplit(audio_url).path.lower()
    for ext in (".wav", ".ogg", ".m4a", ".mp3"):
        if path_lower.endswith(ext):
            return ext
    return ".mp3"


def download_audio(
    base_url: str,
    api_key: str,
    audio_url: str,
    task_id: str = "",
    *,
    timeout: int = 120,
) -> tuple[bytes, str, str]:
    """Download generated audio bytes safely.

    CRITICAL:
    - External signed URLs (http:// or https://, e.g. Cloudflare R2) are downloaded
      as-is preserving query string/encoding and WITHOUT the Authorization header.
    - Relative paths (/v1/audio/tasks/{task_id}/content) are downloaded from
      {BASE_URL}{path} WITH Authorization: Bearer {API_KEY}.
    """
    raw_url = (audio_url or "").strip()
    if not raw_url and task_id:
        raw_url = f"/v1/audio/tasks/{task_id}/content"
    if not raw_url:
        raise ValueError("任务已完成，但未返回音频下载地址")

    if raw_url.startswith(("https://", "http://")):
        # Signed external URL (e.g. R2) — DO NOT attach Authorization header!
        target_url = raw_url
        headers: dict[str, str] = {"Accept": "audio/*,*/*;q=0.8"}
    elif raw_url.startswith("/"):
        if not api_key:
            raise ValueError("相对音频路径需要 API Key")
        target_url = f"{_normalize_base_url(base_url)}{raw_url}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "audio/*,*/*;q=0.8",
        }
    else:
        raise ValueError("不支持的音频下载地址格式")

    req = Request(target_url, method="GET", headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            content_type = resp.headers.get("Content-Type", "audio/mpeg")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_AUDIO_BYTES:
                    raise RuntimeError("音频文件超过大小限制（100 MiB）")
                chunks.append(chunk)
    except HTTPError as exc:
        raise RuntimeError(f"音频下载失败：{_read_http_error(exc)}") from exc
    except URLError as exc:
        raise RuntimeError(f"音频下载网络异常：{exc.reason}") from exc

    data = b"".join(chunks)
    if not data:
        raise RuntimeError("下载到的音频内容为空")
    if content_type.lower().startswith("text/html"):
        raise RuntimeError("音频下载地址返回了 HTML 页面而非音频文件")
    ext = _guess_audio_ext(content_type, raw_url)
    mime = content_type.split(";", 1)[0].strip() or "audio/mpeg"
    return data, ext, mime


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AudioJobStore:
    """Thread-safe, per-workspace audio job and file store."""

    def __init__(self, audio_dir: Path, *, poll_interval: float = DEFAULT_POLL_INTERVAL) -> None:
        self.audio_dir = Path(audio_dir)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.audio_dir / "jobs.json"
        self.poll_interval = max(0.05, float(poll_interval))
        self._lock = threading.RLock()
        self._items: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.index_path.is_file():
                self._items = []
                return
            try:
                raw = json.loads(self.index_path.read_text(encoding="utf-8"))
                self._items = [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
            except (OSError, ValueError):
                self._items = []

    def _save(self) -> None:
        with self._lock:
            tmp = self.index_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._items, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.index_path)

    def _public_item(self, item: dict[str, Any], retention_days: int | None = None) -> dict[str, Any]:
        out = {
            "id": str(item.get("id") or ""),
            "task_id": str(item.get("task_id") or ""),
            "model": str(item.get("model") or ""),
            "scenario": str(item.get("scenario") or ""),
            "voice_id": str(item.get("voice_id") or ""),
            "voice_name": str(item.get("voice_name") or ""),
            "prompt": str(item.get("prompt") or ""),
            "char_count": int(item.get("char_count") or 0),
            "estimated_units": item.get("estimated_units"),
            "status": str(item.get("status") or "pending"),
            "error": str(item.get("error") or ""),
            "duration": item.get("duration"),
            "usage": item.get("usage") if isinstance(item.get("usage"), dict) else {},
            "mime": str(item.get("mime") or "audio/mpeg"),
            "file_size": int(item.get("file_size") or 0),
            "created_at": str(item.get("created_at") or ""),
            "updated_at": str(item.get("updated_at") or ""),
            "audio_url": f"/api/tts/audio?id={item['id']}" if item.get("filename") else "",
            "download_url": f"/api/tts/audio?id={item['id']}&download=1" if item.get("filename") else "",
        }
        if retention_days is not None and retention_days > 0 and out["created_at"]:
            try:
                dt = datetime.fromisoformat(out["created_at"].replace("Z", "+00:00"))
                expires = dt.timestamp() + retention_days * 86400
                out["expires_at"] = datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
            except ValueError:
                pass
        return out

    def list_jobs(self, *, retention_days: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public_item(item, retention_days=retention_days) for item in self._items]

    def resolve_audio_file(self, job_id: str) -> Path:
        jid = (job_id or "").strip()
        if not _JOB_ID_RE.fullmatch(jid):
            raise ValueError("invalid audio id")
        with self._lock:
            item = next((x for x in self._items if x.get("id") == jid), None)
            if not item or not item.get("filename"):
                raise ValueError("audio not found")
            fname = str(item["filename"])
        if not _AUDIO_FILENAME_RE.fullmatch(fname):
            raise ValueError("invalid audio filename")
        target = (self.audio_dir / fname).resolve()
        if self.audio_dir.resolve() not in target.parents or not target.is_file():
            raise ValueError("audio file missing")
        return target

    def delete_job(self, job_id: str) -> bool:
        jid = (job_id or "").strip()
        if not _JOB_ID_RE.fullmatch(jid):
            raise ValueError("invalid audio id")
        with self._lock:
            idx = next((i for i, x in enumerate(self._items) if x.get("id") == jid), None)
            if idx is None:
                return False
            item = self._items.pop(idx)
            fname = str(item.get("filename") or "")
            self._save()
        if fname and _AUDIO_FILENAME_RE.fullmatch(fname):
            target = (self.audio_dir / fname).resolve()
            if self.audio_dir.resolve() in target.parents:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
        return True

    def start_job(
        self,
        *,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        retention_days: int | None = None,
    ) -> dict[str, Any]:
        """Submit task to upstream synchronously, then poll & download in background."""
        task_id = submit_task(base_url, api_key, payload)
        job_id = f"tts-{secrets.token_hex(10)}"
        vid = str(payload.get("voice_id") or "")
        model = str(payload["model"])
        prompt = str(payload["prompt"])
        now = _now_iso()
        record: dict[str, Any] = {
            "id": job_id,
            "task_id": task_id,
            "model": model,
            "scenario": str(payload.get("scenario") or ""),
            "voice_id": vid,
            "voice_name": VOICE_NAME_BY_ID.get(vid, ""),
            "prompt": prompt,
            "char_count": count_code_points(prompt),
            "estimated_units": estimate_tts_30_units(prompt) if model == TTS_MODEL_30 else None,
            "status": "pending",
            "error": "",
            "duration": None,
            "usage": {},
            "filename": "",
            "mime": "audio/mpeg",
            "file_size": 0,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._items.insert(0, record)
            self._save()
            snapshot = self._public_item(record, retention_days=retention_days)

        t = threading.Thread(
            target=self._poll_and_save,
            args=(job_id, base_url, api_key, task_id),
            daemon=True,
        )
        t.start()
        return snapshot

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            for item in self._items:
                if item.get("id") == job_id:
                    item.update(fields)
                    item["updated_at"] = _now_iso()
                    self._save()
                    return

    def _poll_and_save(self, job_id: str, base_url: str, api_key: str, task_id: str) -> None:
        deadline = time.monotonic() + DEFAULT_POLL_TIMEOUT
        while time.monotonic() < deadline:
            time.sleep(self.poll_interval)
            try:
                res = poll_task(base_url, api_key, task_id)
            except Exception as exc:
                self._update(job_id, status="failed", error=str(exc))
                return
            status = res["status"]
            if status in {"pending", "processing", "submitted", "running", "queued"}:
                self._update(job_id, status="processing" if status == "processing" else "pending")
                continue
            if status == "failed":
                self._update(job_id, status="failed", error=res["error"] or "语音合成失败")
                return
            if status in {"completed", "succeeded", "success"}:
                try:
                    data, ext, mime = download_audio(base_url, api_key, res["audio_url"], task_id)
                    fname = f"{job_id}{ext}"
                    target = self.audio_dir / fname
                    target.write_bytes(data)
                except Exception as exc:
                    self._update(job_id, status="failed", error=str(exc))
                    return
                self._update(
                    job_id,
                    status="completed",
                    filename=fname,
                    mime=mime,
                    file_size=len(data),
                    duration=res["duration"],
                    usage=res["usage"],
                    error="",
                )
                return
            self._update(job_id, status="failed", error=f"未知任务状态：{status}")
            return
        self._update(job_id, status="failed", error="语音合成超时，请稍后重试")
