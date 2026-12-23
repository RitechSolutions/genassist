"""add trigram index on conversation summary for search

Skipped with a warning when pg_trgm is not available to the migration role.

Revision ID: 6bcb8d88577f
Revises: bc71d6b34aec
Create Date: 2026-11-27 13:57:06.000000

"""

import logging
import time
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from alembic import op

revision: str = "6bcb8d88577f"
down_revision: Union[str, None] = "bc71d6b34aec"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_INDEX = "ix_conversation_analysis_summary_trgm"
_TARGET = "conversation_analysis USING gin (summary gin_trgm_ops)"
_LOCK_POLL_SECONDS = 5


def _trigram_usable() -> bool:
    query = "SELECT 1 FROM pg_opclass WHERE opcname = 'gin_trgm_ops' AND pg_opclass_is_visible(oid)"
    return bool(op.get_bind().scalar(sa.text(query)))


def _try_create_trigram_extension() -> None:
    try:
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    except DBAPIError as error:
        logger.warning("Could not create the pg_trgm extension: %s", error.orig)


def _try_take_build_lock() -> bool:
    query = "SELECT pg_try_advisory_lock(hashtext(:name))"
    return bool(op.get_bind().scalar(sa.text(query), {"name": _INDEX}))


def _release_build_lock() -> None:
    op.get_bind().scalar(sa.text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": _INDEX})


def _wait_for_build_lock() -> bool:
    """Return True holding the lock, or False once another run has built a valid index."""
    # Polled, not blocking: a waiting statement would hold a snapshot the other build has to wait for.
    while not _try_take_build_lock():
        if _index_is_valid():
            return False
        logger.warning("%s is being built by another migration run; waiting for it to end", _INDEX)
        time.sleep(_LOCK_POLL_SECONDS)
    return True


def _index_is_valid() -> bool:
    query = "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"
    return bool(op.get_bind().scalar(sa.text(query), {"name": _INDEX}))


def _drop_invalid_leftover() -> None:
    left_invalid = op.get_bind().scalar(
        sa.text("SELECT NOT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
        {"name": _INDEX},
    )
    if left_invalid:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")


def _build_index() -> None:
    _drop_invalid_leftover()
    op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX} ON {_TARGET}")
    if not _index_is_valid():
        raise RuntimeError(f"{_INDEX} is not valid after the build")


def upgrade() -> None:
    with op.get_context().autocommit_block():
        if not _trigram_usable():
            _try_create_trigram_extension()

        if not _trigram_usable():
            logger.warning("pg_trgm is not available; skipping %s", _INDEX)
            return

        if not _wait_for_build_lock():
            return
        try:
            if not _index_is_valid():
                _build_index()
        finally:
            _release_build_lock()


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
