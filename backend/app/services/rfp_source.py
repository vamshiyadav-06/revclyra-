"""The customer's own documents as the source of truth for an RFP (Workflow 2).

An attached requirements document is read into a register of its content: every heading, paragraph, list item and
table of every document, in order, with its section path and its relationships (a list item belongs to the item it
is nested under, a table row to its table). Statements that state a requirement, objective, deliverable or acceptance
criterion get a reference ID; an ID the document gives its own requirement is kept. Nothing is summarised or dropped:
the register is checked word for word against the document text, it answers the questionnaire fields the document
already covers (so they are not asked again), and the RFP reproduces it in the customer's wording.
"""
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

# A requirement ID such as FR-1, BR-001, REQ_12 or NFR-3.2 (the same pattern rfp_modification_service checks).
ORIGINAL_ID = re.compile(r"\b[A-Z][A-Z0-9]{0,9}(?:[-_][A-Z0-9]{1,10})*[-_]\d{1,5}(?:\.\d{1,4})*\b")
_LEADING_ID = re.compile(r"^\W{0,4}(" + ORIGINAL_ID.pattern[2:-2] + r")\b\W{0,4}")
_STATEMENT = re.compile(r"\b(?:shall|must|should|required?|requires|needs? to|will (?:need|provide|deliver|support)|"
                        r"is expected to|are expected to|mandatory)\b", re.I)
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_ITEM = re.compile(r"^(\s*)(?:[-+*]|\d{1,9}[.)])\s+")
_SEPARATOR = re.compile(r"^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?$")

# Section headings: what a section holds. The first match of the innermost heading wins.
CATEGORIES = (
    ("out_of_scope", r"out[- ]of[- ]scope|exclusions?|not in scope"),
    ("acceptance", r"acceptance|success criteria|exit criteria|sign[- ]?off"),
    ("deliverable", r"deliverables?"),
    ("objective", r"objectives?|goals?|business drivers?|purpose|vision|expected (?:benefits|outcomes)|outcomes?"),
    ("assumption", r"assumptions?|dependenc(?:y|ies)|constraints?|risks?"),
    ("background", r"background|introduction|overview|about (?:us|the company)|company profile|context|glossary|"
                   r"definitions?|abbreviations?|document (?:control|history|information)|revision history"),
    ("requirement", r"requirements?|scope|functional|technical|features?|capabilit(?:y|ies)|process(?:es)?|"
                    r"integration|interfaces?|security|performance|migration|testing|reporting|support|billing|"
                    r"charging|invoic\w*"),
)
# Section headings mapped to the questionnaire fields they answer (document_discovery.REQUIREMENT_CATALOG).
TOPICS = (
    ("security", r"security|privacy|data protection|compliance|access control|audit"),
    ("nonfunctional", r"non[- ]?functional|performance|scalab\w*|availability|service levels?|\bsla\b|"
                      r"disaster recovery|resilien\w*|capacity"),
    ("integrations", r"integrations?|interfaces?"),
    ("migration", r"migration|conversion|cut[- ]?over"),
    ("testing_requirements", r"test(?:ing|s)?\b|quality assurance"),
    ("support_expectations", r"support|hypercare|maintenance|operations"),
    ("billing_models", r"billing|charging|rating|invoic\w*|pricing"),
    ("sap_landscape", r"current (?:system|landscape|state|environment|architecture)|as[- ]is|existing (?:system|"
                      r"landscape|environment|architecture)s?|system landscape"),
    ("deployment", r"deployment|hosting|infrastructure"),
    ("evaluation", r"evaluation|selection criteria"),
)
CATEGORY_FIELDS = {"objective": "business_objectives", "deliverable": "deliverables",
                   "acceptance": "acceptance_criteria", "out_of_scope": "scope_exclusions"}
TOPIC_FIELDS = {"migration": ("migration", "migration_scope")}
TRACEABLE = {"objective", "requirement", "deliverable", "acceptance", "out_of_scope"}
MAX_FIELD_VALUES = 25


def plain(markdown: str) -> str:
    """Markdown inline text as plain text: links keep their text, emphasis and escapes are removed."""
    text = re.sub(r"\[([^\]]*)\]\([^)\s]*\)", r"\1", markdown or "")
    text = re.sub(r"\\\n", " ", text).replace("<br>", "; ")
    text = re.sub(r"(?<!\\)(\*\*|\*|`)", "", text)
    text = re.sub(r"\\([\\`*_{}\[\]<>#|.)!+-])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _words(text: str) -> List[str]:
    return re.findall(r"[^\W_]+", (text or "").casefold())


def _match(patterns, path: Sequence[str]) -> List[str]:
    """Names whose pattern matches the innermost section heading that matches any. The document's title (the top
    heading above other headings) names the whole document, not one section, and is not used."""
    found = []
    for heading in reversed(path[1:] if len(path) > 1 else path):
        for name, pattern in patterns:
            if re.search(r"(?:^|\b)(?:" + pattern + r")", heading, re.I) and name not in found:
                found.append(name)
        if found:
            break
    return found


def _cells(line: str) -> List[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


# Column titles of a real table header. A two-column table whose first row has none of these is a list of fields.
_COLUMN_TITLE = re.compile(r"^(?:fields?|items?|attributes?|parameters?|propert(?:y|ies)|names?|keys?|categor(?:y|ies)|"
                           r"topics?|areas?|aspects?|requirements?|descriptions?|ids?|values?|details?|responses?|"
                           r"answers?|information|data|notes?|comments?|criteri(?:on|a)|#|no\.?)$", re.I)


def _key_value_table(rows: Sequence[Sequence[str]]) -> bool:
    """A two-column table of fields and their values (| Industry | Telecommunications |), written without a header
    row. The document reader makes its first row the header, which labelled every other value with the first field."""
    if len(rows) < 2 or any(len(row) != 2 for row in rows):
        return False
    header = [plain(cell) for cell in rows[0]]
    if not all(header) or any(_COLUMN_TITLE.match(cell) for cell in header):
        return False
    return all(0 < len(plain(row[0])) <= 60 and not ORIGINAL_ID.fullmatch(plain(row[0])) for row in rows)


def _blocks(markdown: str) -> List[Dict[str, Any]]:
    """Headings, paragraphs, list items and tables of a Markdown document, in order, as written."""
    blocks: List[Dict[str, Any]] = []
    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    index = 0
    paragraph: List[str] = []

    def close_paragraph():
        if paragraph:
            blocks.append({"kind": "paragraph", "markdown": "\n".join(paragraph)})
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            close_paragraph()
            index += 1
            continue
        heading = _HEADING.match(stripped)
        if heading and not line.startswith(" "):
            close_paragraph()
            blocks.append({"kind": "heading", "level": len(heading.group(1)), "markdown": stripped,
                           "text": plain(heading.group(2))})
            index += 1
            continue
        if stripped.startswith("|"):
            close_paragraph()
            table = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                table.append(lines[index].strip())
                index += 1
            blocks.append({"kind": "table", "markdown": "\n".join(table)})
            continue
        item = _ITEM.match(line)
        if item:
            close_paragraph()
            body = [line]
            index += 1
            # A wrapped list item continues on indented lines (hard breaks) until a blank line or another block.
            while index < len(lines) and lines[index].strip() and not _ITEM.match(lines[index]) \
                    and not lines[index].strip().startswith("|") and lines[index].startswith(" ") \
                    and body[-1].endswith("\\"):
                body.append(lines[index])
                index += 1
            blocks.append({"kind": "item", "markdown": "\n".join(body), "indent": len(item.group(1))})
            continue
        paragraph.append(line)
        index += 1
    close_paragraph()
    return blocks


def build_register(attachments: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The register of every attached document with text. Items are the content blocks; traceable statements
    carry `id` (the document's own ID, or a reference ID SR-n). `coverage` counts the document's words found in the
    register (it is 100% by construction; the check guards against a reading error)."""
    documents: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    used_ids: set = set()
    texts = [(str(item.get("name") or "attachment")[:200], str(item.get("text") or ""), str(item.get("file_type") or ""))
             for item in attachments or [] if str(item.get("text") or "").strip()]
    all_text = "\n".join(text for _name, text, _type in texts)
    prefix = "SRC" if re.search(r"\bSR-\d", all_text) else "SR"
    counter = 0

    def new_id(original: Optional[str]) -> str:
        nonlocal counter
        if original and original not in used_ids:
            used_ids.add(original)
            return original
        counter += 1
        while f"{prefix}-{counter:03d}" in used_ids:
            counter += 1
        value = f"{prefix}-{counter:03d}"
        used_ids.add(value)
        return value

    for doc_index, (name, text, file_type) in enumerate(texts):
        path: List[str] = []
        levels: List[int] = []
        parents: List[Tuple[int, str]] = []  # (indent, id) of the open list items
        blocks = _blocks(text)
        statements = tables = sections = 0
        for block_index, block in enumerate(blocks):
            block["document"] = doc_index
            if block["kind"] == "heading":
                while levels and levels[-1] >= block["level"]:
                    levels.pop()
                    path.pop()
                levels.append(block["level"])
                path.append(block["text"])
                parents = []
                sections += 1
                continue
            section = " > ".join(path)
            categories = _match(CATEGORIES, path)
            category = categories[0] if categories else ""
            topics = _match(TOPICS, path)
            base = {"document": name, "section": section, "category": category, "topics": topics,
                    "block": block_index, "document_index": doc_index}
            if block["kind"] == "table":
                tables += 1
                rows = [_cells(line) for line in block["markdown"].split("\n") if not _SEPARATOR.match(line)]
                header, body = (rows[0], rows[1:]) if rows else ([], [])
                requirement_table = category in TRACEABLE or any(
                    re.search(r"requirement|description|deliverable|criteri|objective|feature|function|\bid\b|"
                              r"priority|ref", cell, re.I) for cell in header)
                key_value = _key_value_table(rows)
                if key_value:
                    # "| Industry | Telecommunications |" as the first row is a field, not a column header: it is kept
                    # as a field (without a reference ID, so the IDs of the other rows are unchanged).
                    items.append({**base, "kind": "table_row", "id": None, "original_id": None,
                                  "text": f"{plain(header[0])}: {plain(header[1])}", "parent": None})
                table_id = None
                block["row_ids"] = []
                for row in body:
                    original = next((cell for cell in row[:2] if ORIGINAL_ID.fullmatch(plain(cell))), None)
                    pairs = [f"{plain(head)}: {plain(cell)}" if plain(head) else plain(cell)
                             for head, cell in zip(header + [""] * len(row), row) if plain(cell)]
                    row_text = f"{plain(row[0])}: {plain(row[1])}" if key_value else "; ".join(pairs)
                    traceable = bool(original) or (requirement_table and category not in {"background", "assumption"})
                    row_id = new_id(plain(original) if original else None) if traceable else None
                    if traceable and not table_id:
                        table_id = row_id
                    # Shown when it is not the document's own ID (none, or one the document reused).
                    block["row_ids"].append(row_id if row_id and row_id != plain(original or "") else None)
                    if row_id:
                        statements += 1
                    items.append({**base, "kind": "table_row", "id": row_id, "original_id": plain(original) if original else None,
                                  "text": row_text, "parent": None})
                continue
            marker = _ITEM.match(block["markdown"]) if block["kind"] == "item" else None
            text_value = plain(block["markdown"][marker.end():] if marker else block["markdown"])
            if not text_value:
                continue
            leading = _LEADING_ID.match(text_value)
            original = leading.group(1) if leading else None
            traceable = (bool(original)
                         or (bool(_STATEMENT.search(text_value)) and category not in {"background", "assumption"})
                         or (block["kind"] == "item" and category in TRACEABLE))
            parent = None
            if block["kind"] == "item":
                indent = block.get("indent", 0)
                while parents and parents[-1][0] >= indent:
                    parents.pop()
                parent = parents[-1][1] if parents else None
            item_id = new_id(original) if traceable else None
            if block["kind"] == "item" and item_id:
                parents.append((block.get("indent", 0), item_id))
            elif block["kind"] != "item":
                parents = []
            block["id"] = item_id if item_id and item_id != original else None
            if item_id:
                statements += 1
            items.append({**base, "kind": block["kind"], "id": item_id, "original_id": original, "text": text_value,
                          "parent": parent})
        # Every word of the document must be in a block of the register (a guard against a reading error).
        register_words = set(_words(" ".join(plain(block["markdown"]) for block in blocks)))
        source_words = _words(plain(text))
        covered = sum(1 for word in set(source_words) if word in register_words)
        documents.append({"name": name, "file_type": file_type, "characters": len(text), "sections": sections,
                          "statements": statements, "tables": tables, "blocks": blocks,
                          "coverage": {"distinct_words": len(set(source_words)), "found": covered}})
    return {"documents": documents, "items": items}


def statements(register: Optional[Dict[str, Any]], category: Optional[str] = None) -> List[Dict[str, Any]]:
    """Traceable statements of the register (optionally of one category: objective, requirement, deliverable,
    acceptance, out_of_scope). A statement in a section without a category is a requirement."""
    found = []
    for item in (register or {}).get("items", []):
        if not item.get("id"):
            continue
        kind = item.get("category") if item.get("category") in TRACEABLE else "requirement"
        if category is None or kind == category:
            found.append({**item, "category": kind})
    return found


def has_content(register: Optional[Dict[str, Any]]) -> bool:
    return bool(statements(register))


# Text that instructs vendors or proposes something (an RFP's own guidance), never a customer value.
_GUIDANCE = re.compile(
    r"^(?:vendor response requested|vendor submissions should|recommendation|open question|open item|assumption|"
    r"proposal structure|response rules|how to read this rfp|use the compliance matrix|proposed scoring|"
    r"respond by requirement id)\b", re.I)
# A requirement line of a generated RFP: "REQ-DEPLOYMENT – Deployment ... (customer-approved): Hybrid".
_GENERATED_LINE = re.compile(
    r"^(REQ-[A-Z0-9]+(?:-[A-Z0-9]+)*) [\u2013-] .+? \((customer-approved|deferred|clarification required|"
    r"recorded, not confirmed by the customer|requested RFP topic; vendors propose the specific requirements)\):\s*(.*)$")
_GENERATED_DETAIL = re.compile(r"\s+(?:Source|Clarification needed|Sizing check):\s.*$")
_POINTER = re.compile(r"^stated in .+ the full text is in the Customer Requirements Baseline\.?$", re.I)
_BASELINE = "customer requirements baseline"
# Field labels ("Industry: Telecommunications", "| Deployment | Hybrid |") and the questionnaire field they answer.
LABEL_FIELDS = (
    ("organization_industry", r"organi[sz]ation\s*(?:/|and|&)\s*industry|industry(?:\s+(?:sector|vertical|segment))?|"
                              r"(?:business\s+)?sector"),
    ("business_objectives", r"(?:key\s+|primary\s+)?(?:business\s+)?(?:objectives?|goals?)|business drivers?"),
    ("brim_modules", r"(?:sap\s+)?brim\s+(?:scope|modules?|components?)|(?:sap\s+)?modules?(?:\s+in\s+scope)?"),
    ("deployment", r"deployment(?:\s+(?:model|architecture|approach|option|type))?|hosting(?:\s+model)?"),
    ("integrations", r"integrations?|integration\s+(?:points|systems|landscape|partners|requirements)|interfaces?|"
                     r"systems?\s+to\s+(?:be\s+)?integrated"),
    ("security", r"security(?:\s+and\s+compliance)?|(?:regulatory\s+)?compliance|regulatory\s+requirements|"
                 r"data\s+protection"),
    ("sap_landscape", r"(?:existing|current)\s+(?:sap\s+)?(?:landscape|systems?|erp)"),
    ("implementation_type", r"implementation\s+type|project\s+type"),
    ("billing_models", r"billing(?:\s+and\s+charging)?\s+models?"),
)
# Labels that name the customer organisation.
_NAME_LABEL = re.compile(r"^(?:company|customer|client|organi[sz]ation)(?:\s+name)?$|^(?:legal\s+)?entity\s+name$", re.I)


def _label_value(text: str) -> Optional[Tuple[str, str]]:
    match = re.match(r"^([^:]{2,60}?)\s*:\s+(.+)$", text or "")
    return (match[1].strip().rstrip("*").strip(), match[2].strip()) if match else None


def _label_field(label: str, labels: Dict[str, str]) -> Optional[str]:
    label = re.sub(r"\s+", " ", label).strip().casefold()
    if label in labels:
        return labels[label]
    return next((key for key, pattern in LABEL_FIELDS if re.fullmatch(pattern, label, re.I)), None)


def _generated(register: Optional[Dict[str, Any]]) -> bool:
    """An RFP generated by this application (uploaded again): its customer values are its requirement lines."""
    return any(_GENERATED_LINE.match(item.get("text") or "") for item in (register or {}).get("items", []))


def _split_list(value: str) -> Any:
    """A list a generated RFP printed as "A, B, C", when every part reads as its own item."""
    parts = [part.strip() for part in value.split(", ")]
    return parts if len(parts) > 1 and all(part[:1].isupper() for part in parts) else value


def organization_name(register: Optional[Dict[str, Any]]) -> Optional[str]:
    """The customer organisation's name as a document states it ("Company name: Acme Telecom"), if any."""
    for item in (register or {}).get("items", []):
        text = item.get("text") or ""
        pair = _label_value(text)
        if pair and _NAME_LABEL.match(pair[0]) and len(pair[1]) <= 120:
            return pair[1].rstrip(".")
        match = re.search(r"(?:^|\.\s+)([A-Z][^.]{1,120}?) operates in ", text)
        if match and _generated(register) and match[1].casefold() != "the customer":
            return match[1]
    return None


def _field_facts(register: Optional[Dict[str, Any]], labels: Dict[str, str]
                 ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], set]:
    """Fields a document states by name ("Label: value" lines and key-value table rows; in a generated RFP only those
    of its Customer Requirements Baseline), and the customer-approved requirement lines of a generated RFP. Returns
    both sets of facts and the items used (not reused for another field)."""
    generated = _generated(register)
    named: Dict[str, List[Tuple[Any, Dict[str, Any]]]] = {}
    approved: Dict[str, List[Tuple[Any, Dict[str, Any]]]] = {}
    used: set = set()
    for index, item in enumerate((register or {}).get("items", [])):
        text = item.get("text") or ""
        match = _GENERATED_LINE.match(text) if generated else None
        if match:
            used.add(index)
            key = match[1].removeprefix("REQ-").lower().replace("-", "_")
            value = _GENERATED_DETAIL.sub("", match[3]).strip()
            if match[2] == "customer-approved" and value and not _POINTER.match(value):
                approved.setdefault(key, []).append((_split_list(value) if key in LIST_FIELDS else value, item))
            continue
        if generated and _BASELINE not in str(item.get("section") or "").casefold():
            continue
        pair = _label_value(text)
        key = _label_field(pair[0], labels) if pair else None
        if pair and _NAME_LABEL.match(pair[0]):
            used.add(index)
        if not key or _GUIDANCE.match(pair[1]):
            continue
        used.add(index)
        named.setdefault(key, []).append((pair[1], item))
    return _as_facts(named), _as_facts(approved), used


def _as_facts(values: Dict[str, List[Tuple[Any, Dict[str, Any]]]]) -> Dict[str, Dict[str, Any]]:
    facts = {}
    for key, entries in values.items():
        flat: List[str] = []
        for entry, _item in entries:
            for part in entry if isinstance(entry, list) else [entry]:
                if part not in flat:
                    flat.append(part)
        value = flat[0] if len(flat) == 1 else flat
        first = entries[0][1]
        facts[key] = {"value": value, "source": "attachment", "confirmation": "explicit", "confidence": 0.95,
                      "evidence": (", ".join(value) if isinstance(value, list) else str(value))[:500],
                      "origin": "document_field", "document": first["document"], "section": first["section"]}
    return facts


# Fields a generated RFP prints as a comma-separated list.
LIST_FIELDS = {"business_objectives", "brim_modules", "billing_models", "integrations", "deliverables",
               "acceptance_criteria", "scope_exclusions"}


def catalog_facts(register: Optional[Dict[str, Any]], labels: Optional[Dict[str, str]] = None) -> Dict[str, Dict[str, Any]]:
    """Questionnaire fields the documents answer, in the customer's wording. A field the document states by name
    ("Industry: Telecommunications") takes that value; other fields come from the sections that hold them. Vendor
    guidance is never a customer value, and in a generated RFP only the Customer Requirements Baseline and the
    customer-approved requirement lines are. A field whose section is in a document is not asked again.

    ``labels`` maps a questionnaire field's title (casefolded) to its key."""
    labels = {label.casefold(): key for label, key in (labels or {}).items()}
    named, approved, used = _field_facts(register, labels)
    generated = _generated(register)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for index, item in enumerate((register or {}).get("items", [])):
        if not item.get("text") or index in used or _GUIDANCE.match(item["text"]):
            continue
        if generated and _BASELINE not in str(item.get("section") or "").casefold():
            continue
        keys = []
        if item.get("category") in CATEGORY_FIELDS:
            keys.append(CATEGORY_FIELDS[item["category"]])
        if item.get("category") not in {"background", "assumption", "out_of_scope"}:
            for topic in item.get("topics", []):
                keys.extend(TOPIC_FIELDS.get(topic, (topic,)))
        for key in keys:
            grouped.setdefault(key, []).append(item)
    facts = {}
    for key, entries in grouped.items():
        values = list(dict.fromkeys(entry["text"] for entry in entries))
        first = entries[0]
        facts[key] = {
            "value": values[0] if len(values) == 1 else values[:MAX_FIELD_VALUES],
            "source": "attachment", "confirmation": "explicit", "confidence": 0.9,
            "evidence": first["text"][:500], "origin": "document_section",
            "document": first["document"], "section": first["section"],
            "source_items": [entry["id"] for entry in entries if entry.get("id")],
            **({"values_in_document": len(values)} if len(values) > MAX_FIELD_VALUES else {}),
        }
    # Priority: a field the document names (its baseline, in a generated RFP), then its sections, then the
    # customer-approved requirement lines of a generated RFP.
    return {**approved, **facts, **named}


def _with_id(markdown: str, item_id: str, kind: str) -> str:
    if kind == "item":
        marker = _ITEM.match(markdown)
        return markdown[:marker.end()] + f"**{item_id}** " + markdown[marker.end():] if marker else markdown
    return f"**{item_id}** " + markdown


def _table_with_ids(markdown: str, row_ids: Sequence[Optional[str]]) -> str:
    """A reference column in front of a table whose rows have no IDs of their own; the table is otherwise as
    written."""
    if not any(row_ids):
        return markdown
    lines = markdown.split("\n")
    out, row = [], 0
    for index, line in enumerate(lines):
        if index == 0:
            out.append("| Ref " + line.strip() if line.strip().startswith("|") else line)
        elif _SEPARATOR.match(line.strip()):
            out.append("| --- " + line.strip())
        else:
            ref = row_ids[row] if row < len(row_ids) else None
            out.append(f"| {ref or ''} " + line.strip())
            row += 1
    return "\n".join(out)


def render_baseline(register: Optional[Dict[str, Any]], heading_offset: int = 2) -> str:
    """The documents as written, in order, with reference IDs added to statements that have none. Headings move
    down `heading_offset` levels to sit inside the RFP section that reproduces them."""
    parts = []
    for document in (register or {}).get("documents", []):
        parts.append(f"### Source document: {_escape(document['name'])}")
        for block in document.get("blocks", []):
            if block["kind"] == "heading":
                level = min(6, block["level"] + heading_offset + 1)
                parts.append("#" * level + " " + block["markdown"].lstrip("#").strip())
            elif block["kind"] == "table":
                parts.append(_table_with_ids(block["markdown"], block.get("row_ids", [])))
            elif block.get("id"):
                parts.append(_with_id(block["markdown"], block["id"], block["kind"]))
            else:
                parts.append(block["markdown"])
    out: List[str] = []
    previous = ""
    blocks = [block for document in (register or {}).get("documents", []) for block in
              [{"kind": "heading"}] + document.get("blocks", [])]
    for part, block in zip(parts, blocks):
        if out:
            out.append("\n" if block.get("kind") == previous == "item" else "\n\n")
        out.append(part)
        previous = block.get("kind", "")
    return "".join(out).strip()


def _escape(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", text)
