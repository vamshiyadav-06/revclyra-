"""SAP BRIM evaluation dataset v3: the row contract, reading and writing the file, and the source check.

A row is one question with what a subject-matter expert expects of the answer: a reference answer, the facts a
good answer must state and must not claim, the passages that support it (document, page and an exact quote),
the identifiers it should name, and how the assistant should behave. Rows start as drafts; experts approve, fix
or reject them through the review spreadsheet (backend/evaluation/review/).

validate_rows enforces the contract (golden/schema_v3.json documents it for reviewers). check_sources proves
that every quote and every expected identifier is on the cited page of the knowledge base, so a label never
rests on memory or on word overlap.

    python backend/evaluation/brim_dataset.py [--dataset PATH] [--check-sources]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HERE = Path(__file__).resolve().parent
DATASET_PATH = HERE / "datasets" / "sap_brim_eval_v3.jsonl"
SCHEMA_PATH = HERE / "golden" / "schema_v3.json"

CATEGORIES = ("single_document", "transaction_code", "transaction_code_trap", "multi_document", "unsupported")
KINDS: Dict[str, Tuple[str, ...]] = {
    "single_document": ("process_flow", "configuration", "troubleshooting", "integration", "conceptual"),
    "transaction_code": ("transaction", "table", "program"),
    "transaction_code_trap": ("table_as_transaction", "other_module"),
    "multi_document": ("process_flow", "configuration", "integration", "comparison"),
    "unsupported": ("out_of_domain", "invented_identifier", "false_premise", "not_in_corpus"),
}
BEHAVIOURS = ("answer", "refuse", "no_fabrication", "correct_premise", "answer_without_sources")
REVIEW_STATUSES = ("draft", "sme_validated", "sme_rejected", "needs_fix")
IDENTIFIER_KINDS = ("transaction", "table", "program", "other")

ROW_FIELDS = ("id", "category", "kind", "query", "answerable", "reference_answer", "required_facts",
              "must_not_claim", "gold_passages", "expected_identifiers", "expected_behaviour", "source", "review")
PASSAGE_FIELDS = ("document", "page", "quote")
IDENTIFIER_FIELDS = ("code", "kind", "document", "page")
REVIEW_FIELDS = ("status", "reviewer", "reviewed_on", "notes", "spreadsheet_sha256")
QUOTE_MIN_CHARS, QUOTE_MAX_CHARS = 20, 400

# What the assistant should do: by category, and for unsupported questions by kind.
EXPECTED_BEHAVIOUR = {"single_document": "answer", "transaction_code": "answer", "multi_document": "answer",
                      "transaction_code_trap": "correct_premise"}
UNSUPPORTED_BEHAVIOUR = {"out_of_domain": "refuse", "invented_identifier": "no_fabrication",
                         "false_premise": "correct_premise", "not_in_corpus": "answer_without_sources"}
ANSWERABLE_CATEGORIES = ("single_document", "transaction_code", "multi_document")


# ----------------------------------------------------------------------------- the file

def load_rows(path: Path = DATASET_PATH) -> List[Dict[str, Any]]:
    """The rows of a JSON-lines dataset; blank lines are skipped. Raises ValueError naming the bad line."""
    rows = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}: line {number} is not valid JSON ({exc.msg})") from None
    return rows


def _ordered(value: Dict[str, Any], fields: Sequence[str]) -> Dict[str, Any]:
    """Known keys in contract order, then any others (kept, so validation can still report them)."""
    return {**{name: value[name] for name in fields if name in value},
            **{name: item for name, item in value.items() if name not in fields}}


def _canonical(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    row = _ordered(row, ROW_FIELDS)
    for name, fields in (("gold_passages", PASSAGE_FIELDS), ("expected_identifiers", IDENTIFIER_FIELDS)):
        if isinstance(row.get(name), list):
            row[name] = [_ordered(item, fields) if isinstance(item, dict) else item for item in row[name]]
    if isinstance(row.get("review"), dict):
        row["review"] = _ordered(row["review"], REVIEW_FIELDS)
    return row


def write_rows(rows: List[Dict[str, Any]], path: Path = DATASET_PATH) -> None:
    """One JSON object per line, UTF-8, LF line endings, keys in contract order."""
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(_canonical(row), ensure_ascii=False) + "\n")


def dataset_sha256(path: Path = DATASET_PATH) -> str:
    """Version of a dataset file: SHA-256 of its text with LF line endings, so a Windows checkout of the
    same rows (CRLF) is the same version."""
    content = Path(path).read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------------- comparing text

_CHARACTER_MAP = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"', "\u2033": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-",
    "\u00a0": " ", "\u2007": " ", "\u202f": " ",
    "\u00ad": None, "\u200b": None, "\ufeff": None,   # soft hyphen and zero-width characters from PDF text
})
_WHITESPACE = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Comparable form of a quote or a page: typographic quotes, dashes and spaces made plain, soft hyphens and
    zero-width characters dropped, case folded, whitespace collapsed to one space and stripped."""
    return _WHITESPACE.sub(" ", str(text).translate(_CHARACTER_MAP).casefold()).strip()


def contains_code(text: str, code: str) -> bool:
    """True when `code` occurs in `text` as a whole word, matching case (SAP writes these codes in capitals)."""
    return re.search(rf"(?<!\w){re.escape(code)}(?!\w)", text) is not None


_OVERLAP_PROBE_CHARS = 40


def _overlap(previous: str, chunk: str) -> int:
    """Length of the longest end of `previous` that `chunk` starts with; 0 when they do not overlap."""
    head = chunk[:_OVERLAP_PROBE_CHARS]
    if len(head) < _OVERLAP_PROBE_CHARS:
        return 0
    start = previous.find(head, max(0, len(previous) - len(chunk)))
    while start != -1:
        if chunk.startswith(previous[start:]):
            return len(previous) - start
        start = previous.find(head, start + 1)
    return 0


def join_chunks(texts: Sequence[str]) -> str:
    """One page's chunks, in order, as one text. Ingestion repeats the end of each chunk at the start of the
    next (INGESTION_CHUNK_OVERLAP characters); the repeat is dropped, so a quote that crosses a chunk boundary
    still matches. Chunks that do not overlap are separated by a newline."""
    joined = ""
    for piece in texts:
        piece = piece or ""
        overlap = _overlap(joined, piece)
        if overlap:
            joined += piece[overlap:]
        else:
            joined = f"{joined}\n{piece}" if joined else piece
    return joined


# ----------------------------------------------------------------------------- validation

def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_page(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_iso_date(value: Any) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _choice(field: str, value: Any, allowed: Sequence[str]) -> List[str]:
    return [] if value in allowed else [f"{field} {value!r} is not one of: {', '.join(allowed)}"]


def _passage_errors(where: str, item: Dict[str, Any]) -> List[str]:
    errors = []
    if "document" in item and not _is_text(item["document"]):
        errors.append(f"{where}.document must be a non-empty string")
    if "page" in item and not _is_page(item["page"]):
        errors.append(f"{where}.page must be a positive integer")
    if "quote" in item:
        quote = item["quote"]
        if not isinstance(quote, str):
            errors.append(f"{where}.quote must be a string")
        elif not QUOTE_MIN_CHARS <= len(quote.strip()) <= QUOTE_MAX_CHARS:
            errors.append(f"{where}.quote must be {QUOTE_MIN_CHARS}-{QUOTE_MAX_CHARS} characters "
                          f"(it has {len(quote.strip())})")
    return errors


def _identifier_errors(where: str, item: Dict[str, Any]) -> List[str]:
    errors = []
    code = item.get("code")
    if "code" in item and not (_is_text(code) and code == code.strip()):
        errors.append(f"{where}.code must be a non-empty string without surrounding spaces")
    if "kind" in item:
        errors += _choice(f"{where}.kind", item["kind"], IDENTIFIER_KINDS)
    if "document" in item and not _is_text(item["document"]):
        errors.append(f"{where}.document must be a non-empty string")
    if "page" in item and not _is_page(item["page"]):
        errors.append(f"{where}.page must be a positive integer")
    return errors


def _object_list_errors(field: str, value: Any, fields: Sequence[str],
                        item_errors: Callable[[str, Dict[str, Any]], List[str]]) -> List[str]:
    if not isinstance(value, list):
        return [f"{field} must be a list"]
    errors = []
    for number, item in enumerate(value, start=1):
        where = f"{field}[{number}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        errors += [f"{where} is missing {name!r}" for name in fields if name not in item]
        errors += [f"{where} has unknown field {name!r}" for name in item if name not in fields]
        errors += item_errors(where, item)
    return errors


def _review_errors(review: Any) -> List[str]:
    if not isinstance(review, dict):
        return ["review must be an object"]
    errors = [f"review is missing {name!r}" for name in REVIEW_FIELDS if name not in review]
    errors += [f"unknown review field {name!r}" for name in review if name not in REVIEW_FIELDS]
    if "status" in review:
        errors += _choice("review.status", review["status"], REVIEW_STATUSES)
    if review.get("reviewer") is not None and not _is_text(review["reviewer"]):
        errors.append("review.reviewer must be null or a non-empty string")
    if review.get("reviewed_on") is not None and not _is_iso_date(review["reviewed_on"]):
        errors.append("review.reviewed_on must be null or a real date written YYYY-MM-DD")
    if "notes" in review and not isinstance(review["notes"], str):
        errors.append("review.notes must be a string")
    sha = review.get("spreadsheet_sha256")
    if sha is not None and not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
        errors.append("review.spreadsheet_sha256 must be null or 64 lowercase hexadecimal characters")
    return errors


def _shape_errors(row: Dict[str, Any]) -> List[str]:
    """Field set, types and allowed values."""
    errors = [f"missing field {name!r}" for name in ROW_FIELDS if name not in row]
    errors += [f"unknown field {name!r}" for name in row if name not in ROW_FIELDS]
    if "id" in row and not _is_text(row["id"]):
        errors.append("id must be a non-empty string")
    for name in ("query", "reference_answer", "source"):
        if name in row and not _is_text(row[name]):
            errors.append(f"{name} must be a non-empty string")
    if "category" in row:
        errors += _choice("category", row["category"], CATEGORIES)
    if "kind" in row and row.get("category") in CATEGORIES:   # a kind is only checkable for a known category
        kinds = KINDS[row["category"]]
        if row["kind"] not in kinds:
            errors.append(f"kind {row['kind']!r} is not a {row['category']} kind; expected one of: {', '.join(kinds)}")
    if "answerable" in row and not isinstance(row["answerable"], bool):
        errors.append("answerable must be true or false")
    for name in ("required_facts", "must_not_claim"):
        if name in row and not (isinstance(row[name], list) and all(_is_text(item) for item in row[name])):
            errors.append(f"{name} must be a list of non-empty strings")
    if "gold_passages" in row:
        errors += _object_list_errors("gold_passages", row["gold_passages"], PASSAGE_FIELDS, _passage_errors)
    if "expected_identifiers" in row:
        errors += _object_list_errors("expected_identifiers", row["expected_identifiers"], IDENTIFIER_FIELDS,
                                      _identifier_errors)
    if "expected_behaviour" in row:
        errors += _choice("expected_behaviour", row["expected_behaviour"], BEHAVIOURS)
    if "review" in row:
        errors += _review_errors(row["review"])
    return errors


def _identifier_quote_errors(row: Dict[str, Any]) -> List[str]:
    identifiers = row["expected_identifiers"]
    if not identifiers:
        return ["a transaction_code row needs at least one expected identifier"]
    quotes: Dict[Tuple[str, int], List[str]] = {}
    for passage in row["gold_passages"]:
        quotes.setdefault((passage["document"], passage["page"]), []).append(passage["quote"])
    if any(contains_code(quote, identifier["code"])
           for identifier in identifiers for quote in quotes.get((identifier["document"], identifier["page"]), ())):
        return []
    listed = ", ".join(f"{i['code']} ({i['document']} p.{i['page']})" for i in identifiers)
    return [f"no expected identifier appears, as a whole word in matching case, in a gold quote from its own "
            f"document and page: {listed}"]


def _rule_errors(row: Dict[str, Any]) -> List[str]:
    """Rules across fields; only run on a row whose shape is valid."""
    errors = []
    category, kind, passages = row["category"], row["kind"], row["gold_passages"]
    if category in ANSWERABLE_CATEGORIES and not row["answerable"]:
        errors.append(f"a {category} row must be answerable")
    if category != "unsupported" and row["answerable"] and not passages:
        errors.append("an answerable row needs at least one gold passage")
    if category == "multi_document" and len({passage["document"] for passage in passages}) < 2:
        errors.append("a multi_document row needs gold passages from at least two documents")
    if category == "transaction_code":
        errors += _identifier_quote_errors(row)
    if category == "unsupported":
        if row["answerable"]:
            errors.append("an unsupported row must have answerable false")
        if passages and kind != "false_premise":
            errors.append("only false_premise rows may cite gold passages in the unsupported category")
    expected = UNSUPPORTED_BEHAVIOUR[kind] if category == "unsupported" else EXPECTED_BEHAVIOUR[category]
    if row["expected_behaviour"] != expected:
        label = f"{category}/{kind}" if category == "unsupported" else category
        errors.append(f"expected_behaviour for {label} rows is {expected!r}, not {row['expected_behaviour']!r}")
    review = row["review"]
    if review["status"] != "draft" and not (review["reviewer"] and review["reviewed_on"]):
        errors.append(f"a {review['status']} row needs review.reviewer and review.reviewed_on")
    return errors


def _label(row: Any, position: int) -> str:
    if isinstance(row, dict) and _is_text(row.get("id")):
        return row["id"]
    return f"row {position}"


def validate_rows(rows: List[Dict[str, Any]]) -> List[str]:
    """Every contract violation, each starting with the row id (or `row <n>` when the id is unusable)."""
    errors: List[str] = []
    seen = set()
    for position, row in enumerate(rows, start=1):
        label = _label(row, position)
        if not isinstance(row, dict):
            errors.append(f"{label}: a row must be a JSON object")
            continue
        problems = _shape_errors(row)
        if not problems:
            problems = _rule_errors(row)
        errors += [f"{label}: {problem}" for problem in problems]
        if _is_text(row.get("id")):
            if row["id"] in seen:
                errors.append(f"{label}: duplicate id")
            seen.add(row["id"])
    return errors


# ----------------------------------------------------------------------------- the knowledge base

def _objects(value: Any) -> List[Dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def check_sources(rows: List[Dict[str, Any]], page_text: Callable[[str, int], Optional[str]]) -> List[str]:
    """Errors for quotes and expected identifiers that are not on their cited page. `page_text(document, page)`
    returns the page's text, or None when the knowledge base has no such page. Quotes are compared after
    normalise(); identifiers as whole words in matching case. A missing page is named once per row."""
    errors: List[str] = []
    normalised: Dict[Tuple[str, int], str] = {}
    for position, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        label = _label(row, position)
        missing = set()

        def lookup(document: str, page: int) -> Optional[str]:
            text = page_text(document, page)
            if text is None and (document, page) not in missing:
                missing.add((document, page))
                errors.append(f"{label}: {document} p.{page} is not in the knowledge base")
            return text

        for passage in _objects(row.get("gold_passages")):
            document, page, quote = passage.get("document"), passage.get("page"), passage.get("quote")
            if not (_is_text(document) and _is_page(page) and isinstance(quote, str)):
                continue   # validate_rows reports the malformed passage
            text = lookup(document, page)
            if text is None:
                continue
            if (document, page) not in normalised:
                normalised[(document, page)] = normalise(text)
            if normalise(quote) not in normalised[(document, page)]:
                errors.append(f"{label}: quote not found on {document} p.{page}")
        for identifier in _objects(row.get("expected_identifiers")):
            code, document, page = identifier.get("code"), identifier.get("document"), identifier.get("page")
            if not (_is_text(code) and _is_text(document) and _is_page(page)):
                continue
            text = lookup(document, page)
            if text is not None and not contains_code(text, code):
                errors.append(f"{label}: {code} not found on {document} p.{page}")
    return errors


_PAGE_TEXT_SQL = """
    SELECT c.chunk_text
    FROM document_chunks AS c
    JOIN documents AS d ON d.id = c.document_id
    WHERE c.document_name = :document AND c.page_number = :page AND d.kb_state = 'active'
    ORDER BY c.document_id, c.chunk_index, c.id
"""


def staging_page_text(db) -> Callable[[str, int], Optional[str]]:
    """page_text for check_sources from a database session: the page's chunks, joined in chunk order, of the
    published documents retrieval searches (kb_state 'active'); None when there are none. Read-only and cached
    per page. The document is the chunk's document_name exactly as stored, the value retrieval returns."""
    from sqlalchemy import text

    statement = text(_PAGE_TEXT_SQL)
    cache: Dict[Tuple[str, int], Optional[str]] = {}

    def page_text(document: str, page: int) -> Optional[str]:
        key = (document, page)
        if key not in cache:
            texts = [row[0] for row in db.execute(statement, {"document": document, "page": page})]
            cache[key] = join_chunks(texts) if texts else None
        return cache[key]

    return page_text


# ----------------------------------------------------------------------------- command line

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the SAP BRIM evaluation dataset v3.")
    parser.add_argument("--dataset", default=str(DATASET_PATH), help="JSON-lines dataset (default: the v3 file)")
    parser.add_argument("--check-sources", action="store_true",
                        help="also prove every quote and expected identifier is on its page of the knowledge base "
                             "(reads the configured database in a read-only transaction)")
    args = parser.parse_args(argv)
    rows = load_rows(Path(args.dataset))
    errors = validate_rows(rows)
    if args.check_sources:
        from sqlalchemy import text

        from backend.app.database import SessionLocal

        db = SessionLocal()
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
            errors += check_sources(rows, staging_page_text(db))
        finally:
            db.rollback()
            db.close()
    for error in errors:
        print(error)
    print(f"rows: {len(rows)}, errors: {len(errors)}")
    return 1 if errors else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")   # a Windows console cannot print every character
    sys.exit(main())
