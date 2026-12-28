"""Document-specific retrieval evaluation of a staged knowledge update.

After the update's document is chunked, `prepare` extracts what the document is about (SAP topics, modules, business
objects, transactions, tables, APIs, headings, concepts) and turns it into evaluation questions specific to that
document. `evaluate` asks every question twice, once against the published knowledge base (the baseline) and once with
the staged passages included (without publishing them), scores both runs with the registered metrics and decides with
configurable rules whether retrieval improved or was maintained. Everything is stored in the update's evaluation for
the administrator to inspect.

Modules: config (thresholds), profile (extraction), questions (generation), metrics (registry), retriever (the two
rankings), runner (comparison, decision, report).
"""
from backend.app.services.knowledge_intel.retrieval_eval.runner import CHECK_NAME, REPORT_KEY, evaluate, prepare

__all__ = ["CHECK_NAME", "REPORT_KEY", "evaluate", "prepare"]
