"""The File Manager delete route checks ML models before deleting a file."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.v1.routes.file_manager import delete_file
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException


def _file_manager():
    service = AsyncMock()
    service.get_file_by_id.side_effect = lambda file_id: SimpleNamespace(id=file_id)
    return service


@pytest.mark.asyncio
async def test_a_file_a_model_uses_is_refused_and_kept():
    service = _file_manager()
    ml_models = AsyncMock()
    ml_models.ensure_file_not_used.side_effect = AppException(
        status_code=409, error_key=ErrorKey.FILE_IN_USE_BY_ML_MODEL, error_variables=["keep v1"]
    )
    with pytest.raises(AppException) as refused:
        await delete_file(uuid.uuid4(), service=service, ml_models=ml_models)

    assert refused.value.status_code == 409
    assert refused.value.error_variables == ["keep v1"]
    service.delete_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_file_no_model_uses_is_deleted_as_before():
    service = _file_manager()
    ml_models = AsyncMock()
    file_id = uuid.uuid4()
    response = await delete_file(file_id, service=service, ml_models=ml_models)

    assert response.status_code == 204
    service.delete_file.assert_awaited_once_with(file_id, delete_from_storage=True)


@pytest.mark.asyncio
async def test_a_missing_file_is_still_not_found():
    service = AsyncMock()
    service.get_file_by_id.side_effect = AppException(error_key=ErrorKey.DATASOURCE_NOT_FOUND)
    with pytest.raises(AppException) as missing:
        await delete_file(uuid.uuid4(), service=service, ml_models=AsyncMock())

    assert missing.value.status_code == 404
    service.delete_file.assert_not_awaited()
