import base64
import http.cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from urllib.parse import parse_qs, urlparse
import urllib.request
from pathlib import Path

from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
DEPLOY_IDP_DIR = SCRIPTS_DIR.parents[2] / "deploy" / "oauth-idp"
for p in (SCRIPTS_DIR, DEPLOY_IDP_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from auth_db import AuthDB  # noqa: E402
from oauth_idp_server import OAuthIdPServer, OAuthIdPStore, _SlidingRateLimiter  # noqa: E402
from prompt_studio import (  # noqa: E402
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
from user_workspace import UserWorkspaceManager  # noqa: E402


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _MockNewApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *, modern_refresh_only: bool = False) -> None:
        super().__init__(("127.0.0.1", 0), _MockNewApiHandler)
        self.modern_refresh_only = modern_refresh_only
        self.users = {
            "101": {
                "id": 101,
                "username": "newapi_alice",
                "display_name": "主站Alice",
                "email": "alice@22codex.xyz",
                "group": "vip",
                "quota": 6250000,      # $12.50 at 500000/USD
                "used_quota": 1500000, # $3.00
                "request_count": 42,
                "panel_token": "nap_panel_token_alice_101",
                "session_jwt": "jwt_session_alice_101",
                "refresh_cookie": "refresh_alice_101",
            },
            "202": {
                "id": 202,
                "username": "newapi_bob",
                "display_name": "主站Bob",
                "email": "bob@22codex.xyz",
                "group": "default",
                "quota": 1000000,
                "used_quota": 500000,
                "request_count": 10,
                "panel_token": "nap_panel_token_bob_202",
                "session_jwt": "jwt_session_bob_202",
                "refresh_cookie": "refresh_bob_202",
            },
        }
        self.tokens_by_uid = {
            "101": [
                {
                    "id": 11,
                    "name": "生图Seedream专用",
                    "key": "sk-alice-seedream-****1111",
                    "raw_key": "sk-alice-seedream-real-secret-key-1111",
                    "status": 1,
                    "remain_quota": 2500000,
                    "used_quota": 500000,
                    "unlimited_quota": False,
                    "expired_time": -1,
                    "group": "Seedream官方",
                    "models": "",
                },
                {
                    "id": 12,
                    "name": "已停用测试Key",
                    "key": "sk-alice-disabled-****2222",
                    "raw_key": "sk-alice-disabled-real-secret-key-2222",
                    "status": 2,
                    "remain_quota": 0,
                    "used_quota": 0,
                    "unlimited_quota": False,
                    "expired_time": -1,
                    "group": "default",
                    "models": "",
                },
            ],
            "202": [
                {
                    "id": 21,
                    "name": "Bob个人Key",
                    "key": "sk-bob-only-****9999",
                    "raw_key": "sk-bob-only-real-secret-key-9999",
                    "status": 1,
                    "remain_quota": 500000,
                    "used_quota": 0,
                    "unlimited_quota": False,
                    "expired_time": -1,
                    "group": "default",
                    "models": "",
                }
            ],
        }


class _MockNewApiHandler(BaseHTTPRequestHandler):
    server: _MockNewApiServer

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _json(self, data: dict, status: int = 200) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _auth_uid(self) -> str | None:
        if not self.server.modern_refresh_only:
            cookie = self.headers.get("Cookie", "")
            m = re.search(r"mock_newapi_uid=(\d+)", cookie)
            if m and m.group(1) in self.server.users:
                return m.group(1)
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            tok = auth[7:].strip()
            for uid, u in self.server.users.items():
                if tok == u.get("session_jwt"):
                    return uid
            uid_hdr = self.headers.get("New-Api-User", "")
            if uid_hdr in self.server.users and tok == self.server.users[uid_hdr]["panel_token"]:
                return uid_hdr
        return None

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/status":
            self._json({"success": True, "data": {"quota_per_unit": 500000, "usd_exchange_rate": 7.3}})
            return
        uid = self._auth_uid()
        if not uid:
            self._json({"success": False, "message": "Unauthorized"}, 401)
            return
        if path == "/api/user/self":
            self._json({"success": True, "data": self.server.users[uid]})
            return
        if path == "/api/user/token":
            self._json({"success": True, "data": self.server.users[uid]["panel_token"]})
            return
        if path == "/api/token/":
            items = [{k: v for k, v in it.items() if k != "raw_key"} for it in self.server.tokens_by_uid.get(uid, [])]
            self._json({"success": True, "data": {"items": items}})
            return
        self._json({"success": False, "message": "not found"}, 404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/user/auth/refresh":
            cookie = self.headers.get("Cookie", "")
            m = re.search(r"new_api_refresh=([^;\s]+)", cookie)
            if m:
                val = m.group(1)
                for uid, u in self.server.users.items():
                    if val == u.get("refresh_cookie"):
                        self._json({
                            "success": True,
                            "data": {
                                "access_token": u["session_jwt"],
                                "token_type": "Bearer",
                                "user": u,
                            },
                        })
                        return
            self._json({"success": False, "code": "AUTH_UNAUTHORIZED", "message": "Unauthorized"}, 401)
            return
        uid = self._auth_uid()
        if not uid:
            self._json({"success": False, "message": "Unauthorized"}, 401)
            return
        m = re.fullmatch(r"/api/token/(\d+)/key", path)
        if m:
            tid = int(m.group(1))
            hit = next((it for it in self.server.tokens_by_uid.get(uid, []) if it["id"] == tid), None)
            if not hit:
                self._json({"success": False, "message": "not found"}, 404)
                return
            self._json({"success": True, "data": {"key": hit["raw_key"].removeprefix("sk-")}})
            return
        self._json({"success": False, "message": "not found"}, 404)


class _BrowserSession:
    def __init__(self) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            _NoRedirect(),
        )
        self.csrf_token = ""

    def set_cookie(self, domain: str, name: str, value: str) -> None:
        ck = http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False,
            domain=domain, domain_specified=True, domain_initial_dot=False,
            path="/", path_specified=True, secure=False, expires=None,
            discard=True, comment=None, comment_url=None, rest={}, rfc2109=False,
        )
        self.jar.set_cookie(ck)

    def req(
        self,
        method: str,
        url: str,
        *,
        json_body: dict | None = None,
        form_body: dict | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        headers: dict[str, str] = {}
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            parsed = urlparse(url)
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
            headers["X-Request-Timestamp"] = str(int(time.time()))
            if self.csrf_token:
                headers["X-CSRF-Token"] = self.csrf_token
        elif form_body is not None:
            from urllib.parse import urlencode
            data = urlencode(form_body).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=10) as resp:
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, raw, hdrs
        except urllib.error.HTTPError as err:
            try:
                raw = err.read()
                hdrs = {k.lower(): v for k, v in err.headers.items()}
                return err.code, raw, hdrs
            finally:
                err.close()

    def json_req(self, method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
        st, raw, _ = self.req(method, url, json_body=body)
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if isinstance(data, dict) and data.get("csrf_token"):
            self.csrf_token = str(data["csrf_token"])
        return st, data


class OAuthAndProfileE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

        # 1. Mock New API upstream
        self.mock_newapi = _MockNewApiServer()
        self.newapi_url = f"http://127.0.0.1:{self.mock_newapi.server_address[1]}"
        threading.Thread(target=self.mock_newapi.serve_forever, daemon=True).start()

        # 2. Real xiaoan-oauth-idp sidecar server
        self.idp_store = OAuthIdPStore(self.root / "idp_data")
        self.client_id = "xiaoan-studio-test"
        self.client_secret = "super-strong-oauth-client-secret-2026"
        self.idp = OAuthIdPServer(
            ("127.0.0.1", 0),
            store=self.idp_store,
            newapi_internal_url=self.newapi_url,
            newapi_public_url=self.newapi_url,
            client_id=self.client_id,
            client_secret=self.client_secret,
            allowed_redirect_uris=[],
        )
        self.idp_url = f"http://127.0.0.1:{self.idp.server_address[1]}"
        threading.Thread(target=self.idp.serve_forever, daemon=True).start()

        # 3. Real 小安工作台 AppServer
        self.data_dir = self.root / "studio_data"
        self.auth_db = AuthDB(self.data_dir)
        self.lib = Library(
            storage_path=self.data_dir / "prompts" / "my-prompts.json",
            covers_dir=self.data_dir / "prompts" / "prompt-covers",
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
        legacy_out = self.root / "legacy_out"
        legacy_out.mkdir(parents=True)
        self.studio = AppServer(
            ("127.0.0.1", 0),
            self.lib,
            Settings(self.root / "legacy_settings.json"),
            Gallery(legacy_out),
            Jobs(Gallery(legacy_out), Settings(self.root / "legacy_settings.json")),
            "tok",
            {"source": "default", "locked": False, "default_path": legacy_out},
            auth_db=self.auth_db,
            workspace_manager=self.ws_mgr,
            allow_any_host=False,
        )
        self.studio_url = f"http://127.0.0.1:{self.studio.server_address[1]}"
        threading.Thread(target=self.studio.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.studio.shutdown()
        self.studio.server_close()
        self.idp.shutdown()
        self.idp.server_close()
        self.mock_newapi.shutdown()
        self.mock_newapi.server_close()
        self._tmp.cleanup()

    def _start_oauth_consent(self, browser: _BrowserSession, newapi_uid: str, action: str = "login") -> tuple[str, str]:
        browser.set_cookie("127.0.0.1", "mock_newapi_uid", newapi_uid)
        st, _, hdrs = browser.req("GET", f"{self.studio_url}/api/auth/oauth/start?action={action}")
        self.assertEqual(st, 302)
        auth_loc = hdrs["location"]
        self.assertIn("code_challenge_method=S256", auth_loc)

        # Render consent page on IdP
        st, body, _ = browser.req("GET", auth_loc)
        self.assertEqual(st, 200)
        html_text = body.decode("utf-8")
        m_nonce = re.search(r'name="nonce"\s+value="([^"]+)"', html_text)
        self.assertIsNotNone(m_nonce)
        return m_nonce.group(1), html_text

    def _approve_oauth_consent(
        self,
        browser: _BrowserSession,
        nonce: str,
        newapi_uid: str,
        *,
        include_panel_token: bool = True,
    ) -> tuple[int, str]:
        form_body = {"nonce": nonce, "decision": "approve"}
        if include_panel_token:
            form_body["panel_access_token"] = self.mock_newapi.users[newapi_uid]["panel_token"]

        # Approve consent -> redirect back with code & state
        st, _, hdrs2 = browser.req(
            "POST",
            f"{self.idp_url}/oauth2/authorize",
            form_body=form_body,
        )
        self.assertEqual(st, 302)
        cb_url = hdrs2["location"]

        # Studio callback exchanges code + PKCE, redirects to binding, login, or profile
        st, _, hdrs3 = browser.req("GET", cb_url)
        return st, hdrs3.get("location", "")

    def _run_oauth_flow(
        self,
        browser: _BrowserSession,
        newapi_uid: str,
        action: str = "login",
        *,
        include_panel_token: bool = True,
    ) -> tuple[int, str]:
        nonce, _ = self._start_oauth_consent(browser, newapi_uid, action)
        return self._approve_oauth_consent(
            browser,
            nonce,
            newapi_uid,
            include_panel_token=include_panel_token,
        )

    def _configure_linking(self, *, quick: bool = False) -> dict:
        admin = _BrowserSession()
        st, created = admin.json_req("POST", f"{self.studio_url}/api/auth/setup", {
            "username": "admin_main", "password": "AdminMainPass#2026",
        })
        self.assertEqual(st, 201)
        actor = created["user"]
        self.auth_db.update_system_settings(actor, {"captcha_on_register": False})
        self.auth_db.update_oauth_config(actor, {
            "oauth_enabled": True, "oauth_auto_register": quick,
            "oauth_base_url": f"{self.idp_url}/oauth2",
            "oauth_client_id": self.client_id, "oauth_client_secret": self.client_secret,
        })
        return actor

    def _pending(self, browser: _BrowserSession) -> dict:
        st, result = browser.json_req("GET", f"{self.studio_url}/api/auth/status")
        self.assertEqual(st, 200)
        self.assertFalse(result["authenticated"])
        self.assertTrue(result["oauth_pending"])
        self.assertNotIn("access_token", json.dumps(result))
        return result["oauth_pending"]

    def _confirm_quick_signup(self, browser: _BrowserSession, location: str) -> None:
        self.assertEqual(location, "/#/agent?oauth_link=1")
        pending = self._pending(browser)
        self.assertTrue(pending["quick_register"])
        st, result = browser.json_req("POST", f"{self.studio_url}/api/auth/register", {
            "use_oauth_profile": True, "oauth_link_id": pending["id"],
        })
        self.assertEqual(st, 201, result.get("error"))
        self.assertEqual(result["user"]["auth_source"], "oauth")
        self.assertFalse(result["user"]["has_local_password"])

    def test_link_status_distinguishes_missing_cancelled_expired_and_changed(self) -> None:
        actor = self._configure_linking()
        browser = _BrowserSession()
        url = f"{self.studio_url}/api/auth/status"

        def reason(client):
            code, status = client.json_req("GET", url)
            self.assertEqual(code, 200)
            self.assertFalse(status.get("oauth_pending"))
            return status.get("oauth_link_error")

        self._run_oauth_flow(browser, "101")
        original = self._pending(browser)
        self.assertEqual(reason(_BrowserSession()), "missing_cookie")
        self.assertEqual(self._pending(browser), original)
        with self.auth_db._connect() as conn:
            conn.execute("DELETE FROM pending_oauth_links")
        self.assertEqual(reason(browser), "unavailable")
        self._run_oauth_flow(browser, "101", include_panel_token=False)
        with self.auth_db._connect() as conn:
            conn.execute("UPDATE pending_oauth_links SET expires_at=0")
        self.assertEqual(reason(browser), "expired")
        self._run_oauth_flow(browser, "101", include_panel_token=False)
        self.auth_db.update_oauth_config(actor, {"oauth_client_id": "changed-client"})
        self.assertEqual(reason(browser), "config_changed")

    def test_first_login_register_and_bind_then_return(self) -> None:
        self._configure_linking()
        browser = _BrowserSession()
        self.assertEqual(self._run_oauth_flow(browser, "101"), (302, "/#/agent?oauth_link=1"))
        pending = self._pending(browser)
        self.assertEqual(self._pending(browser)["id"], pending["id"])
        self.assertFalse(pending["quick_register"])
        self.assertEqual(pending["name"], "newapi_alice")
        with self.auth_db._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
            encrypted = conn.execute("SELECT payload_enc FROM pending_oauth_links").fetchone()[0]
            self.assertTrue(encrypted.startswith("v1:"))
        form = {"username": "local_alice", "password": "ExamplePass#2030", "oauth_link_id": pending["id"]}
        url = f"{self.studio_url}/api/auth/register"
        st, _ = browser.json_req("POST", url, {**form, "use_oauth_profile": True})
        self.assertEqual(st, 400)
        st, data = browser.json_req("POST", url, form)
        self.assertEqual(st, 201, data.get("error"))
        self.assertEqual(data["user"]["auth_source"], "both")
        uid = data["user"]["id"]
        self.assertTrue(self.auth_db.get_user_oauth_identity(uid))
        self.assertFalse(any(c.name == "xiaoan_oauth_link" for c in browser.jar))
        st, quota = browser.json_req("GET", f"{self.studio_url}/api/user/newapi/quota?refresh=1")
        self.assertEqual(st, 200)
        self.assertTrue(quota["bound"])
        second = _BrowserSession()
        self.assertEqual(self._run_oauth_flow(second, "101", include_panel_token=False), (302, "/#/agent"))
        self.assertEqual(second.json_req("GET", f"{self.studio_url}/api/auth/status")[1]["user"]["id"], uid)
        st, account = _BrowserSession().json_req("POST", f"{self.studio_url}/api/auth/login", {
            "username": form["username"], "password": form["password"],
        })
        self.assertEqual((st, account["user"]["id"]), (200, uid))

    def test_bind_existing_requires_confirmation_and_preserves_other_links(self) -> None:
        self._configure_linking(quick=True)
        account = {"username": "newapi_alice", "password": "ExamplePass#2030"}
        st, data = _BrowserSession().json_req("POST", f"{self.studio_url}/api/auth/register", account)
        self.assertEqual(st, 201)
        uid = data["user"]["id"]
        browser = _BrowserSession()
        self.assertEqual(self._run_oauth_flow(browser, "101"), (302, "/#/agent?oauth_link=1"))
        pending = self._pending(browser)
        self.assertIsNone(self.auth_db.get_user_oauth_identity(uid))
        url = f"{self.studio_url}/api/auth/login"
        form = {**account, "oauth_link_id": pending["id"]}
        self.assertEqual(browser.json_req("POST", url, {**form, "password": "wrong"})[0], 400)
        self.assertIsNone(self.auth_db.get_user_oauth_identity(uid))
        st, linked = browser.json_req("POST", url, form)
        self.assertEqual((st, linked["user"]["id"]), (200, uid))
        self.assertEqual(linked["user"]["auth_source"], "both")
        original = self.auth_db.get_user_oauth_identity(uid)["subject"]
        other = _BrowserSession()
        self.assertEqual(self._run_oauth_flow(other, "202"), (302, "/#/agent?oauth_link=1"))
        other_id = self._pending(other)["id"]
        st, _ = other.json_req("POST", url, {**account, "oauth_link_id": other_id})
        self.assertEqual(st, 400)
        self.assertEqual(self.auth_db.get_user_oauth_identity(uid)["subject"], original)
        self.assertEqual(self._pending(other)["id"], other_id)

    def test_link_registration_policy_cancel_expiry_and_atomic_conflict(self) -> None:
        actor = self._configure_linking(quick=True)
        browser = _BrowserSession()
        self._run_oauth_flow(browser, "101")
        link_id = self._pending(browser)["id"]
        url = f"{self.studio_url}/api/auth/register"
        form = {"use_oauth_profile": True, "oauth_link_id": link_id}
        self.auth_db.update_system_settings(actor, {"registration_mode": "closed"})
        self.assertEqual(browser.json_req("POST", url, form)[0], 400)
        self.auth_db.update_system_settings(actor, {"registration_mode": "invite", "captcha_on_register": True})
        self.assertEqual(browser.json_req("POST", url, form)[0], 400)
        self.auth_db.update_system_settings(actor, {"captcha_on_register": False})
        self.assertEqual(browser.json_req("POST", url, form)[0], 400)
        code = self.auth_db.create_invite(actor, {"max_uses": 1})["code"]
        self.assertEqual(browser.json_req("POST", url, {**form, "invite_code": code})[0], 201)
        self.assertEqual(self.auth_db.list_invites()[0]["used_count"], 1)
        self.auth_db.update_system_settings(actor, {"registration_mode": "open"})
        pending = _BrowserSession()
        self._run_oauth_flow(pending, "202")
        self.assertTrue(self._pending(pending))
        self.assertEqual(pending.json_req("POST", f"{self.studio_url}/api/auth/oauth/cancel", {})[0], 200)
        self.assertFalse(pending.json_req("GET", f"{self.studio_url}/api/auth/status")[1]["oauth_pending"])
        self._run_oauth_flow(pending, "202", include_panel_token=False)
        expired_id = self._pending(pending)["id"]
        with self.auth_db._connect() as conn:
            conn.execute("UPDATE pending_oauth_links SET expires_at=0")
        self.assertEqual(pending.json_req("POST", url, {**form, "oauth_link_id": expired_id})[0], 400)
        self._run_oauth_flow(pending, "202", include_panel_token=False)
        stale_id = self._pending(pending)["id"]
        winner = _BrowserSession()
        _, loc = self._run_oauth_flow(winner, "202", include_panel_token=False)
        self._confirm_quick_signup(winner, loc)
        self.assertEqual(pending.json_req("POST", url, {**form, "oauth_link_id": stale_id})[0], 400)
        with self.auth_db._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM user_oauth_identities").fetchone()[0], 2)

    def test_scoped_panel_token_is_reused_only_for_its_main_site_account(self) -> None:
        admin = _BrowserSession()
        st, created = admin.json_req("POST", f"{self.studio_url}/api/auth/setup", {
            "username": "admin_main",
            "password": "AdminMainPass#2026",
        })
        self.assertEqual(st, 201)
        self.auth_db.update_system_settings(created["user"], {"captcha_on_register": False})
        st, _ = admin.json_req("POST", f"{self.studio_url}/api/admin/oauth-config", {
            "oauth_enabled": True,
            "oauth_provider_name": "小安主站",
            "oauth_base_url": f"{self.idp_url}/oauth2",
            "oauth_client_id": self.client_id,
            "oauth_client_secret": self.client_secret,
            "oauth_scopes": "profile quota tokens",
            "oauth_auto_register": True,
            "oauth_allow_token_sync": True,
        })
        self.assertEqual(st, 200)

        alice = _BrowserSession()
        nonce, first_page = self._start_oauth_consent(alice, "101")
        self.assertRegex(first_page, r'name="panel_access_token"[^>]*required')
        self.assertIn('<details id="xa-panel-token-details" open>', first_page)
        self.assertIn("个人 → 安全与访问 → 访问令牌", first_page)
        st, first_location = self._approve_oauth_consent(alice, nonce, "101")
        self.assertEqual(st, 302)
        self._confirm_quick_signup(alice, first_location)

        conn = sqlite3.connect(self.idp_store.db_path)
        try:
            row = conn.execute(
                "SELECT token_enc FROM panel_access_tokens WHERE client_id=? AND newapi_user_id=?",
                (self.client_id, "101"),
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertTrue(row[0].startswith("v1:"))
        self.assertNotIn(self.mock_newapi.users["101"]["panel_token"], row[0])

        # Simulate an installation upgraded from the previous release: only the
        # old OAuth credential row remains, with its PAT encrypted under the old AAD.
        conn = sqlite3.connect(self.idp_store.db_path)
        try:
            legacy = conn.execute(
                "SELECT newapi_token_enc FROM oauth_tokens WHERE client_id=? AND newapi_user_id=? "
                "ORDER BY created_at DESC LIMIT 1",
                (self.client_id, "101"),
            ).fetchone()
            self.assertIsNotNone(legacy)
            self.assertTrue(legacy[0].startswith("v1:"))
            self.assertNotIn(self.mock_newapi.users["101"]["panel_token"], legacy[0])
            conn.execute(
                "DELETE FROM panel_access_tokens WHERE client_id=? AND newapi_user_id=?",
                (self.client_id, "101"),
            )
            conn.commit()
        finally:
            conn.close()

        # Reloading the SQLite-backed store models an IdP container restart.
        self.idp.store = OAuthIdPStore(self.root / "idp_data")

        status, raw, _ = alice.req(
            "POST",
            f"{self.idp_url}/oauth2/panel-token/status",
            form_body={"access_token": self.mock_newapi.users["101"]["session_jwt"]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["bound"])

        # The old encrypted OAuth credential should migrate on first return without a re-entry.
        nonce, returning_page = self._start_oauth_consent(alice, "101")
        self.assertNotRegex(returning_page, r'name="panel_access_token"[^>]*required')
        st, returning_location = self._approve_oauth_consent(
            alice,
            nonce,
            "101",
            include_panel_token=False,
        )
        self.assertEqual(st, 302)
        self.assertNotIn("oauth_error=", returning_location)
        self.assertIn('<details id="xa-panel-token-details">', returning_page)
        self.assertIn("更换令牌", returning_page)
        self.assertIn("无需重复填写", returning_page)
        self.assertNotIn(self.mock_newapi.users["101"]["panel_token"], returning_page)

        conn = sqlite3.connect(self.idp_store.db_path)
        try:
            migrated = conn.execute(
                "SELECT token_enc FROM panel_access_tokens WHERE client_id=? AND newapi_user_id=?",
                (self.client_id, "101"),
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(migrated)
        self.assertTrue(migrated[0].startswith("v1:"))
        self.assertNotIn(self.mock_newapi.users["101"]["panel_token"], migrated[0])

        # A revoked PAT is not silently accepted; the saved binding can be replaced.
        self.mock_newapi.users["101"]["panel_token"] = "nap_panel_token_alice_rotated_101"
        nonce, returning_page = self._start_oauth_consent(alice, "101")
        self.assertNotRegex(returning_page, r'name="panel_access_token"[^>]*required')
        st, body, headers = alice.req(
            "POST", f"{self.idp_url}/oauth2/authorize",
            form_body={"nonce": nonce, "decision": "approve"},
        )
        self.assertEqual(st, 200)
        self.assertNotIn("location", headers)
        replacement_page = body.decode("utf-8")
        self.assertIn("已保存的个人访问令牌校验失败", replacement_page)
        self.assertIn('<details id="xa-panel-token-details" open>', replacement_page)
        self.assertNotIn(self.mock_newapi.users["101"]["panel_token"], replacement_page)
        fresh = re.search(r'name="nonce"\s+value="([^"]+)"', replacement_page)
        self.assertIsNotNone(fresh)
        self.assertNotEqual(fresh.group(1), nonce)
        self.assertIsNone(self.idp_store.consume_consent_nonce(nonce))
        nonce = fresh.group(1)
        st, replacement_location = self._approve_oauth_consent(alice, nonce, "101")
        self.assertEqual(st, 302)
        self.assertNotIn("oauth_error=", replacement_location)

        # Once replaced, the same-account PAT is reused on later logins without being resubmitted.
        nonce, returning_page = self._start_oauth_consent(alice, "101")
        self.assertNotRegex(returning_page, r'name="panel_access_token"[^>]*required')
        st, returning_location = self._approve_oauth_consent(
            alice,
            nonce,
            "101",
            include_panel_token=False,
        )
        self.assertEqual(st, 302)
        self.assertNotIn("oauth_error=", returning_location)
        self.assertIn('<details id="xa-panel-token-details">', returning_page)
        self.assertIn("更换令牌", returning_page)
        self.assertIn("无需重复填写", returning_page)
        self.assertNotIn(self.mock_newapi.users["101"]["panel_token"], returning_page)

        # Stored PATs must never be reused across New API accounts.
        bob = _BrowserSession()
        status, raw, _ = bob.req(
            "POST",
            f"{self.idp_url}/oauth2/panel-token/status",
            form_body={"access_token": self.mock_newapi.users["202"]["session_jwt"]},
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw.decode("utf-8"))["bound"])
        st, bob_location = self._run_oauth_flow(bob, "202", include_panel_token=False)
        self.assertEqual(st, 302)
        self.assertIn("oauth_error=", bob_location)

    def test_oauth_login_quota_token_import_profile_and_isolation(self) -> None:
        # 1. Admin initializes studio and configures OAuth provider
        admin = _BrowserSession()
        st, created = admin.json_req("POST", f"{self.studio_url}/api/auth/setup", {
            "username": "admin_main",
            "password": "AdminMainPass#2026",
        })
        self.assertEqual(st, 201)

        self.auth_db.update_system_settings(created["user"], {"captcha_on_register": False})
        st, ocfg = admin.json_req("POST", f"{self.studio_url}/api/admin/oauth-config", {
            "oauth_enabled": True,
            "oauth_provider_name": "小安主站",
            "oauth_base_url": f"{self.idp_url}/oauth2",
            "oauth_client_id": self.client_id,
            "oauth_client_secret": self.client_secret,
            "oauth_scopes": "profile quota tokens",
            "oauth_auto_register": True,
            "oauth_allow_token_sync": True,
        })
        self.assertEqual(st, 200)
        self.assertTrue(ocfg["oauth_enabled"])
        self.assertTrue(ocfg["has_client_secret"])
        self.assertNotIn(self.client_secret, json.dumps(ocfg))

        st, pub_st = admin.json_req("GET", f"{self.studio_url}/api/auth/status")
        self.assertEqual(st, 200)
        self.assertTrue(pub_st["oauth_enabled"])

        # 2. Alice signs in via OAuth 2.0 + PKCE (confirms quick registration)
        alice = _BrowserSession()
        cb_st, cb_loc = self._run_oauth_flow(alice, "101", action="login")
        self.assertEqual(cb_st, 302)
        self._confirm_quick_signup(alice, cb_loc)

        st, me_a = alice.json_req("GET", f"{self.studio_url}/api/auth/me")
        self.assertEqual(st, 200)
        self.assertEqual(me_a["user"]["role"], "user")
        self.assertEqual(me_a["user"]["username"], "newapi_alice")
        self.assertEqual(me_a["user"]["display_name"], "主站Alice")
        alice.csrf_token = me_a["csrf_token"]

        # 3. Verify Alice's real-time quota on main New API
        st, q_res = alice.json_req("GET", f"{self.studio_url}/api/user/newapi/quota?refresh=1")
        self.assertEqual(st, 200)
        self.assertTrue(q_res["bound"])
        self.assertEqual(q_res["quota"]["remaining_usd"], 12.5)
        self.assertEqual(q_res["quota"]["used_usd"], 3.0)
        self.assertEqual(q_res["quota"]["group"], "vip")

        # 4. Verify Alice can list her own main-site Keys (with name, masked only — ZERO plaintext)
        st, tok_res = alice.json_req("GET", f"{self.studio_url}/api/user/newapi/tokens")
        self.assertEqual(st, 200)
        toks = tok_res["items"]
        self.assertEqual(len(toks), 2)
        self.assertEqual(toks[0]["name"], "生图Seedream专用")
        self.assertNotIn("sk-alice-seedream-real-secret-key-1111", json.dumps(tok_res))

        # 5. Server-side import of Alice's enabled Key -> encrypted into user_connections with exact Key name
        st, imp_res = alice.json_req("POST", f"{self.studio_url}/api/user/newapi/tokens/import", {
            "sync_all_enabled": True,
            "activate_first": True,
        })
        self.assertEqual(st, 200)
        self.assertEqual(imp_res["imported_count"], 1)
        self.assertNotIn("sk-alice-seedream-real-secret-key-1111", json.dumps(imp_res))
        conns = imp_res["settings"]["connections"]
        self.assertEqual(len(conns), 1)
        self.assertEqual(conns[0]["name"], "生图Seedream专用")
        self.assertEqual(conns[0]["remote_group"], "Seedream官方")
        self.assertTrue(conns[0]["key_configured"])
        # Confirm backend resolves decrypted real sk- key accurately
        resolved = self.ws_mgr.for_user(me_a["user"]["id"]).settings.resolve(conns[0]["id"])
        self.assertEqual(resolved["api_key"], "sk-alice-seedream-real-secret-key-1111")

        # Re-importing same Key is idempotent (still 1 connection)
        st, imp_res2 = alice.json_req("POST", f"{self.studio_url}/api/user/newapi/tokens/import", {
            "token_ids": ["11"],
        })
        self.assertEqual(st, 200)
        self.assertEqual(len(imp_res2["settings"]["connections"]), 1)

        # 6. Profile editing + Avatar WebP compression + pure OAuth unbind protection
        st, prof = alice.json_req("POST", f"{self.studio_url}/api/user/profile", {
            "display_name": "小安首席画师",
            "bio": "专注 3D IP 与视觉海报",
            "email": "artist@22codex.xyz",
        })
        self.assertEqual(st, 200)
        self.assertEqual(prof["user"]["display_name"], "小安首席画师")

        av_img = Image.new("RGBA", (640, 640), (37, 83, 232, 255))
        buf = io.BytesIO()
        av_img.save(buf, format="PNG")
        av_b64 = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        st, av_res = alice.json_req("POST", f"{self.studio_url}/api/user/profile/avatar", {"data_url": av_b64})
        self.assertEqual(st, 200)
        self.assertTrue(av_res["user"]["has_avatar"])

        st, av_bytes, av_hdrs = alice.req("GET", f"{self.studio_url}/api/user/avatar")
        self.assertEqual(st, 200)
        self.assertEqual(av_hdrs.get("content-type"), "image/webp")
        self.assertIn("no-store", av_hdrs.get("cache-control", ""))
        with Image.open(io.BytesIO(av_bytes)) as parsed_av:
            self.assertLessEqual(max(parsed_av.size), 256)

        # Unbinding without local password must fail
        st, _ = alice.json_req("POST", f"{self.studio_url}/api/user/oauth/unbind", {})
        self.assertEqual(st, 400)

        # Set local password first (no old password required), then unbind succeeds
        st, _ = alice.json_req("POST", f"{self.studio_url}/api/auth/password", {"new_password": "AliceBackup#2026"})
        self.assertEqual(st, 200)

        # 7. Bob logs in via his own main-site OAuth -> strictly isolated from Alice's quota/tokens/avatar
        bob = _BrowserSession()
        cb_st_b, cb_loc_b = self._run_oauth_flow(bob, "202", action="login")
        self.assertEqual(cb_st_b, 302)
        self._confirm_quick_signup(bob, cb_loc_b)
        st, me_b = bob.json_req("GET", f"{self.studio_url}/api/auth/me")
        bob.csrf_token = me_b["csrf_token"]

        st, q_bob = bob.json_req("GET", f"{self.studio_url}/api/user/newapi/quota?refresh=1")
        self.assertEqual(st, 200)
        self.assertEqual(q_bob["quota"]["remaining_usd"], 2.0)

        st, tok_bob = bob.json_req("GET", f"{self.studio_url}/api/user/newapi/tokens")
        self.assertEqual(st, 200)
        self.assertEqual([t["name"] for t in tok_bob["items"]], ["Bob个人Key"])

        # Bob trying to steal Alice's token_id="11" fails on upstream IdP ownership check
        st, steal_res = bob.json_req("POST", f"{self.studio_url}/api/user/newapi/tokens/import", {"token_ids": ["11"]})
        self.assertEqual(st, 400)

        # 8. CSRF / State forgery protection on /api/auth/oauth/callback
        rogue = _BrowserSession()
        st, _, hdrs_rogue = rogue.req("GET", f"{self.studio_url}/api/auth/oauth/callback?code=fake&state=fake_state")
        self.assertEqual(st, 302)
        self.assertIn("oauth_error=", hdrs_rogue.get("location", ""))

    def test_modern_newapi_refresh_bridge_and_csrf_cookie(self) -> None:
        # Switch upstream mock to modern New API mode (bare cookies rejected on /api/user/self;
        # browser uses same-origin /oauth2/authorize.js -> POST /api/user/auth/refresh)
        self.mock_newapi.modern_refresh_only = True

        admin = _BrowserSession()
        st, created = admin.json_req("POST", f"{self.studio_url}/api/auth/setup", {
            "username": "admin_modern",
            "password": "AdminModern#2026",
        })
        self.assertEqual(st, 201)
        self.auth_db.update_system_settings(created["user"], {"captcha_on_register": False})
        st, _ = admin.json_req("POST", f"{self.studio_url}/api/admin/oauth-config", {
            "oauth_enabled": True,
            "oauth_provider_name": "小安主站",
            "oauth_base_url": f"{self.idp_url}/oauth2",
            "oauth_client_id": self.client_id,
            "oauth_client_secret": self.client_secret,
            "oauth_auto_register": True,
            "oauth_allow_token_sync": True,
        })
        self.assertEqual(st, 200)

        # Bridge script must be served under /oauth2/authorize.js
        alice = _BrowserSession()
        st, js_bytes, js_hdrs = alice.req("GET", f"{self.idp_url}/oauth2/authorize.js")
        self.assertEqual(st, 200)
        self.assertIn("javascript", js_hdrs.get("content-type", ""))
        self.assertIn(b"/api/user/auth/refresh", js_bytes)
        self.assertIn(b"/oauth2/panel-token/status", js_bytes)

        # Even without main-site cookies on /oauth2/authorize, IdP renders 200 bridge page (never 302 /login 404)
        st, _, hdrs = alice.req("GET", f"{self.studio_url}/api/auth/oauth/start?action=login")
        self.assertEqual(st, 302)
        auth_loc = hdrs["location"]

        st, body, hdrs_auth = alice.req("GET", auth_loc)
        self.assertEqual(st, 200)
        html_text = body.decode("utf-8")
        self.assertIn('data-preauthed="0"', html_text)
        self.assertIn('/oauth2/authorize.js', html_text)
        self.assertIn('/sign-in', html_text)
        self.assertIn('xiaoan_oauth_consent=', hdrs_auth.get("set-cookie", ""))
        nonce_m = re.search(r'name="nonce"\s+value="([^"]+)"', html_text)
        self.assertIsNotNone(nonce_m)
        nonce = nonce_m.group(1)

        # Missing/tampered CSRF consent cookie must return 403
        no_cookie_attacker = _BrowserSession()
        st, _, _ = no_cookie_attacker.req(
            "POST",
            f"{self.idp_url}/oauth2/authorize",
            form_body={"nonce": nonce, "decision": "approve", "access_token": "jwt_session_alice_101"},
        )
        self.assertEqual(st, 403)

        # Browser simulates /api/user/auth/refresh using Path=/api/user/auth refresh cookie
        alice.set_cookie("127.0.0.1", "new_api_refresh", "refresh_alice_101")
        st, ref_res = alice.json_req("POST", f"{self.newapi_url}/api/user/auth/refresh")
        self.assertEqual(st, 200)
        session_jwt = ref_res["data"]["access_token"]

        # Submit consent approval with access_token + CSRF cookie -> exchanges code -> logs into studio
        st, _, hdrs2 = alice.req(
            "POST",
            f"{self.idp_url}/oauth2/authorize",
            form_body={
                "nonce": nonce,
                "decision": "approve",
                "access_token": session_jwt,
                "panel_access_token": self.mock_newapi.users["101"]["panel_token"],
            },
        )
        self.assertEqual(st, 302)
        cb_url = hdrs2["location"]
        st, _, hdrs3 = alice.req("GET", cb_url)
        self.assertEqual(st, 302)
        self._confirm_quick_signup(alice, hdrs3.get("location", ""))

        st, me_a = alice.json_req("GET", f"{self.studio_url}/api/auth/me")
        self.assertEqual(st, 200)
        alice.csrf_token = me_a["csrf_token"]
        st, q_res = alice.json_req("GET", f"{self.studio_url}/api/user/newapi/quota?refresh=1")
        self.assertEqual(st, 200)
        self.assertEqual(q_res["quota"]["remaining_usd"], 12.5)
        st, imp_res = alice.json_req("POST", f"{self.studio_url}/api/user/newapi/tokens/import", {"token_ids": ["11"]})
        self.assertEqual(st, 200)
        self.assertEqual(imp_res["imported"][0]["name"], "生图Seedream专用")

    def test_idp_security_headers_and_rate_limiting(self) -> None:
        limiter = _SlidingRateLimiter(max_buckets=4)
        self.assertTrue(limiter.allow("ip1", 2, 60))
        self.assertTrue(limiter.allow("ip1", 2, 60))
        self.assertFalse(limiter.allow("ip1", 2, 60))

        client = _BrowserSession()
        for url in (
            f"{self.idp_url}/oauth2/health",
            f"{self.idp_url}/oauth2/authorize.js",
            f"{self.idp_url}/oauth2/authorize?client_id={self.client_id}&redirect_uri={self.studio_url}/api/auth/oauth/callback&response_type=code&state=hdr1&scope=profile&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM&code_challenge_method=S256",
        ):
            st, _, hdrs = client.req("GET", url)
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("referrer-policy"), "no-referrer")
            self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
            self.assertEqual(hdrs.get("x-robots-tag"), "noindex, nofollow, noarchive")

        # Exceed /oauth2/authorize sliding-window quota (30 / 300s) -> 429
        got_429 = False
        for _ in range(32):
            st, _, _ = client.req(
                "GET",
                f"{self.idp_url}/oauth2/authorize?client_id=bad",
            )
            if st == 429:
                got_429 = True
                break
        self.assertTrue(got_429)

    def test_oauth_link_cookie_survives_malformed_sibling_cookie(self) -> None:
        self._configure_linking()
        browser = _BrowserSession()
        loc = self._run_oauth_flow(browser, "101")[1]
        self.assertEqual(loc, "/#/agent?oauth_link=1")
        ticket = next(c.value for c in browser.jar if c.name == "xiaoan_oauth_link")
        req = urllib.request.Request(
            f"{self.studio_url}/api/auth/status",
            headers={
                "User-Agent": "Mozilla/5.0",
                "Cookie": f"bad[cookie]=ascii; xiaoan_oauth_link={ticket}",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.assertIsNotNone(data.get("oauth_pending"))
        self.assertNotIn("oauth_link_error", data)


if __name__ == "__main__":
    unittest.main()
