# Production rollback

Run only with explicit operator approval on the identified host/project. No rollback
was executed against production during this review. Never run volume removal or database
downgrades as a routine application rollback.

1. Stop new deployment attempts and preserve logs, the failed tag/digest, migration
   head and health evidence. Inspect sanitized logs; do not attach environment dumps.
2. Read `.deploy/production-image-tag` and the release record to identify the last
   known-good immutable images (`.deploy/releases/<tag>.json`). Confirm both backend and web images exist locally or
   in the approved registry. Do not rebuild an old tag from current source.
3. Assess schema compatibility. Migration `0025_user_mfa` is additive; older application
   code does not enforce enrolled users' MFA. Rolling back to code before MFA therefore
   requires keeping the service private/closed until authentication policy is satisfied.
   Existing session revocations remain effective. Do not drop the MFA table or reset factors.
   Migration `0026_knowledge_intelligence` is additive too. Code older than it ignores
   `documents.kb_state`, so documents that are staged, superseded or rolled back by Knowledge
   Intelligence would become searchable again (rejecting an update does not change its document).
   List them first: `SELECT id, filename, kb_state FROM documents WHERE kb_state <> 'active';`. If any
   exist, either keep the service closed until code with 0026 is back, or have the owner remove those
   documents in Documents & ingestion (a deliberate deletion). Do not drop the new tables.
   Migration `0027_token_allowance_1m` widens `users.token_balance_milli` to BIGINT and raises wallets to
   1,000,000 tokens. Older code reads the balance unchanged but charges 0 to 1 token per answer and shows
   "of 100 left"; its refill would reset balances to 100. Running `alembic downgrade 0026_knowledge_intelligence`
   caps balances at 100 tokens and restores INTEGER (lossy for balances); it also drops
   `messages.tokens_charged`, added by `0028_message_tokens_charged` (additive; older code ignores it).
   Migration `0029_generated_documents` only adds the `generated_documents` table (document previews);
   older code ignores it and generated-file downloads keep working. Its downgrade drops the table.
   Migration `0027_knowledge_discovery` adds the `knowledge_discovered_documents` table and the nullable
   `knowledge_sources.last_scan` column (automatic discovery); older code ignores both. Its downgrade drops them.
   `0029_merge_discovery_and_tokens` and `0030_merge_previews_discovery` only join migration branches and
   change no schema.
   Additive or not, an older image **does not start** on a newer schema revision: its start command runs
   `alembic upgrade head`, which fails on a revision it does not know.
4. After compatibility/security approval, start the exact previous release:

   ```bash
   bash scripts/rollback.sh --to <approved-previous-tag>
   ```

   It refuses (exit 21) when the image was overwritten or needs another schema revision, and verifies health and
   the smoke test. For a refused rollback see RUNBOOK.md, section 8.

   PostgreSQL/Redis stay on their current images. Database engine rollback is a separate
   approved recovery operation, not part of application rollback. Keep the same project,
   volumes, secrets, domain and embedding profile. Do not run
   `down -v`, re-embed documents, switch vector profiles or overwrite source documents.
5. Verify every service health state, TLS/cookies/CORS, existing chat reads, a new JSON
   and SSE turn, tenant boundaries, queued ingestion resumption and document download.
   Observe error/latency/queue metrics for the agreed soak window before reopening traffic.
6. If a data/schema recovery is needed, keep writes closed and restore into a **new**
   isolated database/storage location using the disaster recovery guide. Verify it and
   obtain approval before switching connections. Never restore over the live database
   or downgrade/delete existing vectors to get an old image to start.

`scripts/deploy.sh` restores the previous release automatically when a new one fails its health or smoke checks and
the schema is unchanged. After a migration it leaves the failed stack running, prints the backup and never restores
or downgrades a database. Rehearsed on 2026-12-29 in disposable stacks; a target-host rollback and
interrupted-generation recovery rehearsal remains a release gate until its observed result is recorded.
