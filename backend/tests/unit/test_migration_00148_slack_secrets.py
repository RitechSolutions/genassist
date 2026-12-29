import importlib.util
import json
import logging
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.config.settings import settings
from app.core.utils.encryption_utils import decrypt_key, encrypt_key

_MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "alembic" / "versions" / "00148_encrypt_slack_secrets_and_redact_audit_copies.py"
)
_SCHEMA = """
CREATE TABLE app_settings (id uuid PRIMARY KEY, type varchar(50) NOT NULL, "values" jsonb NOT NULL);
CREATE TABLE audit_log (
    id serial PRIMARY KEY, table_name varchar(255) NOT NULL, record_id uuid NOT NULL,
    action_name varchar(255) NOT NULL, json_changes text
);
"""


@pytest.fixture
def engine():
    server = make_url(settings.DATABASE_URL_SYNC)
    name = f"test_00148_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(server.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except sa.exc.OperationalError as e:
        admin.dispose()
        pytest.skip(f"no Postgres to run the migration against: {e.orig}")
    db = sa.create_engine(server.set(database=name))
    try:
        with db.begin() as conn:
            conn.execute(sa.text(_SCHEMA))
        yield db
    finally:
        db.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def upgrade(engine, monkeypatch):
    spec = importlib.util.spec_from_file_location("migration_00148", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run():
        with engine.begin() as conn:
            monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))
            module.upgrade()

    return run


def _setting(engine, values, type_="Slack") -> uuid.UUID:
    setting_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(sa.text('INSERT INTO app_settings (id, type, "values") VALUES (:id, :type, CAST(:v AS jsonb))'),
                     {"id": setting_id, "type": type_, "v": json.dumps(values)})
    return setting_id


def _audit(engine, record_id, changes, table="app_settings", action="Update") -> int:
    text = changes if isinstance(changes, str) else json.dumps(changes)
    with engine.begin() as conn:
        return conn.execute(
            sa.text("INSERT INTO audit_log (table_name, record_id, action_name, json_changes)"
                    " VALUES (:t, :r, :a, :c) RETURNING id"),
            {"t": table, "r": record_id, "a": action, "c": text}).scalar_one()


def _values(engine) -> dict:
    with engine.connect() as conn:
        return {row.id: row.v for row in conn.execute(sa.text('SELECT id, "values" AS v FROM app_settings'))}


def _changes(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(sa.text("SELECT id, json_changes FROM audit_log")).tuples().all())


def test_plain_secrets_are_encrypted_and_everything_else_is_left_alone(engine, upgrade):
    plain = _setting(engine, {"slack_bot_token": "xoxb-test", "slack_signing_secret": "sign-test", "note": "keep"})
    converted = {"slack_bot_token": encrypt_key("xoxb-enc"), "slack_signing_secret": encrypt_key("sign-enc")}
    untouched = {
        _setting(engine, converted): converted,
        _setting(engine, ["xoxb-list"]): ["xoxb-list"],
        _setting(engine, {"slack_bot_token": 7, "slack_signing_secret": ""}): {
            "slack_bot_token": 7, "slack_signing_secret": ""},
        _setting(engine, {}): {},
        _setting(engine, {"slack_bot_token": "xoxb-jira"}, type_="Jira"): {"slack_bot_token": "xoxb-jira"},
    }

    upgrade()

    after = _values(engine)
    stored = after.pop(plain)
    assert stored["note"] == "keep"
    assert stored["slack_bot_token"].startswith("gAAAAA") and stored["slack_signing_secret"].startswith("gAAAAA")
    assert decrypt_key(stored["slack_bot_token"]) == "xoxb-test"
    assert decrypt_key(stored["slack_signing_secret"]) == "sign-test"
    assert after == untouched

    upgrade()
    assert _values(engine) == {plain: stored, **untouched}


def test_audit_copies_of_slack_secrets_are_redacted(engine, upgrade):
    slack = _setting(engine, {"slack_bot_token": "xoxb-test"})
    jira = _setting(engine, {}, type_="Jira")
    change = {
        "values": {"old": {"slack_bot_token": "xoxb-old", "slack_signing_secret": "sign-old", "note": "a"},
                   "new": {"slack_bot_token": "xoxb-test"}},
        "name": {"old": "A", "new": "B"},
    }
    ours = _audit(engine, slack, change)
    deleted_setting = _audit(engine, uuid.uuid4(), change)
    left = {
        _audit(engine, slack, "slack_ is not json"): "slack_ is not json",
        _audit(engine, jira, change): json.dumps(change),
        _audit(engine, slack, change, table="webhooks"): json.dumps(change),
    }

    upgrade()

    after = _changes(engine)
    redacted = {
        "values": {"old": {"slack_bot_token": "[REDACTED]", "slack_signing_secret": "[REDACTED]", "note": "a"},
                   "new": {"slack_bot_token": "[REDACTED]"}},
        "name": {"old": "A", "new": "B"},
    }
    assert json.loads(after.pop(ours)) == redacted
    assert json.loads(after.pop(deleted_setting)) == redacted
    assert after == left

    first = _changes(engine)
    upgrade()
    assert _changes(engine) == first


def test_no_secret_is_logged_even_with_sql_logging_on(engine, upgrade, caplog):
    setting = _setting(engine, {"slack_bot_token": "xoxb-test", "slack_signing_secret": "sign-test"})
    _audit(engine, setting, {"values": {"old": {"slack_bot_token": "xoxb-old"}, "new": {}}})
    engine_logger = logging.getLogger("sqlalchemy.engine")

    with caplog.at_level(logging.DEBUG, logger="sqlalchemy.engine"), caplog.at_level(logging.DEBUG):
        caplog.clear()
        upgrade()
        assert engine_logger.level == logging.DEBUG

    assert "xoxb-" not in caplog.text and "sign-test" not in caplog.text
