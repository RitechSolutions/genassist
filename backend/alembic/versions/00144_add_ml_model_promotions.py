"""add ml_model_promotions: who changed a model's Active version, and why

One row per change of ml_models.active_version_id made by Promote, Roll back
or an automatic promotion: the version before and after, the action, an
optional reason and the pipeline run. created_by and created_at say who and
when. A new table only; existing tables are not touched.

Revision ID: 6d2a9e4b1c73
Revises: 6c2e9f4a8b13
Create Date: 2026-12-14 11:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6d2a9e4b1c73"
down_revision: Union[str, None] = "6c2e9f4a8b13"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ml_model_promotions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("model_id", sa.UUID(), sa.ForeignKey("ml_models.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "from_version_id",
            sa.UUID(),
            sa.ForeignKey("ml_model_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "to_version_id",
            sa.UUID(),
            sa.ForeignKey("ml_model_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "pipeline_run_id",
            sa.UUID(),
            sa.ForeignKey("ml_model_pipeline_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=True,
        ),
        sa.Column("is_deleted", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "action IN ('promote', 'roll_back', 'automatic')", name="ck_ml_model_promotions_action"
        ),
    )
    op.create_index(
        "ix_ml_model_promotions_model_created", "ml_model_promotions", ["model_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_ml_model_promotions_model_created", table_name="ml_model_promotions")
    op.drop_table("ml_model_promotions")
