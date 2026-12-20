"""
Consent wording shown in the Capital Goose-hosted widget, and published to API
partners at GET /v1/consent so they show the same words.

There are two versions, and the one in use follows CREDIT_PROVIDER:

- SELF-REPORTED (CREDIT_PROVIDER=self_reported). No credit report is pulled; the
  applicant picks a credit range. Rewritten in Dec 2026 at the attorney's request,
  because the bureau wording authorises a credit pull we do not make.
  STATUS: DRAFT, drafted by Claude. Not legal advice from Claude. Needs the
  attorney's sign-off on exactly this text.

- BUREAU (any other provider). APPROVED by Capital Goose's attorney (confirmed by
  Karon on 2026-11-22 as exactly the text below).

APPROVAL GATE. Live partners can use the hosted widget, and live API referrals are
accepted, only when the wording in use has been approved:
  CONSENT_APPROVED_VERSION=<the exact version string below>   (preferred), or
  CONSENT_TEXT_APPROVED=true, which only ever approves the bureau wording
  (that is what the attorney signed off in November).
Approving by version means a wording change can never go live on an old approval.

WHENEVER A TEXT CHANGES, change its version too: every referral stores the version
string the applicant agreed to, which is the audit trail.

Paragraphs are separated by a blank line and rendered as separate paragraphs.
"""
import os

BUREAU_CONSENT_VERSION = "widget-2026-11-v2"

BUREAU_CONSENT_TEXT = (
    "By checking the box and typing my name below, I authorize Capital Goose and the lenders "
    "it works with to obtain my personal consumer credit report and related information from "
    "one or more consumer reporting agencies. I understand this is a soft inquiry that does not "
    "affect my credit score, and that it is requested only to evaluate whether I may qualify for "
    "the business financing I am asking about."
    "\n\n"
    "I understand that Capital Goose will share the information I provide here, and a summary of "
    "my credit information, with the lender it selects as the best fit, only so that lender can "
    "evaluate my request. Capital Goose may receive a referral fee from a lender if a loan is made; "
    "any such fee will be disclosed as required by law."
    "\n\n"
    "I agree that typing my name is my electronic signature and has the same effect as a "
    "handwritten signature, and that I may receive records about this request electronically."
    "\n\n"
    "I understand that finding out whether I may qualify is not a loan approval or a commitment to "
    "lend, and that final decisions are made by the lender after reviewing my documents. I confirm "
    "that the information I provided is accurate and that I am at least 18 years old."
)

SELF_REPORTED_CONSENT_VERSION = "widget-2026-12-sr-v1"

SELF_REPORTED_CONSENT_TEXT = (
    "By checking the box and typing my name below, I ask Capital Goose to review the business and "
    "personal information I provide, including the credit score range I select, to see whether I "
    "may qualify for the business financing I am asking about. Capital Goose does not obtain my "
    "credit report or contact any credit bureau for this request, and this request does not affect "
    "my credit score."
    "\n\n"
    "I understand that Capital Goose will share the information I provide here, including the credit "
    "score range I select, with the one lender it selects as the best fit, only so that lender can "
    "evaluate my request. That lender may ask for my separate permission before it obtains my credit "
    "report. Capital Goose may receive a referral fee from a lender if a loan is made; any such fee "
    "will be disclosed as required by law."
    "\n\n"
    "I agree that Capital Goose may email me about this request, including status updates and "
    "check-ins, and may use information about this request, with my name and contact details "
    "removed, to improve how it matches businesses with lenders."
    "\n\n"
    "I agree that typing my name is my electronic signature and has the same effect as a "
    "handwritten signature, and that I may receive records about this request electronically."
    "\n\n"
    "I understand that finding out whether I may qualify is not a loan approval or a commitment to "
    "lend, and that final decisions are made by the lender after reviewing my documents and credit. "
    "I confirm that the information I provided, including my credit score range, is accurate to the "
    "best of my knowledge and that I am at least 18 years old."
)


def _self_reported_mode() -> bool:
    return os.environ.get("CREDIT_PROVIDER", "simulated").strip().lower() == "self_reported"


def current_consent() -> tuple:
    """(version, text) of the wording applicants must see right now."""
    if _self_reported_mode():
        return SELF_REPORTED_CONSENT_VERSION, SELF_REPORTED_CONSENT_TEXT
    return BUREAU_CONSENT_VERSION, BUREAU_CONSENT_TEXT


def consent_text_approved() -> bool:
    version, _ = current_consent()
    approved_version = os.environ.get("CONSENT_APPROVED_VERSION", "").strip()
    if approved_version:
        return approved_version == version
    legacy = os.environ.get("CONSENT_TEXT_APPROVED", "").strip().lower() == "true"
    return legacy and version == BUREAU_CONSENT_VERSION
