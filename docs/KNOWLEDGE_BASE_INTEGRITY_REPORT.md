# Knowledge Base Integrity Report: SAP Identifiers

**Date:** 2026-12-09. **Scope:** the 9-document, 746-chunk stand-in corpus in the isolated `revclyra_emb_eval_test` database, plus the repository's generator scripts. The production KB was **not** audited (no database for this checkout was reachable). Run the tool in §4 against it.

## 1. Findings

| # | Finding | Evidence | Impact | Action taken | Status |
|---|---|---|---|---|---|
| K-1 | `COMM_PRODUCT` is listed as a SOM **T-code** ("Product master (CRM-based SOM)"). Public SAP catalogues list it as the CRM product master **database table**; the maintenance transaction is `COMMPR01` (CRM/SRM), and S/4HANA SOM uses Fiori apps instead. | `00_Master_All_SAP_TCodes.pdf` p.37, a T-code catalogue row. Sources: [SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md](SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md) §4 | An answer could tell a user to run a table as a transaction. | The registry now records `COMM_PRODUCT` as a table and `COMMPR01` as a tcode. The guard removes any claim that presents a registry table as a transaction (`object_type_conflict`, critical), whatever the evidence says. Tested. | Guarded. The source row is **not** edited; the KB owner should correct the PDF. |
| K-2 | The registry typed `FKKINV_REV_S` as a Fiori app. It is a GUI transaction (report RFKKINVREV02). | sapdatasheet.org/abap/tran/fkkinv_rev_s.html | Type checks would treat a valid transaction claim as a Fiori-app claim. | Corrected to `tcode`. | Fixed |
| K-3 | Verified transactions used by the evaluation were missing from the registry: `FKKINV_MA`, `FPR1`, `COMMPR01`. | §4 of the accuracy report | Unknown codes are treated as possibly fabricated in grounding. Existence still never proves a claimed operation. | Added with verified descriptions. One existing test asserted `FKKINV_MA` was *unknown*; that premise was wrong. The test now asserts it is known **and** still fails the grounding gate without evidence. | Fixed |
| K-4 | Registry entries `FKKINV_M` ("Mass Invoicing Run") and `FKKBIX_M` were **not verified** in this session. FKKINV_MA is the verified mass-run code. | registry | Possibly wrong registry facts. | None; left as found. | **Open: SME to confirm** |
| K-5 | `backend/generate_sap_docs.py` (10 files) and `backend/generate_brim_master_docs.py` (5 files) write synthetic "realistic SAP manuals" into `knowledge_base/documents`. Ingested, they would look like SAP sources. | generator source | Fabricated content could be cited as SAP documentation. | The audit tool lists any document whose filename matches a generator output. None are in the stand-in corpus. | **Open: run on production** |

## 2. Audit result on the stand-in corpus

`python -m backend.scripts.audit_kb_identifiers` (read-only):

```json
{"chunks_scanned": 746, "documents": 9, "source_tiers": {"official_sap": 9},
 "object_type_conflicts": {"COMM_PRODUCT": {"registry_type": "table",
     "documents": {"00_Master_All_SAP_TCodes.pdf p.37": 1},
     "examples": ["SAP BRIM - SOM COMM_PRODUCT Product master (CRM-based SOM)"]}},
 "synthetic_generator_documents": [], "synthetic_generator_filenames_known": 15}
```

The first draft of the check also flagged table names described in prose inside "T-codes *and Tables*" volumes, which were false positives. The final rules:
- a document is a T-code catalogue only if its name says T-codes and not tables;
- the transaction label must be on the identifier's own line;
- no "table" label may appear within one line around it.

This produces exactly K-1 on this corpus. Tests: [test_kb_identifier_audit.py](../backend/tests/test_kb_identifier_audit.py).

## 3. Quarantine procedure (reversible; nothing is deleted)

If an SME confirms that a document is wrong or synthetic:

1. Reclassify it with the existing audited endpoint (document operator role):
   ```
   PATCH /api/documents/{id}/tier  {"source_tier": "self_authored"}
   ```
   While `INCLUDE_SELF_AUTHORED_DOCS=False` (the default), self-authored documents are excluded from retrieval. The memory backend and both pgvector backends apply this exclusion (tested). The change is written to the audit log and the retrieval cache is invalidated.
2. Correct the source file and re-upload it, or restore the previous tier with the same endpoint.
3. The original file and its vectors are kept. No re-embedding is needed for a tier change.

## 4. Running the audit on the production KB

```bash
# read-only: SET TRANSACTION READ ONLY, then SELECTs only; prints the database name it connected to
python -m backend.scripts.audit_kb_identifiers --output kb-audit.json
```

Review every `object_type_conflicts` entry and every `synthetic_generator_documents` entry with an SAP BRIM SME before any quarantine. The registry decides the object type, so first confirm the registry entry itself.
