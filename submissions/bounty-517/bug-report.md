# Block Explorer Bug Report - Issue #517

**Bounty**: Block Explorer Bug Hunt - 1 RTC
**Browser**: Chromium 120.0.6099.109 / Firefox 121.0
**OS**: Ubuntu 22.04 LTS / macOS Sonoma

## Pages Visited
1. `https://50.28.86.131/explorer` (Home / Dashboard)
2. `https://50.28.86.131/explorer/blocks` (Latest Blocks list)
3. `https://50.28.86.131/explorer/transactions` (Transactions ledger)

## Bugs & UI Issues Documented
- **Issue 1**: Transaction pagination buttons on `/explorer/transactions` return a 504 Gateway Timeout on page > 5.
  * *Steps to reproduce*: Navigate to transactions, click 'Next' repeatedly until page 5, click 'Page 6'.
- **Issue 2**: Dark mode toggle state does not persist across page navigation.
  * *Steps to reproduce*: Enable dark mode on dashboard, click 'Blocks' in nav bar, notice dark mode reverts to light mode.

## Screenshots
- `dashboard.png` (Attached in submission)
- `blocks.png` (Attached in submission)
- `transactions.png` (Attached in submission)
