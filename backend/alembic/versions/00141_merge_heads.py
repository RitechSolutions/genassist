"""merge heads

Revision ID: a07e302ae9b9
Revises: 4b4ec3c41a1c, 5b1f0c7d9e42
Create Date: 2026-12-10 11:13:10.810816

"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = 'a07e302ae9b9'
down_revision: Union[str, None] = ('4b4ec3c41a1c', '5b1f0c7d9e42')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
