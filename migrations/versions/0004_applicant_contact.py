"""Encrypted applicant contact details (home address, phone) for pre-filling SBA forms.

Adds applications.contact_enc. Date of birth is still never stored.

Revision ID: 0004_applicant_contact
Revises: 0003_tracker_requests_rematch
Create Date: 2026-12-27
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_applicant_contact"
down_revision = "0003_tracker_requests_rematch"
branch_labels = None
depends_on = None


def upgrade():
    insp = sa.inspect(op.get_bind())
    if insp.has_table("applications") and "contact_enc" not in {c["name"] for c in insp.get_columns("applications")}:
        op.add_column("applications", sa.Column("contact_enc", sa.Text(), nullable=True))


def downgrade():
    pass
