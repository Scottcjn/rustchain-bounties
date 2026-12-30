#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Tests for scripts/docstring_gate.py.

The check that carries the weight is `count_added_docstrings`: without it, a
claim saying "I added 40 docstrings" would pay out for 40 added lines of
anything at all. These pin that it counts docstrings and nothing else.
"""
import importlib.util
import os
import unittest
from pathlib import Path

os.environ.setdefault("GITHUB_TOKEN", "dummy")
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "docstring_gate.py"
spec = importlib.util.spec_from_file_location("docstring_gate_under_test", SCRIPT)
dg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dg)


def diff(*added_lines, path="a/x.py"):
    head = f"diff --git {path} b/{path.split('a/')[-1]}\n--- {path}\n+++ b/{path.split('a/')[-1]}\n@@ -1 +1 @@\n"
    return head + "\n".join(added_lines)


class CountingTests(unittest.TestCase):
    def test_counts_one_line_docstrings(self):
        d = diff('+    """Return the name."""', '+    """Do a thing."""')
        self.assertEqual(dg.count_added_docstrings(d)[0], 2)

    def test_multiline_docstring_counts_once(self):
        d = diff('+    """Summary line.', '+', '+    More detail here.', '+    """')
        doc, total, _ = dg.count_added_docstrings(d)
        self.assertEqual(doc, 1, "a multi-line docstring is one unit, not four")
        self.assertEqual(total, 4)

    def test_plain_code_is_not_a_docstring(self):
        d = diff('+x = 1', '+def f():', '+    return 2')
        self.assertEqual(dg.count_added_docstrings(d)[0], 0)

    def test_comments_are_not_docstrings(self):
        d = diff('+# this is a comment', '+    # another one')
        self.assertEqual(dg.count_added_docstrings(d)[0], 0)

    def test_string_assignment_is_not_a_docstring(self):
        """The abuse case: padding a diff with triple-quoted values."""
        d = diff('+SQL = """SELECT 1"""', '+    """A real docstring."""')
        # SQL = """...""" does not OPEN at line start, so only the real one counts.
        self.assertEqual(dg.count_added_docstrings(d)[0], 1)

    def test_single_quote_docstrings(self):
        d = diff("+    '''Alt quoting style.'''")
        self.assertEqual(dg.count_added_docstrings(d)[0], 1)

    def test_removed_lines_do_not_count(self):
        d = diff('+    """Kept."""', '-    """Deleted."""')
        self.assertEqual(dg.count_added_docstrings(d)[0], 1)

    def test_files_are_collected(self):
        d = diff('+    """Doc."""', path="a/generation/provider.py")
        self.assertIn("generation/provider.py", dg.count_added_docstrings(d)[2])

    def test_raw_and_unicode_prefixes(self):
        d = diff('+    r"""Raw docstring."""', '+    u"""Unicode docstring."""')
        self.assertEqual(dg.count_added_docstrings(d)[0], 2)

    def test_fstring_prefixed_strings_are_not_docstrings(self):
        """f- and rf-prefixed strings are valid Python but not docstrings."""
        d = diff('+    f"""F-string expression."""', '+    rf"""Raw f-string expression."""')
        self.assertEqual(dg.count_added_docstrings(d)[0], 0)


class ClaimParsingTests(unittest.TestCase):
    def test_recognises_docstring_claims(self):
        self.assertTrue(dg.is_docstring_claim("Claim: docs batch 49 - provider.py docstrings", ""))
        self.assertTrue(dg.is_docstring_claim("Bounty claim: BoTTube docstring PR #1683", ""))

    def test_ignores_review_claims(self):
        self.assertFalse(dg.is_docstring_claim("[Bounty Claim] PR Review - RustChain PR #5395", ""))

    def test_pr_url_extraction(self):
        m = dg.PR_RE.search("PR: https://github.com/Scottcjn/bottube/pull/1696")
        self.assertEqual((m.group(1), m.group(2)), ("Scottcjn/bottube", "1696"))

    def test_count_extraction(self):
        for text, want in [
            ("Functions documented: 7 (get_name, ...)", "7"),
            ("Added docstrings to 5 undocumented methods", "5"),
        ]:
            m = dg.COUNT_RE.search(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m.group(1), want)


class WeeklyCeilingTests(unittest.TestCase):
    """The per-claim ceiling bounds nothing: batches are ~5 RTC each, so the
    50th one passes just as easily as the 1st. The weekly ceiling is the one
    that actually bounds an unbounded bounty type."""

    def setUp(self):
        self._gh = dg.gh

    def tearDown(self):
        dg.gh = self._gh

    def _with_prior(self, amounts):
        """Fake N prior verified claims carrying these payout markers."""
        items = [{"number": 900 + i, "body": ""} for i in range(len(amounts))]

        def fake(args, default=None, strict=False):
            joined = " ".join(args)
            if "search/issues" in joined:
                return {"items": items}
            if "/comments" in joined:
                idx = int(joined.split("/issues/")[1].split("/")[0]) - 900
                return [{"user": {"login": "github-actions[bot]"},
                         "body": f"<!-- rtc-payout-amount: {amounts[idx]} -->"}]
            return default
        dg.gh = fake

    def test_sums_prior_week(self):
        self._with_prior([5.0, 7.5, 6.0])
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 18.5)

    def test_no_prior_claims_is_zero(self):
        self._with_prior([])
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 0.0)

    def test_ceiling_is_higher_than_typical_top_earner(self):
        """Measured 2026-08-10: top contributors earn 20-50 RTC/week across ALL
        bounty types. A docstring-only ceiling below that would be punitive."""
        self.assertGreaterEqual(dg.MAX_RTC_PER_WEEK, 40)

    def test_per_claim_ceiling_alone_would_not_bound_volume(self):
        """Documents why the weekly cap exists: a typical batch is far under
        the per-claim ceiling, so volume is unbounded without it."""
        typical_batch_rtc = 10 * dg.RATE     # 10 functions
        self.assertLess(typical_batch_rtc, dg.MAX_RTC)


class UntrustedMarkerTests(unittest.TestCase):
    """Bounty #16471, reported by @fsalmon1991 (2026-09-22).

    `docstring_rtc_this_week()` summed the FIRST `rtc-payout-amount` marker on
    each prior claim with no author check. Issue comments are public input, so
    anyone could front-run the gate's marker: a large value made an honest
    contributor look over the weekly cap (held work), and a `0` undercounted
    prior earnings so the cap failed OPEN. Only markers from the identities the
    gate/payout actually post as may count; everything else is ignored.
    """

    BOT = "github-actions[bot]"

    def setUp(self):
        self._gh = dg.gh

    def tearDown(self):
        dg.gh = self._gh

    def _one_claim(self, comments):
        def fake(args, default=None, strict=False):
            joined = " ".join(args)
            if "search/issues" in joined:
                return {"items": [{"number": 901, "body": ""}]}
            if "/comments" in joined:
                return comments
            return default
        dg.gh = fake

    @staticmethod
    def _c(login, amount):
        return {"user": {"login": login}, "body": f"<!-- rtc-payout-amount: {amount} -->"}

    def test_spoofed_marker_alone_does_not_count(self):
        # Only an untrusted marker in the thread: the claim's earnings are
        # UNKNOWN (no trusted marker), so this is a hold, not a 0 (#17054).
        self._one_claim([self._c("random-user", 40)])
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("victim")

    def test_genuine_bot_marker_counts(self):
        self._one_claim([self._c(self.BOT, 5)])
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 5.0)

    def test_inflating_marker_before_gate_marker_is_ignored(self):
        """Front-run with 40: must not push an honest contributor over the cap."""
        self._one_claim([self._c("attacker", 40), self._c(self.BOT, 5)])
        self.assertEqual(dg.docstring_rtc_this_week("victim"), 5.0)

    def test_zero_marker_before_gate_marker_is_ignored(self):
        """Front-run with 0: must not undercount prior earnings (cap fail-open)."""
        self._one_claim([self._c("collaborator", 0), self._c(self.BOT, 5)])
        self.assertEqual(dg.docstring_rtc_this_week("farmer"), 5.0)

    def test_marker_after_gate_marker_is_ignored(self):
        self._one_claim([self._c(self.BOT, 5), self._c("attacker", 0)])
        self.assertEqual(dg.docstring_rtc_this_week("farmer"), 5.0)

    def test_lookalike_and_missing_author_are_untrusted(self):
        self._one_claim([self._c("github-actions-bot", 9), self._c("scottcjn-fan", 9),
                        {"body": "<!-- rtc-payout-amount: 9 -->"},
                        {"user": None, "body": "<!-- rtc-payout-amount: 9 -->"}])
        # No trusted marker anywhere in the thread -> unknown earnings, hold.
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("someone")

    def test_verified_claim_without_trusted_marker_is_held_not_zeroed(self):
        """#17054: a verified prior claim whose thread carries no trusted
        marker has UNKNOWN earnings (the marker may be past the reachable
        pages, or the claim may have no marker yet). Adding 0 for it is the
        same fail-open shape the single-page lookups had; the gate must hold
        (GhError -> needs-human) instead of pricing it at zero."""
        self._one_claim([self._c("random-user", 40)])
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("victim")
        # ... and a claim WITH a trusted marker still counts, same thread shape.
        self._one_claim([self._c(self.BOT, 5)])
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 5.0)

    def test_maintainer_marker_counts_and_graphql_shape_is_read(self):
        self._one_claim([{"author": {"login": "Scottcjn"},
                          "body": "<!-- rtc-payout-amount: 3 -->"}])
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 3.0)

    def test_unparseable_trusted_marker_is_skipped_not_a_crash(self):
        """`[\\d.]+` matches `...` and `1.2.3`; those used to reach float() and
        raise ValueError, which main() does not catch, killing the gate run."""
        for bad in ("...", "1.2.3", "."):
            self._one_claim([self._c(self.BOT, 5), self._c(self.BOT, bad)])
            self.assertEqual(dg.docstring_rtc_this_week("someone"), 5.0, bad)
            # Only an unparseable trusted marker in the thread: no usable
            # figure -> unknown earnings, hold (not 0, #17054).
            self._one_claim([self._c(self.BOT, bad)])
            with self.assertRaises(dg.GhError, msg=bad):
                dg.docstring_rtc_this_week("someone")

    def test_author_key_wins_over_user_key_like_the_payout_runner(self):
        c = {"author": {"login": "attacker"}, "user": {"login": self.BOT},
             "body": "<!-- rtc-payout-amount: 9 -->"}
        self._one_claim([c])
        # author wins over user: the trusted login is "attacker" (untrusted),
        # so the claim's earnings are unknown -> hold (not 0, #17054).
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("someone")

    def test_last_trusted_marker_wins_like_the_payout_runner(self):
        """bounty_payout.py pays the LAST trusted marker; the cap must count the
        same figure the payout will actually move, not a different one."""
        self._one_claim([self._c(self.BOT, 5), self._c("Scottcjn", 2.5)])
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 2.5)


class PaginationTests(unittest.TestCase):
    """Bounty #17054 (maintainer-filed): the weekly-cap lookups each read
    exactly one page (per_page=100). A marker pushed off page 1 by 100+ newer
    comments on the claim, or more than 100 verified claims inside the 7-day
    window, silently contributed 0 to prior earnings and the cap failed open.
    Both lookups now follow pagination and fail closed when the walk cannot
    reach every record.
    """

    def setUp(self):
        self._gh = dg.gh

    def tearDown(self):
        dg.gh = self._gh

    BOT = "github-actions[bot]"

    @staticmethod
    def _c(login, amount):
        return {"user": {"login": login}, "body": f"<!-- rtc-payout-amount: {amount} -->"}

    def _paginate_fake(self, pages_map, total_count=None, incomplete=False):
        """gh fake: search returns pages_map[("search", page)], comments
        return pages_map[("comments", number, page)]. Records every `gh`
        argument list so tests can assert the shape of the calls too.
        A page key missing from the map returns `[]` (a normal short page),
        so an over-long walk ends instead of KeyError-ing; cap-path tests
        pass pages that are actually full."""
        calls = []

        def fake(args, default=None, strict=False):
            calls.append(args)
            joined = " ".join(args)
            page = 1
            for a in args:
                if a.startswith("page="):
                    page = int(a.split("=", 1)[1])
            if "search/issues" in joined:
                items = pages_map.get(("search", page), [])
                return {
                    "items": items,
                    "total_count": total_count if total_count is not None
                    else sum(len(v) for k, v in pages_map.items() if k[0] == "search"),
                    "incomplete_results": incomplete,
                }
            if "/comments" in joined:
                number = int(joined.split("/issues/")[1].split("/")[0])
                return pages_map.get(("comments", number, page), [])
            return default
        dg.gh = fake
        return calls

    def test_marker_on_comment_page_two_is_counted(self):
        """The #17054 probe: 150 newer comments push the gate marker off
        page 1. The old code read only page 1 and saw no marker."""
        filler = [self._c("chatty-user", 0) for _ in range(150)]
        self._paginate_fake({
            ("search", 1): [{"number": 901, "body": ""}],
            ("comments", 901, 1): filler,
            ("comments", 901, 2): [self._c(self.BOT, 5.0)],
        })
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 5.0)

    def test_paginated_lookups_read_via_get(self):
        """The review's fix-check: the paginated reads must carry `-X GET`.

        `gh api` auto-switches to POST when parameters are present, so the
        missing flag made every comment read a POST creating a comment (no
        body -> 422 -> GhError -> every claim held needs-human; the gate
        stopped deciding anything). The old tests mocked gh() and never
        checked its arguments, which is how the bug got through.
        """
        calls = self._paginate_fake({
            ("search", 1): [{"number": 901, "body": ""}],
            ("comments", 901, 1): [self._c(self.BOT, 1.0)],
        })
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 1.0)
        api_calls = [a for a in calls if a[:2] == ["api", "-X"] or a[0] == "api"]
        self.assertTrue(api_calls, "expected gh api calls were recorded")
        for a in api_calls:
            self.assertEqual(a[1:3], ["-X", "GET"],
                             f"gh api call missing -X GET (POST would create a comment): {a}")

    def test_comments_tail_probe_fails_closed_when_still_full(self):
        """A full page past the cap is an unknown tail: GhError, not the
        truncated list the docstring claims fails closed. The tail probe
        (page COMMENTS_MAX_PAGES+1) itself returns a full page."""
        full = [self._c("x", 0)] * 100
        self._paginate_fake({
            ("search", 1): [{"number": 901, "body": ""}],
            ("comments", 901, 1): full,
            ("comments", 901, 2): full,
        })
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("someone")

    def test_search_incomplete_through_cap_fails_closed(self):
        """incomplete_results=True keeps the walk going: a short-but-
        incomplete page is NOT the end (the walk continues to page 2), and
        an incomplete result at the SEARCH_ISSUES_MAX_PAGES cap is unknown
        earnings -> GhError, not a truncated sum."""
        self._paginate_fake(
            {("search", 1): [self._c("x", 0) for _ in range(100)],
             ("search", 2): []},
            total_count=200,
            incomplete=True,
        )
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("someone")

    def test_verified_claim_beyond_first_search_page_is_counted(self):
        """More than 100 verified claims in the window: the 101st used to be
        invisible to the sum."""
        first = [{"number": 800 + i, "body": ""} for i in range(100)]
        second = [{"number": 950, "body": ""}]
        pages = {("search", 1): first, ("search", 2): second}
        for it in first + second:
            pages[("comments", it["number"], 1)] = [self._c(self.BOT, 1.0)]
        self._paginate_fake(pages)
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 101.0)

    def test_search_shortfall_fails_closed(self):
        """total_count promises more than the pages deliver: GhError, not a
        silently low sum."""
        self._paginate_fake({
            ("search", 1): [{"number": 901, "body": ""}],
            ("search", 2): [],
        }, total_count=250)
        with self.assertRaises(dg.GhError):
            dg.docstring_rtc_this_week("someone")

    def test_comments_pagination_stops_at_short_page(self):
        """A thread that ends on a partial page must not be walked forever."""
        calls = []

        def fake(args, default=None, strict=False):
            joined = " ".join(args)
            page = 1
            for a in args:
                if a.startswith("page="):
                    page = int(a.split("=", 1)[1])
            if "search/issues" in joined:
                return {"items": [{"number": 901, "body": ""}],
                        "total_count": 1, "incomplete_results": False}
            if "/comments" in joined:
                calls.append(page)
                if page == 1:
                    return [self._c(self.BOT, 2.0)] + [self._c("x", 0)] * 99
                return [self._c(self.BOT, 3.0)]
            return default
        dg.gh = fake
        self.assertEqual(dg.docstring_rtc_this_week("someone"), 3.0)
        self.assertEqual(calls, [1, 2])


if __name__ == "__main__":
    unittest.main()
