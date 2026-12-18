"""
Service-layer transaction management.

Repositories now `flush()` instead of `commit()`, so the transaction boundary is
owned above them:

* HTTP requests  -> `TransactionMiddleware` commits on success / rolls back on error.
* Background/Celery/seeding -> the request-scope helpers commit/roll back around the
  task body (see `app/core/utils/db_connection_utils.py`).

`TransactionManager` is the injectable, request-scoped handle to that boundary. The
middleware / task boundary call :meth:`commit` and :meth:`rollback`; services that need
an *explicit* unit of work (e.g. a multi-write operation that must persist immediately,
or that wants its own partial-rollback scope) use the :meth:`transaction` context
manager. When a transaction is already open on the session, :meth:`transaction` uses a
SAVEPOINT (``begin_nested``) so it composes with the outer request boundary instead of
committing the whole request early.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable

from injector import inject
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_AFTER_COMMIT = "run_after_commit"
_running_after_commit: set = set()


def run_after_commit(session: Any, func: Callable[[], Awaitable[Any]]) -> None:
    """Run `func` once `session` commits, for work that can't be undone (removing a
    stored file). Rolling back the transaction or savepoint it was queued in drops it."""
    sync = getattr(session, "sync_session", session)
    transaction = sync.get_nested_transaction() or sync.get_transaction()
    sync.info.setdefault(_AFTER_COMMIT, []).append((transaction, func))


async def _run_logged(func: Callable[[], Awaitable[Any]]) -> None:
    try:
        await func()
    except Exception as e:
        logger.error("Work queued until commit failed: %s", e)


def _within(transaction: Any, rolled_back: Any) -> bool:
    while transaction is not None:
        if transaction is rolled_back:
            return True
        transaction = transaction.parent
    return False


@event.listens_for(Session, "after_commit")
def _run_committed(session: Session) -> None:
    if session.in_nested_transaction():
        return
    queued = session.info.pop(_AFTER_COMMIT, ())
    if not queued:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        for _transaction, func in queued:
            asyncio.run(_run_logged(func))
        return
    for _transaction, func in queued:
        task = loop.create_task(_run_logged(func))
        _running_after_commit.add(task)
        task.add_done_callback(_running_after_commit.discard)


@event.listens_for(Session, "after_soft_rollback")
def _drop_rolled_back(session: Session, previous_transaction: Any) -> None:
    """Fires for every rollback, a savepoint's included: drop what was queued in the
    rolled-back transaction or in savepoints inside it."""
    queued = session.info.get(_AFTER_COMMIT)
    if not queued:
        return
    kept = [
        (t, f)
        for t, f in queued
        if not (_within(t, previous_transaction) or (t is None and not previous_transaction.nested))
    ]
    if kept:
        session.info[_AFTER_COMMIT] = kept
    else:
        session.info.pop(_AFTER_COMMIT, None)


@inject
class TransactionManager:
    """Owns the commit/rollback boundary for the shared request-scoped session."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def commit(self) -> None:
        """Commit the current transaction if one is in progress."""
        if self.db.in_transaction():
            await self.db.commit()

    async def rollback(self) -> None:
        """Roll back the current transaction if one is in progress."""
        if self.db.in_transaction():
            await self.db.rollback()

    @asynccontextmanager
    async def transaction(self):
        """
        Explicit unit of work.

        * If no transaction is active, open one and commit it on success.
        * If a transaction is already active (the common case inside an HTTP request),
          open a SAVEPOINT so this block can roll back on its own without discarding
          the surrounding request's pending writes; the outer boundary still owns the
          final commit.

        On any exception the (nested) transaction is rolled back and the error re-raised.
        """
        if self.db.in_transaction():
            # Nested unit of work -> SAVEPOINT. begin_nested() manages
            # release/rollback of the savepoint on block exit.
            async with self.db.begin_nested():
                yield
        else:
            # Top-level unit of work (e.g. a background task that opts in explicitly).
            async with self.db.begin():
                yield
