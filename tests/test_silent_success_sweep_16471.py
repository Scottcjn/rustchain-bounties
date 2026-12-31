# SPDX-License-Identifier: MIT
"""Silent-success paths found by auditing the payout pipeline for #16471.
Each completes green while its effect does not happen:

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
import os
import re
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


def _gate():
    return _load("pr_review_gate_sweep", REPO_ROOT / "scripts" / "pr_review_gate.py")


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
        self.assertRegex(script, r"if pr_json=\$\(gh api")
        self.assertIn("sleep $((attempt * 5))", script)
        self.assertIn("exit 1", script)
        # gh's own error must reach the log, and the workflow expressions
        # must arrive through env, not be pasted into the script text.
        self.assertNotIn("2>/dev/null)", script)
        self.assertNotIn("${{ github.", script[script.index("run: |"):])
        # And the old silent fallback must be gone.
        self.assertNotIn("|| echo '[]'", script)

    def test_lookup_failure_actually_fails_in_a_shell(self):
        """Execute the resolve step with a failing `gh`: it must exit non-zero.

        REPO and SHA reach the script through env, as they do in Actions.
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
        # The step sleeps between attempts; a stub keeps the tests fast.
        sleep_stub = Path(bindir) / "sleep"
        sleep_stub.write_text("#!/bin/sh\nexit 0\n")
        sleep_stub.chmod(0o755)
        script = self._resolve_script()
        run = script[script.index("run: |") + len("run: |"):]
        run = self._bash_dedent(run)
        return subprocess.run(
            ["bash", "-e", "-c",
             f'GITHUB_OUTPUT="{out}"; export GITHUB_OUTPUT; {run}'],
            capture_output=True, text=True,
            env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}",
                 "REPO": "Scottcjn/rustchain-bounties", "SHA": "deadbeef"})

    def test_lookup_success_writes_outputs_and_continues(self):
        """The guard must not break the happy path: a succeeding `gh` writes
        number=/author= to $GITHUB_OUTPUT and exits 0."""
        with tempfile.TemporaryDirectory() as td:
            bindir = Path(td) / "bin"
            bindir.mkdir()
            gh_stub = bindir / "gh"
            gh_stub.write_text('#!/bin/sh\necho \'[{"number":42,"merged_at":"2026-01-01T00:00:00Z","user":{"login":"alice"}}]\'\n')
            gh_stub.chmod(0o755)
            out = Path(td) / "gh_out.txt"
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            contents = out.read_text()
            self.assertIn("number=42", contents)
            self.assertIn("author=alice", contents)
            self.assertIn("Resolved PR #42 by alice", proc.stdout)


    def _stub(self, td, body):
        bindir = Path(td) / "bin"
        bindir.mkdir()
        gh_stub = bindir / "gh"
        gh_stub.write_text(body)
        gh_stub.chmod(0o755)
        return bindir, Path(td) / "gh_out.txt"

    def test_lookup_is_retried_before_failing(self):
        """A lookup that fails twice and then works must pay, not fail."""
        with tempfile.TemporaryDirectory() as td:
            count = Path(td) / "count"
            bindir, out = self._stub(td, (
                "#!/bin/sh\n"
                f'n=$(cat "{count}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{count}"\n'
                'if [ "$n" -lt 3 ]; then echo "HTTP 502" >&2; exit 1; fi\n'
                'echo \'[{"number":7,"merged_at":"2026-01-01T00:00:00Z","user":{"login":"bob"}}]\'\n'))
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(count.read_text().strip(), "3")
            self.assertIn("number=7", out.read_text())
            # gh's own error is visible, not swallowed
            self.assertIn("HTTP 502", proc.stderr)

    def test_three_failures_then_red(self):
        with tempfile.TemporaryDirectory() as td:
            count = Path(td) / "count"
            bindir, out = self._stub(td, (
                "#!/bin/sh\n"
                f'n=$(cat "{count}" 2>/dev/null || echo 0); echo $((n+1)) > "{count}"\n'
                "exit 1\n"))
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(count.read_text().strip(), "3")
            self.assertFalse(out.exists() and "number=" in out.read_text())

    def _counting_stub(self, td, replies):
        """gh stub that prints replies[n-1] on call n (last one repeats)."""
        count = Path(td) / "count"
        lines = ["#!/bin/sh",
                 f'n=$(cat "{count}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{count}"']
        for i, reply in enumerate(replies, 1):
            cond = f'[ "$n" -eq {i} ]' if i < len(replies) else "true"
            lines.append(f"if {cond}; then printf '%s' '{reply}'; exit 0; fi")
        bindir, out = self._stub(td, "\n".join(lines) + "\n")
        return bindir, out, count

    def test_non_list_response_is_red_not_no_pr(self):
        """gh exits 0 but returns an error object, nothing, or two documents:
        that is not 'no associated PR'. It is retried, then fails red."""
        for payload in ('{"message":"Server Error"}', "", '{"message":"e"}[]'):
            with tempfile.TemporaryDirectory() as td:
                bindir, out, count = self._counting_stub(td, [payload])
                proc = self._run_resolve(bindir, out)
                self.assertEqual(proc.returncode, 1, payload)
                self.assertEqual(count.read_text().strip(), "3", payload)
                self.assertIn("NOT paid", proc.stdout + proc.stderr)

    def test_bad_reply_then_good_list_resolves(self):
        with tempfile.TemporaryDirectory() as td:
            bindir, out, count = self._counting_stub(td, [
                '{"message":"Server Error"}',
                '[{"number":9,"merged_at":"2026-01-01T00:00:00Z","user":{"login":"cy"}}]'])
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(count.read_text().strip(), "2")
            self.assertIn("number=9", out.read_text())

    def test_open_pr_listed_first_is_not_the_one_paid(self):
        with tempfile.TemporaryDirectory() as td:
            bindir, out, _ = self._counting_stub(td, [
                '[{"number":1,"merged_at":null,"user":{"login":"open"}},'
                '{"number":2,"merged_at":"2026-01-01T00:00:00Z","user":{"login":"merged"}}]'])
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("number=2", out.read_text())
            self.assertIn("author=merged", out.read_text())

    def test_only_open_prs_means_nothing_to_pay(self):
        with tempfile.TemporaryDirectory() as td:
            bindir, out, _ = self._counting_stub(td, [
                '[{"number":1,"merged_at":null,"user":{"login":"open"}}]'])
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("nothing to pay", proc.stdout)
            self.assertNotIn("number=1", out.read_text())

    def test_empty_list_is_still_no_pr_and_green(self):
        with tempfile.TemporaryDirectory() as td:
            bindir, out = self._stub(td, "#!/bin/sh\necho '[]'\n")
            proc = self._run_resolve(bindir, out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("nothing to pay", proc.stdout)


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

    def test_fence_with_text_after_it_does_not_close(self):
        """Inside a block, "```python" is content, not a closing fence, so a
        marker after it is still quoted."""
        pm = _markers()
        body = f"```\nexample:\n```python\n{self.M}\n```\n"
        self.assertFalse(pm.body_records_payment(body))

    def test_closing_fence_may_have_trailing_spaces(self):
        pm = _markers()
        body = f"```\nquoted\n```   \n{self.M}\n"
        self.assertTrue(pm.body_records_payment(body))

    def test_backtick_line_with_backtick_info_is_not_a_fence(self):
        """```code``` at the start of a line is inline code. It must not open
        a fence that swallows the real marker below it."""
        pm = _markers()
        body = f"```pip install x``` worked.\n\n{self.M}\n"
        self.assertTrue(pm.body_records_payment(body))

    def test_tilde_fence_info_may_hold_backticks(self):
        pm = _markers()
        body = f"~~~ a`b\n{self.M}\n~~~\n"
        self.assertFalse(pm.body_records_payment(body))

    def test_longer_closer_closes_and_text_after_it_is_live(self):
        pm = _markers()
        body = f"```\nquoted\n`````\n{self.M}\n"
        self.assertTrue(pm.body_records_payment(body))

    def test_other_fence_character_does_not_close(self):
        pm = _markers()
        body = f"```\nx\n~~~\n{self.M}\n```\n"
        self.assertFalse(pm.body_records_payment(body))

    def test_deeply_indented_fence_inside_a_block_does_not_close(self):
        """A closer may sit at most 3 columns right of its opener."""
        pm = _markers()
        for inner in ("    ```", "\t```"):
            body = f"```\ndoc:\n{inner}\n{self.M}\n```\n"
            self.assertFalse(pm.body_records_payment(body), repr(inner))

    def test_fence_inside_a_list_item_still_closes(self):
        pm = _markers()
        body = f"10. step\n\n    ```\n    a\n    ```\n\n{self.M}\n"
        self.assertTrue(pm.body_records_payment(body))

    def test_non_breaking_space_after_fence_is_not_a_closer(self):
        pm = _markers()
        body = f"```\na\n```\u00a0\n{self.M}\n```\n"
        self.assertFalse(pm.body_records_payment(body))

    def test_crlf_bodies_pair_the_same_way(self):
        pm = _markers()
        body = f"````\r\n```\r\n{self.M}\r\n```\r\n````\r\n"
        self.assertFalse(pm.body_records_payment(body))
        self.assertTrue(pm.body_records_payment(body + self.M + "\r\n"))


class DirectiveCallerUsesTheSameFenceRules(unittest.TestCase):
    """find_payment_directive is the caller that moves money, so the fence
    rules are checked through it too."""

    D = "Payment: 500 RTC"

    def _find(self):
        scripts = str(REPO_ROOT / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        return _load("auto_pay_sweep", REPO_ROOT / "scripts" / "auto-pay.py").find_payment_directive

    def test_quoted_directives_do_not_pay(self):
        find = self._find()
        for body in (
            f"````markdown\n```\n{self.D}\n```\nend\n````\n",
            f"```\nexample:\n```python\n{self.D}\n```\n",
            f"```\ndoc:\n    ```\n{self.D}\n```\n",
            f"````\r\n```\r\n{self.D}\r\n```\r\n````\r\n",
        ):
            self.assertIsNone(find(body), repr(body))

    def test_live_directive_after_a_closed_block_pays(self):
        find = self._find()
        self.assertEqual(find(f"```\nquoted\n```\n{self.D}\n"), 500.0)
        self.assertEqual(find(f"```pip install x``` worked.\n\n{self.D}\n"), 500.0)


class GatePaginatesMoneyReads(unittest.TestCase):
    """Reviews and inline comments are read to exhaustion, not one page."""

    SUBSTANTIVE = (
        "The retry loop in `scripts/auto-pay.py` swallows the HTTPError and "
        "reports success; real defect, needs a guard before merge."
    )

    def test_second_page_review_is_seen(self):
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        fake_api, calls = self._fake_api_factory(mod)
        mod.api = fake_api
        mod.main()
        page2 = [p for _, _, p, _ in calls
                 if "/reviews" in p and re.search(r"[?&]page=2\b", p)]
        self.assertTrue(page2, "reviews must be paginated past page 1")

    def _fake_api_factory(self, mod, title="Bounty #73 claim: review of rustchain-bounties PR #1396"):
        """Build the shared fake api. Returns (fake_api, calls); calls are
        (mod, method, path, post_body_or_None)."""
        calls = []
        pages = {
            # Page 1: 100 rubber-stamp reviews by mallory (no markers, short).
            1: [{"user": {"login": "mallory"}, "body": "LGTM",
                 "submitted_at": "2026-07-01T00:00:00Z"}] * 100,
            # Page 2: alice's real review, later in time but FIRST substantive.
            2: [{"user": {"login": "alice"}, "body": self.SUBSTANTIVE,
                 "submitted_at": "2026-07-02T00:00:00Z"}],
        }

        def fake_api(path, method="GET", data=None, strict=False):
            calls.append((mod, method, path,
                          (data or {}).get("body") if method == "POST" else None))
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "POST" and path.endswith("/comments"):
                return {}
            if method == "PATCH":
                return {}
            if method == "DELETE":
                return {}
            if "/reviews" in path:
                p = re.search(r"[?&]page=(\d+)", path)
                return pages.get(int(p.group(1)) if p else 1, [])
            if "/pulls/" in path and "/comments" in path:
                return []
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": title,
                        "body": "reviewed the PR\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        return fake_api, calls

    def test_page_two_reviewer_is_not_closed_as_not_first(self):
        """alice (page 2) is the first substantive reviewer; mallory's 100
        LGTMs on page 1 are rubber stamps. Under one-page reads the gate saw
        first=none and CLOSED the claim as 'reviewed by someone else'."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        fake_api, calls = self._fake_api_factory(mod)
        mod.api = fake_api
        mod.main()
        # Approved through the normal eligible path, never closed as not-first.
        posts = [body for _, m, _, body in calls if m == "POST" and body]
        self.assertTrue(any("verified eligible" in b for b in posts),
                        f"page-2 reviewer must be approved, posts={posts}")

    def test_first_page_404_returns_none_not_crash(self):
        """Scottcjn's exact case: a claim '...for rustchain-bounties PR
        #13434' whose default target 404s. Before the fix the strict read
        raised ApiError on page 1 and the gate crashed AFTER gate-processed
        was added — claim skipped on later sweeps with no verdict. The
        reviews fallbacks must still run: prose rescue wins."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        fake_api, calls = self._fake_api_factory(mod)
        seen = {"default_404": False, "alt_reviews": False}

        def path_aware(path, method="GET", data=None, strict=False):
            if "/pulls/" in path and "/reviews" in path:
                if "Rustchain" in path:
                    if not seen["default_404"]:
                        seen["default_404"] = True
                        raise mod.ApiError(f"GET {path} -> HTTP 404")
                else:
                    seen["alt_reviews"] = True
            return fake_api(path, method, data, strict)

        mod.api = path_aware
        mod.main()
        self.assertTrue(seen["default_404"], "default target must 404 first")
        self.assertTrue(seen["alt_reviews"],
                        "prose-rescue must retry the repo named in the claim")
        # And the claim is adjudicated, not stranded under gate-processed.
        posts = [body for _, m, _, body in calls if m == "POST" and body]
        self.assertTrue(any("verified eligible" in b for b in posts), posts)

    def test_unresolvable_review_404_holds_needs_human(self):
        """When the PR isn't found in either repo, the gate must say
        'couldn't read reviews' and label needs-human — not crash."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        posts = []

        def fake_api(path, method="GET", data=None, strict=False):
            if method == "POST" and path.endswith("/comments"):
                posts.append(data["body"]); return {}
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "PATCH":
                return {}
            if "/reviews" in path:
                raise mod.ApiError(f"GET {path} -> HTTP 404")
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
        self.assertTrue(any("couldn't read reviews" in p for p in posts), posts)
        self.assertFalse(any("verified eligible" in p for p in posts), posts)

    def test_inline_comments_are_paginated(self):
        """The inline-comment read must paginate too: the rubber-stamp
        filter counts inline comments per author, so a claim past page 1
        must not be judged on a false 'zero inline comments'."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        seen = {"inline_pages": set()}

        def fake_api(path, method="GET", data=None, strict=False):
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "POST" and path.endswith("/comments"):
                return {}
            if method == "PATCH":
                return {}
            if "/reviews" in path:
                return [{"user": {"login": "alice"}, "body": self.SUBSTANTIVE,
                         "submitted_at": "2026-07-01T00:00:00Z"}]
            if "/pulls/" in path and "/comments" in path:
                m = re.search(r"[?&]page=(\d+)", path)
                page = int(m.group(1)) if m else 1
                seen["inline_pages"].add(page)
                # Page 1: a full 100-item page, so pagination must continue.
                return ([{"user": {"login": "alice"}, "path": "x.py"}] * 100
                        if page == 1 else [])
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": "Bounty #73 claim: review of rustchain-bounties PR #1396",
                        "body": "reviewed the PR\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        mod.api = fake_api
        mod.main()
        self.assertIn(2, seen["inline_pages"],
                      "inline comments must be read past a full first page")

    def test_inline_read_failure_holds_instead_of_partial_read(self):
        """A later-page failure (or a non-list page) must hold the claim for
        a human, not adjudicate on a partial list."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        posts = []

        def fake_api(path, method="GET", data=None, strict=False):
            if method == "POST" and path.endswith("/comments"):
                posts.append(data["body"]); return {}
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "PATCH":
                return {}
            if "/reviews" in path:
                return [{"user": {"login": "alice"}, "body": self.SUBSTANTIVE,
                         "submitted_at": "2026-07-01T00:00:00Z"}]
            if "/pulls/" in path and "/comments" in path:
                m = re.search(r"[?&]page=(\d+)", path)
                page = int(m.group(1)) if m else 1
                if page == 1:
                    return [{"user": {"login": "alice"}, "path": "x.py"}] * 100
                raise mod.ApiError(f"GET {path} -> HTTP 500")
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": "Bounty #73 claim: review of rustchain-bounties PR #1396",
                        "body": "reviewed the PR\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        mod.api = fake_api
        mod.main()
        self.assertTrue(any("inline review comments" in p for p in posts), posts)
        self.assertFalse(any("verified eligible" in p for p in posts), posts)

    def _bob_case(self, mod, inline_api):
        """Scottcjn's simulation: alice is the first substantive reviewer
        (short body, NO inline comments of her own), and an earlier bob
        review carries ONLY inline comments. With the inline read failing,
        bob's comments are invisible — the gate must HOLD for a human, not
        rubber-stamp alice on an unreadable list."""
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        posts = []

        def fake_api(path, method="GET", data=None, strict=False):
            if method == "POST" and path.endswith("/comments"):
                posts.append(data["body"]); return {}
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "PATCH":
                return {}
            if method == "DELETE":
                return {}
            if "/reviews" in path:
                return [
                    # bob: earlier, short body, substantive ONLY via inline
                    # comments. With the inline read failing, bob must not
                    # be judged a rubber stamp — the claim is held.
                    {"user": {"login": "bob"}, "body": "Fix the null check.",
                     "submitted_at": "2026-07-01T00:00:00Z"},
                    {"user": {"login": "alice"}, "body": self.SUBSTANTIVE,
                     "submitted_at": "2026-07-02T00:00:00Z"},
                ]
            if "/pulls/" in path and "/comments" in path:
                return inline_api(path)
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": "Bounty #73 claim: review of rustchain-bounties PR #1396",
                        "body": "reviewed the PR\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        mod.api = fake_api
        mod.main()
        return posts

    def test_reviews_403_holds_needs_human_not_crash(self):
        """@Scottcjn simulation #1: a 403 (rate-limit) on the reviews read.
        Before the fix only a 404 was handled, so the ApiError propagated
        out of main() AFTER gate-processed had been added — every later run
        and the backfill skipped the claim with no verdict, while main
        itself labelled the same claim needs-human."""
        mod = _gate()

        def inline_ok(path):
            return []

        posts = self._bob_case(mod, inline_ok)
        inner = mod.api

        def api_403(path, method="GET", data=None, strict=False):
            if "/reviews" in path:
                raise mod.ApiError(f"GET {path} -> HTTP 403")
            return inner(path, method, data, strict)

        mod.api = api_403
        mod.main()
        held = [p for p in posts if "couldn't read reviews" in p]
        self.assertTrue(held, f"403 reviews must hold needs-human, posts={posts}")
        self.assertFalse(any("verified eligible" in p for p in posts), posts)
        # The hold must NOT crash: main() returns, so gate-processed + the
        # needs-human label were written instead of a red traceback.

    def test_inline_comments_404_holds_needs_human(self):
        """@Scottcjn simulation #2: bob's earlier review had only inline
        comments; the inline read 404s. Before the fix the 404 collapsed to
        [] and the gate approved alice as first reviewer on an unreadable
        list. A 404 here means the endpoint is unreadable, so hold."""
        mod = _gate()

        def inline_404(path):
            m = re.search(r"[?&]page=(\d+)", path)
            if m and int(m.group(1)) > 1:
                return []
            raise mod.ApiError(f"GET {path} -> HTTP 404")

        posts = self._bob_case(mod, inline_404)
        held = [p for p in posts if "inline review comments" in p]
        self.assertTrue(held, f"inline 404 must hold needs-human, posts={posts}")
        self.assertFalse(any("verified eligible" in p for p in posts), posts)

    def test_reviews_page_limit_raises_and_holds(self):
        """@Scottcjn simulation #3: the reviews walk hits max_pages with a
        full page. Before the fix it warned and judged the partial list —
        the real first reviewer could hide past the cap. The cap now raises
        ApiError (as #17232 does for the weekly-cap walks) and the claim is
        held for a human."""
        mod = _gate()
        mod.NUM, mod.REPO, mod.TARGET = "42", "Scottcjn/rustchain-bounties", "Scottcjn/Rustchain"
        posts = []
        cap = mod._paginated.__defaults__[0] if mod._paginated.__defaults__ else 10

        def full_pages(path, method="GET", data=None, strict=False):
            if "/reviews" in path:
                m = re.search(r"[?&]page=(\d+)", path)
                page = int(m.group(1)) if m else 1
                if page <= cap:
                    return [{"user": {"login": "mallory"}, "body": "LGTM",
                             "submitted_at": "2026-07-01T00:00:00Z"}] * 100
                return []
            if method == "POST" and path.endswith("/comments"):
                posts.append(data["body"]); return {}
            if method == "POST" and path.endswith("/labels"):
                return {}
            if method == "PATCH":
                return {}
            if method == "DELETE":
                return {}
            if "/pulls/" in path and "/comments" in path:
                return []
            if path.startswith("/search/issues"):
                return {"total_count": 0}
            if path.endswith("/issues/73"):
                return {"state": "open", "number": 73}
            if path.endswith("/issues/42"):
                return {"state": "open", "labels": [],
                        "title": "Bounty #73 claim: review of rustchain-bounties PR #1396",
                        "body": "reviewed the PR\nwallet RTC" + "a" * 40,
                        "user": {"login": "alice"}}
            raise AssertionError(f"unexpected API call: {method} {path}")

        mod.api = full_pages
        mod.main()
        held = [p for p in posts if "couldn't read reviews" in p]
        self.assertTrue(held,
                        f"page-cap raise must hold needs-human, posts={posts}")
        self.assertFalse(any("verified eligible" in p for p in posts), posts)


if __name__ == "__main__":
    unittest.main()
