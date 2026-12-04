# Audit report: revclyra- (Clyptus.AI SAP BRIM Knowledge Assistant)

- Audit date: 2026-12-05
- Commit audited: `973347e` (branch `main`, clean working tree)
- Mode: read-only. No file was changed except this new report. Nothing was deployed, migrated or started.
- Line numbers refer to commit `973347e`.

---

## 1. What this project is

**This is not an SAP BRIM implementation.** It contains no ABAP, no CAP (Node.js or Java), no Fiori/UI5, no CPI
integration flows, and no connection to an SAP system.

It is a **retrieval-augmented generation (RAG) assistant that answers questions about SAP BRIM**. It indexes SAP
documentation and answers questions about SOM, CI, CC and FI-CA. The BRIM components appear only as *topics* in
the documentation and prompts, not as integrated systems.

| Item | Finding |
| --- | --- |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic (25 migrations), Uvicorn (1 worker) |
| Frontend | React 19, TypeScript, Vite, Tailwind; served by Caddy 2.11.9 with automatic HTTPS |
| Database | PostgreSQL 16 + pgvector 0.8.7 |
| Cache | Redis 8 (rate limits and login lockout only) |
| Worker | Separate ingestion worker (same image), leased DB queue |
| External services | LLM APIs (Groq, Google Gemini, OpenRouter), Tavily web search, Hugging Face (build time only) |
| Deployment | Docker Compose (`docker-compose.prod.yml`), `scripts/production/deploy.sh`, `backup.sh` |
| CI | GitHub Actions `.github/workflows/ci.yml`: backend tests, frontend tests/build, dependency audit, compose validation. CI does not build images or deploy. |
| Size | 809 tracked files; about 35k lines of backend Python; 1,875 backend test functions in 171 files; 71 frontend test files |

**Consequence for this audit.** Several checks in the brief are SAP-billing checks: duplicate invoices, billing
runs stopped half-way, and currency rounding. They have no direct target here. I mapped them to the closest real
equivalents:

- "Billing" → the per-user **token wallet** that meters LLM usage (`services/token_wallet.py`,
  `services/token_meter.py`).
- "Billing run interrupted" → interrupted **ingestion jobs** and **RFP generation runs**.
- "Integration retries" → LLM provider calls, Tavily search, and outbound HTTP.

There is no currency handling in the code. Token balances are integers in thousandths, so no float rounding drift.

**Prior work.** The repository holds earlier audit and readiness reports (`docs/PRODUCTION_READINESS_REVIEW_2026-12-04.md`,
`docs/PRODUCTION_VERIFICATION_2026-12-04.md`). The latest one states **NO-GO for production**. I did not rely on
those reports. I re-checked the code independently. Where I repeat a prior claim I did not verify, I say so.

---

## 2. Method

1. Read `AGENTS.md`, `docs/engineering-memory/NEXT_SESSION.md`, `README.md`, the CI file, the compose files,
   the Dockerfiles and the deploy/backup scripts.
2. Reviewed the code in four areas in parallel: authentication/authorization; injection, secrets and transport;
   token metering and job idempotency; performance, code quality and deployment.
3. Re-read the code myself for every High finding and for the key Medium findings. These are marked
   **(re-verified)**.
4. Ran dependency audits (results in section 4).

I did **not** run the test suites (see section 10).

---

## 3. Findings

Format per finding: location, severity, type, why, trigger, impact, fix.

### 3.1 Security

#### SEC-01: Anyone can lock any account permanently, including the super-admin (re-verified)
- **Where:** `backend/app/api/auth.py:87-100` (`_record_login_failure`), `auth.py:74-77` (`_guard_login`); `backend/app/config.py:94` (`LOGIN_MAX_FAILURES=5`).
- **Severity:** High. **Type:** Confirmed problem.
- **Why:** After 5 wrong passwords, `login_locked_at` is set in the database. The lock never expires. Login then
  returns 423 before the password is checked. Only an admin-issued unlock key clears it. The only control in front of it is a
  per-IP rate limit.
- **Trigger:** An anonymous attacker sends 5 bad passwords for the super-admin e-mail, or for every known user.
  Using several IPs makes it faster.
- **Impact:** Targeted, permanent denial of service. If all admins are locked, recovery needs a script on the server
  (`set_admin_password.py`). The permanent 423 also reveals which e-mails have accounts.
- **Fix:** Use a time-limited lock with backoff, or a progressive delay. Count failures per (e-mail, IP). Give the break-glass admin a
  self-recovery path, for example `seed_super_admin` clearing the lock.

#### SEC-02: `/api/rag/query` sends retrieval metadata to regular users (re-verified)
- **Where:** `backend/app/api/rag.py:160-169`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** The non-admin branch returns `source_type`, `grounding_score`, `verification_status` and
  `external_search_used`. Every other answer path hides these for non-admins (`messages.py:285-287`,
  `services/public_payload.py`). The project rule says regular users must never see scores or retrieval details.
- **Trigger:** Any signed-in user calls `POST /api/rag/query`.
- **Impact:** Internal scoring and source data reaches users. It breaks a stated product rule.
- **Fix:** Return only `answer`, `follow_up_questions`, `chat_id`, `message_id`. Add a regression test.

#### SEC-03: Parser sandbox still allows signals to other processes
- **Where:** `backend/app/services/linux_parser_sandbox.py:92-117` (re-verified).
- **Severity:** Medium. **Type:** Possible risk.
- **Why:** The seccomp filter is a denylist with default ALLOW. `kill` is denied, but `tkill`, `tgkill`,
  `rt_sigqueueinfo` and `rt_tgsigqueueinfo` are not. The parser child runs with the same UID in the same container
  as the API or worker. Landlock ABI 3 does not restrict signals.
- **Trigger:** A crafted upload exploits a memory bug in a native parser (PyMuPDF, lxml, Pillow). Chat document
  extraction is open to any signed-in user.
- **Impact:** The compromised child can kill or stop the API process (denial of service). Files and network stay
  contained.
- **Fix:** Deny the `tkill`/`tgkill`/`rt_*sigqueueinfo` family. Better: an allowlist profile, or a separate UID for
  the parser.

#### SEC-04: Admin MFA is optional, and `X-Admin-Key` bypasses user identity and MFA
- **Where:** `backend/app/security/auth.py:301` (`get_current_admin_user` checks only `is_admin`), `auth.py:313-325` (`resolve_admin_key_or_user`).
- **Severity:** Medium. **Type:** Possible risk (depends on configuration).
- **Why:** Nothing forces admins to enroll MFA. A valid `ADMIN_API_KEY` allows document upload, delete, ACL change
  and ingest, with no user and no MFA.
- **Trigger:** A phished admin password, or a leaked admin key.
- **Impact:** Full control of the knowledge base and its access groups.
- **Fix:** Require MFA for `is_admin` accounts. Leave `ADMIN_API_KEY` empty in production, or limit it to the ingest route.

#### SEC-05: Production protections can be switched off silently by `.env`
- **Where:** `docker-compose.prod.yml:114` and `:165` (`ENVIRONMENT: "${ENVIRONMENT:-production}"`) (re-verified); `backend/app/config.py:509`.
- **Severity:** Medium. **Type:** Possible risk.
- **Why:** All production guards depend on `ENVIRONMENT=production`. These include HTTPS enforcement, the parser
  sandbox requirement, the outbound proxy requirement, the Secure cookie flag, hidden API docs and the origin
  checks. If `.env` sets another value, the prod compose file accepts it.
- **Trigger:** An operator copies a staging `.env` to the production host.
- **Impact:** Production runs with dev-level security and nothing warns.
- **Fix:** Hard-code `ENVIRONMENT: production` in `docker-compose.prod.yml`.

#### SEC-06: Git history contains licensed course PDFs; credential-history triage is open
- **Where:** History commits `7cc0747` (added) and `da19fcb` (removed); `HUMAN_ACTIONS.md:21-50` describes the pending history rewrite.
- **Severity:** Medium. **Type:** Confirmed (PDFs in history). Possible risk (credentials).
- **Why:** Deleted files stay recoverable from any clone. A regex scan of this repository's text diffs found no
  provider key patterns. The previous session's report says a gitleaks run produced 396 candidate matches awaiting
  owner triage. I did not re-run gitleaks.
- **Trigger:** The remote (`github.com/vamshiyadav-06/revclyra-`) is or becomes shared or public.
- **Impact:** Licensing exposure. Possible credential exposure if any candidate is real.
- **Fix:** The owner triages the gitleaks candidates and rotates any real credential. Then run `git filter-repo` as
  `HUMAN_ACTIONS.md` describes, if the remote is shared.

#### SEC-07: Account export redacts less than the chat view
- **Where:** `backend/app/api/auth.py:457`.
- **Severity:** Low. **Type:** Confirmed problem.
- **Why:** The export uses `strip_markers` (removes `[E#]` markers only). The chat view uses `public_answer`, which
  also removes internal file names and server paths.
- **Trigger:** A regular user calls `GET /api/auth/me/export`.
- **Impact:** Internal corpus file names and paths can reach regular users.
- **Fix:** Use `public_answer(...)` with the message citations.

#### SEC-08: LLM SDK clients bypass the outbound proxy
- **Where:** `backend/app/services/provider_clients.py:13-24`; `docker-compose.prod.yml:252-256` (the `internal` network allows direct egress).
- **Severity:** Low. **Type:** Confirmed problem.
- **Why:** `SSRF_REQUIRE_PROXY` is applied only in `security/safe_http.py`. The Groq, OpenAI/OpenRouter, Gemini and
  Tavily SDKs connect directly.
- **Trigger:** Any future code that calls the internet directly.
- **Impact:** The egress allowlist is not enforced at the network layer.
- **Fix:** Give the backend no direct egress. Pass a proxied `httpx.Client` to each SDK.

#### SEC-09: Smaller authentication gaps
All Low. All Confirmed, except where marked.
- `backend/app/api/auth.py:206-210`, `api/organisations.py:623`: Registration and org member creation show whether an e-mail exists.
  Fix: generic response.
- `backend/app/api/auth.py:522-551`: Account deletion does not ask for the password or MFA again. A stolen 15-minute
  access token can delete an account. Fix: require re-authentication.
- `backend/app/api/shared.py:14` (re-verified): Public share links stay readable after the owner is deactivated or
  the organisation is suspended. Fix: check the owner's status, or revoke the links on deactivation.
- `backend/app/security/auth.py:209-214`: A rotated refresh token can mint more tokens during the 30 s grace window.
  This is a Possible risk; the token is an HttpOnly, SameSite=Strict cookie. Fix: allow one sibling only.
- `backend/app/security/mfa.py:80`: Wrong MFA codes are only rate-limited (5 per 5 min). They never count toward a
  lock. Possible risk. Fix: lock or alert after N failures.
- `backend/app/api/messages.py:1162`: The `save-partial` one-time check calls the Redis backend directly. If Redis is
  down, it returns 500 instead of failing in a controlled way. Fix: use the fail-closed wrapper.

#### SEC-10: Smaller hardening gaps in input handling
All Low.
- `backend/app/security/url_policy.py:45-55`: The SSRF filter accepts NAT64 (`64:ff9b::/96`) and IPv4-compatible IPv6
  addresses. Possible risk: an attacker would need to control an allowlisted SAP or GitHub domain.
- `backend/app/security/url_policy.py:100-102`: DNS is resolved before the host allowlist is checked. Users can make
  the server resolve attacker domains. Fix: check the allowlist first.
- `backend/app/services/url_reader.py:114`, `security/safe_http.py:177-181`: The gzip response is decoded before the
  size check. One chunk can expand to tens of MB. Possible risk. Fix: `Accept-Encoding: identity`.
- `frontend/src/services/api.ts:27-39`: The access token is stored in `localStorage`. Mitigations exist: 15-minute
  lifetime, strict CSP, markdown rendered with `skipHtml`.
- `backend/app/config.py:172`: Malware scanning is off by default and not required in production. When the scanner
  is enabled but down, every upload is copied into quarantine, which can fill the disk (`security/uploads.py:94-98`).
- `backend/app/api/chats.py:174`: The raw file name and exception text are logged. This breaks the repo's own log
  redaction pattern.
- `backend/app/api/chats.py:77`: Chat title search does not escape `%`/`_`. This is not SQL injection: the query is parameterized and
  scoped to the user's own chats.

### 3.2 Dependencies

#### DEP-01: No known vulnerable Python or npm dependencies
- **Severity:** none (informational). **Type:** Confirmed by tool run.
- Backend production lock (`backend/requirements.lock`, 123 packages, hashed): `pip-audit 2.10.0`, strict mode.
  Result: **No known vulnerabilities, 0 skipped.**
- Backend test lock (`backend/requirements-test.lock`: iniconfig, pluggy, pytest): **No known vulnerabilities.**
- Frontend (`frontend/package-lock.json`, 245 packages including dev): `npm audit`. Result: **0 vulnerabilities**
  at every severity.
- Stale file `requirements-current-backup.txt` (UTF-16 freeze, not used by build): **No known vulnerabilities.**

#### DEP-02: Container OS-level vulnerabilities not re-checked
- **Severity:** Medium. **Type:** Possible risk (not verified by me).
- **Why:** The previous session reported a local Trivy scan. It found 0 critical and 48 high on the backend image
  (mostly OS packages with no fix), 3 critical and 91 high on the PostgreSQL image, and 0 critical and 2 high on
  Caddy. Docker is not installed on this audit machine, so I could not rebuild or rescan the images.
- **Fix:** Rebuild the images on the build host, scan them with Trivy (offline), and record an accept/remediate
  decision for each critical/high.

#### DEP-03: Deprecated Gemini SDK
- **Where:** `backend/app/services/llm_service.py:1623` uses `google.generativeai`.
- **Severity:** Low. **Type:** Confirmed.
- **Why:** Google has deprecated this package in favour of `google-genai`. Future fixes may not reach it.
- **Fix:** Plan a migration to `google-genai`.

### 3.3 Billing correctness and reliability (token wallet, jobs, integrations)

How charging works today: there is no up-front reservation. A request needs `balance > 0`
(`api/messages.py:184-187`). The answer runs. Then the cost is subtracted with
`GREATEST(balance - cost, 0)` (`services/token_wallet.py:47-52`). The cost is estimated from character counts
(about 4 characters per token). Provider-reported usage is not used. Any answer costs between 0.01 and 1.00 token
(`token_wallet.py:32-36`). Only individual, non-admin accounts are metered.

#### BIL-01: RFP generation has no balance check and costs at most 1 token per run (re-verified)
- **Where:** `backend/app/api/document_discovery.py:493-515` (no `_require_tokens` anywhere in the file); `services/token_wallet.py:36` (cap at 1.000).
- **Severity:** High when `DOCUMENT_DISCOVERY_ENABLED=True`. The default is `False` (`config.py:298`). **Type:** Confirmed problem.
- **Why:** An RFP runs a full RAG pipeline for every section, plus quality-review passes. The whole run is charged
  once, and the 1-token cap applies.
- **Trigger:** A user with zero balance calls `POST /api/.../{session_id}/generate`.
- **Impact:** Unlimited LLM, Tavily and embedding cost for free.
- **Fix:** Call `_require_tokens` in all generation endpoints. Charge per section, or lift the cap for RFP runs.

#### BIL-02: RFP run stays stuck in "generating" after a crash or redeploy (re-verified)
- **Where:** `backend/app/services/rfp_generation_service.py:1191-1206` (cleanup only in `finally`); `api/document_discovery.py:411` and `:423`.
- **Severity:** Medium (feature off by default). **Type:** Confirmed problem.
- **Why:** The `finally` block resets the state only in a live process. A kill, OOM or redeploy leaves
  `state="generating"`. New runs are then refused with "already in progress". Cancel sets `cancelled`, but
  `revise` does not accept `cancelled`. There is no heartbeat or stale-run sweep.
- **Trigger:** Deploying while an RFP is generating.
- **Impact:** The user's approved RFP session can no longer be used.
- **Fix:** Store `started_at` and a heartbeat. Treat a stale "generating" run as `generation_failed`.

#### BIL-03: Disconnecting from a stream makes the answer free
- **Where:** `backend/app/api/rag.py:216-243` (`/rag/query/stream` is not detached); `api/document_discovery.py:468-482` (RFP charges only on `done`); `rfp_generation_service.py:979-980` (retry skips completed sections).
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** The charge happens only when the stream reaches `done`. These streams stop when the client disconnects.
  For RFP, the retry then resumes from the completed sections, so each disconnect gives free sections.
- **Trigger:** The user closes the tab just before the end, then retries.
- **Impact:** Model cost without a charge. On `/rag/query/stream` the answer is also not saved.
- **Fix:** Run these streams detached, like `messages.py:1405`, and charge on completion. For RFP, charge per completed section.

#### BIL-04: Several model calls are never metered
- **Where:** `backend/app/api/messages.py:1251`, `:1283`, `:1465`, `:1543`; `api/document_discovery.py:734`; `services/token_meter.py:166` with `rag_stages/deadline.py:143`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** The meter is only active while the answer generator yields. These run outside it: question translation,
  answer translation, Sprint verification, and RFP questionnaire analysis. Parallel stage threads also share one
  `stage_prompt` slot, so parallel calls overwrite each other. The 4-characters-per-token estimate undercounts
  CJK text several times.
- **Trigger:** Any non-English question.
- **Impact:** Users are under-charged. Cost reports are wrong.
- **Fix:** Wrap these calls in `metered_call`. Use provider-reported usage when available.

#### BIL-05: Sending a message has no idempotency key
- **Where:** `backend/app/api/messages.py:752-790`, `:380`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** Every POST inserts a new user message. A repeated identical text is treated as a regeneration and
  charged again. This is the "job runs twice" case for this system.
- **Trigger:** A proxy or network retry, or a double click.
- **Impact:** Duplicate turns and a double charge.
- **Fix:** Accept an `Idempotency-Key` header. Store it with a unique index on `(chat_id, key)`. Return the existing
  result on a repeat.

#### BIL-06: Concurrent requests can overdraw the wallet
- **Where:** `backend/app/services/token_wallet.py:43-52`; `api/messages.py:184-187`; `config.py:35` (`MAX_CONCURRENT_ANSWERS_PER_USER=3`).
- **Severity:** Low. **Type:** Confirmed problem.
- **Why:** The balance check and the charge are separate steps without a lock. The clamp at 0 silently forgives the
  overdraft.
- **Trigger:** A user with 0.01 tokens starts 3 answers at once.
- **Impact:** A bounded free overrun per refill period.
- **Fix:** Reserve atomically (`UPDATE ... WHERE balance >= :max RETURNING`), then refund the difference.

#### BIL-07: Answer save and charge are separate commits; charge errors are swallowed
- **Where:** `backend/app/api/messages.py:851-872`, `:1333-1373`, `:197-202`.
- **Severity:** Low. **Type:** Confirmed problem.
- **Why:** The message is committed first. The charge follows. A failure in the charge is logged and ignored.
- **Trigger:** A crash or DB error between the two commits.
- **Impact:** A saved, uncharged answer. Nothing reconciles it later.
- **Fix:** Charge in the same transaction, or add a `charged_at` column and a reconciliation job.

#### BIL-08: Stop button and multi-process cancellation
- **Where:** `backend/app/api/messages.py:1161`, `:1316`, `:1610`; `services/detached_stream.py:9-13`.
- **Severity:** Low. **Type:** Confirmed problem.
- **Why:** Pressing Stop cancels before `done`, so a mostly generated answer is free. Cancellation lives in one
  process's memory. In the Sprint path, a completed answer is inserted as a new row next to the partial one.
- **Trigger:** The user presses Stop near the end of an answer. With more than one API process, the Stop request
  can also reach a different process from the one generating.
- **Impact:** Lost revenue on near-complete answers. With several processes, duplicate answers can appear in the
  chat.
- **Fix:** Charge the metered usage in `finally` when cancelled. Reuse the partial row in the Sprint path. Store
  cancellations in Redis or the DB before scaling out.

#### BIL-09: RFP cancel does not stop the run
- **Where:** `backend/app/api/document_discovery.py:517-527`; `rfp_generation_service.py:1155`.
- **Severity:** Medium (feature off by default). **Type:** Confirmed problem.
- **Why:** Cancel only changes the row status. The running generator keeps spending and later sets
  `status="completed"` without re-checking.
- **Trigger:** The user presses Cancel during a run.
- **Impact:** Continued cost. A "cancelled" session becomes "completed" and can coexist with a newer active session.
- **Fix:** Re-read the row `FOR UPDATE` before each section and before the final commit, and abort if it was cancelled.

#### REL-01: A Tavily failure is cached as "no results" for one hour
- **Where:** `backend/app/services/web_search_service.py:252-254`, `:305-309`, `:29`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** An exception becomes an empty result list. That empty list is cached for 3,600 s. The cache has no size limit.
- **Trigger:** A 10-second Tavily outage.
- **Impact:** For one hour, that question gets no web evidence. Users get "insufficient evidence" answers.
- **Fix:** Do not cache errors. Use a short TTL for empty results. Use a bounded LRU cache.

#### REL-02: Admin "ingest all" can run alongside the queue and duplicate chunks
- **Where:** `backend/app/api/admin.py:118-129`; `ingestion/ingest.py:296-333`; `ingestion/executor.py:497-504`; `models/chunk.py:31-37`.
- **Severity:** Medium. **Type:** Possible risk.
- **Why:** The admin path deletes and re-inserts a document's chunks without the queue's lock. Two overlapping
  transactions under READ COMMITTED can each keep their own inserts. There is no
  `UNIQUE(document_id, chunk_index)` to stop it.
- **Trigger:** An admin clicks "ingest" twice, or while the worker processes uploads.
- **Impact:** Duplicate chunks. Retrieval returns repeated evidence. The index grows.
- **Fix:** Route the admin endpoint through the queue, or take `pg_advisory_xact_lock` per document. Add the unique index.

#### REL-03: Account deletion removes files before the DB commit
- **Where:** `backend/app/api/auth.py:544-546`.
- **Severity:** Low. **Type:** Confirmed problem.
- **Why:** Files are deleted first. If the commit then fails, the account remains with broken file links.
- **Fix:** Commit first, then delete the files with a retryable cleanup.

**Checked and OK:**
- Token refill is idempotent across processes: it uses a conditional UPDATE that sets an absolute value.
- Provider SDK retries are off. Every call has a timeout and a cooldown/circuit breaker. A failed stream is not
  replayed on another provider, so output is never duplicated.
- The ingestion queue uses `FOR UPDATE SKIP LOCKED`, leases, heartbeats and owner fencing. It resumes from
  checkpoints and stops at `max_attempts`. A partial unique index allows one open task per document.
- Promotion of staged chunks is a single transaction.

### 3.4 Performance and scalability

#### PERF-01: The retrieval index keeps the whole corpus in each API process's memory (re-verified)
- **Where:** `backend/app/services/retrieval_service.py:299` (`db.query(DocumentChunk)...all()`), `:337-371`, `:428`; refresh `:175-213`, `:278-286`.
- **Severity:** High. **Type:** Possible risk (depends on corpus size, which I do not know).
- **Why:** Every chunk is loaded with its text, embedding, lower-case copy and a per-chunk term `Counter`. A refresh
  builds the new index while the old one is live, so peak memory doubles. The backend memory limit is 3 GB
  (`docker-compose.prod.yml`). The memory per chunk is an estimate (roughly 15–25 KB); I did not measure it.
- **Trigger:** A large corpus (order of 100k chunks), or a refresh while the index is large.
- **Impact:** The backend is OOM-killed, or stalls.
- **Fix:** Query pgvector and PostgreSQL full-text search in the database. At minimum, stream rows (`yield_per`),
  drop duplicate text copies, and set a memory budget.

#### PERF-02: Bulk ingestion triggers repeated full index rebuilds in the API process
- **Where:** `backend/app/services/retrieval_service.py:259-292`, `:45`; `config.py:270` (about 10 s per rebuild for 31k chunks).
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** Each batch from the worker changes the corpus signature. Every change starts a full rebuild in the API
  process, every 15–30 s.
- **Trigger:** "Process all" on a large folder.
- **Impact:** CPU and GIL contention. Chat latency rises for hours.
- **Fix:** Incremental updates, a longer debounce, or a rebuild in a separate process.

#### PERF-03: Conversation recall loads every message the user has
- **Where:** `backend/app/services/conversation_memory_service.py:341`, `:395`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** An unbounded `.all()` loads full rows with embeddings. Similarity is computed with a Python dot product
  per message.
- **Trigger:** A heavy user asks "what did we discuss earlier?".
- **Impact:** Seconds of latency and a memory spike.
- **Fix:** Use a pgvector `<=>` query with `LIMIT`.

#### PERF-04: Chat message listing has N+1 queries and no pagination
- **Where:** `backend/app/api/messages.py:215-305`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** Each message lazy-loads citations, web sources, images and attachments, so up to 4 queries per message.
  All messages are returned at once.
- **Trigger:** Opening a long chat.
- **Fix:** `selectinload` for the four relationships. Add cursor pagination.

#### PERF-05: The admin document list re-hashes the whole knowledge base on the request thread
- **Where:** `backend/app/services/document_processing_service.py:266-283`, `:365-366`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** Every 30 s the listing SHA-256-hashes every completed file in full, while it holds a DB connection.
- **Trigger:** The admin Documents page, which polls, on a multi-GB corpus.
- **Impact:** Seconds to minutes of I/O per request. Pool connections are held.
- **Fix:** Compare size and mtime first. Move the sync to a background job.

#### PERF-06: Access-group changes are invalidated only in the local process
- **Where:** `backend/app/api/documents.py:398-403` (re-verified); `services/detached_stream.py`; `security/ratelimit.py`.
- **Severity:** Medium. **Type:** Possible risk (today the API runs one process: `backend/Dockerfile:72`).
- **Why:** The retrieval index, answer limits, stream cancellation and caches are all per process. A change to a
  document's `allowed_groups` drops only the local index. The corpus signature does not change, so other
  processes keep the old groups.
- **Trigger:** Someone increases `--workers` or adds replicas.
- **Impact:** **Access-control leak:** users can get evidence from documents they lost access to. N copies of the
  index in memory.
- **Fix:** Keep one process (as documented), or broadcast invalidation (DB version column or Redis pub/sub) first.

#### PERF-07: Smaller performance items
All Low. All Confirmed.
- `backend/app/services/retrieval_service.py`, `database.py:110-120`: The pgvector HNSW indexes exist but no query
  uses them. Retrieval is brute-force NumPy. Every insert pays the index cost for nothing.
- `backend/app/models/user.py:47`, `models/chat.py:22`: Cascades lack `passive_deletes=True`. Deleting a chat or
  account loads the whole object tree.
- `api/admin_organisations.py:123-125`: N+1 per organisation, and the list is unpaginated. Also unbounded:
  `organisations.py:363-365`, `:605-609`, `:697-722`, `rag_inspect.py:101`, `projects.py:49`.
- `api/chats.py:166`: A blocking ClamAV call inside `async def`, when scanning is enabled. `api/documents.py:113`
  runs a synchronous DB lookup on the event loop.
- `refresh_tokens` and `audit_events` have no retention or purge job. Attachment purge is a manual script.
- PostgreSQL has no `shm_size` and no tuning in `docker-compose.prod.yml:29-58`. This is a Possible risk on
  parallel queries.

**Checked and OK:** indexes exist on all foreign keys and hot columns. The DB pool has timeouts. Capacity
bulkheads limit concurrent answers.

### 3.5 Code quality

#### QA-01: Migration baseline is built from live models
- **Where:** `backend/migrations/versions/0001_baseline.py:32` (`Base.metadata.create_all`).
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** A fresh install gets today's schema at revision 0001, but an upgraded install gets the old one plus
  migrations. The two can differ. Every later migration must be idempotent to cope. Downgrades of 0019–0025 drop
  tables, and the baseline downgrade raises.
- **Fix:** Freeze the baseline DDL as literal SQL. Test fresh install and upgrade in CI and compare the schemas.

#### QA-02: Very large functions with duplicated logic
- **Where:**
  - `backend/app/services/rag_service.py`: `_run_answer_pipeline` is about 580 lines, `stream_query` about 470,
    `process_query` about 370. The streaming and non-streaming paths overlap.
  - `api/messages.py`: two `event_stream` closures of about 230 and 190 lines.
  - The memory-intent logic is duplicated between `messages.py` and `rag_service.py:1600-1730`.
- **Severity:** Medium (maintainability). **Type:** Confirmed.
- **Why:** BIL-04 and BIL-08 are examples of bugs caused by divergent copies of the same flow.
- **Fix:** Extract shared stages. Do it gradually, behind the existing tests.

#### QA-03: Test gaps
- **Severity:** Medium. **Type:** Confirmed.
- **What is covered:** The backend suite is broad: 171 files and 1,875 tests.
- **Gaps:**
  - None of the findings above has a regression test. Examples: SEC-02, BIL-01, BIL-05.
  - No direct tests for `services/rfp_procurement.py`, `corpus/identifier_indexer.py` or `retrieval/repo_chunker.py`.
  - Frontend: `DocumentManagementPage` (1,363 lines) and `ChatPage` (816 lines) have no page-level tests.
  - E2E: only 2 Playwright specs, and no chat flow.
  - CI does not build the Docker images and runs no E2E.
- **Fix:** Add regression tests per fix. Add an image build and one chat E2E to CI.

#### QA-04: Dead and stale code
- **Severity:** Low. **Type:** Confirmed.
- **Where:**
  - `backend/app/services/grounded_generator_service.py` (418 lines): not imported by the app.
  - `backend/generate_sap_docs.py` and `backend/generate_brim_master_docs.py`: excluded from the image.
  - `requirements-current-backup.txt`: a stale UTF-16 freeze.
  - `output/pdf/*.pdf`.
  - Several root-level audit logs.
- **Also:** `CROSS_ENCODER_MODEL` loads with `local_files_only` (`rag_stages/cross_encoder.py:30`), but the model is
  not baked into the image. Turning on that flag in production would fail. Possible risk.
- **Fix:** Remove the unused files or archive them. Bake the cross-encoder model into the image, or block the flag in production.

### 3.6 Deployment readiness

#### OPS-01: Application rollback fails after any release that added a migration (re-verified)
- **Where:** `backend/Dockerfile:72`; `backend/app/database.py:171-183`; `scripts/production/deploy.sh:55`, `:64`; `docs/runbooks/PRODUCTION_ROLLBACK.md` step 4.
- **Severity:** High. **Type:** Confirmed problem.
- **Why:** The container runs `alembic upgrade head` before starting. An older image does not know the newer
  revision, so alembic fails. With migrations off, `init_db` raises `SchemaOutOfDateError` because
  `current != head`. The rollback command printed by `deploy.sh` and given in the runbook therefore crash-loops.
- **Trigger:** Rolling back from a release that contains migration `0025_user_mfa` (or any later one) to an image
  built before it.
- **Impact:** An outage during an incident. The only way back is a database restore, and there is no production
  restore script.
- **Fix:**
  - Let the app start when the DB is *ahead* of its head but the revision is a known descendant. Additive
    (expand/contract) migrations make this safe.
  - Or document rollback as "restore the pre-deploy backup + old tag", and script and rehearse it.

#### OPS-02: Backup and restore gaps
- **Where:** `scripts/production/backup.sh`, `restore-check.sh`, `install-backup-cron.sh:134-137`.
- **Severity:** High. **Type:** Confirmed problem.
- **Why:**
  - `.env` is not backed up. Losing `MFA_ENCRYPTION_KEY` locks out every MFA user.
  - The DB dump and the document archive are taken at different times, so they can be inconsistent.
  - `backup.sh` takes no lock, so the 02:00 cron run can overlap `deploy.sh`.
  - The off-host copy is optional (it only warns).
  - `restore-check.sh` is a rehearsal on the live Postgres container. There is no production restore script.
  - Values with `'` or `%` break the cron line.
- **Trigger:** Host loss or disk failure.
- **Impact:** Data loss, or an unrecoverable MFA store. Recovery time is unknown.
- **Fix:**
  - Back up the secrets separately and offline, to an escrow such as a password manager.
  - Make the off-host copy mandatory.
  - Add `flock`.
  - Quiesce writes during the backup, or take the files and the DB in one window.
  - Write and rehearse a production restore with an agreed RPO/RTO.
- **Checked and OK:** archives are encrypted (AES-256 + PBKDF2). An HMAC manifest is verified before decrypting.
  The key must live outside the backup directory.

#### OPS-03: Monitoring and alerting are missing
- **Where:** `backend/app/logging_config.py:10`; `frontend/Caddyfile` (no `log` directive); `backend/app/main.py:299-315` (`/health`).
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:**
  - No metrics, tracing or alerting.
  - Access logs are suppressed in both Uvicorn and Caddy.
  - `/health` checks only `SELECT 1` and Redis. It does not cover index readiness, the model or LLM reachability.
  - `restart: unless-stopped` does not restart an *unhealthy* container.
- **Trigger:** The LLM keys expire, or the index fails to load.
- **Impact:** Users see failures before operators do.
- **Fix:** Add an external uptime probe, access logs, basic metrics (Prometheus), and alert delivery.

#### OPS-04: Required outbound proxy is not supplied or pre-checked
- **Where:** `backend/app/config.py:525-536`; `.env.example` (`OUTBOUND_HTTP_PROXY_URL` empty); `scripts/production/validate_env.py`.
- **Severity:** Medium. **Type:** Confirmed problem.
- **Why:** Production refuses to start without `SSRF_REQUIRE_PROXY=True` and a valid proxy URL. The compose file
  contains no proxy service. `validate_env.py` does not check it, so the error appears only after the image build.
- **Fix:** Provide an egress proxy (for example Squid with an allowlist). Add the check to `validate_env.py`.

#### OPS-05: Host must be Linux with kernel ≥ 6.2
- **Where:** `backend/app/services/linux_parser_sandbox.py:28-45`.
- **Severity:** High for planning. **Type:** Confirmed requirement.
- **Why:**
  - Production requires Linux Landlock ABI ≥ 3 (kernel ≥ 6.2), libseccomp, and x86_64 or aarch64.
  - Without them, document parsing fails closed.
  - Debian 12 (6.1) and RHEL 9 (5.14) default kernels would fail. Ubuntu 24.04 works.
  - Docker's default seccomp profile must also allow the Landlock syscalls. I did not verify this.
- **Fix:** Choose a qualifying host. Run `preflight --check-parser` on it before go-live.

#### OPS-06: Secrets reach every app container through `env_file`
- **Where:** `docker-compose.prod.yml:108`, `:161`, `:79-80`.
- **Severity:** Low. **Type:** Confirmed.
- **Why:**
  - The ingest worker receives `JWT_SECRET`, `ADMIN_API_KEY`, `SUPER_ADMIN_PASSWORD` and the LLM keys, which it does not use.
  - All of them show in `docker inspect`.
  - The Redis password shows in the host process list.
- **Fix:** Use per-service variable allowlists, or Docker secrets files.

#### OPS-07: Smaller operational items
All Low. All Confirmed.
- Documents live inside the git checkout (`./knowledge_base` bind mount). `git clean -x` would delete them. Move
  them outside the repository.
- Each deploy builds new image tags. Nothing prunes old ones, so disk use grows.
- The Caddy container runs as root, although with `cap_drop ALL` + `NET_BIND_SERVICE`.
- Images are built on the production host. There is no registry, so the tested image is not the deployed image
  unless it is archived and promoted.

**Checked and OK:**
- Images are digest-pinned. Python installs are hash-locked.
- Every container drops capabilities and sets `no-new-privileges`.
- PostgreSQL and Redis are not published, and they sit on internal networks.
- Production config fails closed on weak or placeholder secrets.
- Migrations run under an advisory lock.
- `deploy.sh` takes a lock, refuses a dirty tree, runs preflight, takes a verified backup before replacing
  services, and never runs `down -v`.
- TLS is 1.2/1.3 only, with HSTS, CSP and frame-deny.

---

## 4. Dependency audit commands and results

These ran in an isolated virtual environment in a temporary folder. Nothing was installed into the project.

| Target | Tool | Result |
| --- | --- | --- |
| `backend/requirements.lock` (123 pkgs) | `pip-audit 2.10.0 --strict --no-deps` (input via `scripts/security/audit_requirements.py`) | 0 known vulnerabilities, 0 skipped |
| `backend/requirements-test.lock` (3 pkgs) | `pip-audit` | 0 known vulnerabilities |
| `requirements-current-backup.txt` (126 pkgs, unused) | `pip-audit` | 0 known vulnerabilities |
| `frontend/package-lock.json` (245 pkgs) | `npm audit` | 0 (info/low/moderate/high/critical) |
| Container images | Trivy | **Not run**: no Docker on this machine (see DEP-02) |

---

## 5. All findings sorted by severity

| # | ID | Title | Severity | Type |
| --- | --- | --- | --- | --- |
| 1 | OPS-01 | Rollback fails after any release with a migration | High | Confirmed |
| 2 | OPS-02 | Backup/restore gaps (no secrets backup, no prod restore, optional off-host) | High | Confirmed |
| 3 | SEC-01 | Anonymous permanent account lockout, incl. super-admin | High | Confirmed |
| 4 | BIL-01 | RFP generation: no balance check, max 1 token per run | High (if RFP enabled) | Confirmed |
| 5 | PERF-01 | Whole corpus held in API process memory | High | Possible risk |
| 6 | OPS-05 | Host must be Linux kernel ≥ 6.2 (Landlock) | High (planning) | Confirmed requirement |
| 7 | SEC-02 | `/rag/query` leaks scores/source metadata to users | Medium | Confirmed |
| 8 | SEC-03 | Parser seccomp allows `tkill`/`tgkill` | Medium | Possible risk |
| 9 | SEC-04 | Admin MFA optional; admin key bypasses identity | Medium | Possible risk |
| 10 | SEC-05 | `.env` can silently disable production guards | Medium | Possible risk |
| 11 | SEC-06 | Licensed PDFs in git history; secret triage open | Medium | Confirmed / Possible |
| 12 | DEP-02 | Container OS vulnerabilities not re-checked | Medium | Possible risk |
| 13 | BIL-02 | RFP stuck in "generating" after crash | Medium | Confirmed |
| 14 | BIL-03 | Disconnect makes streamed answers free | Medium | Confirmed |
| 15 | BIL-04 | Several model calls never metered | Medium | Confirmed |
| 16 | BIL-05 | No idempotency key on send (double charge on retry) | Medium | Confirmed |
| 17 | BIL-09 | RFP cancel does not stop the run | Medium | Confirmed |
| 18 | REL-01 | Tavily failure cached as empty for 1 h | Medium | Confirmed |
| 19 | REL-02 | Admin ingest + queue can duplicate chunks | Medium | Possible risk |
| 20 | PERF-02 | Full index rebuilds during bulk ingestion | Medium | Confirmed |
| 21 | PERF-03 | Conversation recall loads all user messages | Medium | Confirmed |
| 22 | PERF-04 | Message list N+1, no pagination | Medium | Confirmed |
| 23 | PERF-05 | Admin list re-hashes every file | Medium | Confirmed |
| 24 | PERF-06 | Per-process caches → access leak if scaled out | Medium | Possible risk |
| 25 | QA-01 | Baseline migration uses live models | Medium | Confirmed |
| 26 | QA-02 | Very large, duplicated functions | Medium | Confirmed |
| 27 | QA-03 | Test gaps; no image build/E2E in CI | Medium | Confirmed |
| 28 | OPS-03 | No monitoring, alerting or access logs | Medium | Confirmed |
| 29 | OPS-04 | Required egress proxy not supplied or pre-checked | Medium | Confirmed |
| 30 | SEC-07 | Account export redacts less | Low | Confirmed |
| 31 | SEC-08 | SDK clients bypass the outbound proxy | Low | Confirmed |
| 32 | SEC-09 | Smaller auth gaps (6 items) | Low | Confirmed / Possible |
| 33 | SEC-10 | Smaller input-handling gaps (7 items) | Low | Confirmed / Possible |
| 34 | DEP-03 | Deprecated Gemini SDK | Low | Confirmed |
| 35 | BIL-06 | Concurrent overdraw of wallet | Low | Confirmed |
| 36 | BIL-07 | Save and charge in separate commits | Low | Confirmed |
| 37 | BIL-08 | Stop = free answer; per-process cancellation | Low | Confirmed |
| 38 | REL-03 | Account deletion removes files before commit | Low | Confirmed |
| 39 | PERF-07 | Smaller performance items (6) | Low | Confirmed / Possible |
| 40 | QA-04 | Dead and stale code | Low | Confirmed |
| 41 | OPS-06 | Secrets passed to every container | Low | Confirmed |
| 42 | OPS-07 | Smaller operational items | Low | Confirmed |
| – | DEP-01 | No vulnerable Python/npm dependencies | None | Confirmed |

No Critical findings. No confirmed SQL injection, OS command injection, XSS, SSRF bypass, IDOR, missing route
authorization or hard-coded secret was found in the current tree.

---

## 6. Blockers before deployment

These must be fixed or explicitly accepted before go-live.

1. **OPS-05: Qualifying host.** Linux x86_64/aarch64, kernel ≥ 6.2, Docker Compose v2. Run `preflight --check-parser`
   on it.
2. **OPS-04: Egress proxy.** Provide `OUTBOUND_HTTP_PROXY_URL`. Without it, production refuses to start.
3. **OPS-01: Working rollback.** Either make the app tolerate a newer additive schema, or script and rehearse "restore
   backup + old tag". Do this before the first production release that adds a migration.
4. **OPS-02: Backups.** Mandatory off-host copy. Escrow the secrets (`MFA_ENCRYPTION_KEY`, `JWT_SECRET`, DB
   passwords). Run one rehearsed restore with an agreed RPO/RTO.
5. **SEC-01: Permanent lockout.** Change to a time-limited lock, or at least give the super-admin self-recovery.
   Without this, any anonymous person can lock the operator out.
6. **SEC-05: Hard-code `ENVIRONMENT: production`** in the prod compose file.
7. **SEC-06 / DEP-02: Owner decisions.** Triage the historical secret candidates and rotate real ones. Rescan the
   images and accept or remediate each critical/high.
8. **OPS-03: Minimum monitoring.** An external uptime probe on `https://<domain>/health` with alert delivery.
9. **If RFP generation will be enabled** (`DOCUMENT_DISCOVERY_ENABLED=True`): fix **BIL-01, BIL-02 and BIL-09**
   first. Otherwise keep it disabled.
10. **Keep a single API process** (`--workers 1`, one backend replica) until PERF-06 is fixed.

Strongly recommended, not blocking: SEC-02, SEC-04 (require admin MFA), BIL-03, BIL-04, BIL-05, REL-01.

---

## 7. Assumptions

- The goal is to deploy **this** application. There is no separate SAP BRIM codebase (ABAP, CAP, CPI) in this
  repository. If one exists elsewhere, it was not audited.
- "Billing" means the LLM token wallet. The wallet holds free usage tokens, not money. If the owner intends to sell
  tokens, the billing findings become more severe. BIL-05 and BIL-06 would then be High.
- Production will use `docker-compose.prod.yml` and `scripts/production/deploy.sh`, as documented.
- The audit is of commit `973347e`. Uncommitted work on other machines is not included.

## 8. What I could not check

- **Tests were not run.** This machine has no Python 3.12, no Docker CLI and no `node_modules`. Installing them
  would change the working tree, which Phase 1 forbids. Earlier sessions report passing suites, for example
  "2,552 passed" in `NEXT_SESSION.md`. I did not reproduce those results.
- **Container images** were not built or scanned (DEP-02).
- **Runtime behaviour:** load, memory per chunk, failover, TLS issuance. None of these was measured. PERF-01's
  memory figures are estimates.
- **Corpus size** and the expected user count are unknown, so the scalability severities are estimates.
- **Git history secrets:** I did not run gitleaks. A regex scan of text diffs found no provider key patterns.
- **The real deployment host:** kernel, Docker seccomp profile, firewall, DNS and egress are unknown.
- **External services:** LLM provider and Tavily quotas, terms and data-residency obligations were not reviewed.
- **Credential rotation** listed in `HUMAN_ACTIONS.md` cannot be confirmed from the code.
- `output/pdf/document-chunking-failure-report-2026-11-28.pdf` was not read.
