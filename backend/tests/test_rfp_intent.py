"""Routing between the three RFP workflows: a new RFP from project information, a new RFP from an uploaded
requirements document, and a change to an uploaded RFP. The chat page mirrors this rule
(frontend/src/components/chat/documentDiscovery.test.ts runs the same phrases)."""
import pytest

from backend.app.services import document_discovery, rfp_intent
from backend.app.services.rfp_modification_service import is_rfp_modification_request

WORD_RFP = [{"file_type": "docx", "text": "# Existing RFP"}]
PDF_RFP = [{"file_type": "pdf", "text": "# Existing RFP"}]

# Workflow 3: change the uploaded RFP.
CHANGE_REQUESTS = [
    'I have uploaded an existing RFP. Please correct the incomplete requirements, improve the technical sections, add missing acceptance criteria and return the modified RFP.',
    'Review the attached RFP and generate an improved version',
    'Improve this RFP and return the revised document',
    'Rewrite the uploaded RFP to fix the gaps',
    'Create an updated version of the attached RFP',
    'Prepare a corrected RFP from the uploaded draft',
    'Please review my RFP, remove duplicates and complete the missing sections',
    'Modify this RFP by adding FI-CA',
    'Can you improve the attached RFP and send it back?',
    'Fix the contradictions in our RFP',
    'Identify the gaps in the attached RFP and add the missing acceptance criteria',
    'I need the attached RFP corrected and completed',
    'Update the existing document with the new go-live date of 1 March 2027',
    'Make the uploaded RFP more complete and remove repeated requirements',
    'Clean up the attached proposal and harmonise the requirement numbering',
    'Take the uploaded tender document and strengthen the security section',
    'What is missing from the attached RFP? Please add it and return the full RFP.',
    'Give me a revised copy of this RFP with the duplicates removed',
]

# Workflows 1 and 2: a new RFP, from project information or from an uploaded requirements document.
NEW_RFP_REQUESTS = [
    'Create an RFP for our SAP BRIM implementation',
    'Generate an RFP based on the attached business requirements document',
    'Use the uploaded project brief to prepare a request for proposal',
    'Generate an RFP from the attached BRD and add our proposal evaluation criteria',
    'Draft the RFP and add a section on testing',
    'Create a request for proposal from the attached requirements specification and include data migration',
    'Generate a new RFP',
]

# Questions and requests for advice: answered in the chat, the document is not changed.
QUESTIONS = [
    'What should I add to this proposal?',
    'What should I improve in the attached RFP?',
    'Is the attached RFP complete?',
    'Can you tell me what to improve in this RFP?',
    'Suggest improvements for the attached RFP',
    'List the gaps in my RFP',
    'How do I fix the duplicate requirements in this RFP?',
    'Review the attached RFP and tell me what is missing',
    'Explain the evaluation criteria in this RFP',
]


@pytest.mark.parametrize("text", CHANGE_REQUESTS)
def test_a_change_to_an_attached_rfp_is_modified_never_regenerated(text):
    assert rfp_intent.is_rfp_change_request(text)
    assert is_rfp_modification_request(text, WORD_RFP)
    assert is_rfp_modification_request(text, PDF_RFP)
    assert not document_discovery.is_rfp_request(text)


@pytest.mark.parametrize("text", CHANGE_REQUESTS)
def test_a_change_request_needs_an_attached_word_or_pdf_rfp(text):
    assert not is_rfp_modification_request(text, [])
    assert not is_rfp_modification_request(text, [{"file_type": "txt", "text": "RFP"}])


@pytest.mark.parametrize("text", NEW_RFP_REQUESTS)
def test_a_new_rfp_request_opens_the_questionnaire_even_with_an_attachment(text):
    assert not rfp_intent.is_rfp_change_request(text)
    assert not is_rfp_modification_request(text, WORD_RFP)
    assert document_discovery.is_rfp_request(text)


@pytest.mark.parametrize("text", QUESTIONS)
def test_a_question_about_an_rfp_never_modifies_the_document(text):
    assert not rfp_intent.is_rfp_change_request(text)
    assert not is_rfp_modification_request(text, WORD_RFP)
    assert not document_discovery.is_rfp_request(text)
