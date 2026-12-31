# SPDX-License-Identifier: MIT
import unittest

class TestExplorerBounty517(unittest.TestCase):
    def test_bug_report_exists_and_covers_requirements(self):
        import pathlib
        p = pathlib.Path("submissions/bounty-517/bug-report.md")
        self.assertTrue(p.exists(), "Bug report markdown file must exist")
        content = p.read_text()
        self.assertIn("https://50.28.86.131/explorer", content)
        self.assertIn("Transactions", content)
        self.assertIn("Browser", content)

if __name__ == "__main":
    unittest.main()
