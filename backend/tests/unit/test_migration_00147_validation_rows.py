"""Migration 00147 makes the table the model describes, and its downgrade removes it.
Runs against a throwaway Postgres database; skips when no Postgres is reachable."""

import importlib.util
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.config.settings import settings
from app.db.models.ml_model import MLModelValidationRows

_MIGRATION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "00147_add_ml_model_validation_rows.py"
_TABLE = MLModelValidationRows.__tablename__


@pytest.fixture
def connection():
    server = make_url(settings.DATABASE_URL_SYNC)
    name = f"test_00147_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(server.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except sa.exc.OperationalError as e:
        admin.dispose()
        pytest.skip(f"no Postgres to run the migration against: {e.orig}")
    engine = sa.create_engine(server.set(database=name))
    try:
        with engine.connect() as conn:
            conn.execute(sa.text("CREATE TABLE ml_model_versions (id uuid PRIMARY KEY)"))
            yield conn
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _shape(inspector):
    columns = {c["name"]: (str(c["type"]), c["nullable"]) for c in inspector.get_columns(_TABLE)}
    (key,) = inspector.get_foreign_keys(_TABLE)
    unique = [c["column_names"] for c in inspector.get_unique_constraints(_TABLE)]
    return columns, key["referred_table"], key["options"], unique


def test_upgrade_makes_the_models_table_and_downgrade_removes_it(connection):
    spec = importlib.util.spec_from_file_location("migration_00147", _MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
        migrated = _shape(sa.inspect(connection))
        migration.downgrade()
    assert not sa.inspect(connection).has_table(_TABLE)
    MLModelValidationRows.__table__.create(connection)
    assert migrated == _shape(sa.inspect(connection))
    assert migrated[1:] == ("ml_model_versions", {"ondelete": "CASCADE"}, [["version_id"]])
