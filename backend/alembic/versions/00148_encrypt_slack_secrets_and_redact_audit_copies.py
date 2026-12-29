"""encrypt slack secrets and redact audit copies

Slack settings stored their bot token and signing secret unencrypted, and
every edit copied both into the audit log. Encrypts each one still stored as
plain text and replaces both in past app_settings Update audit entries of
Slack settings, deleted ones included, with "[REDACTED]". Safe to run again:
a second run finds nothing to change.

Revision ID: c9e5a1b47f36
Revises: a41c7e92d5b0
Create Date: 2026-12-28 00:00:00.000000
"""

import json
import logging
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

logger = logging.getLogger("alembic.runtime.migration")

revision: str = "c9e5a1b47f36"
down_revision: Union[str, None] = "a41c7e92d5b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SECRET_FIELDS = ("slack_bot_token", "slack_signing_secret")
_ENCRYPTED_PREFIX = "gAAAAA"
_REDACTED = "[REDACTED]"

_SLACK_SETTINGS = sa.text(
    """
    SELECT id, "values" AS setting_values
    FROM app_settings
    WHERE type = 'Slack'
    ORDER BY id
    FOR UPDATE
    """
)

_SET_SECRET = sa.text(
    """
    UPDATE app_settings
    SET "values" = jsonb_set("values", ARRAY[CAST(:field AS text)], to_jsonb(CAST(:encrypted AS text)))
    WHERE id = :id
    """
)

_AUDIT_ROWS = sa.text(
    """
    SELECT audit.id, audit.json_changes
    FROM audit_log AS audit
    WHERE audit.table_name = 'app_settings'
      AND audit.action_name = 'Update'
      AND audit.json_changes LIKE '%slack_%'
      AND NOT EXISTS (
          SELECT 1 FROM app_settings AS setting
          WHERE setting.id = audit.record_id AND setting.type <> 'Slack'
      )
    ORDER BY audit.id
    """
)

_REDACT_AUDIT_ROW = sa.text("UPDATE audit_log SET json_changes = :json_changes WHERE id = :id")


def _encrypt_plain_secrets(bind) -> None:
    from app.core.utils.encryption_utils import encrypt_key

    encrypted = unreadable = 0
    for row in bind.execute(_SLACK_SETTINGS).all():
        if not isinstance(row.setting_values, dict):
            unreadable += 1
            continue
        for field in _SECRET_FIELDS:
            secret = row.setting_values.get(field)
            if not isinstance(secret, str) or not secret or secret.startswith(_ENCRYPTED_PREFIX):
                continue
            bind.execute(_SET_SECRET, {"field": field, "encrypted": encrypt_key(secret), "id": row.id})
            encrypted += 1

    logger.info("Encrypted %s Slack secrets (%s settings left, their values could not be read)", encrypted, unreadable)


def _redact_side(side) -> bool:
    changed = False
    if isinstance(side, dict):
        for field in _SECRET_FIELDS:
            if field in side and side[field] != _REDACTED:
                side[field] = _REDACTED
                changed = True
    return changed


def _redact_audit_copies(bind) -> None:
    redacted = 0
    unreadable: list[int] = []
    for row in bind.execute(_AUDIT_ROWS).all():
        try:
            changes = json.loads(row.json_changes)
        except ValueError:
            unreadable.append(row.id)
            continue
        if not isinstance(changes, dict):
            unreadable.append(row.id)
            continue
        value_change = changes.get("values")
        if not isinstance(value_change, dict):
            continue
        if any([_redact_side(value_change.get("old")), _redact_side(value_change.get("new"))]):
            bind.execute(_REDACT_AUDIT_ROW, {"json_changes": json.dumps(changes), "id": row.id})
            redacted += 1

    logger.info("Redacted Slack secrets in %s audit entries", redacted)
    if unreadable:
        logger.warning(
            "Left %s Slack setting audit entries as they are, their changes could not be read: ids %s",
            len(unreadable),
            unreadable,
        )


def upgrade() -> None:
    bind = op.get_bind()
    engine_logger = logging.getLogger("sqlalchemy.engine")
    previous_level = engine_logger.level
    # Statement and row logging would write the raw secrets to the logs.
    engine_logger.setLevel(logging.WARNING)
    try:
        _encrypt_plain_secrets(bind)
        _redact_audit_copies(bind)
    finally:
        engine_logger.setLevel(previous_level)


def downgrade() -> None:
    # Nothing to undo: secrets never go back to plain text.
    pass
