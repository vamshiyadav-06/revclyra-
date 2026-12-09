# Production Readiness — Embedding and Retrieval Subsystem (Final Report)

**Date:** 2026-12-09. **Scope:** the embedding, retrieval and transaction-validation subsystem after remediation ([EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md](EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md)). This is **not** a whole-product verdict: the whole-product NO-GO gates of [PRODUCTION_VERIFICATION_2026-12-04.md](PRODUCTION_VERIFICATION_2026-12-04.md) still apply.

## 1. Verdict

**Ready for staging. Not yet production-ready.** The code-level findings are fixed and verified on isolated test databases. Production readiness still needs evidence this host could not produce:
- a Docker image build and start;
- resource certification on the real corpus;
- SME-reviewed accuracy data;
- the production KB checks.

No benchmark or test result in this report was produced on the production host or the production corpus.

## 2. Score (same criteria and weights as the audit, §16)

| Criterion | Weight | Audit (2026-12-08) | Now | Basis |
|---|---|---|---|---|
| Model identity, pinning, integrity | 10 | 6 | **8** | Both models pinned; committed SHA-256 manifests; integrity check before every load, for PyTorch and ONNX; canonical ids. **Minus:** BGE-M3 still uses `pytorch_model.bin` (pickle); the bake step was not exercised by a real build. |
| Offline availability | 10 | 8 | **8** | Unchanged design. The bake now keeps only manifest files. Cross-encoder still not baked (status visible). Build not verified. |
| Vector compatibility and provenance | 15 | 11 | **13** | Canonical id plus alias matching everywhere, incl. pgvector SQL; coverage visible; ONNX parity proven; no re-embedding needed. **Minus:** core and message rows still carry no revision column. |
| Failure handling and fallbacks | 15 | 10 | **13** | FastEmbed removed; explicit runtimes; gate fails loudly; RFP degraded mode flagged and counted; bounded queue and timeouts; invalid HNSW index refused. **Minus:** the chat wording for an overload was not checked end to end. |
| Performance and concurrency | 15 | 6 | **10** | Scheduler gives about 13–14 QPS BGE-M3 at 16–32 concurrent (from about 5); ONNX FP32 is 3.6× faster for queries, opt-in; pgvector HNSW stays at 24 ms p50 on the dense step at 50k. **Minus:** laptop-only numbers. |
| Resource sizing | 10 | 4 | **5** | Measured per runtime and backend; pgvector cuts API RSS by about 790 MB at 50k; shm and sizing documented. **Not certified** on the production corpus or host; limits unchanged. |
| Observability and readiness | 10 | 5 | **9** | `/health/ready` (models, index, HNSW); admin page shows runtime, revision, integrity, coverage, degraded counters and cross-encoder state; effective thresholds via API. |
| Retrieval-quality evidence | 15 | 5 | **9** | 44-case dev/held-out set with verified purposes; mode, threshold and guard evaluations; KB audit tool. **Minus:** not SME-reviewed; 746-chunk stand-in corpus; BGE-M3 guard eval not repeated after the change. |
| **Total** | **100** | **55** | **75** | |

These criteria score the subsystem's engineering state. Unit tests alone did not set any score: each point above rests on a measurement or a test against real PostgreSQL and real models, as cited.

## 3. Verification performed (2026-12-09)

| Check | Result |
|---|---|
| Backend suite (project `.venv`, CI marker filter `not live and not external_corpus`, isolated `revclyra_emb_test`) | see §3.1 |
| Focused: pgvector (12, real PostgreSQL 16 + pgvector 0.8.7), guard (16), KB audit (2), thresholds (13), validator/guard/grounding files (472 passed, 5 skipped) | all pass |
| Frontend (`npm test`, tsc) | 72 files / **480 passed**; tsc 0 errors; build passed earlier in the session (no frontend change since) |
| Migration | empty database → `0025_user_mfa` (head), no errors (`revclyra_emb_pgvbench_test`). No new migration in this change set. |
| Dependency audit | `pip-audit 2.10.0 --strict` over all 123 locked backend releases (CI method): **no known vulnerabilities**. `npm audit`: **0 vulnerabilities**. No dependency file changed. |
| Retrieval accuracy | [SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md](SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md): BGE-M3 production order hit@1 0.861, MRR@10 0.906; exact-identifier hit@1 1.0; pgvector backends identical to memory |
| Runtime parity and speed | [EMBEDDING_RUNTIME_BENCHMARKS.md](EMBEDDING_RUNTIME_BENCHMARKS.md) |
| pgvector scale | [PGVECTOR_RETRIEVAL_MIGRATION.md](PGVECTOR_RETRIEVAL_MIGRATION.md) |
| **Not run** | Docker image build/start; Trivy or other image scans; load test of the full HTTP stack; crash and recovery drills; production-host benchmarks; production-KB evaluation; SME review; gitleaks/secret scan of the new files |

### 3.1 Full backend suite

**2,685 passed, 11 skipped, 8 deselected, 0 failed (295.6 s)**: `.venv` Python 3.12.10, `-m "not live and not external_corpus"` (the CI filter), isolated `revclyra_emb_test`. The baseline at HEAD `622422b` in a clean worktree was 2,597 passed / 11 skipped, so this change set adds 88 tests and breaks none.

**Earlier full run.** The first full run after the last code changes found 5 failures:
- three env-template coverage tests (the new `POSTGRES_SHM_SIZE` compose variable was missing from `.env.example` and `.env.production.example`);
- one cache-validation regression: a cache without a recorded backend was forced to rebuild, adding a `COUNT(*)` to warm requests;
- one `external_corpus` test that needs the private corpus, because that run omitted the CI marker filter.

The first two were fixed in code; the third was an invocation error. The re-run above is the result.

## 4. Blockers before production

1. **Docker build and staging start** with `RAG_DENSE_EMBEDDING_PROFILE=bge_m3` (checklist in [PRODUCTION_EMBEDDING_DEPLOYMENT.md](PRODUCTION_EMBEDDING_DEPLOYMENT.md) §6).
2. **Resource certification:** measured peak RSS of backend and worker with the real corpus; set `BACKEND_MEMORY` and `INGEST_WORKER_MEMORY` (and `POSTGRES_MEMORY`/`POSTGRES_SHM_SIZE` if using pgvector).
3. **Production database read-only checks** (audit §6 SQL), sidecar coverage, and `audit_kb_identifiers` on the production KB.
4. **SME review** of the T-code table and the 44 labels; fix the KB row that lists COMM_PRODUCT as a T-code.
5. The whole-product gates of 2026-12-04 (vulnerability acceptance, secret triage, host/TLS/egress, load, DR, alerting).

## 5. Dedicated embedding service: evaluated, deferred

| | In-process (now) | Dedicated service (e.g. internal ST/ONNX service or TEI) |
|---|---|---|
| Model copies | API + worker each load their models (about 2.3 GB BGE-M3 each with PyTorch) | One per service replica |
| Concurrency | Scheduler micro-batches within a process: about 13 QPS (PyTorch) or about 16 QPS (ONNX) measured | Central batching across all API replicas |
| New failure surface | none | network hop, service health, version skew between model and stored vectors, auth between services |
| Effort | done | new service, deployment, readiness and provenance plumbing |

**Decision: deferred.** At the current single-API-process deployment (2026-12-04 guidance: "keep one API process"), the scheduler already removes the serialisation bottleneck (H-1). A service adds operational surface without a measured need. **Revisit when** more than one API replica is required, or sustained query load exceeds about 10 QPS, or worker plus API memory is the binding constraint. The service must then carry the same profile, revision, runtime and integrity contract (`embedding_runtime.py`), so stored vectors stay valid.

## 6. Commands

```bash
# Backend tests (isolated *_test database only)
python -m pytest backend/tests -m "not live and not external_corpus"
# Frontend
cd frontend && npm test && npx tsc --noEmit -p . && npm run build
# Accuracy and guard evaluation (read-only; DATABASE_URL = a copy of the KB)
python -m backend.evaluation.run_identifier_retrieval_eval --profile bge_m3 --output eval.json
python -m backend.evaluation.run_transaction_guard_eval --profile bge_m3 --evidence-cache evidence.json --output guard.json
# KB integrity (read-only)
python -m backend.scripts.audit_kb_identifiers --output kb-audit.json
# Runtime parity / speed, pgvector, backfill: see the linked documents §6 / §5 / §3
# Dependency audit (CI method)
python scripts/security/audit_requirements.py backend/requirements.lock audit.txt
python -m pip_audit --disable-pip --no-deps --strict -r audit.txt
```

## 7. Environment notes from this session (not product issues)

- **C: drive full during testing.** The Windows pagefile grew to 14.2 GB under memory pressure and filled C:. This caused one transient tokenizer failure and one segfault in evaluation processes, then a Docker Desktop crash. The affected runs were repeated or replaced: the guard before/after comparison used MiniLM evidence instead of BGE-M3. No result from a failed run is reported.
- **Docker Desktop was restarted after the crash.** Only this session's isolated container `revclyra-emb-hardening-pg` was started again. The unrelated container `sweet_hertz` was running before the crash and was **not** restarted.
- **System Python 3.14.** It has different package versions (torch 2.14, ST 6.0.1). It ran the pgvector evaluation, the guard evaluations and the pgvector benchmark. The pgvector evaluation reproduced the `.venv` metrics exactly. All test results in §3 come from the project `.venv`.
