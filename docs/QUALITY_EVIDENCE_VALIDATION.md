# Authorized quality evidence validation

The `sap_brim_quality_v2.jsonl` benchmark names source-checked, page-referenced evidence. It is not SME validated. Those source files are private and intentionally excluded from Git. Ordinary CI validates dataset structure, required claims, categories and evidence references. It deselects `external_corpus` checks explicitly; that does not verify benchmark evidence availability or answer quality.

On an authorized evaluation machine with the normal backend test dependencies and an isolated PostgreSQL `_test` database configured, run:

```powershell
$env:QUALITY_EVIDENCE_DIR='D:\authorized-corpus\documents'
python -m pytest backend/tests/test_sap_brim_quality_v2_dataset.py -m external_corpus -q
```

Linux equivalent:

```bash
QUALITY_EVIDENCE_DIR=/authorized-corpus/documents python -m pytest \
  backend/tests/test_sap_brim_quality_v2_dataset.py -m external_corpus -q
```

The evidence check fails if any named original file is missing. Do not substitute synthetic documents under the original filenames. Preserve the benchmark's evidence names, page references, expected claims and review status. Only use authorized copies; do not upload proprietary documents to the repository or public CI artifacts.

This check preserves the prior file-availability guarantee. It does not authenticate PDF bytes, validate page text against claims, or run a live retrieval/answer benchmark; no authoritative source checksum manifest exists in this dataset. Those require separately reviewed evidence and evaluation results. A missing corpus must be reported as unavailable, never passed.
