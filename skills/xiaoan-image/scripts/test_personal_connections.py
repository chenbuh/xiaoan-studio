"""The official endpoint stays fixed independently of form fields and legacy storage."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from connection_store import DEFAULT_BASE_URL, resolve_cli_connection
from prompt_studio import AppServer, Settings, _browser_keys

LEGACY = "https://old.example.org"


class PersonalConnectionTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.file = Path(self.directory) / "settings.json"
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_invalid_bearer_credentials_are_rejected_before_use(self):
        settings = Settings(self.file)
        ref = "a" * 32
        saved = settings.create({"name": "中文备注", "key_storage": "browser", "browser_key_ref": ref})
        cid = saved["active_connection_id"]
        original = self.file.read_bytes()
        for key in ("x" * 15 + "测" * 20, "old key", "café", "old\x7fkey", "old\r\nkey"):
            with self.subTest(case=ascii(key)), patch("prompt_studio.subprocess.run") as process:
                with self.assertRaisesRegex(ValueError, "API Key 格式"):
                    settings.test({"api_key": key})
                process.assert_not_called()
                with self.assertRaisesRegex(ValueError, "API Key 格式"):
                    settings.create({"name": "中文", "api_key": key})
                scope = _browser_keys.set({cid: (ref, key)})
                try:
                    with self.assertRaisesRegex(ValueError, "API Key 格式"):
                        settings.resolve(cid, "gpt-image-2.6-sunburst")
                finally:
                    _browser_keys.reset(scope)
                self.assertEqual(self.file.read_bytes(), original)

    def test_legacy_personal_key_stays_quarantined_until_replaced(self):
        saved = {"id": "legacy", "name": "Legacy", "base_url": LEGACY, "api_key_keybox": "old-envelope",
                 "all_models": ["old-model"], "models_synced_at": "old-date"}
        self.file.write_text(json.dumps({"active_connection_id": "legacy", "connections": [saved]}))
        original = self.file.read_bytes()
        settings = Settings(self.file)
        settings.session_api_keys["legacy"] = "old-session"
        with patch("prompt_studio.unprotect_local_secret") as local_decrypt, patch("connection_store.unprotect_local_secret") as cli_decrypt:
            view = settings.snapshot()["active_connection"]
            self.assertEqual((view["base_url"], view["key_configured"], view["requires_new_key"]), (DEFAULT_BASE_URL, False, True))
            for command in (lambda: settings.resolve("legacy"), lambda: settings.test({"connection_id": "legacy"}),
                            lambda: settings.save({"name": "changed"}), lambda: resolve_cli_connection(self.file, {})):
                with self.assertRaises(ValueError):
                    command()
            local_decrypt.assert_not_called()
            cli_decrypt.assert_not_called()
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(settings.data["connections"][0], saved)
        with patch("prompt_studio.protect_local_secret", side_effect=OSError("session only")):
            settings.update("legacy", {"api_key": "new-official", "name": "Official"})
        resolved = settings.resolve("legacy")
        self.assertEqual((resolved["base_url"], resolved["api_key"]), (DEFAULT_BASE_URL, "new-official"))
        for stale in ("old-envelope", LEGACY, "old-model", "old-date"):
            self.assertNotIn(stale, self.file.read_text())
        self.assertFalse(Settings(self.file).snapshot()["active_connection"]["key_configured"])

    def test_flat_records_and_old_aliases_do_not_expose_keys(self):
        for claimed in ({}, {"baseURL": LEGACY}, {"base_url": DEFAULT_BASE_URL, "apiBaseUrl": LEGACY}):
            record = {"api_key_dpapi": "old-envelope", **claimed}
            self.file.write_text(json.dumps(record))
            with patch("prompt_studio.unprotect_local_secret") as decrypt:
                settings = Settings(self.file)
                self.assertTrue(settings.snapshot()["active_connection"]["requires_new_key"])
                decrypt.assert_not_called()
            self.assertEqual(json.loads(self.file.read_text()), record)
            with patch("prompt_studio.protect_local_secret", return_value=("dpapi", "new-envelope")):
                settings.update("default", {"api_key": "new-official"})
            self.assertNotIn("old-envelope", self.file.read_text())
            self.assertEqual(settings.data["connections"][0]["base_url"], DEFAULT_BASE_URL)

    def test_browser_rotation_and_request_scope(self):
        settings = Settings(self.file)
        ref, replacement = "a" * 32, "b" * 32
        created = settings.create({"name": "browser", "key_storage": "browser", "browser_key_ref": ref})
        cid = created["active_connection_id"]
        self.assertFalse(created["key_configured"])
        persisted = self.file.read_bytes()
        scope = _browser_keys.set({cid: (ref, "fixture-secret")})
        try:
            self.assertEqual(settings.resolve(cid)["api_key"], "fixture-secret")
            self.assertEqual(self.file.read_bytes(), persisted)
            self.assertNotIn(cid, settings.session_api_keys)
            settings.update(cid, {"key_storage": "browser", "browser_key_ref": replacement})
            with self.assertRaises(ValueError):
                settings.resolve(cid)
        finally:
            _browser_keys.reset(scope)
        with self.assertRaises(ValueError):
            settings.resolve(cid)
        for secret in ("fixture-secret", "api_key_dpapi", "api_key_keybox"):
            self.assertNotIn(secret, self.file.read_text())
        self.assertNotIn(cid, settings.session_api_keys)

    def test_browser_migration_clears_old_envelope_only_on_explicit_replacement(self):
        prev = {"id": "previous", "name": "legacy", "base_url": DEFAULT_BASE_URL, "api_key_dpapi": "old-envelope"}
        self.file.write_text(json.dumps({"connections": [prev], "active_connection_id": "previous"}))
        settings = Settings(self.file)
        with patch("prompt_studio.unprotect_local_secret", return_value="legacy-secret"):
            settings.update("previous", {"name": "renamed"})
            self.assertIn("old-envelope", self.file.read_text())
            settings.update("previous", {"key_storage": "browser", "browser_key_ref": "a" * 32})
            self.assertNotIn("old-envelope", self.file.read_text())
            with self.assertRaises(ValueError):
                settings.resolve("previous")

    def test_alias_validation_and_admin_endpoints(self):
        settings = Settings(self.file)
        for key in ("base_url", "baseUrl", "apiBase", "API_BASE_URL", "apiUrl", "endpoint", "url"):
            with self.subTest(alias=key):
                for command in (settings.test, settings.create, settings.save):
                    with self.assertRaises(ValueError):
                        command({"name": "X", "api_key": "new", key: LEGACY})
        admin = "https://admin.example.org"
        env = {"KLONG_PRESET_1_KEY": "configured", "KLONG_PRESET_1_URL": admin}
        response = subprocess.CompletedProcess([], 0, stdout='{"models":[]}', stderr="")
        with patch.dict(os.environ, env), patch("prompt_studio.subprocess.run", return_value=response) as cli:
            settings.test({"connection_id": "preset-1"})
            command = cli.call_args.args[0]
            self.assertEqual(command[command.index("--base-url") + 1], admin)
            self.assertEqual(cli.call_args.kwargs["env"]["KLONG_API_KEY"], "configured")
            with self.assertRaises(ValueError):
                settings.test({"connection_id": "preset-1", "apiBaseUrl": LEGACY})
            with self.assertRaises(ValueError):
                settings.test({"connection_id": "preset-8", "api_key": "new"})
            self.assertEqual(cli.call_count, 1)
            class Server:
                pass
            server = Server()
            server.settings = settings
            with patch("prompt_studio.sync_pricing_catalog", return_value={}) as catalog:
                AppServer.catalog_snapshot(server, base_url=admin)
                AppServer.catalog_snapshot(server, base_url=DEFAULT_BASE_URL)
                with self.assertRaises(ValueError):
                    AppServer.catalog_snapshot(server, base_url=LEGACY)
                self.assertEqual(catalog.call_count, 2)
