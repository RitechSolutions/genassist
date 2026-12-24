"""An uploaded model file is read for its details and waits as a candidate version.

The database tests run the services against a throwaway Postgres database (the
fixtures of test_ml_model_versions_service) and skip when none is reachable.
Synthetic models only.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestClassifier
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVR

from app.auth.ml_promote import brings_new_model_file
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import MLModelInferenceNode
from app.schemas.ml_model import MLModelUpdate
from app.services import ml_models as models_module
from app.services.ml_model_artifacts import (
    ModelArtifactContract,
    RegistryContractCheck,
    _estimator_model_type,
    extract_model_artifact_contract,
    file_feature_names,
)
from tests.unit.test_ml_model_versions_service import (  # noqa: F401  (fixtures)
    _create,
    _services,
    _versions,
    database_url,
    no_file_reads,
    sessions,
)

FRAME = pd.DataFrame(np.arange(12, dtype=float).reshape(6, 2), columns=["hour", "lag_24"])
TARGET = np.arange(6) % 2


def _new_file():
    return str(uuid.uuid4())


async def _upload(service, **fields):
    notices = []
    return await service.create(_create(**fields), notices=notices, file_as_candidate=True), notices


class TestTypeReadFromTheFile:
    @pytest.mark.parametrize(
        "model, expected",
        [
            (LinearRegression(), "linear_regression"),
            (RandomForestClassifier(n_estimators=2), "random_forest"),
            (HistGradientBoostingRegressor(max_iter=2), "gradient_boosting"),
            (SVR(), "svm"),
            (Pipeline([("scale", StandardScaler()), ("model", Ridge())]), "ridge_regression"),
            (DummyRegressor(), None),
        ],
    )
    def test_from_the_estimator(self, model, expected):
        contract = extract_model_artifact_contract(model.fit(FRAME, TARGET))
        assert contract.model_type == expected
        assert contract.features == ("hour", "lag_24")

    @pytest.mark.parametrize(
        "saved, expected",
        [
            ("xgboost", "xgboost"),
            ("something_else", "linear_regression"),
            (None, "linear_regression"),
            (["xgboost"], "linear_regression"),
        ],
    )
    def test_a_type_the_training_saved_comes_first(self, saved, expected):
        metadata = {"metadata_schema_version": 2, "feature_columns": ["hour"], "target_column": "y", "model_type": saved}
        artifact = {"model": LinearRegression(), "metadata": metadata, "version": "v2.0"}
        assert extract_model_artifact_contract(artifact).model_type == expected


    def test_a_malformed_pipeline_has_no_type(self):
        broken = Pipeline([("model", LinearRegression())])
        broken.steps = [None]
        assert _estimator_model_type(broken) is None

    def test_names_lightgbm_rewrote_stay_as_the_model_has_them(self):
        contract = ModelArtifactContract(
            features=("lag_24", "hour"), target_variable=None, feature_count=2, module_root="lightgbm",
            feature_order_source="estimator",
        )
        assert file_feature_names(contract, ["hour", "lag 24"]) == ["lag 24", "hour"]
        assert file_feature_names(contract, ["other"]) == ["lag_24", "hour"]
        # An input added or dropped in the new file doesn't rename the others.
        assert file_feature_names(contract, ["lag 24"]) == ["lag 24", "hour"]
        assert file_feature_names(contract, ["hour", "lag 24", "day"]) == ["lag 24", "hour"]
        assert file_feature_names(contract, ["lag 24", "lag_24"]) == ["lag_24", "hour"]
        assert file_feature_names(contract) == ["lag_24", "hour"]


class TestReadUploadDetails:
    def _service(self, monkeypatch, contract, own=True):
        monkeypatch.setattr(models_module, "_is_own_recent_upload", lambda *_: own)
        load = AsyncMock(return_value=contract)
        monkeypatch.setattr(models_module, "load_model_artifact_contract", load)
        file = SimpleNamespace(id=uuid.uuid4(), file_extension="pkl")
        return models_module.MLModelsService(None), SimpleNamespace(get_file_by_id=AsyncMock(return_value=file)), load

    @pytest.mark.asyncio
    async def test_returns_what_the_file_says_and_names_what_it_does_not(self, monkeypatch):
        contract = ModelArtifactContract(features=("b", "a"), target_variable=None, feature_count=2, model_type="svm")
        service, files, _ = self._service(monkeypatch, contract)
        details = await service.read_upload_details(uuid.uuid4(), files)
        assert (details.features, details.target_variable, details.model_type.value) == (["b", "a"], None, "svm")
        assert details.unreadable == ["target_variable"]

    @pytest.mark.asyncio
    async def test_another_persons_or_an_old_upload_is_not_read(self, monkeypatch):
        service, files, load = self._service(monkeypatch, None, own=False)
        with pytest.raises(AppException) as refused:
            await service.read_upload_details(uuid.uuid4(), files)
        assert refused.value.status_code == 404
        load.assert_not_awaited()


class TestNewModel:
    @pytest.mark.asyncio
    async def test_its_first_file_waits_as_a_candidate(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, versions = _services(session)
            file_id = _new_file()
            model, notices = await _upload(service, pkl_file_id=file_id)
            (v1,) = await _versions(session, model.id)

            assert (v1.stage, v1.source, v1.pkl_file_id) == ("candidate", "upload", file_id)
            assert model.active_version_id is None and model.pkl_file_id is None
            assert notices[-1].startswith("v1 is a candidate")
            assert await versions.list_promotions(model.id) == []

            await versions.promote(model.id, v1.id, expect="promote")
            assert (model.active_version_id, model.pkl_file_id) == (v1.id, file_id)

    @pytest.mark.asyncio
    async def test_without_a_file_there_is_no_version(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, _ = _services(session)
            model, notices = await _upload(service, pkl_file_id=None)
            assert await _versions(session, model.id) == [] and notices == []

    @pytest.mark.asyncio
    async def test_settings_changed_before_the_promote_are_not_lost(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, versions = _services(session)
            model, _ = await _upload(service)
            same = MLModelUpdate(name="renamed", features=["a", "b"], model_type="linear_regression")
            assert await service.with_waiting_file(model, same) is None

            edit = MLModelUpdate(inference_params={"featureDefaults": {"a": 1}})
            updated = await service.update_with_candidate(model.id, await service.with_waiting_file(model, edit))
            v1, v2 = await _versions(session, model.id)
            assert v2.pkl_file_id == v1.pkl_file_id
            assert updated.inference_params == {"featureDefaults": {"a": 1}} and updated.pkl_file_id is None

            await versions.promote(model.id, v2.id)
            assert model.inference_params == {"featureDefaults": {"a": 1}}

    @pytest.mark.asyncio
    async def test_a_change_of_case_is_a_change(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, _ = _services(session)
            model, _ = await _upload(service, inference_params={"featureDefaults": {"a": "north"}})
            for edit in ({"inference_params": {"featureDefaults": {"a": "North"}}}, {"target_variable": "Y"}):
                assert await service.with_waiting_file(model, MLModelUpdate(**edit)) is not None

    @pytest.mark.asyncio
    async def test_true_instead_of_one_is_a_change(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, _ = _services(session)
            model, _ = await _upload(service, inference_params={"featureDefaults": {"a": 1}})
            for value, changed in ((True, True), (1, False), (1.0, False)):
                edit = MLModelUpdate(inference_params={"featureDefaults": {"a": value}})
                assert (await service.with_waiting_file(model, edit) is not None) is changed

    @pytest.mark.asyncio
    async def test_inference_says_there_is_no_active_version(self, monkeypatch):
        monkeypatch.setattr(
            "app.modules.workflow.engine.nodes.ml.ml_model_inference_node.local_model_file", AsyncMock(return_value=None)
        )
        with pytest.raises(AppException) as refused:
            await MLModelInferenceNode._ensure_pkl_file(
                None, SimpleNamespace(name="demand", pkl_file=None, pkl_file_id=None), None
            )
        assert "has no Active version" in refused.value.error_detail


class TestNewFileForAModel:
    @pytest.mark.asyncio
    async def test_the_active_version_keeps_serving(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            live_file, live_version = model.pkl_file_id, model.active_version_id
            edit = MLModelUpdate(name="new name", pkl_file_id=_new_file(), features=["a", "c"], target_variable="z")

            updated = await service.update_with_candidate(model.id, edit)

            assert (updated.pkl_file_id, updated.active_version_id) == (live_file, live_version)
            assert (updated.name, updated.features, updated.target_variable) == ("new name", ["a", "b"], "y")
            _, v2 = await _versions(session, model.id)
            assert (v2.stage, v2.source, v2.features, v2.target_variable) == ("candidate", "upload", ["a", "c"], "z")
            assert v2.training_metrics is None

    @pytest.mark.asyncio
    async def test_promote_keeps_the_defaults_entered_with_the_file(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(inference_params={"featureDefaults": {"a": 1}}))
            edit = MLModelUpdate(pkl_file_id=_new_file(), inference_params={"featureDefaults": {"a": 5}})
            await service.update_with_candidate(model.id, edit)
            v2 = (await _versions(session, model.id))[-1]

            await versions.promote(model.id, v2.id)

            assert model.active_version_id == v2.id
            assert model.inference_params == {"featureDefaults": {"a": 5}}

    @pytest.mark.asyncio
    async def test_promote_follows_settings_corrected_since_the_upload(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(inference_params={"featureDefaults": {"a": 1, "b": 1}}))
            # The upload sets a itself and leaves b as it was.
            edit = MLModelUpdate(pkl_file_id=_new_file(), inference_params={"featureDefaults": {"a": 5, "b": 1}})
            await service.update_with_candidate(model.id, edit)
            v2 = (await _versions(session, model.id))[-1]
            corrected = {"featureDefaults": {"a": 2, "b": 2}, "useTrainingFills": True}
            await service.update(model.id, MLModelUpdate(inference_params=corrected))

            await versions.promote(model.id, v2.id)

            assert model.pkl_file_id == v2.pkl_file_id
            assert model.inference_params == {"featureDefaults": {"a": 5, "b": 2}, "useTrainingFills": True}

    @pytest.mark.asyncio
    async def test_promote_keeps_true_entered_with_the_file_over_one(self, sessions):  # noqa: F811
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(inference_params={"featureDefaults": {"a": 1}}))
            edit = MLModelUpdate(pkl_file_id=_new_file(), inference_params={"featureDefaults": {"a": True}})
            await service.update_with_candidate(model.id, edit)
            v2 = (await _versions(session, model.id))[-1]
            await service.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 2}}))

            await versions.promote(model.id, v2.id)

            assert model.inference_params["featureDefaults"]["a"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("corrected", [True, False])
    async def test_promote_follows_a_correction_when_the_active_version_has_no_history(
        self, sessions, monkeypatch, corrected  # noqa: F811
    ):
        """The model's version went Active before the promotion history was kept."""
        async with sessions() as session:
            service, versions = _services(session)
            model = await service.create(_create(inference_params={"featureDefaults": {"a": 1, "b": 1}}))
            v1_id, listed = model.active_version_id, versions.repository.list_promotions

            async def without_v1(model_id):
                return [entry for entry in await listed(model_id) if entry.to_version_id != v1_id]

            monkeypatch.setattr(versions.repository, "list_promotions", without_v1)
            edit = MLModelUpdate(pkl_file_id=_new_file(), inference_params={"featureDefaults": {"a": 5, "b": 1}})
            await service.update_with_candidate(model.id, edit)
            v2 = (await _versions(session, model.id))[-1]
            if corrected:
                await service.update(model.id, MLModelUpdate(inference_params={"featureDefaults": {"a": 2, "b": 2}}))

            await versions.promote(model.id, v2.id)

            assert model.inference_params == {"featureDefaults": {"a": 5, "b": 2 if corrected else 1}}

    @pytest.mark.asyncio
    async def test_a_type_the_file_contradicts_is_refused_and_nothing_is_saved(self, sessions, monkeypatch):  # noqa: F811
        async with sessions() as session:
            service, _ = _services(session)
            model = await service.create(_create())
            check = RegistryContractCheck(features=("a", "b"), model_type="svm")
            monkeypatch.setattr(models_module, "validate_model_artifact_registration", AsyncMock(return_value=check))
            with pytest.raises(AppException) as refused:
                await service.update_with_candidate(model.id, MLModelUpdate(pkl_file_id=_new_file()))
            assert refused.value.error_key is ErrorKey.ML_MODEL_ARTIFACT_INVALID
            assert "Support Vector Machine model, not Linear Regression" in refused.value.error_detail
            with pytest.raises(AppException):
                await _upload(service, name="never saved")
            assert await service.get_by_name("never saved") is None
            assert len(await _versions(session, model.id)) == 1


@pytest.mark.parametrize(
    "sent, brings",
    [
        ({"pkl_file_id": "new"}, True),
        ({"pkl_file_id": "live"}, False),
        ({"pkl_file_id": None, "pkl_file": None}, False),
        ({"description": "x"}, False),
    ],
)
def test_only_a_new_file_counts_as_one(sent, brings):
    assert brings_new_model_file(sent, SimpleNamespace(pkl_file_id="live", pkl_file=None)) is brings
