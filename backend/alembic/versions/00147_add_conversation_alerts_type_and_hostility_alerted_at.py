"""add conversation alerts app setting type and hostility alerted at

Adds 'ConversationAlerts' to the allowed values of the app_settings.type check
constraint, so an admin can save who is alerted about hostile chats, and
conversations.hostility_slack_alerted_at and hostility_email_alerted_at, which
record that a chat's alert went out on that channel.

The check goes back NOT VALID and is validated after the settings change
commits, an exception to alembic/README section 6: VALIDATE takes SHARE UPDATE
EXCLUSIVE, which blocks no app reads or writes.

Revision ID: a41c7e92d5b0
Revises: 8c9ec812a1cb
Create Date: 2026-12-28 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "a41c7e92d5b0"
down_revision: Union[str, None] = "8c9ec812a1cb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONSTRAINT = "app_settings_type_check"
_TABLE = "app_settings"
_OLD_TYPES = (
    "'Zendesk', 'WhatsApp', 'Gmail', 'Microsoft', 'Slack', 'Jira', 'SMTP', "
    "'Salesforce', 'FileManagerSettings', 'Other', 'Security', 'MLRunAlerts'"
)
_NEW_TYPES = _OLD_TYPES + ", 'ConversationAlerts'"


def _allow_types(types: str) -> None:
    op.execute(
        f"-- squawk-ignore ban-drop-constraint\n"
        f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}"
    )
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} CHECK (type IN ({types})) NOT VALID")
    # Entering the block commits: no transaction locks both tables, and a retry can repeat this part.
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE {_TABLE} VALIDATE CONSTRAINT {_CONSTRAINT}")


def upgrade() -> None:
    _allow_types(_NEW_TYPES)
    op.add_column("conversations", sa.Column("hostility_slack_alerted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("conversations", sa.Column("hostility_email_alerted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute(f"DELETE FROM {_TABLE} WHERE type = 'ConversationAlerts'")
    _allow_types(_OLD_TYPES)
    op.drop_column("conversations", "hostility_email_alerted_at")
    op.drop_column("conversations", "hostility_slack_alerted_at")
