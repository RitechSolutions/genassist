"""add reply summary to agent response logs

Revision ID: 4b4ec3c41a1c
Revises: 2434847a42e8
Create Date: 2026-12-08 09:16:35.564033

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic
revision: str = "4b4ec3c41a1c"
down_revision: Union[str, None] = "2434847a42e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "agent_response_logs"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("status", sa.String(length=32), nullable=True), if_not_exists=True)
    op.add_column(TABLE, sa.Column("response_time_ms", sa.Integer(), nullable=True), if_not_exists=True)
    op.add_column(TABLE, sa.Column("step_count", sa.Integer(), nullable=True), if_not_exists=True)
    op.add_column(TABLE, sa.Column("slowest_step", postgresql.JSONB(), nullable=True), if_not_exists=True)
    op.add_column(TABLE, sa.Column("failed_steps", postgresql.JSONB(), nullable=True), if_not_exists=True)
    op.add_column(TABLE, sa.Column("tool_calls", postgresql.JSONB(), nullable=True), if_not_exists=True)
    op.add_column(TABLE, sa.Column("knowledge_articles", sa.Integer(), nullable=True), if_not_exists=True)


def downgrade() -> None:
    for column in (
        "knowledge_articles",
        "tool_calls",
        "failed_steps",
        "slowest_step",
        "step_count",
        "response_time_ms",
        "status",
    ):
        op.drop_column(TABLE, column)
