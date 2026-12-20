"""Baseline: the schema changes main.py used to run on every startup.

Production was created before Alembic, so its first `upgrade` runs these once.
Every statement is safe on a database that already has the change. They use
Postgres syntax; a SQLite database is always built fresh from the models, so it
skips them.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-20
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

LEGACY_STATEMENTS = [
    "ALTER TABLE IF EXISTS document_access_grants ADD COLUMN IF NOT EXISTS bank_profile_id INTEGER",
    "ALTER TABLE IF EXISTS document_blobs ADD COLUMN IF NOT EXISTS doc_type VARCHAR",
    "ALTER TABLE IF EXISTS referral_status_events ADD COLUMN IF NOT EXISTS reason_code VARCHAR",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS allowed_states VARCHAR",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS geography_status VARCHAR",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS min_dscr DOUBLE PRECISION",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS min_annual_revenue INTEGER",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS min_loan_amount INTEGER",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS max_loan_amount INTEGER",
    "ALTER TABLE IF EXISTS bank_profiles DROP COLUMN IF EXISTS geographic_scope",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS rm_name VARCHAR",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS rm_email VARCHAR",
    "ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS rm_phone VARCHAR",
    "ALTER TABLE IF EXISTS bank_users ALTER COLUMN password_hash DROP NOT NULL",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS status VARCHAR",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS invite_token_hash VARCHAR",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS invite_expires_at TIMESTAMP WITH TIME ZONE",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS mfa_secret_enc VARCHAR",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS mfa_enabled BOOLEAN DEFAULT FALSE",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS mfa_last_step INTEGER",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS failed_attempts INTEGER DEFAULT 0",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS locked_until TIMESTAMP WITH TIME ZONE",
    "ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMP WITH TIME ZONE",
    "ALTER TABLE IF EXISTS document_access_log ALTER COLUMN application_id DROP NOT NULL",
    "ALTER TABLE IF EXISTS document_access_log ADD COLUMN IF NOT EXISTS outcome VARCHAR",
    "ALTER TABLE IF EXISTS document_access_log ADD COLUMN IF NOT EXISTS reason VARCHAR",
    "ALTER TABLE IF EXISTS document_access_log ADD COLUMN IF NOT EXISTS code_hint VARCHAR",
]


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for statement in LEGACY_STATEMENTS:
        op.execute(statement)
    # Old shared-password bank logins have no status. Banks now get in through
    # invitations only, so remove them (this used to run on every startup).
    if sa.inspect(bind).has_table("bank_users"):
        op.execute("DELETE FROM bank_users WHERE status IS NULL")


def downgrade():
    pass
