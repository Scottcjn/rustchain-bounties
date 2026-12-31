#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for scripts/parse_bounty_spec.py — the machine-readable bounty
spec that decides PAID vs NOT PAYABLE.

THE RULE the payout pipeline enforces: an issue with no ```bounty-spec block,
or a block with `paid: false`, is NOT PAYABLE. That single rule kills the
"claimed a feature-request issue" false positives (#14041/#14047). No test
pinned it until now — the parser is the gate, and the gate had no gate.
"""
import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "parse_bounty_spec.py"
_spec = importlib.util.spec_from_file_location("parse_bounty_spec", SCRIPT)
pbs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pbs)

FULL_SPEC = """\
Some prose.

```bounty-spec
paid: true
reward_rtc: 7
per: per-item        # one-time | per-item | per-pr
cap: 1               # max payouts (multi-claim faucet guard)
submit: [pr, email]  # pr | comment | email
not_in_repo: true    # asset/code must not already exist in target repo
target_repo: Scottcjn/xonotic-rustchain
review_rubric: { min_findings: 2, line_level: true, already_merged_ok: false }
```
"""

CORRECTED_SPEC = """\
```bounty-spec
# CORRECTED 2026-08-18. The previous block read `per: one-time` / `cap: 1`,
# which was auto-backfilled and never reviewed.
paid: true
```
"""


class TestParseBountySpec(unittest.TestCase):
    def test_full_spec_parses_all_fields(self):
        spec = pbs.parse_bounty_spec(FULL_SPEC)
        self.assertIsNotNone(spec)
        self.assertIs(spec["paid"], True)
        self.assertEqual(spec["reward_rtc"], 7)
        self.assertEqual(spec["per"], "per-item")
        self.assertEqual(spec["cap"], 1)
        self.assertEqual(spec["submit"], ["pr", "email"])
        self.assertIs(spec["not_in_repo"], True)
        self.assertEqual(spec["target_repo"], "Scottcjn/xonotic-rustchain")
        self.assertEqual(spec["review_rubric"]["min_findings"], 2)
        self.assertIs(spec["review_rubric"]["line_level"], True)
        self.assertIs(spec["review_rubric"]["already_merged_ok"], False)

    def test_inline_comments_are_stripped(self):
        spec = pbs.parse_bounty_spec(FULL_SPEC)
        self.assertEqual(spec["per"], "per-item")
        self.assertNotIn("|", str(spec["per"]))

    def test_no_block_is_not_payable(self):
        spec = pbs.parse_bounty_spec("Just an issue body with no spec fence.")
        self.assertIsNone(spec)
        ok, why = pbs.is_payable(spec)
        self.assertFalse(ok)
        self.assertIn("no bounty-spec", why)

    def test_paid_false_is_not_payable(self):
        spec = pbs.parse_bounty_spec("```bounty-spec\npaid: false\n```\n")
        ok, why = pbs.is_payable(spec)
        self.assertFalse(ok)
        self.assertIn("paid:false", why)

    def test_missing_reward_is_not_payable(self):
        spec = pbs.parse_bounty_spec("```bounty-spec\npaid: true\n```\n")
        ok, why = pbs.is_payable(spec)
        self.assertFalse(ok)
        self.assertIn("reward", why)

    def test_corrected_spec_with_comment_lines(self):
        """#13953's real-world shape: comments above keys must not break parse."""
        spec = pbs.parse_bounty_spec(CORRECTED_SPEC)
        self.assertIsNotNone(spec)
        self.assertIs(spec["paid"], True)
        # The explanatory comment must not leak into the parsed keys.
        self.assertNotIn("# CORRECTED 2026-08-18. The previous block read",
                         " ".join(str(v) for v in spec.values()))

    def test_commented_out_key_is_ignored(self):
        body = ("```bounty-spec\n# paid: true\npaid: false\nreward_rtc: 5\n```\n")
        spec = pbs.parse_bounty_spec(body)
        self.assertIs(spec["paid"], False)

    def test_empty_body_is_not_payable(self):
        self.assertIsNone(pbs.parse_bounty_spec(""))
        self.assertIsNone(pbs.parse_bounty_spec(None))

    def test_payable_verdict_for_full_spec(self):
        ok, why = pbs.is_payable(pbs.parse_bounty_spec(FULL_SPEC))
        self.assertTrue(ok)
        self.assertEqual(why, "payable")


if __name__ == "__main__":
    unittest.main()
