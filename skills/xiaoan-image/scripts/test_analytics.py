"""阶段 5「运行与用量分析」测试：口径、分桶、缺失数据与导出。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import analytics as an  # noqa: E402

NOW = 1765540000.0  # 2025-12-12T12:26:40Z，测试里固定“现在”


def _job(
    job_id: str,
    status: str,
    *,
    model: str = "seedream-5.5",
    media: str = "image",
    created: str = "2025-12-12T10:00:00+00:00",
    started: str = "2025-12-12T10:00:00+00:00",
    completed: str = "",
    succeeded: int = 0,
    failed: int = 0,
    usage: dict | None = None,
) -> dict:
    job = {
        "id": job_id,
        "status": status,
        "model": model,
        "media_type": media,
        "created_at": created,
        "started_at": started,
        "result": {"succeeded": succeeded, "failed": failed},
    }
    if completed:
        job["completed_at"] = completed
    if usage:
        job["usage"] = usage
    return job


class EmptyAndMissingDataTests(unittest.TestCase):
    def test_empty_input_has_no_rate_instead_of_zero(self) -> None:
        report = an.build_report([], days=7, now_ts=NOW)
        totals = report["totals"]
        self.assertEqual(totals["jobs"], 0)
        self.assertIsNone(totals["success_rate"])
        self.assertIsNone(totals["avg_duration_seconds"])
        self.assertIsNone(totals["p90_duration_seconds"])
        self.assertFalse(report["usage"]["available"])
        self.assertIn("未提供", report["usage"]["note"])

    def test_active_jobs_never_enter_success_rate(self) -> None:
        report = an.build_report(
            [_job("j1", "running"), _job("j2", "queued"), _job("j3", "completed", completed="2025-12-12T10:00:10+00:00")],
            days=7,
            now_ts=NOW,
        )
        totals = report["totals"]
        self.assertEqual(totals["active"], 2)
        self.assertEqual(totals["terminal"], 1)
        self.assertEqual(totals["success_rate"], 1.0)

    def test_unknown_status_is_not_silently_counted(self) -> None:
        report = an.build_report([_job("j1", "")], days=7, now_ts=NOW)
        self.assertEqual(report["totals"]["jobs"], 1)


class MetricTests(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs = [
            _job("c1", "completed", completed="2025-12-12T10:02:00+00:00", succeeded=2),
            _job("c2", "completed", completed="2025-12-12T11:01:00+00:00", succeeded=1, model="gemini-3-pro-image-preview"),
            _job("f1", "failed", completed="2025-12-12T12:00:30+00:00", failed=1),
            _job("i1", "interrupted"),
            _job("x1", "cancelled"),
            _job("a1", "running"),
        ]

    def test_status_breakdown_is_separate(self) -> None:
        totals = an.build_report(self.jobs, days=7, now_ts=NOW)["totals"]
        self.assertEqual(totals["completed"], 2)
        self.assertEqual(totals["failed"], 1)
        self.assertEqual(totals["interrupted"], 1)
        self.assertEqual(totals["cancelled"], 1)
        self.assertEqual(totals["active"], 1)
        self.assertEqual(totals["terminal"], 5)
        self.assertEqual(totals["success_rate"], 0.4)
        self.assertEqual(totals["failure_rate"], 0.2)
        self.assertEqual(totals["interrupt_rate"], 0.2)
        self.assertEqual(totals["cancel_rate"], 0.2)

    def test_rates_sum_to_one_over_terminal(self) -> None:
        totals = an.build_report(self.jobs, days=7, now_ts=NOW)["totals"]
        combined = (
            totals["success_rate"] + totals["failure_rate"]
            + totals["interrupt_rate"] + totals["cancel_rate"]
        )
        self.assertAlmostEqual(combined, 1.0, places=4)

    def test_average_duration_only_uses_known_durations(self) -> None:
        jobs = [
            _job("c1", "completed", started="2025-12-12T10:00:00+00:00", completed="2025-12-12T10:02:00+00:00"),
            _job("c2", "completed", started="2025-12-12T10:00:00+00:00", completed="2025-12-12T10:01:00+00:00"),
            _job("f1", "failed", started="2025-12-12T10:00:00+00:00", completed="2025-12-12T10:00:30+00:00"),
            _job("i1", "interrupted"),
        ]
        totals = an.build_report(jobs, days=7, now_ts=NOW)["totals"]
        # 120s / 60s / 30s 三笔有完整起止时间；中断任务无完成时间，不计入
        self.assertEqual(totals["avg_duration_seconds"], 70)
        self.assertEqual(totals["p90_duration_seconds"], 120)

    def test_by_model_grouping_and_rates(self) -> None:
        rows = {row["model"]: row for row in an.build_report(self.jobs, days=7, now_ts=NOW)["by_model"]}
        seedream = rows["seedream-5.5"]
        # 默认模型的终态任务：c1 完成、f1 失败、i1 中断、x1 取消
        self.assertEqual(seedream["completed"], 1)
        self.assertEqual(seedream["failed"], 1)
        self.assertEqual(seedream["interrupted"], 1)
        self.assertEqual(seedream["cancelled"], 1)
        self.assertAlmostEqual(seedream["success_rate"], 0.25, places=4)
        gemini = rows["gemini-3-pro-image-preview"]
        self.assertEqual(gemini["success_rate"], 1.0)

    def test_by_media_type(self) -> None:
        jobs = self.jobs + [_job("v1", "completed", media="video", model="sdance", completed="2025-12-12T10:00:05+00:00")]
        rows = {row["media_type"]: row for row in an.build_report(jobs, days=7, now_ts=NOW)["by_media_type"]}
        self.assertEqual(rows["video"]["jobs"], 1)
        self.assertEqual(rows["image"]["jobs"], 6)

    def test_succeeded_assets_totals(self) -> None:
        totals = an.build_report(self.jobs, days=7, now_ts=NOW)["totals"]
        self.assertEqual(totals["succeeded_assets"], 3)
        self.assertEqual(totals["failed_slots"], 1)


class RangeAndFilterTests(unittest.TestCase):
    def test_day_buckets_cover_the_whole_range(self) -> None:
        report = an.build_report([], days=7, now_ts=NOW)
        self.assertEqual(len(report["by_day"]), 7)
        self.assertEqual(report["by_day"][-1]["date"], "2025-12-12")
        self.assertEqual(report["by_day"][0]["date"], "2025-12-06")
        self.assertTrue(all(row["success_rate"] is None for row in report["by_day"]))

    def test_jobs_outside_range_excluded(self) -> None:
        old = _job("old", "completed", created="2025-01-01T00:00:00+00:00")
        report = an.build_report([old], days=7, now_ts=NOW)
        self.assertEqual(report["totals"]["jobs"], 0)

    def test_invalid_days_falls_back(self) -> None:
        report = an.build_report([], days=999, now_ts=NOW)
        self.assertEqual(report["range"]["days"], an.DEFAULT_DAYS)
        self.assertEqual(report["range"]["label"], an.RANGE_LABELS[an.DEFAULT_DAYS])

    def test_model_and_media_filters(self) -> None:
        jobs = [
            _job("a", "completed", model="seedream-5.5", completed="2025-12-12T10:00:10+00:00"),
            _job("b", "completed", model="sdj-2.5", media="video", completed="2025-12-12T10:00:10+00:00"),
        ]
        only_video = an.build_report(jobs, days=7, media_type="video", now_ts=NOW)
        self.assertEqual(only_video["totals"]["jobs"], 1)
        only_model = an.build_report(jobs, days=7, model="seedream-5.5", now_ts=NOW)
        self.assertEqual(only_model["totals"]["jobs"], 1)
        self.assertEqual(only_model["filters"]["model"], "seedream-5.5")


class UsageTests(unittest.TestCase):
    def test_usage_is_only_reported_when_upstream_provided_it(self) -> None:
        jobs = [
            _job("v1", "completed", media="video", model="sdj-2.5",
                 completed="2025-12-12T10:00:20+00:00", usage={"billing_seconds": 5, "total_tokens": 0}),
        ]
        report = an.build_report(jobs, days=7, now_ts=NOW)
        self.assertTrue(report["usage"]["available"])
        self.assertEqual(report["usage"]["items"][0]["billing_seconds"], 5)
        self.assertIn("实际返回", report["usage"]["note"])

    def test_usage_absent_is_explicit(self) -> None:
        report = an.build_report([_job("j1", "completed", completed="2025-12-12T10:00:10+00:00")], days=7, now_ts=NOW)
        self.assertFalse(report["usage"]["available"])
        self.assertEqual(report["usage"]["items"], [])


class TraceabilityAndExportTests(unittest.TestCase):
    def test_job_ids_are_returned_for_audit(self) -> None:
        jobs = [_job(f"j{i}", "completed", completed="2025-12-12T10:00:10+00:00") for i in range(5)]
        report = an.build_report(jobs, days=7, now_ts=NOW)
        self.assertEqual(sorted(report["basis"]["job_ids"]), [f"j{i}" for i in range(5)])
        self.assertEqual(report["basis"]["sample_jobs"], 5)
        self.assertTrue(report["basis"]["notes"])

    def test_metric_notes_state_the_denominator(self) -> None:
        notes = " ".join(an.build_report([], days=7, now_ts=NOW)["basis"]["notes"])
        self.assertIn("成功率", notes)
        self.assertIn("不计入分母", notes)

    def test_csv_export_has_sections(self) -> None:
        jobs = [
            _job("c1", "completed", model="seedream-5.5", completed="2025-12-12T10:02:00+00:00", succeeded=1),
            _job("f1", "failed", completed="2025-12-12T11:00:30+00:00"),
        ]
        csv_text = an.to_csv(an.build_report(jobs, days=3, now_ts=NOW))
        self.assertIn("section,key,jobs", csv_text.splitlines()[0])
        self.assertIn("总计,全部", csv_text)
        self.assertIn("模型,seedream-5.5", csv_text)
        self.assertIn("date,jobs,completed", csv_text)
        self.assertTrue(csv_text.endswith("\n"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
