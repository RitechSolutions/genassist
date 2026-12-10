"""add reply filter indexes

Adds three partial indexes on ``agent_response_logs`` that serve the
conversation list's reply filters: replies that failed, replies by how long
the user waited, and replies by the tools they called. Each covers only
non-deleted rows that carry the value the filter reads.

Revision ID: 15c63a7817a2
Revises: a07e302ae9b9
Create Date: 2026-12-10 17:36:25.446485

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "15c63a7817a2"
down_revision: Union[str, None] = "a07e302ae9b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "agent_response_logs"
_INDEXES = {
    "ix_agent_response_logs_failed_reply": (
        "(conversation_id) WHERE is_deleted = 0 AND (status = 'failed' OR failed_steps <> '[]'::jsonb)"
    ),
    "ix_agent_response_logs_response_time": (
        "(response_time_ms, conversation_id) WHERE is_deleted = 0 AND response_time_ms IS NOT NULL"
    ),
    "ix_agent_response_logs_tool_calls": (
        "USING gin (tool_calls jsonb_path_ops) WHERE is_deleted = 0 AND tool_calls IS NOT NULL"
    ),
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, definition in _INDEXES.items():
            left_invalid = op.get_bind().scalar(
                sa.text("SELECT NOT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
                {"name": name},
            )
            if left_invalid:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {_TABLE} {definition}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in _INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
