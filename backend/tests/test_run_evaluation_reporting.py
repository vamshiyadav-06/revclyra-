from backend.app.config import settings
from backend.evaluation.run_evaluation import _evaluation_metadata, bootstrap_ci, generate_markdown_report, load_dataset


def test_empty_bootstrap_result_is_not_a_zero_score():
    assert bootstrap_ci([]) == (None, None, None)


def test_report_prints_unestablished_metrics_without_formatting_errors():
    metrics = {
        "dataset_split": "dev",
        "sample_size": 2,
        "1_Retrieval_Recall_at_5": {"status": "NOT ESTABLISHED", "mean": None, "ci_95": [None, None]},
        "2_Retrieval_Recall_at_10": {"status": "NOT ESTABLISHED", "mean": None, "ci_95": [None, None]},
        "3_Retrieval_MRR": {"status": "NOT ESTABLISHED", "mean": None, "ci_95": [None, None]},
        "3b_Retrieval_nDCG_at_10": {"status": "NOT ESTABLISHED", "mean": None},
    }
    report = generate_markdown_report(metrics, {})
    assert report.count("NOT ESTABLISHED") >= 4
    assert "Retrieval nDCG@10" in report


def test_metadata_records_non_secret_reproducibility_fields():
    metadata = _evaluation_metadata("dev")
    assert metadata["git_commit"]
    assert metadata["dataset_version"]["sha256"]
    assert metadata["prompt_version"]["grounded_answer_sha256"]
    assert metadata["evaluation_timestamp_utc"].endswith("+00:00")
    assert metadata["corpus_version"] == "NOT_RECORDED"
    assert "api_key" not in str(metadata).lower()
    assert "database_url" not in str(metadata).lower()


def test_prompt_version_hashes_the_live_answer_prompts():
    # The hash must change when the prompts that actually generate answers change (not an unused file).
    import hashlib
    from backend.app.services import llm_service

    live = "\n".join((llm_service.SYSTEM_PROMPT, llm_service.REFERENCE_SYSTEM_PROMPT,
                      llm_service.EVIDENCE_AWARE_ANSWER_INSTRUCTIONS))
    expected = hashlib.sha256(live.encode("utf-8")).hexdigest()
    assert _evaluation_metadata("dev")["prompt_version"]["grounded_answer_sha256"] == expected


def test_metadata_records_configured_corpus_version(monkeypatch):
    monkeypatch.setattr(settings, "EVALUATION_CORPUS_VERSION", "sap-brim-corpus-2026-11-13")
    assert _evaluation_metadata("dev")["corpus_version"] == "sap-brim-corpus-2026-11-13"


def test_custom_jsonl_dataset_can_supply_independent_labels(tmp_path):
    dataset = tmp_path / "reviewed.jsonl"
    dataset.write_text('{"id":"case-1","query":"q","review_status":"sme_validated",'
                       '"expected_evidence":[{"document":"D.pdf","page":2}] }\n', encoding="utf-8")
    rows = load_dataset(dataset_path=str(dataset))
    metadata = _evaluation_metadata("dev", str(dataset))
    assert rows[0]["review_status"] == "sme_validated"
    assert metadata["dataset_version"]["file"] == "reviewed.jsonl"
    assert len(metadata["dataset_version"]["sha256"]) == 64
