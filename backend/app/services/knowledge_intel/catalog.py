"""Recommended settings for known SAP sources, keyed by KnowledgeSource.key. Static data: nothing is fetched and
nothing is written to a source. The admin page pre-fills empty form fields with these values; the administrator edits
them and decides what is saved. To support another product, add one Recommendation to CATALOG.

Authorization, "enabled" and "show in answers to regular users" are never recommended: they state what the
organisation's agreement with SAP allows, which only an administrator knows."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from backend.app.services.knowledge_intel import sources

_BRIM_PAGE = "https://help.sap.com/docs/BRIM"
_S4_PAGE = "https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE"
_PROCESSING = ("discover", "collect", "store", "embed")
_CHECK = " Confirm that your agreement with SAP covers the selected permissions before you set Authorized."


@dataclass(frozen=True)
class Recommendation:
    official_location: str
    keywords: Tuple[str, ...]
    notes: str
    interval_hours: int = 24
    mechanism: str = sources.AUTO_DISCOVERY
    permissions: Tuple[str, ...] = _PROCESSING


CATALOG: Dict[str, Recommendation] = {
    "sap-brim": Recommendation(
        _BRIM_PAGE, ("SAP BRIM", "Billing and Revenue Innovation Management", "Convergent Charging",
                     "Convergent Invoicing", "FI-CA", "Subscription Order Management"),
        "Public SAP Help documentation for SAP Billing and Revenue Innovation Management." + _CHECK),
    "sap-cc": Recommendation(
        "https://help.sap.com/cc", ("SAP Convergent Charging", "SAP CC", "Convergent Charging What's New",
                                    "Convergent Charging Core Tool"),
        "Public SAP Help documentation for SAP Convergent Charging." + _CHECK),
    "sap-ci": Recommendation(
        f"{_S4_PAGE}/09d5264e467d4491a82a32335a52e45f/b759a44fc5fb40128f99e90f5233b365.html",
        ("Convergent Invoicing", "billable items", "FI-CA invoicing", "consumption items"),
        "Public SAP Help documentation for Convergent Invoicing in SAP S/4HANA." + _CHECK),
    "sap-cm": Recommendation(
        _BRIM_PAGE, ("SAP Convergent Mediation", "Convergent Mediation by DigitalRoute", "consumption items"),
        "SAP Help has no separate page for Convergent Mediation that we know of, so the SAP BRIM page is suggested."
        + _CHECK),
    "sap-fica": Recommendation(
        _S4_PAGE, ("FI-CA", "Contract Accounts Receivable and Payable", "contract account", "dunning FI-CA"),
        "Public SAP Help documentation for Contract Accounts Receivable and Payable in SAP S/4HANA." + _CHECK),
    "sap-subscription-billing": Recommendation(
        "https://help.sap.com/docs/subscription-billing",
        ("SAP Subscription Billing", "Subscription Billing What's New", "Subscription Billing API"),
        "Public SAP Help documentation for SAP Subscription Billing (cloud)." + _CHECK),
    "sap-som": Recommendation(
        _S4_PAGE, ("Subscription Order Management", "SAP SOM", "solution quotation", "provider contract"),
        "Public SAP Help documentation for Subscription Order Management in SAP S/4HANA." + _CHECK),
    "sap-s4hana": Recommendation(
        _S4_PAGE, ("SAP S/4HANA", "S/4HANA What's New", "S/4HANA billing"),
        "Public SAP Help documentation for SAP S/4HANA (on-premise)." + _CHECK),
    "sap-crm-integration": Recommendation(
        "https://help.sap.com/viewer/product/SAP_CUSTOMER_RELATIONSHIP_MANAGEMENT/7.0.4.latest",
        ("SAP CRM", "CRM billing integration", "CRM provider order"),
        "Public SAP Help documentation for SAP CRM 7.0 EHP4. Check the release your organisation runs." + _CHECK),
    "sap-sd-integration": Recommendation(
        _S4_PAGE, ("Sales and Distribution", "SAP SD billing", "SD Convergent Invoicing integration"),
        "Public SAP Help documentation for Sales and Distribution in SAP S/4HANA." + _CHECK),
    "sap-notes": Recommendation(
        "https://support.sap.com/en/my-support/knowledge-base.html", ("SAP Note", "BRIM correction", "FI-CA correction"),
        "SAP Notes need an S-user and fall under SAP's support terms, so RevClyra does not read them automatically. "
        "Upload only notes your organisation may store, and grant permissions accordingly.",
        mechanism=sources.ADMIN_UPLOAD, permissions=()),
    "sap-security-notes": Recommendation(
        "https://support.sap.com/en/my-support/knowledge-base/security-notes-news.html",
        ("SAP Security Patch Day", "SAP Security Notes"),
        "Public SAP Security Patch Day overview pages. The notes themselves need an S-user." + _CHECK),
    "sap-release-notes": Recommendation(
        _S4_PAGE, ("What's New", "Release Information", "Feature Scope Description", "deprecated"),
        "Public SAP Help release information for SAP S/4HANA; add other products as needed." + _CHECK),
    "sap-rar": Recommendation(
        "https://help.sap.com/revacc", ("Revenue Accounting and Reporting", "SAP RAR", "performance obligation"),
        "Public SAP Help documentation for SAP Revenue Accounting and Reporting." + _CHECK),
}


def recommended(key: str) -> Optional[Dict[str, Any]]:
    """Form values for a known source, or None for a source the catalog does not know."""
    entry = CATALOG.get(key)
    if entry is None:
        return None
    return {"official_location": entry.official_location, "keywords": list(entry.keywords),
            "usage_notes": entry.notes, "sync_interval_hours": entry.interval_hours,
            "access_mechanism": entry.mechanism, "permissions": list(entry.permissions)}


def placeholder_notes(notes: Optional[str]) -> bool:
    """True when the notes are empty or still the text the registry was seeded with."""
    return not (notes or "").strip() or notes == sources.SEED_NOTE
