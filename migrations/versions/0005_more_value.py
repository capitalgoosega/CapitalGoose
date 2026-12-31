"""Lender typical terms, advance consent for backup lenders, and check-again reminders.

Adds bank_profiles.typical_rate / typical_term / typical_days_to_decision and
referrals.auto_next_json / recheck_at / recheck_sent_at. All nullable; nothing changes until used.

Revision ID: 0005_more_value
Revises: 0004_applicant_contact
Create Date: 2026-12-31
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_more_value"
down_revision = "0004_applicant_contact"
branch_labels = None
depends_on = None

COLUMNS = {
    "bank_profiles": [
        ("typical_rate", sa.String()),
        ("typical_term", sa.String()),
        ("typical_days_to_decision", sa.Integer()),
    ],
    "referrals": [
        ("auto_next_json", sa.Text()),
        ("recheck_at", sa.DateTime(timezone=True)),
        ("recheck_sent_at", sa.DateTime(timezone=True)),
    ],
}


def upgrade():
    insp = sa.inspect(op.get_bind())
    for table, cols in COLUMNS.items():
        if not insp.has_table(table):
            continue
        have = {c["name"] for c in insp.get_columns(table)}
        for name, type_ in cols:
            if name not in have:
                op.add_column(table, sa.Column(name, type_, nullable=True))


def downgrade():
    pass
