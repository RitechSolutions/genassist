"""add ml_model_promotions: who changed a model's Active version, and why

One row per change of ml_models.active_version_id: by Promote, Roll back or an
automatic promotion, or by a save whose new version goes Active at once. It
keeps the version before and after (ids and numbers), the action, an optional
reason and the pipeline run; created_by and created_at say who and when.

Entries are an audit record: a trigger refuses UPDATE and DELETE, and the keys
to models and versions don't cascade (models are soft-deleted). A new table
only; existing tables are not touched.

Runs while the old pods still serve traffic. Its foreign keys lock the three
tables they reference (ml_models, ml_model_versions, ml_model_pipeline_runs),
which the app writes in both orders, so taking them one by one could deadlock
with a request. All locks are taken first, with waits shorter than Postgres's
deadlock check (see _lock_up_front, as in 00128).

Revision ID: 6d2a9e4b1c73
Revises: 6c2e9f4a8b13
Create Date: 2026-12-14 11:00:00.000000
"""

import time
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


_REFERENCED = ("ml_models", "ml_model_versions", "ml_model_pipeline_runs")

_LOCK_NOT_AVAILABLE = "55P03"
_LOCK_WAIT_MS = 500  # below Postgres's default deadlock_timeout (1s)
_LOCK_WAIT_HOLDING_MS = 150  # per lock, while the first table is already held
_LOCK_PAUSE_SECONDS = 0.2
_LOCK_PATIENCE_SECONDS = 45


def _lock_up_front(mode: str, tables: tuple) -> None:
    """Take every lock this migration needs before changing anything.

    Each wait is capped below Postgres's deadlock check (deadlock_timeout, 1s by
    default): if a request holds a lock needed here, the attempt gives up and its
    savepoint releases whatever it took, so Postgres never has to kill a request.
    The first table is waited for longest, while nothing is held yet; the others
    get a short wait, so a failed attempt holds the first table only briefly.
    Attempts repeat for _LOCK_PATIENCE_SECONDS; after that the 55P03 goes to the
    runner, which retries the whole migration. Once the locks are held, no
    statement below waits for another.
    """
    bind = op.get_bind()
    first, rest = tables[0], tables[1:]
    deadline = time.monotonic() + _LOCK_PATIENCE_SECONDS
    while True:
        try:
            with bind.begin_nested():
                op.execute(f"SET LOCAL lock_timeout = '{_LOCK_WAIT_MS}ms'")
                op.execute(f"LOCK TABLE {first} IN {mode} MODE")
                op.execute(f"SET LOCAL lock_timeout = '{_LOCK_WAIT_HOLDING_MS}ms'")
                op.execute(f"LOCK TABLE {', '.join(rest)} IN {mode} MODE")
            return
        except sa.exc.DBAPIError as error:
            if getattr(error.orig, "pgcode", None) != _LOCK_NOT_AVAILABLE or time.monotonic() >= deadline:
                raise
            time.sleep(_LOCK_PAUSE_SECONDS)


def upgrade() -> None:
    # Adding a foreign key takes SHARE ROW EXCLUSIVE on the table it references.
    _lock_up_front("SHARE ROW EXCLUSIVE", _REFERENCED)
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
    # Dropping the table drops its foreign keys, which needs ACCESS EXCLUSIVE on
    # the tables they reference.
    _lock_up_front("ACCESS EXCLUSIVE", ("ml_model_promotions",) + _REFERENCED)
    op.drop_index("ix_ml_model_promotions_model_created", table_name="ml_model_promotions")
    op.drop_table("ml_model_promotions")  # drops its trigger too
    op.execute("DROP FUNCTION IF EXISTS ml_model_promotions_append_only()")
