"""add ML model versions

Adds ml_model_versions and ml_models.active_version_id, then gives every live
model whose file is still there an Active v1 that points at the file it uses
today. The model row keeps its columns and mirrors its Active version, so
readers that don't know about versions keep working.

A model gets no v1 when its file is gone: it has no file reference at all, or
its pkl_file_id names no live row in files. A local pkl_file path with no file
id counts as present, since the database can't see the disk. Models that
already have a version are skipped, so running the backfill twice changes
nothing. scripts/ml_model_versions_dry_run.py reports the same counts without
writing anything.

Revision ID: 7d2b9e4c1a58
Revises: 2434847a42e8
Create Date: 2026-11-27 19:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7d2b9e4c1a58"
down_revision: Union[str, None] = "2434847a42e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# pkl_file_id is free text: clean it the way Python's UUID() reads it, as
# MLModelsRepository.is_file_referenced does.
_CLEAN_FILE_ID = (
    "replace(replace(replace(replace(replace(lower(m.pkl_file_id),"
    " 'urn:', ''), 'uuid:', ''), '-', ''), '{', ''), '}', '')"
)

# A file id that isn't a UUID names no file.
FILE_PRESENT = f"""
    CASE
        WHEN nullif(btrim(m.pkl_file_id), '') IS NULL THEN nullif(btrim(m.pkl_file), '') IS NOT NULL
        WHEN {_CLEAN_FILE_ID} !~ '^[0-9a-f]{{32}}$' THEN false
        ELSE EXISTS (
            SELECT 1 FROM files f
            WHERE f.id = ({_CLEAN_FILE_ID})::uuid AND f.is_deleted = 0
        )
    END
"""

HAS_VERSION = "EXISTS (SELECT 1 FROM ml_model_versions v WHERE v.model_id = m.id)"

# One row per live model: whether it already has a version, and whether its file is there.
STATUS_SQL = f"""
    SELECT m.id, m.name, {HAS_VERSION} AS has_version, {FILE_PRESENT} AS file_present
    FROM ml_models m
    WHERE m.is_deleted = 0
"""

BACKFILL_SQL = f"""
    INSERT INTO ml_model_versions (
        id, model_id, version_number, stage,
        pkl_file, pkl_file_id, file_sha256,
        model_type, features, target_variable, inference_params, training_metrics,
        score_status, score_note, source,
        trained_by_workflow_id, trained_by_workflow_version, trained_by_node_id,
        created_by, updated_by, created_at, updated_at, is_deleted
    )
    SELECT
        gen_random_uuid(), m.id, 1, 'candidate',
        m.pkl_file, m.pkl_file_id, NULL,
        m.model_type, m.features, m.target_variable, m.inference_params, m.training_metrics,
        CASE WHEN m.training_metrics IS NOT NULL AND m.training_metrics <> '{{}}'::jsonb
             THEN 'scored' ELSE 'migrated' END,
        CASE WHEN m.training_metrics IS NOT NULL AND m.training_metrics <> '{{}}'::jsonb
             THEN NULL ELSE 'Migrated, not scored' END,
        'migration',
        m.trained_by_workflow_id, w.version, m.trained_by_node_id,
        m.created_by, m.created_by, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 0
    FROM ml_models m
    LEFT JOIN workflows w ON w.id = m.trained_by_workflow_id
    WHERE m.is_deleted = 0
      AND NOT {HAS_VERSION}
      AND {FILE_PRESENT}
"""

POINT_AT_V1_SQL = """
    UPDATE ml_models m
    SET active_version_id = v.id
    FROM ml_model_versions v
    WHERE v.model_id = m.id
      AND v.version_number = 1
      AND v.source = 'migration'
      AND m.active_version_id IS NULL
"""


def backfill(bind) -> None:
    """Give each live model with a file an Active v1. Safe to run again."""
    bind.execute(sa.text(BACKFILL_SQL))
    bind.execute(sa.text(POINT_AT_V1_SQL))


def upgrade() -> None:
    op.create_table(
        "ml_model_versions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("model_id", sa.UUID(), sa.ForeignKey("ml_models.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("pkl_file", sa.String(length=500), nullable=True),
        sa.Column("pkl_file_id", sa.String(length=500), nullable=True),
        sa.Column("file_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "model_type",
            postgresql.ENUM(name="model_type_enum", create_type=False),
            nullable=False,
        ),
        sa.Column("features", postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column("target_variable", sa.String(length=255), nullable=False),
        sa.Column("inference_params", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("training_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("score_status", sa.String(length=16), nullable=False),
        sa.Column("score_note", sa.Text(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("trained_by_workflow_id", sa.UUID(), nullable=True),
        sa.Column("trained_by_workflow_version", sa.Text(), nullable=True),
        sa.Column("trained_by_node_id", sa.Text(), nullable=True),
        sa.Column(
            "pipeline_run_id",
            sa.UUID(),
            sa.ForeignKey("ml_model_pipeline_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("recipe", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
        sa.UniqueConstraint("model_id", "version_number", name="uq_ml_model_versions_model_number"),
        sa.CheckConstraint("stage IN ('candidate', 'retired')", name="ck_ml_model_versions_stage"),
        sa.CheckConstraint(
            "source IN ('migration', 'training', 'upload', 'edit')", name="ck_ml_model_versions_source"
        ),
        sa.CheckConstraint(
            "score_status IN ('scored', 'not_scored', 'migrated')", name="ck_ml_model_versions_score_status"
        ),
    )
    op.create_index("ix_ml_model_versions_pipeline_run_id", "ml_model_versions", ["pipeline_run_id"])
    op.add_column("ml_models", sa.Column("active_version_id", sa.UUID(), nullable=True))
    # NOT VALID, so ml_models isn't scanned while writes to it are blocked. New rows
    # and the backfill below are still checked; 00138 validates the rest.
    op.execute(
        "ALTER TABLE ml_models ADD CONSTRAINT ml_models_active_version_id_fkey"
        " FOREIGN KEY (active_version_id) REFERENCES ml_model_versions (id)"
        " ON DELETE SET NULL NOT VALID"
    )
    backfill(op.get_bind())


def downgrade() -> None:
    # The model rows keep every column they had, so dropping the versions loses
    # no data the old build reads.
    op.drop_constraint("ml_models_active_version_id_fkey", "ml_models", type_="foreignkey")
    op.drop_column("ml_models", "active_version_id")
    op.drop_table("ml_model_versions")
