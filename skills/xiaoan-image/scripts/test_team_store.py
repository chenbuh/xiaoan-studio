"""阶段 4「团队协作」测试：角色权限、成员规则、提示词版本与审核历史、HTTP 端到端。"""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import team_store as ts  # noqa: E402
from auth_db import AuthDB  # noqa: E402


class PermissionMatrixTests(unittest.TestCase):
    def test_role_capabilities(self) -> None:
        self.assertTrue(ts.can(ts.ROLE_OWNER, "team.delete"))
        self.assertTrue(ts.can(ts.ROLE_OWNER, "prompt.write"))
        self.assertTrue(ts.can(ts.ROLE_ADMIN, "member.manage"))
        self.assertFalse(ts.can(ts.ROLE_ADMIN, "team.delete"))
        self.assertFalse(ts.can(ts.ROLE_ADMIN, "team.transfer"))
        self.assertTrue(ts.can(ts.ROLE_EDITOR, "prompt.write"))
        self.assertFalse(ts.can(ts.ROLE_EDITOR, "prompt.delete"))
        self.assertFalse(ts.can(ts.ROLE_EDITOR, "member.manage"))
        self.assertTrue(ts.can(ts.ROLE_VIEWER, "prompt.view"))
        self.assertFalse(ts.can(ts.ROLE_VIEWER, "prompt.write"))

    def test_unknown_capability_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ts.can(ts.ROLE_OWNER, "nope")

    def test_matrix_export_shape(self) -> None:
        matrix = {row["capability"]: row["roles"] for row in ts.permission_matrix()}
        self.assertIn("prompt.write", matrix)
        self.assertEqual(matrix["team.delete"], [ts.ROLE_OWNER])


class DiffTests(unittest.TestCase):
    def test_scalar_and_tag_diff(self) -> None:
        changes = ts.diff_snapshots(
            {"title": "旧", "prompt": "a", "category": "", "tags": ["x", "y"], "image_model": ""},
            {"title": "新", "prompt": "a", "category": "", "tags": ["y", "z"], "image_model": ""},
        )
        by_field = {change["field"]: change for change in changes}
        self.assertNotIn("prompt", by_field)
        self.assertEqual(by_field["title"]["before"], "旧")
        self.assertEqual(by_field["tags"]["added"], ["z"])
        self.assertEqual(by_field["tags"]["removed"], ["x"])

    def test_text_diff_summary(self) -> None:
        changes = ts.diff_snapshots(
            {"prompt": "第一行\n第二行"},
            {"prompt": "第一行\n第二行改"},
        )
        self.assertEqual(changes[0]["field"], "prompt")
        self.assertIn("字数", changes[0]["summary"])

    def test_identical_snapshots_have_no_changes(self) -> None:
        snapshot = {"title": "a", "prompt": "b", "category": "", "tags": [], "image_model": ""}
        self.assertEqual(ts.diff_snapshots(snapshot, dict(snapshot)), [])


class TeamStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.db = AuthDB(self.data_dir)
        admin = self.db.setup_initial_admin("admin_root", "AdminPassword#99")
        self.admin_id = admin["id"] if "id" in admin else admin["user"]["id"]
        self.owner = self._user("owner_one", "user")
        self.editor = self._user("editor_one", "user")
        self.viewer = self._user("viewer_one", "user")
        self.outsider = self._user("outsider_one", "user")
        self.store = self.db.teams

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _user(self, username: str, role: str) -> dict:
        created = self.db.create_user_by_admin(
            {"id": self.admin_id, "username": "admin_root"},
            {"username": username, "password": "Password#12345", "role": role},
        )
        return created["user"] if isinstance(created, dict) and "user" in created else created

    def _team(self) -> dict:
        return self.store.create_team(self.owner, {"name": "设计小组"})

    def _add(self, team_id: str, user: dict, role: str, *, accept: bool = True) -> None:
        self.store.invite_member(team_id, self.owner, {"username": user["username"], "role": role})
        if accept:
            self.store.accept_invite(team_id, user)


class TeamMembershipTests(TeamStoreTestCase):
    def test_create_team_assigns_single_owner(self) -> None:
        team = self._team()
        self.assertEqual(team["name"], "设计小组")
        self.assertEqual(team["my_role"], ts.ROLE_OWNER)
        self.assertEqual(len(team["members"]), 1)
        self.assertEqual(team["members"][0]["status"], ts.STATUS_ACTIVE)
        self.assertIn("team.delete", team["capabilities"])
        self.assertNotIn("anything", team["capabilities"])

    def test_invite_requires_acceptance(self) -> None:
        team = self._team()
        self.store.invite_member(team["id"], self.owner, {"username": self.editor["username"], "role": ts.ROLE_EDITOR})
        pending = self.store.user_teams(self.editor["id"])
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["my_status"], ts.STATUS_INVITED)
        with self.assertRaises(PermissionError):
            self.store.team_detail(team["id"], self.editor["id"])
        self.store.accept_invite(team["id"], self.editor)
        detail = self.store.team_detail(team["id"], self.editor["id"])
        self.assertEqual(detail["my_role"], ts.ROLE_EDITOR)

    def test_invite_unknown_user_is_explicit(self) -> None:
        team = self._team()
        with self.assertRaises(ValueError) as ctx:
            self.store.invite_member(team["id"], self.owner, {"username": "ghost_user", "role": ts.ROLE_VIEWER})
        self.assertIn("用户不存在", str(ctx.exception))

    def test_cannot_invite_as_owner(self) -> None:
        team = self._team()
        with self.assertRaises(ValueError):
            self.store.invite_member(team["id"], self.owner, {"username": self.editor["username"], "role": ts.ROLE_OWNER})

    def test_outsider_sees_nothing(self) -> None:
        team = self._team()
        with self.assertRaises(PermissionError) as ctx:
            self.store.team_detail(team["id"], self.outsider["id"])
        self.assertEqual(str(ctx.exception), "无权访问该团队资源")
        self.assertEqual(self.store.user_teams(self.outsider["id"]), [])

    def test_role_change_rules(self) -> None:
        team = self._team()
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        updated = self.store.update_member_role(
            team["id"], self.owner, {"user_id": self.editor["id"], "role": ts.ROLE_VIEWER}
        )
        roles = {m["user_id"]: m["role"] for m in updated["members"]}
        self.assertEqual(roles[self.editor["id"]], ts.ROLE_VIEWER)

        with self.assertRaises(ValueError):
            self.store.update_member_role(
                team["id"], self.owner, {"user_id": self.editor["id"], "role": ts.ROLE_OWNER}
            )

    def test_admin_cannot_promote_to_admin(self) -> None:
        team = self._team()
        self._add(team["id"], self.viewer, ts.ROLE_ADMIN)
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        # 管理员不能把别人提到同级或更高
        with self.assertRaises(PermissionError):
            self.store.update_member_role(
                team["id"], self.viewer, {"user_id": self.editor["id"], "role": ts.ROLE_ADMIN}
            )
        # 所有者受保护：任何角色调整都会先被这条规则挡下
        with self.assertRaises(ValueError) as ctx:
            self.store.update_member_role(
                team["id"], self.viewer, {"user_id": self.owner["id"], "role": ts.ROLE_EDITOR}
            )
        self.assertIn("所有者", str(ctx.exception))
        # 管理员可以把编辑者降到查看者
        updated = self.store.update_member_role(
            team["id"], self.viewer, {"user_id": self.editor["id"], "role": ts.ROLE_VIEWER}
        )
        roles = {m["user_id"]: m["role"] for m in updated["members"]}
        self.assertEqual(roles[self.editor["id"]], ts.ROLE_VIEWER)

    def test_member_cannot_manage_without_permission(self) -> None:
        team = self._team()
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        with self.assertRaises(PermissionError):
            self.store.invite_member(team["id"], self.editor, {"username": self.outsider["username"], "role": ts.ROLE_VIEWER})

    def test_owner_cannot_leave_and_transfer_works(self) -> None:
        team = self._team()
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        with self.assertRaises(ValueError) as ctx:
            self.store.leave_team(team["id"], self.owner)
        self.assertIn("转让", str(ctx.exception))

        transferred = self.store.transfer_owner(team["id"], self.owner, {"user_id": self.editor["id"]})
        roles = {m["user_id"]: m["role"] for m in transferred["members"]}
        self.assertEqual(roles[self.editor["id"]], ts.ROLE_OWNER)
        self.assertEqual(roles[self.owner["id"]], ts.ROLE_ADMIN)

        # 原 owner 现在可以退出
        left = self.store.leave_team(team["id"], self.owner)
        self.assertTrue(left["left"])

    def test_cannot_remove_owner(self) -> None:
        team = self._team()
        with self.assertRaises(ValueError):
            self.store.remove_member(team["id"], self.owner, {"user_id": self.owner["id"]})

    def test_delete_team_requires_owner_and_cascades(self) -> None:
        team = self._team()
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        self.store.create_prompt(team["id"], self.owner, {"prompt": "共享提示词"})
        with self.assertRaises(PermissionError):
            self.store.delete_team(team["id"], self.editor)
        result = self.store.delete_team(team["id"], self.owner)
        self.assertTrue(result["deleted"])
        self.assertEqual(self.store.user_teams(self.owner["id"]), [])
        # 团队删除后不再对任何非成员暴露其存在
        with self.assertRaises(PermissionError):
            self.store.team_detail(team["id"], self.owner["id"])


class TeamPromptVersionTests(TeamStoreTestCase):
    def test_create_update_and_diff(self) -> None:
        team = self._team()
        created = self.store.create_prompt(
            team["id"], self.owner, {"title": "夏日", "prompt": "金色沙滩", "tags": ["夏天"]}
        )
        self.assertEqual(created["version"], 1)
        self.assertEqual(len(created["versions"]), 1)
        self.assertEqual(created["versions"][0]["action"], "create")
        self.assertEqual(created["review_status"], "pending")

        updated = self.store.update_prompt(
            team["id"], self.owner, created["id"],
            {"title": "夏日 2", "prompt": "金色沙滩 日落", "tags": ["夏天", "日落"]},
        )
        self.assertEqual(updated["version"], 2)
        self.assertEqual(len(updated["versions"]), 2)
        latest = updated["versions"][0]
        self.assertEqual(latest["action"], "update")
        fields = {change["field"] for change in latest["changes"]}
        self.assertEqual(fields, {"title", "prompt", "tags"})
        self.assertIn("日落", latest["snapshot"]["tags"])

    def test_unchanged_update_does_not_create_version(self) -> None:
        team = self._team()
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "内容"})
        same = self.store.update_prompt(team["id"], self.owner, created["id"], {"prompt": "内容"})
        self.assertEqual(same["version"], 1)

    def test_restore_creates_new_version_not_rewrite(self) -> None:
        team = self._team()
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "版本一"})
        self.store.update_prompt(team["id"], self.owner, created["id"], {"prompt": "版本二"})
        restored = self.store.restore_version(team["id"], self.owner, created["id"], {"version": 1})
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["prompt"], "版本一")
        self.assertEqual(restored["versions"][0]["action"], "restore")
        self.assertIn("恢复自 v1", restored["versions"][0]["note"])
        # 历史仍然保留三条
        self.assertEqual([row["version"] for row in restored["versions"]], [3, 2, 1])

    def test_restore_unknown_version(self) -> None:
        team = self._team()
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "x"})
        with self.assertRaises(ValueError):
            self.store.restore_version(team["id"], self.owner, created["id"], {"version": 99})

    def test_delete_and_restore_deleted(self) -> None:
        team = self._team()
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "要删的"})
        self.store.delete_prompt(team["id"], self.owner, created["id"])
        self.assertEqual(self.store.list_prompts(team["id"], self.owner["id"]), [])
        hidden = self.store.get_prompt(team["id"], self.owner, created["id"])
        self.assertTrue(hidden["deleted"])
        restored = self.store.restore_version(team["id"], self.owner, created["id"], {"version": 1})
        self.assertFalse(restored["deleted"])
        self.assertEqual(restored["prompt"], "要删的")

    def test_viewer_cannot_write_editor_cannot_delete(self) -> None:
        team = self._team()
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        self._add(team["id"], self.viewer, ts.ROLE_VIEWER)
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "共享"})

        with self.assertRaises(PermissionError):
            self.store.create_prompt(team["id"], self.viewer, {"prompt": "偷写"})
        with self.assertRaises(PermissionError):
            self.store.update_prompt(team["id"], self.viewer, created["id"], {"prompt": "偷改"})

        edited = self.store.update_prompt(team["id"], self.editor, created["id"], {"prompt": "编辑者改的"})
        self.assertEqual(edited["version"], 2)
        with self.assertRaises(PermissionError):
            self.store.delete_prompt(team["id"], self.editor, created["id"])

    def test_outsider_cannot_read_prompt(self) -> None:
        team = self._team()
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "私有"})
        with self.assertRaises(PermissionError):
            self.store.get_prompt(team["id"], self.outsider, created["id"])

    def test_team_prompts_are_isolated_between_teams(self) -> None:
        team_a = self.store.create_team(self.owner, {"name": "A 组"})
        team_b = self.store.create_team(self.owner, {"name": "B 组"})
        created = self.store.create_prompt(team_a["id"], self.owner, {"prompt": "只属于 A"})
        self.assertEqual(self.store.list_prompts(team_b["id"], self.owner["id"]), [])
        with self.assertRaises(ValueError):
            self.store.get_prompt(team_b["id"], self.owner, created["id"])

    def test_empty_prompt_rejected(self) -> None:
        team = self._team()
        with self.assertRaises(ValueError):
            self.store.create_prompt(team["id"], self.owner, {"prompt": "   "})


class ReviewHistoryTests(TeamStoreTestCase):
    def test_team_prompt_review_history_is_append_only(self) -> None:
        team = self._team()
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "待审内容"})
        self.store.review_prompt(team["id"], self.owner, created["id"], {"decision": "rejected", "note": "不够具体"})
        detail = self.store.get_prompt(team["id"], self.owner, created["id"])
        self.assertEqual(detail["review_status"], "rejected")

        self.store.review_prompt(team["id"], self.owner, created["id"], {"decision": "approved", "note": "已完善"})
        history = self.store.review_history("team_prompt", created["id"])
        self.assertEqual(len(history), 2)
        self.assertEqual([row["decision"] for row in history], ["approved", "rejected"])
        self.assertEqual(history[0]["note"], "已完善")
        self.assertEqual(history[0]["decision_label"], "通过")
        self.assertEqual(history[0]["reviewer_username"], "owner_one")

    def test_editor_cannot_review(self) -> None:
        team = self._team()
        self._add(team["id"], self.editor, ts.ROLE_EDITOR)
        created = self.store.create_prompt(team["id"], self.owner, {"prompt": "x"})
        with self.assertRaises(PermissionError):
            self.store.review_prompt(team["id"], self.editor, created["id"], {"decision": "approved"})

    def test_submission_review_logged(self) -> None:
        """审核历史只追加：同一投稿两次审核留两条记录。"""
        submitted = self.db.create_submission(
            self.editor,
            {"title": "投稿标题", "prompt": "投稿内容", "category": "人像"},
        )
        sub_id = submitted["id"]
        admin_actor = {"id": self.admin_id, "username": "admin_root"}
        with self.db._lock, self.db._connect() as conn:
            self.db.teams.log_submission_review(
                conn, actor=admin_actor, submission_id=sub_id, decision="rejected", note="不够具体",
            )
        with self.db._lock, self.db._connect() as conn:
            self.db.teams.log_submission_review(
                conn, actor=admin_actor, submission_id=sub_id, decision="approved", note="已完善",
            )
        history = self.store.review_history("submission", sub_id)
        self.assertEqual(len(history), 2)
        self.assertEqual([row["decision"] for row in history], ["approved", "rejected"])
        self.assertEqual(history[0]["note"], "已完善")
        self.assertEqual(history[0]["reviewer_username"], "admin_root")


class TeamHttpTests(unittest.TestCase):
    """HTTP 端到端：服务端逐接口鉴权，前端隐藏控件不算权限。"""

    PASSWORD = "TeamPassword#99"

    def setUp(self) -> None:
        from prompt_studio import (
            AppServer,
            EphemeralRefStore,
            Gallery,
            Jobs,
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
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

        self.admin = _Client(self.base_url)
        status, payload = self.admin.post_json(
            "/api/auth/setup", {"username": "admin_team", "password": self.PASSWORD}
        )
        self.assertEqual(status, 201, payload)
        for username in ("owner_http", "editor_http", "outsider_http"):
            status, created = self.admin.post_json(
                "/api/admin/users/create",
                {"username": username, "password": self.PASSWORD, "role": "user"},
            )
            self.assertIn(status, (200, 201), created)
        self.owner = self._login("owner_http")
        self.editor = self._login("editor_http")
        self.outsider = self._login("outsider_http")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _login(self, username: str):
        from test_auth_and_admin import _Client

        client = _Client(self.base_url)
        status, payload = client.post_json(
            "/api/auth/login", {"username": username, "password": self.PASSWORD}
        )
        self.assertEqual(status, 200, payload)
        return client

    def test_permission_enforced_server_side(self) -> None:
        status, snapshot = self.owner.get_json("/api/teams")
        self.assertEqual(status, 200, snapshot)
        self.assertEqual(snapshot["teams"], [])
        self.assertTrue(snapshot["permissions"])

        status, team = self.owner.post_json("/api/teams", {"name": "HTTP 小组"})
        self.assertEqual(status, 201, team)
        team_id = team["id"]
        self.assertEqual(team["my_role"], ts.ROLE_OWNER)

        # 邀请 → 未接受前看不到详情
        status, invited = self.owner.post_json(
            f"/api/teams/{team_id}/invite", {"username": "editor_http", "role": ts.ROLE_EDITOR}
        )
        self.assertEqual(status, 200, invited)
        status, err = self.editor.get_json(f"/api/teams/{team_id}")
        self.assertEqual(status, 403)
        self.assertIn("无权访问", err["error"])

        status, accepted = self.editor.post_json(f"/api/teams/{team_id}/accept", {})
        self.assertEqual(status, 200, accepted)
        status, detail = self.editor.get_json(f"/api/teams/{team_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["my_role"], ts.ROLE_EDITOR)
        self.assertNotIn("prompt.delete", detail["capabilities"])

        # 编辑者可以写，但不能删、不能管成员
        status, prompt = self.editor.post_json(
            f"/api/teams/{team_id}/prompts", {"title": "共享", "prompt": "内容一"}
        )
        self.assertEqual(status, 201, prompt)
        prompt_id = prompt["id"]
        status, err = self.editor.post_json(f"/api/teams/{team_id}/prompts/{prompt_id}/delete", {})
        self.assertEqual(status, 403)
        status, err = self.editor.post_json(
            f"/api/teams/{team_id}/invite", {"username": "outsider_http", "role": ts.ROLE_VIEWER}
        )
        self.assertEqual(status, 403)

        # 非成员任何接口都 403 且不泄露团队是否存在
        status, err = self.outsider.get_json(f"/api/teams/{team_id}")
        self.assertEqual(status, 403)
        status, err = self.outsider.get_json("/api/teams/team_doesnotexist")
        self.assertEqual(status, 403)
        self.assertEqual(err["error"], "无权访问该团队资源")

        # 版本与审核历史
        status, updated = self.editor.post_json(
            f"/api/teams/{team_id}/prompts/{prompt_id}/update", {"prompt": "内容二"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(len(updated["versions"]), 2)

        status, restored = self.owner.post_json(
            f"/api/teams/{team_id}/prompts/{prompt_id}/restore", {"version": 1}
        )
        self.assertEqual(status, 200)
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["prompt"], "内容一")

        status, err = self.editor.post_json(
            f"/api/teams/{team_id}/prompts/{prompt_id}/review", {"decision": "approved"}
        )
        self.assertEqual(status, 403)
        status, reviewed = self.owner.post_json(
            f"/api/teams/{team_id}/prompts/{prompt_id}/review",
            {"decision": "approved", "note": "很好"},
        )
        self.assertEqual(status, 200)
        status, detail = self.owner.get_json(f"/api/teams/{team_id}/prompts/{prompt_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["review_status"], "approved")
        self.assertEqual(len(detail["reviews"]), 1)
        self.assertEqual(detail["reviews"][0]["reviewer_username"], "owner_http")

        # 只有所有者能删团队
        status, err = self.editor.post_json(f"/api/teams/{team_id}/delete", {})
        self.assertEqual(status, 403)
        status, deleted = self.owner.post_json(f"/api/teams/{team_id}/delete", {})
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])

    def test_team_writes_require_csrf(self) -> None:
        status, team = self.owner.post_json("/api/teams", {"name": "CSRF 小组"})
        self.assertEqual(status, 201)
        status, _ = self.owner.post_json(
            f"/api/teams/{team['id']}/invite",
            {"username": "editor_http", "role": ts.ROLE_VIEWER},
            include_csrf=False,
        )
        self.assertEqual(status, 403)

    def test_validation_errors_are_bad_request(self) -> None:
        status, err = self.owner.post_json("/api/teams", {"name": ""})
        self.assertEqual(status, 400)
        self.assertIn("团队名称", err["error"])
        status, team = self.owner.post_json("/api/teams", {"name": "校验小组"})
        status, err = self.owner.post_json(
            f"/api/teams/{team['id']}/invite", {"username": "ghost", "role": ts.ROLE_VIEWER}
        )
        self.assertEqual(status, 400)
        self.assertIn("用户不存在", err["error"])
        status, err = self.owner.post_json(
            f"/api/teams/{team['id']}/invite", {"username": "editor_http", "role": "owner"}
        )
        self.assertEqual(status, 400)
