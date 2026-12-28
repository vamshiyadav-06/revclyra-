"""Reference answers may extend prose but cannot invent SAP codes (executable transactions, or objects that exist
nowhere in the knowledge base), nor present a registry object of another SAP module (an SD table such as VBRK) as
part of SAP BRIM / Convergent Invoicing."""
import re

from backend.app.services.answer_guard import apply_guard
from backend.app.services.answer_publication import split_answer_sentences
from backend.app.services.sap_identifier_validator import passage_text, sap_identifier_validator

# Shapes only SAP objects have: /NAMESPACE/NAME, WORDS_WITH_UNDERSCORES, and the FI-CA table/program prefixes.
_SAP_CODE = re.compile(r'/[A-Z0-9]{2,}/[A-Z0-9_]+|[A-Z0-9]+(?:_[A-Z0-9]+)+|(?:DFKK|FKK)[A-Z0-9]{2,}')
# Short FI-CA transactions (FP08) look like other abbreviations, so they count only when the sentence defines them.
_SHORT_TRANSACTION = re.compile(r'FP[A-Z0-9]{2,3}')
_CUSTOMER_OBJECT = re.compile(r'\b(?:custom\w*|own|your|copy|copied|enhancement|example|e\.g\.)', re.I)


def _is_made_up(check, sentence, query, evidence, knows_identifier):
    """The code is in none of: the evidence, the SAP object registry, the question, the whole knowledge base."""
    if knows_identifier is None or check.registry_known or check.status == 'qualified':
        return False
    code = check.identifier
    if check.identifier_type == 'table_field':
        code = code.split('-', 1)[0]
    if code not in sentence:   # typed in lower case: a URL path or an ordinary word, not a code
        return False
    if not _SAP_CODE.fullmatch(code) and not (
            _SHORT_TRANSACTION.fullmatch(code) and check.claim_type == 'field_meaning'):
        return False
    if code in (query or '').upper() or code in evidence:
        return False
    if code[0] in 'ZY' and _CUSTOMER_OBJECT.search(sentence):
        return False
    return knows_identifier(code) is False


def guard_transaction_claims(query, answer, passages, knows_identifier=None, *, include_notes=True):
    """`knows_identifier(code)` tells whether the whole knowledge base contains a code (None: unknown). Without it
    only claims about transactions are checked."""
    failures = []
    evidence = ' '.join(passage_text(p) for p in passages or []).upper()
    lines = (answer or '').splitlines()
    in_code_block = False
    for index, line in enumerate(lines):
        if line.lstrip().startswith('```'):
            in_code_block = not in_code_block
        # Code samples, headings and table header rows state nothing about an SAP object.
        is_statement = not (in_code_block or line.lstrip().startswith(('```', '#')) or (
            index + 1 < len(lines) and re.match(r'^\s*\|[\s:|-]+$', lines[index + 1])))
        # Match the deterministic guard's sentence boundaries, including tables.
        for sentence in split_answer_sentences(line):
            validation_text = sentence.replace('|', ' ')
            table_code = re.match(r'^\s*\|\s*`?([A-Z][A-Z0-9_/]{1,39})`?\s*\|', sentence)
            if table_code and re.search(r'\b(?:transaction|t-?code)\b', sentence, re.I):
                validation_text = 'transaction ' + table_code[1] + ' ' + validation_text
            # Unknown all-letter codes are deliberately absent from the curated
            # registry. Procedural context still needs to recognize common BRIM
            # and customer-code families instead of treating them as ordinary prose.
            for candidate in re.findall(r'\b(?:run|use|execute)\s+`?((?:FP|FKK|Z|Y)[A-Z][A-Z0-9_]{1,36})`?\b', sentence, re.I):
                if candidate.upper() not in {'YAML', 'YEAR', 'YEARS', 'YOUR', 'ZERO'}:
                    validation_text = 'transaction ' + candidate.upper() + ' ' + validation_text
            for check in sap_identifier_validator.validate_sentence(validation_text, passages, query=query):
                transaction = check.identifier_type == 'transaction' or check.claim_type == 'operation'
                if (transaction and check.status not in {'verified', 'qualified'}) or check.status in {
                    'component_conflict', 'unsafe_procedure', 'unverified_path',
                }:
                    failures.append({'claim': sentence, 'identifier': check.identifier, 'status': check.status})
                elif is_statement and _is_made_up(check, sentence, query, evidence, knows_identifier):
                    failures.append({'claim': sentence, 'identifier': check.identifier, 'status': 'unknown_identifier'})
    if not failures:
        return {'answer': answer, 'applied': False, 'removed_claims': []}
    return {**apply_guard(answer, {'critical_failures': failures}, include_notes=include_notes), 'failures': failures}
