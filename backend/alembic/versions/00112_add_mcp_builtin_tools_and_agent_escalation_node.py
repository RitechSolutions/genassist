"""add mcp builtin tools and agent escalation node

Revision ID: 8f56941fefe5
Revises: 454448e85877
Create Date: 2026-12-16 19:03:29.383890
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8f56941fefe5"
down_revision: Union[str, None] = "454448e85877"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column("escalation_node_type", sa.String(length=100), nullable=True),
        if_not_exists=True,
    )
    op.add_column(
        "mcp_servers",
        sa.Column(
            "builtin_tools",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_column("mcp_servers", "builtin_tools")
    op.drop_column("agents", "escalation_node_type")
