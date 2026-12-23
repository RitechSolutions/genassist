"""add_ml_run_alerts_app_setting_type

Adds 'MLRunAlerts' to the allowed values of the app_settings.type check
constraint, so an admin can save the ML Run Alerts settings (email
recipients, Slack channel, web app address) that scheduled pipeline runs
alert with (GEN-95).

The check goes back NOT VALID and is validated after the migration's
transaction commits, an exception to alembic/README section 6: VALIDATE takes
SHARE UPDATE EXCLUSIVE, which blocks no app reads or writes.

Revision ID: 6c2e9f4a8b13
Revises: 15c63a7817a2
Create Date: 2026-12-15 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "6c2e9f4a8b13"
down_revision: Union[str, None] = "15c63a7817a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONSTRAINT = "app_settings_type_check"
_TABLE = "app_settings"
_OLD_TYPES = (
    "'Zendesk', 'WhatsApp', 'Gmail', 'Microsoft', 'Slack', 'Jira', 'SMTP', "
    "'Salesforce', 'FileManagerSettings', 'Other', 'Security'"
)
_NEW_TYPES = _OLD_TYPES + ", 'MLRunAlerts'"


def upgrade() -> None:
    op.execute(
        f"-- squawk-ignore ban-drop-constraint\n"
        f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}"
    )
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} CHECK (type IN ({_NEW_TYPES})) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE {_TABLE} VALIDATE CONSTRAINT {_CONSTRAINT}")


def downgrade() -> None:
    op.execute(f"DELETE FROM {_TABLE} WHERE type = 'MLRunAlerts'")
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
    op.create_check_constraint(_CONSTRAINT, _TABLE, f"type IN ({_OLD_TYPES})")
