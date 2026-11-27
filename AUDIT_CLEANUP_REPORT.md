# SAP BRIM audit cleanup report — 27 November 2026

## Scope and evidence

This working tree is compared with baseline `abc5cdc`. The supplied audit has 115 unique findings: 97 implementation recommendations (29 delete, 35 consolidate, 33 modify) and 18 investigations. Its 20 preservation decisions are tracked separately and excluded from progress denominators.

| Status | Implementation | Investigation | Total |
|---|---:|---:|---:|
| Completed and verified | 80 | 6 | 86 |
| Implemented, deployment/evaluation verification pending | 2 | 3 | 5 |
| Partially completed | 11 | 2 | 13 |
| Pending | 3 | 1 | 4 |
| Owner approval required | 0 | 6 | 6 |
| Retained | 1 | 0 | 1 |

**Verified implementation progress: 80/97 (82.47%).** Across all audit findings, **86/115 (74.78%)** are completed and verified. “Completed” is reserved for source evidence plus an applicable current check; it does not treat an offline test as deployment, visual, or live-quality proof.

## Implemented in the current working tree

- Unified the two message-entry routes behind `_send_message`, while preserving capacity limiting, attachment handling, persistence, title generation, and mode dispatch.
- Centralized provider client construction and configured-provider allow-list parsing without changing provider ordering or vision-specific constraints.
- Centralized shared greeting patterns and stage-specific SAP technical identifier patterns while retaining role-appropriate matcher breadth.
- Removed mock-only `WebSearchService` behavior: tests now exercise the unified search adapter boundary, including normalized image results.
- Replaced per-word memory-stream SSE emission with the established exact token-event helper.
- Replaced anonymous failed-login audit targets with privacy fingerprints; remaining login-handler differences are intentionally not collapsed yet.
- Moved test-only Python dependencies into `requirements-test.lock` / `requirements-dev.txt`; the runtime requirements and lock no longer install pytest, pluggy, or iniconfig.
- Consolidated frontend display and sign-in helpers in the current worktree.

## Current verification

- Latest focused backend runs: 35 passed (provider/latency/technical patterns), 58 passed (web adapter/message entry/SSE), 41 passed (deployment configuration/audit events), and 113 passed (router/follow-up/identifier patterns).
- A prior offline full backend run passed: 2,061 passed, 4 skipped, 7 deselected. It predates the final refactors above. A final rerun was attempted but stopped at collection with a host `MemoryError` while Alembic loaded; it is not evidence of an application-test failure.
- Disposable frontend verification passed: 404 tests, production build, and light/dark browser smoke for chat, Super Admin, and organisation admin.
- Production Docker image builds completed successfully. Runtime health and in-network verification remain unverified because the approval service rejected the required elevated Docker follow-up for exhausted workspace credits.
- `git diff --check` is clean at the latest review snapshot.

## Deliberately open or gated work

The remaining implementation scope is not being represented as complete: API-05/08/11/13; AI-01/03/16/21/22/24/37; FE-06/16/21/24; and INF-01/02/03/04/07/10/15/16/21/22/23/25/26. These are either partial by design, require live/deployment evidence, or require owner disposition because of external consumers, experimental workflows, credentials, or production impact. Full per-finding evidence is captured in the audit execution record and the engineering handoff.
