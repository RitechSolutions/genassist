"""
3.15: the Train Model dialog's Split and scoring section sets a random seed,
and its Model and Tuning sections read the parameter form and search size
from POST /ml-models/search-plan.
"""

import pytest

from app.api.v1.routes.ml_models import SearchPlanRequest, get_search_plan
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import training_checks
from app.modules.workflow.engine.nodes.ml.train_model_node import DEFAULT_RANDOM_SEED


@pytest.mark.parametrize("value,expected", [(42, 42), ("7", 7), (0, 0), (3.0, 3), (2**32 - 1, 2**32 - 1)])
def test_random_seed_accepts_whole_numbers(value, expected):
    assert training_checks.check_random_seed(value) == expected


@pytest.mark.parametrize("value", [-1, 1.5, "abc", None, True, 2**32, float("inf")])
def test_random_seed_refuses_anything_else(value):
    with pytest.raises(AppException) as exc_info:
        training_checks.check_random_seed(value)
    assert "Random Seed must be a whole number" in exc_info.value.error_detail


def test_default_seed_is_the_one_every_run_used_before():
    assert DEFAULT_RANDOM_SEED == 42


@pytest.mark.asyncio
async def test_search_plan_gives_the_parameter_form_and_the_number_of_fits():
    result = await get_search_plan(
        SearchPlanRequest(
            modelType="random_forest",
            modelParameters={"n_estimators": 100, "max_features": "sqrt", "bootstrap": True},
            hyperparameterOptimization="random_search",
            optimizationConfig={"cvFolds": 3, "nIter": 10},
        )
    )
    assert set(result["parameters"]) >= {"n_estimators", "max_depth", "min_samples_split"}
    assert result["parameters"]["max_features"] == {"type": "categorical", "choices": ["sqrt", "log2", None]}
    # Fixed parameters are left out of the search: 10 iterations x 3 folds
    assert result["plan"] == {"candidates": 10, "cv_folds": 3, "fits": 30}
    assert result["maxFits"] > 0


@pytest.mark.asyncio
async def test_search_plan_without_a_search_or_with_a_template_has_no_plan():
    off = await get_search_plan(SearchPlanRequest(modelType="xgboost"))
    assert off["plan"] is None
    assert "learning_rate" in off["parameters"]

    templated = await get_search_plan(
        SearchPlanRequest(
            modelType="xgboost",
            hyperparameterOptimization="grid_search",
            optimizationConfig={"gridPoints": "{{params.points}}"},
        )
    )
    assert templated["plan"] is None


@pytest.mark.asyncio
async def test_search_plan_for_an_unknown_model_is_empty():
    result = await get_search_plan(SearchPlanRequest(modelType="not_a_model", hyperparameterOptimization="grid_search"))
    assert result["parameters"] == {}
    assert result["plan"] is None


@pytest.mark.asyncio
async def test_search_plan_refuses_an_enormous_grid_without_building_it():
    result = await get_search_plan(
        SearchPlanRequest(
            modelType="xgboost",
            hyperparameterOptimization="grid_search",
            optimizationConfig={"gridPoints": 1_000_000_000},
        )
    )
    assert result["plan"] is None
    assert "Values per parameter must be a whole number from 2 to 6" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("folds", [0, -3])
async def test_search_plan_refuses_impossible_folds(folds):
    result = await get_search_plan(
        SearchPlanRequest(
            modelType="xgboost", hyperparameterOptimization="random_search", optimizationConfig={"cvFolds": folds}
        )
    )
    assert result["plan"] is None
    assert "CV Folds" in result["error"]


def test_a_huge_point_count_is_capped_while_discretizing():
    from app.modules.workflow.engine.nodes.ml import hyperparameter_optimization as hpo

    values = hpo._discretize({"type": "float", "low": 0.0, "high": 1.0}, 10**9)
    assert len(values) == hpo._MAX_POINTS_PER_PARAM


@pytest.mark.asyncio
async def test_a_templated_setting_skips_only_itself():
    bad_folds = await get_search_plan(
        SearchPlanRequest(
            modelType="xgboost",
            hyperparameterOptimization="random_search",
            optimizationConfig={"scoring": "{{metric}}", "cvFolds": 0},
        )
    )
    assert bad_folds["plan"] is None
    assert "CV Folds" in bad_folds["error"]

    fine = await get_search_plan(
        SearchPlanRequest(
            modelType="xgboost",
            hyperparameterOptimization="random_search",
            optimizationConfig={"nIter": "{{iterations}}", "cvFolds": 3},
        )
    )
    assert fine["plan"] is None and "error" not in fine


@pytest.mark.asyncio
@pytest.mark.parametrize("points", [1, 7])
async def test_grid_values_out_of_range_name_the_dialog_field(points):
    result = await get_search_plan(
        SearchPlanRequest(
            modelType="xgboost", hyperparameterOptimization="grid_search", optimizationConfig={"gridPoints": points}
        )
    )
    assert result["error"].startswith("Values per parameter must be a whole number")
