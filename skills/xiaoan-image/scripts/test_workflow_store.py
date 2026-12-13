"""阶段 2「可视化创作工作流」测试：步骤派生、执行、跳过、重试、模板与 HTTP 契约。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import job_center as jc  # noqa: E402
import workflow_store as wf  # noqa: E402


class _FakeGallery:
    def __init__(self, root: Path) -> None:
        self.private_dir = root
        self.output_dir = root
        self.archived: list[tuple[list[str], str]] = []

    def get_asset(self, asset_id: str):
        return {"id": asset_id, "url": f"/api/gallery/image/{asset_id}"}

    def action(self, payload: dict) -> dict:
        self.archived.append((list(payload.get("ids") or []), str(payload.get("project_id"))))
        return {"action": "move_project", "affected": len(payload.get("ids") or []), "project_id": payload.get("project_id")}

    def active_project_id(self) -> str:
        return "default"


class _Harness:
    """Store wired to fake jobs so step transitions can be driven deterministically."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.jobs: dict[str, dict] = {}
        self.created: list[dict] = []
        self.gallery = _FakeGallery(root)
        self.store = wf.WorkflowStore(
            self.gallery,
            job_lookup=self._lookup,
            create_job=self._create,
            asset_lookup=self.gallery.get_asset,
            archive_assets=lambda ids, project_id: self.gallery.action(
                {"action": "move_project", "ids": list(ids), "project_id": project_id}
            ),
            active_project_id=self.gallery.active_project_id,
        )

    def _lookup(self, job_id: str):
        return self.jobs.get(job_id)

    def _create(self, payload: dict) -> dict:
        job_id = f"job{len(self.jobs) + 1}"
        job = {
            "id": job_id,
            "status": jc.QUEUED,
            "media_type": payload.get("media_type"),
            "model": payload.get("model"),
            "workflow_id": payload.get("workflow_id"),
            "workflow_step": payload.get("workflow_step"),
            "result": {"requested": payload.get("count") or 1, "succeeded": 0},
        }
        self.jobs[job_id] = job
        self.created.append(payload)
        return dict(job)

    def finish(self, job_id: str, status: str = jc.COMPLETED, succeeded: int = 1) -> None:
        self.jobs[job_id]["status"] = status
        self.jobs[job_id]["result"] = {**self.jobs[job_id]["result"], "succeeded": succeeded}


def _steps(detail: dict) -> dict[str, dict]:
    return {step["id"]: step for step in detail["steps"]}


class WorkflowSpineTests(unittest.TestCase):
    def test_create_from_prompt_marks_first_step_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            detail = h.store.create({"prompt": "窗边的绿植", "title": "绿植海报"})
            self.assertEqual(detail["title"], "绿植海报")
            steps = _steps(detail)
            self.assertEqual(steps["prompt"]["status"], jc.COMPLETED)
            self.assertEqual(steps["generate"]["status"], wf.PENDING)
            self.assertEqual(steps["generate"]["locked"], False)
            self.assertEqual(steps["select"]["locked"], True)
            self.assertEqual(detail["next_step_id"], "generate")
            self.assertEqual(detail["source"]["type"], "scratch")

    def test_generate_step_dispatches_through_task_center(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "窗边的绿植"})
            detail = h.store.run_step(created["id"], "generate", {
                "model": "seedream-5.5", "size": "1024x1024", "count": 2,
            })
            self.assertEqual(len(h.created), 1)
            payload = h.created[0]
            self.assertEqual(payload["media_type"], "image")
            self.assertEqual(payload["model"], "seedream-5.5")
            self.assertEqual(payload["count"], 2)
            self.assertEqual(payload["workflow_id"], created["id"])
            self.assertEqual(payload["workflow_step"], "generate")
            steps = _steps(detail)
            self.assertEqual(steps["generate"]["status"], jc.QUEUED)
            self.assertEqual(steps["generate"]["job_ids"], ["job1"])
            self.assertEqual(steps["generate"]["attempts"], 1)
            self.assertEqual(detail["created_job"]["id"], "job1")

    def test_step_status_follows_task_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.jobs["job1"]["status"] = jc.RUNNING
            self.assertEqual(_steps(h.store.get(created["id"]))["generate"]["status"], jc.RUNNING)
            h.finish("job1")
            detail = h.store.get(created["id"])
            self.assertEqual(_steps(detail)["generate"]["status"], jc.COMPLETED)
            self.assertEqual(detail["next_step_id"], "select")

    def test_failed_task_blocks_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.finish("job1", status=jc.FAILED)
            detail = h.store.get(created["id"])
            self.assertEqual(_steps(detail)["generate"]["status"], jc.FAILED)
            self.assertEqual(detail["state"], "blocked")
            self.assertEqual(detail["state_label"], "受阻")

    def test_missing_job_marks_interrupted_not_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.jobs.pop("job1")
            detail = h.store.get(created["id"])
            self.assertEqual(_steps(detail)["generate"]["status"], jc.INTERRUPTED)

    def test_prerequisite_gate_blocks_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            with self.assertRaises(ValueError) as ctx:
                h.store.run_step(created["id"], "archive", {})
            self.assertIn("前置步骤尚未完成", str(ctx.exception))

    def test_select_requires_assets_then_archives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.finish("job1")
            with self.assertRaises(ValueError) as ctx:
                h.store.run_step(created["id"], "select", {})
            self.assertIn("挑选", str(ctx.exception))

            updated = h.store.update(created["id"], {"asset_ids": ["a1", "a2"]})
            self.assertEqual(_steps(updated)["select"]["status"], jc.COMPLETED)
            archived = h.store.run_step(created["id"], "archive", {"project_id": "summer"})
            self.assertEqual(h.gallery.archived, [(["a1", "a2"], "summer")])
            self.assertEqual(_steps(archived)["archive"]["status"], jc.COMPLETED)
            self.assertIn("已归档 2 件", _steps(archived)["archive"]["note"])

    def test_video_step_optional_and_skippable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.finish("job1")
            h.store.update(created["id"], {"asset_ids": ["a1"]})
            detail = h.store.run_step(created["id"], "video", {
                "model": "seedance2.5", "resolution": "720p", "seconds": 5,
                "reference_asset_ids": ["a1"],
            })
            video_payload = h.created[1]
            self.assertEqual(video_payload["media_type"], "video")
            self.assertEqual(video_payload["reference_asset_ids"], ["a1"])
            self.assertEqual(_steps(detail)["video"]["status"], jc.QUEUED)

            skipped = h.store.skip_step(created["id"], "video")
            self.assertEqual(_steps(skipped)["video"]["status"], wf.SKIPPED)

    def test_required_step_cannot_be_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            with self.assertRaises(ValueError):
                h.store.skip_step(created["id"], "archive")

    def test_retry_step_reissues_only_that_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.finish("job1", status=jc.FAILED)
            detail = h.store.retry_step(created["id"], "generate", {"model": "seedream-5.5"})
            self.assertEqual(len(h.created), 2)
            steps = _steps(detail)
            self.assertEqual(len(steps["generate"]["job_ids"]), 2)
            self.assertEqual(steps["generate"]["attempts"], 2)
            self.assertEqual(steps["generate"]["status"], jc.QUEUED)
            # 只有 generate 被重发，其它步骤原样保留
            self.assertEqual(steps["prompt"]["status"], jc.COMPLETED)

    def test_retry_rejected_while_task_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.jobs["job1"]["status"] = jc.RUNNING
            with self.assertRaises(ValueError) as ctx:
                h.store.retry_step(created["id"], "generate", {})
            self.assertIn("仍在执行中", str(ctx.exception))

    def test_run_rejected_while_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.jobs["job1"]["status"] = jc.RUNNING
            with self.assertRaises(ValueError) as ctx:
                h.store.run_step(created["id"], "generate", {})
            self.assertIn("正在执行中", str(ctx.exception))


class WorkflowTemplateTests(unittest.TestCase):
    def test_duplicate_keeps_inputs_clears_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5", "count": 3})
            h.finish("job1")
            h.store.update(created["id"], {"asset_ids": ["a1"]})
            copy = h.store.duplicate(created["id"])
            steps = _steps(copy)
            self.assertNotEqual(copy["id"], created["id"])
            self.assertTrue(copy["title"].endswith("副本"))
            self.assertEqual(steps["generate"]["input"]["count"], 3)
            self.assertEqual(steps["generate"]["job_ids"], [])
            self.assertEqual(steps["select"]["asset_ids"], [])
            self.assertEqual(steps["generate"]["status"], wf.PENDING)

    def test_save_template_and_create_from_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "夏日橘猫"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5", "size": "2K", "count": 4})
            template = h.store.save_template(created["id"], {"title": "夏日模板"})
            self.assertEqual(template["title"], "夏日模板")
            self.assertIn("generate", template["inputs"])

            snapshot = h.store.snapshot()
            self.assertEqual(len(snapshot["templates"]), 1)

            from_template = h.store.create({"template_id": template["id"]})
            steps = _steps(from_template)
            self.assertEqual(steps["generate"]["input"]["size"], "2K")
            self.assertEqual(steps["generate"]["input"]["count"], 4)
            self.assertEqual(from_template["source"]["type"], "template")

            removed = h.store.delete_template(template["id"])
            self.assertTrue(removed["deleted"])
            self.assertEqual(h.store.snapshot()["templates"], [])


class WorkflowPersistenceTests(unittest.TestCase):
    def test_state_survives_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            h = _Harness(root)
            created = h.store.create({"prompt": "持久化测试", "title": "流程A"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.finish("job1")

            reloaded = wf.WorkflowStore(
                h.gallery,
                job_lookup=h._lookup,
                create_job=h._create,
                asset_lookup=h.gallery.get_asset,
                archive_assets=h.gallery.action,
            )
            detail = reloaded.get(created["id"])
            self.assertEqual(detail["title"], "流程A")
            self.assertEqual(_steps(detail)["generate"]["status"], jc.COMPLETED)
            self.assertEqual(reloaded.snapshot()["active_id"], created["id"])

    def test_delete_switches_active_and_errors_are_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            first = h.store.create({"prompt": "一"})
            second = h.store.create({"prompt": "二"})
            self.assertEqual(h.store.snapshot()["active_id"], second["id"])
            h.store.delete(second["id"])
            snapshot = h.store.snapshot()
            self.assertEqual(snapshot["active_id"], first["id"])
            self.assertEqual(len(snapshot["items"]), 1)
            with self.assertRaises(ValueError):
                h.store.get(second["id"])
            with self.assertRaises(ValueError):
                h.store.get("../../etc/passwd")

    def test_snapshot_summary_shape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "摘要测试", "title": "摘要"})
            h.store.run_step(created["id"], "generate", {"model": "seedream-5.5"})
            h.finish("job1")
            h.store.update(created["id"], {"asset_ids": ["a1"]})
            snapshot = h.store.snapshot()
            item = snapshot["items"][0]
            self.assertEqual(item["id"], created["id"])
            self.assertEqual(item["completed_steps"], 3)  # prompt + generate + select
            self.assertEqual(item["step_count"], 5)
            self.assertEqual(item["next_step_id"], "video")
            self.assertTrue(item["cover_url"])
            self.assertEqual([step["id"] for step in snapshot["step_defs"]],
                             ["prompt", "generate", "select", "video", "archive"])

    def test_update_rejects_unknown_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            created = h.store.create({"prompt": "测试"})
            with self.assertRaises(ValueError):
                h.store.update(created["id"], {"steps": {"nope": {"model": "x"}}})


class WorkflowHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        from prompt_studio import (
            AppServer,
            EphemeralRefStore,
            Library,
            ManagedGallery,
            Settings,
            fallback_model_kind,
            Gallery,
            image_mime,
            Jobs,
            probe_connection_models,
        )
        from auth_db import AuthDB
        from user_workspace import UserWorkspaceManager
        from test_auth_and_admin import _Client

        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.auth_db = AuthDB(root / "data")
        lib = Library(
            storage_path=root / "data" / "prompts" / "my-prompts.json",
            covers_dir=root / "data" / "prompts" / "prompt-covers",
        )
        ws_mgr = UserWorkspaceManager(
            self.auth_db,
            library=lib,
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
            lib,
            legacy_settings,
            legacy_gal,
            Jobs(legacy_gal, legacy_settings),
            "test-token",
            {"source": "default", "locked": False, "default_path": legacy_out},
            auth_db=self.auth_db,
            workspace_manager=ws_mgr,
            allow_any_host=False,
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = _Client(f"http://127.0.0.1:{self.server.server_address[1]}")
        status, payload = self.client.post_json(
            "/api/auth/setup", {"username": "admin_wf", "password": "AdminPassword#99"}
        )
        self.assertEqual(status, 201, payload)
        self.ws = ws_mgr.for_user(payload["user"]["id"])
        # 用假 Job 替换真实上游调用，保持 HTTP 契约可测。
        self.created: list[dict] = []

        def fake_create(job_payload, request_headers=None):
            job_id = f"job{len(self.created) + 1}"
            self.created.append(job_payload)
            job = {
                "id": job_id, "status": jc.QUEUED, "media_type": job_payload.get("media_type"),
                "model": job_payload.get("model"), "prompt": job_payload.get("prompt"),
                "name": "wf", "connection_id": "c1", "project_id": "default",
                "workflow_id": job_payload.get("workflow_id"),
                "workflow_step": job_payload.get("workflow_step"),
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
                "progress": [], "result": {"requested": 1, "succeeded": 0},
            }
            self.ws.jobs.jobs[job_id] = job
            return dict(job)

        self.ws.jobs.create = fake_create  # type: ignore[assignment]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def test_workflow_end_to_end_over_http(self) -> None:
        status, snapshot = self.client.get_json("/api/workflows")
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["items"], [])
        self.assertEqual(len(snapshot["step_defs"]), 5)

        status, created = self.client.post_json("/api/workflows", {"prompt": "窗边的绿植", "title": "绿植"})
        self.assertEqual(status, 201, created)
        wf_id = created["id"]

        # 无 CSRF 的写操作必须被拒绝
        status, _ = self.client.post_json(
            f"/api/workflows/{wf_id}/steps/generate/run", {}, include_csrf=False
        )
        self.assertEqual(status, 403)

        status, detail = self.client.post_json(
            f"/api/workflows/{wf_id}/steps/generate/run",
            {"model": "seedream-5.5", "size": "1024x1024", "count": 1},
        )
        self.assertEqual(status, 202, detail)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(detail["created_job"]["id"], "job1")

        status, fetched = self.client.get_json(f"/api/workflows/{wf_id}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["id"], wf_id)

        # 步骤在执行中时重复触发必须报错
        self.ws.jobs.jobs["job1"]["status"] = jc.RUNNING
        status, err = self.client.post_json(f"/api/workflows/{wf_id}/steps/generate/run", {})
        self.assertEqual(status, 400)
        self.assertIn("正在执行中", err["error"])

        self.ws.jobs.jobs["job1"]["status"] = jc.COMPLETED
        self.ws.jobs.jobs["job1"]["result"] = {"requested": 1, "succeeded": 1}

        status, updated = self.client.post_json(f"/api/workflows/{wf_id}/update", {"asset_ids": ["asset-1"]})
        self.assertEqual(status, 200)
        self.assertEqual(updated["next_step_id"], "video")

        status, skipped = self.client.post_json(f"/api/workflows/{wf_id}/steps/video/skip", {})
        self.assertEqual(status, 200)
        self.assertEqual(
            next(step for step in skipped["steps"] if step["id"] == "video")["status"], wf.SKIPPED
        )

        status, duplicated = self.client.post_json(f"/api/workflows/{wf_id}/duplicate", {})
        self.assertEqual(status, 200)
        self.assertNotEqual(duplicated["id"], wf_id)

        status, template = self.client.post_json(f"/api/workflows/{wf_id}/template", {"title": "模板"})
        self.assertEqual(status, 200)
        self.assertEqual(template["title"], "模板")

        status, listed = self.client.get_json("/api/workflows")
        self.assertEqual(status, 200)
        self.assertEqual(len(listed["items"]), 2)

        status, deleted = self.client.post_json(f"/api/workflows/{duplicated['id']}/delete", {})
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])

        status, _ = self.client.get_json("/api/workflows/wf_does_not_exist")
        self.assertEqual(status, 404)

    def test_unknown_step_and_missing_workflow(self) -> None:
        status, created = self.client.post_json("/api/workflows", {"prompt": "x"})
        wf_id = created["id"]
        status, err = self.client.post_json(f"/api/workflows/{wf_id}/steps/nope/run", {})
        self.assertEqual(status, 400)
        self.assertIn("未知的流程步骤", err["error"])
        status, err = self.client.post_json("/api/workflows/wf_missing/update", {"title": "x"})
        self.assertEqual(status, 400)
        self.assertIn("流程不存在", err["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
