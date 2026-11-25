"""
Knowledge-base scope audit (read-only): which ingested documents are about SAP BRIM, which mix BRIM with other
subjects, which are unrelated and which cannot be told apart.

The audit only looks at text the knowledge base already holds and counts BRIM and non-BRIM terms per document (see
brim_scope). It changes nothing: documents are never excluded, re-tiered or deleted by it. Material about how other
SAP areas work with BRIM ("integration") stays eligible for retrieval; only `unrelated` documents are proposed for
exclusion, and only as a proposal for a person to review. The report holds counts and terms, never passage text.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from backend.app.services.brim_scope import BRIM_STRONG_TERMS, NON_BRIM_SAP_TERMS, contains_term

BRIM_RELEVANT = "brim_relevant"
MIXED_SCOPE = "mixed_scope"
UNRELATED = "unrelated"
UNCERTAIN = "uncertain"
VERDICTS = (BRIM_RELEVANT, MIXED_SCOPE, UNRELATED, UNCERTAIN)

# Verdict thresholds, as shares of the sampled chunks that name a strong BRIM term.
RELEVANT_SHARE = 0.35        # at least this: the document is about BRIM
MIXED_SHARE = 0.08           # from here up to RELEVANT_SHARE: BRIM together with other subject matter
UNRELATED_SHARE = 0.03       # below this (and no BRIM in the name): not about BRIM
TITLE_RELEVANT_SHARE = 0.15  # a BRIM name plus this much BRIM content is BRIM-relevant
MIN_SAMPLED_CHUNKS = 5       # fewer chunks than this cannot be judged
INTEGRATION_SHARE = 0.03     # chunks naming both a BRIM term and another SAP area: BRIM integration material
UNRELATED_MAX_BRIM_CHUNKS = 4  # a large document with more BRIM chunks than this is never "unrelated": a person checks it


@dataclass
class DocumentStats:
    sampled: int = 0
    brim_chunks: int = 0
    other_only_chunks: int = 0
    integration_chunks: int = 0
    brim_terms: Counter = field(default_factory=Counter)
    other_terms: Counter = field(default_factory=Counter)

    @property
    def brim_share(self) -> float:
        return self.brim_chunks / self.sampled if self.sampled else 0.0

    @property
    def other_share(self) -> float:
        return self.other_only_chunks / self.sampled if self.sampled else 0.0

    @property
    def integration_share(self) -> float:
        return self.integration_chunks / self.sampled if self.sampled else 0.0


@dataclass
class DocumentVerdict:
    filename: str
    title: str
    source_tier: str
    pages: int
    chunks_total: int
    stats: DocumentStats
    verdict: str
    keep_integration: bool
    propose_exclusion: bool
    reason: str


def score_chunks(texts: Iterable[str]) -> DocumentStats:
    """Count, over the given chunk texts, the chunks naming a strong BRIM term, only other SAP areas, or both."""
    stats = DocumentStats()
    for text in texts:
        text = text or ""
        if not text.strip():
            continue
        stats.sampled += 1
        brim = {t for t in BRIM_STRONG_TERMS if contains_term(text, t)}
        other = {t for t in NON_BRIM_SAP_TERMS if contains_term(text, t)}
        stats.brim_terms.update(brim)
        stats.other_terms.update(other)
        if brim:
            stats.brim_chunks += 1
            if other:
                stats.integration_chunks += 1
        elif other:
            stats.other_only_chunks += 1
    return stats


def _name_mentions_brim(*names: str) -> bool:
    return any(contains_term(n or "", t) for n in names for t in BRIM_STRONG_TERMS)


def classify_document(
    *, filename: str, title: str, source_tier: str, pages: int, chunks_total: int, stats: DocumentStats,
) -> DocumentVerdict:
    """The verdict for one document from its stats and its name. Never excludes anything itself."""
    name_is_brim = _name_mentions_brim(filename, title)
    share = stats.brim_share
    keep_integration = stats.integration_share >= INTEGRATION_SHARE and share >= UNRELATED_SHARE

    if stats.sampled < MIN_SAMPLED_CHUNKS:
        verdict = UNCERTAIN
        reason = f"only {stats.sampled} readable chunk(s) were sampled; too little text to judge"
    elif share >= RELEVANT_SHARE or (name_is_brim and share >= TITLE_RELEVANT_SHARE):
        verdict = BRIM_RELEVANT
        reason = f"{share:.0%} of sampled chunks name BRIM terms" + (" and the title or filename names BRIM" if name_is_brim else "")
    elif share >= MIXED_SHARE:
        verdict = MIXED_SCOPE
        reason = f"{share:.0%} of sampled chunks name BRIM terms; the rest is other subject matter"
    elif share < UNRELATED_SHARE and not name_is_brim and stats.brim_chunks <= UNRELATED_MAX_BRIM_CHUNKS:
        verdict = UNRELATED
        reason = (
            f"only {stats.brim_chunks} of {stats.sampled} sampled chunks name BRIM terms "
            "and the name does not mention BRIM"
        )
    elif share < UNRELATED_SHARE and not name_is_brim:
        verdict = UNCERTAIN
        reason = (
            f"{stats.brim_chunks} sampled chunks name BRIM terms inside a large mostly-other document: "
            "it may hold BRIM chapters worth keeping"
        )
    else:
        verdict = UNCERTAIN
        reason = f"{share:.0%} of sampled chunks name BRIM terms: too few to call it BRIM, too many to call it unrelated"

    return DocumentVerdict(
        filename=filename, title=title, source_tier=source_tier, pages=pages, chunks_total=chunks_total,
        stats=stats, verdict=verdict, keep_integration=keep_integration,
        # A proposal only, and only for a document that is clearly not BRIM and holds no integration material.
        propose_exclusion=(verdict == UNRELATED and not keep_integration),
        reason=reason,
    )


def summarize(verdicts: Sequence[DocumentVerdict]) -> Dict[str, int]:
    counts = {v: 0 for v in VERDICTS}
    for item in verdicts:
        counts[item.verdict] += 1
    return counts


def _top(counter: Counter, n: int = 5) -> str:
    return ", ".join(f"{term} ({count})" for term, count in counter.most_common(n)) or "-"


def render_report(verdicts: Sequence[DocumentVerdict], *, generated_on: str, sample_limit: int) -> str:
    """Markdown report. Counts and terms only: no passage text from the knowledge base is copied into it."""
    counts = summarize(verdicts)
    lines: List[str] = [
        "# Knowledge-base scope audit (SAP BRIM)",
        "",
        f"Generated {generated_on}. Read-only: nothing was excluded, changed or deleted. "
        f"Up to {sample_limit} chunks per document were sampled evenly across the document.",
        "",
        "## Summary",
        "",
        f"- Documents audited: {len(verdicts)}",
        f"- BRIM-relevant: {counts[BRIM_RELEVANT]}",
        f"- Mixed scope (BRIM plus other subject matter): {counts[MIXED_SCOPE]}",
        f"- Unrelated to BRIM: {counts[UNRELATED]}",
        f"- Uncertain (needs a person): {counts[UNCERTAIN]}",
        f"- Proposed exclusions for review: {sum(1 for v in verdicts if v.propose_exclusion)}",
        f"- BRIM integration material kept eligible: {sum(1 for v in verdicts if v.keep_integration)}",
        "",
        "How to read it: a chunk counts as BRIM when it names a BRIM term (Convergent Invoicing/Charging, SOM, FI-CA, "
        "billable or consumption items, provider contracts, ...). A chunk naming both a BRIM term and another SAP "
        "area (MM, SD, ABAP, ...) counts as integration material. A document is proposed for exclusion only when it is "
        "clearly not BRIM and holds no integration material. These are heuristics: review each proposal before acting.",
        "",
    ]
    order = {BRIM_RELEVANT: 0, MIXED_SCOPE: 1, UNCERTAIN: 2, UNRELATED: 3}
    labels = {
        BRIM_RELEVANT: "BRIM-relevant", MIXED_SCOPE: "Mixed scope", UNRELATED: "Unrelated to BRIM",
        UNCERTAIN: "Uncertain",
    }
    for verdict in sorted(VERDICTS, key=order.get):
        group = [v for v in verdicts if v.verdict == verdict]
        lines += [f"## {labels[verdict]} ({len(group)})", ""]
        if not group:
            lines += ["None.", ""]
            continue
        lines += [
            "| Document | Tier | Pages | Chunks | BRIM % | Integration % | Other-only % | Top BRIM terms | Top other terms | "
            "Keep (integration) | Proposed exclusion | Why |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for v in sorted(group, key=lambda x: -x.stats.brim_share):
            name = v.filename if v.title.lower() in ("", v.filename.lower()) else f"{v.filename} - {v.title}"
            lines.append(
                f"| {name.replace('|', '/')} | {v.source_tier} | {v.pages} | {v.chunks_total} "
                f"| {v.stats.brim_share:.0%} | {v.stats.integration_share:.0%} | {v.stats.other_share:.0%} "
                f"| {_top(v.stats.brim_terms)} | {_top(v.stats.other_terms)} "
                f"| {'yes' if v.keep_integration else 'no'} | {'**propose**' if v.propose_exclusion else 'no'} "
                f"| {v.reason} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def sample_stride(chunk_count: int, sample_limit: int) -> int:
    """Take every Nth chunk so that at most about `sample_limit` chunks are read per document."""
    return max(1, -(-chunk_count // max(1, sample_limit)))
