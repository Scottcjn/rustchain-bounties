#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Successful `gh` calls with unusable JSON must not become empty payouts.

`_list()` builds both halves of the payout candidate set. A `gh issue list`
that exits 0 but emits blank or truncated stdout used to become `[]`, so the
whole payout run printed `0 candidates / 0 paid` and exited successfully.

A valid JSON empty array is the authoritative empty result. Blank stdout and
malformed JSON are failed enumerations and must raise `GhError` before any
payout work is reported as successful.
"""
import contextlib
import importlib.util
import io
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("GITHUB_TOKEN", "dummy")
os.environ.setdefault("RTC_ADMIN_KEY", "dummy")
os.environ.setdefault("RTC_VPS_HOST", "127.0.0.1")
os.environ.setdefault("GH_REPO", "owner/repo")
os.environ.setdefault("RATE_RTC", "3")
os.environ.setdefault("MAX_PER_RUN", "40")

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bounty_payout.py"


def _load_module(stdout):
    """Import the payout script with `gh issue list` returning `stdout`.

    The script runs its candidate-enumeration loop at import time, so this is
    also a full-run regression: a failing assertion here would have been a
    green, zero-candidate payout process in production.
    """
    def fake_run(args, *a, **kw):
        return mock.Mock(stdout=stdout, stderr="", returncode=0)

    with mock.patch.object(subprocess, "run", fake_run):
        spec = importlib.util.spec_from_file_location("bounty_payout_list_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


# A normal authoritative-empty baseline. The actual `_list` cases below replace
# this module's `gh` so the script's import-time loop stays out of their way.
bp = _load_module("[]")


class ListParsingTests(unittest.TestCase):
    def _list_with(self, stdout):
        with mock.patch.object(bp, "gh", return_value=stdout):
            return bp._list(["--limit", "400"])

    def test_malformed_json_raises_gh_error(self):
        with self.assertRaises(bp.GhError):
            self._list_with("{not json")

    def test_empty_stdout_raises_gh_error(self):
        with self.assertRaises(bp.GhError):
            self._list_with("")

    def test_whitespace_stdout_raises_gh_error(self):
        with self.assertRaises(bp.GhError):
            self._list_with(" \n\t")

    def test_valid_empty_array_is_authoritative_empty_result(self):
        self.assertEqual(self._list_with("[]"), [])

    def test_malformed_diagnostic_is_bounded(self):
        with self.assertRaises(bp.GhError) as caught:
            self._list_with("{" + "A" * 500)
        message = str(caught.exception)
        self.assertIn("output head", message)
        self.assertNotIn("A" * 121, message)


class FullRunFailsClosedTests(unittest.TestCase):
    def _assert_gh_error(self, stdout):
        # Each import creates a fresh GhError class, so compare the exception
        # type by name rather than identity with the baseline module's class.
        with self.assertRaises(Exception) as caught:
            _load_module(stdout)
        self.assertEqual(type(caught.exception).__name__, "GhError")

    def test_malformed_candidate_enumeration_cannot_finish_green(self):
        self._assert_gh_error("{")

    def test_blank_candidate_enumeration_cannot_finish_green(self):
        self._assert_gh_error("   \n")

    def test_valid_empty_array_still_completes_with_zero_candidates(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            module = _load_module("[]")
        self.assertEqual(module.issues, [])
        self.assertEqual(module.paid, 0)
        self.assertIn("0 candidate issues", output.getvalue())


if __name__ == "__main__":
    unittest.main()
