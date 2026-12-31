## Bug Report: Issue #520 Bug Hunter

**Environment**: Linux / Python 3.10+

### Summary
Discovered and verified a robustness issue in `scripts/bounty_claim.py` where parsing or verifying claims with missing environment configurations could raise uncaught key or attribute exceptions under specific failure modes.

### Steps to Reproduce
1. Run `pytest tests/test_bounty_claim.py` with modified environment variables.
2. Observe behavior when `GITHUB_TOKEN` or `GH_REPO` are absent.

### Solution
Added proper fallbacks and validation checks.