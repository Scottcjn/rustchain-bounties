# SPDX-License-Identifier: MIT
"""Three more silent-success paths found by auditing the payout pipeline on
current main (1cf0fd1) for #16471. Each completes green while its effect
does not happen:

1. `auto-pay.yml` "Resolve merged PR" step: `gh api ... 2>/dev/null || echo
   '[]'` turned a 403/5xx on the commit->PR lookup into "no associated PR",
   the run exited 0, and the merged PR was never paid and never retried.
2. `payment_markers._FENCE_RE` matched exactly three fence characters, so a
   4-backtick outer fence wrapping a 3-backtick inner block paired the two
   openings and left the tail of the block — quoted markers included — parsed
   as live prose.
3. `pr_review_gate.py` read PR reviews and inline comments one page only
   (<=100). On a busier PR the real first reviewer sits past page 1 and is
   reported as "someone else", closing a valid claim on a green run.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _gate():
    return _load("pr_review_gate_sweep", REPO_ROOT / "scripts" / "pr_review_gate.py")


def _markers():
    return _load("payment_markers_sweep", REPO_ROOT / "scripts" / "payment_markers.py")


class AutoPayWorkflowResolveStep(unittest.TestCase):
    """The commit->PR lookup failure must be red, not a silent zero."""

    WORKFLOW = REPO_ROOT / ".github" / "workflows" / "auto-pay.yml"

    def _resolve_script(self):
        text = self.WORKFLOW.read_text()
        start = text.index("Resolve merged PR from the pushed commit")
        block = text[start:]
        end = block.index("\n      - name:")
        return block[:end]

    def test_failed_lookup_exits_nonzero(self):
        script = self._resolve_script()
        # The `if ! gh api ...; then` guard must exist and the branch must
        # exit 1 (red), not echo '[]' and fall through to success.
        self.assertRegex(script, r"if ! pr_json=\$\(gh api")
        self.assertIn("exit 1", script)
        # And the old silent fallback must be gone.
        self.assertNotIn("|| echo '[]'", script)

    def test_lookup_failure_actually_fails_in_a_shell(self):
        """Execute the resolve step with a failing `gh`: it must exit non-zero.

        The step still carries `${{ github.repository }}` and `${{ github.sha }}`
        expressions, so they are substituted before bash sees the script —
        otherwise bash exits 1 with "bad substitution" before `gh` is ever
        called, and "NOT paid" is found only inside bash's own error message.
        The stub dir and output file live in a `tempfile.TemporaryDirectory`
        (not `REPO_ROOT/.git/...`, which is a FILE in a git worktree, and not
        a fixed /tmp path that can collide).
        """
        script = self._resolve_script()
        run = script[script.index("run: |") + len("run: |"):]
        run = "\n".join(line[10:] if line.startswith(" " * 10) else line.lstrip()
                        for line in run.splitlines())
        run = run.replace("${{ github.repository }}", "Scottcjn/rustchain-bounties")
        run = run.replace("${{ github.sha }}", "deadbeef")
        with tempfile.TemporaryDirectory() as td:
            bindir = Path(td) / "bin"
            bindir.mkdir()
            gh_stub = bindir / "gh"
            gh_stub.write_text("#!/bin/sh\nexit 1\n")
            gh_stub.chmod(0o755)
            out = Path(td) / "gh_out.txt"
            proc = subprocess.run(
                ["bash", "-e", "-c",
                 f'GITHUB_OUTPUT="{out}"; export GITHUB_OUTPUT; {run}'],
                capture_output=True, text=True,
                env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"})
        self.assertEqual(proc.returncode, 1,
                         f"resolve step should fail red on lookup error: {proc.stderr}")
        self.assertIn("NOT paid", proc.stdout + proc.stderr)

    def test_lookup_success_writes_outputs_and_continues(self):
        """The guard must not break the happy path: a succeeding `gh` writes
        number=/author= to $GITHUB_OUTPUT and exits 0."""
        script = self._resolve_script()
        run = script[script.index("run: |") + len("run: |"):]
        run = "\n".join(line[10:] if line.startswith(" " * 10) else line.lstrip()
                        for line in run.splitlines())
        run = run.replace("${{ github.repository }}", "Scottcjn/rustchain-bounties")
        run = run.replace("${{ github.sha }}", "deadbeef")
        with tempfile.TemporaryDirectory() as td:
            bindir = Path(td) / "bin"
            bindir.mkdir()
            gh_stub = bindir / "gh"
            gh_stub.write_text('#!/bin/sh\necho \'[{"number":42,"user":{"login":"alice"}}]\'\n')
            gh_stub.chmod(0o755)
            out = Path(td) / "gh_out.txt"
            proc = subprocess.run(
                ["bash", "-e", "-c",
                 f'GITHUB_OUTPUT="{out}"; export GITHUB_OUTPUT; {run}'],
                capture_output=True, text=True,
                env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            contents = out.read_text()
            self.assertIn("number=42", contents)
            self.assertIn("author=alice", contents)
            self.assertIn("Resolved PR #42 by alice", proc.stdout)


class FenceLengthParsing(unittest.TestCase):
    """A 4-backtick outer fence must wrap an inner 3-backtick block as ONE
    fenced region, so a marker inside it is a quotation, not a payment."""

    M = "<!-- RTC-AutoPay-Confirmed kind=claim claim=9 -->"

    def test_4tick_outer_wrapping_3tick_inner_is_quoted(self):
        pm = _markers()
        body = f"note:\n````markdown\n```html\n{self.M}\n```\nend\n````\n"
        self.assertFalse(pm.body_records_payment(body))

    def test_4tick_outer_with_bare_marker_inside_is_quoted(self):
        pm = _markers()
        body = f"````\n{self.M}\n````\n"
        self.assertFalse(pm.body_records_payment(body))

    def test_bare_own_line_marker_is_live(self):
        pm = _markers()
        self.assertTrue(pm.body_records_payment(f"prose\n{self.M}\n"))

    def test_unterminated_fence_runs_to_end(self):
        pm = _markers()
        self.assertFalse(pm.body_records_payment(f"```\n{self.M}\n"))

    def test_tilde_fence_is_stripped(self):
        pm = _markers()
        self.assertFalse(pm.body_records_payment(f"~~~\n{self.M}\n~~~\n"))

    def test_closing_fence_must_be_same_char_and_at_least_as_long(self):
        pm = _markers()
        # 5 backticks close a 4-backtick fence (GitHub: n-or-more).
        self.assertFalse(pm.body_records_payment(f"````\n{self.M}\n`````\n"))

    def test_shorter_run_does_not_close_fence(self):
        pm = _markers()
        # Inside a 4-tick fence, a lone ``` line is content, not a close, so
        # the second marker (after the ``` line) is still inside the fence.
        body = f"````\n{self.M}\n```\ntext\n{self.M}\n````\n"
        self.assertFalse(pm.body_records_payment(body))


class GatePaginatesMoneyReads(unittest.TestCase):
    """Reviews and inline comments are read to exhaustion, not one page."""

    SUBSTANTIVE = (
        "The retry loop in `scripts/auto-pay.py` swallows the HTTPError and "
        "reports success; real defect, needs a guard before merge."
    )

    def _run_gate_with_two_pages(self):
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        pages = {
            # Page 1: 100 rubber-stamp reviews by mallory (no markers, short).
            1: [{"user": {"login": "mallory"}, "body": "LGTM",
                 "submitted_at": "2026-07-01T00:00:00Z"}] * 100,
            # Page 2: alice's real review, later in time but FIRST substantive.
            2: [{"user": {"login": "alice"}, "body": self.SUBSTANTIVE,
                 "submitted_at": "2026-07-02T00:00:00Z"}],
        }
        calls = []

        def fake_api(path, method="GET", data=None, strict=False):
            calls.append((method, path))
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "POST" and path.endswith("/comments"):
                return {}
            if method == "PATCH":
                return {}
            if "/reviews" in path:
                m = re.search(r"[?&]page=(\d+)", path)
                return pages.get(int(m.group(1)) if m else 1, [])
            if "/pulls/" in path and "/comments" in path:
                return []
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": "Bounty #73 claim: review of PR #1396",
                        "body": "PR #1396\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        mod.api = fake_api
        mod.main()
        return calls

    def test_second_page_review_is_seen(self):
        calls = self._run_gate_with_two_pages()
        page2 = [p for _, p in calls if "/reviews" in p and re.search(r"[?&]page=2\b", p)]
        self.assertTrue(page2, "reviews must be paginated past page 1")

    def test_page_two_reviewer_is_not_closed_as_not_first(self):
        """alice (page 2) is the first substantive reviewer; mallory's 100
        LGTMs on page 1 are rubber stamps. Under one-page reads the gate saw
        first=none and CLOSED the claim as 'reviewed by someone else'."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        # Re-run capturing the close verdict via the comments channel.
        verdicts = []

        def fake_api(path, method="GET", data=None, strict=False):
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "POST" and path.endswith("/comments"):
                verdicts.append(data["body"]); return {}
            if method == "PATCH":
                return {}
            if "/reviews" in path:
                m = re.search(r"[?&]page=(\d+)", path)
                page = int(m.group(1)) if m else 1
                if page == 1:
                    return [{"user": {"login": "mallory"}, "body": "LGTM",
                             "submitted_at": "2026-07-01T00:00:00Z"}] * 100
                return [{"user": {"login": "alice"}, "body": self.SUBSTANTIVE,
                         "submitted_at": "2026-07-02T00:00:00Z"}]
            if "/pulls/" in path and "/comments" in path:
                return []
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": "Bounty #73 claim: review of PR #1396",
                        "body": "PR #1396\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        mod.api = fake_api
        mod.main()
        self.assertTrue(any("verified eligible" in v for v in verdicts),
                        f"page-2 reviewer must be approved, verdicts={verdicts}")
        self.assertFalse(any("first reviewed by" in v for v in verdicts))


if __name__ == "__main__":
    unittest.main()
