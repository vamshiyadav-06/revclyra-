# Adaptive SAP BRIM RFP Builder implementation plan

## Status — Phases 1–7 implemented (2026-12-01)

The approved design and phases 1–5 were already present. Phases 6–7 now add immutable approval, LLM-planned section-wise Scholar generation, bounded verification/correction, traceability, in-chat progress, authenticated DOCX export, and single-section regeneration. Evidence and limitations are recorded in `docs/DOCUMENT_DISCOVERY.md` and `docs/engineering-memory/NEXT_SESSION.md`.

## Repository findings

- React chat send and SSE orchestration live in `frontend/src/pages/ChatPage.tsx`; `ChatInput` is the existing composer.
- Authenticated chat messages and retrieval run through `backend/app/api/messages.py`; Scholar is the RAG mode and Sprint is direct LLM.
- `backend/app/services/document_generator.py` and `/generated-files` already produce owner-only downloadable documents.
- PostgreSQL/Alembic is the persistence layer; chat and session ownership checks return non-enumerating 404s.

## Architecture implemented

Use an opt-in, chat-scoped discovery session table rather than browser storage. Keep requirement values and provenance in validated JSON snapshots, with session versions for concurrent updates. The authenticated API and existing panel handle discovery and explicit approval. Approval stores canonical JSON and its SHA-256 digest in migration `0023_rfp_generation_state`.

After approval, the LLM chooses relevant sections and independent technical retrieval queries. Deterministic validation enforces four mandatory narrative sections, section/query uniqueness, known requirement IDs, and at least one dedicated technical section. Each technical section calls existing `rag_service.process_query` sequentially, keeping access-group filtering and the current hybrid/corrective/grounding/citation pipeline. The generator performs a schema-validated quality review, one bounded corrective pass, deterministic coverage/citation checks, traceability assembly, and final export through `document_generator.py`. Generation state and progress are durable; one completed section can be regenerated and the full document reverified/re-exported.

## Files

- Backend: `models/document_discovery.py`, migrations `0022_document_discovery.py` and `0023_rfp_generation_state.py`, discovery and RFP generation API/schema/service modules, and focused tests.
- Frontend: `ChatPage.tsx`, the preserved questionnaire component, `SourceTypeBadge.tsx`, the API client and discovery tests.
- Docs: `DOCUMENT_DISCOVERY.md`, engineering memory and this plan.

## Safety and verification plan

Use bearer auth, chat/session ownership, field allowlists, bounded values, version checks and row locking. Never treat extracted guesses as confirmed. Keep the feature disabled by default. Do not expose retrieval internals in session payloads. Verify with focused backend/frontend suites, TypeScript build, isolated PostgreSQL migrations/persistence, `git diff --check`, and final diff review. Do not touch `.env` or unrelated document/ingestion work.

## Verification limits

Mocked workflow checks cover the three requested sectors; synthetic live provider checks cover section planning only. Full live Scholar retrieval/grounding and export have not been exercised because the isolated PostgreSQL test database is empty; no corpus was copied from the application database. No browser inspection was run. The RFP verification layer is a bounded quality gate; unresolved evidence is marked for vendor/SAP confirmation and does not establish that all generated content is correct. Backend suite: 72 passed. Frontend: 441 passed. Build passed with a bundle-size warning. See the handover for exact live provider notes.
