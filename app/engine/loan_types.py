"""Plain-English coaching for the loan-type choice in the widget form. Pure data and functions.

Wording is educational, not a promise of approval, rates or terms. Only well-known, stable SBA
facts are stated as numbers.
"""

LOAN_TYPES = [
    {
        "key": "sba_7a",
        "label": "SBA 7(a)",
        "what": ("The SBA's most flexible loan. A bank makes the loan and the SBA backs part of it, which can make "
                 "longer repayment terms possible. Funds can go to many business uses."),
        "best": "Growing or buying a business, refinancing debt, mixed needs, or when you want a longer repayment period.",
        "note": "Usually more paperwork and a longer process than a simple loan. Loans can go up to $5 million.",
    },
    {
        "key": "sba_504",
        "label": "SBA 504",
        "what": ("A long-term loan for big fixed assets such as buying or building property, or major equipment. "
                 "It is usually arranged with a bank and a nonprofit development company."),
        "best": "Buying a building, major construction or renovation, or large, long-lasting equipment.",
        "note": "Not meant for day-to-day expenses like payroll or inventory.",
    },
    {
        "key": "equipment",
        "label": "Equipment",
        "what": "A loan to buy a specific machine, vehicle or tool. The equipment itself usually secures the loan.",
        "best": "Trucks, machinery, tools and technology you plan to use for years.",
        "note": "Funds are for the equipment only. Not for payroll, rent or supplies.",
    },
    {
        "key": "working_capital",
        "label": "Working capital",
        "what": ("Short-term money for everyday costs: payroll, inventory, materials, or bridging a slow month "
                 "while customers' invoices are still unpaid."),
        "best": "Smoothing out uneven cash flow, seasonal dips, or covering costs while you wait to be paid.",
        "note": "Usually repaid faster than other loans, so the payments can be larger.",
    },
    {
        "key": "other",
        "label": "Other / not sure",
        "what": "Something that doesn't fit the options above, or you're not sure yet.",
        "best": "Tell us your best guess. A lender can talk through the right product with you.",
        "note": "Choosing this is fine. It does not hurt your chances.",
    },
]

_BY_KEY = {t["key"]: t for t in LOAN_TYPES}

# "What's the money for?" -> the loan type that usually fits.
PURPOSES = [
    ("equipment", "Buy equipment or vehicles", "equipment"),
    ("property", "Buy, build or renovate a building", "sba_504"),
    ("cash", "Cover payroll, inventory or slow months", "working_capital"),
    ("grow", "Grow, buy a business or refinance debt", "sba_7a"),
    ("other", "Something else / not sure", "other"),
]
_PURPOSE_TO_TYPE = {k: t for k, _, t in PURPOSES}


def loan_type_keys():
    return [t["key"] for t in LOAN_TYPES]


def get_type(key):
    return _BY_KEY.get(key)


def suggest_loan_type(purpose):
    """Loan-type key for a purpose, or None when the purpose is unknown."""
    return _PURPOSE_TO_TYPE.get(purpose)
