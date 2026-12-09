"""The read-only KB identifier audit flags tables listed as transactions and synthetic generator documents."""
from backend.scripts import audit_kb_identifiers


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Db:
    def __init__(self, chunks, documents):
        self.chunks, self.documents = chunks, documents
        self.statements = []

    def execute(self, statement, *args, **kwargs):
        sql = str(statement)
        self.statements.append(sql)
        return _Result(self.chunks if "document_chunks" in sql else self.documents)


def test_audit_flags_a_table_in_a_tcode_catalogue_but_not_tables_in_prose():
    chunks = [
        ("d1", "00_Master_All_SAP_TCodes.pdf", "official_sap", 37,
         "SAP BRIM - SOM\nCOMM_PRODUCT\nProduct master (CRM-based SOM)\nSAP BRIM - SOM"),
        ("d2", "SAP_BRIM_Volume_01_FICA_TCodes_and_Tables.pdf", "official_sap", 24,
         "DFKKKO, DFKKOP and DFKKOPK represent the header, partner items and G/L items respectively."),
        ("d2", "SAP_BRIM_Volume_01_FICA_TCodes_and_Tables.pdf", "official_sap", 25,
         "Read table FP08 for reversals."),
    ]
    documents = [("d1", "00_Master_All_SAP_TCodes.pdf", "official_sap"),
                 ("d2", "SAP_BRIM_Volume_01_FICA_TCodes_and_Tables.pdf", "official_sap"),
                 ("d3", "SAP_FI_Financial_Accounting_Guide.pdf", None)]
    db = _Db(chunks, documents)
    report = audit_kb_identifiers.audit(db)

    assert set(report["object_type_conflicts"]) == {"COMM_PRODUCT", "FP08"}
    assert report["object_type_conflicts"]["COMM_PRODUCT"]["registry_type"] == "table"
    assert report["object_type_conflicts"]["FP08"]["registry_type"] == "tcode"
    assert [d["filename"] for d in report["synthetic_generator_documents"]] == ["SAP_FI_Financial_Accounting_Guide.pdf"]
    assert report["source_tiers"] == {"official_sap": 2, "self_authored": 1}
    assert all(s.lstrip().upper().startswith("SELECT") for s in db.statements)  # read-only


def test_generator_filenames_are_read_from_the_generator_sources():
    names = audit_kb_identifiers.generator_filenames()
    assert "SAP_BRIM_FICA_Contract_Accounts_Master_Handbook.pdf" in names
    assert "SAP_MM_Materials_Management_Manual.pdf" in names
