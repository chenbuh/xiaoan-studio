import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request
from io import BytesIO

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import system_updater as updater


class SystemUpdaterTests(unittest.TestCase):
    def test_dispatch_requires_token_and_fixed_branch(self):
        with patch.dict(os.environ, {"XIAOAN_UPDATE_GITHUB_TOKEN": ""}):
            with self.assertRaisesRegex(ValueError, "未配置"):
                updater.perform_update()
        with patch.dict(os.environ, {"XIAOAN_UPDATE_GITHUB_TOKEN": "test-token"}):
            with self.assertRaisesRegex(ValueError, "仅允许部署 main"):
                updater.perform_update("refs/heads/attacker")

    def test_dispatches_fixed_workflow_using_main(self):
        response = BytesIO(b"")
        response.status = 204
        with patch.dict(os.environ, {"XIAOAN_UPDATE_GITHUB_TOKEN": "test-token"}), patch.object(
            updater.urllib.request, "urlopen", return_value=response
        ) as urlopen:
            result = updater.perform_update("main")
        self.assertEqual(result, {"accepted": True, "target_ref": "main", "status": "queued"})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/chenbuh/xiaoan-studio/actions/workflows/deploy.yml/dispatches")
        self.assertEqual(json.loads(request.data), {"ref": "main"})
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")

    def test_github_errors_are_reported_without_response_body(self):
        error = HTTPError("https://api.github.com", 403, "denied", {}, BytesIO(b"token leak"))
        with patch.dict(os.environ, {"XIAOAN_UPDATE_GITHUB_TOKEN": "secret"}), patch.object(
            updater.urllib.request, "urlopen", side_effect=error
        ):
            with self.assertRaisesRegex(ValueError, "Actions: write") as caught:
                updater.perform_update()
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("token leak", str(caught.exception))
        error.close()

    def test_release_check_compares_published_version_without_token(self):
        response = BytesIO(json.dumps({"tag_name": "v2.0.0"}).encode())
        with patch.dict(os.environ, {"XIAOAN_UPDATE_GITHUB_TOKEN": ""}), patch.object(
            updater, "current_version", return_value="1.0.0"
        ), patch.object(updater.urllib.request, "urlopen", return_value=response):
            status = updater.fetch_latest_tag()
        self.assertEqual(status["latest_version"], "v2.0.0")
        self.assertTrue(status["update_available"])
        self.assertFalse(status["update_ready"])


if __name__ == "__main__":
    unittest.main()
