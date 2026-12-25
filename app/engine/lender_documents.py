"""
Documents each lender wants before a file is sent (Dec 2026).

NOT confirmed by the lenders. Built from each lender's published checklists where they exist,
otherwise from the SBA 7(a) standard package. Kenny should confirm each list with the lender;
change one with PATCH /admin/lenders/{id} {"required_doc_types": [...]}. Anything a lender
needs later can be requested from the applicant on the file itself.

A Personal Financial Statement (SBA Form 413) is added automatically wherever the lender has
pfs_required = true (all of them today).

Sources:
- SBA 7(a) Loan Submission Checklist (sba.gov, May 2024); SBA Form 1919 for every 7(a) application.
- Celtic Bank: SBA application package lists the SBA 7(a) application, Form 1919 and its checklist.
- United Midwest Savings Bank: "Business Loan Application Checklist" (umwsb.com application binder):
  3 years business tax returns, interim balance sheet and income statement (within 60 days),
  business debt schedule; for 20%+ owners 3 years personal returns and a personal financial statement.
- SouthState Bank: SBA guidance lists 3 years business tax returns, outstanding business debt,
  incorporation documents and business licenses.
- AFN (assumed to be Advance Funds Network): SBA page lists bank statements, business and personal tax
  returns, P&L, balance sheet, debt schedule, ID and formation documents, but says not everything is needed
  to start; reviews of its smaller loans mention bank statements only. Kept short on purpose.
- HTB, Scale Bank, KeyBank, TD Bank: no public list found; SBA 7(a) standard package.
"""

SBA_STANDARD = [
    "bank_statement", "business_tax_return", "personal_tax_return", "profit_and_loss",
    "balance_sheet", "debt_schedule", "government_id", "sba_form_1919",
]

LENDER_DOC_LISTS = {
    "AFN (Advance Financial)": ["bank_statement", "business_tax_return", "debt_schedule", "government_id"],
    "Celtic Bank": SBA_STANDARD,
    "United Midwest": ["bank_statement", "business_tax_return", "personal_tax_return", "profit_and_loss",
                       "balance_sheet", "debt_schedule", "government_id"],
    "South State Bank": ["bank_statement", "business_tax_return", "personal_tax_return", "profit_and_loss",
                         "balance_sheet", "debt_schedule", "business_formation", "government_id"],
    "HTB": SBA_STANDARD,
    "Scale Bank": SBA_STANDARD,
    "KeyBank": SBA_STANDARD,
    "TD Bank": SBA_STANDARD,
}
