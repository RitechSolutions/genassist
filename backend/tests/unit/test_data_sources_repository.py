"""A data source can be saved by a background job, where no user is signed in."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.repositories.datasources import DataSourcesRepository


@pytest.mark.asyncio
async def test_a_data_source_is_saved_outside_a_web_request():
    stored = SimpleNamespace(name="Team files", updated_by=None)
    repository = DataSourcesRepository(db=AsyncMock())
    repository.get_by_id = AsyncMock(return_value=stored)

    saved = await repository.update(uuid.uuid4(), {"name": "Shared files"})

    assert saved.name == "Shared files"
    assert saved.updated_by is None
    repository.db.flush.assert_awaited_once()
