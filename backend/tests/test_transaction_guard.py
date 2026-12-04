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
