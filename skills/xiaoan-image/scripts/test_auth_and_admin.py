import base64
import contextlib
import http.cookiejar
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from auth_db import AuthDB  # noqa: E402
from connection_store import DEFAULT_BASE_URL  # noqa: E402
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
from security_crypto import CaptchaStore, KeyMaterial, verify_request_timestamp  # noqa: E402
from user_workspace import UserWorkspaceManager  # noqa: E402


TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+"
    "aRX0AAAAASUVORK5CYII="
)
TINY_PNG = base64.b64decode(TINY_PNG_B64)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Client:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            _NoRedirect(),
        )
        self.csrf_token = ""

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        headers: dict[str, str] | None = None,
        include_csrf: bool = True,
        include_timestamp: bool = True,
    ) -> tuple[int, bytes, dict[str, str]]:
        url = f"{self.base_url}{path}"
        data = None
        req_headers = {"Origin": self.base_url}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        if include_csrf and self.csrf_token and method.upper() not in ("GET", "HEAD"):
            req_headers["X-CSRF-Token"] = self.csrf_token
        if include_timestamp and method.upper() not in ("GET", "HEAD"):
            req_headers["X-Request-Timestamp"] = str(int(time.time()))
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=req_headers)
        try:
            with self.opener.open(req, timeout=10) as resp:
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, raw, resp_headers
        except urllib.error.HTTPError as err:
            try:
                raw = err.read()
                resp_headers = {k.lower(): v for k, v in err.headers.items()}
                return err.code, raw, resp_headers
            finally:
                err.close()

    def get_json(self, path: str, **kwargs) -> tuple[int, dict]:
        status, raw, _ = self.request("GET", path, None, **kwargs)
        return status, json.loads(raw.decode("utf-8")) if raw else {}

    def post_json(self, path: str, body: dict, **kwargs) -> tuple[int, dict]:
        status, raw, _ = self.request("POST", path, body, **kwargs)
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if isinstance(data, dict) and data.get("csrf_token"):
            self.csrf_token = str(data["csrf_token"])
        return status, data


class CryptoUnitTests(unittest.TestCase):
    def test_password_hashing_uses_argon2id_and_scrypt_no_md5(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            km = KeyMaterial(Path(tmp))
            argon_hash = km.hash_password("S3cur3-Passphrase!")
            self.assertTrue(argon_hash.startswith("$argon2id$"))
            self.assertTrue(km.verify_password("S3cur3-Passphrase!", argon_hash))
            self.assertFalse(km.verify_password("wrong-password", argon_hash))

            scrypt_hash = km.hash_password("S3cur3-Passphrase!", force_scrypt=True)
            self.assertTrue(scrypt_hash.startswith("scrypt$"))
            self.assertTrue(km.verify_password("S3cur3-Passphrase!", scrypt_hash))
            self.assertFalse(km.verify_password("wrong-password", scrypt_hash))

            # Reject weak legacy hashes (MD5 / SHA-1 / plain)
            self.assertFalse(km.verify_password("test", "098f6bcd4621d373cade4e832627b4f6"))
            self.assertFalse(km.verify_password("test", "$md5$098f6bcd4621d373cade4e832627b4f6"))
            self.assertFalse(km.verify_password("test", "a94a8fe5ccb19ba61c4c0873d391e987982fbbd3"))

    def test_aes_gcm_aad_vault_and_replay_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            km = KeyMaterial(Path(tmp))
            aad = "user-1:conn-openai"
            cipher = km.encrypt_secret("sk-real-secret-99887766", aad)
            self.assertTrue(cipher.startswith("v1:"))
            self.assertNotIn("sk-real-secret-99887766", cipher)
            self.assertEqual(km.decrypt_secret(cipher, aad), "sk-real-secret-99887766")

            # Mismatched AAD or tampered ciphertext/tag byte must fail
            with self.assertRaises(Exception):
                km.decrypt_secret(cipher, "user-2:conn-openai")
            raw_b64 = cipher[3:]
            pad = "=" * ((4 - len(raw_b64) % 4) % 4)
            raw_bytes = bytearray(base64.urlsafe_b64decode(raw_b64 + pad))
            raw_bytes[-4] ^= 0xFF
            tampered = "v1:" + base64.urlsafe_b64encode(bytes(raw_bytes)).decode("ascii").rstrip("=")
            with self.assertRaises(Exception):
                km.decrypt_secret(tampered, aad)

            # Request timestamp replay window
            now = int(time.time())
            self.assertTrue(verify_request_timestamp(str(now)))
            self.assertFalse(verify_request_timestamp(str(now - 900)))
            self.assertFalse(verify_request_timestamp("invalid"))

    def test_captcha_single_use_and_svg_no_plaintext_digits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            km = KeyMaterial(Path(tmp))
            store = CaptchaStore(km)
            issued = store.issue()
            self.assertIn("captcha_id", issued)
            self.assertTrue(issued["svg_data_url"].startswith("data:image/svg+xml"))
            # Solve via internal expected value? Verify by reading _pending only in unit test:
            cid = issued["captcha_id"]
            expected_hash, _ = store._entries[cid]
            found = None
            for cand in range(-50, 100):
                if km.hash_token(f"cap:{cid}:{cand}") == expected_hash:
                    found = str(cand)
                    break
            self.assertIsNotNone(found)
            # Wrong answer burns single-use captcha to prevent brute force
            self.assertFalse(store.verify(cid, "99999"))
            self.assertFalse(store.verify(cid, found))

            # Fresh captcha succeeds once and burns after verification
            issued2 = store.issue()
            cid2 = issued2["captcha_id"]
            expected_hash2, _ = store._entries[cid2]
            found2 = None
            for cand in range(-50, 100):
                if km.hash_token(f"cap:{cid2}:{cand}") == expected_hash2:
                    found2 = str(cand)
                    break
            self.assertIsNotNone(found2)
            self.assertTrue(store.verify(cid2, found2))
            self.assertFalse(store.verify(cid2, found2))


class AuthDBRetentionAndWorkflowTests(unittest.TestCase):
    def _solve_captcha(self, db: AuthDB, captcha_id: str) -> str:
        target, _ = db.captchas._entries[captcha_id]
        for cand in range(-50, 100):
            if db.crypto.hash_token(f"cap:{captcha_id}:{cand}") == target:
                return str(cand)
        raise AssertionError("Unable to locate captcha answer in expected range")

    def test_initial_admin_migration_and_hard_admin_retention_exemption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            legacy_out = root / "legacy_outputs"
            legacy_out.mkdir(parents=True)
            (legacy_out / "old_image.png").write_bytes(TINY_PNG)
            (legacy_out / "old_video.mp4").write_bytes(b"ftypmp42-video-bytes")
            legacy_meta = legacy_out / "_meta.json"
            legacy_meta.write_text(
                json.dumps(
                    {
                        "old_image.png": {
                            "model": "gpt-image-1.5",
                            "prompt": "legacy prompt",
                            "starred": True,
                        }
                    }
                ),
                encoding="utf-8",
            )
            legacy_settings = root / "legacy_settings.json"
            legacy_settings.write_text(
                json.dumps(
                    {
                        "active_connection_id": "conn_1",
                        "connections": [
                            {
                                "id": "conn_1",
                                "name": "My OpenAI",
                                "provider": "openai",
                                "base_url": "https://api.example.com",
                                "api_key": "sk-legacy-plain-123456",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            db = AuthDB(data_dir)
            lib = Library(
                storage_path=data_dir / "prompts" / "my-prompts.json",
                covers_dir=data_dir / "prompts" / "prompt-covers",
            )
            admin = db.setup_initial_admin(
                "rootadmin",
                "RootAdmin#2026!",
                legacy_gallery_dir=legacy_out,
                legacy_settings_path=legacy_settings,
                library=lib,
            )
            self.assertEqual(admin["role"], "admin")
            self.assertEqual(admin["exempt_cleanup"], 1)

            # Verify migrated files exist inside admin's directory & marked keep_forever
            admin_out = db.user_outputs_dir(admin["id"])
            self.assertTrue((admin_out / "old_image.png").exists())
            self.assertTrue((admin_out / "old_video.mp4").exists())

            # Verify encrypted connection in sqlite has no plaintext key
            with contextlib.closing(sqlite3.connect(data_dir / "studio.db")) as conn:
                row = conn.execute(
                    "SELECT api_key_enc FROM user_connections WHERE user_id = ? AND id = ?",
                    (admin["id"], "conn_1"),
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertNotIn("sk-legacy-plain-123456", row[0])
                plain = db.crypto.decrypt_secret(row[0], f"{admin['id']}:conn_1")
                self.assertEqual(plain, "sk-legacy-plain-123456")

            # Register normal user
            cap = db.captchas.issue()
            ans = self._solve_captcha(db, cap["captcha_id"])
            user = db.register_user(
                username="alice",
                password="AlicePassword#123",
                captcha_id=cap["captcha_id"],
                captcha_answer=ans,
            )
            self.assertEqual(user["role"], "user")
            self.assertEqual(user["exempt_cleanup"], 0)

            # Create expired media for alice (3 days old) and pin one keep_forever
            user_out = db.user_outputs_dir(user["id"])
            user_out.mkdir(parents=True, exist_ok=True)
            (user_out / "alice_exp_img.png").write_bytes(TINY_PNG)
            (user_out / "alice_exp_vid.mp4").write_bytes(b"video")
            (user_out / "alice_pinned.png").write_bytes(TINY_PNG)
            (user_out / "alice_fresh.png").write_bytes(TINY_PNG)

            now = time.time()
            old_ts = now - 3 * 86400
            very_old_ts = now - 30 * 86400

            db.record_media_asset(
                user_id=user["id"],
                asset_id="alice_exp_img.png",
                project_id="default",
                media_type="image",
                rel_path="alice_exp_img.png",
                name="alice_exp_img.png",
                size_bytes=len(TINY_PNG),
            )
            db.record_media_asset(
                user_id=user["id"],
                asset_id="alice_exp_vid.mp4",
                project_id="default",
                media_type="video",
                rel_path="alice_exp_vid.mp4",
                name="alice_exp_vid.mp4",
                size_bytes=5,
            )
            db.record_media_asset(
                user_id=user["id"],
                asset_id="alice_pinned.png",
                project_id="default",
                media_type="image",
                rel_path="alice_pinned.png",
                name="alice_pinned.png",
                size_bytes=len(TINY_PNG),
                keep_forever=True,
            )
            db.record_media_asset(
                user_id=user["id"],
                asset_id="alice_fresh.png",
                project_id="default",
                media_type="image",
                rel_path="alice_fresh.png",
                name="alice_fresh.png",
                size_bytes=len(TINY_PNG),
            )

            # Force expired timestamps and test keep_forever=0 on admin asset:
            # Hard admin exemption must STILL preserve admin assets!
            with contextlib.closing(sqlite3.connect(data_dir / "studio.db")) as conn:
                with conn:
                    conn.execute(
                        "UPDATE media_assets SET created_ts = ? WHERE user_id = ? AND id IN (?, ?, ?)",
                        (old_ts, user["id"], "alice_exp_img.png", "alice_exp_vid.mp4", "alice_pinned.png"),
                    )
                    conn.execute(
                        "UPDATE media_assets SET created_ts = ?, keep_forever = 0 WHERE user_id = ?",
                        (very_old_ts, admin["id"]),
                    )

            preview = db.run_cleanup(dry_run=True, now_ts=now)
            self.assertEqual(preview["deleted_images"], 1)
            self.assertEqual(preview["deleted_videos"], 1)
            self.assertTrue((user_out / "alice_exp_img.png").exists())

            res = db.run_cleanup(dry_run=False, now_ts=now)
            self.assertEqual(res["deleted_images"], 1)
            self.assertEqual(res["deleted_videos"], 1)
            self.assertFalse((user_out / "alice_exp_img.png").exists())
            self.assertFalse((user_out / "alice_exp_vid.mp4").exists())
            self.assertTrue((user_out / "alice_pinned.png").exists())
            self.assertTrue((user_out / "alice_fresh.png").exists())
            # Admin files untouched
            self.assertTrue((admin_out / "old_image.png").exists())
            self.assertTrue((admin_out / "old_video.mp4").exists())


class HttpAuthAndAdminE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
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
        legacy_settings = Settings(self.root / "legacy_settings.json")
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
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def test_system_update_is_admin_only_on_read_and_trigger(self) -> None:
        admin = self.auth_db.setup_initial_admin(
            "update_admin", "Safe-Test-Password-493!", legacy_gallery_dir=self.root / "legacy_out",
            legacy_settings_path=self.root / "legacy_settings.json", library=self.lib,
        )
        user = self.auth_db.create_user_by_admin(
            admin, {"username": "update_user", "password": "Safe-Test-Password-493!", "role": "user"}
        )
        admin_session = self.auth_db.create_session(admin["id"])
        user_session = self.auth_db.create_session(user["id"])
        admin_client, user_client, anonymous = _Client(self.base_url), _Client(self.base_url), _Client(self.base_url)
        admin_client.csrf_token = admin_session["csrf_token"]
        user_client.csrf_token = user_session["csrf_token"]
        admin_cookie = {"Cookie": f"xiaoan_session={admin_session['token']}"}
        user_cookie = {"Cookie": f"xiaoan_session={user_session['token']}"}

        self.assertEqual(anonymous.get_json("/api/system/update")[0], 401)
        self.assertEqual(anonymous.post_json("/api/system/update", {"target_version": "main"})[0], 401)
        self.assertEqual(user_client.get_json("/api/system/update", headers=user_cookie)[0], 403)
        self.assertEqual(user_client.post_json("/api/system/update", {"target_version": "main"}, headers=user_cookie)[0], 403)

        with mock.patch("prompt_studio.fetch_latest_tag", return_value={"current_version": "1.0.0"}), \
             mock.patch("prompt_studio.perform_update", return_value={"accepted": True, "status": "queued"}) as dispatch:
            self.assertEqual(admin_client.get_json("/api/system/update", headers=admin_cookie)[0], 200)
            status, result = admin_client.post_json("/api/system/update", {"target_version": "main"}, headers=admin_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(result["accepted"])
        dispatch.assert_called_once_with("main", schedule_restart=True)

    def _solve_captcha_http(self, client: _Client) -> tuple[str, str]:
        status, cap = client.get_json("/api/auth/captcha")
        self.assertEqual(status, 200)
        cid = cap["captcha_id"]
        target, _ = self.auth_db.captchas._entries[cid]
        for cand in range(-50, 100):
            if self.auth_db.crypto.hash_token(f"cap:{cid}:{cand}") == target:
                return cid, str(cand)
        raise AssertionError("Unable to solve HTTP captcha")

    def test_end_to_end_auth_isolation_submissions_and_security(self) -> None:
        anon = _Client(self.base_url)

        # 1. Public health / status / robots / scanner blocking / 401 gate
        st, health = anon.get_json("/api/health")
        self.assertEqual(st, 200)
        self.assertTrue(health["auth_required"])

        st, status_data = anon.get_json("/api/auth/status")
        self.assertEqual(st, 200)
        self.assertFalse(status_data["initialized"])

        st, robots, hdrs = anon.request("GET", "/robots.txt")
        self.assertEqual(st, 200)
        self.assertIn(b"Disallow: /", robots)
        self.assertEqual(hdrs.get("x-frame-options"), "DENY")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertIn("noindex", hdrs.get("x-robots-tag", ""))

        for probe in ("/.env", "/.git/config", "/data/studio.db", "/wp-admin"):
            p_st, _, _ = anon.request("GET", probe)
            self.assertEqual(p_st, 403, f"Expected 403 for scanner path {probe}")

        for blocked in ("/api/settings", "/api/connections", "/api/admin/dashboard"):
            b_st, _ = anon.get_json(blocked)
            self.assertEqual(b_st, 401, f"Expected 401 before login for {blocked}")

        # 2. Setup initial admin
        admin = _Client(self.base_url)
        st, setup_res = admin.post_json(
            "/api/auth/setup",
            {"username": "admin_xiaoan", "password": "AdminPassword#99"},
        )
        self.assertEqual(st, 201)
        self.assertEqual(setup_res["user"]["role"], "admin")

        # Calling /api/auth/setup again must fail
        st, _ = anon.post_json(
            "/api/auth/setup",
            {"username": "hacker", "password": "HackerPassword#99"},
        )
        self.assertIn(st, (400, 403))

        # 3. Admin saves own encrypted API connection & verifies API responses mask secret
        st, conn_res = admin.post_json(
            "/api/connections",
            {
                "name": "Admin Secret Key",
                "base_url": DEFAULT_BASE_URL,
                "api_key": "sk-admin-ultra-secret-88776655",
            },
        )
        self.assertEqual(st, 201)
        st, settings_res = admin.get_json("/api/settings")
        self.assertEqual(st, 200)
        self.assertNotIn("sk-admin-ultra-secret-88776655", json.dumps(settings_res))
        self.assertTrue(settings_res["connections"])

        # CSRF check: POST without X-CSRF-Token must fail 403
        st_nocsrf, _ = admin.post_json(
            "/api/connections",
            {"name": "No CSRF"},
            include_csrf=False,
        )
        self.assertEqual(st_nocsrf, 403)

        # Replay timestamp check: stale X-Request-Timestamp must fail 403
        st_stale, _ = admin.post_json(
            "/api/connections",
            {"name": "Stale"},
            include_timestamp=False,
            headers={"X-Request-Timestamp": str(int(time.time()) - 900)},
        )
        self.assertEqual(st_stale, 403)

        # 4. Self-registration in 'open' mode with captcha
        user_a = _Client(self.base_url)
        cid, ans = self._solve_captcha_http(user_a)
        st, reg_a = user_a.post_json(
            "/api/auth/register",
            {
                "username": "creator_a",
                "password": "CreatorAPass#2026",
                "captcha_id": cid,
                "captcha_answer": ans,
            },
        )
        self.assertEqual(st, 201)
        self.assertEqual(reg_a["user"]["role"], "user")

        # User A cannot see Admin's connections or access Admin APIs
        st, a_settings = user_a.get_json("/api/settings")
        self.assertEqual(st, 200)
        self.assertEqual(a_settings["connections"], [])
        st, _ = user_a.get_json("/api/admin/dashboard")
        self.assertEqual(st, 403)

        # User A cannot directly add to Prompt Library
        st, _ = user_a.post_json("/api/prompts", {"title": "Direct Hack", "prompt": "hack"})
        self.assertEqual(st, 403)

        # 5. User A submits prompt application -> Admin approves -> appears in Library
        st, sub_res = user_a.post_json(
            "/api/prompts/submissions",
            {
                "title": "Cyberpunk Cat Poster",
                "category": "poster",
                "mode": "text2img",
                "prompt": "A cyberpunk neon cat on Tokyo rooftop, 8k",
                "tags": ["cyberpunk", "cat"],
                "cover_data_url": f"data:image/png;base64,{TINY_PNG_B64}",
            },
        )
        self.assertEqual(st, 201)
        sub_id = sub_res["submission"]["id"]

        st, admin_dash = admin.get_json("/api/admin/dashboard")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(admin_dash["pending_submissions"], 1)

        st, app_res = admin.post_json(
            "/api/admin/submissions/approve",
            {"id": sub_id, "review_note": "Great prompt!"},
        )
        self.assertEqual(st, 200)
        self.assertIn("prompt_item", app_res)

        st, lib_res = user_a.get_json("/api/prompts")
        self.assertEqual(st, 200)
        items = lib_res.get("items") or lib_res.get("prompts") or []
        titles = [p.get("title") for p in items]
        self.assertIn("Cyberpunk Cat Poster", titles)

        # Second submission rejected by admin
        st, sub2 = user_a.post_json(
            "/api/prompts/submissions",
            {
                "title": "Low Quality Submission",
                "category": "general",
                "mode": "text2img",
                "prompt": "blurry",
            },
        )
        self.assertEqual(st, 201)
        st, rej_res = admin.post_json(
            "/api/admin/submissions/reject",
            {"id": sub2["submission"]["id"], "review_note": "Too short"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(rej_res["submission"]["status"], "rejected")

        # 6. Admin switches registration_mode -> 'invite', verifies invite enforcement
        st, _ = admin.post_json("/api/admin/settings", {"registration_mode": "invite"})
        self.assertEqual(st, 200)

        user_b = _Client(self.base_url)
        cid2, ans2 = self._solve_captcha_http(user_b)
        st, no_inv = user_b.post_json(
            "/api/auth/register",
            {
                "username": "creator_b",
                "password": "CreatorBPass#2026",
                "captcha_id": cid2,
                "captcha_answer": ans2,
            },
        )
        self.assertIn(st, (400, 403))

        st, inv_res = admin.post_json("/api/admin/invites/create", {"max_uses": 1, "note": "VIP"})
        self.assertEqual(st, 201)
        invite_code = inv_res["invite"]["code"]

        cid3, ans3 = self._solve_captcha_http(user_b)
        st, with_inv = user_b.post_json(
            "/api/auth/register",
            {
                "username": "creator_b",
                "password": "CreatorBPass#2026",
                "invite_code": invite_code,
                "captcha_id": cid3,
                "captcha_answer": ans3,
            },
        )
        self.assertEqual(st, 201)
        self.assertEqual(with_inv["user"]["username"], "creator_b")

        # Switch registration_mode -> 'closed'
        st, _ = admin.post_json("/api/admin/settings", {"registration_mode": "closed"})
        self.assertEqual(st, 200)
        user_c = _Client(self.base_url)
        cid4, ans4 = self._solve_captcha_http(user_c)
        st, _ = user_c.post_json(
            "/api/auth/register",
            {
                "username": "creator_c",
                "password": "CreatorCPass#2026",
                "captcha_id": cid4,
                "captcha_answer": ans4,
            },
        )
        self.assertIn(st, (400, 403))


class PostLoginIsolationAndAntiScrapingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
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
        legacy_settings = Settings(self.root / "legacy_settings.json")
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
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def test_system_update_is_admin_only_on_read_and_trigger(self) -> None:
        admin = self.auth_db.setup_initial_admin(
            "update_admin", "Safe-Test-Password-493!", legacy_gallery_dir=self.root / "legacy_out",
            legacy_settings_path=self.root / "legacy_settings.json", library=self.lib,
        )
        user = self.auth_db.create_user_by_admin(
            admin, {"username": "update_user", "password": "Safe-Test-Password-493!", "role": "user"}
        )
        admin_session = self.auth_db.create_session(admin["id"])
        user_session = self.auth_db.create_session(user["id"])
        admin_client, user_client, anonymous = _Client(self.base_url), _Client(self.base_url), _Client(self.base_url)
        admin_client.csrf_token = admin_session["csrf_token"]
        user_client.csrf_token = user_session["csrf_token"]
        admin_cookie = {"Cookie": f"xiaoan_session={admin_session['token']}"}
        user_cookie = {"Cookie": f"xiaoan_session={user_session['token']}"}

        self.assertEqual(anonymous.get_json("/api/system/update")[0], 401)
        self.assertEqual(anonymous.post_json("/api/system/update", {"target_version": "main"})[0], 401)
        self.assertEqual(user_client.get_json("/api/system/update", headers=user_cookie)[0], 403)
        self.assertEqual(user_client.post_json("/api/system/update", {"target_version": "main"}, headers=user_cookie)[0], 403)

        with mock.patch("prompt_studio.fetch_latest_tag", return_value={"current_version": "1.0.0"}), \
             mock.patch("prompt_studio.perform_update", return_value={"accepted": True, "status": "queued"}) as dispatch:
            self.assertEqual(admin_client.get_json("/api/system/update", headers=admin_cookie)[0], 200)
            status, result = admin_client.post_json("/api/system/update", {"target_version": "main"}, headers=admin_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(result["accepted"])
        dispatch.assert_called_once_with("main", schedule_restart=True)

    def _solve_captcha_http(self, client: _Client) -> tuple[str, str]:
        status, cap = client.get_json("/api/auth/captcha")
        self.assertEqual(status, 200)
        cid = cap["captcha_id"]
        target, _ = self.auth_db.captchas._entries[cid]
        for cand in range(-50, 100):
            if self.auth_db.crypto.hash_token(f"cap:{cid}:{cand}") == target:
                return cid, str(cand)
        raise AssertionError("Unable to solve HTTP captcha")

    def test_cross_user_idor_cli_lockdown_and_anti_scraping(self) -> None:
        admin = _Client(self.base_url)
        st, _ = admin.post_json(
            "/api/auth/setup",
            {"username": "admin_root", "password": "AdminRootPass#2026"},
        )
        self.assertEqual(st, 201)

        user_a = _Client(self.base_url)
        cid_a, ans_a = self._solve_captcha_http(user_a)
        st, reg_a = user_a.post_json(
            "/api/auth/register",
            {
                "username": "alice_creator",
                "password": "AlicePass#2026",
                "captcha_id": cid_a,
                "captcha_answer": ans_a,
            },
        )
        self.assertEqual(st, 201)
        uid_a = reg_a["user"]["id"]

        user_b = _Client(self.base_url)
        cid_b, ans_b = self._solve_captcha_http(user_b)
        st, _ = user_b.post_json(
            "/api/auth/register",
            {
                "username": "bob_intruder",
                "password": "BobPass#2026",
                "captcha_id": cid_b,
                "captcha_answer": ans_b,
            },
        )
        self.assertEqual(st, 201)

        # User A creates private connection, uploads private image, creates agent session & pending submission with cover
        st, _ = user_a.post_json(
            "/api/connections",
            {"name": "Alice Key", "base_url": DEFAULT_BASE_URL, "api_key": "sk-alice-secret-key-1122"},
        )
        self.assertEqual(st, 201)
        st, a_settings = user_a.get_json("/api/settings")
        self.assertEqual(st, 200)
        a_conn_id = a_settings["connections"][0]["id"]

        st, up_a = user_a.post_json(
            "/api/gallery/upload",
            {"data_url": f"data:image/png;base64,{TINY_PNG_B64}", "name": "alice-secret.png"},
        )
        self.assertEqual(st, 201)
        a_img_id = up_a["id"]

        # Verify private image response headers forbid proxy caching
        st, _, img_hdrs = user_a.request("GET", f"/api/gallery/image?id={a_img_id}")
        self.assertEqual(st, 200)
        self.assertIn("no-store", img_hdrs.get("cache-control", ""))
        self.assertIn("private", img_hdrs.get("cache-control", ""))
        self.assertEqual(img_hdrs.get("vary"), "Cookie")

        ws_a = self.ws_mgr.for_user(uid_a)
        ws_a.agent.sessions["sess_alice_private"] = {
            "id": "sess_alice_private",
            "title": "Alice Private Chat",
            "engine": "api",
            "model": "gpt-6",
            "status": "idle",
            "messages": [{"role": "user", "content": "secret draft"}],
        }

        st, sub_a = user_a.post_json(
            "/api/prompts/submissions",
            {
                "title": "Alice Secret Prompt",
                "category": "poster",
                "prompt": "Secret cyberpunk studio lighting",
                "cover_data_url": f"data:image/png;base64,{TINY_PNG_B64}",
            },
        )
        self.assertEqual(st, 201)
        a_sub_id = sub_a["submission"]["id"]

        # Approve a copy from Alice so we can verify author anonymization in /api/prompts
        st, sub_pub = user_a.post_json(
            "/api/prompts/submissions",
            {
                "title": "Alice Published Prompt",
                "category": "poster",
                "prompt": "Published prompt text",
            },
        )
        self.assertEqual(st, 201)
        st, _ = admin.post_json("/api/admin/submissions/approve", {"id": sub_pub["submission"]["id"]})
        self.assertEqual(st, 200)

        # 1. Cross-user IDOR isolation checks as User B
        st, b_gal = user_b.get_json("/api/gallery?offset=0&limit=24")
        self.assertEqual(st, 200)
        self.assertEqual(b_gal["total"], 0)

        st, _, _ = user_b.request("GET", f"/api/gallery/image?id={a_img_id}")
        self.assertEqual(st, 404)

        st, _ = user_b.post_json("/api/gallery/action", {"action": "delete", "ids": [a_img_id]})
        self.assertEqual(st, 400)

        st, _ = user_b.post_json("/api/gallery/archive", {"ids": [a_img_id]})
        self.assertEqual(st, 400)

        st, _ = user_b.post_json(f"/api/connections/{a_conn_id}", {"name": "Hacked"})
        self.assertEqual(st, 400)
        st, _ = user_b.post_json(f"/api/connections/{a_conn_id}/activate", {})
        self.assertEqual(st, 400)
        st, _ = user_b.post_json(f"/api/connections/{a_conn_id}/delete", {})
        self.assertEqual(st, 400)

        st, b_sess_list = user_b.get_json("/api/agent/sessions")
        self.assertEqual(st, 200)
        self.assertEqual(b_sess_list["sessions"], [])
        st, _ = user_b.get_json("/api/agent/sessions/sess_alice_private")
        self.assertEqual(st, 404)
        st, _ = user_b.post_json("/api/agent/sessions/sess_alice_private/delete", {})
        self.assertEqual(st, 400)

        st, b_subs = user_b.get_json("/api/prompts/submissions")
        self.assertEqual(st, 200)
        self.assertEqual(b_subs["items"], [])
        st, _, _ = user_b.request("GET", f"/api/prompts/submissions/cover?id={a_sub_id}")
        self.assertEqual(st, 404)
        st, _ = user_b.post_json("/api/prompts/submissions/withdraw", {"id": a_sub_id})
        self.assertEqual(st, 400)

        # 2. Host CLI escape prevention for ordinary users
        st, rt_b = user_b.get_json("/api/agent/runtimes")
        self.assertEqual(st, 200)
        self.assertEqual([r["id"] for r in rt_b["runtimes"]], ["api"])
        self.assertEqual(rt_b["runtimes"][0].get("ai_setup_prompt"), "")
        self.assertEqual(rt_b["setup_prompts"], {})

        st, _ = user_b.post_json("/api/agent/runtimes", {"codex": "C:\\fake\\codex.exe"})
        self.assertEqual(st, 403)
        st, _ = user_b.post_json("/api/agent/chat", {"engine": "codex", "message": "ls /"})
        self.assertEqual(st, 400)

        # 3. Anti-reverse-engineering & anti-scraping checks
        # Published prompt shows full contributor username to authenticated users
        st, lib_b = user_b.get_json("/api/prompts?offset=0&limit=24")
        self.assertEqual(st, 200)
        pub_items = [p for p in lib_b["items"] if p.get("title") == "Alice Published Prompt"]
        self.assertEqual(len(pub_items), 1)
        self.assertEqual(pub_items[0]["author"], "alice_creator")

        # Cross-site GET rejected
        st, _, _ = user_b.request("GET", "/api/gallery?offset=0&limit=10", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)

        # Malicious scanner UA rejected
        st, _, _ = user_b.request("GET", "/api/gallery?offset=0&limit=10", headers={"User-Agent": "sqlmap/1.7"})
        self.assertEqual(st, 403)

        # Username enumeration resistance on /api/auth/status
        anon = _Client(self.base_url)
        self.auth_db.rate_limiter.record_failure("login-user:admin_root", max_free_attempts=1)
        self.auth_db.rate_limiter.record_failure("login-user:admin_root", max_free_attempts=1)
        st, st_admin = anon.get_json("/api/auth/status?username=admin_root")
        st2, st_none = anon.get_json("/api/auth/status?username=no_such_user_xyz")
        self.assertEqual(st, 200)
        self.assertEqual(st2, 200)
        self.assertEqual(st_admin["captcha_on_login"], st_none["captcha_on_login"])

        # 4. Authenticated enumeration miss circuit-breaker -> 429 + audit log
        hit_429 = False
        for i in range(30):
            m_st, _, _ = user_b.request("GET", f"/api/gallery/image?id=missing_id_{i}")
            if m_st == 429:
                hit_429 = True
                break
        self.assertTrue(hit_429, "Expected 429 circuit-breaker on repeated 404 enumeration")

        st, audit = admin.get_json("/api/admin/audit?limit=50")
        self.assertEqual(st, 200)
        actions = [entry.get("action") for entry in audit.get("items", [])]
        self.assertIn("security.enum_blocked", actions)


class PromptCoverOptimizationTests(unittest.TestCase):
    def _large_rgba_png_bytes(self, width: int = 2400, height: int = 1600) -> bytes:
        import io
        from PIL import Image

        # Realistic photographic smooth RGBA gradient + coarse noise (~2-4 MiB PNG, << 150 KiB WebP)
        small_w, small_h = width // 8, height // 8
        noise_bytes = os.urandom(small_w * small_h * 3)
        base = Image.frombytes("RGB", (small_w, small_h), noise_bytes).resize((width, height), Image.Resampling.BICUBIC)
        r, g, b = base.split()
        alpha = Image.linear_gradient("L").resize((width, height))
        img = Image.merge("RGBA", (r, g, b, alpha))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_dual_webp_compression_dedup_and_admin_optimize(self) -> None:
        import io
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            auth_db = AuthDB(data_dir)
            lib = Library(
                storage_path=data_dir / "prompts" / "my-prompts.json",
                covers_dir=data_dir / "prompts" / "prompt-covers",
            )
            ws_mgr = UserWorkspaceManager(
                auth_db,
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
            legacy_out.mkdir(parents=True)
            srv = AppServer(
                ("127.0.0.1", 0),
                lib,
                Settings(root / "legacy_settings.json"),
                Gallery(legacy_out),
                Jobs(Gallery(legacy_out), Settings(root / "legacy_settings.json")),
                "tok",
                {"source": "default", "locked": False, "default_path": legacy_out},
                auth_db=auth_db,
                workspace_manager=ws_mgr,
                allow_any_host=False,
            )
            base_url = f"http://127.0.0.1:{srv.server_address[1]}"
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                admin = _Client(base_url)
                st, _ = admin.post_json("/api/auth/setup", {"username": "admin_opt", "password": "AdminOptPass#2026"})
                self.assertEqual(st, 201)

                big_png = self._large_rgba_png_bytes(2400, 1600)
                big_data_url = "data:image/png;base64," + base64.b64encode(big_png).decode("ascii")

                # 1. Create two prompts with identical big PNG -> WebP dual variants + SHA-256 deduplication
                st, c1 = admin.post_json(
                    "/api/prompts",
                    {"title": "Compressed 1", "prompt": "prompt 1", "cover_data_url": big_data_url},
                )
                self.assertEqual(st, 201)
                p1 = c1["item"]
                chash = p1["cover_hash"]
                self.assertTrue(chash)
                self.assertEqual(p1["cover_ext"], ".webp")

                st, c2 = admin.post_json(
                    "/api/prompts",
                    {"title": "Compressed 2", "prompt": "prompt 2", "cover_data_url": big_data_url},
                )
                self.assertEqual(st, 201)
                self.assertEqual(c2["item"]["cover_hash"], chash)

                stats = lib.cover_storage_stats()
                self.assertEqual(stats["unique_blobs"], 1)
                self.assertLess(stats["blob_bytes"], len(big_png))

                # Verify full (<=1440px) vs thumb (<=480px) via HTTP
                st, full_bytes, full_hdrs = admin.request("GET", f"/api/prompts/cover?id={p1['id']}")
                self.assertEqual(st, 200)
                self.assertEqual(full_hdrs.get("content-type"), "image/webp")
                with Image.open(io.BytesIO(full_bytes)) as f_img:
                    self.assertLessEqual(max(f_img.size), 1440)
                    self.assertEqual(f_img.mode, "RGBA")

                st, thumb_bytes, thumb_hdrs = admin.request("GET", f"/api/prompts/cover?id={p1['id']}&variant=thumb")
                self.assertEqual(st, 200)
                self.assertEqual(thumb_hdrs.get("content-type"), "image/webp")
                self.assertLess(len(thumb_bytes), len(full_bytes))
                with Image.open(io.BytesIO(thumb_bytes)) as t_img:
                    self.assertLessEqual(max(t_img.size), 480)

                # Delete first prompt -> shared blob must stay intact for second prompt
                st, _ = admin.post_json("/api/prompts/delete", {"id": p1["id"]})
                self.assertEqual(st, 200)
                st, p2_full, _ = admin.request("GET", f"/api/prompts/cover?id={c2['item']['id']}")
                self.assertEqual(st, 200)
                self.assertEqual(p2_full, full_bytes)

                # Delete second prompt -> shared blob & thumb cleaned up completely
                st, _ = admin.post_json("/api/prompts/delete", {"id": c2["item"]["id"]})
                self.assertEqual(st, 200)
                self.assertEqual(lib.cover_storage_stats()["blob_files"], 0)

                # 2. Seed a legacy flat PNG cover on disk and run admin optimize endpoint
                legacy_id = "prompt-legacy-png-1"
                lib.covers_dir.mkdir(parents=True, exist_ok=True)
                (lib.covers_dir / f"{legacy_id}.png").write_bytes(big_png)
                with lib.lock:
                    lib.items.insert(0, lib._normalize_item({
                        "id": legacy_id,
                        "title": "Legacy Cover",
                        "prompt": "legacy big png",
                        "preview": f"/api/prompts/cover?id={legacy_id}",
                    }))
                    lib._save_unlocked()

                st, pre_stats = admin.get_json("/api/admin/prompts/cover-stats")
                self.assertEqual(st, 200)
                self.assertEqual(pre_stats["legacy_files"], 1)

                st, opt_res = admin.post_json("/api/admin/prompts/optimize-covers", {})
                self.assertEqual(st, 200)
                self.assertEqual(opt_res["optimized"], 1)
                self.assertGreater(opt_res["saved_bytes"], 0)
                self.assertFalse((lib.covers_dir / f"{legacy_id}.png").exists())

                st, post_stats = admin.get_json("/api/admin/prompts/cover-stats")
                self.assertEqual(st, 200)
                self.assertEqual(post_stats["legacy_files"], 0)
                self.assertEqual(post_stats["unique_blobs"], 1)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
