#!/usr/bin/env python3
"""Regression tests for #16471: pr_review_gate must ignore DISMISSED reviews.

GitHub's list-reviews endpoint keeps dismissed reviews in the list with
state == "DISMISSED" and their original submitted_at/body. The gate built
its reviewer list from submitted_at alone, so a dismissed review still
established "first substantive reviewer" position: it closed the first
live reviewer's valid claim and approved the dismissed reviewer for 3 RTC.

Place at tests/test_pr_review_gate_dismissed_review.py in the repo.
Standard library + pytest only; the GitHub API is replaced in-memory.
"""
import importlib.util
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATE_PATH = os.path.join(REPO_ROOT, "scripts", "pr_review_gate.py")

os.environ.setdefault("ISSUE_NUMBER", "777")
os.environ.setdefault("BOUNTY_ISSUE", "")
os.environ.setdefault("GH_REPO", "Scottcjn/rustchain-bounties")
os.environ.setdefault("TARGET_REPO", "Scottcjn/Rustchain")

_spec = importlib.util.spec_from_file_location("pr_review_gate", GATE_PATH)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

SUBSTANTIVE = ("Bug: the retry loop in `scripts/payout.py` line 42 dereferences "
               "a null response on timeout; guard it before reading the body. "
               "This is a concrete line-level finding, not a bare approval.")


def _run(claimant, reviews):
    calls = []

    def fake_api(path, method="GET", data=None, strict=False):
        calls.append((method, path, data))
        if method == "GET" and path == "/repos/Scottcjn/rustchain-bounties/issues/777":
            return {"state": "open", "labels": [],
                    "title": "Code review claim PR #42",
                    "body": "I reviewed PR #42. Wallet: RTC" + "a" * 40,
                    "user": {"login": claimant}}
        if method == "GET" and path == "/repos/Scottcjn/Rustchain/pulls/42/reviews":
            return [dict(r) for r in reviews]
        if method == "GET" and path.startswith("/repos/Scottcjn/Rustchain/pulls/42/comments"):
            return []
        if method == "GET" and path.startswith("/search/issues"):
            return {"total_count": 0, "incomplete_results": False}
        return {}

    gate.api = fake_api
    gate.main()
    labels = [d["labels"][0] for (m, p, d) in calls
              if m == "POST" and p.endswith("/labels") and d]
    closed = any(m == "PATCH" and d and d.get("state") == "closed"
                 for (m, p, d) in calls)
    return labels, closed


def _review(login, state, when):
    return {"user": {"login": login}, "state": state,
            "submitted_at": when, "body": SUBSTANTIVE}


def test_dismissed_first_review_does_not_block_live_reviewer():
    reviews = [_review("alice", "DISMISSED", "2026-12-01T10:00:00Z"),
               _review("bob", "COMMENTED", "2026-12-02T10:00:00Z")]
    labels, closed = _run("bob", reviews)
    assert "bounty-eligible" in labels
    assert not closed


def test_dismissed_reviewer_is_not_paid():
    reviews = [_review("alice", "DISMISSED", "2026-12-01T10:00:00Z"),
               _review("bob", "COMMENTED", "2026-12-02T10:00:00Z")]
    labels, closed = _run("alice", reviews)
    assert "bounty-eligible" not in labels
    assert closed


def test_live_first_review_still_wins():
    reviews = [_review("alice", "APPROVED", "2026-12-01T10:00:00Z"),
               _review("bob", "COMMENTED", "2026-12-02T10:00:00Z")]
    labels, closed = _run("bob", reviews)
    assert "bounty-eligible" not in labels
    assert closed
    labels, closed = _run("alice", reviews)
    assert "bounty-eligible" in labels
    assert not closed
