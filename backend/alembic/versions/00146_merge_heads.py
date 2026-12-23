"""merge heads

Revision ID: 8c9ec812a1cb
Revises: 6d2a9e4b1c73, 6bcb8d88577f
Create Date: 2026-12-22 12:27:36.000000

"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = '8c9ec812a1cb'
down_revision: Union[str, Sequence[str], None] = ('6d2a9e4b1c73', '6bcb8d88577f')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
