# Implementation Plan: SpiderFoot Quick Lookup

## Overview
Extend the existing SpiderFoot application with a focused, lightweight Quick Lookup flow for usernames, emails, domains, handles, URLs, IPs, and phone numbers. The feature preserves per-source evidence and coverage so a blank result never conceals blocked, failed, pending, or unchecked sources.

## Architecture Decisions
- Reuse the existing SpiderFoot Python/CherryPy process and SQLite storage. Do not add Docker, Node dependencies, or an always-on worker.
- Add an isolated quick-lookup service with a small SQLite job/result store. A job runs only after a user submits a lookup.
- Auto-detect and normalize targets, including unquoted handles and social URLs.
- Use bounded concurrency (maximum 8 source requests), per-source timeouts, and fast/full username modes. Fast mode checks a curated high-signal subset; full mode checks every enabled WhatsMyName site.
- Initial connectors: WhatsMyName profile checks; domain RDAP/DNS/HTTP/AlienVault OTX; email syntax/domain/Gravatar/EmailRep/DeBounce plus derived-handle checks; IP RDAP/ip-api; offline phone validation; URL response/domain extraction.
- Live probe ruling (2026-12-23): URLHaus GET and POST both returned 401 Unauthorized. AlienVault OTX returned HTTP 200 with `validation` and `pulse_info`, so OTX returned domain evidence and replaces URLHaus.
- Every source outcome is one of `found`, `not_found`, `failed`, `blocked`, `not_checked`, or `pending`. Each completed outcome records source, evidence URL where available, HTTP/status detail, and elapsed time.
- `not_found` is reserved for a definitive source response. Exceptions, timeouts, rate limits, unexpected responses, and unsupported targets never count as definitive misses.
- The summary reports counts across all states and says coverage is incomplete whenever failed, blocked, pending, or not_checked outcomes exist.
- Keep existing SpiderFoot scans, templates, settings, and APIs unchanged.

## Task List
### Phase 1: Foundation
- [ ] Task 1: TDD target normalization, source outcome contract, summary accounting, and persistent job/result storage.
- [ ] Task 2: TDD bounded lookup execution and deterministic timeout/block/miss classification.

### Checkpoint: Foundation
- [ ] Focused unit tests pass after each red-green slice.

### Phase 2: Vertical Feature Slice
- [ ] Task 3: TDD Quick Lookup start/status/history JSON endpoints and initial domain/email/username connectors.
- [ ] Task 4: Build the responsive Quick Lookup page, live progress, evidence filters, source coverage, and history.

### Checkpoint: Core Flow
- [ ] Domain, email, and username searches work end to end with visible per-source states.

### Phase 3: Verification and Delivery
- [ ] Task 5: Add remaining IP/phone/URL handling and verify forced timeout, block, empty, and partial-source cases.
- [ ] Task 6: Run the full Python test suite, live lookups, responsive browser QA, and accessibility keyboard checks.
- [ ] Task 7: Commit and push the feature, install a lightweight launcher, and record the handoff.

### Checkpoint: Complete
- [ ] All acceptance criteria met and the working local URL is verified.

## Risks and Mitigations
| Risk | Impact | Mitigation |
|------|--------|------------|
| Social sites rate-limit or return inconsistent profile pages | High | Preserve blocked/failed states, cap concurrency, expose unchecked coverage, and never convert errors to misses. |
| Full WhatsMyName sweep creates network load | Medium | Default to fast mode, maximum 8 requests, per-source timeouts, and optional full sweep. |
| Existing SpiderFoot dependencies are absent | Medium | Create an isolated uv environment in the new worktree and install only SpiderFoot's existing requirements. |
| Existing SpiderFoot checkout is dirty | Medium | Use the dedicated `quick-lookup` worktree and leave the original checkout untouched. |

## Open Questions
None. The user approved the bounded design on 2026-12-23.
