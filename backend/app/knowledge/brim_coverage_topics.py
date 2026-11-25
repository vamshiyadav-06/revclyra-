"""Preliminary BRIM topic inventory (Phase 1).

A first, hand-written list of must-know topics per folder, matched by keyword patterns. A match is *evidence that
a topic is discussed*, not verified knowledge (spec §10.7): the admin UI calls the metric "Preliminary Topic
Coverage". Phase 2 replaces this module with an official SAP taxonomy stored in the database; the topic ids and
TAXONOMY_VERSION recorded with each piece of evidence keep Phase 1 rows interpretable after that.

Patterns are phrases or specific identifiers only, never a bare abbreviation such as "CI" or "RAR".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Literal, Sequence, Tuple

# 2: generic patterns qualified with BRIM context; both word orders for hand-offs.
# 3: CI / SOM / RAR phrases that are generic outside BRIM need BRIM context (checkpoint 3 review M3); offer-to-cash.
TAXONOMY_VERSION = "3"
DEFAULT_MIN_CHUNKS = 3

TopicStatus = Literal["matching", "requires_verification", "limited", "none"]


@dataclass(frozen=True)
class Topic:
    id: str
    label: str
    patterns: Tuple[re.Pattern, ...]
    min_chunks: int = DEFAULT_MIN_CHUNKS


def _t(topic_id: str, label: str, *patterns: str, flags: int = re.I | re.S) -> Topic:
    return Topic(topic_id, label, tuple(re.compile(p, flags) for p in patterns))


def _near(a: str, b: str, gap: int = 160) -> Tuple[str, str]:
    """Both word orders of 'a near b' (within `gap` characters, across line breaks)."""
    return rf"{a}.{{0,{gap}}}{b}", rf"{b}.{{0,{gap}}}{a}"


_SPAN = re.I | re.S  # every pattern may span a line break inside a chunk

# BRIM context words used to qualify terms that are generic outside BRIM (checkpoint 1 review M2).
_CHARGING = r"\b(?:convergent\s+charging|charg(?:e|ing)\s+plans?|chargeable\s+items?|rating)\b"
_SOM_CONTRACT = r"\b(?:provider|subscription)\s+contracts?\b"
_CONTRACT_ACCOUNT = r"\bcontract\s+accounts?\b"
_MEDIATION_OR_CHARGING = r"\b(?:convergent\s+mediation|mediation|convergent\s+charging|chargeable\s+items?)\b"
_REVENUE_ACCOUNTING = r"\brevenue\s+accounting\b"
_BRIM_SYSTEMS = r"\b(?:convergent\s+(?:charging|invoicing|mediation)|subscriber\s+accounts?|contract\s+accounts?|provider\s+contracts?)\b"
_BRIM_O2C = r"\b(?:subscriptions?|convergent\s+(?:charging|invoicing)|brim|billable\s+items?)\b"
# Checkpoint 3 review M3: phrases the classifier treats as generic need CI / RAR / SOM context to count as evidence.
_CI_CONTEXT = (r"\b(?:convergent\s+invoicing|billable\s+items?|consumption\s+items?|contract\s+accounts?"
               r"|fkkbix\w*|fkkinv\w*)\b")
_RAR_CONTEXT = r"\b(?:revenue\s+accounting|farr_\w+)\b"
_SOM_CONTEXT = r"\b(?:(?:provider|subscription)\s+contracts?|subscriptions?)\b"

CHECKLIST: Dict[str, Tuple[Topic, ...]] = {
    "som": (
        _t("som.provider_contract", "Provider contract", r"\bprovider\s+contracts?\b"),
        _t("som.subscription_contract", "Subscription contract", r"\bsubscription\s+contracts?\b"),
        _t("som.subscription_order", "Subscription order", r"\bsubscription\s+orders?\b"),
        _t("som.solution_quotation", "Solution quotation", r"\bsolution\s+quotations?\b"),
        _t("som.order_distribution", "Order distribution infrastructure", r"\border\s+distribution\s+infrastructure\b"),
        _t("som.master_agreement", "Master agreement", *_near(r"\bmaster\s+agreements?\b", _SOM_CONTEXT)),
        _t("som.change_process", "Change processes", *_near(r"\bchange\s+process(?:es)?\b", _SOM_CONTRACT)),
        _t("som.technical_resource", "Technical resources", *_near(r"\btechnical\s+resources?\b", _SOM_CONTRACT)),
        _t("som.business_agreement", "Business agreement",
           *_near(r"\bbusiness\s+agreements?\b", r"\b(?:provider\s+contracts?|contract\s+accounts?)\b")),
        _t("som.product_modeling", "Subscription product modelling",
           r"\bsubscription\s+products?\b", *_near(r"\bproduct\s+model(?:l)?ing\b", r"\bsubscriptions?\b")),
        _t("som.termination", "Contract termination and cancellation",
           r"\b(?:contract|subscription)\s+(?:termination|cancellation)s?\b"),
        _t("som.order_management_objects", "Order management objects and transactions",
           r"\bcrmd_order\b", r"\bservice\s+order\s+management\b"),
    ),
    "cc": (
        _t("cc.charge_plan", "Charge plan", r"\bcharg(?:e|ing)\s+plans?\b"),
        _t("cc.price_plan", "Price plan", r"\bprice\s+plans?\b"),
        _t("cc.chargeable_item", "Chargeable items", r"\bchargeable\s+items?\b"),
        _t("cc.charged_item", "Charged items", r"\bcharged\s+items?\b"),
        _t("cc.rating", "Rating logic", r"\brating\s+(?:logic|engine|process)\b"),
        _t("cc.allowance", "Allowances", r"\ballowance\s+(?:plans?|packages?|counters?)\b",
           *_near(r"\ballowances?\b", _CHARGING)),
        _t("cc.mapping_tables", "Range, mapping and translation tables",
           *_near(r"\b(?:range|mapping|translation)\s+tables?\b", _CHARGING)),
        _t("cc.subscriber_account", "Subscriber and prepaid accounts", r"\b(?:subscriber|prepaid)\s+accounts?\b"),
        _t("cc.refill", "Refill and top-up", r"\brefill(?:s|ed|ing)?\b",
           r"\btop[-\s]?ups?\s+(?:of\s+)?(?:the\s+)?(?:prepaid|subscriber)\s+(?:accounts?|balances?)\b"),
        _t("cc.core_tool", "Core tool", r"\bcore\s+tool\b"),
        _t("cc.online_charging", "Online and real-time charging",
           r"\bonline\s+charging\b", r"\breal[-\s]time\s+charging\b", r"\bdiameter\s+(?:protocol|interface)\b"),
        _t("cc.tiered_pricing", "Tiered pricing", r"\btier(?:ed)?\s+pric(?:ing|es)\b", r"\bpricing\s+tiers?\b"),
        _t("cc.runtime_components", "Rater, guider and bulk loader",
           r"(?<![-\w])rater\s+(?:instances?|components?|nodes?|process(?:es)?)\b", r"\bguider\b", r"\bbulk\s*loader\b"),
    ),
    "ci": (
        _t("ci.billable_item", "Billable items", r"\bbillable\s+items?\b"),
        _t("ci.consumption_item", "Consumption items", r"\bconsumption\s+items?\b"),
        _t("ci.item_classes", "Billable and consumption item classes",
           r"\b(?:billable|consumption)\s+item\s+class(?:es)?\b", r"\b(?:BIT|CIT)\s+class(?:es)?\b"),
        _t("ci.billing_process", "Billing process", *_near(r"\bbilling\s+process(?:es)?\b", _CI_CONTEXT)),
        _t("ci.invoicing_process", "Invoicing process", *_near(r"\binvoicing\s+process(?:es)?\b", _CI_CONTEXT)),
        _t("ci.billing_document", "Billing documents", *_near(r"\bbilling\s+documents?\b", _CI_CONTEXT)),
        _t("ci.invoicing_document", "Invoicing documents", *_near(r"\binvoicing\s+documents?\b", _CI_CONTEXT)),
        _t("ci.billing_cycle", "Billing cycles and billing orders",
           *_near(r"\bbilling\s+(?:cycles?|orders?)\b", _CI_CONTEXT)),
        _t("ci.bix_tables", "Billable item tables (FKKBIX)", r"\bd?fkkbix\w*"),
        _t("ci.invoicing_functions", "Invoicing functions (FKKINV)", r"\bfkkinv\w*", r"\binvoicing\s+functions?\b"),
        _t("ci.item_transfer", "Billable item upload and transfer",
           r"\b(?:upload|transfer)\s+(?:of\s+)?billable\s+items?\b"),
        _t("ci.partner_settlement", "Partner settlement", r"\bpartner\s+settlements?\b"),
    ),
    "fica": (
        _t("fica.contract_account", "Contract account", r"\bcontract\s+accounts?\b"),
        _t("fica.dunning", "Dunning", *_near(r"\bdunning\b", _CONTRACT_ACCOUNT), r"\bfpv[abc]\b"),
        _t("fica.payment_lot", "Payment lots", r"\bpayment\s+lots?\b"),
        _t("fica.returns_lot", "Returns lots", r"\breturns?\s+lots?\b"),
        _t("fica.clearing_control", "Clearing control", r"\bclearing\s+control\b"),
        _t("fica.open_items", "Open items", *_near(r"\bopen\s+items?\b", _CONTRACT_ACCOUNT)),
        _t("fica.reconciliation_key", "Reconciliation keys", r"\breconciliation\s+keys?\b"),
        _t("fica.posting_area", "Posting areas", r"\bposting\s+areas?\b"),
        _t("fica.transactions", "Main and sub-transactions", r"\bmain\s+transactions?\b", r"\bsub[-\s]?transactions?\b"),
        _t("fica.payment_run", "Payment run", r"\bpayment\s+runs?\b", r"\bfpy1\b"),
        _t("fica.collections", "Collections", r"\bcollection\s+agenc(?:y|ies)\b", r"\bcollections\s+management\b"),
        _t("fica.budget_billing", "Budget billing", r"\bbudget\s+billing\b"),
        _t("fica.tables", "FI-CA document tables (DFKKOP/DFKKKO)", r"\bdfkkop\w*", r"\bdfkkko\b"),
        _t("fica.mass_activities", "Mass activities", r"\bmass\s+activit(?:y|ies)\b", r"\bfpl9\b", r"\bfp05\b"),
    ),
    "cm": (
        _t("cm.convergent_mediation", "Convergent Mediation", r"\bconvergent\s+mediation\b"),
        _t("cm.digital_route", "DigitalRoute MediationZone", r"\bdigital\s*route\b", r"\bmediation\s*zone\b"),
        _t("cm.cdr", "Call detail records", r"\bcall\s+detail\s+records?\b"),
        _t("cm.usage_records", "Usage events and records",
           *_near(r"\busage\s+(?:events?|records?)\b", _MEDIATION_OR_CHARGING)),
        _t("cm.event_collection", "Event collection", r"\bevent\s+(?:collection|collectors?)\b"),
        _t("cm.deduplication", "Deduplication", r"\b(?:event|record|usage|cdr)s?\s+de-?duplication\b",
           r"\bde-?duplication\s+of\s+(?:usage\s+)?(?:events?|records?|cdrs?)\b"),
        _t("cm.enrichment", "Event enrichment", r"\b(?:event|record|usage)\s+enrichment\b"),
        _t("cm.mediation_flow", "Mediation workflows", r"\bmediation\s+(?:workflows?|flows?|engine|nodes?)\b"),
        _t("cm.aggregation", "Usage aggregation", r"\b(?:usage|event)\s+aggregation\b"),
        _t("cm.rejected_records", "Rejected record handling", r"\brejected\s+(?:records?|events?)\b"),
    ),
    "rar": (
        _t("rar.revenue_accounting", "Revenue Accounting and Reporting", r"\brevenue\s+accounting\b"),
        _t("rar.revenue_recognition", "Revenue recognition", *_near(r"\brevenue\s+recognition\b", _RAR_CONTEXT)),
        _t("rar.performance_obligation", "Performance obligations",
           *_near(r"\bperformance\s+obligations?\b", _RAR_CONTEXT)),
        _t("rar.ssp", "Standalone selling price", *_near(r"\bstand-?\s?alone\s+selling\s+prices?\b", _RAR_CONTEXT)),
        _t("rar.rai", "Revenue accounting items", r"\brevenue\s+accounting\s+items?\b"),
        _t("rar.standards", "IFRS 15 / ASC 606", *_near(r"\b(?:ifrs\s*15|asc\s*606)\b", _RAR_CONTEXT)),
        _t("rar.contract_balances", "Contract liabilities and assets",
           *_near(r"\bcontract\s+(?:liabilit(?:y|ies)|assets?)\b", _RAR_CONTEXT)),
        _t("rar.farr_tables", "RAR tables and programs (FARR_)", r"\bfarr_\w+"),
        _t("rar.allocation", "Transaction price allocation",
           r"\btransaction\s+price\s+allocation\b", r"\ballocation\s+of\s+the\s+transaction\s+price\b",
           *_near(r"\bprice\s+allocation\b", r"\bperformance\s+obligations?\b")),
        _t("rar.fulfillment", "Fulfilment events", r"\bfulfil(?:l)?ment\s+(?:events?|types?)\b"),
        _t("rar.revenue_posting", "Revenue posting", r"\brevenue\s+posting\b",
           *_near(r"\bposting\s+run\b", _REVENUE_ACCOUNTING)),
        _t("rar.contract_changes", "Contract modification, combination and reversal",
           r"\bcontract\s+(?:modifications?|combinations?|reversals?)\b"),
    ),
    "cross_module": (
        _t("cross_module.som_cc_replication", "SOM to CC: provider contract replication",
           *_near(r"\bprovider\s+contracts?\b", r"\b(?:convergent\s+charging|charging\s+contracts?)\b"),
           r"\b(?:replicat|distribut)\w*\b.{0,60}\b(?:to|into)\s+(?:sap\s+)?convergent\s+charging\b"),
        _t("cross_module.cc_ci_chargeable_items", "CC to CI: chargeable items to billable items",
           *_near(r"\bchargeable\s+items?\b", r"\b(?:billable\s+items?|convergent\s+invoicing)\b"),
           *_near(r"\b(?:billable|consumption)\s+items?\b", r"\bconvergent\s+charging\b")),
        _t("cross_module.ci_fica_posting", "CI to FI-CA: invoice posting",
           *_near(r"\b(?:invoicing|billing)\s+documents?\b.{0,80}\bpost\w*\b", _CONTRACT_ACCOUNT),
           r"\binvoicing\s+in\s+contract\s+accounts\b"),
        _t("cross_module.rar_integration", "CI / FI-CA / SOM to RAR: revenue integration",
           *_near(r"\b(?:convergent\s+invoicing|contract\s+account\w*|provider\s+contracts?|billable\s+items?)\b",
                  _REVENUE_ACCOUNTING)),
        _t("cross_module.cm_cc_events", "CM to CC: usage events to charging",
           *_near(r"\b(?:convergent\s+)?mediation\b", r"\b(?:convergent\s+charging|chargeable\s+items?)\b"),
           r"\b(?:usage\s+(?:events?|records?)|call\s+detail\s+records?)\b.{0,80}\b(?:sent|passed|forwarded|transferred)\s+to\s+(?:sap\s+)?convergent\s+charging\b"),
        _t("cross_module.odi_distribution", "ODI distribution to downstream systems",
           *_near(r"\border\s+distribution\s+infrastructure\b",
                  r"\b(?:convergent\s+charging|convergent\s+invoicing|contract\s+accounts?)\b")),
        _t("cross_module.business_partner_sync", "Business partner and master data replication",
           *_near(r"\bbusiness\s+partners?\b.{0,80}\b(?:replicat|synchroni[sz])\w*", _BRIM_SYSTEMS)),
        _t("cross_module.order_to_cash", "End-to-end order-to-cash",
           *_near(r"\b(?:order|quote|offer)[-\s]to[-\s]cash\b", _BRIM_O2C), r"\bend[-\s]to[-\s]end\s+brim\b"),
    ),
}


def topics_by_id() -> Dict[str, Topic]:
    return {t.id: t for topics in CHECKLIST.values() for t in topics}


def count_topic_hits(chunk_texts: Sequence[str]) -> Dict[str, int]:
    """Chunks matching each topic (a chunk counts at most once per topic). Topics without a match are omitted."""
    hits: Dict[str, int] = {}
    for topics in CHECKLIST.values():
        for topic in topics:
            n = sum(1 for text in chunk_texts if text and any(p.search(text) for p in topic.patterns))
            if n:
                hits[topic.id] = n
    return hits


def topic_status(matched_chunks: int, authoritative_chunks: int, min_chunks: int) -> TopicStatus:
    """Evidence level of one topic (spec §10.7). Keyword evidence only; never 'covered'."""
    if matched_chunks <= 0:
        return "none"
    if matched_chunks < min_chunks:
        return "limited"
    return "matching" if authoritative_chunks > 0 else "requires_verification"
