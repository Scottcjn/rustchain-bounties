#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Regression tests for #16471 fail-closed pipeline fixes:

1. payment_markers.py: 4-backtick fences and CRLF / bare-CR quoted or fenced markers.
2. auto-pay.py: review filtering (state + author_association), raw-page pagination
   before filtering, and chronological sorting of comments + reviews.
3. bounty_payout.py: quarantine relabeling fails closed (raises) if `gh issue edit` fails.
4. docstring_gate.py: `weekly-cap-reached` clears and approves once rolling earnings drop,
   and `needs-human` is NOT permanently skipped as already adjudicated.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import payment_markers as pm  # noqa: E402


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ 1. payment_markers


def test_four_backtick_fence_wrapping_three_backtick_marker_is_not_payment():
    body = (
        "Example markdown:\n"
        "````markdown\n"
        "```\n"
        "<!-- RTC-AutoPay-Confirmed kind=directive pending_id=1 -->\n"
        "```\n"
        "````\n"
    )
    assert pm.body_records_payment(body) is False


def test_crlf_and_bare_cr_quoted_and_fenced_markers_are_not_payment():
    crlf_quoted = "Reply:\r\n> <!-- RTC-AutoPay-Confirmed kind=directive pending_id=1 -->\r\n"
    bare_cr_quoted = "Reply:\r> <!-- RTC-AutoPay-Confirmed kind=directive pending_id=1 -->\r"
    crlf_fenced = "```\r\n<!-- RTC-AutoPay-Confirmed kind=directive pending_id=1 -->\r\n```"
    bare_cr_fenced = "```\r<!-- RTC-AutoPay-Confirmed kind=directive pending_id=1 -->\r```"
    bare_cr_payout_quote = "> 💸 **RTC-AutoPay-Confirmed** — payout **queued**\r"

    for sample in (
        crlf_quoted,
        bare_cr_quoted,
        crlf_fenced,
        bare_cr_fenced,
        bare_cr_payout_quote,
    ):
        assert pm.body_records_payment(sample) is False, repr(sample)

    # Live unquoted markers with CRLF or bare CR still count.
    assert pm.body_records_payment("Paid\r\n<!-- RTC-AutoPay-Confirmed kind=directive pending_id=2 -->\r\n") is True
    assert pm.body_records_payment("Paid\r<!-- RTC-AutoPay-Confirmed kind=directive pending_id=2 -->\r") is True


# ------------------------------------------------------------------ 2. auto-pay fetch_pr_comments


def test_fetch_pr_comments_filters_untrusted_and_dismissed_reviews():
    ap = _load_module("auto_pay_review_filter_test", "auto-pay.py")

    issue_comments = [
        {"id": 1, "user": {"login": "alice"}, "body": "thanks", "created_at": "2026-12-01T10:00:00Z"},
    ]
    pr_reviews = [
        # Accepted: APPROVED by OWNER
        {"id": 2, "state": "APPROVED", "author_association": "OWNER",
         "user": {"login": "Scottcjn"}, "body": "Payment: 10 RTC", "submitted_at": "2026-12-01T11:00:00Z"},
        # Accepted: COMMENTED by COLLABORATOR
        {"id": 3, "state": "COMMENTED", "author_association": "COLLABORATOR",
         "user": {"login": "collab"}, "body": "looks good", "submitted_at": "2026-12-01T11:05:00Z"},
        # Rejected: DISMISSED review from OWNER
        {"id": 4, "state": "DISMISSED", "author_association": "OWNER",
         "user": {"login": "Scottcjn"}, "body": "Payment: 999 RTC", "submitted_at": "2026-12-01T11:10:00Z"},
        # Rejected: PENDING review from OWNER
        {"id": 5, "state": "PENDING", "author_association": "OWNER",
         "user": {"login": "Scottcjn"}, "body": "Payment: 888 RTC", "submitted_at": "2026-12-01T11:15:00Z"},
        # Rejected: APPROVED by non-maintainer (NONE / CONTRIBUTOR)
        {"id": 6, "state": "APPROVED", "author_association": "NONE",
         "user": {"login": "mallory"}, "body": "Payment: 777 RTC", "submitted_at": "2026-12-01T11:20:00Z"},
        {"id": 7, "state": "COMMENTED", "author_association": "CONTRIBUTOR",
         "user": {"login": "bob"}, "body": "Payment: 666 RTC", "submitted_at": "2026-12-01T11:25:00Z"},
    ]

    def fake_get(url, headers=None, params=None):
        resp = mock.Mock()
        resp.raise_for_status = mock.Mock()
        if "/issues/" in url:
            resp.json.return_value = issue_comments if params["page"] == 1 else []
        else:
            resp.json.return_value = pr_reviews if params["page"] == 1 else []
        return resp

    with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}), \
         mock.patch.object(ap.requests, "get", side_effect=fake_get):
        result = ap.fetch_pr_comments("Scottcjn/rustchain-bounties", "42")

    assert [c["id"] for c in result] == [1, 2, 3]


def test_fetch_pr_comments_paginates_on_raw_review_page_length():
    """A full page of 100 reviews with filtered items must still fetch page 2."""
    ap = _load_module("auto_pay_pagination_test", "auto-pay.py")

    page1_reviews = [
        {"id": idx, "state": "DISMISSED", "author_association": "NONE",
         "user": {"login": "spam"}, "body": "", "submitted_at": f"2026-12-01T00:{idx:02d}:00Z"}
        for idx in range(99)
    ] + [
        {"id": 99, "state": "APPROVED", "author_association": "OWNER",
         "user": {"login": "Scottcjn"}, "body": "Payment: 5 RTC", "submitted_at": "2026-12-01T02:00:00Z"},
    ]
    page2_reviews = [
        {"id": 100, "state": "APPROVED", "author_association": "OWNER",
         "user": {"login": "Scottcjn"}, "body": "Payment: 12 RTC", "submitted_at": "2026-12-01T03:00:00Z"},
    ]
    review_pages_fetched = []

    def fake_get(url, headers=None, params=None):
        resp = mock.Mock()
        resp.raise_for_status = mock.Mock()
        if "/issues/" in url:
            resp.json.return_value = []
        else:
            page = params["page"]
            review_pages_fetched.append(page)
            resp.json.return_value = page1_reviews if page == 1 else (page2_reviews if page == 2 else [])
        return resp

    with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}), \
         mock.patch.object(ap.requests, "get", side_effect=fake_get):
        result = ap.fetch_pr_comments("Scottcjn/rustchain-bounties", "42")

    assert review_pages_fetched == [1, 2]
    assert [c["id"] for c in result] == [99, 100]


def test_fetch_pr_comments_sorts_comments_and_reviews_chronologically():
    """A newer issue comment correction must come AFTER an older PR review."""
    ap = _load_module("auto_pay_sort_test", "auto-pay.py")

    issue_comments = [
        {"id": 10, "user": {"login": "Scottcjn"}, "body": "Payment: 20 RTC",
         "created_at": "2026-12-02T12:00:00Z"},
    ]
    pr_reviews = [
        {"id": 5, "state": "APPROVED", "author_association": "OWNER",
         "user": {"login": "Scottcjn"}, "body": "Payment: 5 RTC",
         "submitted_at": "2026-12-01T12:00:00Z"},
    ]

    def fake_get(url, headers=None, params=None):
        resp = mock.Mock()
        resp.raise_for_status = mock.Mock()
        if "/issues/" in url:
            resp.json.return_value = issue_comments if params["page"] == 1 else []
        else:
            resp.json.return_value = pr_reviews if params["page"] == 1 else []
        return resp

    with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}), \
         mock.patch.object(ap.requests, "get", side_effect=fake_get):
        result = ap.fetch_pr_comments("Scottcjn/rustchain-bounties", "42")

    assert [c["id"] for c in result] == [5, 10]
    directives = [ap.find_payment_directive(c["body"]) for c in result]
    assert directives == [5.0, 20.0]
    assert directives[-1] == 20.0


# ------------------------------------------------------------------ 3. bounty_payout quarantine failure


def test_bounty_payout_quarantine_relabel_failure_fails_closed():
    """If quarantining an unpayable docstring claim fails, bounty_payout must raise (not exit 0)."""
    wallet = "RTC" + "b" * 40
    issue = {
        "number": 555,
        "title": "Docstring batch 10",
        "author": "alice",
        "labels": ["bounty-eligible", "docstring-verified"],
        "body": f"PR: https://github.com/Scottcjn/bottube/pull/99\nWallet: {wallet}",
        "comments": [
            {"author": {"login": "github-actions"},
             "body": "✅ verified\n<!-- rtc-payout-amount: 1.0 -->"},
        ],
    }

    def fake_run(args, *a, **kw):
        if args[:3] == ["gh", "issue", "list"]:
            out = json.dumps([{"number": issue["number"], "title": issue["title"],
                               "labels": [{"name": n} for n in issue["labels"]]}]
                             if "--label" in args else [])
            return mock.Mock(stdout=out, stderr="", returncode=0)
        if args[:3] == ["gh", "issue", "view"]:
            out = json.dumps({"body": issue["body"], "comments": issue["comments"],
                              "author": {"login": issue["author"]}})
            return mock.Mock(stdout=out, stderr="", returncode=0)
        if args[:3] == ["gh", "pr", "view"]:
            # Someone else's PR -> triggers _docstring_claim_problem -> quarantine relabel
            out = json.dumps({"state": "MERGED", "author": {"login": "other_user"}})
            return mock.Mock(stdout=out, stderr="", returncode=0)
        if args[:3] == ["gh", "issue", "edit"]:
            if kw.get("check"):
                raise subprocess.CalledProcessError(1, args, output="", stderr="HTTP 500")
            return mock.Mock(stdout="", stderr="HTTP 500", returncode=1)
        return mock.Mock(stdout="", stderr="", returncode=0)

    env = {
        "GITHUB_TOKEN": "t",
        "RTC_ADMIN_KEY": "k",
        "RTC_VPS_HOST": "node.test",
        "GH_REPO": "Scottcjn/rustchain-bounties",
    }
    with mock.patch.dict(os.environ, env), \
         mock.patch("subprocess.run", fake_run), \
         mock.patch("time.sleep"):
        os.environ.pop("RUSTCHAIN_TLS_PIN_SHA256", None)
        os.environ.pop("RUSTCHAIN_PAYOUT_INSECURE", None)
        spec = importlib.util.spec_from_file_location(
            "bounty_payout_quarantine_fail_test", ROOT / "scripts" / "bounty_payout.py"
        )
        m = importlib.util.module_from_spec(spec)
        with pytest.raises((subprocess.CalledProcessError, RuntimeError, Exception)) as exc_info:
            spec.loader.exec_module(m)
        assert exc_info.value is not None


# ------------------------------------------------------------------ 4. docstring_gate weekly-cap & needs-human


def test_docstring_gate_weekly_cap_claim_clears_and_approves():
    """A claim labeled `weekly-cap-reached` retries, removes the label when under cap, and approves."""
    dg = _load_module("docstring_gate_cap_clear_test", "docstring_gate.py")
    dg.NUM = "777"
    dg.REPO = "Scottcjn/rustchain-bounties"

    removed_labels = []
    added_labels = []
    comments = []

    def fake_gh(args, default=None):
        if args[:2] == ["issue", "view"]:
            return {
                "title": "Docstring claim",
                "body": "PR: https://github.com/Scottcjn/bottube/pull/12",
                "labels": [{"name": "weekly-cap-reached"}],
                "author": {"login": "alice"},
                "state": "OPEN",
            }
        if args[:2] == ["pr", "view"]:
            return {
                "state": "MERGED",
                "author": {"login": "alice"},
                "mergedAt": "2026-12-01T00:00:00Z",
            }
        if args[:2] == ["issue", "comment"]:
            comments.append(args[args.index("--body") + 1])
            return None
        return default

    diff_text = (
        "diff --git a/foo.py b/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,1 +1,4 @@\n"
        "+def f():\n"
        '+    """Added docstring."""\n'
        "+    return 1\n"
    )

    with mock.patch.object(dg, "gh", side_effect=fake_gh), \
         mock.patch.object(dg, "gh_raw", return_value=diff_text), \
         mock.patch.object(dg, "docstring_rtc_this_week", return_value=0.0), \
         mock.patch.object(dg, "remove_label", side_effect=lambda lbl: removed_labels.append(lbl)), \
         mock.patch.object(dg, "add_labels", side_effect=lambda *lbls: (added_labels.extend(lbls), True)[1]):
        rc = dg.main()

    assert rc == 0
    assert "weekly-cap-reached" in removed_labels
    assert "bounty-eligible" in added_labels
    assert "docstring-verified" in added_labels
    assert any("Docstring gate: verified" in c for c in comments)


def test_docstring_gate_needs_human_is_not_permanently_skipped():
    """A claim labeled `needs-human` (e.g. after transient lookup failure) is retried on re-run."""
    dg = _load_module("docstring_gate_needs_human_retry_test", "docstring_gate.py")
    dg.NUM = "778"
    dg.REPO = "Scottcjn/rustchain-bounties"

    added_labels = []
    comments = []

    def fake_gh(args, default=None):
        if args[:2] == ["issue", "view"]:
            return {
                "title": "Docstring claim",
                "body": "PR: https://github.com/Scottcjn/bottube/pull/15",
                "labels": [{"name": "needs-human"}],
                "author": {"login": "alice"},
                "state": "OPEN",
            }
        if args[:2] == ["pr", "view"]:
            return {
                "state": "MERGED",
                "author": {"login": "alice"},
                "mergedAt": "2026-12-01T00:00:00Z",
            }
        if args[:2] == ["issue", "comment"]:
            comments.append(args[args.index("--body") + 1])
            return None
        return default

    diff_text = (
        "diff --git a/bar.py b/bar.py\n"
        "+++ b/bar.py\n"
        "@@ -1,1 +1,4 @@\n"
        "+def g():\n"
        '+    """Added docstring."""\n'
        "+    return 2\n"
    )

    with mock.patch.object(dg, "gh", side_effect=fake_gh), \
         mock.patch.object(dg, "gh_raw", return_value=diff_text), \
         mock.patch.object(dg, "docstring_rtc_this_week", return_value=0.0), \
         mock.patch.object(dg, "remove_label"), \
         mock.patch.object(dg, "add_labels", side_effect=lambda *lbls: (added_labels.extend(lbls), True)[1]):
        rc = dg.main()

    assert rc == 0
    assert "bounty-eligible" in added_labels
    assert "docstring-verified" in added_labels
    assert any("Docstring gate: verified" in c for c in comments)
