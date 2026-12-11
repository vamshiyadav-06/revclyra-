"""Reference answers may extend prose but cannot invent executable SAP transactions, nor present a registry
object of another SAP module (an SD table such as VBRK) as part of SAP BRIM / Convergent Invoicing."""
import re

from backend.app.services.answer_guard import apply_guard
from backend.app.services.sap_identifier_validator import sap_identifier_validator


def guard_transaction_claims(query, answer, passages):
    failures = []
    for line in (answer or '').splitlines():
        # Match the deterministic guard's sentence boundaries, including tables.
        for sentence in re.split(r'(?<=[.!?])\s+', line):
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
                if (transaction and check.status not in {'verified', 'qualified'}) or check.status == 'component_conflict':
                    failures.append({'claim': sentence, 'identifier': check.identifier, 'status': check.status})
    if not failures:
        return {'answer': answer, 'applied': False, 'removed_claims': []}
    return apply_guard(answer, {'critical_failures': failures})
