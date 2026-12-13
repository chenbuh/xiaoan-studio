"""Unified task-center primitives for XiaoAn Studio (二开路线图 阶段 1).

This module is the single source of truth for everything that has to be consistent
between the server, the CLI scripts and the browser UI:

* the six canonical job lifecycle states and their legacy aliases
* retry-safe error classification (what is worth retrying, and what never is)
* a bounded exponential backoff policy
* per-model / per-connection / global concurrency gating
* in-flight subprocess registration and cancellation
* best-effort upstream task cancellation for ``/v1/videos`` tasks

It deliberately depends on nothing but the standard library and never imports
``prompt_studio`` so the CLI entry points can share it without a circular import.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

# --------------------------------------------------------------------------------------
# Lifecycle states
# --------------------------------------------------------------------------------------

QUEUED = "queued"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
INTERRUPTED = "interrupted"
CANCELLED = "cancelled"

#: States that still own a worker (or are about to). Restart recovery flips these.
ACTIVE_STATUSES: frozenset[str] = frozenset({QUEUED, RUNNING})

#: States that never change again.
TERMINAL_STATUSES: frozenset[str] = frozenset({COMPLETED, FAILED, INTERRUPTED, CANCELLED})

#: Canonical display order used by filters and statistics.
ALL_STATUSES: tuple[str, ...] = (QUEUED, RUNNING, COMPLETED, FAILED, INTERRUPTED, CANCELLED)

STATUS_LABELS: dict[str, str] = {
    QUEUED: "排队中",
    RUNNING: "运行中",
    COMPLETED: "已完成",
    FAILED: "失败",
    INTERRUPTED: "已中断",
    CANCELLED: "已取消",
}

STATUS_HINTS: dict[str, str] = {
    QUEUED: "等待空闲槽位后自动开始，可随时取消",
    RUNNING: "正在生成，可取消（本地停止不一定等于上游已停止）",
    COMPLETED: "已生成并归档",
    FAILED: "生成失败，可按错误类型重试",
    INTERRUPTED: "服务重启时任务中断；上游可能仍在生成，可用任务编号续取",
    CANCELLED: "已停止；若上游已受理，远端任务可能仍在消耗额度",
}

# Legacy / upstream spellings mapped onto the canonical six.
_STATUS_ALIASES: dict[str, str] = {
    "queued": QUEUED,
    "pending": QUEUED,
    "waiting": QUEUED,
    "scheduled": QUEUED,
    "created": QUEUED,
    "running": RUNNING,
    "in_progress": RUNNING,
    "in-progress": RUNNING,
    "processing": RUNNING,
    "started": RUNNING,
    "submitted": RUNNING,
    "completed": COMPLETED,
    "complete": COMPLETED,
    "succeeded": COMPLETED,
    "success": COMPLETED,
    "done": COMPLETED,
    "finished": COMPLETED,
    "failed": FAILED,
    "failure": FAILED,
    "error": FAILED,
    "rejected": FAILED,
    "interrupted": INTERRUPTED,
    "aborted": INTERRUPTED,
    "unknown": INTERRUPTED,
    "stalled": INTERRUPTED,
    "cancelled": CANCELLED,
    "canceled": CANCELLED,
    "stopped": CANCELLED,
    "expired": CANCELLED,
}


def normalize_status(value: object) -> str:
    """Map any legacy or upstream status spelling onto a canonical state.

    An empty/missing status maps to ``""`` rather than to a real state: a record with
    no status at all is corrupt or truncated, and silently calling it "queued" would
    make it look like a live job.
    """
    token = str(value or "").strip().lower().replace(" ", "_")
    if not token:
        return ""
    return _STATUS_ALIASES.get(token, INTERRUPTED)


def is_active(value: object) -> bool:
    return normalize_status(value) in ACTIVE_STATUSES


def is_terminal(value: object) -> bool:
    return normalize_status(value) in TERMINAL_STATUSES


def status_label(value: object) -> str:
    return STATUS_LABELS.get(normalize_status(value), "未知")


def status_hint(value: object) -> str:
    return STATUS_HINTS.get(normalize_status(value), "任务状态缺失，请重新提交")


def can_cancel(value: object) -> bool:
    """Only queued/running jobs may be cancelled."""
    return normalize_status(value) in ACTIVE_STATUSES


# --------------------------------------------------------------------------------------
# Error classification
# --------------------------------------------------------------------------------------

ERROR_CANCELLED = "cancelled"
ERROR_AUTH = "auth"
ERROR_QUOTA = "quota"
ERROR_RATE_LIMIT = "rate_limit"
ERROR_TIMEOUT = "timeout"
ERROR_NETWORK = "network"
ERROR_UPSTREAM = "upstream"
ERROR_INPUT = "input"
ERROR_UNKNOWN = "unknown"

ERROR_LABELS: dict[str, str] = {
    ERROR_CANCELLED: "已取消",
    ERROR_AUTH: "密钥或鉴权错误",
    ERROR_QUOTA: "额度不足",
    ERROR_RATE_LIMIT: "被限流",
    ERROR_TIMEOUT: "超时",
    ERROR_NETWORK: "网络中断",
    ERROR_UPSTREAM: "上游错误",
    ERROR_INPUT: "参数不合法",
    ERROR_UNKNOWN: "未知错误",
}

ERROR_HINTS: dict[str, str] = {
    ERROR_CANCELLED: "任务已被取消，无需重试",
    ERROR_AUTH: "请到「设置 → 密钥」检查该连接的 API Key 与分组权限",
    ERROR_QUOTA: "请到主站充值或检查该令牌余额",
    ERROR_RATE_LIMIT: "上游限流，稍后重试或降低并发",
    ERROR_TIMEOUT: "上游处理超时，可重试；若已拿到任务编号建议先续取",
    ERROR_NETWORK: "网络瞬断，可重试；本工具不会重复提交已受理的付费任务",
    ERROR_UPSTREAM: "上游服务异常，可稍后重试",
    ERROR_INPUT: "请检查模型参数（尺寸、时长、参考图数量等）后重新提交",
    ERROR_UNKNOWN: "未识别的错误，请查看原始报错后再决定是否重试",
}

#: Error kinds where an automatic retry is safe *and* likely to help.
RETRYABLE_ERROR_KINDS: frozenset[str] = frozenset(
    {ERROR_TIMEOUT, ERROR_NETWORK, ERROR_UPSTREAM, ERROR_RATE_LIMIT}
)

# Order matters: the first match wins. Cancellation and auth are checked before the
# looser "invalid"/"connection" patterns so an "invalid api key" is never read as a
# parameter problem and a "Connection: close" hint never masks a real 401.
_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        ERROR_CANCELLED,
        re.compile(r"(cancelled|canceled|cancel_requested|已取消|用户取消|手动停止)", re.IGNORECASE),
    ),
    (
        ERROR_AUTH,
        re.compile(
            r"(invalid[ _-]?api[ _-]?key|unauthorized|forbidden|\b401\b|\b403\b|"
            r"authentication|鉴权|认证失败|令牌(?:无效|失效|非法)|key\s*(?:无效|不合法|过期))",
            re.IGNORECASE,
        ),
    ),
    (
        ERROR_QUOTA,
        re.compile(
            r"(insufficient|quota|balance|billing|欠费|余额|额度|配额|超出套餐|not enough)",
            re.IGNORECASE,
        ),
    ),
    (
        ERROR_RATE_LIMIT,
        re.compile(r"(rate.?limit|too many requests|\b429\b|请求过于频繁|限流|并发超限)", re.IGNORECASE),
    ),
    (
        ERROR_TIMEOUT,
        re.compile(r"(timeout|timed out|deadline exceeded|超时)", re.IGNORECASE),
    ),
    (
        ERROR_NETWORK,
        re.compile(
            r"(connection (?:reset|refused|aborted|closed)|remote end closed|ssl|eof|"
            r"network|unreachable|name resolution|dns|网络|连接中断|连接失败)",
            re.IGNORECASE,
        ),
    ),
    (
        ERROR_UPSTREAM,
        re.compile(
            r"(upstream|internal server error|\b50[0234]\b|server error|overloaded|"
            r"上游|服务异常|任务失败)",
            re.IGNORECASE,
        ),
    ),
    (
        ERROR_INPUT,
        re.compile(
            r"(invalid|unsupported|not supported|must not|required|too (?:large|long|many)|"
            r"参数|不能为空|不支持|无效|超出范围)",
            re.IGNORECASE,
        ),
    ),
)


def classify_error(message: object) -> dict[str, Any]:
    """Classify a raw failure message into a retry decision.

    Returns ``{"kind", "label", "hint", "retryable"}``. The classification is
    intentionally conservative: anything unrecognised is reported as
    ``ERROR_UNKNOWN`` and *not* retried automatically, because a blind retry of an
    upstream task that may already be billed is worse than no retry at all.
    """
    text = str(message or "").strip()
    if not text:
        return _error_info(ERROR_UNKNOWN)
    for kind, pattern in _ERROR_PATTERNS:
        if pattern.search(text):
            return _error_info(kind)
    return _error_info(ERROR_UNKNOWN)


def _error_info(kind: str) -> dict[str, Any]:
    return {
        "kind": kind,
        "label": ERROR_LABELS[kind],
        "hint": ERROR_HINTS[kind],
        "retryable": kind in RETRYABLE_ERROR_KINDS,
    }


def error_kind_label(value: object) -> str:
    kind = str(value or "").strip().lower()
    return ERROR_LABELS.get(kind, ERROR_LABELS[ERROR_UNKNOWN])


# --------------------------------------------------------------------------------------
# Retry policy
# --------------------------------------------------------------------------------------

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 4.0
DEFAULT_MAX_DELAY = 60.0
DEFAULT_MULTIPLIER = 2.0
DEFAULT_JITTER = 0.2


class RetryPolicy:
    """Bounded exponential backoff.

    ``attempts`` counts *completed* attempts, so the first failure has ``attempts == 1``
    and a retry is allowed while ``attempts < max_attempts``.
    """

    def __init__(
        self,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        base_delay: float = DEFAULT_BASE_DELAY,
        max_delay: float = DEFAULT_MAX_DELAY,
        multiplier: float = DEFAULT_MULTIPLIER,
        jitter: float = DEFAULT_JITTER,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self.max_attempts = max(1, min(10, int(max_attempts or 1)))
        self.base_delay = max(0.0, float(base_delay))
        self.max_delay = max(self.base_delay, float(max_delay))
        self.multiplier = max(1.1, float(multiplier))
        self.jitter = max(0.0, min(1.0, float(jitter)))
        self._rng = rng or _default_jitter_source

    def may_retry(self, attempts: int) -> bool:
        return int(attempts or 1) < self.max_attempts

    def delay_for(self, attempts: int) -> float:
        """Seconds to wait before attempt number ``attempts + 1``."""
        step = max(1, int(attempts or 1)) - 1
        raw = self.base_delay * (self.multiplier**step)
        capped = min(self.max_delay, raw)
        if self.jitter <= 0:
            return round(capped, 3)
        spread = capped * self.jitter
        return round(max(0.0, capped - spread + self._rng() * spread * 2), 3)

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_attempts": self.max_attempts,
            "base_delay": self.base_delay,
            "max_delay": self.max_delay,
            "multiplier": self.multiplier,
            "jitter": self.jitter,
        }


_jitter_lock = threading.Lock()
_jitter_state = {"x": 0x9E3779B9}


def _default_jitter_source() -> float:
    """Cheap deterministic PRNG so retries stay reproducible in tests."""
    with _jitter_lock:
        x = _jitter_state["x"] & 0xFFFFFFFF
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
        _jitter_state["x"] = x
        return x / 0xFFFFFFFF


def decide_retry(
    *,
    message: object,
    attempts: int,
    policy: RetryPolicy,
    remote_task_id: object = "",
    succeeded: object = 0,
) -> dict[str, Any]:
    """Combine classification + policy + safety rules into a single retry decision.

    Two hard safety rules mirror the roadmap's "不重复提交付费任务" requirement:

    1. If the upstream already accepted the task (``remote_task_id`` present), an
       automatic retry would submit a *second* billable task, so it is refused and the
       caller is told to resume instead.
    2. If any artifact already succeeded we keep the partial result and do not retry.
    """
    info = classify_error(message)
    try:
        done_attempts = max(1, int(attempts or 1))
    except (TypeError, ValueError):
        done_attempts = 1
    try:
        succeeded_count = max(0, int(succeeded or 0))
    except (TypeError, ValueError):
        succeeded_count = 0

    remote = str(remote_task_id or "").strip()
    reasons: list[str] = []
    allowed = True
    if not info["retryable"]:
        allowed = False
        reasons.append("该错误类型不建议自动重试")
    if remote:
        allowed = False
        reasons.append("上游已受理任务，自动重试会重复扣费，请使用续取")
    if succeeded_count > 0:
        allowed = False
        reasons.append("已有部分成果，保留现有结果")
    if not policy.may_retry(done_attempts):
        allowed = False
        reasons.append(f"已达到最大重试次数（{policy.max_attempts}）")

    return {
        **info,
        "attempts": done_attempts,
        "max_attempts": policy.max_attempts,
        "can_retry": allowed,
        "delay_seconds": policy.delay_for(done_attempts) if allowed else 0.0,
        "reason": "；".join(reasons),
        "resumable": bool(remote),
    }


# --------------------------------------------------------------------------------------
# Concurrency gating
# --------------------------------------------------------------------------------------

DEFAULT_MAX_TOTAL = 4
DEFAULT_MAX_PER_MODEL = 2
DEFAULT_MAX_PER_CONNECTION = 2
DEFAULT_ACQUIRE_TIMEOUT = 900.0


class ConcurrencyGate:
    """Counting gate with a global cap plus per-model and per-connection caps.

    A worker calls :meth:`acquire` **before** it starts touching the network and the
    returned callable must be invoked once when it finishes. ``acquire`` blocks until a
    slot frees up or the timeout expires; blocking is what turns the previous
    "拒绝提交" behaviour into an honest "排队中" state.
    """

    def __init__(
        self,
        max_total: int = DEFAULT_MAX_TOTAL,
        max_per_model: int = DEFAULT_MAX_PER_MODEL,
        max_per_connection: int = DEFAULT_MAX_PER_CONNECTION,
    ) -> None:
        self._cond = threading.Condition(threading.RLock())
        self._limits = {
            "max_total": _positive(max_total, DEFAULT_MAX_TOTAL),
            "max_per_model": _positive(max_per_model, DEFAULT_MAX_PER_MODEL),
            "max_per_connection": _positive(max_per_connection, DEFAULT_MAX_PER_CONNECTION),
        }
        self._total = 0
        self._by_model: dict[str, int] = {}
        self._by_connection: dict[str, int] = {}

    # -- configuration ----------------------------------------------------------------
    def set_limits(
        self,
        *,
        max_total: object = None,
        max_per_model: object = None,
        max_per_connection: object = None,
    ) -> dict[str, int]:
        with self._cond:
            if max_total is not None:
                self._limits["max_total"] = _positive(max_total, DEFAULT_MAX_TOTAL)
            if max_per_model is not None:
                self._limits["max_per_model"] = _positive(max_per_model, DEFAULT_MAX_PER_MODEL)
            if max_per_connection is not None:
                self._limits["max_per_connection"] = _positive(
                    max_per_connection, DEFAULT_MAX_PER_CONNECTION
                )
            self._cond.notify_all()
            return dict(self._limits)

    def limits(self) -> dict[str, int]:
        with self._cond:
            return dict(self._limits)

    # -- accounting -------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "limits": dict(self._limits),
                "in_flight": self._total,
                "by_model": dict(self._by_model),
                "by_connection": dict(self._by_connection),
                "available": max(0, self._limits["max_total"] - self._total),
            }

    def _blocked_reason(self, model: str, connection_id: str) -> str:
        if self._total >= self._limits["max_total"]:
            return "global"
        if model and self._by_model.get(model, 0) >= self._limits["max_per_model"]:
            return "model"
        if connection_id and self._by_connection.get(connection_id, 0) >= self._limits["max_per_connection"]:
            return "connection"
        return ""

    def acquire(
        self,
        model: object = "",
        connection_id: object = "",
        timeout: float = DEFAULT_ACQUIRE_TIMEOUT,
    ) -> Callable[[], None]:
        """Block until a slot is free, then return a one-shot release callable."""
        key_model = str(model or "").strip()
        key_conn = str(connection_id or "").strip()
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while self._blocked_reason(key_model, key_conn):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("排队等待并发槽位超时，任务未提交到上游")
                self._cond.wait(min(0.5, remaining))
            self._total += 1
            if key_model:
                self._by_model[key_model] = self._by_model.get(key_model, 0) + 1
            if key_conn:
                self._by_connection[key_conn] = self._by_connection.get(key_conn, 0) + 1

        released = {"done": False}
        release_lock = threading.Lock()

        def release() -> None:
            with release_lock:
                if released["done"]:
                    return
                released["done"] = True
            with self._cond:
                self._total = max(0, self._total - 1)
                if key_model:
                    left = self._by_model.get(key_model, 0) - 1
                    if left > 0:
                        self._by_model[key_model] = left
                    else:
                        self._by_model.pop(key_model, None)
                if key_conn:
                    left = self._by_connection.get(key_conn, 0) - 1
                    if left > 0:
                        self._by_connection[key_conn] = left
                    else:
                        self._by_connection.pop(key_conn, None)
                self._cond.notify_all()

        return release


def _positive(value: object, fallback: int) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


# --------------------------------------------------------------------------------------
# In-flight process registry
# --------------------------------------------------------------------------------------

DEFAULT_TERMINATE_GRACE = 2.5


class ProcessRegistry:
    """Tracks the child worker for each job so ``cancel`` can actually stop it."""

    def __init__(self, grace: float = DEFAULT_TERMINATE_GRACE) -> None:
        self._lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen[Any]] = {}
        self.grace = max(0.1, float(grace))

    def register(self, job_id: str, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs[job_id] = proc

    def unregister(self, job_id: str) -> None:
        with self._lock:
            self._procs.pop(job_id, None)

    def alive(self, job_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(job_id)
        if proc is None:
            return False
        return proc.poll() is None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            ids = [jid for jid, proc in self._procs.items() if proc.poll() is None]
        return {"running": len(ids), "job_ids": ids}

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Terminate the worker process. Returns what actually happened."""
        with self._lock:
            proc = self._procs.get(job_id)
        if proc is None:
            return {"found": False, "terminated": False, "killed": False}
        if proc.poll() is not None:
            self.unregister(job_id)
            return {"found": True, "terminated": False, "killed": False, "already_exited": True}

        terminated = False
        killed = False
        try:
            proc.terminate()
            terminated = True
        except OSError:
            pass
        try:
            proc.wait(timeout=self.grace)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                killed = True
            except OSError:
                pass
            try:
                proc.wait(timeout=self.grace)
            except subprocess.TimeoutExpired:
                pass
        except OSError:
            pass
        return {"found": True, "terminated": terminated, "killed": killed}


# --------------------------------------------------------------------------------------
# Upstream cancellation (best effort, never assumed)
# --------------------------------------------------------------------------------------

_NO_JSON_MAX_BYTES = 64 * 1024


def cancel_upstream_video(
    base_url: str,
    api_key: str,
    task_id: str,
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Try ``POST /v1/videos/{id}/cancel`` and report the truth.

    The roadmap is explicit that a local stop must never be described as a remote
    success. ``supported`` is ``True`` only when the gateway answered 2xx, ``False``
    when it clearly answered "no such endpoint" (404/405/501), and ``None`` when the
    answer was ambiguous.
    """
    task = str(task_id or "").strip()
    result: dict[str, Any] = {
        "attempted": False,
        "supported": None,
        "confirmed": False,
        "status": 0,
        "detail": "",
    }
    if not task or not str(base_url or "").strip() or not str(api_key or "").strip():
        result["detail"] = "缺少任务编号、接口地址或密钥，未尝试上游取消"
        return result

    url = f"{str(base_url).rstrip('/')}/v1/videos/{urllib.parse.quote(task, safe='')}/cancel"
    result["attempted"] = True
    request = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Connection": "close",
            "User-Agent": "XiaoAnStudio-TaskCenter/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(_NO_JSON_MAX_BYTES).decode("utf-8", "replace")
            result["status"] = int(getattr(response, "status", 0) or 0)
            result["supported"] = True
            result["confirmed"] = True
            result["detail"] = _short_json(body)
            return result
    except urllib.error.HTTPError as exc:
        result["status"] = int(exc.code)
        try:
            detail = exc.read(_NO_JSON_MAX_BYTES).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - best effort diagnostics only
            detail = ""
        if exc.code in (404, 405, 501):
            result["supported"] = False
            result["detail"] = f"上游未提供取消接口（HTTP {exc.code}）"
        else:
            result["supported"] = None
            result["detail"] = f"HTTP {exc.code}: {_short_json(detail)}"
        return result
    except Exception as exc:  # noqa: BLE001 - network shape varies by gateway
        result["detail"] = f"上游取消请求失败：{exc}"
        return result


def _short_json(raw: str, limit: int = 300) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except ValueError:
        return text[:limit]
    if isinstance(parsed, dict):
        for key in ("error", "message", "detail", "msg", "id", "status"):
            if key in parsed and isinstance(parsed[key], (str, int, float)):
                return f"{key}={parsed[key]}"[:limit]
        return json.dumps(parsed, ensure_ascii=False)[:limit]
    return json.dumps(parsed, ensure_ascii=False)[:limit]


# --------------------------------------------------------------------------------------
# Progress / duration helpers
# --------------------------------------------------------------------------------------

_REMOTE_PROGRESS: dict[str, int] = {
    "queued": 8,
    "pending": 8,
    "submitted": 12,
    "unknown": 35,
    "in_progress": 55,
    "running": 55,
    "processing": 55,
    "completed": 100,
    "succeeded": 100,
    "failed": 100,
    "cancelled": 100,
    "canceled": 100,
    "expired": 100,
    "rejected": 100,
}

_STAGE_LABELS: dict[str, str] = {
    "queued": "排队中",
    "waiting": "等待并发槽位",
    "submitted": "已提交上游",
    "running": "生成中",
    "downloading": "下载结果",
    "archiving": "归档中",
    "completed": "已完成",
}


def stage_label(stage: object) -> str:
    key = str(stage or "").strip().lower()
    return _STAGE_LABELS.get(key, "")


def estimate_progress(job: dict[str, Any] | None) -> dict[str, Any]:
    """Best-effort progress for the task list.

    Percentages come from what we actually know: the canonical status, the upstream
    ``remote_status`` we received, and whether any artifact landed. Nothing here is
    invented for a model that never reports progress.
    """
    if not isinstance(job, dict):
        return {"percent": 0, "stage": "", "remote_status": "", "known": False}

    status = normalize_status(job.get("status")) or QUEUED
    if status == COMPLETED:
        return {"percent": 100, "stage": "completed", "remote_status": "", "known": True}
    if status in {FAILED, INTERRUPTED, CANCELLED}:
        return {"percent": 100, "stage": status, "remote_status": "", "known": True}
    if status == QUEUED:
        return {"percent": 0, "stage": "waiting", "remote_status": "", "known": True}

    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    requested = _safe_int(result.get("requested") or job.get("count"), 0)
    succeeded = _safe_int(result.get("succeeded"), 0)
    percent = _REMOTE_PROGRESS.get(str(job.get("remote_status") or "").strip().lower())
    known = percent is not None
    if percent is None and requested > 0 and succeeded > 0:
        percent = 20 + int(70 * min(1.0, succeeded / requested))
        known = True
    if percent is None:
        percent = 25
    percent = max(0, min(99, percent))
    stage = "running" if percent >= 20 else "submitted"
    return {
        "percent": percent,
        "stage": stage,
        "remote_status": str(job.get("remote_status") or ""),
        "known": known,
    }


def duration_seconds(job: dict[str, Any] | None, now_ts: float | None = None) -> int:
    """Elapsed seconds: started→completed for finished jobs, created→now for active."""
    if not isinstance(job, dict):
        return 0
    started = _parse_iso(job.get("started_at")) or _parse_iso(job.get("created_at"))
    if started is None:
        return 0
    finished = _parse_iso(job.get("completed_at"))
    if finished is None:
        if is_active(job.get("status")):
            finished = time.time() if now_ts is None else now_ts
        else:
            finished = _parse_iso(job.get("updated_at")) or started
    return max(0, int(round(finished - started)))


def _safe_int(value: object, fallback: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def _parse_iso(value: object) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        from datetime import datetime

        normalized = text.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized).timestamp()
    except (ValueError, AttributeError):
        return None


def format_duration(seconds: object) -> str:
    total = _safe_int(seconds, 0)
    if total <= 0:
        return ""
    if total < 60:
        return f"{total}秒"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}分{secs:02d}秒" if secs else f"{minutes}分"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}小时{minutes:02d}分" if minutes else f"{hours}小时"


def describe_filters(status: object = "", media_type: object = "") -> str:
    """Human readable summary used in the task-center header."""
    parts: list[str] = []
    st = normalize_status(status) if str(status or "").strip() else ""
    if st:
        parts.append(STATUS_LABELS[st])
    mt = str(media_type or "").strip().lower()
    if mt in {"image", "video"}:
        parts.append("图片" if mt == "image" else "视频")
    return " · ".join(parts)
