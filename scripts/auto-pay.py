#!/usr/bin/env python3
"""
RTC Auto-Pay — GitHub Actions script for automatic RTC payment on PR merge.

Scans PR comments for a payment directive from the repo owner, then calls
the RustChain VPS transfer API and posts a confirmation comment.

Payment directive format (in a PR comment by repo owner):
    **Payment: 75 RTC**
    Payment: 75 RTC

Only the owner's own prose counts: a directive inside a `> ` quote, a fenced
code block or an inline code span is ignored, and if one comment carries
several directives the last one wins (see find_payment_directive).

Environment variables (set by the GitHub Action):
    GITHUB_TOKEN    — GitHub token for API access
    PR_NUMBER       — Pull request number
    REPO            — Repository in "owner/repo" format
    PR_AUTHOR       — GitHub username of the PR author
    RTC_VPS_HOST    — RustChain VPS IP (e.g. 50.28.86.131)
    RTC_ADMIN_KEY   — Admin key for /wallet/transfer
    REPO_OWNER      — Repository owner username (e.g. Scottcjn)
"""

import os
import re
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import payment_markers  # noqa: E402  (shared dedup rules; see that module)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GITHUB_API = "https://api.github.com"
VPS_PORT = 8099
FROM_WALLET = "founder_community"

# Payment directive pattern — matches both bold and plain variants:
#   **Payment: 75 RTC**
#   **Payment: 75.5 RTC**
#   Payment: 75 RTC
PAYMENT_RE = re.compile(
    r"\*{0,2}Payment:\s*([\d]+(?:\.[\d]+)?)\s*RTC\*{0,2}",
    re.IGNORECASE,
)

# Duplicate-detection: if this string appears in any comment, payment was
# already processed for this PR.
ALREADY_PAID_MARKER = "RTC-AutoPay-Confirmed"

# Marker for a payout that was ATTEMPTED AND REJECTED. It must not contain
# ALREADY_PAID_MARKER as a substring.
#
# It used to: the failure notice embedded `<!-- RTC-AutoPay-Confirmed:FAILED -->`,
# which the substring dedup below matched on every later run. One failed
# payout therefore poisoned the PR permanently — every re-run printed
# "Payment already processed. Skipping.", exited 0 green, and the only record
# of the money was a comment saying the transfer had been REJECTED. The PR
# could never be auto-paid again and the log asserted that it had been.
#
# (The AUTO_TIER_MARKER overlap further down is deliberate and stays: the
# auto-tier is a real payment and SHOULD dedup as one.)
FAILED_PAYMENT_MARKER = "RTC-AutoPay-Rejected"

# Failure marker emitted before the fix above. Existing PRs still carry it,
# so it is stripped before the dedup check — otherwise this fix would leave
# every already-poisoned PR poisoned.
LEGACY_FAILED_MARKER = f"{ALREADY_PAID_MARKER}:FAILED"


def find_payment_directive(body: str):
    """Amount (float) of the directive in `body`, or None if there is none.

    Only the author's own prose counts: blockquotes, fenced code and inline
    code are stripped first (payment_markers.strip_quoted_and_code), so an
    owner quoting a contributor's "Payment: 500 RTC" or showing the syntax in
    a code block does not pay. If one comment holds several directives the
    LAST one wins -- "Payment: 50 RTC ... correction: Payment: 30 RTC" pays
    30, the same last-wins rule main() applies across comments.
    """
    amount = None
    for m in PAYMENT_RE.finditer(payment_markers.strip_quoted_and_code(body or "")):
        amount = float(m.group(1))
    return amount


def is_already_paid_comment(body: str) -> bool:
    """True if `body` carries a STRUCTURED record of a completed payment.

    Author is not checked here; see records_completed_payment(). The marker
    must be the own-line `<!-- RTC-AutoPay-Confirmed ... -->` form this script
    emits, so the legacy `...:FAILED` notice, a quoted mention in prose, or a
    file path echoed by another bot is not a payment record. The rules live in
    scripts/payment_markers.py, shared with scripts/bounty_payout.py.
    """
    return payment_markers.body_records_payment(body or "")


# Identities whose comment can record a payment (repo owner added at call time).
TRUSTED_MARKER_AUTHORS = payment_markers.TRUSTED_MARKER_AUTHORS


def records_completed_payment(comment: dict, repo_owner: str = "") -> bool:
    """True if `comment` is a TRUSTED, structured record of a completed payment.

    The dedup used to accept the marker from ANY commenter, as a bare
    substring. Anyone can comment on a public PR, so a comment containing
    `RTC-AutoPay-Confirmed` -- planted, quoted while discussing the payout
    scripts, or echoed by a trusted bot (guard-bounty-pr lists changed file
    paths as github-actions[bot]) -- made the run print "Payment already
    processed. Skipping." and exit 0 green, and the contributor was never
    paid. A marker now counts only from a paying identity AND only in the
    exact form a payer emits.
    """
    return payment_markers.comment_records_payment(comment, repo_owner)

# ---------------------------------------------------------------------------
# Conservative auto-tier (folded in from the former sophia-auto-approve.yml,
# PR #11536). When a merged PR has NO human `Payment:` directive, this single
# payer auto-awards a small, conservative amount ONLY for low-risk PRs.
# Everything else is left for a human directive. Crucially this lives in the
# ONE payer (this script, push:main) with a per-PR idempotency key, so there
# is no second workflow and no double-pay race.
# ---------------------------------------------------------------------------

# Auto-tier amount (env-overridable). Default kept at the Low/code-review
# bounty rate (3 RTC), NOT the original PR's flat 10, to avoid over-paying
# vs the explicit bounty system and discourage trivial-PR farming.
AUTO_TIER_RTC = float(os.environ.get("RTC_AUTO_TIER", "3"))

# Size ceiling for auto-approval; larger PRs need a human directive.
AUTO_MAX_CHANGED_LINES = int(os.environ.get("RTC_AUTO_MAX_LINES", "60"))

# Paths that must NEVER be auto-awarded — consensus / money / auth / CI code
# always needs a human in the loop regardless of diff size.
SENSITIVE_PREFIXES = (
    "node/",
    "rips/",
    "scripts/",
    ".github/",
    "BOUNTY_LEDGER.md",
    # Payout-destination registry — a change here reroutes real money and must
    # never ride the auto-tier; it needs a human maintainer directive.
    "docs/CLAIMANTS.md",
)

# Lower-cased copy used for matching. The guard MUST be case-insensitive:
# git tracks `Scripts/`, `Node/`, `.GitHub/`, `BOUNTY_LEDGER.MD` etc. as
# distinct from their lower-case forms, so a case-sensitive `startswith`
# lets a PR touch consensus / money / CI code under a re-cased path and
# still slip into the auto-tier (an auto-award the guard exists to deny).
# Normalising both sides closes that bypass.
SENSITIVE_PREFIXES_LC = tuple(p.lower() for p in SENSITIVE_PREFIXES)


def is_sensitive_path(path: str) -> bool:
    """True if `path` falls under a sensitive prefix, case-insensitively."""
    return path.lower().startswith(SENSITIVE_PREFIXES_LC)

# Marker recorded when the conservative auto-tier pays (distinct from the
# human-directive marker so logs/audits can tell them apart). The dedup
# check treats ANY occurrence of ALREADY_PAID_MARKER as "already paid".
AUTO_TIER_MARKER = "RTC-AutoPay-Confirmed (auto-tier)"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def env(name: str, required: bool = True) -> str:
    val = os.environ.get(name, "")
    if required and not val:
        print(f"::error::Missing required environment variable: {name}")
        sys.exit(1)
    return val


def gh_headers() -> dict:
    return {
        "Authorization": f"token {env('GITHUB_TOKEN')}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def fetch_pr_comments(repo: str, pr_number: str) -> list:
    """Fetch all issue comments and maintainer PR review bodies on a PR,
    sorted chronologically so the latest directive always wins."""
    comments = []
    for endpoint in ("issues", "pulls"):
        sub = "comments" if endpoint == "issues" else "reviews"
        page = 1
        while True:
            url = f"{GITHUB_API}/repos/{repo}/{endpoint}/{pr_number}/{sub}"
            resp = requests.get(url, headers=gh_headers(), params={"per_page": 100, "page": page})
            resp.raise_for_status()
            raw_batch = resp.json()
            if not raw_batch:
                break
            if endpoint == "pulls":
                # Only accept submitted reviews from maintainers, never dismissed or non-collaborator reviews
                batch = [
                    r for r in raw_batch
                    if (r.get("state") or "").upper() in ("APPROVED", "COMMENTED")
                    and (r.get("author_association") or "").upper() in ("OWNER", "MEMBER", "COLLABORATOR")
                ]
            else:
                batch = raw_batch
            comments.extend(batch)
            if len(raw_batch) < 100:
                break
            page += 1
    comments.sort(key=lambda c: c.get("created_at") or c.get("submitted_at") or "")
    return comments


def post_comment(repo: str, pr_number: str, body: str) -> None:
    """Post a comment on a PR."""
    url = f"{GITHUB_API}/repos/{repo}/issues/{pr_number}/comments"
    resp = requests.post(url, headers=gh_headers(), json={"body": body})
    resp.raise_for_status()
    print(f"Posted confirmation comment on PR #{pr_number}")


def transfer_rtc(vps_host: str, admin_key: str, to_wallet: str,
                 amount: float, memo: str, idempotency_key: str,
                 max_attempts: int = 3, retry_delay: float = 5.0) -> dict:
    """Call the RustChain VPS transfer endpoint.

    The idempotency_key is per-PR, so the node de-duplicates any retry or
    concurrent run to a single transfer — the single serialization point
    that makes a double-pay impossible even if the workflow runs twice.

    Retries on transient connection failures / timeouts (e.g. the VPS
    restarting for a few seconds) up to `max_attempts` times before giving
    up. HTTP error responses (4xx/5xx from `raise_for_status()`) are NOT
    retried — those are a real answer from the node, not a dropped
    connection, and get surfaced to the caller immediately. Retrying is
    still fail-safe even on a genuine transient failure: the idempotency
    key means at most one of the attempts can ever actually move funds.
    """
    # SECURITY: the wallet-transfer endpoint carries X-Admin-Key and
    # moves real RTC. Default to HTTPS so the admin key is not sent in the
    # clear. Operators with a plaintext internal endpoint can force HTTP via
    # RUSTCHAIN_PAYOUT_INSECURE=1 (a warning is emitted on every call).
    insecure_payout = os.environ.get("RUSTCHAIN_PAYOUT_INSECURE") == "1"
    scheme = "http" if insecure_payout else "https"
    if insecure_payout:
        print("::warning::RUSTCHAIN_PAYOUT_INSECURE=1 — admin key will be sent in plaintext over HTTP", flush=True)
    url = f"{scheme}://{vps_host}:{VPS_PORT}/wallet/transfer"
    payload = {
        "from_miner": FROM_WALLET,
        "to_miner": to_wallet,
        "amount_rtc": amount,
        "memo": memo,
        "idempotency_key": idempotency_key,
    }
    headers = {
        "Content-Type": "application/json",
        "X-Admin-Key": admin_key,
    }

    last_exc: Exception = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_exc = e
            if attempt < max_attempts:
                print(f"::warning::Attempt {attempt}/{max_attempts} to reach VPS "
                      f"failed ({e.__class__.__name__}) — retrying in {retry_delay:g}s...")
                time.sleep(retry_delay)

    # Exhausted retries on a transient error — re-raise so the caller's
    # existing except clauses handle it the same way as before (fail-safe:
    # no transfer recorded, no confirmation comment posted).
    raise last_exc


def fetch_pr_files(repo: str, pr_number: str) -> list:
    """Fetch the changed-files list for a PR (paginated)."""
    files = []
    page = 1
    while True:
        url = f"{GITHUB_API}/repos/{repo}/pulls/{pr_number}/files"
        resp = requests.get(url, headers=gh_headers(), params={"per_page": 100, "page": page})
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        files.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return files


def is_bot(author: str) -> bool:
    a = (author or "").lower()
    return a.endswith("[bot]") or a in {"dependabot", "github-actions", "renovate"}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    repo = env("REPO")
    pr_number = env("PR_NUMBER")
    pr_author = env("PR_AUTHOR")
    vps_host = env("RTC_VPS_HOST")
    admin_key = env("RTC_ADMIN_KEY")
    repo_owner = env("REPO_OWNER")

    print(f"Processing PR #{pr_number} in {repo} (author: {pr_author})")

    # --- Fetch comments ---------------------------------------------------
    comments = fetch_pr_comments(repo, pr_number)
    print(f"Found {len(comments)} comment(s) on PR #{pr_number}")

    # --- Check for duplicate run ------------------------------------------
    for c in comments:
        if records_completed_payment(c, repo_owner):
            print(f"Payment already processed (found {ALREADY_PAID_MARKER}). Skipping.")
            return
        if payment_markers.MARKER in (c.get("body") or ""):
            who = (c.get("user") or {}).get("login", "?")
            print(f"::warning::ignoring {ALREADY_PAID_MARKER} mention by {who} "
                  f"(comment {c.get('id')}): not a trusted, structured payment record")

    # --- Find payment directive from repo owner ---------------------------
    payment_amount = None
    payment_comment_id = None

    for c in comments:
        author = (c.get("user") or {}).get("login", "")
        body = c.get("body") or ""

        # Only accept directives from the repo owner
        if author.lower() != repo_owner.lower():
            continue

        amount = find_payment_directive(body)
        if amount is not None:
            payment_amount = amount
            payment_comment_id = c.get("id")
            print(f"Found payment directive: {payment_amount} RTC "
                  f"(comment {payment_comment_id} by {author})")
            # Use the LAST matching directive from the owner in case of updates
            # (don't break — keep scanning)

    # Pay kind drives the confirmation wording and the marker.
    pay_kind = "directive"

    if payment_amount is not None:
        # --- Human directive path -----------------------------------------
        if payment_amount <= 0:
            print(f"::warning::Payment amount is {payment_amount} RTC — skipping.")
            return
        if payment_amount > 10000:
            print(f"::error::Payment amount {payment_amount} RTC exceeds safety limit "
                  "of 10,000 RTC. Process manually.")
            sys.exit(1)
    else:
        # --- Conservative auto-tier path (no human directive) -------------
        # Folded in from the former sophia-auto-approve workflow so there is
        # exactly ONE payer. Auto-award only the low-risk tier; leave anything
        # larger/sensitive for a human `Payment:` directive.
        pay_kind = "auto-tier"

        if is_bot(pr_author):
            print(f"No directive; author {pr_author} is a bot — no auto-award.")
            return

        # The repo owner is the payer, not a bounty recipient. Auto-awarding the
        # owner for merging their own PRs drains the founder wallet on every
        # self-merge (observed 2026-07-09: six 5 RTC self-pays in one evening
        # of routine merges). A human `Payment:` directive is still the way to
        # pay a genuine owner contribution deliberately.
        house_accounts = {
            repo_owner.lower(),
            "scottcjn",
            "sophiaeagent-beep",
            "automatedjanitor2015",
            "automatedjanitor",
        }
        if pr_author.lower() in house_accounts:
            print(f"No directive; author {pr_author} is a house/owner account — no self-award.")
            return

        files = fetch_pr_files(repo, pr_number)
        total_changed = sum(f.get("additions", 0) + f.get("deletions", 0) for f in files)
        paths = [f.get("filename", "") for f in files]
        sensitive = [p for p in paths if is_sensitive_path(p)]

        if sensitive:
            print(f"No directive; PR touches sensitive paths {sensitive[:3]} — "
                  "not auto-awarding.")
            post_comment(
                repo, pr_number,
                "Sophia auto-tier: **skipped** — this PR touches "
                "consensus / money / CI code. It needs a maintainer "
                "`Payment: N RTC` directive rather than an automatic award.",
            )
            return

        if total_changed > AUTO_MAX_CHANGED_LINES:
            print(f"No directive; PR changes {total_changed} lines "
                  f"(> {AUTO_MAX_CHANGED_LINES}) — too large to auto-award.")
            post_comment(
                repo, pr_number,
                f"Sophia auto-tier: **skipped** — this PR changes {total_changed} "
                f"lines, above the {AUTO_MAX_CHANGED_LINES}-line conservative ceiling. "
                "It needs a maintainer `Payment: N RTC` directive.",
            )
            return

        payment_amount = AUTO_TIER_RTC
        print(f"No directive; eligible for conservative auto-tier "
              f"({total_changed} lines changed).")

    # --- Determine recipient wallet + per-PR idempotency key --------------
    # Wallet is the contributor's GitHub username.
    to_wallet = pr_author
    memo = f"PR #{pr_number} in {repo} — auto-pay ({pay_kind})"
    # Exactly one settlement idempotency key per PR to prevent double-payment.
    idem_key = f"autopay-{repo.replace('/', '-')}-pr-{pr_number}"

    print(f"Initiating transfer: {payment_amount} RTC from {FROM_WALLET} to "
          f"{to_wallet} ({pay_kind}, idem={idem_key})")

    # --- Call VPS transfer API --------------------------------------------
    try:
        result = transfer_rtc(vps_host, admin_key, to_wallet, payment_amount, memo, idem_key)
    except requests.exceptions.ConnectionError as e:
        print(f"::error::Cannot reach VPS at {vps_host}:{VPS_PORT} — {e}")
        sys.exit(1)
    except requests.exceptions.HTTPError as e:
        print(f"::error::VPS returned error: {e.response.status_code} — {e.response.text}")
        sys.exit(1)
    except requests.exceptions.Timeout:
        print("::error::VPS request timed out after 30s")
        sys.exit(1)

    ok = result.get("ok", False)
    pending_id = result.get("pending_id", result.get("tx_id", "n/a"))
    error = result.get("error", "")

    if not ok:
        print(f"::error::Transfer failed: {error}")
        # Post failure notice so humans know
        fail_body = (
            f"**RTC Auto-Pay Failed**\n\n"
            f"Attempted to pay **{payment_amount} RTC** to `{to_wallet}` "
            f"but the transfer was rejected:\n\n"
            f"```\n{error}\n```\n\n"
            f"Please process this payment manually.\n\n"
            f"<!-- {FAILED_PAYMENT_MARKER} -->"
        )
        post_comment(repo, pr_number, fail_body)
        sys.exit(1)

    # --- Post confirmation comment ----------------------------------------
    if pay_kind == "auto-tier":
        title = f"## Sophia auto-tier — {payment_amount:g} RTC (conservative, no human directive)"
        tail = (
            f"\n**This is reversible.** The transfer is in the pending ledger with a "
            f"~24h void window. @{repo.split('/')[0]} — if this award is wrong, void "
            f"`pending_id {pending_id}` before it confirms. Larger or sensitive PRs are "
            f"not auto-awarded; they need a maintainer `Payment: N RTC` directive."
        )
    else:
        # The POST returns a pending_id, nothing more. RustChain transfers
        # are two-phase with a ~24h void window; the balance moves only when
        # the confirmer settles them. This path used to say "Transfer
        # confirmed on RustChain" off that POST alone — a confirmation the
        # script had no way to know about, on the very comment recipients
        # read as proof of payment. The auto-tier path below already worded
        # this correctly; the wording now matches.
        title = "**RTC Payment Submitted** (pending confirmation)"
        tail = (
            f"The transfer is in the pending ledger with a ~24h void window — the balance "
            f"moves only once the confirmer settles it. @{repo.split('/')[0]} — void "
            f"`pending_id {pending_id}` before it confirms if this is wrong."
        )

    confirm_body = (
        f"{title}\n\n"
        f"| Field | Value |\n"
        f"|-------|-------|\n"
        f"| Amount | **{payment_amount:g} RTC** |\n"
        f"| Recipient | `{to_wallet}` |\n"
        f"| From | `{FROM_WALLET}` |\n"
        f"| Memo | {memo} |\n"
        f"| pending_id | `{pending_id}` |\n\n"
        f"{tail}\n\n"
        f"<!-- {ALREADY_PAID_MARKER} kind={pay_kind} pending_id={pending_id} -->"
    )
    post_comment(repo, pr_number, confirm_body)

    # "submitted", not "complete" — see the confirmation wording above.
    print(f"Payment submitted to pending ledger ({pay_kind}): {payment_amount} RTC to "
          f"{to_wallet} (pending_id={pending_id}, awaits confirmer)")


if __name__ == "__main__":
    main()
