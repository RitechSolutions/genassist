"""add ml_model_promotions: who changed a model's Active version, and why

One row per change of ml_models.active_version_id: by Promote, Roll back or an
automatic promotion, or by a save whose new version goes Active at once. It
keeps the version before and after (ids and numbers), the action, an optional
reason and the pipeline run; created_by and created_at say who and when.

Entries are an audit record: a trigger refuses UPDATE and DELETE, and the keys
to models and versions don't cascade (models are soft-deleted). A new table
only; existing tables are not touched.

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

# Kept here rather than imported, so the migration doesn't change if the model does.
APPEND_ONLY_SQL = (
    "CREATE OR REPLACE FUNCTION ml_model_promotions_append_only() RETURNS trigger AS $$ "
    "BEGIN RAISE EXCEPTION 'ml_model_promotions entries can''t be changed or deleted'; END; "
    "$$ LANGUAGE plpgsql",
    "CREATE TRIGGER ml_model_promotions_append_only BEFORE UPDATE OR DELETE ON ml_model_promotions "
    "FOR EACH ROW EXECUTE FUNCTION ml_model_promotions_append_only()",
)


def upgrade() -> None:
    op.create_table(
        "ml_model_promotions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("model_id", sa.UUID(), sa.ForeignKey("ml_models.id"), nullable=False),
        sa.Column("from_version_id", sa.UUID(), sa.ForeignKey("ml_model_versions.id"), nullable=True),
        sa.Column("from_version_number", sa.Integer(), nullable=True),
        sa.Column("to_version_id", sa.UUID(), sa.ForeignKey("ml_model_versions.id"), nullable=False),
        sa.Column("to_version_number", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        # No ON DELETE action: SET NULL would be an UPDATE, which the trigger refuses.
        sa.Column("pipeline_run_id", sa.UUID(), sa.ForeignKey("ml_model_pipeline_runs.id"), nullable=True),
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
            "action IN ('promote', 'roll_back', 'automatic', 'training', 'upload', 'edit')",
            name="ck_ml_model_promotions_action",
        ),
    )
    op.create_index(
        "ix_ml_model_promotions_model_created", "ml_model_promotions", ["model_id", "created_at"]
    )
    # The same statements db/models/ml_model.py attaches to create_all.
    for statement in APPEND_ONLY_SQL:
        op.execute(statement)


def downgrade() -> None:
    op.drop_index("ix_ml_model_promotions_model_created", table_name="ml_model_promotions")
    op.drop_table("ml_model_promotions")  # drops its trigger too
    op.execute("DROP FUNCTION IF EXISTS ml_model_promotions_append_only()")
