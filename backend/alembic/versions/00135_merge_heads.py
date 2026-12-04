"""merge heads

Revision ID: 17f6302413e9
Revises: 128a3e3e9968, 3f8a1c6d9e24
Create Date: 2026-12-02 14:20:14.256967

"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = '17f6302413e9'
down_revision: Union[str, None] = ('128a3e3e9968', '3f8a1c6d9e24')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
