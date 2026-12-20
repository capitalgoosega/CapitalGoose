"""
Runs database migrations at startup.

- Brand-new database (no tables yet): build every table from the models, then
  stamp it as up to date. Migrations exist to change databases that already
  hold data, so a new one doesn't need to replay them.
- Existing database: run `alembic upgrade head`. Each migration runs exactly
  once; Alembic records what has run in the alembic_version table.

Production (Railway) was created before Alembic. Its first upgrade runs the
baseline migration, which is the set of statements main.py used to run on every
startup, all written so they are safe on a database that already has them.

To change the schema: edit the model, then add a migration with
    alembic revision -m "what changed"
and write the upgrade by hand (see migrations/versions for examples).
"""
import os

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app.db.session import Base, engine

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def alembic_config() -> Config:
    cfg = Config(os.path.join(_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(_ROOT, "migrations"))
    return cfg


def _import_models():
    # Every model module must be imported so create_all sees its table.
    import app.models  # noqa: F401
    from app.models import (  # noqa: F401
        access_code, access_log, application, application_financials, audit_event,
        bank_profile, bank_user, document_blob, eligibility_result, partner, soft_pull_result,
    )


def run_migrations():
    _import_models()
    cfg = alembic_config()
    tables = set(inspect(engine).get_table_names())
    app_tables = tables - {"alembic_version"}
    if not app_tables:
        Base.metadata.create_all(bind=engine)
        command.stamp(cfg, "head")
        return
    command.upgrade(cfg, "head")
    # Picks up any brand-new table a model adds without its own migration.
    Base.metadata.create_all(bind=engine)
