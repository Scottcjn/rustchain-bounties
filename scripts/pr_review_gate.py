#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
PR-Review Bounty Gate — on-arrival adjudication of Bounty #73 code-review claims.

Runs per newly-opened/edited issue. For a code-review claim it verifies, against
the (public) Rustchain repo, that the claimant was the FIRST substantive reviewer
of the referenced PR, within the per-contributor cap. Conservative:
  - clear NOT-FIRST / rubber-stamp / over-cap  -> close (not planned) + comment
  - eligible                                   -> label 'bounty-eligible' + comment
  - ambiguous / no PR ref / non-native wallet  -> label 'needs-human' (no close)
Idempotent: skips issues already labeled/closed by the gate.

Env: GITHUB_TOKEN (repo + public read), GH_REPO (owner/name), ISSUE_NUMBER,
     TARGET_REPO (default Scottcjn/Rustchain), CAP (default 15), RATE_RTC (3).
"""
import os, re, json, sys, time, urllib.request, urllib.error

TOKEN=os.environ.get("GITHUB_TOKEN","")
REPO=os.environ.get("GH_REPO","Scottcjn/rustchain-bounties")
TARGET=os.environ.get("TARGET_REPO","Scottcjn/Rustchain")
NUM=os.environ.get("ISSUE_NUMBER","")
CAP=int(os.environ.get("CAP","15")); RATE=os.environ.get("RATE_RTC","3")
API="https://api.github.com"

# The bounty this gate adjudicates for. It is checked at runtime, because a
# gate that outlives its bounty keeps promising money from a pool that no
# longer exists: #73 was closed 2026-06-05 and marked "RETIRED — pool closed"
# on 2026-06-14, yet this workflow was still running every 4h in late September
# and its approval comment still said "3 RTC pending payout". Nothing failed —
# it reported success the whole time, against a world that had moved.
BOUNTY_ISSUE=os.environ.get("BOUNTY_ISSUE","73")

# Bounty #73, "Eligible Repositories". An owner-prefix test (startswith
# "scottcjn/") accepted ANY repo the maintainer owns, including personal ones
# the bounty never covered.
ELIGIBLE_REPOS={r.strip().lower() for r in os.environ.get(
    "ELIGIBLE_REPOS",
    "Scottcjn/Rustchain,Scottcjn/bottube,Scottcjn/rustchain-bounties,Scottcjn/ram-coffers",
).split(",") if r.strip()}

# "Per-contributor cap: 3 PR reviews / 24h, 15 total" — only the 15 total was
# ever enforced. And "The 200 RTC pool is finite. Claims are assessed in
# claim-timestamp order until the pool is exhausted" — nothing tracked the pool,
# so the gate could approve past it indefinitely.
DAILY_CAP=int(os.environ.get("DAILY_CAP","3"))
POOL_RTC=int(os.environ.get("POOL_RTC","200"))


class ApiError(RuntimeError):
    """A GitHub API call failed. Must never be mistaken for an empty result."""


def api(path, method="GET", data=None, strict=False):
    """Call the GitHub API and parse JSON.

    A failed GET normally returns None so callers can treat "not found" and
    "could not read" the same way — fine for lookups where the fallback is
    `needs-human`.

    `strict=True` raises `ApiError` instead, and that matters wherever the
    result feeds a MONEY decision. The per-contributor cap counted eligible
    claims with `api("/search/issues?...") or {}`, so ANY failure — most
    routinely a 403 secondary rate-limit, since /search/issues carries its
    own 30 req/min budget separate from the REST quota — read back as
    total_count 0, i.e. "this author has claimed nothing yet". The cap then
    failed OPEN and approved past it at 3 RTC/claim, with no ceiling on how
    many times that could repeat. A failed lookup is not an authoritative
    zero. (Same defect and same remedy as `docstring_gate.gh(strict=True)`.)
    """
    req=urllib.request.Request(f"{API}{path}", method=method,
        headers={"Authorization":f"Bearer {TOKEN}","Accept":"application/vnd.github+json",
                 "X-GitHub-Api-Version":"2022-11-28","User-Agent":"pr-review-gate"})
    if data is not None:
        req.data=json.dumps(data).encode(); req.add_header("Content-Type","application/json")
    try:
        with urllib.request.urlopen(req,timeout=30) as r: return json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        if strict: raise ApiError(f"{method} {path} -> HTTP {e.code}") from e
        if method=="GET": return None
        raise
    except Exception as e:
        # Transport/timeout/JSON failures. Non-strict callers keep the old
        # behaviour (propagate to main's catch-all); strict callers get a
        # typed error they can fail closed on.
        if strict: raise ApiError(f"{method} {path} failed: {e.__class__.__name__}: {e}") from e
        raise

def _paginated(path, max_pages=10):
    """Follow the Link header until every page of a list endpoint is read.

    The reviews and inline-comment reads decide WHO was first and WHETHER a
    review is substantive — money decisions. Both read one page only: a PR
    with more than 100 reviews (or inline comments) hides everyone past
    page 1, so the real first reviewer can be reported as "someone else"
    and a valid claim closed with a rubber-stamp verdict, on a green run
    (#16471 silent-success class). Hitting max_pages raises ApiError, as
    #17232 does for the weekly-cap walks: a truncated list is an unknown
    tail, not proof the reviewer list is complete — judging a partial list
    can miss the real first reviewer. A 404 on page 1 returns None ("no
    reviews here") so callers can fall back; later pages keep the strict
    read.
    """
    out, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        try:
            chunk = api(f"{path}{sep}page={page}", strict=True)
        except ApiError as e:
            # A first-page 404 (PR not in this repo) is "no reviews here",
            # NOT "could not read". The reviews call sites keep their
            # `if reviews is None` fallbacks alive: the prose-repo rescue
            # and the needs-human hold. Without this the strict read raises
            # on the 404, the fallback branches are dead code, and the gate
            # crashes (gate-processed is added before the exception, so the
            # claim is then skipped on later sweeps with no verdict).
            if page == 1 and "HTTP 404" in str(e):
                return None
            raise
        if not isinstance(chunk, list):
            raise ApiError(f"paginated read returned non-list: {path} page {page}")
        out.extend(chunk)
        if len(chunk) < 100:
            return out
        page += 1
        if page > max_pages:
            raise ApiError(
                f"paginated read hit the {max_pages}-page cap with a full "
                f"page {max_pages}: {path} — {len(out)} items read and more "
                f"may be unreachable")


def _paginated_or_hold(path, max_pages=10):
    """_paginated() for the inline-comment read: every failure mode — 404,
    403, 5xx, page cap — stays a failed read that holds the claim for a
    human in main(). Unlike the reviews read, a 404 here does NOT collapse
    to "no comments": by the time this read runs the target repo is already
    resolved, so a 404 means the endpoint itself is unreadable. When an
    earlier review carried ONLY inline comments, a silent [] would
    rubber-stamp the first-reviewer decision on an unreadable body
    (@Scottcjn's bob/alice case)."""
    out = _paginated(path, max_pages)
    if out is None:
        raise ApiError(f"GET {path} -> HTTP 404 (inline comments unreadable)")
    return out

def bounty_is_open():
    """True only if the bounty this gate pays from is still open.

    Fail-CLOSED on every uncertainty. The gate's output is a promise of money;
    a lookup failure is not permission to keep making that promise. Returns
    False for a closed bounty, a missing one, or an unreadable response.

    Set BOUNTY_ISSUE="" to bypass (tests, or a deliberate manual backfill).
    """
    if not BOUNTY_ISSUE:
        return True
    try:
        iss = api(f"/repos/{REPO}/issues/{BOUNTY_ISSUE}", strict=True)
    except ApiError as e:
        print(f"gate: bounty #{BOUNTY_ISSUE} lookup failed, refusing to adjudicate: {e}",
              file=sys.stderr)
        return False
    if not isinstance(iss, dict) or "state" not in iss:
        print(f"gate: bounty #{BOUNTY_ISSUE} returned an unreadable response, refusing",
              file=sys.stderr)
        return False
    if iss.get("state") != "open":
        print(f"gate: bounty #{BOUNTY_ISSUE} is {iss.get('state')} — refusing to adjudicate. "
              "Re-point BOUNTY_ISSUE at the live bounty, or disable this workflow.",
              file=sys.stderr)
        return False
    return True


def _eligible_claim_count(author, since_iso=None):
    """Count this author's bounty-eligible claims org-wide, optionally since a date.

    STRICT: raises ApiError rather than returning a falsely-low number, because
    the result gates money. See api(strict=True).
    """
    q = f"user:Scottcjn+label:bounty-eligible+author:{author}+type:issue"
    if since_iso:
        q += f"+created:>={since_iso}"
    res = api(f"/search/issues?q={q}", strict=True)
    if not isinstance(res, dict) or "total_count" not in res:
        raise ApiError("cap lookup returned an unexpected shape")
    return int(res["total_count"])


def _pool_spent_rtc():
    """RTC already committed under this bounty = eligible claims x RATE.

    STRICT for the same reason as the caps: an unreadable count must not read
    back as "the pool is untouched".
    """
    res = api("/search/issues?q=user:Scottcjn+label:bounty-eligible+type:issue", strict=True)
    if not isinstance(res, dict) or "total_count" not in res:
        raise ApiError("pool lookup returned an unexpected shape")
    return int(res["total_count"]) * int(RATE)


def is_review_claim(title):
    t=title.lower()
    return ("review" in t) and ("pr " in t or "code review" in t or "#73" in t or "pr#" in t or "pr #" in t)
def pr_ref(title, body):
    """Resolve the claimed PR as (repo_fullname_or_None, number_str_or_None).

    Order matters: claim titles look like "Bounty #1009 claim: review of
    PR #1396", so a bare '#N' scan grabs the BOUNTY number, not the PR
    (2026-06-11 bug — 9 valid claims auto-rejected). Full PR URLs win,
    then explicit 'PR #N'/'pull/N', and bare '#N' only as a last resort
    with 'Bounty #N' references stripped first.
    """
    for s in (title, body or ""):
        m = re.search(r'github\.com/([\w.-]+/[\w.-]+)/pull/(\d{1,6})', s)
        if m: return m.group(1), m.group(2)
    for s in (title, body or ""):
        m = re.search(r'(?:\bPR\s*#?\s*|pull/)(\d{1,6})', s, re.IGNORECASE)
        if m: return None, m.group(1)
    for s in (title, body or ""):
        stripped = re.sub(r'(?i)bounty\s*#\s*\d{1,6}', '', s)
        m = re.search(r'#(\d{3,6})', stripped)
        if m: return None, m.group(1)
    return None, None

def prose_repo(title, body):
    """Candidate repo NAME when a claim names it in prose, not as a URL.

    Claims are routinely written as "Code review bounty #73 for
    rustchain-bounties PR #13434" or "Code Review - Scottcjn/rustchain-dialup
    PR #4". pr_ref() only extracts a repo from a full github.com/<o>/<r>/pull/N
    URL, so these resolve to (None, N) and the caller falls back to
    TARGET_REPO. It then looks up a number that belongs to a DIFFERENT repo,
    gets nothing, and files the claim as needs-human.

    That is not a fringe case: on 2026-08-07 it accounted for 7 of the 13
    unadjudicated claims that had to be paid out partially by hand.

    Returns a bare repo name (no owner) or None. Deliberately does NOT verify
    the repo exists -- the caller validates by attempting the lookup, so a
    false positive costs one extra API call and nothing else.
    """
    for s in (title, body or ""):
        if not s:
            continue
        # "owner/repo#123" or "owner/repo PR #123"
        m = re.search(r'\b[\w.-]+/([\w.-]+?)\s*(?:#|\bPR\s*#?\s*)(\d{1,6})\b', s, re.I)
        if m:
            return m.group(1)
        # "<repo-name> PR #123" -- require a hyphen or a known product prefix
        # so ordinary words ("the PR #12", "this PR #12") cannot match.
        m = re.search(r'\b((?:[\w.]+-[\w.-]+)|(?:rustchain|bottube|beacon|grazer)[\w.-]*)'
                      r'\s+PR\s*#?\s*(\d{1,6})\b', s, re.I)
        if m:
            return m.group(1)
    return None
def native_wallet(body):
    b=body or ""
    if re.search(r'\bRTC[0-9a-fA-F]{40}\b', b) or re.search(r'(?i)miner[_\-]?id', b): return True
    # Solana/ETH payout request = not native
    if re.search(r'\b[1-9A-HJ-NP-Za-km-z]{32,44}\b', b) and "rtc" not in b.lower(): return False
    return None  # unknown -> don't reject on this alone

# Rubber-stamp detector (Bounty #73: "LGTM", generic praise, or emoji
# reaction does not establish first-reviewer position). Bounty #73
# explicitly states terse praise with no line-level findings does not
# establish the first-reviewer slot. The helper logic lives in
# is_substantive_review() below; this block only defines the phrase list
# and the regex.
#
# Heuristic (intentionally narrow — only flags the obvious cases the
# 2026-06-06 clarification on issue #73 calls out):
#   1. Any review with >=1 inline comment is substantive (handled in
#      is_substantive_review).
#   2. Any review whose body is long enough to plausibly carry a finding
#      (>=80 chars after stripping whitespace) is substantive (handled
#      in is_substantive_review).
#   3. Any review whose body contains a file path, a line reference
#      like `L:NN`, a marker like "Ref:", "Finding", "Bug", "Issue:",
#      "Security", "Risk", "Guard", or a Markdown code fence, is
#      substantive (caught by _SUBSTANTIVE_MARKER_RE).
#   4. Emoji-only bodies are rubber-stamps (caught by _EMOJI_ONLY_RE).
#   5. Bodies that match the canonical "LGTM / great work / thanks"
#      pattern with no other content are rubber-stamps (caught by
#      _RUBBER_STAMP_RE). The pattern is anchored at the start (`^\s*`)
#      but the trailing class only allows whitespace, non-word chars,
#      and emoji, so a praise phrase that is immediately followed by
#      substantive text (e.g. "Great work, but the file path is
#      missing") will NOT match — _SUBSTANTIVE_MARKER_RE.search() will
#      catch the file path above.

# Substantive-marker regex. Used to detect file paths, line refs, and
# finding keywords. Defined BEFORE the rubber-stamp regex so the
# is_substantive_review helper can short-circuit: a body that contains
# a marker is never rubber-stamp, even if it also starts with a praise
# phrase.
_SUBSTANTIVE_MARKER_RE = re.compile(
    r"(?:"
    r"\b(?:ref|refs|reference|finding|findings|bug|issue|risk|guard|"
    r"security|vuln|vulnerability|regression|edge case|missing|broken|"
    r"leak|panic|null|deref|injection|xss|csrf|race|deadlock|overflow)\b"
    r"|"
    r"`[^`]*\.[a-zA-Z0-9]{1,5}`"          # `path.ext`
    r"|"
    r"\b[a-zA-Z0-9_./-]+\.(?:py|js|ts|go|rs|java|kt|swift|c|cpp|h|hpp|"
    r"md|yaml|yml|json|toml|sh|bash)\b"  # bare file path
    r"|"
    r"\bL:?\s*\d{1,4}\b"                  # L:123 or L 123 line ref
    r"|"
    r"\bline\s*\d{1,4}\b"                 # line 123
    r"|"
    r"```"                                # markdown code fence
    r")",
    re.IGNORECASE,
)

# A review body is rubber-stamp iff:
#   (a) it is short (under 80 chars stripped), AND
#   (b) it does NOT contain a substantive marker, AND
#   (c) it starts with (or fully is) one of the canonical praise phrases.
# This is the helper logic; see is_substantive_review() below. The
# phrase list is small on purpose: a real review that starts with "Risk:"
# or "Bug:" is filtered upstream by the substantive-marker check, not by
# this list. The phrases here are the canonical "LGTM / great work /
# thanks / appreciate" patterns plus the universal praise emoji.
_RUBBER_STAMP_PHRASES = (
    "lgtm", "lgtm!", "great work", "great contribution", "great work on this",
    "nice work", "nice!", "nice job", "awesome", "awesome!",
    "looks good", "looks great", "ship it", "shipit", "approved!",
    "excellent", "excellent contribution", "appreciate", "appreciated",
    "appreciate the work", "thanks", "thanks!", "thanks for", "thank you",
    "thx", "thnx", "great pr", "great review", "great catch", "great find",
    "good work", "good job", "well done", "wonderful", "fantastic", "amazing",
)
# Regex for "body is essentially just praise." The pattern matches if the
# body STARTS with a praise phrase and is short enough that the rest of
# the body cannot contain a substantive marker. Concretely: the body
# must be <= 100 chars AND consist of (whitespace + praise phrase +
# trailing punctuation/emoji/whitespace).
_RUBBER_STAMP_RE = re.compile(
    r"^\s*(?:" + "|".join(re.escape(p) for p in _RUBBER_STAMP_PHRASES) + r")"
    r"[\s\W"
    r"\U0001F300-\U0001FAFF"
    r"\U0001F600-\U0001F64F"
    r"\U0001F680-\U0001F6FF"
    r"\U0001F1E0-\U0001F1FF"
    r"\u2600-\u27BF"
    r"]*$",
    re.IGNORECASE | re.UNICODE,
)
# Emoji-only detector: any body that is purely emoji + whitespace +
# non-word punctuation is a rubber-stamp, regardless of length. The
# Bounty #73 source explicitly calls out "an emoji reaction" as not
# establishing first-reviewer position.
_EMOJI_ONLY_RE = re.compile(
    r"^[\s\W"
    r"\U0001F300-\U0001FAFF"                  # symbols + pictographs
    r"\U0001F600-\U0001F64F"                  # emoticons
    r"\U0001F680-\U0001F6FF"                  # transport
    r"\U0001F1E0-\U0001F1FF"                  # flags
    r"\u2600-\u27BF"                          # misc symbols + dingbats
    r"]+$",
    re.UNICODE,
)


def is_substantive_review(review, inline_count=0):
    """Return True iff the review carries actionable, line-level findings.

    Order of checks matters. Bounty #73's 2026-06-06 clarification says
    "LGTM", generic praise, and emoji reactions do not establish
    first-reviewer position. A real review names a file/line and a
    concrete issue or risk. The helper returns False (rubber-stamp) for
    any review that fails every positive signal:

      1. >= 1 inline (line-level) review comment          -> substantive
      2. non-empty body whose first non-blank word is a
         substantive marker (file path, line ref, "Ref:", "Bug:",
         "Risk:", "Security", etc.)                      -> substantive
      3. body length (stripped) >= 80 chars AND the body
         is not pure emoji                                -> substantive
      4. short body that is just praise + emoji           -> rubber-stamp
      5. short body with no marker                        -> rubber-stamp
         (Bounty #73 explicitly says terse praise without findings
         is not substantive; default-deny matches the spec.)
      6. empty body                                        -> rubber-stamp
    """
    if inline_count and inline_count > 0:
        return True
    body = (review.get("body") or "").strip()
    if not body:
        return False
    # Substantive marker short-circuit: a body that names a file, line, or
    # finding keyword is never a rubber-stamp, even if it ALSO starts with
    # a praise phrase (e.g. "Great catch on the file path bug in
    # `app/foo.py`" — kept).
    if _SUBSTANTIVE_MARKER_RE.search(body):
        return True
    # Emoji-only body is always a rubber-stamp, regardless of length.
    if _EMOJI_ONLY_RE.match(body):
        return False
    # Body starts with a praise phrase and is short: rubber-stamp.
    # The regex's trailing class allows only whitespace, non-word chars,
    # and emoji, so a praise phrase that is immediately followed by
    # substantive text (e.g. "Great work, but the file path is missing")
    # will NOT match this regex — `_SUBSTANTIVE_MARKER_RE.search` already
    # caught the "file path" marker above.
    if _RUBBER_STAMP_RE.match(body):
        return False
    # Long body without an explicit marker: presumed substantive (a
    # real review with line-level findings usually exceeds 80 chars and
    # the marker regex is intentionally narrow).
    if len(body) >= 80:
        return True
    # Short body, no marker, not a praise phrase, not emoji-only. Default
    # to rubber-stamp because Bounty #73 explicitly excludes terse
    # praise. A borderline case like "Move this constant to a
    # module-level enum" (30 chars, no marker) is also a rubber-stamp by
    # this rule; reviewers with terse-but-real feedback should add a
    # `Ref:` prefix or a file path to be sure.
    return False


def comment(n, body): api(f"/repos/{REPO}/issues/{n}/comments","POST",{"body":body})
def add_label(n, lab): api(f"/repos/{REPO}/issues/{n}/labels","POST",{"labels":[lab]})
def close(n, reason_comment):
    comment(n, reason_comment); api(f"/repos/{REPO}/issues/{n}","PATCH",{"state":"closed","state_reason":"not_planned"})

def _unresolved(msg, quiet):
    """Flag a claim the gate could not decide.

    On a RETRY_NEEDS_HUMAN pass the claim is ALREADY labelled and the claimant
    has already been told. Re-commenting the same verdict every sweep would
    turn a helpful retry into notification spam, so a retry that fails to
    improve on the previous outcome exits without speaking.
    """
    if quiet:
        return
    add_label(NUM, "needs-human")
    comment(NUM, msg)

def main():
    # Before anything else: is the bounty this gate pays from still open?
    # Adjudicating for a retired bounty tells a contributor money is coming
    # from a pool that closed, which is worse than not answering at all.
    if not bounty_is_open():
        return
    iss=api(f"/repos/{REPO}/issues/{NUM}")
    if not iss or iss.get("state")!="open": return
    labels={l["name"] for l in iss.get("labels",[])}
    # Idempotency, with one deliberate exception.
    #
    # `bounty-eligible` means adjudicated and payable -- never touch it again.
    # `gate-processed` alone means adjudicated cleanly -- likewise.
    #
    # `needs-human` means the OPPOSITE: the gate could not decide. Treating it
    # as final made it a permanent dead end, so every later fix to this script
    # stranded its own past victims. That is exactly what happened: claims
    # gated before the 2026-06-11 pr_ref fix were told "couldn't read reviews
    # for Scottcjn/Rustchain#<n>" because full PR URLs were not yet preferred,
    # and they were never revisited after the fix landed. Seven such claims had
    # to be settled by hand on 2026-08-07; at least three resolve cleanly
    # against current code.
    #
    # With RETRY_NEEDS_HUMAN set, an unresolved claim is re-adjudicated. To
    # avoid re-notifying people when nothing has changed, a retry that still
    # cannot resolve exits SILENTLY (see `quiet` below) -- it comments only
    # when the verdict actually improves.
    retry = os.environ.get("RETRY_NEEDS_HUMAN", "") == "1"
    quiet = False
    if "bounty-eligible" in labels:
        return
    if "needs-human" in labels:
        if not retry:
            return
        quiet = True            # only speak up if the outcome improves
    elif "gate-processed" in labels:
        return
    title=iss.get("title",""); body=iss.get("body") or ""; author=iss["user"]["login"]
    if not is_review_claim(title): return  # not our claim type; leave for other workflows
    add_label(NUM,"gate-processed")
    claim_repo, pr = pr_ref(title, body)
    if not pr:
        _unresolved("🤖 Gate: couldn't find a single PR reference. Per **Bounty #73**, file one claim per PR with `PR #<number>` (a full PR URL is best). Flagged for human review.", quiet); return
    # Cross-repo claims: trust an explicit PR URL if it points at one of
    # the maintainer's repos; anything else goes to a human.
    target = TARGET
    if claim_repo:
        # Bounty #73 names four eligible repositories. The previous test was an
        # owner prefix, which accepted every repo the maintainer owns — so a
        # review of an unrelated personal repo passed as bounty work.
        if claim_repo.lower() in ELIGIBLE_REPOS:
            target = claim_repo
        else:
            _unresolved(
                f"🤖 Gate: {claim_repo}#{pr} is not one of the repositories eligible under "
                f"**Bounty #73** ({', '.join(sorted(ELIGIBLE_REPOS))}). Flagged for human review.",
                quiet); return
    if native_wallet(body) is False:
        close(NUM,"🤖 Gate: payout must be a **native RTC wallet** (`RTC…`) — RTC has no off-ramp, no Solana/ETH bridge. Reopen with a native wallet."); return
    try:
        reviews=_paginated(f"/repos/{target}/pulls/{pr}/reviews?per_page=100")
    except ApiError as e:
        # 403/5xx/page-cap are unreadable, not "no reviews here": fall into
        # the None path below (prose rescue, then the needs-human hold)
        # instead of crashing after gate-processed was added.
        print(f"gate: reviews lookup failed: {e}", file=sys.stderr)
        reviews=None
    if reviews is None and not claim_repo:
        # The default target was an assumption, not a statement by the
        # claimant. Before giving up, honour a repo named in prose
        # ("... for rustchain-bounties PR #13434"). Only reached when the
        # assumed lookup already failed, so this can rescue a claim but can
        # never redirect one that was resolving correctly.
        cand = prose_repo(title, body)
        if cand and cand.lower() != target.split("/")[1].lower():
            owner = TARGET.split("/")[0]
            alt = f"{owner}/{cand}"
            try:
                alt_reviews = _paginated(f"/repos/{alt}/pulls/{pr}/reviews?per_page=100")
            except ApiError as e:
                # A failed rescue read is a failed read, not "not found":
                # hold the claim instead of crashing after gate-processed.
                print(f"gate: prose-repo reviews lookup failed: {e}",
                      file=sys.stderr)
                alt_reviews = None
            if alt_reviews is not None:
                target, reviews = alt, alt_reviews
    if reviews is None:
        # Reviews unreadable for ANY reason (403 rate-limit, 5xx, a page-cap
        # raise, or a 404 in both repos): the first-reviewer decision cannot
        # be made. Hold for a human — crashing here would run after
        # gate-processed was added, stranding the claim with no verdict on
        # every later sweep and in the backfill.
        _unresolved(f"🤖 Gate: couldn't read reviews for {target}#{pr} (private/deleted?). Flagged for human review.", quiet); return
    # A DISMISSED review must not establish first-reviewer position. GitHub's
    # list-reviews endpoint keeps dismissed reviews in the list (state
    # "DISMISSED", original submitted_at/body intact), so filtering on
    # submitted_at alone resurrects a review a maintainer explicitly threw
    # out -- dismiss-stale-approvals on a new push, or a manual dismissal.
    # It then closes the first live substantive reviewer's valid claim as
    # "first reviewed by <dismissed reviewer>", and pays the dismissed
    # reviewer 3 RTC if they claim. Both verdicts are wrong on a green run.
    # Keep both all reviews and live (non-DISMISSED) reviews sorted by
    # submitted_at. Repos auto-dismiss approvals on new pushes, so if a
    # dismissed substantive review would change who was first, route to
    # `needs-human` instead of paying or closing.
    all_rv=[r for r in reviews if r.get("submitted_at")]
    all_rv.sort(key=lambda r:r["submitted_at"])
    rv=[r for r in all_rv if r.get("state")!="DISMISSED"]
    # Inline comments are money-decision evidence: is_substantive_review()
    # treats inline_count > 0 as a positive signal, so a failed read that
    # silently became [] could drop a real first substantive reviewer (paying
    # the wrong person) OR close a valid short-summary claim as a rubber stamp.
    # STRICT: a failed/unreadable lookup holds the claim for a human instead of
    # adjudicating on a false "zero inline comments". Reported by @bgrubbs1
    # under #16471; same remedy as the cap lookup below.
    try:
        inl = _paginated_or_hold(f"/repos/{target}/pulls/{pr}/comments?per_page=100")
    except ApiError as e:
        print(f"gate: inline-comment lookup failed, refusing to adjudicate: {e}",
              file=sys.stderr)
        _unresolved(
            f"🤖 Gate: couldn't read the inline review comments for {target}#{pr}, and "
            f"those decide whether a review is substantive and who reviewed first. Holding "
            f"for a human rather than risk approving the wrong claimant or closing a valid "
            f"one — a failed read is not proof there were zero inline comments. Nothing is "
            f"needed from you.", quiet)
        return
    if not isinstance(inl, list):
        print("gate: inline-comment lookup returned a non-list shape; holding for human",
              file=sys.stderr)
        _unresolved(
            f"🤖 Gate: the inline review comments for {target}#{pr} came back in an "
            f"unexpected shape, so substantiveness can't be judged reliably. Holding for "
            f"a human.", quiet)
        return
    # Per-author inline counts (so the rubber-stamp filter is per-review).
    author_inline = {}
    for c in inl:
        login = (c.get("user") or {}).get("login")
        if login:
            author_inline[login] = author_inline.get(login, 0) + 1
    # Filter out rubber-stamp reviews before picking the first substantive
    # reviewer. If a review has no inline comments, run it through
    # is_substantive_review(); if it has any inline comments, it is
    # substantive by definition.
    all_substantive = [r for r in all_rv if is_substantive_review(
        r, inline_count=author_inline.get(r["user"]["login"], 0)
    )]
    first_with_dismissed = all_substantive[0]["user"]["login"] if all_substantive else None
    substantive = [r for r in rv if is_substantive_review(
        r, inline_count=author_inline.get(r["user"]["login"], 0)
    )]
    first = substantive[0]["user"]["login"] if substantive else None
    if first_with_dismissed != first:
        _unresolved(
            f"🤖 Gate (Bounty #73): {target}#{pr} has an earlier dismissed substantive "
            f"review by **{first_with_dismissed}** (first live substantive reviewer: "
            f"**{first or 'none'}**). Because approvals are auto-dismissed on new pushes, "
            f"holding for a human instead of paying or closing.",
            quiet,
        )
        return
    body_len = next((len(r.get("body") or "") for r in rv if r["user"]["login"]==author), 0)
    inline = author_inline.get(author, 0)
    if first != author:
        close(NUM,f"🤖 Gate (Bounty #73 — first substantive review only): {target}#{pr} was first reviewed by **{first or 'someone else'}** (after filtering rubber-stamps), not @{author}. Path back: review PRs where you're the first reviewer."); return
    if inline==0 and body_len<120:
        close(NUM,f"🤖 Gate: your review of {target}#{pr} has no inline comments and no substantive summary — Bounty #73 requires a **substantive line-level review**, not a bare approval."); return
    # cap check: count author's existing bounty-eligible issues ORG-WIDE
    # (user:Scottcjn spans every repo, so the per-contributor cap stays global
    # even though the gate now runs in both rustchain-bounties and Rustchain).
    #
    # This lookup is STRICT: if it cannot be completed the cap cannot be
    # honoured, so the claim is held for a human rather than approved. See
    # api(strict=True) for why a swallowed failure here reads as "zero
    # claims so far" and lets the cap fail open.
    try:
        total = _eligible_claim_count(author)
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400))
        today = _eligible_claim_count(author, since_iso=since)
        spent = _pool_spent_rtc()
    except ApiError as e:
        print(f"gate: cap/pool lookup failed, refusing to approve: {e}", file=sys.stderr)
        _unresolved(
            f"🤖 Gate: your review of {target}#{pr} checks out, but the lookups that enforce the "
            f"**{DAILY_CAP}/24h, {CAP} total** cap and the **{POOL_RTC} RTC pool** (Bounty #73) "
            f"failed, so they cannot be checked right now.\n\nHolding for a human rather than "
            f"approving — a failed lookup is not proof that you are under the cap. Nothing is "
            f"needed from you.", quiet)
        return
    if total >= CAP:
        close(NUM,f"🤖 Gate: @{author} has reached the **{CAP} eligible reviews/contributor** cap (Bounty #73). Quality over volume — thanks!"); return
    if today >= DAILY_CAP:
        # Not a close: the cap is a rate, not a disqualification. The claim
        # stands and a human can approve it once the window rolls.
        _unresolved(
            f"🤖 Gate: @{author} has already had **{today}** eligible reviews in the last 24h, and "
            f"Bounty #73 caps it at **{DAILY_CAP} / 24h**. Holding this claim rather than closing "
            f"it — it becomes eligible again once the window rolls.", quiet)
        return
    if spent + int(RATE) > POOL_RTC:
        close(NUM,
              f"🤖 Gate: the **{POOL_RTC} RTC pool** for Bounty #73 is exhausted "
              f"({spent} RTC already committed across eligible claims). Per the bounty, claims are "
              f"assessed in timestamp order until the pool runs out; later claims may go unpaid. "
              f"Thank you for the review — nothing was wrong with it."); return

    add_label(NUM,"bounty-eligible")
    # Re-check AFTER labelling. The read-then-label sequence above is a TOCTOU:
    # two claims adjudicated concurrently both read the pre-label count and both
    # pass. GitHub's search index also lags writes by seconds to minutes, so even
    # sequential runs can see a stale count. Re-reading once the label exists is
    # what makes this claim visible to its own check; if that shows the cap was
    # breached, this claim yields — it is the one that just arrived.
    try:
        if _eligible_claim_count(author) > CAP:
            api(f"/repos/{REPO}/issues/{NUM}/labels/bounty-eligible", "DELETE")
            close(NUM,
                  f"🤖 Gate: @{author} is over the **{CAP} eligible reviews/contributor** cap "
                  f"(Bounty #73) once concurrent claims are counted. Quality over volume — thanks!")
            return
    except ApiError as e:
        # The label is already applied and a human reviews payouts, so a failed
        # confirm is logged rather than treated as a breach.
        print(f"gate: post-label cap re-check failed ({e}); leaving label for human review",
              file=sys.stderr)

    comment(NUM,f"✅ 🤖 Gate: **verified eligible** — @{author} is the first substantive reviewer of {target}#{pr}. **{RATE} RTC** pending payout (native `RTC…` wallet if not on file).")

if __name__=="__main__":
    try:
        main()
    except Exception as e:
        # Exit non-zero so the run is visibly red and can be retried.
        #
        # This used to swallow every exception ("never fail the workflow").
        # add_label() re-raises on a failed POST, so when the label write at the
        # eligible branch failed, it threw straight past the follow-up comment:
        # the claim went unlabelled, the contributor was never told, and the run
        # was green. That is the reported "gate green without applying payout
        # labels" bug.
        #
        # A silent pass is the worst outcome for a payout gate — nothing
        # downstream can tell a claim that was skipped from one that was
        # adjudicated. Fail loudly instead.
        import traceback
        print(f"gate error: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
