"""阶段 5：运行与用量分析。

口径写死在这里，避免"指标好看但说不清怎么算"：

* **样本**：只统计真实存在的任务记录（内存任务表 + 作品清单里的历史任务），
  不推算、不补全、不估算缺失数据。
* **终态**：``completed / failed / interrupted / cancelled`` 四态分开统计；
  ``queued / running`` 只作为"进行中"，永不进入成功率分母。
* **成功率** = completed ÷ 终态任务数。分母为 0 时返回 ``None``，
  前端显示"暂无数据"，而不是 0% 或 100%。
* **平均耗時**：只用起止时间都存在的任务（``duration_seconds > 0``）。
* **用量与费用**：只汇总任务结果里**确实带着**的 ``usage``；
  一个都没有时 `available=False`，明确写"上游未提供"，绝不虚构账单。
* **可追溯**：报告回传参与统计的任务编号，能够逐条回到任务中心核对。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import job_center

MAX_SAMPLE_IDS = 400
DEFAULT_DAYS = 7
ALLOWED_DAYS = (1, 3, 7, 14, 30, 90)

RANGE_LABELS = {1: "今天", 3: "近 3 天", 7: "近 7 天", 14: "近 14 天", 30: "近 30 天", 90: "近 90 天"}

METRIC_NOTES = [
    "成功率 = 已完成 ÷（已完成 + 失败 + 已中断 + 已取消）；排队中与运行中不计入分母。",
    "平均耗时只统计起止时间都存在的任务；缺失时长的任务不计入该指标。",
    "用量与费用只汇总上游在任务结果中实际返回的 usage，缺失即视为未提供。",
    "所有指标可用报告末尾的 job_ids 回到任务中心逐条核对。",
]


def _clean(value: object) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def _job_timestamp(job: dict[str, Any]) -> float:
    for key in ("created_at", "started_at", "updated_at", "completed_at"):
        raw = _clean(job.get(key))
        if not raw:
            continue
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except (ValueError, AttributeError):
            continue
    return 0.0


def _job_duration(job: dict[str, Any]) -> int:
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    for source in (result.get("duration_seconds"), job.get("duration_seconds")):
        try:
            value = int(source or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return job_center.duration_seconds({**job, "status": job_center.normalize_status(job.get("status")) or job_center.QUEUED})


def _mean(values: list[int]) -> int | None:
    if not values:
        return None
    return int(round(sum(values) / len(values)))


def _percentile(values: list[int], ratio: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return ordered[index]


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _empty_counts() -> dict[str, int]:
    return {
        "jobs": 0,
        "completed": 0,
        "failed": 0,
        "interrupted": 0,
        "cancelled": 0,
        "active": 0,
        "succeeded_assets": 0,
        "failed_slots": 0,
        "duration_total": 0,
        "duration_count": 0,
    }


def _accumulate(bucket: dict[str, Any], job: dict[str, Any]) -> None:
    status = job_center.normalize_status(job.get("status")) or job_center.QUEUED
    bucket["jobs"] += 1
    if status in job_center.ACTIVE_STATUSES:
        bucket["active"] += 1
    elif status == job_center.COMPLETED:
        bucket["completed"] += 1
    elif status == job_center.FAILED:
        bucket["failed"] += 1
    elif status == job_center.INTERRUPTED:
        bucket["interrupted"] += 1
    elif status == job_center.CANCELLED:
        bucket["cancelled"] += 1
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    try:
        bucket["succeeded_assets"] += int(result.get("succeeded") or 0)
    except (TypeError, ValueError):
        pass
    try:
        bucket["failed_slots"] += int(result.get("failed") or 0)
    except (TypeError, ValueError):
        pass
    if status in job_center.TERMINAL_STATUSES:
        duration = _job_duration(job)
        if duration > 0:
            bucket["duration_total"] += duration
            bucket["duration_count"] += 1
    return None


def _finish_bucket(bucket: dict[str, Any], durations: list[int]) -> dict[str, Any]:
    terminal = bucket["completed"] + bucket["failed"] + bucket["interrupted"] + bucket["cancelled"]
    return {
        "jobs": bucket["jobs"],
        "completed": bucket["completed"],
        "failed": bucket["failed"],
        "interrupted": bucket["interrupted"],
        "cancelled": bucket["cancelled"],
        "active": bucket["active"],
        "terminal": terminal,
        "success_rate": _rate(bucket["completed"], terminal),
        "failure_rate": _rate(bucket["failed"], terminal),
        "interrupt_rate": _rate(bucket["interrupted"], terminal),
        "cancel_rate": _rate(bucket["cancelled"], terminal),
        "avg_duration_seconds": _mean(durations),
        "p90_duration_seconds": _percentile(durations, 0.9),
        "succeeded_assets": bucket["succeeded_assets"],
        "failed_slots": bucket["failed_slots"],
    }


def build_report(
    jobs: list[dict[str, Any]],
    *,
    days: int = DEFAULT_DAYS,
    model: str = "all",
    media_type: str = "all",
    now_ts: float | None = None,
    asset_count: int | None = None,
) -> dict[str, Any]:
    """Aggregate real task records into an auditable report."""
    span = int(days) if days in ALLOWED_DAYS else DEFAULT_DAYS
    end_ts = float(now_ts if now_ts is not None else time.time())
    start_ts = end_ts - span * 86400
    model_filter = _clean(model)
    media_filter = _clean(media_type).lower()

    scoped: list[dict[str, Any]] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        stamp = _job_timestamp(job)
        if stamp and stamp < start_ts:
            continue
        job_model = _clean(job.get("model"))
        if model_filter and model_filter != "all" and job_model.casefold() != model_filter.casefold():
            continue
        job_media = _clean(job.get("media_type")) or "image"
        if media_filter in {"image", "video"} and job_media != media_filter:
            continue
        scoped.append(job)

    totals = _empty_counts()
    durations: list[int] = []
    by_model: dict[str, dict[str, Any]] = {}
    by_media: dict[str, dict[str, Any]] = {}
    by_day: dict[str, dict[str, Any]] = {}
    model_durations: dict[str, list[int]] = {}
    media_durations: dict[str, list[int]] = {}
    sample_ids: list[str] = []

    for job in scoped:
        _accumulate(totals, job)
        status = job_center.normalize_status(job.get("status")) or job_center.QUEUED
        duration = _job_duration(job)
        if status in job_center.TERMINAL_STATUSES and duration > 0:
            durations.append(duration)
        job_model = _clean(job.get("model")) or "未记录模型"
        by_model.setdefault(job_model, _empty_counts())
        _accumulate(by_model[job_model], job)
        model_durations.setdefault(job_model, [])
        if status in job_center.TERMINAL_STATUSES and duration > 0:
            model_durations[job_model].append(duration)
        job_media = _clean(job.get("media_type")) or "image"
        by_media.setdefault(job_media, _empty_counts())
        _accumulate(by_media[job_media], job)
        media_durations.setdefault(job_media, [])
        if status in job_center.TERMINAL_STATUSES and duration > 0:
            media_durations[job_media].append(duration)
        stamp = _job_timestamp(job)
        if stamp:
            day = datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d")
            by_day.setdefault(day, _empty_counts())
            _accumulate(by_day[day], job)
        job_id = _clean(job.get("id"))
        if job_id and len(sample_ids) < MAX_SAMPLE_IDS:
            sample_ids.append(job_id)

    day_rows: list[dict[str, Any]] = []
    for offset in range(span - 1, -1, -1):
        day_ts = end_ts - offset * 86400
        day = datetime.fromtimestamp(day_ts, timezone.utc).strftime("%Y-%m-%d")
        bucket = by_day.get(day, _empty_counts())
        terminal = bucket["completed"] + bucket["failed"] + bucket["interrupted"] + bucket["cancelled"]
        day_rows.append({
            "date": day,
            "jobs": bucket["jobs"],
            "completed": bucket["completed"],
            "failed": bucket["failed"],
            "interrupted": bucket["interrupted"],
            "cancelled": bucket["cancelled"],
            "active": bucket["active"],
            "terminal": terminal,
            "success_rate": _rate(bucket["completed"], terminal),
        })

    usage_items: list[dict[str, Any]] = []
    for job in scoped:
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        usage = job.get("usage") if isinstance(job.get("usage"), dict) else result.get("usage")
        if not isinstance(usage, dict) or not usage:
            continue
        entry = {
            "job_id": _clean(job.get("id")),
            "model": _clean(job.get("model")),
            "media_type": _clean(job.get("media_type")) or "image",
        }
        for key, value in usage.items():
            if isinstance(value, (int, float, str)) and not isinstance(value, bool):
                entry[_clean(key)] = value
        usage_items.append(entry)

    report = {
        "range": {
            "days": span,
            "label": RANGE_LABELS.get(span, f"近 {span} 天"),
            "start": datetime.fromtimestamp(start_ts, timezone.utc).isoformat(timespec="seconds"),
            "end": datetime.fromtimestamp(end_ts, timezone.utc).isoformat(timespec="seconds"),
            "start_ts": start_ts,
            "end_ts": end_ts,
        },
        "filters": {"model": model_filter or "all", "media_type": media_filter or "all"},
        "totals": _finish_bucket(totals, durations),
        "by_model": [
            {"model": name, **_finish_bucket(bucket, model_durations.get(name, []))}
            for name, bucket in sorted(by_model.items(), key=lambda kv: (-kv[1]["jobs"], kv[0].casefold()))
        ],
        "by_media_type": [
            {"media_type": name, **_finish_bucket(bucket, media_durations.get(name, []))}
            for name, bucket in sorted(by_media.items(), key=lambda kv: (-kv[1]["jobs"], kv[0]))
        ],
        "by_day": day_rows,
        "usage": {
            "available": bool(usage_items),
            "items": usage_items[:200],
            "note": (
                "仅汇总上游在任务结果中实际返回的 usage 字段"
                if usage_items
                else "上游未提供任何用量数据，此处不做推算，也不生成费用"
            ),
        },
        "basis": {
            "source": "任务记录（内存任务表 + 作品清单中的历史任务）",
            "sample_jobs": len(scoped),
            "asset_count": asset_count,
            "notes": METRIC_NOTES,
            "job_ids": sample_ids,
        },
    }
    return report


def to_csv(report: dict[str, Any]) -> str:
    """Flatten the report into CSV so the numbers can be audited in a spreadsheet."""
    lines: list[str] = []
    scope = report.get("range") or {}
    lines.append("section,key,jobs,completed,failed,interrupted,cancelled,active,terminal,success_rate,avg_duration_seconds")
    lines.append(
        f"范围,{scope.get('label', '')} — {scope.get('start', '')} ~ {scope.get('end', '')},,,,,,,,,"
    )
    totals = report.get("totals") or {}
    lines.append(
        "总计,全部,{jobs},{completed},{failed},{interrupted},{cancelled},{active},{terminal},{success_rate},{avg}".format(
            jobs=totals.get("jobs", 0),
            completed=totals.get("completed", 0),
            failed=totals.get("failed", 0),
            interrupted=totals.get("interrupted", 0),
            cancelled=totals.get("cancelled", 0),
            active=totals.get("active", 0),
            terminal=totals.get("terminal", 0),
            success_rate="" if totals.get("success_rate") is None else totals.get("success_rate"),
            avg="" if totals.get("avg_duration_seconds") is None else totals.get("avg_duration_seconds"),
        )
    )
    for row in report.get("by_model") or []:
        lines.append(
            "模型,{model},{jobs},{completed},{failed},{interrupted},{cancelled},{active},{terminal},{rate},{avg}".format(
                model=str(row.get("model", "")).replace(",", " "),
                jobs=row.get("jobs", 0),
                completed=row.get("completed", 0),
                failed=row.get("failed", 0),
                interrupted=row.get("interrupted", 0),
                cancelled=row.get("cancelled", 0),
                active=row.get("active", 0),
                terminal=row.get("terminal", 0),
                rate="" if row.get("success_rate") is None else row.get("success_rate"),
                avg="" if row.get("avg_duration_seconds") is None else row.get("avg_duration_seconds"),
            )
        )
    lines.append("")
    lines.append("date,jobs,completed,failed,interrupted,cancelled,active,terminal,success_rate")
    for row in report.get("by_day") or []:
        lines.append(
            "{date},{jobs},{completed},{failed},{interrupted},{cancelled},{active},{terminal},{rate}".format(
                date=row.get("date", ""),
                jobs=row.get("jobs", 0),
                completed=row.get("completed", 0),
                failed=row.get("failed", 0),
                interrupted=row.get("interrupted", 0),
                cancelled=row.get("cancelled", 0),
                active=row.get("active", 0),
                terminal=row.get("terminal", 0),
                rate="" if row.get("success_rate") is None else row.get("success_rate"),
            )
        )
    lines.append("")
    lines.append("job_id,model,media_type")
    for row in (report.get("usage") or {}).get("items") or []:
        lines.append(
            "{job},{model},{media}".format(
                job=row.get("job_id", ""),
                model=str(row.get("model", "")).replace(",", " "),
                media=row.get("media_type", ""),
            )
        )
    return "\n".join(lines) + "\n"
