"""Step-based creation workflow for XiaoAn Studio (二开路线图 阶段 2).

A workflow is the visible spine 提示词 → 生图 → 挑选 → 转视频 → 归档.

Design rules that keep this honest and cheap to reason about:

* A step stores **inputs and references only**. Its status is always *derived* from the
  task-center jobs it points at, so a workflow can never claim a result the tasks did
  not actually reach.
* Steps never duplicate job state; they hold ``job_ids`` and the task center stays the
  single source of truth.
* Everything is one small JSON file per workspace, written atomically, exactly like the
  other per-workspace stores in this project.
* Execution is delegated: the store asks the caller to create a job, so quota checks,
  concurrency gating, retries and cancellation all stay in the task center.

The module depends only on ``job_center`` and the standard library.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import job_center

STATE_VERSION = 1
MAX_WORKFLOWS = 100
MAX_TEMPLATES = 40

# Step statuses extend the task-center vocabulary with two workflow-only values.
PENDING = "pending"
SKIPPED = "skipped"
STEP_STATUSES = (PENDING, *job_center.ALL_STATUSES, SKIPPED)

STEP_LABELS: dict[str, str] = {
    PENDING: "未开始",
    SKIPPED: "已跳过",
    **job_center.STATUS_LABELS,
}

#: The fixed MVP spine. ``video`` is optional; ``archive`` needs a selection only.
STEP_DEFS: tuple[dict[str, Any], ...] = (
    {
        "id": "prompt",
        "kind": "prompt",
        "title": "提示词",
        "description": "确定创作方向：直接输入，或选择一个提示词模板",
        "prerequisites": (),
        "optional": False,
    },
    {
        "id": "generate",
        "kind": "generate",
        "title": "生图",
        "description": "按参数批量生成候选图",
        "prerequisites": ("prompt",),
        "optional": False,
    },
    {
        "id": "select",
        "kind": "select",
        "title": "挑选",
        "description": "从生成结果中选定要继续使用的作品",
        "prerequisites": ("generate",),
        "optional": False,
    },
    {
        "id": "video",
        "kind": "video",
        "title": "转视频",
        "description": "用选中作品作为参考生成视频（可跳过）",
        "prerequisites": ("select",),
        "optional": True,
    },
    {
        "id": "archive",
        "kind": "archive",
        "title": "归档",
        "description": "把成品归入项目，形成可追溯的成品集",
        "prerequisites": ("select",),
        "optional": False,
    },
)

_STEP_BY_ID = {item["id"]: item for item in STEP_DEFS}

WORKFLOW_STATES = ("draft", "in_progress", "blocked", "completed")
WORKFLOW_STATE_LABELS = {
    "draft": "草稿",
    "in_progress": "进行中",
    "blocked": "受阻",
    "completed": "已完成",
}

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_ASSET_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean(value: object) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def clean_multiline(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _safe_id(value: object, pattern: re.Pattern[str] = _ID_RE) -> str:
    token = clean(value)
    if not pattern.match(token):
        raise ValueError("无效的标识")
    return token


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _default_step(definition: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": definition["id"],
        "kind": definition["kind"],
        "status": PENDING,
        "input": {},
        "job_ids": [],
        "asset_ids": [],
        "attempts": 0,
        "started_at": "",
        "completed_at": "",
        "error": "",
        "note": "",
    }


def new_steps() -> list[dict[str, Any]]:
    return [_default_step(definition) for definition in STEP_DEFS]


def step_definition(step_id: str) -> dict[str, Any]:
    definition = _STEP_BY_ID.get(str(step_id or "").strip())
    if definition is None:
        raise ValueError(f"未知的流程步骤：{step_id}")
    return definition


def step_label(status: object) -> str:
    return STEP_LABELS.get(str(status or ""), "未知")


def _derive_job_step(step: dict[str, Any], jobs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Aggregate the linked jobs into one step status + live progress."""
    job_ids = [jid for jid in (step.get("job_ids") or []) if isinstance(jid, str) and jid]
    if not job_ids:
        return {"status": PENDING, "progress": 0, "job_count": 0, "succeeded": 0, "failed": 0}
    statuses: list[str] = []
    succeeded = 0
    failed = 0
    percents: list[int] = []
    for jid in job_ids:
        job = jobs.get(jid)
        if job is None:
            # 任务记录已不可见（被清理或属于更早的进程），如实标成中断。
            statuses.append(job_center.INTERRUPTED)
            continue
        statuses.append(job_center.normalize_status(job.get("status")) or job_center.QUEUED)
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        succeeded += int(result.get("succeeded") or 0)
        failed += int(result.get("failed") or 0)
        percents.append(int(job_center.estimate_progress(job).get("percent") or 0))

    if any(status == job_center.RUNNING for status in statuses):
        aggregated = job_center.RUNNING
    elif any(status == job_center.QUEUED for status in statuses):
        aggregated = job_center.QUEUED
    elif all(status == job_center.COMPLETED for status in statuses):
        aggregated = job_center.COMPLETED
    elif any(status == job_center.FAILED for status in statuses):
        aggregated = job_center.FAILED
    elif any(status == job_center.INTERRUPTED for status in statuses):
        aggregated = job_center.INTERRUPTED
    elif any(status == job_center.CANCELLED for status in statuses):
        aggregated = job_center.CANCELLED
    else:
        aggregated = job_center.COMPLETED
    return {
        "status": aggregated,
        "progress": min(percents) if percents else 0,
        "job_count": len(job_ids),
        "succeeded": succeeded,
        "failed": failed,
    }


def _derive_simple_step(step: dict[str, Any]) -> dict[str, Any]:
    """``prompt`` / ``select`` / ``archive`` steps derive from their own records."""
    stored = str(step.get("status") or "")
    if stored == SKIPPED:
        return {"status": SKIPPED, "progress": 100, "job_count": 0, "succeeded": 0, "failed": 0}
    kind = step.get("kind")
    payload = step.get("input") if isinstance(step.get("input"), dict) else {}
    if kind == "prompt":
        done = bool(clean_multiline(payload.get("prompt")))
    elif kind == "select":
        done = bool(step.get("asset_ids"))
    elif kind == "archive":
        done = bool(payload.get("archived_at"))
    else:
        done = stored == job_center.COMPLETED
    return {
        "status": job_center.COMPLETED if done else PENDING,
        "progress": 100 if done else 0,
        "job_count": 0,
        "succeeded": 0,
        "failed": 0,
    }


def _workflow_state(steps: list[dict[str, Any]]) -> str:
    required = [step for step in steps if not _STEP_BY_ID[step["id"]]["optional"]]
    if any(step["status"] == job_center.FAILED and not _STEP_BY_ID[step["id"]]["optional"] for step in steps):
        return "blocked"
    if any(step["status"] in {job_center.RUNNING, job_center.QUEUED} for step in steps):
        return "in_progress"
    if required and all(step["status"] in {job_center.COMPLETED, SKIPPED} for step in required):
        optional_done = all(
            step["status"] in {job_center.COMPLETED, SKIPPED}
            for step in steps
            if _STEP_BY_ID[step["id"]]["optional"]
        )
        return "completed" if optional_done else "in_progress"
    if all(step["status"] == PENDING for step in steps):
        return "draft"
    return "in_progress"


class WorkflowStore:
    """Per-workspace workflow persistence and step execution."""

    def __init__(
        self,
        gallery: Any,
        *,
        job_lookup: Callable[[str], dict[str, Any] | None],
        create_job: Callable[[dict[str, Any]], dict[str, Any]],
        asset_lookup: Callable[[str], dict[str, Any] | None] | None = None,
        archive_assets: Callable[[list[str], str], dict[str, Any]] | None = None,
        active_project_id: Callable[[], str] | None = None,
    ) -> None:
        self.gallery = gallery
        self.job_lookup = job_lookup
        self.create_job = create_job
        self.asset_lookup = asset_lookup
        self.archive_assets = archive_assets
        self.active_project_id = active_project_id or (lambda: "default")
        self.path = Path(getattr(gallery, "private_dir", Path("."))) / "workflows.json"
        self._cache: dict[str, Any] | None = None

    # -- persistence ---------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        if self._cache is not None:
            return self._cache
        state: dict[str, Any] = {"version": STATE_VERSION, "active_id": "", "workflows": [], "templates": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._cache = state
            return state
        if isinstance(raw, dict):
            workflows = raw.get("workflows")
            templates = raw.get("templates")
            if isinstance(workflows, list):
                state["workflows"] = [
                    item for item in workflows if isinstance(item, dict) and _ID_RE.match(clean(item.get("id")))
                ]
            if isinstance(templates, list):
                state["templates"] = [
                    item for item in templates if isinstance(item, dict) and _ID_RE.match(clean(item.get("id")))
                ]
            active = clean(raw.get("active_id"))
            if _ID_RE.match(active):
                state["active_id"] = active
        self._cache = state
        return state

    def _save(self, state: dict[str, Any]) -> None:
        state["workflows"] = state["workflows"][-MAX_WORKFLOWS:]
        state["templates"] = state["templates"][-MAX_TEMPLATES:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self.path)
        self._cache = state

    # -- derivation ----------------------------------------------------------------
    def _jobs_by_id(self, job_ids: set[str]) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for jid in job_ids:
            try:
                job = self.job_lookup(jid)
            except Exception:  # noqa: BLE001 - a missing job must not break the listing
                job = None
            if isinstance(job, dict):
                found[jid] = job
        return found

    def _workflow_job_ids(self, workflow: dict[str, Any]) -> set[str]:
        return {
            jid
            for step in workflow.get("steps") or []
            if isinstance(step, dict)
            for jid in (step.get("job_ids") or [])
            if isinstance(jid, str) and jid
        }

    def _decorate(self, workflow: dict[str, Any], jobs: dict[str, dict[str, Any]]) -> dict[str, Any]:
        steps = workflow.get("steps") if isinstance(workflow.get("steps"), list) else []
        decorated: list[dict[str, Any]] = []
        completed: set[str] = set()
        for raw in steps:
            step = raw if isinstance(raw, dict) else {}
            definition = _STEP_BY_ID.get(clean(step.get("id")))
            if definition is None:
                continue
            if clean(step.get("status")) == SKIPPED:
                # 跳过是用户显式决定，优先于任何任务推导。
                derived = {"status": SKIPPED, "progress": 100, "job_count": 0, "succeeded": 0, "failed": 0}
            elif definition["kind"] in {"generate", "video"}:
                derived = _derive_job_step(step, jobs)
            else:
                derived = _derive_simple_step(step)
            status = derived["status"]
            prerequisites = definition["prerequisites"]
            locked = any(requirement not in completed for requirement in prerequisites)
            entry = {
                "id": definition["id"],
                "kind": definition["kind"],
                "title": definition["title"],
                "description": definition["description"],
                "optional": definition["optional"],
                "status": status,
                "status_label": step_label(status),
                "locked": locked and status == PENDING,
                "progress": derived["progress"],
                "job_ids": [jid for jid in (step.get("job_ids") or []) if jid],
                "asset_ids": [aid for aid in (step.get("asset_ids") or []) if aid],
                "input": step.get("input") if isinstance(step.get("input"), dict) else {},
                "attempts": int(step.get("attempts") or 0),
                "started_at": clean(step.get("started_at")),
                "completed_at": clean(step.get("completed_at")),
                "error": clean(step.get("error"))[:400],
                "note": clean(step.get("note"))[:200],
                "job_count": derived["job_count"],
                "succeeded": derived["succeeded"],
                "failed": derived["failed"],
            }
            if status in {job_center.COMPLETED, SKIPPED}:
                completed.add(definition["id"])
            decorated.append(entry)
        state = _workflow_state(decorated)
        next_step = next(
            (
                entry["id"]
                for entry in decorated
                if not entry["locked"] and entry["status"] in {PENDING, job_center.FAILED}
            ),
            "",
        )
        return {
            "id": workflow["id"],
            "title": clean(workflow.get("title")) or "未命名流程",
            "state": state,
            "state_label": WORKFLOW_STATE_LABELS[state],
            "created_at": clean(workflow.get("created_at")),
            "updated_at": clean(workflow.get("updated_at")),
            "project_id": clean(workflow.get("project_id")) or "default",
            "source": workflow.get("source") if isinstance(workflow.get("source"), dict) else {},
            "steps": decorated,
            "next_step_id": next_step,
            "prompt": clean_multiline((workflow.get("source") or {}).get("prompt")),
        }

    def _summary(self, decorated: dict[str, Any], thumbnails: dict[str, str]) -> dict[str, Any]:
        done = sum(1 for step in decorated["steps"] if step["status"] in {job_center.COMPLETED, SKIPPED})
        cover = ""
        for step in decorated["steps"]:
            for asset_id in step.get("asset_ids") or []:
                if thumbnails.get(asset_id):
                    cover = thumbnails[asset_id]
                    break
            if cover:
                break
        return {
            "id": decorated["id"],
            "title": decorated["title"],
            "state": decorated["state"],
            "state_label": decorated["state_label"],
            "created_at": decorated["created_at"],
            "updated_at": decorated["updated_at"],
            "project_id": decorated["project_id"],
            "prompt": decorated["prompt"][:140],
            "cover_url": cover,
            "next_step_id": decorated["next_step_id"],
            "step_count": len(decorated["steps"]),
            "completed_steps": done,
            "steps": [
                {
                    "id": step["id"],
                    "title": step["title"],
                    "status": step["status"],
                    "status_label": step["status_label"],
                }
                for step in decorated["steps"]
            ],
        }

    def _all_job_ids(self, state: dict[str, Any]) -> set[str]:
        ids: set[str] = set()
        for workflow in state["workflows"]:
            for step in workflow.get("steps") or []:
                for jid in step.get("job_ids") or []:
                    if isinstance(jid, str) and jid:
                        ids.add(jid)
        return ids

    def _thumbnails(self, asset_ids: set[str]) -> dict[str, str]:
        if self.asset_lookup is None:
            return {}
        found: dict[str, str] = {}
        for asset_id in asset_ids:
            try:
                asset = self.asset_lookup(asset_id)
            except Exception:  # noqa: BLE001
                asset = None
            if isinstance(asset, dict):
                url = clean(asset.get("url")) or clean(asset.get("thumbnail_url"))
                if url:
                    found[asset_id] = url
        return found

    # -- public API ----------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        state = self._load()
        jobs = self._jobs_by_id(self._all_job_ids(state))
        asset_ids: set[str] = set()
        decorated_items: list[dict[str, Any]] = []
        for workflow in state["workflows"]:
            decorated = self._decorate(workflow, jobs)
            decorated_items.append(decorated)
            for step in decorated["steps"]:
                asset_ids.update(step.get("asset_ids") or [])
        thumbnails = self._thumbnails(asset_ids)
        items = [self._summary(item, thumbnails) for item in decorated_items]
        items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
        return {
            "active_id": clean(state.get("active_id")),
            "items": items,
            "templates": [self._template_view(item) for item in state["templates"]],
            "step_defs": [
                {
                    "id": definition["id"],
                    "kind": definition["kind"],
                    "title": definition["title"],
                    "description": definition["description"],
                    "optional": definition["optional"],
                    "prerequisites": list(definition["prerequisites"]),
                }
                for definition in STEP_DEFS
            ],
        }

    def _template_view(self, template: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": clean(template.get("id")),
            "title": clean(template.get("title")) or "未命名模板",
            "created_at": clean(template.get("created_at")),
            "prompt": clean_multiline(template.get("prompt")),
            "steps": len(template.get("inputs") or {}),
            "inputs": template.get("inputs") if isinstance(template.get("inputs"), dict) else {},
        }

    def _find(self, state: dict[str, Any], workflow_id: str) -> dict[str, Any]:
        target = _safe_id(workflow_id)
        for workflow in state["workflows"]:
            if workflow.get("id") == target:
                return workflow
        raise ValueError("流程不存在")

    def get(self, workflow_id: str) -> dict[str, Any]:
        state = self._load()
        workflow = self._find(state, workflow_id)
        job_ids = {
            jid
            for step in workflow.get("steps") or []
            for jid in (step.get("job_ids") or [])
            if isinstance(jid, str) and jid
        }
        decorated = self._decorate(workflow, self._jobs_by_id(job_ids))
        asset_ids = {
            aid for step in decorated["steps"] for aid in (step.get("asset_ids") or [])
        }
        decorated["cover_url"] = next(iter(self._thumbnails(asset_ids).values()), "")
        return decorated

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        state = self._load()
        title = clean(payload.get("title"))[:60]
        prompt = clean_multiline(payload.get("prompt"))
        source: dict[str, Any] = {"type": "scratch", "prompt": prompt}
        steps = new_steps()
        template_id = clean(payload.get("template_id"))
        inputs: dict[str, Any] = {}
        if template_id:
            template = next(
                (item for item in state["templates"] if item.get("id") == _safe_id(template_id)), None
            )
            if template is None:
                raise ValueError("模板不存在")
            title = title or clean(template.get("title"))
            prompt = prompt or clean_multiline(template.get("prompt"))
            inputs = dict(template.get("inputs") or {})
            source = {"type": "template", "template_id": template["id"], "prompt": prompt}
        prompt_item = payload.get("prompt_item") if isinstance(payload.get("prompt_item"), dict) else None
        if prompt_item:
            prompt = prompt or clean_multiline(prompt_item.get("prompt"))
            title = title or clean(prompt_item.get("title"))
            source = {
                "type": "library",
                "prompt_id": clean(prompt_item.get("id")),
                "title": clean(prompt_item.get("title")),
                "prompt": prompt,
            }
        by_id = {step["id"]: step for step in steps}
        by_id["prompt"]["input"] = {"prompt": prompt, "title": clean(payload.get("title"))}
        if prompt:
            by_id["prompt"]["status"] = job_center.COMPLETED
            by_id["prompt"]["completed_at"] = now_iso()
        if inputs.get("generate"):
            by_id["generate"]["input"] = dict(inputs["generate"])
        if inputs.get("video"):
            by_id["video"]["input"] = dict(inputs["video"])
        workflow = {
            "id": _new_id("wf"),
            "title": title or (prompt[:24] if prompt else "未命名流程"),
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "project_id": clean(payload.get("project_id")) or self.active_project_id(),
            "source": source,
            "steps": steps,
        }
        state["workflows"].append(workflow)
        state["active_id"] = workflow["id"]
        self._save(state)
        return self.get(workflow["id"])

    def activate(self, workflow_id: str) -> dict[str, Any]:
        state = self._load()
        workflow = self._find(state, workflow_id)
        state["active_id"] = workflow["id"]
        self._save(state)
        return {"active_id": workflow["id"]}

    def delete(self, workflow_id: str) -> dict[str, Any]:
        state = self._load()
        workflow = self._find(state, workflow_id)
        state["workflows"] = [item for item in state["workflows"] if item.get("id") != workflow["id"]]
        if state.get("active_id") == workflow["id"]:
            state["active_id"] = state["workflows"][-1]["id"] if state["workflows"] else ""
        self._save(state)
        return {"id": workflow["id"], "deleted": True}

    def duplicate(self, workflow_id: str) -> dict[str, Any]:
        """复制流程：保留输入参数，清空任务与作品引用，得到可重跑的新流程。"""
        state = self._load()
        source = self._find(state, workflow_id)
        steps = new_steps()
        source_steps = {step.get("id"): step for step in source.get("steps") or [] if isinstance(step, dict)}
        for step in steps:
            origin = source_steps.get(step["id"]) or {}
            step["input"] = dict(origin.get("input") or {})
            if step["kind"] == "archive":
                step["input"] = {k: v for k, v in step["input"].items() if k != "archived_at"}
            if step["kind"] == "prompt" and clean_multiline((origin.get("input") or {}).get("prompt")):
                step["status"] = job_center.COMPLETED
                step["completed_at"] = now_iso()
        workflow = {
            "id": _new_id("wf"),
            "title": f"{clean(source.get('title')) or '未命名流程'} 副本"[:60],
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "project_id": clean(source.get("project_id")) or "default",
            "source": dict(source.get("source") or {}),
            "steps": steps,
        }
        state["workflows"].append(workflow)
        state["active_id"] = workflow["id"]
        self._save(state)
        return self.get(workflow["id"])

    def save_template(self, workflow_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        state = self._load()
        workflow = self._find(state, workflow_id)
        body = payload or {}
        inputs: dict[str, Any] = {}
        for step in workflow.get("steps") or []:
            if not isinstance(step, dict):
                continue
            kind = step.get("kind")
            if kind in {"generate", "video"}:
                inputs[str(kind)] = dict(step.get("input") or {})
        template = {
            "id": _new_id("tpl"),
            "title": clean(body.get("title")) or clean(workflow.get("title")) or "未命名模板",
            "created_at": now_iso(),
            "prompt": clean_multiline((workflow.get("source") or {}).get("prompt")),
            "inputs": inputs,
        }
        state["templates"].append(template)
        self._save(state)
        return self._template_view(template)

    def delete_template(self, template_id: str) -> dict[str, Any]:
        state = self._load()
        target = _safe_id(template_id)
        remaining = [item for item in state["templates"] if item.get("id") != target]
        if len(remaining) == len(state["templates"]):
            raise ValueError("模板不存在")
        state["templates"] = remaining
        self._save(state)
        return {"id": target, "deleted": True}

    # -- step execution -------------------------------------------------------------
    def update(self, workflow_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        state = self._load()
        workflow = self._find(state, workflow_id)
        if "title" in payload:
            title = clean(payload.get("title"))[:60]
            if title:
                workflow["title"] = title
        if "project_id" in payload:
            workflow["project_id"] = clean(payload.get("project_id")) or "default"
        raw_steps = payload.get("steps")
        if isinstance(raw_steps, dict):
            steps = {step["id"]: step for step in workflow.get("steps") or []}
            for step_id, patch in raw_steps.items():
                step_definition(step_id)
                step = steps.get(step_id)
                if step is None or not isinstance(patch, dict):
                    continue
                merged = dict(step.get("input") or {})
                for key, value in patch.items():
                    if key in {"prompt"}:
                        merged[key] = clean_multiline(value)
                    elif key in {"reference_asset_ids", "asset_ids"}:
                        merged[key] = [
                            _safe_id(item, _ASSET_RE) for item in (value or []) if clean(item)
                        ][:16]
                    elif isinstance(value, (str, int, float, bool)) or value is None:
                        merged[key] = value
                step["input"] = merged
                if step.get("kind") == "prompt":
                    step["status"] = job_center.COMPLETED if clean_multiline(merged.get("prompt")) else PENDING
                    step["completed_at"] = now_iso() if step["status"] == job_center.COMPLETED else ""
                    workflow["source"] = {
                        **(workflow.get("source") or {}),
                        "prompt": clean_multiline(merged.get("prompt")),
                    }
        if "asset_ids" in payload and isinstance(payload.get("asset_ids"), list):
            steps = {step["id"]: step for step in workflow.get("steps") or []}
            selection = steps.get("select")
            if selection is not None:
                selection["asset_ids"] = [
                    _safe_id(item, _ASSET_RE) for item in payload["asset_ids"] if clean(item)
                ][:64]
        workflow["updated_at"] = now_iso()
        self._save(state)
        return self.get(workflow_id)

    def _step(self, workflow: dict[str, Any], step_id: str) -> dict[str, Any]:
        step_definition(step_id)
        for step in workflow.get("steps") or []:
            if isinstance(step, dict) and step.get("id") == step_id:
                return step
        raise ValueError(f"流程中不存在步骤：{step_id}")

    def run_step(self, workflow_id: str, step_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute one step. Job-backed steps dispatch through the task center."""
        body = payload or {}
        state = self._load()
        workflow = self._find(state, workflow_id)
        definition = step_definition(step_id)
        step = self._step(workflow, step_id)

        decorated = self._decorate(workflow, self._jobs_by_id(self._workflow_job_ids(workflow)))
        step_view = next((item for item in decorated["steps"] if item["id"] == step_id), None)
        if step_view is None:
            raise ValueError("流程步骤状态异常")
        if step_view["status"] in {job_center.RUNNING, job_center.QUEUED}:
            raise ValueError("该步骤正在执行中，请等待完成或先在任务中心取消")
        if step_view["locked"]:
            raise ValueError("前置步骤尚未完成，无法执行该步骤")

        merged = dict(step.get("input") or {})
        for key, value in body.items():
            if key in {"build_only"}:
                continue
            if key in {"prompt"}:
                merged[key] = clean_multiline(value)
            elif key == "reference_asset_ids":
                merged[key] = [_safe_id(item, _ASSET_RE) for item in (value or []) if clean(item)][:16]
            elif isinstance(value, (str, int, float, bool)) or value is None:
                merged[key] = value
        step["input"] = merged

        kind = definition["kind"]
        if kind == "prompt":
            prompt = clean_multiline(merged.get("prompt"))
            step["status"] = job_center.COMPLETED if prompt else PENDING
            step["completed_at"] = now_iso() if prompt else ""
            workflow["source"] = {**(workflow.get("source") or {}), "prompt": prompt}
            workflow["updated_at"] = now_iso()
            self._save(state)
            return self.get(workflow_id)

        if kind == "select":
            selected = step.get("asset_ids") or []
            if not isinstance(selected, list) or not selected:
                raise ValueError("请先挑选至少一件作品")
            step["status"] = job_center.COMPLETED
            step["completed_at"] = now_iso()
            workflow["updated_at"] = now_iso()
            self._save(state)
            return self.get(workflow_id)

        if kind == "archive":
            return self._archive_step(state, workflow, step, merged)

        # generate / video → 交给任务中心
        prompt = clean_multiline(merged.get("prompt"))
        if not prompt:
            prompt = clean_multiline((workflow.get("source") or {}).get("prompt"))
            if prompt:
                merged["prompt"] = prompt
        job_payload: dict[str, Any] = {
            "media_type": "image" if kind == "generate" else "video",
            "prompt": prompt,
            "model": clean(merged.get("model")),
            "project_id": clean(workflow.get("project_id")) or self.active_project_id(),
            "workflow_id": workflow["id"],
            "workflow_step": step_id,
        }
        if kind == "generate":
            job_payload.update({
                "size": clean(merged.get("size")) or "1024x1024",
                "count": max(1, min(16, int(merged.get("count") or 1))),
                "reference_asset_ids": list(merged.get("reference_asset_ids") or [])[:14],
            })
        else:
            job_payload.update({
                "resolution": clean(merged.get("resolution")) or "720p",
                "seconds": max(1, min(45, int(merged.get("seconds") or 5))),
                "aspect_ratio": clean(merged.get("aspect_ratio")),
                "task_mode": clean(merged.get("task_mode")) or "generate",
                "reference_asset_ids": list(merged.get("reference_asset_ids") or [])[:14],
            })
        for optional_key in ("connection_id", "task_mode", "grok_ref_mode"):
            if clean(merged.get(optional_key)):
                job_payload[optional_key] = clean(merged.get(optional_key))

        created = self.create_job(job_payload)
        job_id = clean(created.get("id"))
        if not job_id:
            raise ValueError("任务创建失败")
        step.setdefault("job_ids", [])
        if job_id not in step["job_ids"]:
            step["job_ids"].append(job_id)
        step["status"] = job_center.QUEUED
        step["attempts"] = int(step.get("attempts") or 0) + 1
        step["started_at"] = now_iso()
        step["completed_at"] = ""
        step["error"] = ""
        workflow["updated_at"] = now_iso()
        self._save(state)
        detail = self.get(workflow_id)
        detail["created_job"] = created
        return detail

    def _archive_step(
        self,
        state: dict[str, Any],
        workflow: dict[str, Any],
        step: dict[str, Any],
        merged: dict[str, Any],
    ) -> dict[str, Any]:
        if self.archive_assets is None:
            raise ValueError("当前运行模式不支持归档")
        steps = {item["id"]: item for item in workflow.get("steps") or []}
        selection = steps.get("select") or {}
        asset_ids = [aid for aid in (step.get("asset_ids") or selection.get("asset_ids") or []) if aid]
        if not asset_ids:
            raise ValueError("请先在「挑选」步骤选定作品")
        target_project = clean(merged.get("project_id")) or clean(workflow.get("project_id")) or "default"
        try:
            result = self.archive_assets(asset_ids, target_project)
        except ValueError as exc:
            detail = str(exc)
            if "no gallery items selected" in detail:
                raise ValueError(
                    "所选作品已不在作品归档中（可能已被清理或移出），请回到「挑选」步骤重新选择"
                ) from exc
            raise ValueError(f"归档失败：{detail}") from exc
        except OSError as exc:
            raise ValueError(f"归档失败：{exc}") from exc
        step["input"] = {**merged, "project_id": target_project, "archived_at": now_iso(), "affected": result.get("affected", 0)}
        step["status"] = job_center.COMPLETED if result.get("affected", 0) > 0 else PENDING
        step["completed_at"] = now_iso() if step["status"] == job_center.COMPLETED else ""
        step["note"] = f"已归档 {result.get('affected', 0)} 件到项目 {target_project}"
        workflow["updated_at"] = now_iso()
        self._save(state)
        return self.get(workflow["id"])

    def retry_step(self, workflow_id: str, step_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Reset a step and run it again — 不必重跑整条流程。"""
        state = self._load()
        workflow = self._find(state, workflow_id)
        step_definition(step_id)
        step = self._step(workflow, step_id)
        jobs = self._jobs_by_id(self._workflow_job_ids(workflow))
        view = _derive_job_step(step, jobs) if step.get("kind") in {"generate", "video"} else _derive_simple_step(step)
        if view["status"] in {job_center.RUNNING, job_center.QUEUED}:
            raise ValueError("该步骤仍在执行中，请先取消对应任务")
        step["status"] = PENDING
        step["started_at"] = ""
        step["completed_at"] = ""
        step["error"] = ""
        step["note"] = ""
        workflow["updated_at"] = now_iso()
        self._save(state)
        return self.run_step(workflow_id, step_id, payload)

    def skip_step(self, workflow_id: str, step_id: str) -> dict[str, Any]:
        state = self._load()
        workflow = self._find(state, workflow_id)
        definition = step_definition(step_id)
        if not definition["optional"]:
            raise ValueError("该步骤是必需步骤，不能跳过")
        step = self._step(workflow, step_id)
        step["status"] = SKIPPED
        step["completed_at"] = now_iso()
        step["note"] = "已跳过"
        workflow["updated_at"] = now_iso()
        self._save(state)
        return self.get(workflow_id)

    def sync_step_outcomes(self) -> None:
        """Fold finished job outcomes back into the step records.

        Called opportunistically so ``completed_at`` / ``error`` survive even after the
        linked jobs age out of the in-memory task list.
        """
        state = self._load()
        changed = False
        job_ids = self._all_job_ids(state)
        jobs = self._jobs_by_id(job_ids)
        for workflow in state["workflows"]:
            for step in workflow.get("steps") or []:
                if not isinstance(step, dict) or step.get("kind") not in {"generate", "video"}:
                    continue
                view = _derive_job_step(step, jobs)
                if view["status"] == job_center.COMPLETED and not step.get("completed_at"):
                    step["completed_at"] = now_iso()
                    step["status"] = job_center.COMPLETED
                    changed = True
                elif view["status"] in {job_center.FAILED, job_center.INTERRUPTED, job_center.CANCELLED}:
                    if clean(step.get("status")) != view["status"]:
                        step["status"] = view["status"]
                        changed = True
                elif view["status"] in {job_center.RUNNING, job_center.QUEUED} and clean(step.get("status")) != view["status"]:
                    step["status"] = view["status"]
                    changed = True
        if changed:
            self._save(state)
