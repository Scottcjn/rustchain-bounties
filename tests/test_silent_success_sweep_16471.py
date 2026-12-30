# SPDX-License-Identifier: MIT
"""Two more silent-success paths found by auditing the payout pipeline on
current main (1cf0fd1) for #16471. Each completes green while its effect
does not happen:

1. `auto-pay.yml` "Resolve merged PR" step: `gh api ... 2>/dev/null || echo
   '[]'` turned a 403/5xx on the commit->PR lookup into "no associated PR",
   the run exited 0, and the merged PR was never paid and never retried.
2. `payment_markers._FENCE_RE` matched exactly three fence characters, so a
   4-backtick outer fence wrapping a 3-backtick inner block paired the two
   openings and left the tail of the block — quoted markers included — parsed
   as live prose.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
        with tempfile.TemporaryDirectory() as td:
            bindir = Path(td) / "bin"
            bindir.mkdir()
            gh_stub = bindir / "gh"
            gh_stub.write_text("#!/bin/sh\nexit 1\n")
            gh_stub.chmod(0o755)
            out = Path(td) / "gh_out.txt"
            proc = self._run_resolve(bindir, out)
        self.assertEqual(proc.returncode, 1,
                         f"resolve step should fail red on lookup error: {proc.stderr}")
        self.assertIn("NOT paid", proc.stdout + proc.stderr)

    def _bash_dedent(self, text):
        """GHA `run: |` block: block indent is 10 spaces; keep relative indent
        inside so multi-line statements (like the if/then/fi guard) survive."""
        return "\n".join(line[10:] if line.startswith(" " * 10) else line
                         for line in text.splitlines())

    def _run_resolve(self, bindir, out):
        script = self._resolve_script()
        run = script[script.index("run: |") + len("run: |"):]
        run = self._bash_dedent(run)
        run = run.replace("${{ github.repository }}", "Scottcjn/rustchain-bounties")
        run = run.replace("${{ github.sha }}", "deadbeef")
        return subprocess.run(
            ["bash", "-e", "-c",
             f'GITHUB_OUTPUT="{out}"; export GITHUB_OUTPUT; {run}'],
            capture_output=True, text=True,
            env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"})

    def test_lookup_success_writes_outputs_and_continues(self):
        """The guard must not break the happy path: a succeeding `gh` writes
        number=/author= to $GITHUB_OUTPUT and exits 0."""
        with tempfile.TemporaryDirectory() as td:
            bindir = Path(td) / "bin"
            bindir.mkdir()
            gh_stub = bindir / "gh"
            gh_stub.write_text('#!/bin/sh\necho \'[{"number":42,"user":{"login":"alice"}}]\'\n')
            gh_stub.chmod(0o755)
            out = Path(td) / "gh_out.txt"
            proc = self._run_resolve(bindir, out)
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


if __name__ == "__main__":
    unittest.main()
