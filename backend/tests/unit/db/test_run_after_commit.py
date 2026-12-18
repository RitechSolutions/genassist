"""Work queued with run_after_commit runs only once the session commits."""

import asyncio

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db.transaction_manager import run_after_commit


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


async def _settle():
    for _ in range(3):
        await asyncio.sleep(0)


def _recorder(calls):
    async def work():
        calls.append("ran")

    return work


@pytest.mark.asyncio
async def test_runs_after_commit(session):
    calls = []
    await session.execute(text("select 1"))
    run_after_commit(session, _recorder(calls))
    await _settle()
    assert calls == []  # not before the commit

    await session.commit()
    await _settle()
    assert calls == ["ran"]


@pytest.mark.asyncio
async def test_rollback_drops_it(session):
    calls = []
    await session.execute(text("select 1"))
    run_after_commit(session, _recorder(calls))
    await session.rollback()
    await session.execute(text("select 1"))
    await session.commit()
    await _settle()
    assert calls == []


@pytest.mark.asyncio
async def test_a_savepoint_waits_for_the_outer_commit(session):
    calls = []
    await session.execute(text("select 1"))
    async with session.begin_nested():
        run_after_commit(session, _recorder(calls))
    await _settle()
    assert calls == []

    await session.commit()
    await _settle()
    assert calls == ["ran"]


@pytest.mark.asyncio
async def test_a_rolled_back_savepoint_drops_only_its_own_work(session):
    calls = []
    await session.execute(text("select 1"))
    run_after_commit(session, lambda: _note(calls, "outer"))
    with pytest.raises(RuntimeError):
        async with session.begin_nested():
            run_after_commit(session, lambda: _note(calls, "savepoint"))
            raise RuntimeError("a later step failed")

    await session.commit()
    await _settle()
    assert calls == ["outer"]


@pytest.mark.asyncio
async def test_outer_rollback_drops_work_from_a_released_savepoint(session):
    calls = []
    await session.execute(text("select 1"))
    async with session.begin_nested():
        run_after_commit(session, lambda: _note(calls, "savepoint"))
    await session.rollback()
    await session.execute(text("select 1"))
    await session.commit()
    await _settle()
    assert calls == []


async def _note(calls, label):
    calls.append(label)


@pytest.mark.asyncio
async def test_a_failure_is_logged_not_raised(session, caplog):
    async def broken():
        raise RuntimeError("storage down")

    await session.execute(text("select 1"))
    run_after_commit(session, broken)
    await session.commit()
    await _settle()
    assert "storage down" in caplog.text
