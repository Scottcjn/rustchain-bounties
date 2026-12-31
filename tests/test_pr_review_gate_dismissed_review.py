#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Regression tests for #16471: dismissed-review handling in pr_review_gate.

GitHub's list-reviews endpoint keeps dismissed reviews in the list with
state == "DISMISSED" and their original submitted_at/body. Because repos
auto-dismiss approvals when new commits are pushed, a dismissed review is
not always a rejection:
  - If a dismissed substantive review would change who was first, hold the
    claim as `needs-human` instead of paying or closing it.
  - If a dismissed review does not change who was first (non-substantive,
    later than the first live substantive review, or superseded by a later
    live substantive review from the same author), adjudicate normally.

Standard library + pytest only; the GitHub API is replaced in-memory and
process environment variables are never mutated at import time.
"""
import importlib.util
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATE_PATH = os.path.join(REPO_ROOT, "scripts", "pr_review_gate.py")

SUBSTANTIVE = (
    "Bug: the retry loop in `scripts/payout.py` line 42 dereferences "
    "a null response on timeout; guard it before reading the body. "
    "This is a concrete line-level finding, not a bare approval."
)


def _load_gate():
    spec = importlib.util.spec_from_file_location("pr_review_gate_dismissed", GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(claimant, reviews):
    gate = _load_gate()
    gate.NUM = "777"
    gate.BOUNTY_ISSUE = ""
    gate.REPO = "Scottcjn/rustchain-bounties"
    gate.TARGET = "Scottcjn/Rustchain"
    calls = []

    def fake_api(path, method="GET", data=None, strict=False):
        calls.append((method, path, data))
        if method == "GET" and path == "/repos/Scottcjn/rustchain-bounties/issues/777":
            return {
                "state": "open",
                "labels": [],
                "title": "Code review claim PR #42",
                "body": "I reviewed PR #42. Wallet: RTC" + "a" * 40,
                "user": {"login": claimant},
            }
        if method == "GET" and path.startswith("/repos/Scottcjn/Rustchain/pulls/42/reviews"):
            return [dict(r) for r in reviews]
        if method == "GET" and path.startswith("/repos/Scottcjn/Rustchain/pulls/42/comments"):
            return []
        if method == "GET" and path.startswith("/search/issues"):
            return {"total_count": 0, "incomplete_results": False}
        return {}

    gate.api = fake_api
    gate.main()
    labels = [
        lbl
        for (m, p, d) in calls
        if m == "POST" and p.endswith("/labels") and d
        for lbl in d.get("labels", [])
    ]
    closed = any(
        m == "PATCH" and d and d.get("state") == "closed"
        for (m, p, d) in calls
    )
    return labels, closed


def _review(login, state, when, body=SUBSTANTIVE):
    return {
        "user": {"login": login},
        "state": state,
        "submitted_at": when,
        "body": body,
    }


def test_dismissed_first_review_sends_live_reviewer_to_needs_human():
    reviews = [
        _review("alice", "DISMISSED", "2026-12-01T10:00:00Z"),
        _review("bob", "COMMENTED", "2026-12-02T10:00:00Z"),
    ]
    labels, closed = _run("bob", reviews)
    assert "needs-human" in labels
    assert "bounty-eligible" not in labels
    assert not closed


def test_dismissed_first_review_sends_dismissed_reviewer_to_needs_human():
    reviews = [
        _review("alice", "DISMISSED", "2026-12-01T10:00:00Z"),
        _review("bob", "COMMENTED", "2026-12-02T10:00:00Z"),
    ]
    labels, closed = _run("alice", reviews)
    assert "needs-human" in labels
    assert "bounty-eligible" not in labels
    assert not closed


def test_sole_dismissed_substantive_review_sends_claim_to_needs_human():
    reviews = [_review("alice", "DISMISSED", "2026-12-01T10:00:00Z")]
    labels, closed = _run("alice", reviews)
    assert "needs-human" in labels
    assert "bounty-eligible" not in labels
    assert not closed


def test_dismissed_rubber_stamp_does_not_block_live_reviewer():
    reviews = [
        _review("alice", "DISMISSED", "2026-12-01T10:00:00Z", body="LGTM"),
        _review("bob", "COMMENTED", "2026-12-02T10:00:00Z"),
    ]
    labels, closed = _run("bob", reviews)
    assert "bounty-eligible" in labels
    assert "needs-human" not in labels
    assert not closed


def test_same_author_re_review_after_dismissal_still_wins():
    reviews = [
        _review("alice", "DISMISSED", "2026-12-01T10:00:00Z"),
        _review("alice", "APPROVED", "2026-12-01T12:00:00Z"),
        _review("bob", "COMMENTED", "2026-12-02T10:00:00Z"),
    ]
    labels, closed = _run("alice", reviews)
    assert "bounty-eligible" in labels
    assert "needs-human" not in labels
    assert not closed


def test_live_first_review_still_wins():
    reviews = [
        _review("alice", "APPROVED", "2026-12-01T10:00:00Z"),
        _review("bob", "COMMENTED", "2026-12-02T10:00:00Z"),
    ]
    labels, closed = _run("bob", reviews)
    assert "bounty-eligible" not in labels
    assert "needs-human" not in labels
    assert closed
    labels, closed = _run("alice", reviews)
    assert "bounty-eligible" in labels
    assert "needs-human" not in labels
    assert not closed
