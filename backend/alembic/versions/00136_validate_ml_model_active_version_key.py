"""validate the ML model Active version foreign key

00135 added ml_models_active_version_id_fkey NOT VALID, so it never scanned
ml_models while holding its locks. VALIDATE CONSTRAINT scans the table under
SHARE UPDATE EXCLUSIVE (and ROW SHARE on ml_model_versions), which does not
block reads or writes, in its own migration transaction.

Revision ID: 3e8a5c1f9b27
Revises: 7d2b9e4c1a58
Create Date: 2026-11-30 10:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3e8a5c1f9b27"
down_revision: Union[str, None] = "7d2b9e4c1a58"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE ml_models VALIDATE CONSTRAINT ml_models_active_version_id_fkey")


def downgrade() -> None:
    # Nothing to undo: a validated key is the same key. 00135's downgrade drops it.
    pass
