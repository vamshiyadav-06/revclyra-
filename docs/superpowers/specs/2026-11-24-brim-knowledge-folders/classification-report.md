# BRIM classification report (read-only, real library)

Generated 2026-11-24 17:57 UTC · classifier v4 · taxonomy v3 · 64 documents, 54 with chunks.
Read-only: connection opened with `default_transaction_read_only=on`; only SELECTs on `documents` and `document_chunks`; nothing written.

Coverage below is **Preliminary Topic Coverage**: keyword evidence, not verified knowledge.

## Checks

| Result | Check |
|---|---|
| PASS | SAP CI4.pdf: content says cloud_integration (CPI terms 1327, CI terms 0) → expected unclassified, got unclassified |
| PASS | SAP CI3.pdf: content says cloud_integration (CPI terms 1552, CI terms 0) → expected unclassified, got unclassified |
| PASS | SAP CI1.pdf: content says cloud_integration (CPI terms 895, CI terms 0) → expected unclassified, got unclassified |
| PASS | SAP CI2.pdf: content says cloud_integration (CPI terms 182, CI terms 0) → expected unclassified, got unclassified |
| PASS | BR234_EN_SOM 2.pdf: known SOM document → som |
| PASS | SAP CC.pdf: known CC document → cc |
| PASS | SAP FI-CA.pdf: known FI-CA document → fica |
| PASS | SAP Revenue Recognition _RAR_ Processing Flow_ Exemptions_ Reversals _ System Integration.pdf: known RAR document → rar |
| PASS | pdfdownload.pdf: known SOM document → som |
| PASS | RAR Contract Reversal Process.pdf: known RAR document → rar |
| REVIEW (content mixed) | SAP_BRIM_SOM_Subscription_Order_Management_Master_Guide.pdf: known SOM document → cross_module |
| PASS | BRIM_AC240_EN_Col16.pdf: known FI-CA document → fica |
| PASS | SAP_BRIM_FICA_Contract_Accounts_Master_Handbook.pdf: known FI-CA document → fica |
| PASS | mg.pdf: known CC document → cc |
| PASS | SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf: known CI document → ci |
| PASS | SAP_BRIM_CC_Convergent_Charging_Advanced_Architecture.pdf: known CC document → cc |
| PASS | 2020_S4H_BRIM_SOM_Device_as_a_Service.pdf: known SOM document → som |
| PASS | Budget billing.pdf: known FI-CA document → fica |
| PASS | largest folder share among chunked documents: cc 24% (limit 60%) |

## Distribution across the eight folders

| Folder | Documents | With chunks | Chunks | Pages |
|---|---:|---:|---:|---:|
| SOM: Subscription Order Management | 4 | 4 | 1232 | 649 |
| CC: Convergent Charging | 13 | 13 | 5295 | 2358 |
| CI: Convergent Invoicing | 3 | 3 | 57 | 53 |
| FI-CA: Contract Accounts Receivable & Payable | 8 | 8 | 1643 | 746 |
| CM: Convergent Mediation | 1 | 1 | 26 | 17 |
| RAR: Revenue Accounting & Reporting | 3 | 3 | 278 | 137 |
| Cross-Module Integration | 11 | 11 | 991 | 413 |
| Unclassified Documents | 21 | 11 | 6426 | 14514 |

## SAP CI1–CI4: individual content inspection

### SAP CI4.pdf

- Status completed, 697 chunks, tier `official_sap`.
- Content verdict: **cloud_integration** (Cloud Integration terms 1327, Convergent Invoicing terms 0).
- Classified: **unclassified** (weak_evidence, confidence 0.0).
- Strong BRIM evidence the classifier counted: CC: “subscriber account”.
- Excerpt: “SAP Cloud Integration Generated on: 2026-10-06 12:05:13 GMT+0000 SAP Cloud Integration | Cloud Public Original content: https://help.sap.com/docs/CLOUD_INTEGRATION/368c481cd6954bdfa5d0435479fd4eaf?locale=en- US&state=PRODUCTION&version=Clou…”
- Excerpt: “Security, Cloud Foundry Environment Using a cloud-based integration platform imposes dedicated security measures on the software vendor (SAP) that hosts the platform, as well as on those (the customers) who use the platform. This section de…”

### SAP CI3.pdf

- Status completed, 680 chunks, tier `official_sap`.
- Content verdict: **cloud_integration** (Cloud Integration terms 1552, Convergent Invoicing terms 0).
- Classified: **unclassified** (weak_evidence, confidence 0.0).
- Strong BRIM evidence the classifier counted: CC: “subscriber account”.
- Excerpt: “SAP Cloud Integration Generated on: 2026-10-06 11:57:10 GMT+0000 SAP Cloud Integration | Cloud Public Original content: https://help.sap.com/docs/CLOUD_INTEGRATION/368c481cd6954bdfa5d0435479fd4eaf?locale=en-US&state=PRODUCTION&version=Cloud…”
- Excerpt: “Basic Concepts of Integration Design This section provides an overview of the concepts of integration content design. Related Information Elements of an Integration Flow The Camel Data Model in a Nutshell Updating your Existing Integration …”

### SAP CI1.pdf

- Status completed, 537 chunks, tier `official_sap`.
- Content verdict: **cloud_integration** (Cloud Integration terms 895, Convergent Invoicing terms 0).
- Classified: **unclassified** (weak_evidence, confidence 0.0).
- Strong BRIM evidence the classifier counted: none.
- Excerpt: “SAP Cloud Integration Generated on: 2026-10-06 11:44:06 GMT+0000 SAP Cloud Integration | Cloud Public Original content: https://help.sap.com/docs/CLOUD_INTEGRATION/368c481cd6954bdfa5d0435479fd4eaf?locale=en-US&state=PRODUCTION&version=Cloud…”
- Excerpt: “Getting Started with Integration Flow Development Learn how to develop and run your first integration flow. A key part of an SAP Cloud Integration project is to develop integration flows. An integration flow allows you to specify how SAP Cl…”

### SAP CI2.pdf

- Status completed, 474 chunks, tier `official_sap`.
- Content verdict: **cloud_integration** (Cloud Integration terms 182, Convergent Invoicing terms 0).
- Classified: **unclassified** (weak_evidence, confidence 0.0).
- Strong BRIM evidence the classifier counted: none.
- Excerpt: “SAP Cloud Integration Generated on: 2026-10-06 11:48:51 GMT+0000 SAP Cloud Integration | Cloud Public Original content: https://help.sap.com/docs/CLOUD_INTEGRATION/368c481cd6954bdfa5d0435479fd4eaf?locale=en- US&state=PRODUCTION&version=Clou…”
- Excerpt: “SAP Integration Advisor SAP Integration Advisor is a cloud application that helps you to simplify and streamline the implementation flow of your B2B/A2A and B2G integration process. It uses a crowd-based machine learning approach to help yo…”

## Preliminary Topic Coverage

| Folder | Matching evidence | Requires verification | Limited evidence | No matching evidence | % matching |
|---|---:|---:|---:|---:|---:|
| SOM: Subscription Order Management | 11 | 0 | 1 | 0 | 92% |
| CC: Convergent Charging | 13 | 0 | 0 | 0 | 100% |
| CI: Convergent Invoicing | 10 | 2 | 0 | 0 | 83% |
| FI-CA: Contract Accounts Receivable & Payable | 14 | 0 | 0 | 0 | 100% |
| CM: Convergent Mediation | 3 | 4 | 0 | 3 | 30% |
| RAR: Revenue Accounting & Reporting | 3 | 8 | 1 | 0 | 25% |
| Cross-Module Integration | 7 | 1 | 0 | 0 | 88% |

### Topics with no matching evidence

- **CM: Convergent Mediation:** Event collection, Deduplication, Event enrichment

## Every document

| Document | Status | Tier | Chunks | Folder | Confidence | Module shares | Prior | Duplicate |
|---|---|---|---:|---|---:|---|---|---|
| 2020_S4H_BRIM_SOM_Device_as_a_Service.pdf | completed | official_sap | 27 | som | 0.41 | SOM 41% | SOM |  |
| BR234_EN_Col22_CO_A4.pdf | completed | unreviewed | 40 | som | 0.33 | SOM 32%, CC 8%, CI 5%, FI-CA 5%, integration 2% | — |  |
| BR234_EN_SOM 2.pdf | completed | official_sap | 364 | som | 0.39 | SOM 39%, integration 14%, CC 12%, FI-CA 5%, CI 3%, general 1% | SOM |  |
| pdfdownload.pdf | completed | official_sap | 801 | som | 0.49 | SOM 49%, integration 10%, CC 7%, CI 2%, FI-CA 1%, RAR 0% | SOM |  |
| ah.pdf | completed | unreviewed | 858 | cc | 0.65 | CC 65%, integration 4%, SOM 2%, CI 2% | — |  |
| CC_Application_Help.pdf | completed | unreviewed | 967 | cc | 0.54 | CC 54%, integration 7%, SOM 3%, CI 3%, CM 1% | — |  |
| CC_Getting_Started_Guide.pdf | completed | unreviewed | 63 | cc | 0.54 | CC 54%, integration 13%, SOM 8%, CM 3%, general 3% | — |  |
| cg.pdf | completed | unreviewed | 818 | cc | 0.74 | CC 74%, integration 6%, CI 2%, CM 0%, SOM 0%, general 0% | — |  |
| Getting_Started_Guide.pdf | completed | unreviewed | 64 | cc | 0.48 | CC 48%, integration 14%, SOM 8%, CM 3%, FI-CA 2%, general 2% | — |  |
| Installation_and_Maintenance_Guide.pdf | completed | unreviewed | 761 | cc | 0.39 | CC 39%, integration 2%, CI 2% | — |  |
| master_guide.pdf | completed | unreviewed | 81 | cc | 0.65 | CC 65%, integration 5%, general 2%, CI 1%, CM 1% | — | yes |
| mg.pdf | completed | official_sap | 81 | cc | 0.65 | CC 65%, integration 5%, general 2%, CI 1%, CM 1% | CC |  |
| pdf 1.pdf | completed | unreviewed | 824 | cc | 0.65 | CC 65%, integration 5%, SOM 3%, CI 2% | — |  |
| Release_Notes_SAP_Convergent_Charging_40__SP09E.pdf | completed | unreviewed | 25 | cc | 0.56 | CC 56%, integration 12%, SOM 4% | — |  |
| SAP CC.pdf | completed | official_sap | 62 | cc | 0.56 | CC 56%, SOM 8%, integration 8%, CM 3%, general 3% | CC |  |
| SAP_BRIM_CC_Convergent_Charging_Advanced_Architecture.pdf | completed | self_authored | 11 | cc | 0.73 | CC 73%, general 18%, integration 9% | CC |  |
| Tuning_Guide.pdf | completed | unreviewed | 680 | cc | 0.69 | CC 69%, integration 5%, CI 1%, CM 0% | — |  |
| BR245_EN_Col23_CO_A4.pdf | completed | unreviewed | 42 | ci | 0.24 | CI 24%, integration 7%, RAR 5%, FI-CA 2% | — |  |
| CI.pdf | completed | unreviewed | 4 | ci | 0.50 | CI 50%, integration 50% | — |  |
| SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf | completed | self_authored | 11 | ci | 0.73 | CI 73%, integration 18%, RAR 9% | CI |  |
| BRIM_AC240_EN_Col16.pdf | completed | official_sap | 348 | fica | 0.32 | FI-CA 32%, general 3%, CI 2%, integration 1%, CC 0% | FI-CA |  |
| Budget billing.pdf | completed | forum | 5 | fica | 0.40 | FI-CA 40% | FI-CA |  |
| Business Transactions.pdf | completed | unreviewed | 575 | fica | 0.56 | FI-CA 56%, CI 0%, integration 0% | — |  |
| Interest_Calculation.pdf | completed | unreviewed | 581 | fica | 0.45 | FI-CA 45% | — |  |
| SAP FI-CA.pdf | completed | self_authored | 49 | fica | 0.45 | FI-CA 45%, general 4% | FI-CA |  |
| SAP_BRIM_Deep_Dive - Copy.pdf | completed | unreviewed | 37 | fica | 0.35 | FI-CA 35%, integration 8%, CM 5%, SOM 3%, CC 3% | — |  |
| SAP_BRIM_Deep_Dive.pdf | completed | unreviewed | 37 | fica | 0.35 | FI-CA 35%, integration 8%, CM 5%, SOM 3%, CC 3% | — | yes |
| SAP_BRIM_FICA_Contract_Accounts_Master_Handbook.pdf | completed | self_authored | 11 | fica | 0.82 | FI-CA 82%, general 18% | FI-CA |  |
| convergent_mediation.pdf | completed | unreviewed | 26 | cm | 0.50 | CM 50%, integration 35%, general 12%, CI 4% | — |  |
| Administrator_s Guide for SAP Revenue.pdf | completed | unreviewed | 270 | rar | 0.75 | RAR 75%, FI-CA 6%, integration 1% | — |  |
| RAR Contract Reversal Process.pdf | completed | self_authored | 5 | rar | 0.60 | RAR 60% | RAR |  |
| SAP Revenue Recognition _RAR_ Processing Flow_ Exemptions_ Reversals _ System Integration.pdf | completed | unreviewed | 3 | rar | 0.67 | RAR 67% | RAR |  |
| 100  Ans.pdf | completed | self_authored | 164 | cross_module | 0.29 | FI-CA 12%, CC 12%, SOM 7%, integration 5%, CI 4%, RAR 2%, CM 1%, general 1% | — |  |
| 100 4 ans.pdf | completed | self_authored | 160 | cross_module | 0.28 | FI-CA 13%, integration 9%, SOM 6%, CC 6%, CM 1%, general 1%, CI 1% | — |  |
| 100 Ans 2.pdf | completed | self_authored | 133 | cross_module | 0.33 | FI-CA 12%, CI 11%, SOM 10%, CC 10%, integration 10%, CM 4%, RAR 3%, general 1% | — |  |
| Billing_and_Revenue_Innovation_Management.pdf | completed | official_sap | 39 | cross_module | 0.38 | CC 13%, CI 13%, CM 13%, integration 13%, general 10% | — |  |
| BRIM Q Bank.pdf | completed | self_authored | 19 | cross_module | 0.16 | general 58%, CC 5%, CI 5%, CM 5%, integration 5% | — |  |
| DOCUMENTS_formatted.pdf | completed | unreviewed | 77 | cross_module | 0.51 | SOM 21%, integration 16%, FI-CA 14%, CM 14%, general 14%, CI 5% | — |  |
| Integration Guide O2C S4HANA.pdf | completed | unreviewed | 148 | cross_module | 0.61 | CC 30%, integration 22%, general 16%, CI 9%, SOM 9%, FI-CA 5%, RAR 1% | — |  |
| SAP BRIM AI Architect.pdf | completed | self_authored | 149 | cross_module | 0.44 | integration 18%, CC 15%, SOM 11%, FI-CA 9%, CI 8%, CM 1% | — |  |
| SAP_BRIM_End_to_End_Integration_and_SPRO_Cookbook.pdf | completed | self_authored | 6 | cross_module | 0.83 | integration 50%, FI-CA 33%, general 17% | — |  |
| SAP_BRIM_SOM_Subscription_Order_Management_Master_Guide.pdf | completed | self_authored | 11 | cross_module | 0.73 | integration 36%, SOM 27%, general 27%, CC 9% | SOM |  |
| transg.pdf | completed | unreviewed | 85 | cross_module | 0.88 | integration 56%, CI 16%, CC 15% | — |  |
| Accounts.pdf | completed | unreviewed | 405 | unclassified | 0.00 | — | — |  |
| Authorizations-in-S4-HANA-and-Fiori.pdf | failed | sap_partner_or_book | 0 | unclassified | 0.00 | — | — |  |
| CC_Administration_and_Operation_Guide.pdf | failed | unreviewed | 0 | unclassified | 0.00 | — | — |  |
| CC_Core_Tool_w_Contracts.pdf | failed | unreviewed | 0 | unclassified | 0.00 | — | — |  |
| CC_Error_Codes.pdf | failed | unreviewed | 0 | unclassified | 0.00 | — | — |  |
| CC_LMR.pdf | failed | unreviewed | 0 | unclassified | 0.00 | — | — |  |
| Clyptus_SAP_T_Code_List_Manual_Formatted.pdf | completed | unreviewed | 1611 | unclassified | 0.00 | — | — |  |
| Clyptus_SAP_Transaction_Code_Knowledge_Base.pdf | completed | unreviewed | 687 | unclassified | 0.00 | — | — |  |
| E_Book_ABAP_RESTful_Programming_Model_2020_Rel_NW_wwwERPExamsCom.pdf | failed | sap_partner_or_book | 0 | unclassified | 0.00 | — | — |  |
| ECR.pdf | failed | unreviewed | 0 | unclassified | 0.00 | — | — |  |
| Fi-CA.pdf | completed | unreviewed | 483 | unclassified | 0.00 | — | — |  |
| FSD_OP2025_latest.pdf | failed | unreviewed | 0 | unclassified | 0.00 | — | — |  |
| SAP BRIM Press Book 2nd Edition - Expertsoft.pdf | failed | sap_partner_or_book | 0 | unclassified | 0.00 | — | — |  |
| SAP CI1.pdf | completed | official_sap | 537 | unclassified | 0.00 | — | — |  |
| SAP CI2.pdf | completed | official_sap | 474 | unclassified | 0.00 | — | — |  |
| SAP CI3.pdf | completed | official_sap | 680 | unclassified | 0.00 | CC 0% | — |  |
| SAP CI4.pdf | completed | official_sap | 697 | unclassified | 0.00 | CC 0% | — |  |
| SAP-PRESS-Catalog-Shop.pdf | completed | sap_partner_or_book | 181 | unclassified | 0.00 | SOM 1%, RAR 1%, integration 1%, general 1% | — |  |
| SAP_Hana.pdf | completed | unreviewed | 9 | unclassified | 0.00 | — | — |  |
| SAP_T_Codes_Standardized_Reference.pdf | completed | unreviewed | 662 | unclassified | 0.00 | — | — |  |
| SIMPL_OP1709.pdf | failed | official_sap | 0 | unclassified | 0.00 | — | — |  |
