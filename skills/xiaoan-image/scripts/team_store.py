"""阶段 4：团队协作空间 —— 团队、成员与角色、共享提示词版本、审核历史。

明确的边界与规则（全部在服务端强制，前端隐藏控件不算权限）：

* **数据归属**：个人提示词集（`Library`）与个人作品仍然只属于个人，永不进入团队范围。
  团队共享的只有本模块的 `team_prompts`，按 ``team_id`` 归属团队。
* **角色**：``owner`` > ``admin`` > ``editor`` > ``viewer``。一个团队恒有且仅有 1 名 owner。
* **成员退出**：owner 不能直接退出，必须先转让；被移除的成员立即失去全部访问权。
* **团队删除**：仅 owner 可删，级联删除共享提示词、版本与成员关系。
* **版本历史只追加**：普通编辑永远新增一个版本，不覆盖历史；"恢复旧版"是再新增一个
  内容等于旧版本的新版本，因此任何一次覆盖都留痕、可回滚。
* **审核历史只追加**：写入 `prompt_reviews`，含审核人、意见、决定与时间。
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timezone
from typing import Any

ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
ROLE_EDITOR = "editor"
ROLE_VIEWER = "viewer"

ROLES: tuple[str, ...] = (ROLE_OWNER, ROLE_ADMIN, ROLE_EDITOR, ROLE_VIEWER)
ROLE_LABELS: dict[str, str] = {
    ROLE_OWNER: "所有者",
    ROLE_ADMIN: "管理员",
    ROLE_EDITOR: "编辑者",
    ROLE_VIEWER: "查看者",
}
ROLE_RANK: dict[str, int] = {ROLE_OWNER: 4, ROLE_ADMIN: 3, ROLE_EDITOR: 2, ROLE_VIEWER: 1}

STATUS_INVITED = "invited"
STATUS_ACTIVE = "active"

#: 权限矩阵：键是能力名，值是允许的角色集合。
PERMISSIONS: dict[str, frozenset[str]] = {
    "team.view": frozenset(ROLES),
    "prompt.view": frozenset(ROLES),
    "prompt.write": frozenset({ROLE_OWNER, ROLE_ADMIN, ROLE_EDITOR}),
    "prompt.delete": frozenset({ROLE_OWNER, ROLE_ADMIN}),
    "prompt.restore": frozenset({ROLE_OWNER, ROLE_ADMIN, ROLE_EDITOR}),
    "review.write": frozenset({ROLE_OWNER, ROLE_ADMIN}),
    "member.manage": frozenset({ROLE_OWNER, ROLE_ADMIN}),
    "team.rename": frozenset({ROLE_OWNER, ROLE_ADMIN}),
    "team.delete": frozenset({ROLE_OWNER}),
    "team.transfer": frozenset({ROLE_OWNER}),
}

PERMISSION_LABELS: dict[str, str] = {
    "team.view": "查看团队",
    "prompt.view": "查看共享提示词",
    "prompt.write": "新建/编辑共享提示词",
    "prompt.delete": "删除共享提示词",
    "prompt.restore": "恢复历史版本",
    "review.write": "审核共享提示词",
    "member.manage": "邀请/移除成员与调整角色",
    "team.rename": "重命名团队",
    "team.delete": "删除团队",
    "team.transfer": "转让所有者",
}

MAX_TEAMS_PER_USER = 20
MAX_MEMBERS = 50
MAX_PROMPTS = 500
MAX_VERSIONS = 60

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
TITLE_MAX = 80
PROMPT_MAX = 20_000
NOTE_MAX = 500


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean(value: object) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def clean_multiline(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def safe_id(value: object) -> str:
    token = clean(value)
    if not token or not _ID_RE.match(token):
        raise ValueError("无效的标识")
    return token


def normalize_role(value: object) -> str:
    role = clean(value).lower()
    if role not in ROLES:
        raise ValueError(f"无效的角色：{value}")
    return role


def normalize_tags(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        tag = clean(raw)[:20]
        if not tag or tag.casefold() in seen:
            continue
        seen.add(tag.casefold())
        result.append(tag)
        if len(result) >= 12:
            break
    return result


def can(role: str, capability: str) -> bool:
    allowed = PERMISSIONS.get(capability)
    if allowed is None:
        raise ValueError(f"未知的权限：{capability}")
    return str(role or "").lower() in allowed


def permission_matrix() -> list[dict[str, Any]]:
    return [
        {
            "capability": capability,
            "label": PERMISSION_LABELS.get(capability, capability),
            "roles": sorted(allowed, key=lambda role: -ROLE_RANK[role]),
        }
        for capability, allowed in PERMISSIONS.items()
    ]


def _snapshot(row: Any) -> dict[str, Any]:
    try:
        tags = json.loads(row["tags_json"] or "[]")
    except (ValueError, TypeError):
        tags = []
    return {
        "title": clean(row["title"])[:TITLE_MAX],
        "prompt": clean_multiline(row["prompt"])[:PROMPT_MAX],
        "category": clean(row["category"])[:40],
        "tags": normalize_tags(tags),
        "image_model": clean(row["image_model"])[:120],
    }


FIELDS = ("title", "prompt", "category", "tags", "image_model")
FIELD_LABELS = {
    "title": "标题",
    "prompt": "提示词",
    "category": "分类",
    "tags": "标签",
    "image_model": "模型",
}


def diff_snapshots(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Field-by-field diff so a version list can say exactly what changed."""
    changes: list[dict[str, Any]] = []
    for field in FIELDS:
        old_value = before.get(field)
        new_value = after.get(field)
        if old_value == new_value:
            continue
        change: dict[str, Any] = {
            "field": field,
            "label": FIELD_LABELS.get(field, field),
            "before": old_value,
            "after": new_value,
        }
        if field == "prompt":
            change["kind"] = "text"
            change["summary"] = _text_diff_summary(str(old_value or ""), str(new_value or ""))
        elif field == "tags":
            old_tags = list(old_value or [])
            new_tags = list(new_value or [])
            change["added"] = [tag for tag in new_tags if tag not in old_tags]
            change["removed"] = [tag for tag in old_tags if tag not in new_tags]
            change["summary"] = (
                f"标签 +{len(change['added'])} / -{len(change['removed'])}"
                if change["added"] or change["removed"]
                else "标签顺序变化"
            )
        else:
            change["kind"] = "scalar"
            change["summary"] = f"{FIELD_LABELS.get(field, field)}已修改"
        changes.append(change)
    return changes


def _text_diff_summary(before: str, after: str) -> str:
    old_len, new_len = len(before), len(after)
    old_lines = before.splitlines()
    new_lines = after.splitlines()
    common = 0
    for old_line, new_line in zip(old_lines, new_lines):
        if old_line != new_line:
            break
        common += 1
    if old_len == 0:
        return f"新增 {new_len} 字"
    if new_len == 0:
        return f"清空（原 {old_len} 字）"
    delta = new_len - old_len
    prefix = f"前 {common} 行未变，" if common else ""
    sign = "+" if delta >= 0 else ""
    return f"{prefix}字数 {old_len} → {new_len}（{sign}{delta}）"


class TeamStore:
    """Team membership, shared prompt library, append-only versions and review log."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self._schema_ready = False

    # -- schema --------------------------------------------------------------------
    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self.db._lock, self.db._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS teams (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    owner_user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS team_members (
                    team_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('owner','admin','editor','viewer')),
                    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('invited','active')),
                    invited_by TEXT NOT NULL DEFAULT '',
                    joined_at TEXT NOT NULL,
                    PRIMARY KEY (team_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_team_members_user ON team_members(user_id, status);

                CREATE TABLE IF NOT EXISTS team_prompts (
                    team_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    image_model TEXT NOT NULL DEFAULT '',
                    version INTEGER NOT NULL DEFAULT 1,
                    review_status TEXT NOT NULL DEFAULT 'none',
                    created_by TEXT NOT NULL DEFAULT '',
                    updated_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (team_id, id)
                );

                CREATE TABLE IF NOT EXISTS team_prompt_versions (
                    id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    prompt_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    image_model TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL DEFAULT 'update',
                    actor_user_id TEXT NOT NULL DEFAULT '',
                    actor_username TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_team_versions
                    ON team_prompt_versions(team_id, prompt_id, version DESC);

                CREATE TABLE IF NOT EXISTS prompt_reviews (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'submission',
                    target_id TEXT NOT NULL,
                    team_id TEXT NOT NULL DEFAULT '',
                    reviewer_user_id TEXT NOT NULL DEFAULT '',
                    reviewer_username TEXT NOT NULL DEFAULT '',
                    decision TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_prompt_reviews_target
                    ON prompt_reviews(scope, target_id, created_at DESC);
                """
            )
        self._schema_ready = True

    # -- membership ----------------------------------------------------------------
    def _member(self, team_id: str, user_id: str) -> dict[str, Any] | None:
        self._ensure_schema()
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM team_members WHERE team_id=? AND user_id=? AND status='active'",
                (team_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    def _require(self, team_id: str, user_id: str, capability: str) -> dict[str, Any]:
        member = self._member(team_id, user_id)
        if member is None:
            # 非成员对团队资源一律视为不存在，避免探测某个团队是否真实存在
            raise PermissionError("无权访问该团队资源")
        if not can(member["role"], capability):
            raise PermissionError(f"当前角色（{ROLE_LABELS.get(member['role'], member['role'])}）无权{PERMISSION_LABELS.get(capability, capability)}")
        return member

    def _team_row(self, team_id: str) -> dict[str, Any]:
        self._ensure_schema()
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute("SELECT * FROM teams WHERE id=?", (team_id,)).fetchone()
        if row is None:
            raise ValueError("团队不存在")
        return dict(row)

    def user_teams(self, user_id: str) -> list[dict[str, Any]]:
        self._ensure_schema()
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*, m.role AS my_role, m.status AS my_status
                FROM teams t JOIN team_members m ON m.team_id = t.id
                WHERE m.user_id = ?
                ORDER BY t.created_at ASC
                """,
                (user_id,),
            ).fetchall()
        teams: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            teams.append({
                "id": item["id"],
                "name": clean(item["name"]),
                "owner_user_id": item["owner_user_id"],
                "my_role": item["my_role"],
                "my_role_label": ROLE_LABELS.get(item["my_role"], item["my_role"]),
                "my_status": item["my_status"],
                "created_at": item["created_at"],
                "updated_at": item["updated_at"],
            })
        return teams

    def members(self, team_id: str, actor_id: str) -> list[dict[str, Any]]:
        self._require(team_id, actor_id, "team.view")
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.*, u.username, u.display_name, u.avatar_rel
                FROM team_members m JOIN users u ON u.id = m.user_id
                WHERE m.team_id=?
                ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 WHEN 'editor' THEN 2 ELSE 3 END,
                         m.joined_at ASC
                """,
                (team_id,),
            ).fetchall()
        return [
            {
                "user_id": row["user_id"],
                "username": clean(row["username"]),
                "display_name": clean(row["display_name"]) or clean(row["username"]),
                "role": row["role"],
                "role_label": ROLE_LABELS.get(row["role"], row["role"]),
                "status": row["status"],
                "invited_by": row["invited_by"],
                "joined_at": row["joined_at"],
            }
            for row in rows
        ]

    def create_team(self, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        self._ensure_schema()
        name = clean(payload.get("name"))[:40]
        if not name:
            raise ValueError("请输入团队名称")
        actor_id = actor["id"]
        if len(self.user_teams(actor_id)) >= MAX_TEAMS_PER_USER:
            raise ValueError(f"最多加入 {MAX_TEAMS_PER_USER} 个团队")
        team_id = new_id("team")
        now = now_iso()
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "INSERT INTO teams(id, name, owner_user_id, created_at, updated_at) VALUES(?,?,?,?,?)",
                (team_id, name, actor_id, now, now),
            )
            conn.execute(
                "INSERT INTO team_members(team_id, user_id, role, status, invited_by, joined_at) VALUES(?,?,?,?,?,?)",
                (team_id, actor_id, ROLE_OWNER, STATUS_ACTIVE, actor_id, now),
            )
        self.db.log_audit(actor_id, clean(actor.get("username")), "team.create", team_id, "", {"name": name})
        return self.team_detail(team_id, actor_id)

    def team_detail(self, team_id: str, actor_id: str) -> dict[str, Any]:
        team_id = safe_id(team_id)
        member = self._require(team_id, actor_id, "team.view")
        team = self._team_row(team_id)
        prompts = self.list_prompts(team_id, actor_id)
        return {
            "id": team["id"],
            "name": clean(team["name"]),
            "owner_user_id": team["owner_user_id"],
            "my_role": member["role"],
            "my_role_label": ROLE_LABELS.get(member["role"], member["role"]),
            "capabilities": sorted(
                capability for capability in PERMISSIONS if can(member["role"], capability)
            ),
            "members": self.members(team_id, actor_id),
            "prompts": prompts,
            "created_at": team["created_at"],
            "updated_at": team["updated_at"],
        }

    def rename_team(self, team_id: str, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        self._require(team_id, actor["id"], "team.rename")
        name = clean(payload.get("name"))[:40]
        if not name:
            raise ValueError("请输入团队名称")
        with self.db._lock, self.db._connect() as conn:
            conn.execute("UPDATE teams SET name=?, updated_at=? WHERE id=?", (name, now_iso(), team_id))
        return self.team_detail(team_id, actor["id"])

    def invite_member(self, team_id: str, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        self._require(team_id, actor["id"], "member.manage")
        username = clean(payload.get("username"))
        role = normalize_role(payload.get("role") or ROLE_VIEWER)
        if role == ROLE_OWNER:
            raise ValueError("所有者只能通过转让设置，不能直接邀请")
        target = self.db.get_user_by_username(username) if hasattr(self.db, "get_user_by_username") else None
        if target is None:
            with self.db._lock, self.db._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM users WHERE username_lower=? OR username=?",
                    (username.casefold(), username),
                ).fetchone()
            target = dict(row) if row else None
        if target is None:
            raise ValueError("用户不存在，请确认对方已注册")
        if target.get("status") != "active":
            raise ValueError("该账号当前不可用")
        with self.db._lock, self.db._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM team_members WHERE team_id=?", (team_id,)
            ).fetchone()["n"]
            if count >= MAX_MEMBERS:
                raise ValueError(f"团队成员上限为 {MAX_MEMBERS} 人")
            existing = conn.execute(
                "SELECT role, status FROM team_members WHERE team_id=? AND user_id=?",
                (team_id, target["id"]),
            ).fetchone()
            if existing is not None and existing["status"] == STATUS_ACTIVE:
                raise ValueError("该用户已是团队成员")
            conn.execute(
                """
                INSERT INTO team_members(team_id, user_id, role, status, invited_by, joined_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(team_id, user_id) DO UPDATE SET
                    role=excluded.role, status='invited', invited_by=excluded.invited_by, joined_at=excluded.joined_at
                """,
                (team_id, target["id"], role, STATUS_INVITED, actor["id"], now_iso()),
            )
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.invite", f"{team_id}:{target['id']}", "", {"role": role})
        return self.team_detail(team_id, actor["id"])

    def accept_invite(self, team_id: str, actor: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        self._ensure_schema()
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM team_members WHERE team_id=? AND user_id=?",
                (team_id, actor["id"]),
            ).fetchone()
            if row is None:
                raise ValueError("没有待接受的邀请")
            if row["status"] == STATUS_ACTIVE:
                raise ValueError("你已经是团队成员")
            conn.execute(
                "UPDATE team_members SET status='active', joined_at=? WHERE team_id=? AND user_id=?",
                (now_iso(), team_id, actor["id"]),
            )
        return self.team_detail(team_id, actor["id"])

    def update_member_role(self, team_id: str, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        member = self._require(team_id, actor["id"], "member.manage")
        target_id = safe_id(payload.get("user_id"))
        role = normalize_role(payload.get("role"))
        if role == ROLE_OWNER:
            raise ValueError("所有者变更请使用「转让所有者」")
        target = self._member(team_id, target_id)
        if target is None:
            raise ValueError("该用户不是团队成员")
        if target["role"] == ROLE_OWNER:
            raise ValueError("不能修改所有者的角色")
        if member["role"] == ROLE_ADMIN and ROLE_RANK[target["role"]] >= ROLE_RANK[ROLE_ADMIN]:
            raise PermissionError("管理员不能调整同级或更高角色")
        if member["role"] == ROLE_ADMIN and ROLE_RANK[role] >= ROLE_RANK[ROLE_ADMIN]:
            raise PermissionError("管理员只能授予编辑者或查看者")
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "UPDATE team_members SET role=? WHERE team_id=? AND user_id=?",
                (role, team_id, target_id),
            )
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now_iso(), team_id))
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.role", f"{team_id}:{target_id}", "", {"role": role})
        return self.team_detail(team_id, actor["id"])

    def remove_member(self, team_id: str, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        member = self._require(team_id, actor["id"], "member.manage")
        target_id = safe_id(payload.get("user_id"))
        target = self._member(team_id, target_id)
        if target is None:
            raise ValueError("该用户不是团队成员")
        if target["role"] == ROLE_OWNER:
            raise ValueError("不能移除所有者，请先转让所有权")
        if member["role"] == ROLE_ADMIN and ROLE_RANK[target["role"]] >= ROLE_RANK[ROLE_ADMIN]:
            raise PermissionError("管理员不能移除同级或更高角色")
        with self.db._lock, self.db._connect() as conn:
            conn.execute("DELETE FROM team_members WHERE team_id=? AND user_id=?", (team_id, target_id))
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now_iso(), team_id))
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.remove", f"{team_id}:{target_id}")
        return self.team_detail(team_id, actor["id"])

    def leave_team(self, team_id: str, actor: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        member = self._member(team_id, actor["id"])
        if member is None:
            raise ValueError("你不是该团队成员")
        if member["role"] == ROLE_OWNER:
            raise ValueError("所有者不能直接退出，请先转让所有权或删除团队")
        with self.db._lock, self.db._connect() as conn:
            conn.execute("DELETE FROM team_members WHERE team_id=? AND user_id=?", (team_id, actor["id"]))
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now_iso(), team_id))
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.leave", team_id)
        return {"ok": True, "left": team_id}

    def transfer_owner(self, team_id: str, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        self._require(team_id, actor["id"], "team.transfer")
        target_id = safe_id(payload.get("user_id"))
        target = self._member(team_id, target_id)
        if target is None:
            raise ValueError("该用户不是团队成员")
        if target_id == actor["id"]:
            raise ValueError("你已经是所有者")
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "UPDATE team_members SET role=? WHERE team_id=? AND user_id=?",
                (ROLE_ADMIN, team_id, actor["id"]),
            )
            conn.execute(
                "UPDATE team_members SET role=? WHERE team_id=? AND user_id=?",
                (ROLE_OWNER, team_id, target_id),
            )
            conn.execute(
                "UPDATE teams SET owner_user_id=?, updated_at=? WHERE id=?",
                (target_id, now_iso(), team_id),
            )
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.transfer", f"{team_id}:{target_id}")
        return self.team_detail(team_id, actor["id"])

    def delete_team(self, team_id: str, actor: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        self._require(team_id, actor["id"], "team.delete")
        with self.db._lock, self.db._connect() as conn:
            conn.execute("DELETE FROM team_prompt_versions WHERE team_id=?", (team_id,))
            conn.execute("DELETE FROM team_prompts WHERE team_id=?", (team_id,))
            conn.execute("DELETE FROM team_members WHERE team_id=?", (team_id,))
            conn.execute("DELETE FROM teams WHERE id=?", (team_id,))
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.delete", team_id)
        return {"ok": True, "id": team_id, "deleted": True}

    # -- shared prompt library -----------------------------------------------------
    def _prompt_row(self, team_id: str, prompt_id: str, *, include_deleted: bool = False) -> dict[str, Any]:
        self._ensure_schema()
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM team_prompts WHERE team_id=? AND id=?", (team_id, prompt_id)
            ).fetchone()
        if row is None:
            raise ValueError("共享提示词不存在")
        if row["deleted"] and not include_deleted:
            raise ValueError("共享提示词已被删除，可在版本历史中查看或恢复")
        return dict(row)

    def list_prompts(self, team_id: str, actor_id: str) -> list[dict[str, Any]]:
        self._require(team_id, actor_id, "prompt.view")
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM team_prompts WHERE team_id=? AND deleted=0 ORDER BY updated_at DESC",
                (team_id,),
            ).fetchall()
            version_counts = {
                item["prompt_id"]: item["n"]
                for item in conn.execute(
                    "SELECT prompt_id, COUNT(*) AS n FROM team_prompt_versions WHERE team_id=? GROUP BY prompt_id",
                    (team_id,),
                ).fetchall()
            }
        prompts: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            snapshot = _snapshot(item)
            prompts.append({
                "id": item["id"],
                "title": snapshot["title"] or "未命名提示词",
                "prompt": snapshot["prompt"],
                "category": snapshot["category"],
                "tags": snapshot["tags"],
                "image_model": snapshot["image_model"],
                "version": int(item["version"]),
                "version_count": int(version_counts.get(item["id"], 0)),
                "review_status": item["review_status"],
                "created_by": item["created_by"],
                "updated_by": item["updated_by"],
                "created_at": item["created_at"],
                "updated_at": item["updated_at"],
            })
        return prompts

    def _insert_version(
        self,
        conn: Any,
        *,
        team_id: str,
        prompt_id: str,
        version: int,
        snapshot: dict[str, Any],
        action: str,
        actor: dict[str, Any],
        note: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO team_prompt_versions(
                id, team_id, prompt_id, version, title, prompt, category, tags_json,
                image_model, action, actor_user_id, actor_username, note, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id("ver"), team_id, prompt_id, version,
                snapshot["title"], snapshot["prompt"], snapshot["category"],
                json.dumps(snapshot["tags"], ensure_ascii=False), snapshot["image_model"],
                action, actor["id"], clean(actor.get("username")), note[:NOTE_MAX], now_iso(),
            ),
        )
        conn.execute(
            """
            DELETE FROM team_prompt_versions
            WHERE team_id=? AND prompt_id=? AND version <= (
                SELECT version FROM team_prompt_versions
                WHERE team_id=? AND prompt_id=? ORDER BY version DESC LIMIT 1 OFFSET ?
            )
            """,
            (team_id, prompt_id, team_id, prompt_id, MAX_VERSIONS),
        )

    def create_prompt(self, team_id: str, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        self._require(team_id, actor["id"], "prompt.write")
        snapshot = {
            "title": clean(payload.get("title"))[:TITLE_MAX],
            "prompt": clean_multiline(payload.get("prompt"))[:PROMPT_MAX],
            "category": clean(payload.get("category"))[:40],
            "tags": normalize_tags(payload.get("tags")),
            "image_model": clean(payload.get("image_model"))[:120],
        }
        if not snapshot["prompt"]:
            raise ValueError("提示词内容不能为空")
        prompt_id = new_id("tp")
        now = now_iso()
        with self.db._lock, self.db._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM team_prompts WHERE team_id=? AND deleted=0", (team_id,)
            ).fetchone()["n"]
            if count >= MAX_PROMPTS:
                raise ValueError(f"团队共享提示词上限为 {MAX_PROMPTS} 条")
            conn.execute(
                """
                INSERT INTO team_prompts(
                    team_id, id, title, prompt, category, tags_json, image_model, version,
                    review_status, created_by, updated_by, created_at, updated_at, deleted
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)
                """,
                (
                    team_id, prompt_id, snapshot["title"], snapshot["prompt"], snapshot["category"],
                    json.dumps(snapshot["tags"], ensure_ascii=False), snapshot["image_model"], 1,
                    "pending", actor["id"], actor["id"], now, now,
                ),
            )
            self._insert_version(
                conn, team_id=team_id, prompt_id=prompt_id, version=1,
                snapshot=snapshot, action="create", actor=actor, note="创建",
            )
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now, team_id))
        return self.get_prompt(team_id, actor, prompt_id)

    def update_prompt(self, team_id: str, actor: dict[str, Any], prompt_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        prompt_id = safe_id(prompt_id)
        self._require(team_id, actor["id"], "prompt.write")
        current = self._prompt_row(team_id, prompt_id)
        snapshot = _snapshot(current)
        updated = dict(snapshot)
        if "title" in payload:
            updated["title"] = clean(payload.get("title"))[:TITLE_MAX]
        if "prompt" in payload:
            updated["prompt"] = clean_multiline(payload.get("prompt"))[:PROMPT_MAX]
        if "category" in payload:
            updated["category"] = clean(payload.get("category"))[:40]
        if "tags" in payload:
            updated["tags"] = normalize_tags(payload.get("tags"))
        if "image_model" in payload:
            updated["image_model"] = clean(payload.get("image_model"))[:120]
        if not updated["prompt"]:
            raise ValueError("提示词内容不能为空")
        changes = diff_snapshots(snapshot, updated)
        if not changes:
            return self.get_prompt(team_id, actor, prompt_id)
        version = int(current["version"]) + 1
        now = now_iso()
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                """
                UPDATE team_prompts SET title=?, prompt=?, category=?, tags_json=?, image_model=?,
                    version=?, review_status='pending', updated_by=?, updated_at=?
                WHERE team_id=? AND id=?
                """,
                (
                    updated["title"], updated["prompt"], updated["category"],
                    json.dumps(updated["tags"], ensure_ascii=False), updated["image_model"],
                    version, actor["id"], now, team_id, prompt_id,
                ),
            )
            self._insert_version(
                conn, team_id=team_id, prompt_id=prompt_id, version=version,
                snapshot=updated, action="update", actor=actor,
                note=clean(payload.get("note")) or "、".join(change["label"] for change in changes),
            )
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now, team_id))
        return self.get_prompt(team_id, actor, prompt_id)

    def delete_prompt(self, team_id: str, actor: dict[str, Any], prompt_id: str) -> dict[str, Any]:
        team_id = safe_id(team_id)
        prompt_id = safe_id(prompt_id)
        self._require(team_id, actor["id"], "prompt.delete")
        current = self._prompt_row(team_id, prompt_id)
        snapshot = _snapshot(current)
        version = int(current["version"]) + 1
        now = now_iso()
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "UPDATE team_prompts SET deleted=1, version=?, updated_by=?, updated_at=? WHERE team_id=? AND id=?",
                (version, actor["id"], now, team_id, prompt_id),
            )
            self._insert_version(
                conn, team_id=team_id, prompt_id=prompt_id, version=version,
                snapshot=snapshot, action="delete", actor=actor, note="删除",
            )
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now, team_id))
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.prompt.delete", f"{team_id}:{prompt_id}")
        return {"ok": True, "id": prompt_id, "deleted": True, "version": version}

    def restore_version(self, team_id: str, actor: dict[str, Any], prompt_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """恢复旧版＝新增一个内容等于旧版的新版本，历史永不被覆盖。"""
        team_id = safe_id(team_id)
        prompt_id = safe_id(prompt_id)
        self._require(team_id, actor["id"], "prompt.restore")
        target_version = int(payload.get("version") or 0)
        if target_version <= 0:
            raise ValueError("请指定要恢复的版本号")
        with self.db._lock, self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM team_prompt_versions WHERE team_id=? AND prompt_id=? AND version=?",
                (team_id, prompt_id, target_version),
            ).fetchone()
        if row is None:
            raise ValueError("指定的历史版本不存在")
        current = self._prompt_row(team_id, prompt_id, include_deleted=True)
        snapshot = _snapshot(row)
        version = int(current["version"]) + 1
        now = now_iso()
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                """
                UPDATE team_prompts SET title=?, prompt=?, category=?, tags_json=?, image_model=?,
                    version=?, deleted=0, review_status='pending', updated_by=?, updated_at=?
                WHERE team_id=? AND id=?
                """,
                (
                    snapshot["title"], snapshot["prompt"], snapshot["category"],
                    json.dumps(snapshot["tags"], ensure_ascii=False), snapshot["image_model"],
                    version, actor["id"], now, team_id, prompt_id,
                ),
            )
            self._insert_version(
                conn, team_id=team_id, prompt_id=prompt_id, version=version,
                snapshot=snapshot, action="restore", actor=actor,
                note=f"恢复自 v{target_version}",
            )
            conn.execute("UPDATE teams SET updated_at=? WHERE id=?", (now, team_id))
        return self.get_prompt(team_id, actor, prompt_id)

    def get_prompt(self, team_id: str, actor: dict[str, Any], prompt_id: str) -> dict[str, Any]:
        team_id = safe_id(team_id)
        prompt_id = safe_id(prompt_id)
        self._require(team_id, actor_id := actor["id"], "prompt.view")
        current = self._prompt_row(team_id, prompt_id, include_deleted=True)
        snapshot = _snapshot(current)
        versions = self._versions(team_id, prompt_id)
        return {
            "id": current["id"],
            "title": snapshot["title"] or "未命名提示词",
            "prompt": snapshot["prompt"],
            "category": snapshot["category"],
            "tags": snapshot["tags"],
            "image_model": snapshot["image_model"],
            "version": int(current["version"]),
            "deleted": bool(current["deleted"]),
            "review_status": current["review_status"],
            "created_by": current["created_by"],
            "updated_by": current["updated_by"],
            "created_at": current["created_at"],
            "updated_at": current["updated_at"],
            "versions": versions,
            "reviews": self.review_history("team_prompt", prompt_id),
            "capabilities": [
                capability for capability in ("prompt.write", "prompt.delete", "prompt.restore", "review.write")
                if can(self._member(team_id, actor_id)["role"], capability)
            ],
        }

    def _versions(self, team_id: str, prompt_id: str) -> list[dict[str, Any]]:
        """Version list, newest first, each with the diff against its predecessor."""
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM team_prompt_versions
                WHERE team_id=? AND prompt_id=? ORDER BY version DESC
                """,
                (team_id, prompt_id),
            ).fetchall()
        ordered = [dict(row) for row in rows]
        result: list[dict[str, Any]] = []
        for index, row in enumerate(ordered):
            snapshot = _snapshot(row)
            previous = _snapshot(ordered[index + 1]) if index + 1 < len(ordered) else None
            result.append({
                "version": int(row["version"]),
                "action": row["action"],
                "actor_user_id": row["actor_user_id"],
                "actor_username": clean(row["actor_username"]),
                "note": clean(row["note"]),
                "created_at": row["created_at"],
                "snapshot": snapshot,
                "changes": diff_snapshots(previous, snapshot) if previous is not None else [],
            })
        return result

    def review_prompt(self, team_id: str, actor: dict[str, Any], prompt_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        team_id = safe_id(team_id)
        prompt_id = safe_id(prompt_id)
        self._require(team_id, actor["id"], "review.write")
        current = self._prompt_row(team_id, prompt_id, include_deleted=True)
        decision = clean(payload.get("decision")).lower()
        if decision not in {"approved", "rejected", "pending"}:
            raise ValueError("无效的审核决定")
        note = clean_multiline(payload.get("note"))[:NOTE_MAX]
        with self.db._lock, self.db._connect() as conn:
            conn.execute(
                "UPDATE team_prompts SET review_status=? WHERE team_id=? AND id=?",
                (decision, team_id, prompt_id),
            )
            self._log_review(
                conn, scope="team_prompt", target_id=prompt_id, team_id=team_id,
                actor=actor, decision=decision, note=note,
            )
        self.db.log_audit(actor["id"], clean(actor.get("username")), "team.prompt.review", f"{team_id}:{prompt_id}", "", {"decision": decision})
        return {"ok": True, "id": prompt_id, "review_status": decision, "version": int(current["version"])}

    def _log_review(
        self, conn: Any, *, scope: str, target_id: str, team_id: str,
        actor: dict[str, Any], decision: str, note: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO prompt_reviews(
                id, scope, target_id, team_id, reviewer_user_id, reviewer_username, decision, note, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id("rev"), scope, target_id, team_id,
                actor["id"], clean(actor.get("username")), decision, note[:NOTE_MAX], now_iso(),
            ),
        )

    def review_history(self, scope: str, target_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Append-only review audit trail for one target."""
        self._ensure_schema()
        capped = max(1, min(200, int(limit or 50)))
        with self.db._lock, self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM prompt_reviews
                WHERE scope=? AND target_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?
                """,
                (scope, target_id, capped),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "scope": row["scope"],
                "target_id": row["target_id"],
                "team_id": row["team_id"],
                "reviewer_user_id": row["reviewer_user_id"],
                "reviewer_username": clean(row["reviewer_username"]),
                "decision": row["decision"],
                "decision_label": {
                    "approved": "通过",
                    "rejected": "驳回",
                    "withdrawn": "撤回",
                    "pending": "待审",
                }.get(row["decision"], row["decision"]),
                "note": clean(row["note"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def log_submission_review(
        self,
        conn: Any,
        *,
        actor: dict[str, Any],
        submission_id: str,
        decision: str,
        note: str = "",
    ) -> None:
        """Called by AuthDB when a prompt submission is approved / rejected / withdrawn."""
        self._log_review(
            conn, scope="submission", target_id=submission_id, team_id="",
            actor=actor, decision=decision, note=note,
        )

