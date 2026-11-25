"""
Claim policy (AC1): a supported claim must answer the central question, or an independently answerable part of
it, to justify a billed answer. A passing aggregate score, a passage tagged with the right aspect, supported but
unrelated background sentences, or zero extracted claims is not enough on its own.

Most verification dicts here come from the real grounding_service.verify_answer on tiny passages; hand-built
dicts (same shape) cover the edge cases that are awkward to produce through the overlap heuristics.
"""

import pytest

from backend.app.services.grounding_service import grounding_service
from backend.app.services.rag_stages import claim_policy as cp
from backend.app.services.rag_stages.claim_policy import PolicyOutcome

QUESTION = "How do I configure the posting area for Convergent Invoicing?"

HISTORY_PASSAGE = {
    "chunk_text": (
        "SAP was founded in Walldorf in 1972 by former IBM engineers. "
        "The company grew into a global vendor of enterprise software."
    ),
    "source_id": "s1",
    "document_name": "History",
}
CI_PASSAGE = {
    "chunk_text": (
        "The posting area groups the posting parameters of Convergent Invoicing. "
        "You configure the posting area in Customizing for Convergent Invoicing under Invoicing Processes. "
        "The clearing hierarchy is defined per account determination group."
    ),
    "source_id": "s2",
    "document_name": "CI guide",
}


def _claim(text, status):
    return {"claim": text, "status": status, "supporting_source_ids": [], "reason": ""}


def _verification(claims, passes_gate=True):
    """Hand-built dict shaped like verify_answer output (claims, supported_claims, gate flag)."""
    return {
        "claims": claims,
        "supported_claims": [c["claim"] for c in claims if c["status"] in ("supported", "partially_supported")],
        "unsupported_claims": [c["claim"] for c in claims if c["status"] not in (
            "supported", "partially_supported", "qualified", "clarification")],
        "passes_grounding_gate": passes_gate,
        "material_claim_count": len([c for c in claims if c["status"] not in ("qualified", "clarification")]),
    }


# ---------------------------------------------------------------------------------------------- AC1: NONE


def test_irrelevant_supported_background_beside_an_unsupported_central_answer_is_none():
    answer = (
        "SAP was founded in Walldorf in 1972 by former IBM engineers [E1]. "
        "Set the posting area under Invoicing Processes using the Convergent Invoicing mapping table. "
        "Define the clearing hierarchy per posting area."
    )
    v = grounding_service.verify_answer(QUESTION, answer, [HISTORY_PASSAGE])
    # Precondition: this is the real shape the policy must cope with (one supported, unrelated sentence).
    assert [c["status"] for c in v["claims"]] == ["supported", "unsupported", "unsupported"]
    assert v["supported_claims"] == ["SAP was founded in Walldorf in 1972 by former IBM engineers."]

    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.NONE


def test_passing_gate_with_no_addressing_claim_is_none():
    v = _verification(
        [
            _claim("SAP was founded in Walldorf in 1972 by former IBM engineers.", "supported"),
            _claim("The company grew into a global vendor of enterprise software.", "supported"),
        ],
        passes_gate=True,
    )
    assert v["passes_grounding_gate"] is True
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.NONE


def test_zero_material_claims_without_clarification_is_none():
    # verify_answer on an empty/abstention/no-evidence answer: no claims at all.
    v = grounding_service.verify_answer(QUESTION, "", [CI_PASSAGE])
    assert v["claims"] == []
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.NONE
    # Only qualified statements: no factual claim either, and not a clarification.
    qualified_only = _verification(
        [_claim("The release specific posting area settings could not be confirmed.", "qualified")], passes_gate=False
    )
    assert cp.classify_outcome(QUESTION, [], qualified_only) == PolicyOutcome.NONE


def test_passage_aspect_tag_alone_does_not_answer_a_part():
    # The evidence passage may be tagged with the aspect, but only a claim's own words answer it.
    v = _verification(
        [_claim("SAP was founded in Walldorf in 1972 by former IBM engineers.", "supported")], passes_gate=True
    )
    v["claims"][0]["best_evidence_id"] = "E1"
    v["claims"][0]["supporting_source_ids"] = ["s2"]
    v["aspect_tags"] = {"E1": ["posting area configuration"]}
    answered, unanswered = cp.answered_parts(QUESTION, ["posting area configuration", "clearing hierarchy"], v)
    assert answered == []
    assert unanswered == ["posting area configuration", "clearing hierarchy"]


def test_unsupported_claim_that_addresses_the_part_does_not_answer_it():
    v = _verification(
        [_claim("Configure the posting area for Convergent Invoicing in the mapping table.", "unsupported")],
        passes_gate=False,
    )
    assert cp.answered_parts(QUESTION, [], v) == ([], [QUESTION])
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.NONE


# ------------------------------------------------------------------------------------- CLARIFICATION


def test_genuine_clarifying_question_is_clarification():
    v = grounding_service.verify_answer(
        QUESTION, "Which company code and posting area do you want to configure?", [CI_PASSAGE]
    )
    assert [c["status"] for c in v["claims"]] == ["clarification"]
    assert cp.is_clarifying_question(v) is True
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.CLARIFICATION


def test_clarification_mixed_with_a_factual_statement_is_not_a_clarifying_question():
    v = _verification(
        [
            _claim("Which company code do you use?", "clarification"),
            _claim("SAP was founded in Walldorf in 1972 by former IBM engineers.", "supported"),
        ]
    )
    assert cp.is_clarifying_question(v) is False
    assert cp.is_clarifying_question({"claims": []}) is False
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.NONE


# --------------------------------------------------------------------------------------- FULL / PARTIAL


def test_all_parts_answered_and_gate_passed_is_full():
    answer = (
        "You configure the posting area for Convergent Invoicing in Customizing under Invoicing Processes [E1]. "
        "The clearing hierarchy is defined per account determination group [E1]."
    )
    v = grounding_service.verify_answer(QUESTION, answer, [CI_PASSAGE])
    assert v["passes_grounding_gate"] is True
    parts = ["configure the posting area", "clearing hierarchy defined"]
    assert cp.answered_parts(QUESTION, parts, v) == (parts, [])
    assert cp.classify_outcome(QUESTION, parts, v) == PolicyOutcome.FULL
    # One part (the question itself) is also answered by the first claim.
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.FULL
    assert cp.classify_outcome(QUESTION, ["posting area configuration"], v) == PolicyOutcome.FULL


def test_one_answered_one_unanswered_part_is_partial_naming_the_gap():
    v = _verification(
        [
            _claim("You configure the posting area for Convergent Invoicing in Customizing.", "supported"),
            _claim("Credit scoring thresholds are maintained per business partner.", "unsupported"),
        ],
        passes_gate=True,
    )
    parts = ["configure the posting area", "credit scoring thresholds"]
    answered, unanswered = cp.answered_parts(QUESTION, parts, v)
    assert answered == ["configure the posting area"]
    assert unanswered == ["credit scoring thresholds"]
    assert cp.classify_outcome(QUESTION, parts, v) == PolicyOutcome.PARTIAL
    # The note names the gap. (It used to be built from build_partial_answer on an answer with no kept sentence,
    # i.e. a note-only reply; that is now empty by the empty-body guard, so the note is checked on its own.)
    note = cp.gap_note(unanswered)
    assert "credit scoring thresholds" in note


def test_gate_failed_but_every_part_answered_is_partial():
    v = _verification(
        [
            _claim("You configure the posting area for Convergent Invoicing in Customizing.", "supported"),
            _claim("Invoicing is triggered by a nightly mainframe batch.", "unsupported"),
        ],
        passes_gate=False,
    )
    assert cp.answered_parts(QUESTION, [], v) == ([QUESTION], [])
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.PARTIAL


def test_partially_supported_claim_answers_a_part():
    v = _verification(
        [_claim("You configure the posting area for Convergent Invoicing in Customizing.", "partially_supported")],
        passes_gate=True,
    )
    assert cp.answered_parts(QUESTION, [], v) == ([QUESTION], [])


def test_single_aspect_falls_back_to_the_question_as_the_only_part():
    v = _verification([_claim("SAP was founded in Walldorf in 1972.", "supported")])
    assert cp.answered_parts(QUESTION, ["posting area configuration"], v) == ([], [QUESTION])
    assert cp.answered_parts(QUESTION, [], v) == ([], [QUESTION])


# --------------------------------------------------------------------------------------------- addresses


def test_addresses_thresholds():
    target = "posting area configuration"  # content terms: posting, area, configuration
    # Shares both key terms (2 of 3, >= 40%).
    assert cp.addresses("The posting area is maintained in Customizing.", target) is True
    # Shares one generic term only (below MIN_SHARED_TERMS).
    assert cp.addresses("Customizing offers configuration options.", target) is False
    # Shares nothing.
    assert cp.addresses("SAP was founded in Walldorf in 1972.", target) is False
    # A one-term target needs exactly that term.
    assert cp.addresses("Dunning is covered in the collections guide.", "dunning") is True
    assert cp.addresses("The collections guide covers reminders.", "dunning") is False
    # Stop words and case never count.
    assert cp.addresses("THE POSTING AREA", "the posting area of the system") is True
    # A target with no content terms cannot be addressed.
    assert cp.addresses("Anything at all about posting.", "how to the") is False


def test_addresses_requires_the_term_fraction_for_long_targets():
    target = "posting area clearing hierarchy account determination group"  # 7 content terms
    assert cp.addresses("The posting area is set up.", target) is False  # 2 of 7 shared, 29% < 40%
    assert cp.addresses("The posting area and clearing hierarchy are set up.", target) is True  # 4 of 7


def test_policy_constants():
    assert cp.MIN_SHARED_TERMS == 2
    assert cp.MIN_TERM_FRACTION == 0.4


# --------------------------------------------------------------------------------------- partial answer


def _partial_fixture():
    answer = (
        "You configure the posting area in Customizing for Convergent Invoicing [E1]. "
        "Credit scoring is maintained per business partner [E2]. "
        "The release specific settings could not be confirmed in the available documentation [E1]. "
        "Which company code do you use?"
    )
    claims = [
        _claim("You configure the posting area in Customizing for Convergent Invoicing.", "supported"),
        _claim("Credit scoring is maintained per business partner.", "unsupported"),
        _claim("The release specific settings could not be confirmed in the available documentation.", "qualified"),
        _claim("Which company code do you use?", "clarification"),
    ]
    return answer, _verification(claims, passes_gate=False)


def test_partial_answer_keeps_supported_and_qualified_sentences_with_markers():
    answer, v = _partial_fixture()
    out = cp.build_partial_answer(answer, v, ["credit scoring"])
    assert "You configure the posting area in Customizing for Convergent Invoicing [E1]." in out
    assert "could not be confirmed in the available documentation [E1]." in out
    assert "Which company code do you use?" in out


def test_partial_answer_never_contains_a_dropped_sentence():
    answer, v = _partial_fixture()
    out = cp.build_partial_answer(answer, v, ["credit scoring"])
    assert "Credit scoring is maintained" not in out
    assert "business partner" not in out
    # Unmatched sentences (no claim row) are dropped too, never guessed.
    out2 = cp.build_partial_answer(answer + " An extra unverified sentence slipped in.", v, [])
    assert "extra unverified sentence" not in out2
    # Real verify_answer output: the unsupported sentences vanish, the supported one stays.
    text = (
        "SAP was founded in Walldorf in 1972 by former IBM engineers [E1]. "
        "Set the posting area under Invoicing Processes using the Convergent Invoicing mapping table. "
        "Define the clearing hierarchy per posting area."
    )
    real = grounding_service.verify_answer(QUESTION, text, [HISTORY_PASSAGE])
    out3 = cp.build_partial_answer(text, real, [QUESTION])
    assert "founded in Walldorf" in out3
    assert "mapping table" not in out3 and "clearing hierarchy" not in out3


def test_partial_answer_preserves_bullet_lines_and_drops_unsupported_bullets():
    answer = "- Posting areas are configured in Customizing [E1].\n- Mainframe batches trigger invoicing [E1].\n"
    v = _verification(
        [
            _claim("Posting areas are configured in Customizing.", "supported"),
            _claim("Mainframe batches trigger invoicing.", "unsupported"),
        ]
    )
    out = cp.build_partial_answer(answer, v, [])
    assert "- Posting areas are configured in Customizing [E1]." in out
    assert "Mainframe" not in out


def test_build_partial_answer_is_the_kept_sentences_plus_the_gap_note():
    # The pipeline re-verifies only the kept sentences (the note is system text), so the two halves are separate.
    answer, v = _partial_fixture()
    body = cp.kept_sentences(answer, v)
    assert "You configure the posting area in Customizing for Convergent Invoicing [E1]." in body
    assert "Credit scoring is maintained" not in body and "> **Note:**" not in body
    assert cp.build_partial_answer(answer, v, ["credit scoring"]) == f"{body}\n\n{cp.gap_note(['credit scoring'])}"
    assert cp.kept_sentences("", v) == ""


def test_gap_note_drops_trailing_punctuation_of_the_named_parts():
    # Question parts keep their own final "." (split_question_aspects strips only "?"); the note must not show "..".
    note = cp.gap_note(["describe how the posting area is configured in Customizing."])
    assert "Customizing.." not in note
    assert note == cp.PARTIAL_GAP_NOTE.format(parts="describe how the posting area is configured in Customizing")
    # No unanswered part: not the generic "parts could not be answered" line any more (final review I3b).
    assert cp.gap_note([]) != cp.PARTIAL_GAP_NOTE_GENERIC
    assert cp.gap_note([" . "]) == cp.PARTIAL_GAP_NOTE_GENERIC


def test_partial_note_names_unanswered_parts_or_falls_back_to_generic():
    answer, v = _partial_fixture()
    named = cp.build_partial_answer(answer, v, ["credit scoring", "dunning"])
    assert named.rstrip().endswith(cp.PARTIAL_GAP_NOTE.format(parts="credit scoring; dunning"))
    assert "credit scoring; dunning" in named
    # A single-part question whose part is unanswered gets the generic line, never the question itself.
    generic = cp.build_partial_answer(answer, v, [QUESTION], single_part=True)
    assert generic.rstrip().endswith(cp.PARTIAL_GAP_NOTE_GENERIC)
    assert QUESTION not in generic
    assert cp.PARTIAL_GAP_NOTE.startswith("> **Note:**")
    assert cp.PARTIAL_GAP_NOTE_GENERIC.startswith("> **Note:**")


# ------------------------------------------------- partial answer: note wording (final review I3b)


def test_note_when_every_part_is_answered_says_unverified_statements_were_removed():
    # Trimming removed an unsupported sentence but left no part unanswered: "Parts of your question could not be
    # answered" would be false.
    answer, v = _partial_fixture()
    out = cp.build_partial_answer(answer, v, [])
    assert out.endswith(cp.PARTIAL_REMOVED_NOTE)
    assert "Parts of your question" not in out
    assert cp.gap_note([], removed=True) == cp.PARTIAL_REMOVED_NOTE
    assert cp.gap_note([], single_part=True, removed=True) == cp.PARTIAL_REMOVED_NOTE
    assert cp.PARTIAL_REMOVED_NOTE.startswith("> **Note:**")
    assert "removed" in cp.PARTIAL_REMOVED_NOTE and "could not be verified" in cp.PARTIAL_REMOVED_NOTE


def test_note_when_nothing_was_removed_and_every_part_is_answered_says_unconfirmed():
    # PARTIAL only because the gate failed (e.g. a technical penalty) while every statement is kept: nothing was
    # removed and nothing is unanswered, so neither "removed" nor "not covered" is true.
    v = _verification(
        [_claim("You configure the posting area in Customizing for Convergent Invoicing.", "supported")],
        passes_gate=False,
    )
    out = cp.build_partial_answer("You configure the posting area in Customizing for Convergent Invoicing [E1].", v, [])
    assert out.endswith(cp.PARTIAL_UNCONFIRMED_NOTE)
    assert cp.gap_note([], removed=False) == cp.PARTIAL_UNCONFIRMED_NOTE
    assert "removed" not in cp.PARTIAL_UNCONFIRMED_NOTE and "Parts of your question" not in cp.PARTIAL_UNCONFIRMED_NOTE
    # A removal in an earlier trim still counts (the pipeline trims twice).
    assert cp.build_partial_answer(
        "You configure the posting area in Customizing for Convergent Invoicing [E1].", v, [], already_removed=True,
    ).endswith(cp.PARTIAL_REMOVED_NOTE)


def test_note_names_only_the_unanswered_parts_of_a_multi_part_question():
    answer, v = _partial_fixture()
    out = cp.build_partial_answer(answer, v, ["credit scoring thresholds"], single_part=False)
    assert out.endswith(cp.PARTIAL_GAP_NOTE.format(parts="credit scoring thresholds"))
    note = out[out.index("> **Note:**"):]
    assert "Credit scoring is maintained per business partner" not in note  # never a dropped sentence
    # A single-part question names nothing.
    assert cp.gap_note([QUESTION], single_part=True) == cp.PARTIAL_GAP_NOTE_GENERIC


# ----------------------------------------------- partial answer: empty-body guard (final review I3c)


def test_partial_answer_that_keeps_no_sentence_is_empty_not_a_note_only_reply():
    v = _verification(
        [_claim("You configure the posting area in Customizing for Convergent Invoicing.", "supported")]
    )
    # No sentence of this answer matches a kept claim row: nothing to publish, so no note either.
    assert cp.build_partial_answer("Mainframe batches trigger every invoicing run overnight.", v, ["x"]) == ""
    assert cp.build_partial_answer("", v, []) == ""
    assert cp.build_partial_answer("## Heading only\n\n| a | b |\n|---|---|\n\n```\n```", v, []) == ""


# ------------------------------------------- partial answer: Markdown structure (final review I3a)

MD_PASSAGE = {
    "chunk_text": (
        "The posting area groups the posting parameters of Convergent Invoicing. "
        "You configure the posting area in Customizing for Convergent Invoicing under Invoicing Processes. "
        "The clearing hierarchy is defined per account determination group. "
        "Run transaction FKKINV_MON to monitor the invoicing runs of Convergent Invoicing."
    ),
    "source_id": "s1",
    "document_name": "CI guide",
}
MD_ANSWER = (
    "## Posting area setup\n"
    "\n"
    "You configure the posting area in Customizing for Convergent Invoicing under Invoicing Processes [E1].\n"
    "\n"
    "| Setting | Location |\n"
    "|---|---|\n"
    "| Posting area | Customizing for Convergent Invoicing under Invoicing Processes [E1] |\n"
    "| Credit limit | Maintained by the mainframe batch nightly |\n"
    "\n"
    "```\n"
    "FKKINV_MON monitors the invoicing runs of Convergent Invoicing\n"
    "```\n"
    "\n"
    "- The posting area groups the posting parameters of Convergent Invoicing [E1].\n"
    "- Mainframe batches trigger every invoicing run overnight [E1].\n"
    "- The clearing hierarchy is defined per account determination group [E1].\n"
)
MD_KEPT = (
    "## Posting area setup\n"
    "\n"
    "You configure the posting area in Customizing for Convergent Invoicing under Invoicing Processes [E1].\n"
    "\n"
    "| Setting | Location |\n"
    "|---|---|\n"
    "| Posting area | Customizing for Convergent Invoicing under Invoicing Processes [E1] |\n"
    "\n"
    "```\n"
    "FKKINV_MON monitors the invoicing runs of Convergent Invoicing\n"
    "```\n"
    "\n"
    "- The posting area groups the posting parameters of Convergent Invoicing [E1].\n"
    "- The clearing hierarchy is defined per account determination group [E1]."
)


def test_partial_markdown_answer_keeps_heading_table_code_and_tight_list_structure():
    v = grounding_service.verify_answer(QUESTION, MD_ANSWER, [MD_PASSAGE])
    statuses = {c["claim"]: c["status"] for c in v["claims"]}
    # Precondition through the real verifier: one table row and one list item are unsupported.
    assert statuses["| Credit limit | Maintained by the mainframe batch nightly |"] not in cp.KEPT_STATUSES
    assert statuses["Mainframe batches trigger every invoicing run overnight."] not in cp.KEPT_STATUSES
    assert statuses["The clearing hierarchy is defined per account determination group."] == "supported"
    assert cp.classify_outcome(QUESTION, [], v) == PolicyOutcome.PARTIAL

    assert cp.kept_sentences(MD_ANSWER, v) == MD_KEPT
    out = cp.build_partial_answer(MD_ANSWER, v, [])
    assert out == f"{MD_KEPT}\n\n{cp.PARTIAL_REMOVED_NOTE}"
    for dropped in ("Credit limit", "mainframe", "Mainframe"):
        assert dropped not in out


def _structure_verification(supported, unsupported=()):
    return _verification([_claim(t, "supported") for t in supported] + [_claim(t, "unsupported") for t in unsupported])


def test_a_table_without_a_kept_row_is_dropped_entirely():
    answer = (
        "Posting areas are configured in Customizing [E1].\n"
        "\n"
        "| Setting | Location |\n"
        "| --- | --- |\n"
        "| Credit limit | Maintained by the mainframe batch nightly |\n"
        "| Dunning level | Raised by the mainframe batch weekly |\n"
    )
    v = _structure_verification(
        ["Posting areas are configured in Customizing."],
        ["| Credit limit | Maintained by the mainframe batch nightly |",
         "| Dunning level | Raised by the mainframe batch weekly |"],
    )
    out = cp.kept_sentences(answer, v)
    assert out == "Posting areas are configured in Customizing [E1]."
    assert "|" not in out and "---" not in out  # no orphan header or delimiter row


def test_a_table_row_is_kept_whole_or_not_at_all():
    # A row with one supported and one unsupported sentence would break the table if split: the row is dropped.
    answer = (
        "| Setting | Location |\n"
        "|---|---|\n"
        "| Posting area | Configured in Customizing. Batch jobs run on the mainframe nightly. |\n"
        "| Clearing hierarchy | Defined per account determination group |\n"
    )
    v = _structure_verification(
        ["| Posting area | Configured in Customizing.",
         "| Clearing hierarchy | Defined per account determination group |"],
        ["Batch jobs run on the mainframe nightly. |"],
    )
    assert cp.kept_sentences(answer, v) == (
        "| Setting | Location |\n|---|---|\n| Clearing hierarchy | Defined per account determination group |"
    )
    # A cell ending in "." leaves a bare "|" that verify_answer never extracts: pipes are not content, the row stays.
    period_row = (
        "| Setting | Location |\n|---|---|\n| Clearing hierarchy | Defined per account determination group. |\n"
    )
    period_v = _structure_verification(["| Clearing hierarchy | Defined per account determination group."])
    assert cp.kept_sentences(period_row, period_v) == period_row.rstrip("\n")
    # Alignment delimiters (one hyphen is enough in GFM) are delimiter rows too.
    aligned = answer.replace("|---|---|", "|:-|-:|")
    assert cp.kept_sentences(aligned, v) == (
        "| Setting | Location |\n|:-|-:|\n| Clearing hierarchy | Defined per account determination group |"
    )
    # A header row that is a statement (not column labels) is judged like any row: unsupported -> table dropped.
    statement_header = answer.replace(
        "| Setting | Location |", "| Batch jobs post every invoice to the mainframe nightly. | x |"
    )
    assert cp.kept_sentences(statement_header, v) == ""


# N1 (scoped re-review): a header that makes an unverified claim is not "column labels".
KEPT_INTRO = "You configure the posting area in Customizing for Convergent Invoicing under Invoicing Processes [E1]."
KEPT_ROW = "| Posting area | Customizing for Convergent Invoicing under Invoicing Processes [E1] |"


def _table_answer(header):
    return f"{KEPT_INTRO}\n\n{header}\n|---|---|\n{KEPT_ROW}\n"


def _header_row(verification, header):
    return next(c for c in verification["claims"] if c["claim"] == header)


@pytest.mark.parametrize("header,status", [
    ("| Run ZFKK_POSTAREA_99 first | Table ZDFKKPA stores it |", "meaning_not_evidenced"),  # critical check
    ("| FKKINV posts invoices nightly | Only in S/4HANA 2023 |", "unsupported"),  # identifier missing from evidence
], ids=["critical_status", "unverified_identifier"])
def test_a_header_that_fails_verification_drops_the_whole_table(header, status):
    answer = _table_answer(header)
    v = grounding_service.verify_answer(QUESTION, answer, [MD_PASSAGE])
    assert _header_row(v, header)["status"] == status  # precondition: the probe from the review
    out = cp.build_partial_answer(answer, v, [])
    # Header, delimiter and the (supported) row are gone; the table's removal counts as removed statements.
    assert out == f"{KEPT_INTRO}\n\n{cp.PARTIAL_REMOVED_NOTE}"
    for cell in [c.strip() for c in header.strip("|").split("|")] + ["Posting area |", "|---|"]:
        assert cell not in out


def test_a_label_shaped_header_naming_a_release_is_not_labels():
    # Rated unsupported for low overlap only (no identifier, no check), but it scopes a release: not labels.
    header = "| Invoices post nightly | Only in S/4HANA 2023 |"
    answer = _table_answer(header)
    v = grounding_service.verify_answer(QUESTION, answer, [MD_PASSAGE])
    row = _header_row(v, header)
    assert row["status"] == "unsupported" and not row["unsupported_technical_ids"] and not row["technical_checks"]
    assert cp.build_partial_answer(answer, v, []) == f"{KEPT_INTRO}\n\n{cp.PARTIAL_REMOVED_NOTE}"


@pytest.mark.parametrize("header", ["| Field | Description |", "| Setting | Where to configure it |"],
                         ids=["plain_labels", "supported_header"])
def test_a_label_or_supported_header_keeps_its_table(header):
    answer = _table_answer(header)
    v = grounding_service.verify_answer(QUESTION, answer, [MD_PASSAGE])
    row = _header_row(v, header)
    # Plain labels are rated unsupported only for low term overlap (no identifier, no check); the other is supported.
    assert row["status"] in ("unsupported", "supported")
    assert not row["unsupported_technical_ids"] and not row["technical_checks"]
    assert cp.kept_sentences(answer, v) == f"{KEPT_INTRO}\n\n{header}\n|---|---|\n{KEPT_ROW}"


def test_a_header_without_a_claim_row_naming_an_identifier_drops_the_table():
    # No claim row for the header in the verification (never verified): labels only when it names no SAP identifier.
    header = "| SE38 | DFKKOP |"
    v = _structure_verification(["| Posting area | Customizing for Convergent Invoicing under Invoicing Processes |"])
    answer = f"{header}\n|---|---|\n{KEPT_ROW}\n"
    assert cp.kept_sentences(answer, v) == ""
    plain = answer.replace(header, "| Field | Value |")
    assert cp.kept_sentences(plain, v) == f"| Field | Value |\n|---|---|\n{KEPT_ROW}"


def test_a_code_fence_is_never_left_unbalanced():
    kept_line = "FKKINV_MON monitors the invoicing runs of Convergent Invoicing"
    v = _structure_verification(
        [kept_line, "Posting areas are configured in Customizing."], ["ZFAKE_RUN deletes every posting"]
    )
    # A block with an unsupported line is dropped whole: no fence, no content.
    mixed = (
        f"Posting areas are configured in Customizing.\n\n```abap\n{kept_line}\nZFAKE_RUN deletes every posting\n```\n"
    )
    out = cp.kept_sentences(mixed, v)
    assert out == "Posting areas are configured in Customizing."
    # Unverified short content (no claim at all) also drops the block.
    assert "```" not in cp.kept_sentences(f"```\n{kept_line}\nEND.\n```", v)
    # An unclosed fence cannot be preserved safely: dropped, even with kept content.
    assert cp.kept_sentences(f"Posting areas are configured in Customizing.\n```\n{kept_line}", v) == (
        "Posting areas are configured in Customizing."
    )
    # A block whose every content line is kept stays intact, info string included.
    intact = cp.kept_sentences(f"```abap\n{kept_line}\n```", v)
    assert intact == f"```abap\n{kept_line}\n```"
    for text in (out, intact):
        assert text.count("```") % 2 == 0


def test_a_heading_is_kept_only_when_kept_content_follows_it():
    answer = (
        "# Posting areas\n"
        "## Mainframe batches\n"
        "Mainframe batches trigger every invoicing run overnight.\n"
        "## Configuration\n"
        "Posting areas are configured in Customizing [E1].\n"
    )
    v = _structure_verification(
        ["Posting areas are configured in Customizing."], ["Mainframe batches trigger every invoicing run overnight."]
    )
    assert cp.kept_sentences(answer, v) == (
        "# Posting areas\n## Configuration\nPosting areas are configured in Customizing [E1]."
    )


def test_trailing_marker_lines_keep_their_list_structure():
    # verify_answer moves a marker written after the period in front of it; at a line end that joins the next line
    # (a list item's claim then starts with "- "). Matching ignores that list marker, so the list survives.
    answer = (
        "- The posting area groups the posting parameters of Convergent Invoicing. [E1]\n"
        "- Mainframe batches trigger every invoicing run overnight. [E1]\n"
        "- The clearing hierarchy is defined per account determination group. [E1]\n"
    )
    v = grounding_service.verify_answer(QUESTION, answer, [MD_PASSAGE])
    # Precondition: verify_answer joined the lines, so two claims carry the next item's "- ".
    assert "- The clearing hierarchy is defined per account determination group." in [c["claim"] for c in v["claims"]]
    out = cp.kept_sentences(answer, v)
    assert "Mainframe" not in out
    assert out == (
        "- The posting area groups the posting parameters of Convergent Invoicing [E1].\n"
        "- The clearing hierarchy is defined per account determination group [E1]."
    )
