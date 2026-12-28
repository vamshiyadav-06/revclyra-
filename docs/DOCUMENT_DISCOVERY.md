# Adaptive document discovery

## Current rollout

Set `DOCUMENT_DISCOVERY_ENABLED=true` to expose RFP discovery in the existing authenticated chat. The code default is off; both `.env` templates switch it on. The user starts with a creation request that names an RFP; general RFP questions continue through regular chat. A discovery session belongs to one user and chat, survives reloads, and uses optimistic version checks for questionnaire updates.

The backend reads this setting at startup. Reload or restart the backend after changing it. For an explicit RFP creation request in chat, a disabled or temporarily unavailable questionnaire now produces a visible startup error. Earlier frontend builds silently sent the request to normal chat on a startup error, which could return an SAP troubleshooting response in place of the questionnaire.

## API

All operations require the normal bearer token and verify ownership of the chat/session.

| Method | Route | Purpose |
|---|---|---|
| POST | `/api/document-discovery` | Start or resume discovery using `{chat_id, initial_request}` |
| GET | `/api/document-discovery/chat/{chat_id}/active` | Restore the active session on chat reload |
| GET | `/api/document-discovery/{session_id}` | Read a session |
| POST | `/api/document-discovery/{session_id}/answers` | Submit one batch with `{version, answers}` |
| POST | `/api/document-discovery/{session_id}/approve?version=N` | Explicitly approve the reviewed requirements |
| POST | `/api/document-discovery/{session_id}/revise` | Start an editable revision of an approved snapshot |
| POST | `/api/document-discovery/{session_id}/generate` | Stream the approved section-wise RFP and progress |
| POST | `/api/document-discovery/{session_id}/generate/sections/{section_id}` | Regenerate a section in a completed RFP |
| POST | `/api/document-discovery/{session_id}/cancel` | Cancel the session |

The discovery service calls the existing tiered Groq/Gemini/OpenRouter completion helper. It validates a strict Pydantic JSON schema, checks evidence quotes against user-authored request/history/attachment/answer text, and keeps unsupported model extractions as unconfirmed assumptions. A bounded correction loop retries schema or workflow errors. Deterministic checks enforce canonical requirement keys, contextual selectable options, input types, duplicate-question prevention, and mandatory completion. Up to five LLM-generated questions are active at a time; prompts and options are not hardcoded.

Recent user messages and extracted text from that user's chat attachments are provided as context. Assistant messages are context only and cannot confirm requirements. Prompt text is treated as untrusted material and goes through the existing LLM provider egress redaction/fallback layer. Durable session JSON stores confirmed values, findings, answers, and asked-question history without adding another migration. A stale version returns 409; provider/validation failure returns a safe 503 and rolls back the answer batch.

The existing floating questionnaire supports generated single-select, multi-select, text, number, and date inputs. Once discovery is sufficient, the same panel presents an editable requirements summary, assumptions, ambiguities, and conflicts for review. Critical unresolved requirements and conflicts block approval. Answer submission creates one consolidated user message and reanalyses the accumulated state.

Approval stores a canonical, SHA-256-checked snapshot in the columns introduced by migration `0023_rfp_generation_state`. Snapshot schema 2 retains the reviewed version, approval provenance and original answers. Revisions create a new review in the same chat with a link to the preceding snapshot digest. Planning uses applicable topics, four mandatory narrative sections, shared project context and a focused evidence query for each technical topic. A bounded deterministic plan is available when the provider cannot return a valid plan.

Each section combines approved customer context with an applicable vendor-response request. Technical sections call Scholar with a focused evidence query in request-scoped strict grounding mode. The shared retriever may use its existing BM25 and identifier channels if query embedding fails, with the same access-group filters. Unsupported or irrelevant evidence is omitted and the procurement content remains. The plan allows two provider attempts per topic. Automated review allows two attempts per review and at most one corrective round affecting three sections.

The Word draft includes approved requirements, deferred items, clarifications and references to verified evidence where available. It has a cover, document-control fields, a contents page, and page numbers. The review panel exposes check statuses and traceability separately. An unavailable check reports “not executed”. Covered topics with open vendor actions report “vendor confirmation required”. The draft remains “Review required” and supports retrying a failed Word export without regenerating completed sections.

The existing chat stream displays progress and the generated RFP. The existing owner-only document export path creates a DOCX download link. A completed session supports regeneration of one section; verification and export then run again for the full document. Session API output includes section statuses, progress, traceability, and quality findings, but omits retrieval queries, snippets, chunk IDs, and scores.

## Database and rollout

Alembic revision `0022_document_discovery` adds the user/chat-owned session table. Revision `0023_rfp_generation_state` adds the immutable approval snapshot, its digest, and durable generation/quality state; both have reversible downgrades. Apply through the deployment's normal migration process. Development handover requires `AUTO_MIGRATE=false` or a stopped local backend before starting after schema changes.

## Previous verification

**Automated tests:** the focused discovery and generation backend suites passed **35 tests** against the isolated PostgreSQL test database. The frontend suite passed **443 tests**, and the production build passed. The build reports the existing large-bundle warning. Test code covers adaptive requirement capture and question validation, canonical option/question deduplication, idempotent consolidated answer submission, batch state, approval snapshot immutability, bounded retrieval prompts, section planning, citation/quality validation, traceability, and corrective generation.

**Live provider and database checks:** using the configured provider fallback and isolated PostgreSQL database `sap_brim_dev_test`, the exact digital-subscription/streaming request was parsed into explicit confirmed facts, asked for remaining migration detail, accepted the answer batch, persisted 43 structured requirement entries, and reached editable `requirements_review` with no unresolved mandatory requirements. Retrying the same answer request returned the same message ID without inserting a duplicate. The requirements approval stored an immutable snapshot. The live section planner returned a validated five-section plan with one technical section after deterministic normalization. Live provider fallback handled rate limits and validation retries. These checks used real configured LLM providers, not mocked provider responses.

**Previous generation limitation:** the earlier isolated test had no knowledge passages, the BGE-M3 processor was unavailable offline, and generation ended in `generation_failed`. The newer remediation, verification results and sample reproduction steps were in the December 2 RFP report (`RFP_REMEDIATION_2026-12-02.md`, archived on 2026-12-10; available in git history).
