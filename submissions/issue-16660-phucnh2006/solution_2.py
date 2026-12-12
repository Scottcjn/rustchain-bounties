import unittest
from unittest.mock import patch, MagicMock

class TestMalformedGhJsonRegression(unittest.TestCase):

    @patch("scripts.bounty_payout.subprocess.run")
    def test_malformed_json_fails_closed(self, mock_subprocess_run):
        """
        Asserts that if gh exits with 0 but returns malformed JSON (e.g., '{'),
        _list() raises GhError rather than silently returning an empty list [].
        """
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "{"
        mock_result.stderr = ""
        mock_subprocess_run.return_value = mock_result

        from scripts.bounty_payout import _list, GhError

        with self.assertRaises(GhError) as ctx:
            _list(["some", "endpoint"])

        err_msg = str(ctx.exception)
        self.assertIn("Failed to parse JSON", err_msg)
        self.assertIn("{", err_msg)

if __name__ == "__main__":
    unittest.main()