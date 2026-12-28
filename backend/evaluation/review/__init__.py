"""Expert review of the SAP BRIM evaluation dataset through a spreadsheet.

export_review writes the questions to an .xlsx file for subject-matter experts; import_review applies their
decisions (Approve, Fix, Reject) back to the dataset. xlsx_reader reads the returned file with the standard library.
"""

REVIEW_COLUMNS = ("ID", "Category", "Question", "Expected answer", "Must contain", "Must not claim",
                  "Supporting passages", "T-codes", "Decision", "Corrected question", "Corrected expected answer",
                  "Corrected facts", "Notes", "Reviewer")
DECISIONS = ("Approve", "Fix", "Reject")
