"""Procurement requests proposed from approved discovery data."""

import re
from typing import Any


# These are scenarios to demonstrate and substantiate, not claims of SAP release support.
MODULES = {
    "CC": ("Convergent Charging", r"\b(?:convergent charging|CC)\b", (
        ("RATING", "Rating and pricing", "Show recurring and usage charging for agreed tariffs and effective dates.",
         "Replay reference usage and compare charges to the agreed expected results."),
        ("EXCEPTIONS", "Usage exceptions and rerating", "Show validation, failed events, correction and replay controls.",
         "Demonstrate exception recovery and reconcile received, rejected and charged events."),
        ("HANDOFF", "Rated output handoff", "Show the rated-output handoff and recovery across the billing boundary.",
         "Reconcile emitted and accepted records and demonstrate duplicate prevention on retry."),
    )),
    "CI": ("Convergent Invoicing", r"\b(?:convergent invoicing|CI)\b", (
        ("BILLING", "Billable item processing", "Show intake validation, grouping and billing of the applicable charging models.",
         "Reconcile accepted billable items to billing documents and separately account for rejected items."),
        ("INVOICE", "Invoicing and corrections", "Demonstrate invoice generation, corrections and their accounting impact.",
         "Compare sample invoices and corrections to expected totals and trace their posting results."),
        ("CLOSE", "Exception and close controls", "Describe invoice exceptions, reruns and subledger reconciliation.",
         "Reconcile billed, invoiced and posted totals and record agreed exceptions."),
    )),
    "FICA": ("Contract Accounts Receivable and Payable (FI-CA)", r"\b(?:FI-CA|FICA|contract accounts receivable and payable)\b", (
        ("ACCOUNTS", "Contract accounts and receivables", "Demonstrate account assignment and receivable posting controls.",
         "Trace selected receivables to their contract account, source posting and ledger reconciliation."),
        ("CLEAR", "Payments, clearing and reversals", "Show payment matching, exception handling, clearing and reversal.",
         "Run matched and unmatched payment scenarios and reconcile resulting balances."),
        ("GL", "General ledger reconciliation", "Show posting control totals and reconciliation with the general ledger.",
         "Demonstrate an agreed end-to-end reconciliation including corrections and exceptions."),
    )),
    "SOM": ("Subscription Order Management", r"\b(?:SOM|subscription order management)\b", (
        ("LIFECYCLE", "Subscription changes", "Demonstrate order creation, changes and downstream propagation.",
         "Reconcile lifecycle state and effective dates across approved downstream systems."),
    )),
    "MED": ("Convergent Mediation", r"\b(?:convergent mediation)\b", (
        ("COLLECT", "Event collection", "Explain collection, normalization, exception routing and replay.",
         "Trace a representative source event through validation, delivery and recovery."),
    )),
    "RAR": ("Revenue Accounting and Reporting", r"\b(?:RAR|revenue accounting and reporting)\b", (
        ("RECOGNIZE", "Revenue accounting controls", "Demonstrate the proposed treatment of obligations, usage, adjustments and reconciliation.",
         "Trace approved business examples to accounting outcomes and posting reconciliation."),
    )),
}


def selected_modules(value: Any) -> list[str]:
    return [key for key, (_, pattern, _) in MODULES.items() if re.search(pattern, str(value or ""), re.I)]


def build_procurement(rows: list[dict], evaluation_weights: dict[str, int] | None = None,
                      source_statements: list[dict] | None = None) -> dict:
    """Proposed vendor requests (PR-*) and their acceptance (AC-*) from the approved requirements, plus the
    customer's own requirements and acceptance criteria (approved values and the statements of the customer's
    documents) so that vendors answer every one of them in the compliance matrix."""
    # A requested topic ("include security") asks vendors to propose the topic, so its vendor request is made too.
    approved = {row["key"]: row for row in rows if row["status"] in ("approved", "requested_topic")}
    modules = selected_modules(approved.get("brim_modules", {}).get("requirement"))
    requirements = []
    acceptance = []
    integrations = []

    def add(req_id, category, description, evidence, criterion, parents, justification):
        requirements.append({
            "id": req_id, "category": category, "requirement": description,
            "parents": [approved[key]["id"] for key in parents if key in approved],
            "classification": "Proposed vendor response request", "priority": "Proposed",
            "justification": justification, "evidence": evidence, "acceptance": criterion,
            "dependencies": "Confirm applicable edition, release, ownership and constraints.",
            "grounding": "Vendor substantiation requested",
        })
        if criterion:
            acceptance.append({
                "id": req_id.replace("PR-", "AC-", 1), "requirement_id": req_id,
                "criterion": criterion, "method": "Demonstration and evidence review", "evidence": evidence,
                "responsible": "Vendor prepares; customer reviews", "approver": "Customer-designated acceptance authority",
                "thresholds": "Agree outstanding thresholds with the customer", "status": "Proposed",
            })

    for key in modules:
        title, _, topics = MODULES[key]
        for slug, capability, request, criterion in topics:
            add(f"PR-{key}-{slug}", title, f"{capability}. {request}",
                "Scenario results, exception records and release-specific documentation.", criterion,
                ("brim_modules", "billing_models"), "Validate the proposed solution for a selected component.")
    if re.search(r"\brevenue (?:recognition|accounting)\b", approved.get("business_objectives", {}).get("requirement", ""), re.I):
        add("PR-REV-CONTROLS", "Revenue accounting", "Map subscription and usage to the current revenue accounting process and general ledger; identify and separately price any proposed RAR or other dependency.",
            "Accounting examples, process map and posting reconciliation.",
            "Trace an agreed set of recurring, usage and adjustment examples to the proposed accounting outcome.",
            ("business_objectives", "revenue_accounting_process"), "Measure the revenue-recognition objective without presuming another module.")
    if any(key in approved for key in ("migration_scope", "migration", "migration_strategy")):
        migration = {
            "MAP": ("Provide source-to-target mappings, historical eligibility rules and treatment of balances and open items.",
                    "Mapping inventory, entity counts and exceptions.", "Confirm mapped entities and historical cut-off against customer-approved scope."),
            "RUN": ("Provide versioned scripts and repeatable migration runs, including restart and rerun procedures.",
                    "Scripts, execution logs, runbook and exception logs.", "Repeat a trial load and reconcile completed, failed and replayed records."),
            "RECON": ("Provide a reconciliation pack for migrated records, monetary balances and control totals.",
                      "Source and target counts, control totals, reconciliation and exception logs.", "Reproduce control totals and document variances for customer disposition."),
            "CUTOVER": ("Propose cutover, go/no-go responsibilities, rollback and recovery of incomplete batches.",
                        "Cutover sequence, rollback rehearsal and decision log.", "Review a rehearsal with agreed entry, exit and rollback criteria."),
        }
        for slug, (request, evidence, criterion) in migration.items():
            add(f"PR-MIG-{slug}", "Migration", request, evidence, criterion,
                ("migration_scope", "deliverables", "implementation_type"), "Make migration outcomes independently reproducible.")
    if "availability_target" in approved or "nonfunctional" in approved:
        add("PR-SLA-MEASURE", "Availability", "Show how the stated availability target will be measured, including boundary, period, exclusions and ownership. Quote recovery objectives separately.",
            "Proposed SLA definition, monitoring evidence and a sample incident report.",
            "Validate measurement using representative service interruptions and planned maintenance scenarios.",
            ("availability_target", "nonfunctional"), "Translate the approved service objective into an auditable acceptance method.")
    if "security" in approved or "security_compliance" in approved:
        add("PR-SEC-CONTROLS", "Security and privacy", "Map applicable customer obligations to controls for access, encryption, audit, residency, retention and incident management. List exceptions and subcontractor responsibilities.",
            "Control mapping, independent evidence where applicable and role matrix.", "Walk through an agreed control test and map evidence to each applicable obligation.",
            ("security", "security_compliance"), "Compare security and privacy assurance across vendors.")
    for source, target, process, data in (
        ("Convergent Charging", "Convergent Invoicing", "Charging-to-billing handoff", "Rated outputs and exception records"),
        ("Convergent Invoicing", "FI-CA", "Invoice-to-receivable handoff", "Invoice and posting results"),
        ("FI-CA", "General ledger (confirm system)", "Financial reconciliation", "Posting totals and reconciliation exceptions"),
    ):
        keys = {"Convergent Charging": "CC", "Convergent Invoicing": "CI", "FI-CA": "FICA"}
        if keys.get(source) not in modules or (target in keys and keys[target] not in modules):
            continue
        req_id = f"PR-INT-{keys[source]}"
        add(req_id, "Integration", f"Substantiate the proposed {process.lower()}. Specify release dependencies, ownership, timing and security.",
            "Interface specification and failed exchange recovery evidence.", "Reconcile sent and received records and show retry and duplicate handling.",
            ("brim_modules", "sap_landscape", "integrations"), "Assess cross-component handoffs and operational responsibility.")
        integrations.append((req_id, source, target, process, data))
    if not requirements:
        add("PR-SCOPE-RESPONSE", "Project scope", "Describe the proposed approach and deviations against the customer requirements.",
            "Scope, exclusions and supporting references.", "", ("business_objectives",), "Make vendor responses comparable.")
    categories = {"Architecture": 15, "Implementation experience": 10, "Commercial proposal": 10, "Support": 5}
    for category, weight, applicable in (
        ("BRIM functional coverage", 25, bool(modules)),
        ("Revenue accounting", 10, any(r["category"] == "Revenue accounting" for r in requirements)),
        ("Migration", 15, any(r["category"] == "Migration" for r in requirements)),
        ("Security", 10, any(r["category"] == "Security and privacy" for r in requirements)),
    ):
        if applicable:
            categories[category] = weight
    if evaluation_weights:
        categories = {key: evaluation_weights.get(key, value) for key, value in categories.items()}
    total = sum(categories.values())
    points = {name: weight * 100 // total for name, weight in categories.items()}
    ranked = sorted(categories, key=lambda name: (-(categories[name] * 100 % total), name))
    for name in ranked[:100 - sum(points.values())]:
        points[name] += 1
    customer = [{"id": row["id"], "requirement": row["requirement"]} for row in rows
                if row["status"] in ("approved", "requested_topic")]
    customer += [{"id": item["id"], "requirement": item["text"]} for item in source_statements or []
                 if item.get("category") in ("requirement", "deliverable")]
    customer_acceptance = [{"id": item["id"], "criterion": item["text"],
                            "source": ", ".join(part for part in (item.get("document"), item.get("section")) if part)}
                           for item in source_statements or [] if item.get("category") == "acceptance"]
    return {"requirements": requirements, "acceptance": acceptance, "integrations": integrations,
            "customer_requirements": customer, "customer_acceptance": customer_acceptance,
            "evaluation": points, "commercial": ("Licensing", "Implementation and integration", "Migration and testing",
            "Hosting and infrastructure", "Training and handover", "Support and maintenance", "Customizations and options", "Total cost of ownership")}


# Marks only the response cells the vendor or the customer's evaluator completes. The approved snapshot holds the
# customer's requirements, not the vendor's response, so these cells are never inferred. Columns built from approved
# data are rendered from that data as before.
TBD = "TBD"


def render_matrices(model: dict, *, workbook: bool = False) -> str:
    def table(title, columns, rows):
        def row(cells):
            return "| " + " | ".join(str(value).replace("|", "\\|").replace("\n", " ") for value in cells) + " |"
        return "\n".join([f"## {title}", "", row(columns), row(["---"] * len(columns)), *(row(items) for items in rows)])

    requirements = model["requirements"]
    sections = []
    # Every recorded attribute of a request is printed: the purpose with the request, the dependencies with the evidence.
    detail_columns = ("ID and category", "Proposed request", "Parent requirements", "Required evidence")
    if workbook:
        detail_columns += ("Classification", "Priority", "Grounding")
    sections.append(table("Detailed procurement requirements", detail_columns,
        [(f'{r["id"]} – {r["category"]}', f'{r["requirement"]} Purpose: {r["justification"]}', ", ".join(r["parents"]),
          f'{r["evidence"]} Dependencies: {r["dependencies"]}',
          *((r["classification"], r["priority"], r["grounding"]) if workbook else ())) for r in requirements]))
    response_columns = ("Requirement ID", "Compliance status", "Approach", "Supporting evidence", "Deviations")
    if workbook:
        response_columns += ("Standard or customization", "Dependencies", "Commercial impact", "Comments")
    # One row per customer requirement (as approved, or as stated in the customer's documents), then per proposed
    # vendor request: the vendor answers each of them.
    customer = [r for r in model.get("customer_requirements", []) if r["id"] not in {p["id"] for p in requirements}]
    sections.append(table("Vendor compliance matrix", response_columns,
        [(r["id"], *[TBD] * (len(response_columns) - 1)) for r in customer + requirements]))
    customer_acceptance = model.get("customer_acceptance", [])
    if model["acceptance"] or customer_acceptance:
        sections.append(table("Deliverables and acceptance", ("Acceptance ID", "Requirement ID", "Proposed criterion", "Evidence and sign-off"),
            [(r["id"], ", ".join(r.get("requirement_ids") or []) or "All customer requirements it names",
              r["criterion"], f'Stated by the customer ({r["source"]}). Customer-designated acceptance authority signs off.'
              if r.get("source") else "Stated by the customer. Customer-designated acceptance authority signs off.")
             for r in customer_acceptance]
            + [(r["id"], r["requirement_id"], r["criterion"],
              f'{r["method"]}: {r["evidence"]} {r["responsible"]}. Approver: {r["approver"]}. {r["thresholds"]}. Status: {r["status"]}.')
             for r in model["acceptance"]]))
    if model["integrations"]:
        columns = ("Requirement ID", "Source and target", "Process and data", "Vendor interface response")
        if workbook:
            columns += ("Frequency", "Owner", "Error handling and reconciliation", "Security", "Proposed technology", "Release dependencies")
        sections.append(table("Integration response matrix", columns,
            [(i, f"{source} → {target}", f"{process}. {data}.", TBD, *[TBD] * (len(columns) - 4))
             for i, source, target, process, data in model["integrations"]]))
    sections.append(table("Proposed vendor evaluation", ("Criteria", "Proposed weight (%)", "Evaluator score (0–5)"),
        [(key, value, TBD) for key, value in model["evaluation"].items()]))
    sections.append(table("Commercial response", ("Cost category", "One-time", "Recurring", "Currency and assumptions"),
        [(key, TBD, TBD, TBD) for key in model["commercial"]]))
    return "\n\n".join(sections)
