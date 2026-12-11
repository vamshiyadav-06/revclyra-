import sys
import json
import time
import random
import logging
import hashlib
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional
from collections import defaultdict

# Ensure sys.path includes project root
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


from backend.app.database import SessionLocal, init_db
from backend.app.services.rag_service import rag_service
from backend.app.services.retrieval_service import retrieval_service
from backend.app.config import settings
from backend.evaluation.retrieval_evaluator import retrieval_evaluator
from backend.evaluation.answer_quality_evaluator import answer_quality_evaluator

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("evaluation")

DATASET_DIR = Path(__file__).resolve().parent / "datasets"
RESULTS_PATH = Path(__file__).resolve().parent / "evaluation_results.json"
BASELINE_PATH = Path(__file__).resolve().parent / "baseline_evaluation_results.json"


def load_dataset(split: str = "dev", dataset_path: Optional[str] = None) -> List[Dict[str, Any]]:
    if dataset_path:
        path = Path(dataset_path)
    elif split == "dev":
        path = DATASET_DIR / "dev_questions.jsonl"
    elif split == "heldout":
        path = DATASET_DIR / "heldout_questions.jsonl"
    else:
        path = DATASET_DIR / "sap_brim_questions.jsonl"

    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                items.append(json.loads(line))
    return items


def bootstrap_ci(values: List[float], n_resamples: int = 1000, alpha: float = 0.05) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """
    Computes 95% bootstrap confidence interval (mean, lower_ci, upper_ci)
    using 1,000 percentile resamples with replacement.
    """
    if not values:
        return None, None, None
    if len(values) == 1:
        v = round(values[0], 4)
        return v, v, v

    mean_val = sum(values) / len(values)
    resample_means = []
    k = len(values)
    for _ in range(n_resamples):
        sample = random.choices(values, k=k)
        resample_means.append(sum(sample) / k)

    resample_means.sort()
    lower_idx = int((alpha / 2.0) * n_resamples)
    upper_idx = int((1.0 - (alpha / 2.0)) * n_resamples) - 1

    lower_ci = resample_means[max(0, lower_idx)]
    upper_ci = resample_means[min(len(resample_means) - 1, upper_idx)]

    return round(mean_val, 4), round(lower_ci, 4), round(upper_ci, 4)


def _mean(values: List[float]) -> Optional[float]:
    return round(sum(values) / len(values), 4) if values else None


def _evaluation_metadata(split: str, dataset_path: Optional[str] = None) -> Dict[str, Any]:
    """Record reproducibility identifiers while selecting only non-secret settings."""
    selected_dataset = Path(dataset_path) if dataset_path else DATASET_DIR / ({
        "dev": "dev_questions.jsonl", "heldout": "heldout_questions.jsonl"
    }.get(split, "sap_brim_questions.jsonl"))
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT_DIR, check=True, capture_output=True, text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "NOT_RECORDED"
    try:
        dataset_hash = hashlib.sha256(selected_dataset.read_bytes()).hexdigest()
    except OSError:
        dataset_hash = "NOT_RECORDED"
    # The prompts that generate knowledge-base answers (key name kept so older reports stay comparable).
    from backend.app.services import llm_service
    live_prompts = "\n".join((llm_service.SYSTEM_PROMPT, llm_service.REFERENCE_SYSTEM_PROMPT,
                              llm_service.EVIDENCE_AWARE_ANSWER_INSTRUCTIONS))
    prompt_hash = hashlib.sha256(live_prompts.encode("utf-8")).hexdigest()
    corpus_version = str(getattr(settings, "EVALUATION_CORPUS_VERSION", "") or "NOT_RECORDED")
    return {
        "evaluation_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": commit,
        "dataset_version": {"file": selected_dataset.name, "sha256": dataset_hash},
        "corpus_version": corpus_version,
        "prompt_version": {"grounded_answer_sha256": prompt_hash},
        "model_configuration": {
            "groq_models": [item.strip() for item in settings.LLM_GROQ_MODELS.split(",") if item.strip()],
            "gemini_models": [item.strip() for item in settings.LLM_GEMINI_MODELS.split(",") if item.strip()],
            "openrouter_models": [item.strip() for item in settings.LLM_OPENROUTER_MODELS.split(",") if item.strip()],
            "embedding_model": settings.EMBEDDING_MODEL,
            "embedding_version": settings.EMBEDDING_VERSION,
        },
        "runtime_settings": {
            "top_k": settings.TOP_K,
            "rerank_top_k": settings.RERANK_TOP_K,
            "internal_evidence_threshold": settings.INTERNAL_EVIDENCE_THRESHOLD,
            "answer_grounding_threshold": settings.ANSWER_GROUNDING_THRESHOLD,
            "retrieval_calibrated_threshold": settings.RETRIEVAL_CALIBRATED_THRESHOLD,
        },
    }


def run_benchmark(
    sample_size: int = 30,
    split: str = "dev",
    save_as_baseline: bool = False,
    dataset_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes the configured SAP question set. Retrieval metrics require independently reviewed page labels.
    Evaluates:
    - Retrieval: Recall@5, Recall@10, MRR
    - Answer Quality: Key-Fact Coverage, Cross-Model LLM-Judge Correctness
    - Faithfulness: Supported, Unsupported, Contradicted claim rates
    - Technical Identifiers: Precision and Recall with explicit denominators stated
    - Correct Refusal Rate: Out-of-scope, false-premise, and unanswerable questions
    - Latency: p50 and p95 in ms
    - Cost: Estimated USD cost per query
    - Statistics: 95% Bootstrap Confidence Intervals across all metrics
    """
    init_db()
    db = SessionLocal()
    dataset = load_dataset(split=split, dataset_path=dataset_path)

    # Prioritize the telecom scenario if in dev split
    telecom_case = next((it for it in dataset if it.get("id") == "hard_scenario_001"), None)

    # Stratified selection across categories
    categories = defaultdict(list)
    for item in dataset:
        cat = item.get("category", "general")
        categories[cat].append(item)

    selected_test_cases = []
    if telecom_case and split == "dev":
        selected_test_cases.append(telecom_case)

    per_cat = max(2, sample_size // len(categories))
    for cat, items in categories.items():
        for item in items:
            if item.get("id") == "hard_scenario_001":
                continue  # already added
            if sum(1 for c in selected_test_cases if c.get("category") == cat) < per_cat:
                selected_test_cases.append(item)

    # Limit to sample_size
    selected_test_cases = selected_test_cases[:max(len(categories), sample_size)]

    logger.info(f"Running evaluation benchmark on {len(selected_test_cases)} representative SAP questions ({split} split)...")

    # Metric lists for aggregation
    rec_at_5_list = []
    rec_at_10_list = []
    mrr_list = []
    key_fact_proxy_list = []
    llm_judge_list = []
    supported_rate_list = []
    unsupported_rate_list = []
    contradicted_rate_list = []
    id_precision_list = []
    id_recall_list = []
    refusal_rate_list = []
    latencies = []
    cost_list = []

    # Per-category accumulators
    cat_metrics = defaultdict(lambda: {
        "recall_at_5": [],
        "mrr": [],
        "key_fact_proxy": [],
        "llm_judge": [],
        "unsupported_rate": [],
        "id_precision": [],
        "latency_ms": [],
        "count": 0
    })

    evaluated_cases = []

    for idx, case in enumerate(selected_test_cases, 1):
        case_id = case.get("id", f"q_{idx:03d}")
        query = case["query"]
        category = case.get("category", "general")
        kws = case.get("keywords", [])
        # gold_chunk_ids in the legacy dev/heldout datasets were harvested from the
        # retriever under test. They are deliberately ignored as circular labels.
        expected_evidence = case.get("expected_evidence", [])
        labels_review_status = case.get("review_status")
        labels_reviewed = labels_review_status in {"sme_validated", "independently_reviewed"}
        must_cover_facts = case.get("must_cover_key_facts", case.get("required_claims", []))
        ref_answer = case.get("reference_answer", "")
        expected_ids = case.get("expected_identifiers", [])
        is_refusal_exp = case.get("is_refusal_expected", not case.get("answerable", True))

        logger.info(f"[{idx}/{len(selected_test_cases)}] Evaluating [{category}] ({case_id}): '{query[:50]}'...")

        try:
            t0 = time.perf_counter()

            # 1. Retrieval Evaluation
            kb_candidates = retrieval_service.hybrid_search(db, query, top_k=settings.TOP_K)
            ret_res = retrieval_evaluator.evaluate(
                query=query,
                retrieved_chunks=kb_candidates,
                expected_keywords=kws,
                gold_chunk_ids=case.get("gold_chunk_ids", []),
                expected_evidence=expected_evidence,
                labels_review_status=labels_review_status,
            )
            if ret_res["status"] == "MEASURED":
                rec_at_5_list.append(ret_res["recall_at_5"])
                rec_at_10_list.append(ret_res["recall_at_10"])
                mrr_list.append(ret_res["mrr"])

            # 2. End-to-end RAG Execution
            rag_resp = rag_service.process_query(db, query)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            latencies.append(elapsed_ms)

            candidate_answer = rag_resp.get("answer", "")
            verification_status = rag_resp.get("verification_status", "verified")

            # 3. Key-Fact Coverage
            cov_res = answer_quality_evaluator.evaluate_key_fact_coverage(
                answer=candidate_answer,
                must_cover_key_facts=must_cover_facts
            )
            if cov_res["key_fact_coverage"] is not None:
                key_fact_proxy_list.append(cov_res["key_fact_coverage"])

            # 4. LLM Judge Correctness (uses cross-model judge)
            generator_model = rag_resp.get("model_used", "groq")
            judge_res = {"llm_judge_score": None}
            if labels_reviewed and (ref_answer or must_cover_facts):
                judge_res = answer_quality_evaluator.evaluate_llm_judge_correctness(
                    query=query,
                    reference_answer=ref_answer,
                    must_cover_key_facts=must_cover_facts,
                    candidate_answer=candidate_answer,
                    generator_model=generator_model
                )
                if judge_res["llm_judge_score"] is not None:
                    llm_judge_list.append(judge_res["llm_judge_score"])

            # 5. Faithfulness (Supported / Unsupported / Contradicted claim rates)
            faith_res = answer_quality_evaluator.evaluate_faithfulness(rag_resp)
            if faith_res["supported_claim_rate"] is not None:
                supported_rate_list.append(faith_res["supported_claim_rate"])
                unsupported_rate_list.append(faith_res["unsupported_claim_rate"])
                contradicted_rate_list.append(faith_res["contradicted_claim_rate"])

            # 6. Technical Identifier Precision & Recall with denominators
            evidence_text = " ".join(
                c.get("snippet", "") + " " + c.get("document", "")
                for c in rag_resp.get("citations", [])
            )
            id_res = answer_quality_evaluator.evaluate_identifiers(
                answer=candidate_answer,
                expected_ids=expected_ids,
                evidence_text=evidence_text
            )
            if id_res["identifier_precision"] is not None:
                id_precision_list.append(id_res["identifier_precision"])
            if labels_reviewed and id_res["identifier_recall"] is not None:
                id_recall_list.append(id_res["identifier_recall"])

            # 7. Correct Refusal Rate
            ref_score = answer_quality_evaluator.evaluate_correct_refusal(
                category=category,
                answer=candidate_answer,
                verification_status=verification_status,
                is_refusal_expected=is_refusal_exp
            )
            if labels_reviewed and ref_score is not None:
                refusal_rate_list.append(ref_score)

            # 8. Query Cost
            cost = answer_quality_evaluator.estimate_cost(query, candidate_answer, generator_model)
            cost_list.append(cost)

            # Update per-category metrics
            if ret_res["status"] == "MEASURED":
                cat_metrics[category]["recall_at_5"].append(ret_res["recall_at_5"])
                cat_metrics[category]["mrr"].append(ret_res["mrr"])
            if cov_res["key_fact_coverage"] is not None:
                cat_metrics[category]["key_fact_proxy"].append(cov_res["key_fact_coverage"])
            if judge_res["llm_judge_score"] is not None:
                cat_metrics[category]["llm_judge"].append(judge_res["llm_judge_score"])
            if faith_res["unsupported_claim_rate"] is not None:
                cat_metrics[category]["unsupported_rate"].append(faith_res["unsupported_claim_rate"])
            if id_res["identifier_precision"] is not None:
                cat_metrics[category]["id_precision"].append(id_res["identifier_precision"])
            cat_metrics[category]["latency_ms"].append(elapsed_ms)
            cat_metrics[category]["count"] += 1

            evaluated_cases.append({
                "id": case_id,
                "category": category,
                "module_tags": case.get("module_tags", []),
                "query": query,
                "latency_ms": round(elapsed_ms, 2),
                "generator_model": rag_resp.get("model_used"),
                "generator_provider": rag_resp.get("provider_used"),
                "label_review_status": labels_review_status or "NOT_RECORDED",
                "recall_at_5": ret_res["recall_at_5"],
                "recall_at_10": ret_res["recall_at_10"],
                "mrr": ret_res["mrr"],
                "ndcg_at_10": ret_res["ndcg_at_10"],
                "retrieval_metrics_status": ret_res["status"],
                "retrieval_label_basis": ret_res["label_basis"],
                "keyword_coverage_proxy_at_5": ret_res["keyword_coverage_proxy_at_5"],
                "key_fact_coverage": None,
                "key_fact_coverage_proxy": cov_res["key_fact_coverage"],
                "llm_judge_score": judge_res["llm_judge_score"],
                "judge_model": judge_res.get("judge_model"),
                "supported_claim_rate": faith_res["supported_claim_rate"],
                "unsupported_claim_rate": faith_res["unsupported_claim_rate"],
                "identifier_precision": id_res["identifier_precision"],
                "id_precision_den": id_res["identifier_precision_denominator"],
                "identifier_recall": id_res["identifier_recall"],
                "id_recall_den": id_res["identifier_recall_denominator"],
                "correct_refusal": ref_score,
                "cost_usd": cost,
                "source_type": rag_resp.get("source_type"),
                "verification_status": verification_status
            })

            # Polite delay to prevent API token bursts
            time.sleep(1.0)

        except Exception as err:
            logger.error(f"Error evaluating '{query}': {err}", exc_info=True)

    db.close()

    # Aggregate Bootstrap Metrics
    r5_mean, r5_low, r5_high = bootstrap_ci(rec_at_5_list)
    r10_mean, r10_low, r10_high = bootstrap_ci(rec_at_10_list)
    mrr_mean, mrr_low, mrr_high = bootstrap_ci(mrr_list)
    fact_proxy_mean, fact_proxy_low, fact_proxy_high = bootstrap_ci(key_fact_proxy_list)
    judge_mean, judge_low, judge_high = bootstrap_ci(llm_judge_list)
    supp_mean, supp_low, supp_high = bootstrap_ci(supported_rate_list)
    unsup_mean, unsup_low, unsup_high = bootstrap_ci(unsupported_rate_list)
    id_p_mean, id_p_low, id_p_high = bootstrap_ci(id_precision_list)
    id_r_mean, id_r_low, id_r_high = bootstrap_ci(id_recall_list)
    ref_mean, ref_low, ref_high = bootstrap_ci(refusal_rate_list)

    latencies_sorted = sorted(latencies)
    p50_lat = latencies_sorted[len(latencies_sorted) // 2] if latencies_sorted else 0.0
    p95_lat = latencies_sorted[int(len(latencies_sorted) * 0.95)] if latencies_sorted else 0.0
    cost_total = sum(cost_list)
    cost_avg = round(cost_total / len(cost_list), 6) if cost_list else 0.0

    retrieval_status = "MEASURED" if rec_at_5_list else "NOT ESTABLISHED"
    final_metrics = {
        "1_Retrieval_Recall_at_5": {"status": retrieval_status, "mean": r5_mean, "ci_95": [r5_low, r5_high]},
        "2_Retrieval_Recall_at_10": {"status": retrieval_status, "mean": r10_mean, "ci_95": [r10_low, r10_high]},
        "3_Retrieval_MRR": {"status": retrieval_status, "mean": mrr_mean, "ci_95": [mrr_low, mrr_high]},
        "3b_Retrieval_nDCG_at_10": {"status": "MEASURED" if any(c.get("ndcg_at_10") is not None for c in evaluated_cases) else "NOT ESTABLISHED",
                                      "mean": _mean([c["ndcg_at_10"] for c in evaluated_cases if c.get("ndcg_at_10") is not None])},
        "4_Key_Fact_Coverage": {"status": "NOT ESTABLISHED", "mean": None,
                                "reason": "No semantic coverage judge with independently reviewed facts is configured."},
        "4b_Token_Overlap_Coverage_Proxy": {"status": "PROXY", "mean": fact_proxy_mean,
                                            "ci_95": [fact_proxy_low, fact_proxy_high]},
        "5_LLM_Judge_Correctness": {"status": "MEASURED" if llm_judge_list else "NOT ESTABLISHED",
                                    "mean": judge_mean, "ci_95": [judge_low, judge_high]},
        "6_Supported_Claim_Rate": {"status": "RUNTIME_VERIFIER_PROXY" if supported_rate_list else "NOT ESTABLISHED",
                                   "mean": supp_mean, "ci_95": [supp_low, supp_high]},
        "7_Unsupported_Claim_Rate": {"status": "RUNTIME_VERIFIER_PROXY" if unsupported_rate_list else "NOT ESTABLISHED",
                                     "mean": unsup_mean, "ci_95": [unsup_low, unsup_high]},
        "8_Identifier_Precision": {"status": "CITATION_EXCERPT_PROXY" if id_p_mean is not None else "NOT ESTABLISHED",
                                    "mean": id_p_mean, "ci_95": [id_p_low, id_p_high],
                                    "denominator": "total identifiers in answer; exact citation-excerpt match"},
        "9_Identifier_Recall": {"status": "MEASURED" if id_recall_list else "NOT ESTABLISHED",
                                "mean": id_r_mean, "ci_95": [id_r_low, id_r_high],
                                "denominator": "total expected identifiers from reviewed labels"},
        "10_Correct_Refusal_Rate": {"status": "MEASURED" if refusal_rate_list else "NOT ESTABLISHED",
                                    "mean": ref_mean, "ci_95": [ref_low, ref_high]},
        "11_Latency_p50_ms": round(p50_lat, 2),
        "12_Latency_p95_ms": round(p95_lat, 2),
        "13_Cost_Per_Query_USD": {"mean": cost_avg, "basis": "rough estimate from a static provider rate card"},
        "sample_size": len(selected_test_cases),
        "dataset_split": split,
        "retrieval_label_policy": "only independently_reviewed document/page labels count; legacy retriever-generated chunk IDs are ignored",
    }

    # Per-Category breakdown
    category_summary = {}
    for cat, d in cat_metrics.items():
        cnt = d["count"]
        if cnt > 0:
            category_summary[cat] = {
                "count": cnt,
                "recall_at_5": _mean(d["recall_at_5"]),
                "mrr": _mean(d["mrr"]),
                "key_fact_coverage": None,
                "key_fact_coverage_proxy": _mean(d["key_fact_proxy"]),
                "llm_judge_score": _mean(d["llm_judge"]),
                "unsupported_rate": _mean(d["unsupported_rate"]),
                "id_precision": _mean(d["id_precision"]),
                "latency_p50_ms": round(sorted(d["latency_ms"])[cnt // 2], 2)
            }

    output_payload = {
        "metadata": _evaluation_metadata(split, dataset_path),
        "metrics": final_metrics,
        "categories": category_summary,
        "cases": evaluated_cases
    }

    # Save to JSON
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(output_payload, f, indent=2)

    if save_as_baseline:
        with open(BASELINE_PATH, "w", encoding="utf-8") as f:
            json.dump(output_payload, f, indent=2)
        logger.info(f"Saved baseline results to {BASELINE_PATH}")

    # Generate Markdown Table Output
    md_table = generate_markdown_report(final_metrics, category_summary)
    print("\n" + md_table)

    return output_payload


def generate_markdown_report(metrics: Dict[str, Any], categories: Dict[str, Any]) -> str:
    lines = []
    lines.append("### PHASE 0 EVALUATION RESULTS TABLE")
    lines.append(f"**Split:** `{metrics.get('dataset_split')}` | **Sample Size:** {metrics.get('sample_size')} questions | **Bootstrap Iterations:** 1,000")
    lines.append("")
    lines.append("| Metric | Mean | 95% Confidence Interval | Denominator / Basis |")
    lines.append("| :--- | :--- | :--- | :--- |")
    
    ci_fmt = lambda k: (
        f"[{metrics[k]['ci_95'][0]:.4f}, {metrics[k]['ci_95'][1]:.4f}]"
        if isinstance(metrics.get(k), dict) and "ci_95" in metrics[k]
        and all(value is not None for value in metrics[k]["ci_95"])
        else "NOT ESTABLISHED"
    )
    mean_fmt = lambda k: (
        f"{metrics[k]['mean']:.4f}"
        if isinstance(metrics.get(k), dict) and metrics[k].get("mean") is not None
        else "NOT ESTABLISHED"
    )

    lines.append(f"| **Retrieval Recall@5** | `{mean_fmt('1_Retrieval_Recall_at_5')}` | `{ci_fmt('1_Retrieval_Recall_at_5')}` | {metrics.get('1_Retrieval_Recall_at_5', {}).get('status', 'NOT ESTABLISHED')} |")
    lines.append(f"| **Retrieval Recall@10** | `{mean_fmt('2_Retrieval_Recall_at_10')}` | `{ci_fmt('2_Retrieval_Recall_at_10')}` | {metrics.get('2_Retrieval_Recall_at_10', {}).get('status', 'NOT ESTABLISHED')} |")
    lines.append(f"| **Retrieval MRR** | `{mean_fmt('3_Retrieval_MRR')}` | `{ci_fmt('3_Retrieval_MRR')}` | {metrics.get('3_Retrieval_MRR', {}).get('status', 'NOT ESTABLISHED')} |")
    ndcg = metrics.get("3b_Retrieval_nDCG_at_10", {}).get("mean")
    ndcg_text = f"{ndcg:.4f}" if ndcg is not None else "NOT ESTABLISHED"
    lines.append(f"| **Retrieval nDCG@10** | `{ndcg_text}` | - | {metrics.get('3b_Retrieval_nDCG_at_10', {}).get('status', 'NOT ESTABLISHED')} |")
    lines.append(f"| **Key-Fact Coverage** | `{mean_fmt('4_Key_Fact_Coverage')}` | `{ci_fmt('4_Key_Fact_Coverage')}` | Semantic coverage NOT ESTABLISHED |")
    proxy_mean = metrics.get("4b_Token_Overlap_Coverage_Proxy", {}).get("mean")
    proxy_text = f"{proxy_mean:.4f}" if proxy_mean is not None else "NOT ESTABLISHED"
    lines.append(f"| **Token-Overlap Coverage Proxy** | `{proxy_text}` | - | Proxy only; not semantic correctness |")
    lines.append(f"| **LLM-Judge Correctness** | `{mean_fmt('5_LLM_Judge_Correctness')}` | `{ci_fmt('5_LLM_Judge_Correctness')}` | Cross-Model Judge Score (0-1) |")
    lines.append(f"| **Supported Claim Rate** | `{mean_fmt('6_Supported_Claim_Rate')}` | `{ci_fmt('6_Supported_Claim_Rate')}` | Total Factual Claims |")
    lines.append(f"| **Unsupported Claim Rate** | `{mean_fmt('7_Unsupported_Claim_Rate')}` | `{ci_fmt('7_Unsupported_Claim_Rate')}` | Total Factual Claims |")
    lines.append(f"| **Identifier Precision** | `{mean_fmt('8_Identifier_Precision')}` | `{ci_fmt('8_Identifier_Precision')}` | Total Technical IDs Mentioned |")
    lines.append(f"| **Identifier Recall** | `{mean_fmt('9_Identifier_Recall')}` | `{ci_fmt('9_Identifier_Recall')}` | Total Expected Technical IDs |")
    lines.append(f"| **Correct-Refusal Rate** | `{mean_fmt('10_Correct_Refusal_Rate')}` | `{ci_fmt('10_Correct_Refusal_Rate')}` | Out-of-Scope / False Premise |")
    lines.append(f"| **Latency p50** | `{metrics.get('11_Latency_p50_ms')} ms` | - | Median Response Latency |")
    lines.append(f"| **Latency p95** | `{metrics.get('12_Latency_p95_ms')} ms` | - | 95th Percentile Latency |")
    cost_mean = metrics.get("13_Cost_Per_Query_USD", {}).get("mean")
    cost_text = f"${cost_mean:.6f}" if cost_mean is not None else "NOT ESTABLISHED"
    lines.append(f"| **Estimated Cost per Query** | `{cost_text}` | - | Static provider rate-card estimate; not invoice cost |")
    lines.append("")
    lines.append("#### Per-Category Performance Breakdown")
    lines.append("")
    lines.append("| Category | Count | Recall@5 | MRR | Key-Fact Proxy | LLM Judge | Unsupported Rate | ID Precision | Latency p50 |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |")

    for cat, cdata in sorted(categories.items()):
        fmt = lambda value: "NOT ESTABLISHED" if value is None else f"{value:.2f}"
        lines.append(
            f"| `{cat}` | {cdata['count']} | {fmt(cdata['recall_at_5'])} | {fmt(cdata['mrr'])} | "
            f"{fmt(cdata['key_fact_coverage_proxy'])} | {fmt(cdata['llm_judge_score'])} | "
            f"{fmt(cdata['unsupported_rate'])} | {fmt(cdata['id_precision'])} | {cdata['latency_p50_ms']:.0f} ms |"
        )

    return "\n".join(lines)


if __name__ == "__main__":
    split_arg = "dev"
    sample_arg = 20
    is_base = False
    dataset_arg = None
    if "--split" in sys.argv:
        idx = sys.argv.index("--split")
        if idx + 1 < len(sys.argv):
            split_arg = sys.argv[idx + 1]
    if "--samples" in sys.argv:
        idx = sys.argv.index("--samples")
        if idx + 1 < len(sys.argv):
            sample_arg = int(sys.argv[idx + 1])
    if "--save-baseline" in sys.argv:
        is_base = True
    if "--dataset" in sys.argv:
        idx = sys.argv.index("--dataset")
        if idx + 1 < len(sys.argv):
            dataset_arg = sys.argv[idx + 1]

    run_benchmark(sample_size=sample_arg, split=split_arg, save_as_baseline=is_base, dataset_path=dataset_arg)
