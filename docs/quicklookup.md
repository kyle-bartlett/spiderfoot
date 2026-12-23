# Quick Lookup operations

Quick Lookup is a focused SpiderFoot OSINT console for usernames, emails, domains, handles, URLs, IP addresses, and phone numbers. It preserves per-source evidence and coverage instead of collapsing errors, rate limits, and unchecked sources into an empty result.

## Run on the iMac

- Spotlight app: `~/Applications/OSINT Lookup.app`
- Terminal: `~/.local/bin/osint-lookup`
- URL: `http://127.0.0.1:5001/quicklookup`
- Status: `~/.local/bin/osint-lookup --status`
- Stop: `~/.local/bin/osint-lookup --stop`
- Startup log: `~/.local/state/osint-lookup.log`
- Persistent investigations: `~/.spiderfoot/spiderfoot.db.quicklookup.sqlite3`

The server binds only to localhost. Lookups run on demand with at most eight concurrent source requests. There is no Docker stack, Node dependency, or background worker fleet.

## Source outcome contract

Every source is `found`, `not_found`, `failed`, `blocked`, `not_checked`, or `pending`. Only a definitive source response can become `not_found`. Timeouts, rate limits, anti-bot challenges, unexpected responses, and exceptions remain unresolved and make coverage partial. Fast username mode checks 35 high-signal sources; full mode checks every valid WhatsMyName site.

## Development

- Worktree: `/Volumes/Bart_26/GH_Repos/Week24/spiderfoot-quicklookup`
- Branch: `quick-lookup`
- Fork remote: `https://github.com/kyle-bartlett/spiderfoot`
- Specification: `tasks/plan.md`
- Task checklist: `tasks/todo.md`

Focused verification:

```bash
cd /Volumes/Bart_26/GH_Repos/Week24/spiderfoot-quicklookup
.venv/bin/python -m pytest -q \
  test/unit/spiderfoot/test_quicklookup.py \
  test/integration/test_quicklookupwebui.py
uv tool run ruff check \
  spiderfoot/quicklookup.py \
  test/unit/spiderfoot/test_quicklookup.py \
  test/integration/test_quicklookupwebui.py
```

## Verification evidence (2026-12-23)

- 74 focused tests passed after independent review fixes, including an executable A → B → A request-token regression; Ruff and diff checks clean.
- Final independent re-review verdict: ship. The full A → B → A UI probe rendered Partial and stopped polling correctly, with no stale overwrite or overlapping request.
- Full SpiderFoot suite reached 1,638 passed, 35 skipped, and 789 subtests passed.
- Live `example.com`: 4/4 domain sources found.
- Live `octocat` fast sweep: 21 found, 5 definitive misses, 9 failures/blocks.
- Live random dead handle: 0 found, 21 definitive misses, 14 failures/blocks, explicitly partial.
- Live full sweep: all 690 valid sources completed in 53 seconds; 129 found, 240 definitive misses, 321 failures/blocks, 0 pending or unchecked.
- Live GitHub `www` and organization URL variants both resolved to `octocat` and returned the public profile; reserved IPs stayed unresolved; malformed emails returned HTTP 400.
- A genuine mid-sweep service restart finalized 323 unfinished sources as `not_checked` with restart details and zero pending results.
- Browser QA covered 375, 768, and 1440 pixel widths, axe WCAG checks, keyboard order, history reopening, evidence filters, source-data disclosure, fresh form submission, and delayed rapid submissions where the newer investigation stayed active.
- The macOS launcher, stop/start control, and investigation persistence across restart were exercised successfully. Idle server RSS measured about 214 MB (0.9% of iMac RAM).
