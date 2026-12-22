"""阶段 1「可靠的任务中心」测试：状态机、错误分类、并发闸门、取消、重试与重启恢复。"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import job_center as jc  # noqa: E402
from prompt_studio import Gallery, Jobs  # noqa: E402


class _StubSettings:
    """Cancel only needs api_key/base_url for the best-effort upstream probe."""

    def api_key(self, connection_id: object = "") -> str:
        return ""

    def base_url(self, connection_id: object = "") -> str:
        return ""


def _make_jobs(root: Path) -> Jobs:
    gallery = Gallery(root)
    return Jobs(gallery, _StubSettings())


# --------------------------------------------------------------------------------------
# 纯逻辑：状态机 / 错误分类 / 退避 / 判定
# --------------------------------------------------------------------------------------


class StatusMachineTests(unittest.TestCase):
    def test_canonical_six_states(self) -> None:
        self.assertEqual(
            jc.ALL_STATUSES,
            ("queued", "running", "completed", "failed", "interrupted", "cancelled"),
        )
        for status in jc.ALL_STATUSES:
            self.assertTrue(jc.STATUS_LABELS[status])
            self.assertEqual(jc.normalize_status(status), status)

    def test_legacy_aliases_collapse(self) -> None:
        self.assertEqual(jc.normalize_status("succeeded"), jc.COMPLETED)
        self.assertEqual(jc.normalize_status("SUCCESS"), jc.COMPLETED)
        self.assertEqual(jc.normalize_status("in_progress"), jc.RUNNING)
        self.assertEqual(jc.normalize_status("canceled"), jc.CANCELLED)
        self.assertEqual(jc.normalize_status("error"), jc.FAILED)
        self.assertEqual(jc.normalize_status("pending"), jc.QUEUED)
        self.assertEqual(jc.normalize_status("weird-value"), jc.INTERRUPTED)

    def test_missing_status_is_not_a_live_job(self) -> None:
        # 空状态既不是排队也不是运行：否则损坏的记录会被当成活跃任务。
        self.assertEqual(jc.normalize_status(""), "")
        self.assertEqual(jc.normalize_status(None), "")
        self.assertFalse(jc.is_active(""))
        self.assertFalse(jc.is_terminal(""))
        self.assertFalse(jc.can_cancel(None))
        self.assertEqual(jc.status_label(None), "未知")

    def test_active_terminal_partition(self) -> None:
        for status in jc.ACTIVE_STATUSES:
            self.assertTrue(jc.is_active(status))
            self.assertFalse(jc.is_terminal(status))
            self.assertTrue(jc.can_cancel(status))
        for status in jc.TERMINAL_STATUSES:
            self.assertTrue(jc.is_terminal(status))
            self.assertFalse(jc.can_cancel(status))
        self.assertEqual(len(jc.ACTIVE_STATUSES) + len(jc.TERMINAL_STATUSES), len(jc.ALL_STATUSES))


class ErrorClassificationTests(unittest.TestCase):
    def test_auth_beats_input(self) -> None:
        info = jc.classify_error("HTTP 401: invalid api key")
        self.assertEqual(info["kind"], jc.ERROR_AUTH)
        self.assertFalse(info["retryable"])

    def test_quota_not_rate_limit(self) -> None:
        self.assertEqual(jc.classify_error("insufficient quota")["kind"], jc.ERROR_QUOTA)
        self.assertEqual(jc.classify_error("HTTP 429 too many requests")["kind"], jc.ERROR_RATE_LIMIT)

    def test_retryable_kinds(self) -> None:
        for message in (
            "Network error: Connection reset by peer",
            "read timed out",
            "HTTP 502: upstream error",
            "HTTP 429: rate limit",
        ):
            self.assertTrue(jc.classify_error(message)["retryable"], message)

    def test_non_retryable_kinds(self) -> None:
        for message in (
            "invalid api key",
            "insufficient balance",
            "size must not exceed 4096",
            "用户取消",
        ):
            self.assertFalse(jc.classify_error(message)["retryable"], message)

    def test_unknown_is_not_retried(self) -> None:
        self.assertEqual(jc.classify_error("")["kind"], jc.ERROR_UNKNOWN)
        self.assertFalse(jc.classify_error("boom?")["retryable"])
        self.assertEqual(jc.classify_error("boom?")["kind"], jc.ERROR_UNKNOWN)


class RetryPolicyTests(unittest.TestCase):
    def test_backoff_is_bounded_and_increasing(self) -> None:
        policy = jc.RetryPolicy(max_attempts=5, base_delay=4.0, max_delay=20.0, jitter=0.0)
        delays = [policy.delay_for(i) for i in range(1, 6)]
        self.assertEqual(delays[:4], [4.0, 8.0, 16.0, 20.0])
        self.assertTrue(all(d <= 20.0 for d in delays))

    def test_may_retry_boundary(self) -> None:
        policy = jc.RetryPolicy(max_attempts=3)
        self.assertTrue(policy.may_retry(1))
        self.assertTrue(policy.may_retry(2))
        self.assertFalse(policy.may_retry(3))
        self.assertFalse(policy.may_retry(9))

    def test_remote_task_blocks_automatic_retry(self) -> None:
        policy = jc.RetryPolicy(max_attempts=3)
        decision = jc.decide_retry(
            message="read timed out", attempts=1, policy=policy, remote_task_id="task_abc",
        )
        self.assertFalse(decision["can_retry"])
        self.assertTrue(decision["resumable"])
        self.assertIn("重复扣费", decision["reason"])

    def test_partial_success_blocks_retry(self) -> None:
        decision = jc.decide_retry(
            message="timeout", attempts=1, policy=jc.RetryPolicy(), succeeded=2,
        )
        self.assertFalse(decision["can_retry"])
        self.assertIn("部分成果", decision["reason"])

    def test_retry_allowed_when_safe(self) -> None:
        decision = jc.decide_retry(
            message="Network error: reset", attempts=1, policy=jc.RetryPolicy(),
        )
        self.assertTrue(decision["can_retry"])
        self.assertGreater(decision["delay_seconds"], 0)

    def test_exhausted_attempts(self) -> None:
        decision = jc.decide_retry(
            message="timeout", attempts=3, policy=jc.RetryPolicy(max_attempts=3),
        )
        self.assertFalse(decision["can_retry"])
        self.assertIn("最大重试次数", decision["reason"])


class ConcurrencyGateTests(unittest.TestCase):
    def test_per_model_cap_queues_then_releases(self) -> None:
        gate = jc.ConcurrencyGate(max_total=8, max_per_model=1, max_per_connection=8)
        release = gate.acquire("seedream-5.5", "conn-a", timeout=5)
        self.assertEqual(gate.snapshot()["by_model"], {"seedream-5.5": 1})
        with self.assertRaises(TimeoutError):
            gate.acquire("seedream-5.5", "conn-b", timeout=0.3)
        release()
        second = gate.acquire("seedream-5.5", "conn-b", timeout=5)
        second()
        self.assertEqual(gate.snapshot()["in_flight"], 0)

    def test_release_is_idempotent(self) -> None:
        gate = jc.ConcurrencyGate(max_total=2, max_per_model=2, max_per_connection=2)
        release = gate.acquire("m", "c", timeout=5)
        release()
        release()
        self.assertEqual(gate.snapshot(), {
            "limits": {"max_total": 2, "max_per_model": 2, "max_per_connection": 2},
            "in_flight": 0,
            "by_model": {},
            "by_connection": {},
            "available": 2,
        })

    def test_waiting_thread_wakes_on_release(self) -> None:
        gate = jc.ConcurrencyGate(max_total=1, max_per_model=1, max_per_connection=1)
        first = gate.acquire("m", "c", timeout=5)
        woke: list[float] = []

        def waiter() -> None:
            release = gate.acquire("m", "c", timeout=5)
            woke.append(time.monotonic())
            release()

        thread = threading.Thread(target=waiter, daemon=True)
        thread.start()
        time.sleep(0.2)
        self.assertEqual(woke, [])
        first()
        thread.join(timeout=3)
        self.assertEqual(len(woke), 1)

    def test_limits_are_sanitised(self) -> None:
        gate = jc.ConcurrencyGate()
        limits = gate.set_limits(max_total=0, max_per_model=-3, max_per_connection="bad")
        self.assertEqual(limits, {
            "max_total": jc.DEFAULT_MAX_TOTAL,
            "max_per_model": jc.DEFAULT_MAX_PER_MODEL,
            "max_per_connection": jc.DEFAULT_MAX_PER_CONNECTION,
        })


class ProcessRegistryTests(unittest.TestCase):
    def test_cancel_terminates_real_process(self) -> None:
        registry = jc.ProcessRegistry(grace=2.0)
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        registry.register("job-1", proc)
        self.assertTrue(registry.alive("job-1"))
        result = registry.cancel("job-1")
        self.assertTrue(result["found"])
        self.assertTrue(result["terminated"])
        self.assertIsNotNone(proc.poll())
        self.assertFalse(registry.alive("job-1"))

    def test_cancel_unknown_job_is_harmless(self) -> None:
        registry = jc.ProcessRegistry()
        self.assertEqual(registry.cancel("nope"), {"found": False, "terminated": False, "killed": False})


class UpstreamCancelTests(unittest.TestCase):
    def test_missing_inputs_are_not_attempted(self) -> None:
        result = jc.cancel_upstream_video("", "", "")
        self.assertFalse(result["attempted"])
        self.assertIsNone(result["supported"])

    def test_gateway_without_endpoint_reports_unsupported(self) -> None:
        calls: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - stdlib naming
                calls.append(self.path)
                body = b'{"error":"no such route"}'
                self.send_response(HTTPStatus.NOT_FOUND)
                self.send_header("Content-Type", "application/json")
                # 必须给 Content-Length：否则响应靠关闭连接定界，Windows 上客户端偶发
                # RemoteDisconnected（表现为 status=0），会让本用例假失败。
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        # 等监听真正就绪再发请求，否则偶发 "connection refused" 会让本用例假失败
        readiness_deadline = time.time() + 3.0
        while time.time() < readiness_deadline:
            try:
                with socket.create_connection(
                    ("127.0.0.1", server.server_address[1]), timeout=0.2
                ):
                    break
            except OSError:
                time.sleep(0.02)
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            result = jc.cancel_upstream_video(base, "sk-test", "task_9")
        finally:
            server.shutdown()
            server.server_close()
        self.assertTrue(result["attempted"])
        self.assertFalse(result["supported"])
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["status"], HTTPStatus.NOT_FOUND)
        self.assertEqual(calls, ["/v1/videos/task_9/cancel"])


class ProgressAndDurationTests(unittest.TestCase):
    def test_progress_from_remote_status(self) -> None:
        self.assertEqual(jc.estimate_progress({"status": "running", "remote_status": "in_progress"})["percent"], 55)
        self.assertEqual(jc.estimate_progress({"status": "completed"})["percent"], 100)
        self.assertTrue(jc.estimate_progress({"status": "queued"})["known"])

    def test_running_progress_never_reaches_100(self) -> None:
        info = jc.estimate_progress({"status": "running", "remote_status": "completed"})
        self.assertLessEqual(info["percent"], 99)

    def test_duration_prefers_start_to_completed(self) -> None:
        seconds = jc.duration_seconds({
            "status": "completed",
            "started_at": "2026-01-01T00:00:00+00:00",
            "completed_at": "2026-01-01T00:01:35+00:00",
        })
        self.assertEqual(seconds, 95)
        self.assertEqual(jc.format_duration(95), "1分35秒")
        self.assertEqual(jc.format_duration(0), "")


# --------------------------------------------------------------------------------------
# Jobs 集成：重启恢复 / 过滤 / 取消 / 重试
# --------------------------------------------------------------------------------------


class JobsStateTests(unittest.TestCase):
    def test_restart_marks_active_jobs_interrupted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private = root / ".xiaoan"
            private.mkdir(parents=True, exist_ok=True)
            (private / "job-state.json").write_text(json.dumps({
                "version": 2,
                "jobs": [
                    {"id": "aaa111", "status": "running", "created_at": "2026-01-01T00:00:00+00:00", "media_type": "image"},
                    {"id": "bbb222", "status": "queued", "created_at": "2026-01-01T00:00:00+00:00", "media_type": "video"},
                    {"id": "ccc333", "status": "completed", "created_at": "2026-01-01T00:00:00+00:00", "media_type": "image"},
                ],
            }), encoding="utf-8")
            jobs = _make_jobs(root)
            self.assertEqual(jobs.jobs["aaa111"]["status"], jc.INTERRUPTED)
            self.assertEqual(jobs.jobs["bbb222"]["status"], jc.INTERRUPTED)
            self.assertEqual(jobs.jobs["ccc333"]["status"], jc.COMPLETED)
            self.assertIn("续取", jobs.jobs["aaa111"]["error"])
            self.assertFalse(jobs.jobs["ccc333"].get("cancel_requested", False))
            self.assertFalse(jobs.has_active_jobs())

    def test_history_filters_and_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            now = "2026-01-01T00:00:00+00:00"
            jobs.jobs.update({
                "j1": {"id": "j1", "status": "completed", "media_type": "image", "model": "seedream-5.5",
                       "prompt": "窗边的绿植", "name": "绿植", "created_at": now, "updated_at": now},
                "j2": {"id": "j2", "status": "failed", "media_type": "video", "model": "sdj-2.5",
                       "prompt": "沙漠日落", "name": "日落", "created_at": now, "updated_at": now,
                       "error": "timeout", "error_kind": "timeout", "retryable": True},
                "j3": {"id": "j3", "status": "cancelled", "media_type": "image", "model": "gemini-3-pro-image-preview",
                       "prompt": "城市夜景", "name": "夜景", "created_at": now, "updated_at": now},
            })
            everything = jobs.history(limit=10)
            self.assertEqual(everything["total"], 3)
            self.assertEqual(everything["counts"]["completed"], 1)
            self.assertEqual(everything["counts"]["failed"], 1)
            self.assertEqual(everything["counts"]["cancelled"], 1)
            self.assertEqual(everything["active"], 0)

            by_status = jobs.history(limit=10, status="failed")
            self.assertEqual([item["id"] for item in by_status["items"]], ["j2"])
            self.assertEqual(by_status["items"][0]["status_label"], "失败")
            self.assertEqual(by_status["items"][0]["error_label"], "超时")

            by_media = jobs.history(limit=10, media_type="image")
            self.assertEqual({item["id"] for item in by_media["items"]}, {"j1", "j3"})

            by_keyword = jobs.history(limit=10, keyword="夜景")
            self.assertEqual([item["id"] for item in by_keyword["items"]], ["j3"])

            paged = jobs.history(limit=1, offset=1)
            self.assertEqual(len(paged["items"]), 1)
            self.assertEqual(paged["offset"], 1)

    def test_summary_exposes_task_center_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.jobs["jx"] = {
                "id": "jx", "status": "running", "media_type": "image", "model": "seedream-5.5",
                "prompt": "test", "name": "test", "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00", "attempts": 2, "max_attempts": 3,
                "queue_reason": "模型并发已达上限（2）",
                "result": {"requested": 2, "succeeded": 1},
            }
            summary = jobs._summary(jobs.jobs["jx"])
            self.assertEqual(summary["status"], jc.RUNNING)
            self.assertTrue(summary["can_cancel"])
            self.assertFalse(summary["can_retry"])
            self.assertEqual(summary["attempts"], 2)
            self.assertEqual(summary["max_attempts"], 3)
            self.assertEqual(summary["queue_reason"], "模型并发已达上限（2）")
            self.assertIn("progress", summary)
            self.assertGreater(summary["progress"]["percent"], 0)

    def test_cancel_running_job_stops_local_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            jobs.jobs["jrun"] = {
                "id": "jrun", "status": "running", "media_type": "image", "model": "seedream-5.5",
                "prompt": "test", "name": "test", "connection_id": "c1",
                "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
                "started_at": "2026-01-01T00:00:00+00:00", "progress": [], "result": {},
            }
            jobs.processes.register("jrun", proc)
            outcome = jobs.cancel("jrun")
            self.assertTrue(outcome["cancelled"])
            self.assertTrue(outcome["process"]["terminated"])
            self.assertIsNotNone(proc.poll())
            self.assertEqual(jobs.jobs["jrun"]["status"], jc.CANCELLED)
            self.assertEqual(jobs.jobs["jrun"]["error_kind"], jc.ERROR_CANCELLED)
            self.assertFalse(jobs.jobs["jrun"]["retryable"])
            self.assertIn("已取消", outcome["note"])

    def test_cancel_rejects_finished_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.jobs["jdone"] = {"id": "jdone", "status": "completed", "media_type": "image"}
            with self.assertRaises(ValueError):
                jobs.cancel("jdone")
            with self.assertRaises(ValueError):
                jobs.cancel("../../etc/passwd")
            with self.assertRaises(ValueError):
                jobs.cancel("does-not-exist")

    def test_cancel_reports_unconfirmed_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.jobs["jvid"] = {
                "id": "jvid", "status": "running", "media_type": "video", "model": "sdj-2.5",
                "prompt": "x", "name": "x", "connection_id": "c1",
                "remote_task_id": "task_777",
                "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
                "progress": [], "result": {},
            }
            outcome = jobs.cancel("jvid")
            self.assertFalse(outcome["remote"]["confirmed"])
            self.assertIn("task_777", outcome["note"])
            self.assertIn("可能仍在生成", outcome["note"])

    def test_delete_history_blocks_active_and_drops_spec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs = _make_jobs(root)
            jobs.jobs["jact"] = {"id": "jact", "status": "running", "media_type": "image"}
            with self.assertRaises(ValueError):
                jobs.delete_history("jact")
            jobs.retry_dir.mkdir(parents=True, exist_ok=True)
            spec = jobs.retry_dir / "jold.json"
            spec.write_text("{}", encoding="utf-8")
            jobs.jobs["jold"] = {"id": "jold", "status": "failed", "media_type": "image"}
            jobs.delete_history("jold")
            self.assertFalse(spec.exists())


class JobsRetryTests(unittest.TestCase):
    def test_retry_resubmits_recorded_spec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.jobs["jold"] = {
                "id": "jold", "status": "failed", "media_type": "image", "model": "seedream-5.5",
                "connection_id": "c1", "prompt": "窗边的绿植", "name": "绿植",
                "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
            }
            self.assertTrue(jobs._save_retry_spec("jold", {
                "media_type": "image", "model": "seedream-5.5", "prompt": "窗边的绿植",
                "connection_id": "c1", "count": 1,
            }))
            captured: list[dict] = []

            def fake_create(payload, request_headers=None):
                captured.append(payload)
                return {"id": "jnew", "status": "queued"}

            jobs.create = fake_create  # type: ignore[assignment]
            outcome = jobs.retry("jold")
            self.assertEqual(outcome["retried_from"], "jold")
            self.assertEqual(outcome["job"]["id"], "jnew")
            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0]["retry_of"], "jold")
            self.assertEqual(captured[0]["model"], "seedream-5.5")
            self.assertEqual(jobs.jobs["jold"]["retried_to"], "jnew")

    def test_retry_refuses_active_and_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.jobs["jr"] = {"id": "jr", "status": "running", "media_type": "image"}
            jobs.jobs["jc"] = {"id": "jc", "status": "completed", "media_type": "image"}
            with self.assertRaises(ValueError):
                jobs.retry("jr")
            with self.assertRaises(ValueError):
                jobs.retry("jc")

    def test_retry_without_spec_is_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.jobs["jlegacy"] = {"id": "jlegacy", "status": "failed", "media_type": "image"}
            with self.assertRaises(ValueError) as ctx:
                jobs.retry("jlegacy")
            self.assertIn("输入快照", str(ctx.exception))


class TaskCenterSnapshotTests(unittest.TestCase):
    def test_snapshot_lists_six_states_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs = _make_jobs(Path(tmp))
            jobs.apply_runtime_limits({"max_total": 3, "max_per_model": 1, "max_per_connection": 2})
            jobs.jobs["j1"] = {"id": "j1", "status": "running", "media_type": "image"}
            jobs.jobs["j2"] = {"id": "j2", "status": "completed", "media_type": "image"}
            snapshot = jobs.task_center_snapshot()
            self.assertEqual([entry["id"] for entry in snapshot["statuses"]], list(jc.ALL_STATUSES))
            self.assertEqual(snapshot["counts"]["running"], 1)
            self.assertEqual(snapshot["counts"]["completed"], 1)
            self.assertEqual(snapshot["concurrency"]["limits"], {
                "max_total": 3, "max_per_model": 1, "max_per_connection": 2,
            })
            self.assertEqual(snapshot["retry_policy"]["max_attempts"], jobs.retry_policy.max_attempts)
            self.assertTrue(any(kind["retryable"] for kind in snapshot["error_kinds"]))


# --------------------------------------------------------------------------------------
# HTTP 端到端：任务中心接口（新建 / 取消 / 重试 / 过滤）与 CSRF 保护
# --------------------------------------------------------------------------------------


class TaskCenterHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        from prompt_studio import (
            AppServer,
            EphemeralRefStore,
            Library,
            ManagedGallery,
            Settings,
            fallback_model_kind,
            image_mime,
            probe_connection_models,
        )
        from auth_db import AuthDB
        from user_workspace import UserWorkspaceManager
        from test_auth_and_admin import _Client

        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.root = root
        self.auth_db = AuthDB(root / "data")
        self.lib = Library(
            storage_path=root / "data" / "prompts" / "my-prompts.json",
            covers_dir=root / "data" / "prompts" / "prompt-covers",
        )
        self.ws_mgr = UserWorkspaceManager(
            self.auth_db,
            library=self.lib,
            ephemeral_refs=EphemeralRefStore(),
            gallery_factory=lambda db_, uid, out_dir: ManagedGallery(db_, uid, out_dir),
            jobs_factory=lambda gal, st, eph: Jobs(gal, st, ephemeral_refs=eph),
            probe_models_fn=probe_connection_models,
            fallback_model_kind_fn=fallback_model_kind,
            image_mime_fn=image_mime,
            search_prompts_fn=lambda k, c, l: [],
        )
        legacy_out = root / "legacy_out"
        legacy_out.mkdir(parents=True, exist_ok=True)
        legacy_settings = Settings(root / "legacy_settings.json")
        legacy_gal = Gallery(legacy_out)
        self.server = AppServer(
            ("127.0.0.1", 0),
            self.lib,
            legacy_settings,
            legacy_gal,
            Jobs(legacy_gal, legacy_settings),
            "test-token",
            {"source": "default", "locked": False, "default_path": legacy_out},
            auth_db=self.auth_db,
            workspace_manager=self.ws_mgr,
            allow_any_host=False,
        )
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = _Client(self.base_url)
        status, payload = self.client.post_json(
            "/api/auth/setup",
            {"username": "admin_task", "password": "AdminPassword#99"},
        )
        self.assertEqual(status, 201, payload)
        self.admin_id = payload["user"]["id"]
        self.ws = self.ws_mgr.for_user(self.admin_id)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _seed(self, job_id: str, **fields: object) -> None:
        job = {
            "id": job_id, "media_type": "image", "model": "seedream-5.5",
            "prompt": "窗边的绿植", "name": "绿植", "connection_id": "c1",
            "project_id": "default", "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00", "progress": [], "result": {},
        }
        job.update(fields)
        self.ws.jobs.jobs[job_id] = job
        self.ws.jobs._persist_job_state()

    def test_center_snapshot_and_filtered_listing(self) -> None:
        self._seed("h1", status="completed", result={"requested": 1, "succeeded": 1})
        self._seed("h2", status="failed", error="Network error: reset", error_kind="network")
        status, center = self.client.get_json("/api/jobs/center")
        self.assertEqual(status, 200)
        self.assertEqual([entry["id"] for entry in center["statuses"]], list(jc.ALL_STATUSES))
        self.assertEqual(center["counts"]["failed"], 1)
        self.assertIn("limits", center["concurrency"])

        status, page = self.client.get_json("/api/jobs?limit=10&status=failed")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in page["items"]], ["h2"])
        self.assertEqual(page["items"][0]["status_label"], "失败")
        self.assertEqual(page["items"][0]["error_label"], "网络中断")
        self.assertTrue(page["items"][0]["can_retry"])
        self.assertFalse(page["items"][0]["can_cancel"])

        status, bad = self.client.get_json("/api/jobs?limit=500")
        self.assertEqual(status, 400)
        self.assertIn("error", bad)

    def test_cancel_requires_csrf_and_marks_job(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self._seed("h3", status="running", started_at="2026-01-01T00:00:00+00:00")
        self.ws.jobs.processes.register("h3", proc)

        status, _ = self.client.post_json(
            "/api/jobs/h3/cancel", {"reason": "用户取消"}, include_csrf=False,
        )
        self.assertEqual(status, 403)  # CSRF 守卫必须生效

        status, result = self.client.post_json("/api/jobs/h3/cancel", {"reason": "用户取消"})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["status"], jc.CANCELLED)
        self.assertIn("已取消", result["note"])
        self.assertIsNotNone(proc.poll())

    def test_cancel_and_retry_errors_are_honest(self) -> None:
        self._seed("h4", status="completed", result={"requested": 1, "succeeded": 1})
        status, payload = self.client.post_json("/api/jobs/h4/cancel", {})
        self.assertEqual(status, 400)
        self.assertIn("无法取消", payload["error"])

        status, payload = self.client.post_json("/api/jobs/h4/retry", {})
        self.assertEqual(status, 400)
        self.assertIn("无需重试", payload["error"])

        self._seed("h5", status="failed", error="timeout", error_kind="timeout")
        status, payload = self.client.post_json("/api/jobs/h5/retry", {})
        self.assertEqual(status, 400)
        self.assertIn("输入快照", payload["error"])

        status, payload = self.client.post_json("/api/jobs/../../etc/retry", {})
        self.assertIn(status, (400, 404))

    def test_retry_accepts_recorded_spec(self) -> None:
        self._seed("h6", status="failed", error="timeout", error_kind="timeout")
        self.assertTrue(self.ws.jobs._save_retry_spec("h6", {
            "media_type": "image", "model": "seedream-5.5",
            "prompt": "窗边的绿植", "count": 1,
        }))
        captured: list[dict] = []
        self.ws.jobs.create = lambda payload, request_headers=None: (  # type: ignore[assignment]
            captured.append(payload) or {"id": "newjob", "status": "queued"}
        )
        status, payload = self.client.post_json("/api/jobs/h6/retry", {})
        self.assertEqual(status, 202, payload)
        self.assertEqual(payload["retried_from"], "h6")
        self.assertEqual(payload["job"]["id"], "newjob")
        self.assertEqual(captured[0]["retry_of"], "h6")

    def _ordinary_user(self, username="studio_member"):
        from test_auth_and_admin import _Client
        creds = {"username": username, "password": "TestMember#235"}
        status, data = self.client.post_json("/api/admin/users/create", creds)
        self.assertEqual(status, 201, data)
        client = _Client(self.base_url)
        status, data = client.post_json("/api/auth/login", creds)
        self.assertEqual(status, 200, data)
        return client, self.ws_mgr.for_user(data["user"]["id"])

    def test_atomic_submission_and_live_limit(self) -> None:
        client, ws = self._ordinary_user()
        lock = ws.storage_lock
        barrier = threading.Barrier(6, timeout=10)

        class Together:
            def __enter__(self):
                barrier.wait()
                lock.acquire()

            def __exit__(self, *args):
                lock.release()

        def create(payload, request_headers=None):
            with ws.jobs.lock:
                job = dict(payload, status="queued")
                ws.jobs.jobs[job["id"]] = job
                return job

        def submit(i):
            try:
                ws.create_job({"id": str(i), "media_type": "image" if i % 2 else "video"})
                return True
            except ValueError as exc:
                self.assertIn("上限", str(exc))
                return False

        ws.jobs.create = create
        ws.storage_lock = Together()
        with ThreadPoolExecutor(max_workers=6) as pool:
            accepted = sum(pool.map(submit, range(6)))
        ws.storage_lock = lock
        self.assertEqual(accepted, 2)
        self.assertEqual(ws.jobs.gate.limits()["max_total"], 2)
        status, _ = self.client.post_json("/api/admin/settings", {"max_user_concurrency": 1})
        self.assertEqual(status, 200)
        self.assertEqual(ws.jobs.gate.limits()["max_total"], 1)
        self.assertEqual(len(ws.jobs.jobs), 2)
        self.assertFalse(submit(8))
        self.assertEqual(self.ws.jobs.gate.limits()["max_total"], 4)
        status, _ = client.get_json("/api/jobs/center/limits?max_total=4")
        self.assertEqual(status, 403)
        self.assertEqual(ws.jobs.gate.limits()["max_total"], 1)
        for job in ws.jobs.jobs.values():
            job["status"] = "completed"
        self.assertTrue(submit(9))

    def test_ten_tasks_on_one_model_and_connection(self) -> None:
        first = self._ordinary_user("member_one")
        status, _ = self.client.post_json("/api/admin/settings", {"max_user_concurrency": 10})
        self.assertEqual(status, 200)
        accounts = [first, self._ordinary_user("member_two")]

        def fill(account):
            client, ws = account
            self.assertEqual(client.get_json("/api/jobs/center")[1]["concurrency"]["limits"], {
                "max_total": 10, "max_per_model": 10, "max_per_connection": 10,
            })

            def create(payload, request_headers=None):
                slot = ws.jobs.gate.acquire("same-model", "same-connection", timeout=0)
                self.addCleanup(slot)
                job = dict(payload, status="running")
                ws.jobs.jobs[job["id"]] = job
                return job

            ws.jobs.create = create
            for i in range(10):
                ws.create_job({"id": str(i), "media_type": "image"})

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(fill, accounts))
        for client, ws in accounts:
            self.assertEqual(client.get_json("/api/jobs/center")[1]["concurrency"]["in_flight"], 10)
            same_account = self.ws_mgr.for_user(ws.user_id)
            self.assertIs(same_account, ws)
            with self.assertRaisesRegex(ValueError, "上限"):
                same_account.create_job({"id": "extra", "media_type": "video"})
        self.assertEqual(self.ws.jobs.gate.limits(), {
            "max_total": 4, "max_per_model": 2, "max_per_connection": 2,
        })
        # Admin can now raise its own global / per-model / per-connection caps via settings API.
        status, updated = self.client.post_json("/api/admin/settings", {
            "max_job_concurrency": 12,
            "max_model_concurrency": 10,
            "max_connection_concurrency": 10,
        })
        self.assertEqual(status, 200)
        self.assertEqual(updated["max_job_concurrency"], 12)
        self.assertEqual(self.ws.jobs.gate.limits(), {
            "max_total": 12, "max_per_model": 10, "max_per_connection": 10,
        })
        # Ordinary user's concurrency limit stays independent.
        self.assertEqual(first[0].get_json("/api/jobs/center")[1]["concurrency"]["limits"], {
            "max_total": 10, "max_per_model": 10, "max_per_connection": 10,
        })

    def test_retry_shares_account_limit(self) -> None:
        client, ws = self._ordinary_user()
        self.client.post_json("/api/admin/settings", {"max_user_concurrency": 1})
        ws.jobs.jobs["video"] = {"id": "video", "status": "running", "media_type": "video"}
        ws.jobs.jobs["old"] = {"id": "old", "status": "failed", "media_type": "image"}
        self.assertTrue(ws.jobs._save_retry_spec("old", {"prompt": "tree", "count": 1}))
        ws.jobs.create = lambda payload, request_headers=None: {"id": "new", "status": "queued"}
        status, data = client.post_json("/api/jobs/old/retry", {})
        self.assertEqual(status, 400, data)
        self.assertIn("上限", data["error"])
        self.assertNotIn("retried_to", ws.jobs.jobs["old"])
        ws.jobs.jobs["video"]["status"] = "completed"
        self.assertEqual(client.post_json("/api/jobs/old/retry", {})[0], 202)

    def test_batch_poll_only_changed_jobs(self) -> None:
        self._seed("one", status="running")
        self._seed("two", status="queued", media_type="video")
        url = "/api/jobs/poll?ids="
        status, first = self.client.get_json(url + "one,two")
        self.assertEqual(status, 200, first)
        self.assertEqual([j["id"] for j in first["items"]], ["one", "two"])
        query = url + ",".join(f"{k}:{v}" for k, v in first["versions"].items())
        self.assertEqual(self.client.get_json(query)[1]["items"], [])
        self.ws.jobs.jobs["one"]["result"] = {"images": [{"url": "/a", "output": "/tmp/a.png"}]}
        changed = self.client.get_json(query)[1]["items"]
        self.assertEqual([j["id"] for j in changed], ["one"])
        self.assertEqual(changed[0]["result"]["images"][0]["output"], "a.png")
        self.ws.jobs.jobs["one"].update(status="completed")
        self.ws.jobs.jobs["two"].update(status="running", progress=["progress=32%"])
        self.assertEqual([j["status"] for j in self.client.get_json(query)[1]["items"]], ["completed", "running"])
        video_query = url + "two:" + self.client.get_json(url + "two")[1]["versions"]["two"]
        self.ws.jobs.jobs["two"]["progress"].append("progress=32% elapsed=10s")
        self.assertEqual(self.client.get_json(video_query)[1]["items"], [])
        self.ws.jobs.jobs["two"]["progress"].append("progress=73% elapsed=20s")
        self.assertEqual(self.client.get_json(video_query)[1]["items"][0]["id"], "two")
        self.ws.jobs.jobs["two"]["saving"] = True
        saving = self.client.get_json(url + "two")[1]
        self.ws.jobs.jobs["two"].update(status="failed", saving=False, save_failed=True)
        failed = self.client.get_json(url + "two:" + saving["versions"]["two"])[1]
        self.assertTrue(failed["items"][0]["save_failed"])
        self.assertEqual(self.client.get_json(url + "one:invalid")[0], 400)
        self.assertEqual(self.client.get_json(url + ",".join(["one"] * 51))[0], 400)
        client, _ = self._ordinary_user()
        self.assertEqual(client.get_json(url + "one,two")[1], {"items": [], "versions": {}})

    def test_concurrency_limits_endpoint(self) -> None:
        status, payload = self.client.get_json(
            "/api/jobs/center/limits?max_total=3&max_per_model=1&max_per_connection=2"
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["limits"], {
            "max_total": 3, "max_per_model": 1, "max_per_connection": 2,
        })
        self.assertEqual(self.ws.jobs.gate.limits()["max_per_model"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
