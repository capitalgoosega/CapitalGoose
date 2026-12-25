"""Applicant status tracker, lender requests/messages, second match, per-lender document lists.

Adds referrals.parent_referral_id and bank_profiles.required_doc_types. The new file_messages
table is created from the model at startup.

Revision ID: 0003_tracker_requests_rematch
Revises: 0002_enable_all_lenders
Create Date: 2026-12-25
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_tracker_requests_rematch"
down_revision = "0002_enable_all_lenders"
branch_labels = None
depends_on = None


def _has_column(table, column):
    insp = sa.inspect(op.get_bind())
    return insp.has_table(table) and column in {c["name"] for c in insp.get_columns(table)}


def upgrade():
    insp = sa.inspect(op.get_bind())
    if insp.has_table("referrals") and not _has_column("referrals", "parent_referral_id"):
        op.add_column("referrals", sa.Column("parent_referral_id", sa.Integer(), nullable=True))
        op.create_index("ix_referrals_parent_referral_id", "referrals", ["parent_referral_id"])
    if insp.has_table("bank_profiles") and not _has_column("bank_profiles", "required_doc_types"):
        op.add_column("bank_profiles", sa.Column("required_doc_types", sa.Text(), nullable=True))


def downgrade():
    pass
