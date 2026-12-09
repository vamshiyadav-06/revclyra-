# SAP BRIM Retrieval and Transaction-Accuracy Report

**Measured:** 2026-12-09. **Label status:** agent-verified against public SAP object catalogues, **pending SME review**. Every number here is limited by that status and by the stand-in corpus (§1.2).

## 1. Method

### 1.1 Evaluation set

[backend/evaluation/datasets/sap_brim_identifier_retrieval_v1.jsonl](../backend/evaluation/datasets/sap_brim_identifier_retrieval_v1.jsonl) has 44 cases, split 22 **dev** / 22 **held-out**.

| Category | n | Example | Label |
|---|---|---|---|
| purpose → identifier | 24 (12 T-codes × 2 phrasings) | "How do I reverse a posted FI-CA document?" | FP08 |
| exact identifier | 10 | "What does FKKBIX_S do?" | the identifier |
| multi-identifier | 2 | two T-codes in one question | both |
| out-of-domain | 8 | non-SAP questions | must not be answered from the KB |

**What counts as relevant.** A chunk is relevant when its text contains an expected identifier as a whole token. The labels do not depend on any retriever: no chunk ids from a retrieval run were used.

**Who verified the purposes.** I verified the purpose of each code on 2026-12-09 against public catalogues (§4). The labels have not been reviewed by an SAP BRIM SME.

**How the splits were used.** The dev split was used while developing the guard change (§5). The held-out split was not used to tune anything. It shares codes with dev, so it is not independent for code-specific behaviour.

### 1.2 Corpus and environment

- **Corpus:** 746 chunks from 9 T-code reference PDFs, produced by the production extractor and chunker. This is **not the production KB** (about 31.8k chunks on 2026-11-28).
- **Database:** isolated `revclyra_emb_eval_test` on a dedicated container at 127.0.0.1:15460.
- **Models:** MiniLM @ `1110a243…` and BGE-M3 @ `5617a9f6…`, PyTorch FP32, project `.venv`.

### 1.3 Modes

| Mode | What runs |
|---|---|
| dense | dense channel only, raw cosine |
| hybrid | `RetrievalService.hybrid_search`: dense + BM25 + exact-identifier, RRF, calibrated score |
| reranked | hybrid → `reranking_service.rerank_kb` (the production order) |
| lexical | the dense channel disabled (what users get during a query-embedding outage) |

Command: `python -m backend.evaluation.run_identifier_retrieval_eval --profile {minilm,bge_m3} --output <json>`.

## 2. Results

### 2.1 Answerable cases (n=36)

| Profile | Mode | hit@1 | hit@5 | MRR@10 | nDCG@10 | identifier recall@5 / @10 |
|---|---|---|---|---|---|---|
| MiniLM | dense | 0.472 | 0.806 | 0.632 | 0.428 | 0.792 / 0.875 |
| MiniLM | hybrid | 0.778 | 0.917 | 0.848 | 0.687 | 0.917 / 0.972 |
| MiniLM | reranked | 0.778 | 0.944 | 0.861 | 0.681 | 0.944 / 0.972 |
| BGE-M3 | dense | 0.500 | 0.750 | 0.623 | 0.453 | 0.750 / 0.889 |
| BGE-M3 | hybrid | 0.778 | 0.944 | 0.840 | 0.684 | 0.944 / **1.000** |
| BGE-M3 | **reranked** | **0.861** | 0.944 | **0.906** | 0.672 | 0.944 / 0.972 |
| (either) | lexical only | 0.833 | 0.972 | 0.889 | 0.712 | 0.972 / 0.972 |

### 2.2 By category and split (hit@1 / hit@5)

| Profile | Mode | purpose → identifier (n=24) | exact identifier (n=10) | multi (n=2) | hit@1 dev / held-out | nDCG@10 |
|---|---|---|---|---|---|---|
| MiniLM | dense | 0.375 / 0.792 | 0.600 / 0.800 | 1.0 / 1.0 | 0.556 / 0.389 | 0.428 |
| MiniLM | reranked | 0.667 / 0.917 | 1.000 / 1.000 | 1.0 / 1.0 | 0.778 / 0.778 | 0.681 |
| BGE-M3 | dense | 0.375 / 0.667 | 0.700 / 0.900 | 1.0 / 1.0 | 0.667 / 0.333 | 0.453 |
| BGE-M3 | reranked | **0.792 / 0.917** | 1.000 / 1.000 | 1.0 / 1.0 | 0.944 / 0.778 | 0.672 |
| (either) | lexical | 0.750 / 0.958 | 1.000 / 1.000 | 1.0 / 1.0 | 0.833 / 0.833 | 0.712 |

### 2.3 What the numbers say

1. **Exact identifiers are solved by the identifier and BM25 channels** (hit@1 1.0). Dense alone misses 3–4 of 10.
2. **Purpose questions are the hard category.**
   - BGE-M3 in production order reaches 0.79 hit@1, against MiniLM's 0.67 and lexical-only's 0.75.
   - Overall, BGE-M3 reranked is the best configuration (hit@1 0.861, MRR 0.906). Its margin over lexical-only (+0.03 hit@1, +0.02 MRR) is **not statistically meaningful on 36 cases**.
   - On this corpus the evidence supports "BGE-M3 does no harm and helps purpose queries slightly". It does not support "BGE-M3 is essential". The production KB, with more descriptive prose, may differ. This is a reason to build the SME set (§7), not to change models.
3. **The query-embedding outage path is strong here.** Lexical-only stays at hit@1 0.833. The RFP degraded-mode flag (remediation report, M-7) therefore marks *reduced* evidence quality, not unusable output.
4. **The runtime and the dense backend do not affect quality.**
   - ONNX FP32 vectors match PyTorch (top-10 overlap 1.0; [EMBEDDING_RUNTIME_BENCHMARKS.md](EMBEDDING_RUNTIME_BENCHMARKS.md)).
   - `pgvector_exact` and `pgvector_hnsw` reproduced every metric and score distribution above exactly ([PGVECTOR_RETRIEVAL_MIGRATION.md](PGVECTOR_RETRIEVAL_MIGRATION.md) §2.1).

## 3. Threshold calibration (audit H-5)

Top-1 score distributions (answerable n=36, out-of-domain n=8):

| Profile | Score | answerable min / p10 / median | out-of-domain median / max |
|---|---|---|---|
| MiniLM | raw dense cosine | 0.428 / 0.459 / 0.567 | 0.157 / 0.211 |
| BGE-M3 | raw dense cosine | 0.511 / 0.561 / 0.620 | 0.382 / **0.492** |
| MiniLM | calibrated, after rerank | 0.430 / 0.633 / 0.809 | 0.173 / 0.207 |
| BGE-M3 | calibrated, after rerank | 0.513 / 0.674 / 0.844 | 0.317 / 0.384 |

Share accepted at a threshold on the reranked calibrated score (answerable / out-of-domain):

| Threshold | 0.40 | 0.50 | 0.55 | **0.60 (current)** | 0.65 | 0.70 |
|---|---|---|---|---|---|---|
| MiniLM | 1.00 / 0 | 0.97 / 0 | 0.94 / 0 | **0.94 / 0** | 0.86 / 0 | 0.72 / 0 |
| BGE-M3 | 1.00 / 0 | 1.00 / 0 | 0.97 / 0 | **0.94 / 0** | 0.92 / 0 | 0.81 / 0 |

**Decision: no threshold change.**
- H-5 is real for **raw** cosine: BGE-M3 gives off-topic questions cosines up to 0.49, and a raw-cosine gate tuned for MiniLM would be wrong for it.
- The production gates act on the **calibrated, reranked** score. At the current 0.60 it accepts 94 % of answerable and **0 %** of out-of-domain questions **for both profiles**.
- Lowering a threshold would raise completion only by accepting weaker evidence, which is forbidden without SME evidence.

**What was added instead.**
- `RAG_PROFILE_THRESHOLDS` provides per-profile overrides of `SIMILARITY_THRESHOLD`, `INTERNAL_EVIDENCE_THRESHOLD` and `DOCUMENT_MATCH_THRESHOLD` (JSON, validated at startup, shown on the admin page). See [retrieval_thresholds.py](../backend/app/services/retrieval_thresholds.py).
- Every read site uses it. Empty means global values, which is the current behaviour.

## 4. T-code verification (public SAP object catalogues, 2026-12-09)

| ID | Object type | Official text | Component | Release | Confidence | Sources |
|---|---|---|---|---|---|---|
| FP08 | transaction | Reverse Document | FI-CA | ECC FI-CA, S/4HANA | High | sapdatasheet.org/abap/tran/fp08.html; tcodesearch.com/sap-tcodes/FP08 |
| FPL9 | transaction | Display Account Balance | FI-CA | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fpl9.html; tcodesearch.com |
| FPE3 | transaction | Display Document | FI-CA | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fpe3.html; tcodesearch.com |
| FP05 | transaction | Process Payment Lot | FI-CA | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fp05.html; tcodesearch.com |
| FPVA | transaction | Dunning Proposal | FI-CA | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fpva.html; tcodesearch.com |
| FPR1 | transaction | Create Installment Plan | FI-CA | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fpr1.html; tcodesearch.com |
| FKKBIXBIT_MON | transaction | Display of Billable Items | FI-CA-INV (CI) | S/4HANA (SAP Learning); ECC EHP unconfirmed | High | tcodesearch.com; learning.sap.com (Implementing SAP Convergent Invoicing) |
| FKKBIX_S | transaction | Individual Billing | FI-CA-INV (CI) | S/4HANA; ECC EHP unconfirmed | High | tcodesearch.com; learning.sap.com |
| FKKINV_REV_S | **transaction** (report RFKKINVREV02) | Individual Reversal of Invoicing Documents | FI-CA-INV | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fkkinv_rev_s.html; tcodesearch.com |
| FKKINV_MA | transaction | Invoicing (mass run) | FI-CA-INV | ECC, S/4HANA | High | sapdatasheet.org/abap/tran/fkkinv_ma.html; tcodesearch.com |
| FKKBIXBIT02_TRANS_MA | transaction | Transfer Raw Data to Billable Items | FI-CA-INV (CI) | not confirmed | Medium (one secondary source) | tcodesearch.com |
| FARR_RAI_MON | transaction | Revenue Accounting Item Monitor | FI-RA (RAR) | RAR 1.x confirmed; S/4HANA likely, not read | High / Medium for S/4 | tcodesearch.com; help.sap.com (RAR 1.0) |
| **COMM_PRODUCT** | **database table, not a transaction** | Product (CLIENT, PRODUCT_GUID) | AP-MD-PRO | SAP CRM/SRM; not the S/4HANA SOM product master | High | sapdatasheet.org/abap/tabl/comm_product.html; transaction lookups return "not found" |
| COMMPR01 | transaction | Product Workbench | AP-MD-PRO-UI | SAP CRM (SRM); S/4HANA unconfirmed and not the S/4 SOM tool | High CRM / Low S/4 | sapdatasheet.org/abap/tran/commpr01.html; help.sap.com (CRM 5.0) |

S/4HANA Subscription Order Management products are modelled with the Fiori apps "Manage Product Master Data" and "Manage Subscription Product-Specific Data" (learning.sap.com, Implementing SAP Subscription Order Management). No transaction code is claimed for them here. se80.co.uk (HTTP 403) and erplingo.com (TLS failure) were unreachable.

**Registry corrections made from this table** ([sap_entity_service.py](../backend/app/services/sap_entity_service.py)):
- `FKKINV_REV_S` was typed `fiori_app` and is now `tcode`.
- Added `FKKINV_MA`, `FPR1` and `COMMPR01` (tcode) and `COMM_PRODUCT` (table).

**Not verified, left as found:** the registry's `FKKINV_M` ("Mass Invoicing Run") and `FKKBIX_M`. FKKINV_MA is the verified mass-run transaction. Have an SME confirm both before relying on them.

## 5. Transaction guard evaluation

Command: `python -m backend.evaluation.run_transaction_guard_eval --profile <p> [--evidence-cache <json>]`.

**Evidence.** For each of the 24 purpose cases, the production path supplied the top 8 passages (hybrid → `rerank_kb`).

**Statements checked** with `transaction_guard.guard_transaction_claims`, as in reference-mode answers:
- *Correct:* the verified purpose in 3 styles: instruction, descriptive sentence, Markdown table row.
- *Wrong:* another code's purpose; the table `COMM_PRODUCT` presented as a transaction; an invented code (`<code>_ZZX`); a code absent from the evidence (`FKKQQ_PRT`).

**Before vs after on identical evidence.** The evidence cache freezes the passages, so only the guard changes. The cache was built with MiniLM retrieval because the host could not safely load BGE-M3 a third time (see §7).

| Statement kind | Baseline: removed / n | After: removed / n |
|---|---|---|
| wrong purpose | 22 / 24 | **24 / 24** |
| table presented as a transaction | 24 / 24 | 24 / 24 (now also flagged `object_type_conflict`) |
| invented code | 24 / 24 | 24 / 24 |
| code absent from evidence | 24 / 24 | 24 / 24 |
| correct, code present in evidence | 27 / 69 removed | 27 / 69 (no new false removals) |
| correct, code not retrieved | 3 / 3 removed | 3 / 3 (correct behaviour: unverifiable) |

**BGE-M3 evidence, baseline only:**
- Wrong statements removed: 22/24, 24/24, 24/24, 24/24.
- Correct with the code in evidence: 24/66 removed (instruction 11/22, descriptive 8/22, table row 5/22).

**What changed in the guard** ([sap_identifier_validator.py](../backend/app/services/sap_identifier_validator.py)). Both changes only add removals; no existing check was relaxed.
1. **Purpose verbs outside the operation families.**
   - "Use transaction FKKBIXBIT_MON to *transfer raw data* to billable items" used to fall through to word overlap, where "billable items" passed it. Two wrong-purpose claims were kept this way.
   - An instruction's purpose verb must now itself appear in the evidence about that identifier. It is matched on the whole verb, so "transfer" cannot match "transaction".
   - This was found on a dev case. The held-out case with the same code was fixed by the same rule, so it is **not** independent confirmation.
2. **Registry object-type conflict** (`object_type_conflict`, critical).
   - A registry **table** written directly next to "transaction" / "T-code" is removed whatever the evidence says. A registry **transaction** written after "table" is removed too.
   - Correct mentions ("COMM_PRODUCT is a table, not a transaction", "SE16 table COMM_PRODUCT") are not flagged.
   - The user sees "`COMM_PRODUCT` is not a transaction …".
   - It changed no eval decision, because `COMM_PRODUCT` is never retrieved for these questions and was already removed as unverified. It closes the case where a KB row lists it next to the word "transaction", which a regression test covers.

**Known limitation (measured, not fixed).** About 40 % of *correct* statements are removed even when the code is in the evidence (`operation_not_evidenced`). The guard requires every object word of the claim, for example "reverse a **posted** FI-CA document", in one evidence clause about that code. This is the fail-closed design. Relaxing it would weaken validation, so it is left for an SME-reviewed improvement such as synonym and lemma matching with its own false-acceptance measurement. Users see a removed step with an explanation, not a wrong step.

Regression tests: [test_object_type_registry_guard.py](../backend/tests/test_object_type_registry_guard.py) (16). The 26 existing guard, validator and grounding test files pass: 472 passed, 5 skipped.

## 6. What was not done

- No SME review of the labels.
- No production-KB evaluation: no database for this checkout was reachable, and the sibling project's database must not be used.
- No end-to-end LLM answers: no provider keys, by design.
- The BGE-M3 guard eval was not re-run after the change: the host was out of commit memory (§7).

## 7. Next steps

1. An SAP BRIM SME reviews §4 and the 44 labels and adds about 100 description-style questions from real tickets.
2. Re-run §2 and §5 on a copy of the production KB with BGE-M3 evidence:
   ```bash
   python -m backend.evaluation.run_transaction_guard_eval --profile bge_m3 --evidence-cache bge.json
   ```
   Run it once before and once after any guard change.
3. Only then consider `RAG_PROFILE_THRESHOLDS` overrides or guard relaxations, and measure false acceptance alongside every recall gain.
