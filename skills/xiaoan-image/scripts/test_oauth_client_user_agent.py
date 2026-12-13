import unittest
from unittest.mock import MagicMock, patch

import oauth_client


class OAuthClientUserAgentTests(unittest.TestCase):
    def _captured_request(self, headers=None):
        response = MagicMock()
        response.read.return_value = b"{}"
        opener_response = MagicMock()
        opener_response.__enter__.return_value = response
        with patch.object(oauth_client, "urlopen", return_value=opener_response) as mocked:
            oauth_client._http_json("https://oauth.invalid/token", headers=headers)
        return mocked.call_args.args[0]

    def test_sets_identifying_user_agent_by_default(self):
        request = self._captured_request()
        self.assertEqual(
            request.get_header("User-agent"),
            "XiaoAn-Studio/1.0.0 (+https://image.22codex.xyz)",
        )

    def test_allows_caller_to_override_user_agent(self):
        request = self._captured_request({"User-Agent": "Test-Agent/1.0"})
        self.assertEqual(request.get_header("User-agent"), "Test-Agent/1.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
