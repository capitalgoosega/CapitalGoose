"""Enable and verify every lender in the starting list (Dec 2026 decision).

The startup seed never overwrites values already in the database, so changing
active/verified in SEED_LENDERS alone would not reach production. This runs once.
Lenders with no contact email or no confirmed states (KeyBank, TD Bank today)
still can't be matched until those are filled in through /admin/lenders.

Revision ID: 0002_enable_all_lenders
Revises: 0001_baseline
Create Date: 2026-12-20
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_enable_all_lenders"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

LENDERS = [
    "AFN (Advance Financial)", "Celtic Bank", "KeyBank", "TD Bank", "Scale Bank",
    "United Midwest", "South State Bank", "HTB",
]


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("bank_profiles"):
        return
    bank_profiles = sa.table(
        "bank_profiles",
        sa.column("name", sa.String), sa.column("active", sa.Boolean), sa.column("verified", sa.Boolean),
    )
    op.execute(
        bank_profiles.update()
        .where(bank_profiles.c.name.in_(LENDERS))
        .values(active=True, verified=True)
    )


def downgrade():
    pass
