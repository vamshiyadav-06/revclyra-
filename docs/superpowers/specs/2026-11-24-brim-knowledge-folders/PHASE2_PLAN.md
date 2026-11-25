# BRIM Knowledge Coverage Engine: Phase 2 plan

Status: proposal for the owner. Nothing here is built. Phase 1 is described in `REPORT.md` and the design spec `../2026-11-24-brim-knowledge-folders-design.md`.

## Goal

Replace Phase 1's **Preliminary Topic Coverage** (keyword evidence against a hand-written checklist) with a **verified knowledge completeness assessment**:

- an official SAP BRIM topic taxonomy;
- per-topic requirements;
- evidence mapped to individual chunks;
- duplicates detected beyond identical files;
- release compatibility;
- human verification.

The preliminary metric stays available beside the verified one. Phase 2 never claims coverage that a person hasn't verified.

## What Phase 1 already provides (no rebuild needed)

| Phase 1 piece | How Phase 2 extends it |
|---|---|
| `document_categories` (one row per document, content identity, versions) | Unchanged. The classifier can be upgraded by bumping `CLASSIFIER_VERSION`; stale rows re-queue themselves. |
| `document_module_mappings` (primary and secondary modules) | Unchanged. Phase 2 topics can be filtered by module mapping. |
| `document_topic_evidence (document_id, topic_id, taxonomy_version, evidence_kind, matched_chunks, authoritative_chunks)` | Becomes an aggregate of chunk-level evidence. New `evidence_kind` values (`semantic`, `verified`) sit beside `keyword` without a schema change. |
| `TAXONOMY_VERSION`, stored on every row | Phase 2 taxonomies get new versions, so old evidence is never mixed with new. |
| Background worker, advisory locks, retries, GET endpoints that never classify | Reused for the heavier chunk-level jobs. |
| `documents.sap_release` (migration 0018) | Input to release compatibility. |
| Admin-only `/api/knowledge/brim` API and pages | Gain topic drill-down and review screens. |

## Workstreams

1. **Official taxonomy (data, then code)**
   - New tables:
     - `brim_taxonomies (version, source, approved_by, approved_at)`;
     - `brim_topics (taxonomy_version, topic_id, module, parent_id, label, description, sap_reference, releases, min_evidence, weight)`.
   - The taxonomy is maintained as a reviewed YAML file, built from the SAP Help Portal structure for SOM, CC, CI, FI-CA, CM and RAR and from the integration guides. It is loaded by a script, and the owner or an SME approves each version.
   - `brim_coverage_topics.CHECKLIST` becomes the fallback for `taxonomy_version="3"` only.
2. **Topic requirements**
   - Each topic lists what complete knowledge needs: concept, configuration (IMG path or customizing), process steps, objects and tables, transactions, integration hand-offs and known limitations.
   - Coverage is scored per requirement, not per topic.
3. **Chunk-level evidence**
   - New table `chunk_topic_evidence (chunk_id, topic_id, taxonomy_version, requirement, method, score)`.
   - Methods:
     - `keyword`, as in Phase 1;
     - `semantic`: cosine similarity between existing chunk embeddings and topic and requirement descriptions. It only reads `document_chunks.embedding`; no RAG table is written.
     - `llm_check`: a sampled, cached yes/no judgement for borderline chunks, under a cost cap.
   - `document_topic_evidence` is then recomputed as an aggregate.
4. **Duplicate and near-duplicate detection**
   - Phase 1 only matches identical file hashes.
   - Phase 2 adds `duplicate_clusters`, built with MinHash on chunk text plus an embedding check (cosine ≥ 0.97) across documents.
   - Evidence is counted once per cluster. The most authoritative copy is the representative, the same rule as Phase 1's L2 fix.
5. **Release compatibility**
   - Topics carry the releases they apply to; documents carry `sap_release`.
   - Evidence from an incompatible or unknown release is shown separately and does not count toward verified coverage for the target release.
6. **Verification workflow**
   - A new admin screen per topic shows the top evidence chunks, with document, page, tier and release.
   - An SME marks each requirement Verified, Insufficient or Wrong, with the citing chunk. This writes `evidence_kind='verified'`.
   - **Verified coverage** = verified requirements / all requirements.
   - Every decision is audited.
7. **Phase 1 items carried over**
   - Authority threshold: Phase 1 lets one authoritative chunk mark a topic "Matching evidence" (review L1). Phase 2 should require at least `min_evidence` authoritative chunks.
   - The worker is per process. With several uvicorn workers, move the queue to a database table (`SELECT … FOR UPDATE SKIP LOCKED`) or Redis.
   - Small UI items: the page title on folder pages, and one extra reload on the Documents page.

## Suggested order and size

| Step | Content | Size |
|---|---|---|
| 1 | Taxonomy tables, loader and an approved v1 taxonomy for one module (FI-CA) | M (the taxonomy content dominates) |
| 2 | Chunk-level keyword + semantic evidence, aggregate rewrite, drill-down UI | M |
| 3 | Verification workflow and verified metric | M |
| 4 | Near-duplicate clusters | S–M |
| 5 | Release compatibility | S (needs `sap_release` populated on documents) |
| 6 | Remaining modules' taxonomies | depends on SME time |

## Acceptance criteria

- No coverage figure reaches "verified" without a recorded human decision that cites a chunk.
- Retrieval, ranking, embeddings, chunking and answer generation stay unchanged: Phase 2 only reads chunk text and embeddings. The RAG regression suite is compared before and after, as in Phase 1.
- Every new table cascades on document delete, and every write is idempotent and versioned.
- GET endpoints still never compute evidence.

## Risks

- **Taxonomy quality is the critical path.** Without an SME-approved taxonomy, Phase 2 metrics are no more trustworthy than Phase 1's.
- **Semantic matching overstates evidence on generic SAP text.** It needs the same "BRIM context" safeguards that Phase 1's reviews added to the keyword patterns.
- **LLM checks cost money.** Keep them sampled, cached and capped, and switched off by default.
