"""add the local file an ML model version was copied from

A version made from a local pkl_file keeps its own copy under
ml_models/versions/<model id>/ and the model row points at the copy. The path
the user registered is kept in source_pkl_file, so deleting the model can still
remove that file, as it did before versions. Nullable, no default, no backfill:
adding the column only touches the catalog.

Revision ID: 5b1f0c7d9e42
Revises: 3e8a5c1f9b27
Create Date: 2026-12-09 17:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b1f0c7d9e42"
down_revision: Union[str, None] = "3e8a5c1f9b27"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("ml_model_versions", sa.Column("source_pkl_file", sa.String(length=500), nullable=True))


def downgrade() -> None:
    op.drop_column("ml_model_versions", "source_pkl_file")
