# Adaptive document discovery

## Current rollout

Set `DOCUMENT_DISCOVERY_ENABLED=true` to expose RFP discovery in the existing authenticated chat. The default is off. The user starts with a creation request that names an RFP; general RFP questions continue through regular chat. A discovery session belongs to one user and chat, survives reloads, and uses optimistic version checks for questionnaire updates.

## API

All operations require the normal bearer token and verify ownership of the chat/session.

| Method | Route | Purpose |
|---|---|---|
| POST | `/api/document-discovery` | Start or resume discovery using `{chat_id, initial_request}` |
| GET | `/api/document-discovery/chat/{chat_id}/active` | Restore the active session on chat reload |
| GET | `/api/document-discovery/{session_id}` | Read a session |
| POST | `/api/document-discovery/{session_id}/answers` | Submit one batch with `{version, answers}` |
| POST | `/api/document-discovery/{session_id}/approve?version=N` | Explicitly approve the reviewed requirements |
| POST | `/api/document-discovery/{session_id}/generate` | Stream the approved section-wise RFP and progress |
| POST | `/api/document-discovery/{session_id}/generate/sections/{section_id}` | Regenerate a section in a completed RFP |
| POST | `/api/document-discovery/{session_id}/cancel` | Cancel the session |

The discovery service calls the existing tiered Groq/Gemini/OpenRouter completion helper. It validates a strict Pydantic JSON schema, checks evidence quotes against user-authored request/history/attachment/answer text, and keeps unsupported model extractions as unconfirmed assumptions. A bounded correction loop retries schema or workflow errors. Deterministic checks enforce canonical requirement keys, contextual selectable options, input types, duplicate-question prevention, and mandatory completion. Up to five LLM-generated questions are active at a time; prompts and options are not hardcoded.

Recent user messages and extracted text from that user's chat attachments are provided as context. Assistant messages are context only and cannot confirm requirements. Prompt text is treated as untrusted material and goes through the existing LLM provider egress redaction/fallback layer. Durable session JSON stores confirmed values, findings, answers, and asked-question history without adding another migration. A stale version returns 409; provider/validation failure returns a safe 503 and rolls back the answer batch.

The existing floating questionnaire supports generated single-select, multi-select, text, number, and date inputs. Once discovery is sufficient, the same panel presents an editable requirements summary, assumptions, ambiguities, and conflicts for review. Critical unresolved requirements and conflicts block approval. Answer submission creates one consolidated user message and reanalyses the accumulated state.

After approval, migration `0023_rfp_generation_state` stores a canonical, SHA-256-checked approved snapshot. It is read-only for generation; later edits to questionnaire state cannot change the approved input. `services/rfp_generation_service.py` asks the configured LLM to plan 4–12 relevant sections, requires four mandatory narrative sections, and requires distinct retrieval queries for dedicated technical sections. Mandatory narrative sections cannot trigger broad retrieval.

For each technical section, the service calls `rag_service.process_query` with the approved requirements assigned to that section. This reuses Scholar hybrid retrieval, user access-group filters, evidence quality checks, corrective retrieval, grounding, and citation selection; it does not send the knowledge base to the LLM. Calls are sequential on the shared SQLAlchemy session and provider path. Section generation and planning are bounded by the existing provider fallback plus three plan attempts, two quality-review attempts, one corrective round, and at most three corrective sections.

Generated text labels verified SAP facts, proposed recommendations, and details that need vendor/SAP confirmation. Approved customer requirements are inserted from the immutable snapshot and labeled separately. Unsupported or ungrounded technical sections are replaced with a transparent confirmation request after correction. Document quality checks cover required sections, approved requirement coverage, grounding, unsupported claims, contradictions, duplicate requirements, citations, cross-section consistency, assumptions/ambiguities, readability, and deterministic document structure/formatting checks. The document includes a requirement traceability matrix and human-readable evidence references. Citation markers are rebuilt from the selected section citations; invented markers are removed and recorded as citation failures.

The existing chat stream displays progress and the generated RFP. The existing owner-only document export path creates a DOCX download link. A completed session supports regeneration of one section; verification and export then run again for the full document. Session API output includes section statuses, progress, traceability, and quality findings, but omits retrieval queries, snippets, chunk IDs, and scores.

## Database and rollout

Alembic revision `0022_document_discovery` adds the user/chat-owned session table. Revision `0023_rfp_generation_state` adds the immutable approval snapshot, its digest, and durable generation/quality state; both have reversible downgrades. Apply through the deployment's normal migration process. Development handover requires `AUTO_MIGRATE=false` or a stopped local backend before starting after schema changes.

## Verification

**Automated tests:** the focused discovery and generation backend suites passed **35 tests** against the isolated PostgreSQL test database. The frontend suite passed **443 tests**, and the production build passed. The build reports the existing large-bundle warning. Test code covers adaptive requirement capture and question validation, canonical option/question deduplication, idempotent consolidated answer submission, batch state, approval snapshot immutability, bounded retrieval prompts, section planning, citation/quality validation, traceability, and corrective generation.

**Live provider and database checks:** using the configured provider fallback and isolated PostgreSQL database `sap_brim_dev_test`, the exact digital-subscription/streaming request was parsed into explicit confirmed facts, asked for remaining migration detail, accepted the answer batch, persisted 43 structured requirement entries, and reached editable `requirements_review` with no unresolved mandatory requirements. Retrying the same answer request returned the same message ID without inserting a duplicate. The requirements approval stored an immutable snapshot. The live section planner returned a validated five-section plan with one technical section after deterministic normalization. Live provider fallback handled rate limits and validation retries. These checks used real configured LLM providers, not mocked provider responses.

**Generation limitation:** the approved session invoked the existing Scholar retrieval path, but the isolated test database has no knowledge passages. A live retry also could not load the existing BAAI/bge-m3 processor from the local model cache while the test process was offline. No evidence-grounded final document or DOCX export was produced; generation ended in `generation_failed` with the approved snapshot retained for retry. No production corpus was copied and embedding/retrieval configuration was not changed. End-to-end grounded document export therefore remains unverified. The local `:8000` backend remains stopped; `.env` and production data were not changed.
