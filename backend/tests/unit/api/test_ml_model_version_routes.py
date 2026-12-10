"""GET /ml-models/{id}/versions and /ml-models/{id}/versions/{version_id}.

Calls the route functions with the real services on a throwaway Postgres
database (see test_ml_model_versions_service). Synthetic models only.
"""

import uuid

import pytest

from app.api.v1.routes.ml_models import get_ml_model, get_ml_model_version, list_ml_model_versions
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.schemas.ml_model import MLModelRead, MLModelUpdate
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    SHA,
    _create,
    _services,
    database_url,
    no_file_reads,
    sessions,
)


async def _model_with_two_versions(session):
    service, versions = _services(session)
    model = await service.create(_create(), training_metrics={"r2": 0.8})
    model = await service.update(model.id, MLModelUpdate(inference_params={"feature_defaults": {"a": 1}}))
    await session.commit()
    return service, versions, model


@pytest.mark.asyncio
async def test_lists_versions_newest_first_with_the_active_one_marked(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert [(v.version_number, v.stage) for v in listed] == [(2, "active"), (1, "retired")]
    newest, oldest = listed
    assert newest.id == model.active_version_id
    assert (newest.source, newest.score_status, newest.training_metrics) == ("edit", "scored", {"r2": 0.8})
    assert newest.inference_params == {"feature_defaults": {"a": 1}}
    assert oldest.inference_params is None
    assert (oldest.file_sha256, oldest.model_type.value) == (SHA, "linear_regression")


@pytest.mark.asyncio
async def test_reads_one_version(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        oldest = (await list_ml_model_versions(model.id, service=service, versions=versions))[-1]
        read = await get_ml_model_version(model.id, oldest.id, service=service, versions=versions)

    assert read == oldest


@pytest.mark.asyncio
async def test_a_candidate_that_is_not_active_reads_as_candidate(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        v2, v1 = await list_ml_model_versions(model.id, service=service, versions=versions)
        await versions.activate(model.id, v1.id)
        # A version made Active and then replaced again is kept as a candidate, not retired.
        (await versions.repository.get_for_model(model.id, v2.id)).stage = "candidate"
        await session.commit()
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert [(v.version_number, v.stage) for v in listed] == [(2, "candidate"), (1, "active")]


@pytest.mark.asyncio
async def test_the_model_read_names_its_active_version(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        read = MLModelRead.model_validate(await get_ml_model(model.id, service=service))
        listed = await list_ml_model_versions(model.id, service=service, versions=versions)

    assert read.active_version_id == listed[0].id


@pytest.mark.asyncio
async def test_a_version_of_another_model_is_not_found(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        other = await service.create(_create())
        (other_version,) = await list_ml_model_versions(other.id, service=service, versions=versions)
        with pytest.raises(AppException) as error:
            await get_ml_model_version(model.id, other_version.id, service=service, versions=versions)
    assert error.value.error_key is ErrorKey.ML_MODEL_VERSION_NOT_FOUND
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_a_deleted_or_unknown_model_has_no_versions_to_read(sessions):
    async with sessions() as session:
        service, versions, model = await _model_with_two_versions(session)
        await service.repository.delete(model.id)
        await session.commit()
        for model_id in (model.id, uuid.uuid4()):
            with pytest.raises(AppException) as error:
                await list_ml_model_versions(model_id, service=service, versions=versions)
            assert error.value.error_key is ErrorKey.ML_MODEL_NOT_FOUND
            assert error.value.status_code == 404
        with pytest.raises(AppException) as error:
            await get_ml_model_version(model.id, uuid.uuid4(), service=service, versions=versions)
        assert (error.value.error_key, error.value.status_code) == (ErrorKey.ML_MODEL_NOT_FOUND, 404)
