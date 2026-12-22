import pytest

from backend.app.services.transaction_guard import guard_transaction_claims


@pytest.mark.parametrize('claim', [
    'Use transaction ZZZFAKE99 to reverse the invoicing document.',
    '- Run transaction ZZZFAKE99 to release the billing block.',
    '| ZZZFAKE99 | transaction code for reversing invoicing documents |',
    'Use FPXX to reverse the document.',
    'Run ZNEWBILL to create the billing document.',
])
def test_unsubstantiated_transaction_procedures_are_removed_even_without_passages(claim):
    result = guard_transaction_claims('How do I reverse invoicing?', claim, [])
    assert result['applied'] and result['removed_claims']
    assert claim not in result['answer']
    assert 'could not' in result['answer']


def test_supported_transaction_and_explicit_uncertainty_are_preserved():
    answer = 'Use transaction FP08 to reverse a document.'
    evidence = [{'chunk_text': answer, 'evidence_id': 'E1'}]
    assert guard_transaction_claims('How do I reverse a document?', answer, evidence)['answer'] == answer
    qualified = 'Transaction ZZZFAKE99 could not be verified from the available documentation.'
    assert not guard_transaction_claims('What is it?', qualified, [])['applied']
    assert not guard_transaction_claims('What format?', 'Use YAML for this configuration file.', [])['applied']


def test_reference_result_cannot_remain_verified_after_transaction_removal(monkeypatch):
    from backend.app.config import settings
    from backend.app.services.rag_service import rag_service
    monkeypatch.setattr(settings, 'REFERENCE_MODE_ENABLED', True)
    answer, verification, repair, status = rag_service._finalize_answer(
        'How do I reverse?', 'Use transaction ZZZFAKE99 to reverse the document.', [], 'knowledge_base', None, None,
        verification={'verification_status': 'verified', 'passes_grounding_gate': True})
    assert status == 'unverified' and not verification['passes_grounding_gate']
    assert repair['guard_applied'] and 'Use transaction ZZZFAKE99' not in answer


# Codes that exist nowhere in the knowledge base, in plain sentences ------------------------------------------
KB_CODES = 'farr_rai_mon farr_rai_proc dfkkop dfkkko fkkbixbit_mon bapi_ctracdocument_create'
RAI_EVIDENCE = [{'evidence_id': 'E1', 'chunk_text': 'FARR_RAI_MON: Track and inspect classic inbound RAIs.'}]


def _knows(identifier):
    return identifier.lower() in KB_CODES


def _guard(answer, query='Which transaction monitors RAIs?', knows=_knows):
    return guard_transaction_claims(query, answer, RAI_EVIDENCE, knows_identifier=knows)


@pytest.mark.parametrize('claim, code', [
    ('**FARR_RFI_MON** is the standard for the "classic" inbound RAR process.', 'FARR_RFI_MON'),
    ('There may be more options, but **FARR_RFI_MON** (or its Fiori counterpart) is the primary tool.', 'FARR_RFI_MON'),
    ('The rating result is written to the billing document (table **/BIC/BDOC**).', '/BIC/BDOC'),
    ('CI calls the posting interface (BAPI **BAPI_FICA_INVOICE_POST** or the internal program).', 'BAPI_FICA_INVOICE_POST'),
    ('Open items are kept in DFKK_OP.', 'DFKK_OP'),
    ('Billing documents are in DFKKBILLDOC.', 'DFKKBILLDOC'),
    ('FPV1 is the standard transaction for dunning.', 'FPV1'),
    ('| Open items | DFKK_OP | FI-CA |', 'DFKK_OP'),
])
def test_a_code_found_nowhere_in_the_knowledge_base_is_removed_from_plain_sentences(claim, code):
    kept = 'Revenue accounting items are checked before they are processed.'
    result = _guard(f'{kept}\n{claim}')
    assert result['removed_claims'] and kept in result['answer']
    assert claim not in result['answer']
    assert f'`{code}` could not be found in the available SAP documentation' in result['answer']


@pytest.mark.parametrize('answer', [
    'Processing is started with FARR_RAI_PROC afterwards.',               # in the knowledge base, not in the evidence
    'Open items are stored in DFKKOP-OPBEL.',                             # field of a known table
    'Copy the logic into a custom program such as Z_RAI_CHECK.',          # the customer's own object
    'The feed must follow IFRS15 and use UTF8 on S/4HANA 2023 FPS02.',
    'The statement is imported in MT940 format; MT940 is the bank standard.',
    'Call the service under /sap/opu/odata for the item list.',
    '`FARR_RFI_MON` could not be verified from the available documentation.',
    '```sql\nSELECT BIT_NO FROM DFKKOP WHERE POSTED_AMT > 0\n```',
    '| BIT_NO | POSTED_AMT |\n|---|---|\n| 1 | 20 |',
])
def test_known_codes_and_ordinary_technical_text_are_kept(answer):
    assert _guard(answer)['applied'] is False


def test_a_code_the_user_named_is_not_reported_as_made_up():
    assert _guard('Your job ACME_BILL_RUN runs before the monitor.', query='Why does ACME_BILL_RUN fail?')['applied'] is False


@pytest.mark.parametrize('knows', [None, lambda identifier: None])
def test_without_a_knowledge_base_index_nothing_is_called_made_up(knows):
    assert _guard('Open items are kept in DFKK_OP.', knows=knows)['applied'] is False


def test_retrieval_index_knows_the_identifiers_of_the_whole_corpus():
    from backend.app.services.retrieval_service import RetrievalService
    service = RetrievalService()
    assert service.knows_identifier('DFKKOP') is None      # not built yet: no verdict
    service._cache_chunks = []
    assert service.knows_identifier('DFKKOP') is None      # an empty knowledge base proves nothing
    service._cache_chunks = [{'text_lower': 'open items: dfkkop, dfkkbix_* and /aif/err'}]
    assert service.knows_identifier('DFKKOP') is True
    assert service.knows_identifier('/AIF/ERR') is True
    assert service.knows_identifier('DFKK_OP') is False


def test_the_answer_pipeline_checks_codes_against_the_whole_knowledge_base(monkeypatch):
    from backend.app.config import settings
    from backend.app.services.rag_service import rag_service
    monkeypatch.setattr(settings, 'REFERENCE_MODE_ENABLED', True)
    monkeypatch.setattr(rag_service.retrieval, 'knows_identifier', _knows, raising=False)
    answer, verification, *_ = rag_service._finalize_answer(
        'Which transaction monitors RAIs?', 'RAIs are checked first. **FARR_RFI_MON** is the primary tool.', RAI_EVIDENCE,
        'knowledge_base', None, None, verification={'verification_status': 'verified', 'passes_grounding_gate': True})
    assert 'FARR_RFI_MON** is the primary tool' not in answer
    assert verification['passes_grounding_gate'] is False
