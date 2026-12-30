"""
Train Model node implementation using the BaseNode class.

This node trains ML models on CSV data and saves them as .pkl files.
"""

import asyncio
import logging
import os
import pickle
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence
from uuid import UUID

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from sklearn.ensemble import (
    ExtraTreesClassifier,
    ExtraTreesRegressor,
    GradientBoostingClassifier,
    GradientBoostingRegressor,
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.linear_model import ElasticNet, Lasso, LinearRegression, LogisticRegression, Ridge
from sklearn.model_selection import train_test_split
from sklearn.neighbors import KNeighborsClassifier, KNeighborsRegressor
from sklearn.neural_network import MLPClassifier, MLPRegressor
from sklearn.pipeline import Pipeline
from sklearn.svm import SVC, SVR
from sklearn.tree import DecisionTreeClassifier, DecisionTreeRegressor
from sklearn.preprocessing import (
    MaxAbsScaler,
    MinMaxScaler,
    OneHotEncoder,
    PolynomialFeatures,
    PowerTransformer,
    QuantileTransformer,
    RobustScaler,
    StandardScaler,
)

from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.project_path import DATA_VOLUME
from app.core.utils import task_deadline
from app.core.utils.uuid_utils import coerce_uuid
from app.modules.workflow.engine.base_node import BaseNode
from app.modules.workflow.engine.nodes.ml import baselines
from app.modules.workflow.engine.nodes.ml import cross_validation
from app.modules.workflow.engine.nodes.ml import hyperparameter_optimization as hpo_module
from app.modules.workflow.engine.nodes.ml import ml_utils
from app.modules.workflow.engine.nodes.ml import recipe as recipe_module
from app.modules.workflow.engine.nodes.ml import model_registry
from app.modules.workflow.engine.nodes.ml import data_checks
from app.modules.workflow.engine.nodes.ml import quality_gate as gate
from app.modules.workflow.engine.nodes.ml import training_checks
from app.modules.workflow.engine.nodes.ml import training_data_storage
from app.modules.workflow.engine.nodes.ml import training_progress
from app.modules.workflow.engine.nodes.ml import training_rows
from app.modules.workflow.engine.workflow_state import SAVED_WORKFLOW_ID_KEY

logger = logging.getLogger(__name__)

# The seed every random train/validation split used before it could be set.
DEFAULT_RANDOM_SEED = 42
# A hidden feature column holding each row's position in the data, from just
# before the split until the last step that can leave rows out (see where it
# is popped), so the baseline is scored on exactly the model's rows.
_ROW_ID_COLUMN = "__genassist_row_id__"

_MAX_FILE_LABEL = 80


def model_file_name(label: str, model_type: str, node_name: str = "") -> str:
    """A model file's name (GEN-88): <model>_<node>_<type>.pkl, e.g.
    Churn_model_Train_Model_xgboost.pkl, so a downloaded model says which one
    it is. The node's name is left out when it is the model's name. The name
    doesn't change between trainings, so retraining in the same thread
    overwrites the node's file, as before; two Train Model nodes for the same
    model in one run keep a file each."""
    def safe(text: str) -> str:
        cleaned = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in str(text or ""))
        return cleaned.strip("_")[:_MAX_FILE_LABEL]

    model, node = safe(label) or "model", safe(node_name)
    parts = [model, node if node and node != model else "", safe(model_type)]
    return "_".join(p for p in parts if p) + ".pkl"

# Single-node tests used to run under a throwaway "test-trainModelNode-<time>" id,
# so models they registered carry a marker no node can match again (68072).
LEGACY_NODE_TEST_MARKER = re.compile(r"\[train-model-node:test-trainModelNode-\d+\]")
# The workflow id a single-node test of a Train Model node runs under.
NODE_TEST_WORKFLOW_ID = re.compile(r"test-trainModelNode-\d+")


# Above this many validation rows, a batch the live version rejects is not
# retried row by row (one Inference call per row).
MAX_ROW_BY_ROW_SCORING = 5000


async def _ml_redesign_on() -> bool:
    """Whether the ML redesign switch is on. Unreadable counts as off, the default."""
    from app.dependencies.injector import injector
    from app.services.feature_flag import ML_REDESIGN_FLAG, FeatureFlagService

    try:
        return await injector.get(FeatureFlagService).is_enabled(ML_REDESIGN_FLAG)
    except Exception:
        logger.warning("Could not read the %s switch; treating it as off", ML_REDESIGN_FLAG, exc_info=True)
        return False


def _owner_key(trained_by: tuple) -> tuple:
    workflow_id, node_id = trained_by
    return (str(workflow_id) if workflow_id is not None else None, node_id)


def _owner(model: Any) -> tuple:
    """The workflow and node a registered model records as its trainer."""
    return _owner_key((getattr(model, "trained_by_workflow_id", None), getattr(model, "trained_by_node_id", None)))


def adopts_legacy_test_model(model: Any, workflow_id: Optional[str], target_column: str) -> bool:
    """Whether this run may take over a model registered by an old single-node test.

    Nothing records which node such a test ran for, so the takeover is limited
    to the likeliest owner: a single-node test again (only those created such
    models), training the same target. A whole-workflow or pipeline run, or a
    node training another target under the same model name, gets the usual
    "name already exists" error instead of overwriting it.
    """
    if model is None or not LEGACY_NODE_TEST_MARKER.search(model.description or ""):
        return False
    if not (workflow_id and NODE_TEST_WORKFLOW_ID.fullmatch(workflow_id)):
        return False
    return getattr(model, "target_variable", None) == target_column


class ModelTypeMismatchError(AppException):
    """A pipeline run's Train Model type differs from its model's registered type."""

    def __init__(self, detail: str):
        super().__init__(error_key=ErrorKey.INTERNAL_ERROR, error_detail=detail)


class ModelNameTakenError(AppException):
    def __init__(self, detail: str):
        super().__init__(error_key=ErrorKey.ML_MODEL_NAME_EXISTS, error_detail=detail)

# Feature engineering strategies no longer offered for new features: they
# duplicate scalingMethod (rescaling numeric columns, fit on the training
# split) and so scaled the same values twice. Still accepted and run for
# workflows saved with them, and replayed at inference for models trained
# with them.
_RETIRED_FE_STRATEGIES = ("normalize", "standardize")


def _rows_dropped_warning(verb: str, split_counts: Dict[str, int], detail: str) -> str:
    """
    User-facing warning for rows a training step left out, e.g.
    "Removed 5 training rows with outliers in 'x' (iqr)". split_counts maps a
    split name ("training", "validation") to its row count; zero counts are
    left out of the sentence.
    """
    parts = [f"{count} {split}" for split, count in split_counts.items() if count]
    rows = "row" if sum(split_counts.values()) == 1 else "rows"
    return f"{verb} {' and '.join(parts)} {rows} {detail}"


def _join_reason_counts(reason_counts: Dict[str, int]) -> str:
    """{"zero": 12, "missing": 7} -> "zero (12) or missing (7)"; zero counts left out."""
    parts = [f"{reason} ({count})" for reason, count in reason_counts.items() if count]
    if len(parts) < 2:
        return "".join(parts)
    return f"{', '.join(parts[:-1])} or {parts[-1]}"


_NAMED_ROWS_LIMIT = 10


def _name_rows_by_reason(rows_by_reason: Dict[str, List[int]], reason_counts: Dict[str, int]) -> str:
    """
    ({"zero": [5, 2], "missing": [9]}, {"zero": 2, "missing": 12}) ->
    "zero 2, 5; missing 9 …and 11 more". At most _NAMED_ROWS_LIMIT rows are
    named per reason, smallest first; reason_counts holds each reason's
    full count, so the rest are summed up as "…and N more". Reasons with
    no rows are left out.
    """
    parts = []
    for reason, rows in rows_by_reason.items():
        if not rows:
            continue
        named_rows = sorted(rows)[:_NAMED_ROWS_LIMIT]
        named = ", ".join(str(row) for row in named_rows)
        rest = reason_counts[reason] - len(named_rows)
        if rest > 0:
            named += f" …and {rest} more"
        parts.append(f"{reason} {named}")
    return "; ".join(parts)


# Try to import xgboost (optional dependency)
try:
    import xgboost as xgb
    XGBOOST_AVAILABLE = True
except ImportError:
    XGBOOST_AVAILABLE = False
    logger.warning("XGBoost is not installed. XGBoost models will not be available.")

# Try to import lightgbm (optional dependency)
try:
    import lightgbm as lgb
    LIGHTGBM_AVAILABLE = True
except ImportError:
    LIGHTGBM_AVAILABLE = False
    logger.warning("LightGBM is not installed. LightGBM models will not be available.")

# Try to import catboost (optional dependency)
try:
    from catboost import CatBoostClassifier, CatBoostRegressor
    CATBOOST_AVAILABLE = True
except ImportError:
    CATBOOST_AVAILABLE = False
    logger.warning("CatBoost is not installed. CatBoost models will not be available.")

# Model types that require an optional dependency, and the flag guarding each
_OPTIONAL_MODEL_DEPENDENCIES = {
    "xgboost": ("XGBoost", lambda: XGBOOST_AVAILABLE),
    "lightgbm": ("LightGBM", lambda: LIGHTGBM_AVAILABLE),
    "catboost": ("CatBoost", lambda: CATBOOST_AVAILABLE),
}
# Scale-invariant: splits on raw feature values, unaffected by monotonic scaling.
# Covers all 15 registry model types (see ModelType in app/schemas/ml_model.py),
# not just the 5 trainable today, so this needs no changes when this node grows
# to support the rest.
TREE_BASED_MODEL_TYPES = frozenset({
    "decision_tree", "random_forest", "extra_trees", "gradient_boosting",
    "xgboost", "lightgbm", "catboost",
})


class TrainModelNode(BaseNode):
    """
    Train Model node that trains ML models on CSV data.

    Supports:
    - XGBoost, LightGBM, CatBoost (gradient boosting; classification and regression)
    - Random Forest, Extra Trees, Gradient Boosting, Decision Tree (classification and regression)
    - Linear Regression, Ridge Regression, Lasso Regression, Elastic Net (regression)
    - Logistic Regression (classification)
    - Support Vector Machine, K-Nearest Neighbors (classification and regression)
    - Neural Network (MLPClassifier/MLPRegressor)
    """

    async def process(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Process a train model node.

        Args:
            config: The resolved configuration for the node containing:
                - name: Model name (required)
                - modelType: Type of model - "xgboost", "lightgbm", "catboost", "random_forest",
                            "extra_trees", "gradient_boosting", "decision_tree", "linear_regression",
                            "ridge_regression", "lasso_regression", "elastic_net", "logistic_regression",
                            "svm", "knn", or "neural_network" (required).
                - fileUrl: Path to CSV file with training data (required)
                - targetColumn: Name of the target column (required)
                - featureColumns: List of feature column names (required)
                - modelParameters: Dictionary of model-specific parameters (optional)
                - validationSplit: Fraction for validation split (default: 0.2)
                - randomSeed: Seed for the random train/validation split (default: 42,
                            the value every run used before it could be set)
                - splitMethod: "random" or "time_based" (the default when dateColumn is
                            set, else "random") — for time-based split,
                            the earliest (1 - validationSplit) fraction of rows (sorted by
                            dateColumn) is used for training and the latest fraction for
                            validation, with no shuffling.
                - dateColumn: Name of the date/timestamp column to sort by (required when
                            splitMethod is "time_based")
                - splitGapDays: Optional gap for a time-based split, in days (fractions
                            for hours): training rows dated within it before the first
                            validation row are left out.
                - groupColumn: Optional, for a time-based split of data with several
                            series (one row per location per hour, say): the column
                            naming each row's series, so the "same time last week"
                            baseline compares each row with its own series (GEN-165).
                - hyperparameterOptimization: "none" (default), "random_search", "grid_search",
                            or "bayesian_optimization" — searches a curated per-model-type space
                            (see hyperparameter_spaces.py) instead of a single fixed-params fit.
                            Any key already set in modelParameters is treated as fixed and
                            excluded from the search.
                - optimizationConfig: Optional dict of search overrides — scoring, cvFolds,
                            nIter (random search), nTrials (bayesian), timeoutSeconds (bayesian),
                            gridPoints (grid search resolution per param).
                - scalingMethod: Feature scaling for numeric feature columns - "none",
                            "standard", "minmax", "maxabs", "robust", or "auto" (default:
                            "auto"). "auto" picks "none" for tree-based model types and
                            otherwise "robust" or "standard" depending on outliers in the
                            training data.
                - taskType: "auto" (default), "classification", or "regression". "auto"
                            infers the task from the target column's dtype/cardinality.
                            An explicit value overrides that inference for model types
                            that support both (e.g. xgboost, random_forest,
                            neural_network); it's rejected if it conflicts with a model
                            type that only supports one task (linear_regression,
                            logistic_regression).
                - outlierHandling: Optional list of per-column outlier handling specs,
                            each a dict with: columnName (required), strategy
                            ("no_action" (default), "remove_outliers", or
                            "cap_outliers"), method ("iqr" (default) or "zscore"),
                            iqrMultiplier (default 1.5), zScoreThreshold (default 3).
                            Bounds are computed from the training split only (never
                            the validation split). "cap_outliers" clips both
                            splits to them; "remove_outliers" drops outlier rows
                            from the training split only, so validation metrics
                            are still computed on every validation row.
                - categoricalEncoding: Optional list of per-column categorical encoding
                            specs, each a dict with: columnName (required), strategy
                            ("no_action" (default), "one_hot", "label", or "ordinal"),
                            dropFirst (default False, only used by "one_hot"),
                            ordinalMapping (required by "ordinal": a dict mapping raw
                            values to numeric codes). Columns left at "no_action" fall
                            through to the default one-hot pass below. Fitted mappings
                            (categories, codes) come from the training split only and
                            are then applied to validation, never the other way around.
                - missingValueHandling: Optional list of per-column missing-value specs,
                            each a dict with: columnName (required), strategy
                            ("no_action" (default), "drop_column", "drop_rows",
                            "impute_constant", "impute_mean", "impute_median", or
                            "impute_mode"), imputeValue (used by "impute_constant").
                            Columns left at "no_action" fall through to the default
                            median/mode fill below. Impute fill values are computed
                            from the training split only and then applied to
                            validation, never the other way around.
                - featureEngineering: Optional list of derived-feature specs, each a
                            dict with: newColumnName (required), strategy
                            ("custom_expression", "bin_numeric", "polynomial",
                            "datetime_features", "log_transform",
                            "quantile_transform", "power_transform",
                            "math_transform", or "pca"), plus strategy-specific
                            fields (expression / binColumn+numBins+binStrategy
                            ("uniform" equal-width, default, or "quantile"
                            equal-frequency) /
                            polynomialColumns+polynomialDegree /
                            datetimeColumn+datetimeParts (year, month, day,
                            day_of_week, quarter, hour, is_weekend; hour only
                            when the values have a time of day) / sourceColumns,
                            with quantileOutputDistribution+nQuantiles,
                            powerMethod, mathFunction (sin, cos, sqrt, abs,
                            square, cbrt), pcaComponents+pcaStandardize, and
                            replaceSourceColumns). Bin edges, polynomial
                            features, quantiles, power-transform lambdas and PCA
                            components are fit on the training split only and
                            then applied to validation, never the other way
                            around. Missing values are always filled before
                            feature engineering runs. "normalize" and
                            "standardize" (with sourceColumns) are retired -
                            scalingMethod already rescales numeric features - but
                            still run for workflows saved with them, with a
                            warning in the result.
                - targetTransform: Optional dict for training on a ratio of the
                            target instead of its raw value - {"type": "ratio",
                            "baselineColumn": <column name>}. The model is fit on
                            targetColumn / baselineColumn instead of targetColumn
                            directly; predictions are multiplied back by
                            baselineColumn before computing validation metrics, so
                            reported RMSE/MAE/R2 stay in the target's real units.
                            baselineColumn is read from the source data like
                            targetColumn - it does not need to be one of
                            featureColumns. Only supported for regression tasks.
                            Rows where baselineColumn is zero, missing, not a
                            number or infinite are dropped from both splits (an
                            undefined ratio can't be used as a training target),
                            with a warning in the result that names them by
                            row number (up to 10 per reason); if that leaves no
                            training rows the run fails.

        Returns:
            Dictionary with training results and model file path
        """
        try:
            # Extract configuration
            name = config.get("name", "")
            model_type = config.get("modelType", "").lower()
            file_url = config.get("fileUrl")
            target_column = config.get("targetColumn", "")
            feature_columns = config.get("featureColumns", [])
            model_parameters = config.get("modelParameters", {})
            # As the user gave them; tuning adds its best values to
            # model_parameters later (the recipe shows both).
            parameters_given = dict(model_parameters) if isinstance(model_parameters, dict) else {}
            validation_split = config.get("validationSplit", 0.2)
            random_seed = config.get("randomSeed")
            if random_seed in (None, ""):
                random_seed = DEFAULT_RANDOM_SEED
            date_column = config.get("dateColumn")
            # Data with a date column is split by time unless told otherwise
            # (GEN-81, 2.21): a random split lets a model learn from rows
            # after the ones it is scored on, so it scores better than it will
            # do in real use. Saved workflows always store their split method.
            split_method = config.get("splitMethod") or ("time_based" if date_column else "random")
            split_gap_days = config.get("splitGapDays")
            group_column = config.get("groupColumn") or None
            hyperparameter_optimization = config.get("hyperparameterOptimization") or "none"
            optimization_config = config.get("optimizationConfig") or {}
            scaling_method = config.get("scalingMethod", "auto").lower()
            task_type = config.get("taskType", "auto").lower()
            outlier_handling = config.get("outlierHandling", []) or []
            categorical_encoding = config.get("categoricalEncoding", []) or []
            missing_value_handling = config.get("missingValueHandling", []) or []
            feature_engineering = config.get("featureEngineering", []) or []
            target_transform = config.get("targetTransform")

            # Validate required parameters
            if not name:
                raise AppException(
                    error_key=ErrorKey.MISSING_PARAMETER,
                    error_detail="name is required for train model node",
                )
            if not model_type:
                raise AppException(
                    error_key=ErrorKey.MISSING_PARAMETER,
                    error_detail="modelType is required for train model node",
                )
            if not file_url:
                raise AppException(
                    error_key=ErrorKey.MISSING_PARAMETER,
                    error_detail="fileUrl is required for train model node",
                )
            if not target_column:
                raise AppException(
                    error_key=ErrorKey.MISSING_PARAMETER,
                    error_detail="targetColumn is required for train model node",
                )
            if not feature_columns or len(feature_columns) == 0:
                raise AppException(
                    error_key=ErrorKey.MISSING_PARAMETER,
                    error_detail="featureColumns is required and must not be empty for train model node",
                )
            if split_method not in ("random", "time_based"):
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=f"Invalid splitMethod: {split_method}. Must be 'random' or 'time_based'",
                )
            if split_method == "time_based" and not date_column:
                raise AppException(
                    error_key=ErrorKey.MISSING_PARAMETER,
                    error_detail="dateColumn is required when splitMethod is 'time_based'",
                )
            if hyperparameter_optimization not in hpo_module.VALID_METHODS:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=(
                        f"Invalid hyperparameterOptimization: {hyperparameter_optimization}. "
                        f"Must be one of: {', '.join(hpo_module.VALID_METHODS)}"
                    ),
                )
            validation_split = training_checks.check_validation_split(validation_split)
            random_seed = training_checks.check_random_seed(random_seed)
            split_gap_days = training_checks.check_split_gap(split_gap_days)
            training_checks.check_columns(target_column, feature_columns)
            optimization_config = training_checks.check_optimization_config(
                hyperparameter_optimization, optimization_config
            )

            # Validate model type
            valid_model_types = list(model_registry.VALID_MODEL_TYPES)
            if model_type not in valid_model_types:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=f"Invalid modelType: {model_type}. Must be one of: {', '.join(valid_model_types)}",
                )

            # A pipeline run trains for one registered model; its type was
            # chosen when it was registered and a run must not change it. Fail
            # here, before training, rather than after the work is done.
            target_model_id = (self.state.initial_values or {}).get("model_id")
            type_mismatch = await self._target_model_type_mismatch(target_model_id, model_type)
            if type_mismatch:
                raise ModelTypeMismatchError(type_mismatch)
            if not target_model_id:
                name_refusal = await self._name_refusal(name, target_column)
                if name_refusal:
                    raise ModelNameTakenError(name_refusal)

            valid_scaling_methods = ["none", "standard", "minmax", "maxabs", "robust", "auto"]
            if scaling_method not in valid_scaling_methods:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=f"Invalid scalingMethod: {scaling_method}. Must be one of: {', '.join(valid_scaling_methods)}",
                )

            valid_task_types = ["auto", "classification", "regression"]
            if task_type not in valid_task_types:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=f"Invalid taskType: {task_type}. Must be one of: {', '.join(valid_task_types)}",
                )
            # Models that train only one task reject the other one here, so a
            # Ridge/Lasso/Elastic Net set to Classification can't quietly train
            # as regression (and fail later with a misleading "text values" error).
            if model_type in ml_utils._REGRESSION_ONLY_MODEL_TYPES and task_type == "classification":
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=f"taskType 'classification' is incompatible with modelType '{model_type}', which only supports regression",
                )
            if model_type in ml_utils._CLASSIFICATION_ONLY_MODEL_TYPES and task_type == "regression":
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=f"taskType 'regression' is incompatible with modelType '{model_type}', which only supports classification",
                )

            valid_outlier_strategies = ["no_action", "remove_outliers", "cap_outliers"]
            valid_outlier_methods = ["iqr", "zscore"]
            for item in outlier_handling:
                if not isinstance(item, dict) or not item.get("columnName"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="Each outlierHandling entry must be a dict with a 'columnName'",
                    )
                strategy = item.get("strategy", "no_action")
                if strategy not in valid_outlier_strategies:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Invalid outlierHandling strategy: {strategy}. Must be one of: {', '.join(valid_outlier_strategies)}",
                    )
                method = item.get("method", "iqr")
                if method not in valid_outlier_methods:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Invalid outlierHandling method: {method}. Must be one of: {', '.join(valid_outlier_methods)}",
                    )

            valid_encoding_strategies = ["no_action", "one_hot", "label", "ordinal"]
            for item in categorical_encoding:
                if not isinstance(item, dict) or not item.get("columnName"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="Each categoricalEncoding entry must be a dict with a 'columnName'",
                    )
                strategy = item.get("strategy", "no_action")
                if strategy not in valid_encoding_strategies:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Invalid categoricalEncoding strategy: {strategy}. Must be one of: {', '.join(valid_encoding_strategies)}",
                    )
                if strategy == "ordinal":
                    mapping = item.get("ordinalMapping")
                    if not mapping or not isinstance(mapping, dict):
                        raise AppException(
                            error_key=ErrorKey.INTERNAL_ERROR,
                            error_detail=(
                                f"Ordinal encoding for column '{item.get('columnName')}' has no value order. "
                                "Open the Train Model node, and under Categorical Encoding set the order "
                                "of the column's values (e.g. Low < Medium < High)."
                            ),
                        )
                    bad_positions = [
                        k for k, v in mapping.items()
                        if isinstance(v, bool) or not isinstance(v, (int, float))
                    ]
                    if bad_positions:
                        raise AppException(
                            error_key=ErrorKey.INTERNAL_ERROR,
                            error_detail=(
                                f"Ordinal encoding for column '{item.get('columnName')}': every value needs a "
                                f"numeric position, but {bad_positions[:10]} do not."
                            ),
                        )

            valid_missing_value_strategies = [
                "no_action", "drop_column", "drop_rows",
                "impute_constant", "impute_mean", "impute_median", "impute_mode",
            ]
            for item in missing_value_handling:
                if not isinstance(item, dict) or not item.get("columnName"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="Each missingValueHandling entry must be a dict with a 'columnName'",
                    )
                strategy = item.get("strategy", "no_action")
                if strategy not in valid_missing_value_strategies:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Invalid missingValueHandling strategy: {strategy}. Must be one of: {', '.join(valid_missing_value_strategies)}",
                    )

            valid_fe_strategies = [
                "custom_expression", "bin_numeric", "polynomial", "datetime_features",
                *ml_utils.COLUMN_TRANSFORM_STRATEGY_LABELS,
                *_RETIRED_FE_STRATEGIES,
            ]
            for item in feature_engineering:
                if not isinstance(item, dict) or not item.get("newColumnName"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="Each featureEngineering entry must be a dict with a 'newColumnName'",
                    )
                strategy = item.get("strategy")
                if strategy not in valid_fe_strategies:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Invalid featureEngineering strategy: {strategy}. Must be one of: {', '.join(valid_fe_strategies)}",
                    )
                if strategy == "custom_expression" and not item.get("expression"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"featureEngineering entry '{item.get('newColumnName')}' has strategy 'custom_expression' but no expression",
                    )
                if strategy == "bin_numeric" and (not item.get("binColumn") or not item.get("numBins")):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"featureEngineering entry '{item.get('newColumnName')}' has strategy 'bin_numeric' but is missing binColumn or numBins",
                    )
                if strategy == "bin_numeric" and item.get("binStrategy", "uniform") not in ("uniform", "quantile"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"featureEngineering entry '{item.get('newColumnName')}' has invalid binStrategy: {item.get('binStrategy')}. Must be one of: uniform, quantile",
                    )
                if strategy in ("normalize", "standardize") and not item.get("sourceColumns"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"featureEngineering entry '{item.get('newColumnName')}' has strategy '{strategy}' but no sourceColumns",
                    )
                if strategy in ml_utils.COLUMN_TRANSFORM_STRATEGY_LABELS:
                    self._validate_column_transform_config(item)
                if strategy == "datetime_features":
                    self._validate_datetime_features_config(item)
                if strategy == "polynomial" and (not item.get("polynomialColumns") or not item.get("polynomialDegree")):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"featureEngineering entry '{item.get('newColumnName')}' has strategy 'polynomial' but is missing polynomialColumns or polynomialDegree",
                    )

            if target_transform is not None:
                if not isinstance(target_transform, dict):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="targetTransform must be a dict",
                    )
                if target_transform.get("type") != "ratio":
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="Invalid targetTransform type. Must be 'ratio'",
                    )
                if not target_transform.get("baselineColumn"):
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail="targetTransform requires a baselineColumn",
                    )

            # Refuse an oversized search before loading any data. The API
            # checks this too before queueing a job; this covers every other
            # caller (pipelines, the execute API).
            search_plan = hpo_module.check_search_size(
                model_type, model_parameters, hyperparameter_optimization, optimization_config
            )

            # Check if an optional ML library dependency is installed when needed
            if model_type in _OPTIONAL_MODEL_DEPENDENCIES:
                package_name, is_available = _OPTIONAL_MODEL_DEPENDENCIES[model_type]
                if not is_available():
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"{package_name} is not installed. Please install it with: pip install {model_type}",
                    )

            logger.info(f"Training {model_type} model: {name}")

            # Load data from CSV file
            training_progress.report("loading_data", "Loading training data", 5)
            df = await training_data_storage.load_training_csv(file_url, self.state.thread_id)
            # A pipeline run's data is compared with the last completed run's
            # before anything is trained on it.
            earlier_run = data_checks.earlier_run()
            if earlier_run is not None and self._pipeline_run_id() is not None:
                data_check_result = await asyncio.to_thread(
                    data_checks.run, df,
                    self._columns_used(target_column, feature_columns, config),
                    data_checks.date_column_for(config), config.get("dataChecks"), earlier_run, self.node_id,
                )
                # On the node's own record, so the findings are kept when the
                # training fails after them.
                self.state.annotate_node_execution(
                    self.node_id, data_checks=ml_utils.sanitize_for_json(data_check_result)
                )
                if data_check_result["results"]:
                    logger.warning("Data checks found: %s", data_check_result["results"])
                stopped = data_checks.stop_message(data_check_result["results"])
                if stopped:
                    return {"success": False, "error": stopped}

            # Column types saved by an upstream Preprocessing node (nullable
            # Int64/boolean, string, category, datetime) are converted to the
            # plain dtypes the steps below select on - see
            # normalize_dtypes_for_training.
            df = ml_utils.normalize_dtypes_for_training(df)
            logger.info(f"Loaded {len(df)} rows from {file_url}")
            rows_received = len(df)
            training_progress.report("preparing", f"Preparing {len(df):,} rows", 15)

            # Validate columns exist
            all_columns = list(df.columns)
            missing_columns = []

            if target_column not in all_columns:
                missing_columns.append(target_column)

            for col in feature_columns:
                if col not in all_columns:
                    missing_columns.append(col)

            if split_method == "time_based" and date_column not in all_columns:
                missing_columns.append(date_column)

            if split_method == "time_based" and group_column and group_column not in all_columns:
                missing_columns.append(group_column)

            baseline_column = target_transform.get("baselineColumn") if target_transform else None
            if baseline_column and baseline_column not in all_columns:
                missing_columns.append(baseline_column)

            if missing_columns:
                logger.error(f"Columns not found in data: {missing_columns}. Available columns: {all_columns}")
                return {
                    "success": False,
                    "error": f"Columns not found in data: {missing_columns}. Available columns: {all_columns}",
                }

            # Each row's number in the data this node received (first data
            # row = 1), so the ratio-target check below can name the rows it
            # drops. Not the uploaded file's line numbers when an upstream
            # Preprocessing node dropped or reordered rows.
            source_rows = pd.Series(np.arange(1, len(df) + 1), index=df.index)

            # For a time-based split, sort chronologically first so a positional
            # split later puts the earliest rows in train and latest in validation.
            if split_method == "time_based":
                parsed_dates = ml_utils.parse_date_column(df[date_column])
                if parsed_dates.isna().all():
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Could not parse any values in dateColumn '{date_column}' as dates.",
                    )
                positions = (
                    parsed_dates.reset_index(drop=True)
                    .to_frame("date")
                    .sort_values("date", na_position="last")
                    .index.to_numpy()
                )
                df = df.iloc[positions].reset_index(drop=True)
                source_rows = source_rows.iloc[positions].reset_index(drop=True)
                logger.info(f"Sorted {len(df)} rows chronologically by '{date_column}' for time-based split")

            # Prepare features and target
            X = df[feature_columns].copy()
            y = df[target_column].copy()

            # baseline_series backs an optional targetTransform (ratio target) -
            # read from the source data like the target itself, kept in lockstep
            # with X/y through null-filtering and the split below, but never
            # added to X unless the caller also lists it in featureColumns.
            # It is a frame of the baseline "value" and the row's source "row"
            # number until the ratio check below, which reduces it to the
            # numeric baseline.
            baseline_series = (
                pd.DataFrame({"value": df[baseline_column], "row": source_rows})
                if baseline_column
                else None
            )

            if y.isnull().any():
                logger.warning("Found missing values in target. Dropping rows with missing target values.")
                mask = ~y.isnull()
                X = X[mask]
                y = y[mask]
                if baseline_series is not None:
                    baseline_series = baseline_series[mask]

            # Numbers stored as text ('12.5') are read as numbers - LightGBM
            # and the ratio transform need them, and Task Type "auto" should
            # judge them as numbers, not as one class per distinct text value.
            # An explicit "classification" keeps the values as they are.
            if task_type != "classification":
                y = training_checks.numeric_target(y)

            # Determine if classification or regression, honoring an explicit
            # user override before falling back to inference from the target.
            is_classification = self._is_classification_task(y, model_type, task_type)

            if target_transform is not None and is_classification:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail="targetTransform is only supported for regression tasks",
                )

            training_checks.check_training_data(
                X, y, target_column, is_classification, training_checks.model_label(model_type),
                missing_value_strategies={
                    item.get("columnName"): item.get("strategy")
                    for item in missing_value_handling
                    if isinstance(item, dict)
                },
            )

            # For the version's recipe (GEN-87): the data's size, columns and
            # fingerprint, taken now and kept small - no copy of the data is
            # held for the rest of the run. The fingerprint covers everything
            # that shapes the model: features, target, the ratio baseline and
            # a time split's dates.
            recipe_rows_with_target = len(X)
            recipe_columns = [*X.columns, y.name]
            recipe_fingerprint = None
            try:
                recipe_fingerprint = recipe_module.data_fingerprint(
                    X,
                    y,
                    df[baseline_column].reindex(X.index)
                    if baseline_column and baseline_column in df.columns and baseline_column not in feature_columns
                    else None,
                    df[date_column].reindex(X.index)
                    if split_method == "time_based" and date_column in df.columns
                    else None,
                )
            except Exception as fingerprint_error:
                logger.warning(f"Could not fingerprint the training data: {fingerprint_error}")
            recipe_date_ranges: Dict[str, Optional[Dict[str, str]]] = {}
            split_stratified = False

            # Split BEFORE fitting any preprocessing (imputation medians/modes,
            # one-hot categories) — fitting those on the full dataset would leak
            # validation-row statistics into training, which for a time-based
            # split defeats the entire point (keeping "future" rows out of
            # training rather than just out of the raw feature matrix).
            split_gap_warning: Optional[str] = None
            # GEN-81 (1.17): each row's position travels with it as a hidden
            # column, so the baseline is scored on exactly the model's
            # validation rows and the split's date ranges can be told.
            X[_ROW_ID_COLUMN] = X.index.to_numpy()
            full_target = y
            row_dates = (
                ml_utils.parse_date_column(df[date_column])
                if split_method == "time_based" and date_column and date_column in df.columns
                else None
            )
            # Each row's series (GEN-165), so "same time last week" is looked
            # up within it.
            row_groups = (
                df[group_column] if row_dates is not None and group_column and group_column in df.columns else None
            )

            baseline_train = None
            baseline_val = None
            if validation_split > 0 and validation_split < 1:
                if split_method == "time_based":
                    split_idx = int(len(X) * (1 - validation_split))
                    if date_column in df.columns:
                        split_dates = pd.to_datetime(df[date_column], errors="coerce").reindex(X.index)
                        recipe_date_ranges = {
                            "training": recipe_module.date_range(split_dates.iloc[:split_idx]),
                            "validation": recipe_module.date_range(split_dates.iloc[split_idx:]),
                        }
                    X_train, X_val = X.iloc[:split_idx].copy(), X.iloc[split_idx:].copy()
                    y_train, y_val = y.iloc[:split_idx], y.iloc[split_idx:]
                    if baseline_series is not None:
                        baseline_train = baseline_series.iloc[:split_idx]
                        baseline_val = baseline_series.iloc[split_idx:]
                    # Gap (GEN-81, 2.21): training rows within the gap before
                    # the first validation date are left out, so the model
                    # isn't scored on rows right after ones it learned from.
                    if split_gap_days and row_dates is not None:
                        keep = self._outside_split_gap(row_dates, X_train.index, X_val.index, split_gap_days)
                        if keep is not None and not keep.all():
                            if not keep.any():
                                raise AppException(
                                    error_key=ErrorKey.INTERNAL_ERROR,
                                    error_detail=(
                                        f"A gap of {training_checks.format_value(split_gap_days)} day(s) before the "
                                        "validation rows leaves no training rows. Use a smaller gap or a smaller "
                                        "Validation Split."
                                    ),
                                )
                            gap_rows = int((~keep).sum())
                            X_train, y_train = X_train[keep], y_train[keep]
                            if baseline_train is not None:
                                baseline_train = baseline_train[keep]
                            split_gap_warning = (
                                f"Left out {gap_rows} training row(s) dated within "
                                f"{training_checks.format_value(split_gap_days)} day(s) before the first "
                                "validation row (the split's gap)."
                            )
                    logger.info(
                        f"Time-based split on '{date_column}': {len(X_train)} training samples "
                        f"(earliest), {len(X_val)} validation samples (latest)"
                    )
                else:
                    split_arrays = (X, y, baseline_series) if baseline_series is not None else (X, y)
                    try:
                        split_result = train_test_split(
                            *split_arrays, test_size=validation_split, random_state=random_seed,
                            stratify=y if is_classification else None,
                        )
                        split_stratified = bool(is_classification)
                    except ValueError as split_error:
                        # Stratification needs every class to have at least 2
                        # members. A classification taskType override can be
                        # applied to a target that isn't actually low-cardinality
                        # (e.g. a near-continuous column), which the "auto"
                        # heuristic would never have called classification in
                        # the first place - fall back to an unstratified split
                        # rather than failing the whole training run.
                        if not is_classification:
                            raise
                        logger.warning(
                            f"Stratified split failed ({split_error}); falling back to a "
                            "non-stratified split for this classification target."
                        )
                        split_result = train_test_split(
                            *split_arrays, test_size=validation_split, random_state=random_seed, stratify=None
                        )
                    if baseline_series is not None:
                        X_train, X_val, y_train, y_val, baseline_train, baseline_val = split_result
                    else:
                        X_train, X_val, y_train, y_val = split_result
                    logger.info(f"Split data: {len(X_train)} training samples, {len(X_val)} validation samples")
            else:
                X_train, y_train = X.copy(), y
                X_val, y_val = None, None
                baseline_train = baseline_series
                baseline_val = None
                logger.info(f"Using all {len(X_train)} samples for training (no validation split)")

            # Which rows it is trained on, saved in its file: a later run is
            # compared with it only on rows it wasn't trained on. Rows a step
            # below leaves out are included, as the steps learn from them.
            row_key_columns = [
                *feature_columns,
                target_column,
                *([baseline_column] if baseline_column else []),
                *([date_column] if row_dates is not None else []),
                *([group_column] if row_groups is not None else []),
            ]
            training_rows_record: Optional[Dict[str, Any]] = None
            try:
                training_rows_record = await asyncio.to_thread(
                    training_rows.record, df, X_train[_ROW_ID_COLUMN].to_numpy(), row_key_columns
                )
            except Exception as record_error:  # never fail the training over it
                logger.warning(f"Could not record the training rows: {type(record_error).__name__}")

            # Rows a training step leaves out (outlier removal, unusable
            # ratio-target baselines) - told to the user in the result's
            # "warnings" rather than only logged.
            dropped_row_warnings: List[str] = [split_gap_warning] if split_gap_warning else []

            # Handle outliers — bounds (IQR quartiles or z-score mean/std) are
            # computed from the training split only. Capping applies them to
            # both splits; removal drops training rows only. This must run
            # before imputation/encoding/scaling below since it can change
            # which rows/values those steps see.
            outlier_rows_removed = 0
            if outlier_handling:
                rows_before_outliers = len(X_train)
                X_train, y_train, X_val, y_val, baseline_train, baseline_val, outlier_warnings = (
                    self._handle_outliers(
                        X_train, y_train, X_val, y_val, outlier_handling, baseline_train, baseline_val
                    )
                )
                dropped_row_warnings.extend(outlier_warnings)
                outlier_rows_removed = rows_before_outliers - len(X_train)

            # Apply per-column missing-value overrides (drop_column/drop_rows/
            # impute_*). Fill values are computed from the training split
            # only, then applied to validation - see _handle_missing_values.
            # Captured so validation and inference can reuse the exact values
            # fitted from the training split.
            missing_value_fills: Dict[str, Any] = {}
            if missing_value_handling:
                X_train, y_train, X_val, y_val, baseline_train, baseline_val, missing_value_fills = (
                    self._handle_missing_values(
                        X_train, y_train, X_val, y_val, missing_value_handling, baseline_train, baseline_val
                    )
                )

            # Fall through to a default fill for whatever missing values are
            # still left (columns with no explicit override, or explicitly
            # "no_action"). Fit on the training split only, then applied to
            # validation so nothing about the validation distribution leaks
            # into how training data is filled. Checked per-column against
            # both splits: X_train having no NaNs doesn't mean X_val doesn't
            # (e.g. a time-based split can put all the missing rows in the
            # "future" validation portion).
            has_missing = X_train.isnull().any().any() or (
                X_val is not None and X_val.isnull().any().any()
            )
            # Told to the user in the result's "warnings": with no Missing
            # Value Handling configured, this fill used to be silent.
            auto_fill_warnings: List[str] = []
            auto_filled_columns: List[str] = []
            if has_missing:
                logger.warning("Found missing values in features. Filling with median for numeric and mode for categorical.")
                for col in X_train.columns:
                    # Already has a persisted fill from an explicit per-column
                    # override above - don't recompute/overwrite it here.
                    if col in missing_value_fills:
                        continue
                    missing_count = int(X_train[col].isna().sum()) + (
                        int(X_val[col].isna().sum()) if X_val is not None else 0
                    )
                    if not missing_count:
                        continue
                    if X_train[col].dtype in ['int64', 'float64']:
                        fill_value = X_train[col].median()
                        fill_kind = "median"
                    else:
                        mode_values = X_train[col].mode()
                        fill_value = mode_values[0] if not mode_values.empty else ''
                        fill_kind = "most frequent value"
                    X_train[col].fillna(fill_value, inplace=True)
                    if X_val is not None:
                        X_val[col].fillna(fill_value, inplace=True)
                    missing_value_fills[col] = fill_value
                    auto_filled_columns.append(str(col))
                    auto_fill_warnings.append(
                        f"Column '{col}': {missing_count} empty value(s) filled automatically with the "
                        f"{fill_kind} ({training_checks.format_value(fill_value)}) of the training data. Set Missing Value Handling "
                        "for this column to choose how instead."
                    )

            # A "drop_column" missing-value strategy above removes the column
            # from X_train entirely, but feature_columns (saved to metadata
            # and used by inference to know what raw inputs to collect) was
            # captured up front from config and never reflected that. Without
            # this, inference asks for - and tries to feed the model - a
            # column it was never actually trained on, so every prediction
            # fails on a column-count mismatch.
            feature_columns = [c for c in feature_columns if c in X_train.columns]

            # Apply the ratio target transform, if configured. Rows whose
            # baseline is zero, missing, not a number or infinite are dropped
            # first from both splits - the ratio would be undefined there, and
            # none of those is usable as a training target. y_val_actual keeps
            # the real-unit validation target so _evaluate_model can
            # reconstruct predictions (predicted_ratio * baseline) back to real
            # units before scoring, instead of reporting ratio-scale metrics.
            y_val_actual = None
            if target_transform is not None:
                baseline_train, train_keep, train_reasons, train_rows = self._check_ratio_baseline(
                    baseline_train
                )
                if len(train_keep) and not train_keep.any():
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=(
                            f"Every training row has a zero, missing, non-numeric or infinite "
                            f"'{baseline_column}' baseline, so no ratio target can be computed. "
                            "Choose a different baseline column or fix its values."
                        ),
                    )
                if not train_keep.all():
                    X_train, y_train, baseline_train = (
                        X_train[train_keep].reset_index(drop=True),
                        y_train[train_keep].reset_index(drop=True),
                        baseline_train[train_keep].reset_index(drop=True),
                    )
                dropped_by_split = {"training": int((~train_keep).sum()), "validation": 0}
                reason_totals = dict(train_reasons)
                rows_by_reason = train_rows
                if X_val is not None:
                    baseline_val, val_keep, val_reasons, val_rows = self._check_ratio_baseline(baseline_val)
                    if len(val_keep) and not val_keep.any():
                        raise AppException(
                            error_key=ErrorKey.INTERNAL_ERROR,
                            error_detail=(
                                f"Every validation row has a zero, missing, non-numeric or infinite "
                                f"'{baseline_column}' baseline, so the model can't be scored. "
                                "Fix the baseline values, change the validation split, or choose a "
                                "different baseline column."
                            ),
                        )
                    if not val_keep.all():
                        X_val, y_val, baseline_val = (
                            X_val[val_keep].reset_index(drop=True),
                            y_val[val_keep].reset_index(drop=True),
                            baseline_val[val_keep].reset_index(drop=True),
                        )
                    dropped_by_split["validation"] = int((~val_keep).sum())
                    reason_totals = {r: reason_totals[r] + val_reasons[r] for r in reason_totals}
                    for r, rows in val_rows.items():
                        rows_by_reason[r] = sorted(rows_by_reason[r] + rows)[:_NAMED_ROWS_LIMIT]
                    y_val_actual = y_val.copy()
                    y_val = y_val / baseline_val
                if any(dropped_by_split.values()):
                    dropped_row_warnings.append(
                        _rows_dropped_warning(
                            "Dropped",
                            dropped_by_split,
                            f"whose '{baseline_column}' baseline is "
                            f"{_join_reason_counts(reason_totals)}; a ratio target can't be computed there. "
                            "Rows, numbered from 1 in the data Train Model received: "
                            f"{_name_rows_by_reason(rows_by_reason, reason_totals)}.",
                        )
                    )
                y_train = y_train / baseline_train
                logger.info(f"Training on ratio target: {target_column} / {baseline_column}")

            # The last step that leaves rows out is behind: the rows' positions
            # come out of the features before anything is fit on them.
            train_row_ids = X_train.pop(_ROW_ID_COLUMN).to_numpy()
            val_row_ids = X_val.pop(_ROW_ID_COLUMN).to_numpy() if X_val is not None else None

            # Every classifier is fit on class codes 0..n-1, not the raw
            # labels: XGBoost rejects anything else ("Invalid classes
            # inferred") and MLPClassifier's early stopping fails on text
            # ("ufunc 'isnan' not supported"). Codes come from the classes
            # left in the training split after the split, outlier removal and
            # drop_rows, so they never skip a number; a class seen only in
            # validation can't be scored (and XGBoost/LightGBM/CatBoost reject
            # it in their eval set), so those validation rows are left out
            # with a warning. The labels are saved with the model so
            # inference returns them instead of the codes.
            target_classes: Optional[List[Any]] = None
            fit_parameters = model_parameters
            if is_classification:
                training_checks.check_training_classes(y_train, target_column)
                y_train, y_val, target_classes = training_checks.encode_target_classes(y_train, y_val)
                if y_val is not None and (y_val < 0).any():
                    unseen = y_val < 0
                    auto_fill_warnings.append(
                        f"{int(unseen.sum())} validation row(s) have a '{target_column}' class that "
                        "is not in the training rows, so they were left out of the validation "
                        "metrics."
                    )
                    X_val, y_val = X_val[~unseen], y_val[~unseen]
                    val_row_ids = val_row_ids[~unseen.to_numpy()]
                    if len(y_val) == 0:
                        X_val, y_val = None, None
                        val_row_ids = None
                # class_weight keyed by the user's labels must follow the codes.
                fit_parameters = training_checks.remap_class_weight(model_parameters, target_classes)

            # Apply per-column encoding overrides (label/ordinal) and note which
            # columns asked for one-hot without dropping the first category.
            # Mappings are fit on the training split only, then applied to
            # validation - see _encode_categoricals. Runs BEFORE feature
            # engineering so a derived feature can use the encoded numbers
            # (e.g. size * price with size ordinal-encoded to 0/1/2); before,
            # those steps saw the raw text and were skipped. One-hot still
            # runs after, below, since it replaces the source column.
            X_train, X_val, label_encodings, ordinal_encodings, one_hot_no_drop_columns = (
                self._encode_categoricals(X_train, X_val, categorical_encoding)
            )
            mapped_columns = set(label_encodings) | set(ordinal_encodings)

            # Create derived features - bin edges and normalize/standardize
            # statistics are fit on the training split only, then applied to
            # validation - see _engineer_features. Runs before the numeric
            # column capture below so new numeric features get scaled too.
            feature_engineering_steps: List[Dict[str, Any]] = []
            if feature_engineering:
                X_train, X_val, feature_engineering_steps = self._engineer_features(
                    X_train, X_val, feature_engineering, label_encodings, ordinal_encodings
                )

            # Capture the numeric feature columns before one-hot encoding turns
            # categoricals into dummy columns, so scaling below only touches
            # genuinely-numeric original features. Label/ordinal codes are
            # numeric now but were never scaled, so keep them out.
            numeric_feature_columns = [
                c for c in X_train.select_dtypes(include=['int64', 'float64']).columns
                if c not in mapped_columns
            ]

            # One-hot encode whatever categorical columns are left - columns with
            # no explicit categoricalEncoding override, plus ones explicitly set
            # to "one_hot" - using a fitted OneHotEncoder (not pd.get_dummies) and
            # save the encoder(s) and the raw column names they apply to in model
            # metadata. Without this, the saved feature_columns list stays at the
            # original (pre-encoding) names while the model is actually fit on
            # the expanded dummy columns, which breaks inference for any model
            # trained with categorical features. Both encoders below are fit on
            # the training split only; unseen categories at inference/validation
            # map to all-zeros (handle_unknown="ignore") rather than leaking into
            # their vocabulary. Columns configured with dropFirst=False are
            # encoded separately since a single OneHotEncoder can't drop the
            # first category for some columns and keep it for others.
            remaining_categorical_columns = X_train.select_dtypes(include=['object']).columns.tolist()
            no_drop_columns = [c for c in remaining_categorical_columns if c in one_hot_no_drop_columns]
            categorical_columns = [c for c in remaining_categorical_columns if c not in one_hot_no_drop_columns]

            encoder = None
            if categorical_columns:
                logger.info(f"One-hot encoding categorical columns: {categorical_columns}")
                X_train, X_val, encoder = self._fit_one_hot(X_train, X_val, categorical_columns, drop="first")

            encoder_no_drop = None
            if no_drop_columns:
                logger.info(f"One-hot encoding (no drop) categorical columns: {no_drop_columns}")
                X_train, X_val, encoder_no_drop = self._fit_one_hot(X_train, X_val, no_drop_columns, drop=None)

            # Handle boolean columns
            boolean_columns = X_train.select_dtypes(include=['bool']).columns
            if len(boolean_columns) > 0:
                logger.info(f"Converting boolean columns to int: {list(boolean_columns)}")
                X_train[boolean_columns] = X_train[boolean_columns].astype(int)
                if X_val is not None:
                    X_val[boolean_columns] = X_val[boolean_columns].astype(int)

            # Scale numeric features. As with imputation and one-hot encoding
            # above, the scaler is fit on the training split only and applied
            # (not re-fit) to validation, so no validation-distribution
            # statistics leak into training.
            resolved_scaling_method = "none"
            scaler = None
            if numeric_feature_columns:
                resolved_scaling_method = (
                    self._resolve_auto_scaling_method(model_type, X_train, numeric_feature_columns)
                    if scaling_method == "auto" else scaling_method
                )
                if resolved_scaling_method != "none":
                    scaler = self._fit_scaler(resolved_scaling_method)
                    X_train[numeric_feature_columns] = scaler.fit_transform(X_train[numeric_feature_columns])
                    if X_val is not None:
                        X_val[numeric_feature_columns] = scaler.transform(X_val[numeric_feature_columns])
            logger.info(f"Scaling method: requested='{scaling_method}', resolved='{resolved_scaling_method}'")

            # The exact column order the model is actually fit on. label/ordinal
            # encoding above modifies a column's values in place (its position
            # in X_train never changes), but one-hot encoding drops its source
            # columns and appends the new dummy columns at the end - so the
            # final order can differ substantially from feature_columns (the
            # original, pre-encoding order). Persisting the real order lets
            # inference rebuild the exact column layout the model expects,
            # instead of re-deriving a (possibly different) order on its own.
            model_input_columns = list(X_train.columns)

            # Train the model — either a plain single fit with fixed params, or a
            # hyperparameter search over the curated space for this model type.
            # Both run in a worker thread so a long fit never blocks the event
            # loop, and use at most ML_TRAINING_MAX_CORES cores.
            search_metadata = None
            fit_started = time.monotonic()
            if hyperparameter_optimization != "none":
                # Checks that need the task and the training split (e.g. a
                # scoring metric of the wrong kind), even when there is nothing
                # left to tune.
                training_checks.check_search_against_data(
                    optimization_config, is_classification, len(X_train),
                    is_time_based=(split_method == "time_based"),
                    model_type=model_type, model_parameters=model_parameters,
                )
            if search_plan is not None:
                training_progress.report(
                    "training",
                    f"Training {search_plan['fits']:,} models "
                    f"({search_plan['candidates']:,} parameter combinations x {search_plan['cv_folds']} folds) "
                    f"on {hpo_module.training_cores()} cores",
                    30,
                )
                optimization_result = await asyncio.to_thread(
                    self._run_with_core_limit,
                    hpo_module.optimize_hyperparameters,
                    model_type=model_type,
                    is_classification=is_classification,
                    X_train=X_train,
                    y_train=y_train,
                    method=hyperparameter_optimization,
                    user_params=fit_parameters,
                    opt_config=optimization_config,
                    is_time_based=(split_method == "time_based"),
                    on_trial=lambda done, total: training_progress.report(
                        "training", f"Bayesian optimization: trial {done} of {total}", 30 + 50 * done // max(total, 1)
                    ),
                )
            else:
                optimization_result = None

            if optimization_result is not None:
                model = optimization_result["model"]
                # Record what the search actually used, so it's visible in the
                # saved model metadata/result instead of only implied by defaults.
                model_parameters = {**model_parameters, **optimization_result["best_params"]}
                search_metadata = {**optimization_result["search_metadata"], "best_params": optimization_result["best_params"]}
            else:
                if hyperparameter_optimization != "none":
                    logger.info(
                        f"No tunable hyperparameters available for '{model_type}' "
                        f"(space empty or fully fixed by modelParameters); training with fixed params instead."
                    )
                training_progress.report("training", f"Training the {model_type} model", 30)
                model = await self._train_model(
                    model_type=model_type,
                    X_train=X_train,
                    y_train=y_train,
                    X_val=X_val,
                    y_val=y_val,
                    is_classification=is_classification,
                    model_parameters=fit_parameters,
                )

            # Evaluate model if validation data is available. When a
            # targetTransform is configured, evaluate against the real-unit
            # target (y_val_actual) with predictions reconstructed via
            # baseline_val, so reported metrics are comparable to a model
            # trained directly on the real-unit target.
            fit_seconds = time.monotonic() - fit_started
            if optimization_result is not None:
                # One model of the search, which trains several at a time.
                fit_seconds *= min(1.0, hpo_module.training_cores() / max(search_plan["fits"], 1))
            metrics = {}
            if X_val is not None and y_val is not None:
                training_progress.report("evaluating", "Evaluating on the validation split", 85)
                metrics = self._evaluate_model(
                    model, X_val,
                    y_val_actual if y_val_actual is not None else y_val,
                    is_classification,
                    reconstruct_baseline=baseline_val if target_transform is not None else None,
                )
                logger.info(f"Validation metrics: {metrics}")

            # How the scores were made, stored with them so a version says
            # whether it was scored on held-out rows or by cross-validation.
            scoring: Optional[Dict[str, Any]] = (
                {"method": cross_validation.VALIDATION_SPLIT} if metrics else None
            )
            scoring_warning: Optional[str] = None
            if not metrics:
                # No validation rows (a split of 0, or every validation row
                # left out by a step): score by cross-validation on the
                # training rows instead, so the version still has scores.
                training_progress.report("evaluating", "Scoring the model by cross-validation", 85)
                cv_result = await asyncio.to_thread(
                    self._run_with_core_limit,
                    cross_validation.score_by_cross_validation,
                    model,
                    X_train,
                    y_train,
                    is_classification,
                    is_time_based=(split_method == "time_based"),
                    random_seed=random_seed,
                    reconstruct_baseline=baseline_train if target_transform is not None else None,
                    row_dates=row_dates.reindex(train_row_ids) if row_dates is not None else None,
                    gap_days=split_gap_days,
                    fit_seconds=fit_seconds,
                    seconds_left=task_deadline.seconds_left(),
                )
                if "metrics" in cv_result:
                    metrics = cv_result["metrics"]
                    scoring = cv_result["scoring"]
                    if optimization_result is not None:
                        # The search chose the parameters by cross-validation on
                        # these same rows, so the scores lean optimistic.
                        scoring = {**scoring, "tuned": True}
                    logger.info(f"Cross-validation metrics ({scoring['folds']} folds): {metrics}")
                    on_rows = (
                        f"{scoring['rows']:,} of its training rows" if scoring.get("rows") else "its training rows"
                    )
                    scoring_warning = (
                        f"No validation rows, so the model was scored by {scoring['folds']}-fold "
                        f"cross-validation on {on_rows}"
                        + (", the same rows its parameters were tuned on" if scoring.get("tuned") else "")
                        + ". Set a Validation Split to score it on rows it wasn't trained on."
                    )
                    if cv_result["undated_rows"]:
                        scoring_warning += (
                            f" {cv_result['undated_rows']:,} row(s) with no date were left out of the scoring."
                        )
                    if outlier_rows_removed:
                        scoring_warning += (
                            f" The {outlier_rows_removed:,} row(s) removed as outliers weren't scored either, "
                            "so the scores can look better than on new data."
                        )
                else:
                    scoring_warning = (
                        "No validation rows, and the model couldn't be scored by cross-validation "
                        f"({cv_result['reason']}), so this version has no scores."
                    )

            # A naive forecast scored on the same validation rows (GEN-81,
            # 1.17), in the units of the metrics above: class codes, or the
            # real-unit target (before any ratio transform).
            baseline_result = None

            def score_baseline(
                model_metrics: Dict[str, Any], only: Optional[np.ndarray] = None
            ) -> Optional[Dict[str, Any]]:
                return baselines.score_baseline(
                    is_classification=is_classification,
                    y_train=y_train if is_classification else full_target.reindex(train_row_ids),
                    y_val=y_val_actual if y_val_actual is not None else y_val,
                    model_metrics=model_metrics,
                    full_target=None if is_classification else full_target,
                    row_dates=row_dates,
                    val_row_ids=val_row_ids,
                    row_groups=row_groups,
                    only=only,
                )

            if metrics and X_val is not None and y_val is not None:
                try:
                    baseline_result = score_baseline(metrics)
                except Exception as baseline_error:  # never fail a trained model over its baseline
                    logger.warning(f"Could not score a baseline: {baseline_error}", exc_info=True)
                if baseline_result:
                    logger.info(f"Baseline ({baseline_result['method']}): {baseline_result}")
            # GEN-86 (1.5): a scheduled pipeline run's candidate is promoted only
            # when it beats the live version and the baseline on these same rows.
            # The node only decides: the pipeline task promotes, once the run has
            # completed, and only for a run it knows is scheduled.
            quality_gate_result = None
            if (
                target_model_id
                and (self.state.initial_values or {}).get(gate.QUALITY_GATE_INPUT)
                and self._pipeline_run_id() is not None
                and await _ml_redesign_on()
            ):
                training_progress.report("evaluating", "Checking it against the live version", 88)
                quality_gate_result = await self._run_quality_gate(
                    target_model_id=target_model_id,
                    model_type=model_type,
                    feature_columns=feature_columns,
                    target_column=target_column,
                    target_transform=target_transform,
                    is_classification=is_classification,
                    metrics=metrics,
                    baseline_result=baseline_result,
                    df=df,
                    val_row_ids=val_row_ids,
                    y_val=y_val_actual if y_val_actual is not None else y_val,
                    target_classes=target_classes,
                    score_baseline=score_baseline,
                    training_rows_record=training_rows_record,
                    row_key_columns=row_key_columns,
                    row_dates=row_dates,
                    date_column=date_column,
                )
                logger.info(f"Quality gate: {quality_gate_result}")
            date_ranges = {
                name: span
                for name, span in (
                    ("training", baselines.date_range(row_dates, train_row_ids)),
                    ("validation", baselines.date_range(row_dates, val_row_ids)),
                )
                if span
            }

            # The version's recipe (GEN-87): how this model was trained, so its
            # result can be explained and repeated. Never fails the training.
            training_recipe: Optional[Dict[str, Any]] = None
            try:
                trained_by = self._trained_by()
                pipeline_run_id = self._pipeline_run_id()
                random_split = split_method != "time_based" and 0 < validation_split < 1
                training_recipe = recipe_module.build_recipe(
                    source=Path(str(file_url)).name if file_url else None,
                    rows={
                        "received": rows_received,
                        "with_target": recipe_rows_with_target,
                        "training": len(X_train),
                        "validation": len(X_val) if X_val is not None else 0,
                        # Left out by training steps (outliers, drop rows, ratio
                        # baseline, classes only in validation).
                        "left_out_by_steps": recipe_rows_with_target
                        - len(X_train)
                        - (len(X_val) if X_val is not None else 0),
                    },
                    fingerprint=recipe_fingerprint,
                    columns=recipe_columns,
                    date_column=date_column if split_method == "time_based" else None,
                    # The ranges of the rows actually used (after a split
                    # gap and dropped rows), as the baseline reports them (GEN-81).
                    date_ranges=date_ranges or recipe_date_ranges,
                    split={
                        "method": split_method,
                        "validation_split": validation_split,
                        "stratified": split_stratified,
                        **({"scored_by": scoring} if scoring else {}),
                        # The series each row belongs to, for "same time last week" (GEN-165).
                        **({"group_column": group_column} if row_groups is not None else {}),
                    },
                    steps={
                        "missing_value_handling": missing_value_handling,
                        "automatic_fills": sorted(auto_filled_columns),
                        "outlier_handling": outlier_handling,
                        "categorical_encoding": categorical_encoding,
                        "feature_engineering": feature_engineering,
                        "target_transform": target_transform,
                        "scaling": {"requested": scaling_method, "used": resolved_scaling_method},
                    },
                    model_type=model_type,
                    task_type="classification" if is_classification else "regression",
                    parameters_given=parameters_given,
                    model=model,
                    # A search asked for but skipped (nothing left to tune) is
                    # recorded as none: the model was a plain fit.
                    tuning={
                        "method": hyperparameter_optimization if search_metadata is not None else "none",
                        "settings": optimization_config if search_metadata is not None else {},
                        "best_parameters": (search_metadata or {}).get("best_params"),
                    },
                    random_seed=random_seed if random_split else None,
                    run={
                        "workflow_id": str(trained_by[0]) if trained_by else None,
                        "node_id": self.node_id,
                        "pipeline_run_id": str(pipeline_run_id) if pipeline_run_id else None,
                    },
                )
            except Exception as recipe_error:
                logger.warning(f"Could not build the version's recipe: {recipe_error}", exc_info=True)

            # Save model to .pkl file (model + metadata payload)
            training_progress.report("saving", "Saving the model", 92)
            model_artifact = await self._save_model(
                model=model,
                name=name,
                model_type=model_type,
                thread_id=self.state.thread_id,
                metadata={
                    # Marker used to distinguish "new payload PKL" vs legacy "raw model PKL"
                    "metadata_schema_version": 2,
                    # Three core fields inference can rely on:
                    "feature_columns": feature_columns,
                    "target_column": target_column,
                    "model_type": model_type,
                    "model_parameters": model_parameters,
                    "hyperparameter_optimization": search_metadata,
                    "scaling_method": resolved_scaling_method,
                    "model_input_columns": model_input_columns,
                    **({"baseline": baseline_result} if baseline_result else {}),
                    **({"date_ranges": date_ranges} if date_ranges else {}),
                    "random_seed": random_seed,
                    **({training_rows.RECORD_KEY: training_rows_record} if training_rows_record else {}),
                    # The file keeps the exact library versions (the version's
                    # recipe has major.minor only).
                    **(
                        {"recipe": {**training_recipe, "libraries": recipe_module.library_versions()}}
                        if training_recipe
                        else {}
                    ),
                    **(
                        {"feature_engineering_steps": feature_engineering_steps}
                        if feature_engineering_steps else {}
                    ),
                    **(
                        {"scaler": scaler, "scaled_columns": numeric_feature_columns}
                        if scaler is not None else {}
                    ),
                    **(
                        {"encoder": encoder, "categorical_columns": categorical_columns}
                        if encoder is not None else {}
                    ),
                    **(
                        {"encoder_no_drop": encoder_no_drop, "categorical_columns_no_drop": no_drop_columns}
                        if encoder_no_drop is not None else {}
                    ),
                    **({"label_encodings": label_encodings} if label_encodings else {}),
                    **({"ordinal_encodings": ordinal_encodings} if ordinal_encodings else {}),
                    # Tells inference to feed label/ordinal-encoded values (not
                    # raw text) into the feature-engineering replay. Absent on
                    # models trained before encoding moved ahead of feature
                    # engineering, which keep replaying from raw inputs.
                    "encoding_before_feature_engineering": True,
                    **({"missing_value_fills": missing_value_fills} if missing_value_fills else {}),
                    **({"target_transform": target_transform} if target_transform is not None else {}),
                    # Labels in class-code order: inference maps the model's
                    # 0..n-1 predictions back to these.
                    **({"target_classes": target_classes} if target_classes is not None else {}),
                },
            )

            # Register (create or update) the ml_models row so the ML Model
            # Inference node has a usable pkl_file_id right after training —
            # without this, the pkl only exists on local disk and is never
            # reachable by an inference node (file_not_found).
            # When run as part of an ML Model Pipeline, the pipeline already
            # targets a specific model (run.model_id, threaded through as
            # initial_values["model_id"]) — update that model directly instead
            # of looking one up by the node's own display name, which is
            # usually just the generic "Train Model" label and would silently
            # register the pkl against the wrong (or a stray new) model row.
            categorical_feature_contracts = {
                name: {
                    "values": ml_utils.sanitize_for_json(list(mapping)),
                    "normalize_keys": False,
                }
                for name, mapping in label_encodings.items()
            }
            categorical_feature_contracts.update(
                {
                    name: {
                        "values": ml_utils.sanitize_for_json(list(mapping)),
                        "normalize_keys": True,
                    }
                    for name, mapping in ordinal_encodings.items()
                }
            )
            if encoder is not None:
                categorical_feature_contracts.update(
                    {
                        name: {
                            "values": ml_utils.sanitize_for_json(values.tolist()),
                            "normalize_keys": False,
                        }
                        for name, values in zip(categorical_columns, encoder.categories_)
                    }
                )
            if encoder_no_drop is not None:
                categorical_feature_contracts.update(
                    {
                        name: {
                            "values": ml_utils.sanitize_for_json(values.tolist()),
                            "normalize_keys": False,
                        }
                        for name, values in zip(no_drop_columns, encoder_no_drop.categories_)
                    }
                )
            ml_model_id, pkl_file_id, registration_error, registration_warnings = (
                await self._register_trained_model(
                    name=name,
                    model_type=model_type,
                    feature_columns=feature_columns,
                    target_column=target_column,
                    local_pkl_path=model_artifact["model_file_path"],
                    training_metrics=self._stored_metrics(metrics, baseline_result, scoring),
                    target_model_id=target_model_id,
                    target_transform=target_transform,
                    categorical_feature_contracts=categorical_feature_contracts,
                    recipe=training_recipe,
                )
            )
            if missing_value_fills:
                auto_fill_warnings.append(
                    "Training-time missing-value fills were stored in the model artifact. They "
                    "are applied at inference only when 'Fill missing inputs with training values' "
                    "is turned on for the model; otherwise a missing input fails the run unless "
                    "the model has a Feature Default for it."
                )

            # Retired strategies still run (so saved workflows and their models
            # keep behaving the same), but the user is told to move off them.
            training_warnings = [
                (
                    f"Feature engineering '{item.get('newColumnName')}' uses the retired "
                    f"'{item.get('strategy')}' strategy. Scaling Method already rescales "
                    "numeric features (fit on the training split only), so this scales the "
                    "same values twice - switch the feature to another strategy or remove it."
                )
                for item in feature_engineering
                if item.get("strategy") in _RETIRED_FE_STRATEGIES
            ]
            training_warnings = (
                dropped_row_warnings
                + auto_fill_warnings
                + ([scoring_warning] if scoring_warning else [])
                + training_warnings
                + registration_warnings
            )
            for warning in training_warnings:
                logger.warning(warning)

            # Prepare response
            result = {
                "success": True,
                "model_name": name,
                "model_type": model_type,
                "model_file_path": ml_utils.data_volume_reference(
                    model_artifact["model_file_path"], base=""
                ),
                **self._registered_version_output(),
                "target_column": target_column,
                "feature_columns": feature_columns,
                "training_samples": len(X_train),
                "validation_samples": len(X_val) if X_val is not None else 0,
                "scaling_method": resolved_scaling_method,
                "metrics": metrics,
                **({"scoring": scoring} if scoring else {}),
                **({"baseline": ml_utils.sanitize_for_json(baseline_result)} if baseline_result else {}),
                **({"date_ranges": date_ranges} if date_ranges else {}),
                **({"recipe": training_recipe} if training_recipe else {}),
                "ml_model_id": ml_model_id,
                "pkl_file_id": pkl_file_id,
                "model_parameters": model_parameters,
                **(
                    {"missing_value_fills": ml_utils.sanitize_for_json(missing_value_fills)}
                    if missing_value_fills
                    else {}
                ),
                **({"target_transform": target_transform} if target_transform is not None else {}),
                **(
                    {"target_classes": ml_utils.sanitize_for_json(target_classes)}
                    if target_classes is not None else {}
                ),
            }
            if search_metadata:
                result["hyperparameter_optimization"] = search_metadata
            if quality_gate_result is not None:
                if registration_error and quality_gate_result.get("decision") == gate.PROMOTED:
                    # No candidate was kept, so there is nothing to promote.
                    quality_gate_result["decision"] = gate.KEPT_LIVE
                    quality_gate_result["reason"] = "Its model could not be saved, so it was not promoted."
                result["quality_gate"] = ml_utils.sanitize_for_json(quality_gate_result)
            if registration_error:
                result["registration_error"] = registration_error
            if training_warnings:
                result["warnings"] = training_warnings

            logger.info(f"Model training completed successfully: {model_artifact['model_file_path']}")
            return result

        except AppException:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error in train model node: {str(e)}", exc_info=True
            )
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=(
                    "Training failed: "
                    + training_checks.describe_training_error(
                        e, training_checks.model_label(str(config.get("modelType") or "").lower())
                    )
                ),
            ) from e

    def _handle_outliers(
        self, X_train, y_train, X_val, y_val, outlier_handling,
        baseline_train=None, baseline_val=None,
    ):
        """
        Cap or remove outliers in numeric feature columns.

        Bounds (IQR quartiles or z-score mean/std) are computed from X_train
        only, then applied to both X_train and X_val — never the other way
        around — so a validation row can never influence where a bound is
        drawn for the training data it's supposed to evaluate.

        "cap_outliers" clips both splits to the bounds. "remove_outliers" drops
        outlier rows from the training split only: the validation split keeps
        every row, so metrics are scored on the data the model will really see
        rather than on a set made easier by removing its hardest rows.

        baseline_train (if given) backs an optional targetTransform ratio
        target - kept row-aligned with X_train through any remove_outliers row
        drops, same as y_train.

        Returns the splits plus a list of user-facing warnings, one per column
        that had training rows removed.
        """
        warnings: List[str] = []
        for item in outlier_handling:
            column = item.get("columnName")
            strategy = item.get("strategy", "no_action")
            if strategy == "no_action" or column not in X_train.columns:
                continue
            if X_train[column].dtype not in ["int64", "float64"]:
                logger.warning(f"Skipping outlier handling for non-numeric column '{column}'")
                continue

            method = item.get("method", "iqr")
            if method == "iqr":
                q1 = X_train[column].quantile(0.25)
                q3 = X_train[column].quantile(0.75)
                iqr = q3 - q1
                multiplier = item.get("iqrMultiplier", 1.5)
                lower_bound = q1 - multiplier * iqr
                upper_bound = q3 + multiplier * iqr
            else:
                mean = X_train[column].mean()
                std = X_train[column].std()
                threshold = item.get("zScoreThreshold", 3)
                lower_bound = mean - threshold * std
                upper_bound = mean + threshold * std

            if strategy == "cap_outliers":
                X_train[column] = X_train[column].clip(lower_bound, upper_bound)
                if X_val is not None:
                    X_val[column] = X_val[column].clip(lower_bound, upper_bound)
            elif strategy == "remove_outliers":
                # Rows with an empty value in the column can't be checked
                # against the bounds and are removed too, as before - but
                # reported separately, since they aren't outliers.
                train_mask = X_train[column].between(lower_bound, upper_bound)
                empty_train = int(X_train[column].isna().sum())
                removed_train = int((~train_mask).sum()) - empty_train
                X_train, y_train = X_train[train_mask].reset_index(drop=True), y_train[train_mask].reset_index(drop=True)
                if baseline_train is not None:
                    baseline_train = baseline_train[train_mask].reset_index(drop=True)
                logger.info(
                    f"Removed {removed_train} training outlier rows from '{column}' using bounds "
                    f"[{lower_bound}, {upper_bound}] ({method}); validation rows are kept"
                )
                if removed_train:
                    warnings.append(
                        _rows_dropped_warning(
                            "Removed", {"training": removed_train}, f"with outliers in '{column}' ({method})"
                        )
                    )
                if empty_train:
                    warnings.append(
                        _rows_dropped_warning(
                            "Removed",
                            {"training": empty_train},
                            f"with an empty '{column}'; Remove outliers can't check them against the bounds",
                        )
                    )

        return X_train, y_train, X_val, y_val, baseline_train, baseline_val, warnings

    @staticmethod
    def _check_ratio_baseline(baseline: pd.DataFrame):
        """
        Classify a ratio-target baseline split: a frame of the baseline
        "value" and each row's source "row" number. Returns (numeric
        baseline, keep mask, counts per reason, the smallest
        _NAMED_ROWS_LIMIT source row numbers per reason) - a row is kept only when its baseline is a finite, non-zero
        number. Reasons, each row counted once: "missing" (empty or blank
        text), "not a number" (text that doesn't parse, or true/false),
        "infinite" (+/-inf) and "zero". Same rules as the inference node's
        _validated_ratio_baseline_values, so a row training accepts is one
        inference accepts too.
        """
        source_rows = baseline["row"]
        baseline = baseline["value"]
        blank = baseline.map(lambda v: isinstance(v, str) and not v.strip()).astype(bool)
        is_bool = baseline.map(lambda v: isinstance(v, (bool, np.bool_))).astype(bool)
        numeric = pd.to_numeric(baseline.where(~blank & ~is_bool), errors="coerce").astype(float)
        missing = baseline.isna() | blank
        not_a_number = numeric.isna() & ~missing
        infinite = np.isinf(numeric)
        zero = numeric == 0
        keep = np.isfinite(numeric) & (numeric != 0)
        masks = {"zero": zero, "missing": missing, "not a number": not_a_number, "infinite": infinite}
        reasons = {reason: int(mask.sum()) for reason, mask in masks.items()}
        rows = {
            reason: [int(r) for r in source_rows[mask].nsmallest(_NAMED_ROWS_LIMIT)]
            for reason, mask in masks.items()
        }
        return numeric, keep, reasons, rows

    def _encode_categoricals(self, X_train, X_val, categorical_encoding):
        """
        Apply per-column categorical encoding overrides before the default
        one-hot pass that follows this call.

        - "label": category -> integer code, fit on X_train's categories only;
          an unseen category in X_val maps to -1 rather than leaking a
          validation-only category into the training vocabulary.
        - "ordinal": a fixed, caller-supplied mapping - safe to apply to both
          splits directly since nothing is fit from the data.
        - "one_hot": left as an object column here; it's one-hot encoded by
          the default pass below (grouped by its dropFirst setting) so the
          fitted encoder can be persisted in model metadata for inference.

        Returns the (possibly mutated) X_train/X_val, the fitted label/ordinal
        mappings (for model metadata), and the set of columns that asked for
        one-hot encoding without dropping the first category.
        """
        label_encodings: Dict[str, Dict[Any, int]] = {}
        ordinal_encodings: Dict[str, Dict[Any, Any]] = {}
        one_hot_no_drop_columns = set()

        for item in categorical_encoding:
            column = item.get("columnName")
            strategy = item.get("strategy", "no_action")
            if strategy == "no_action":
                continue
            if column not in X_train.columns:
                logger.warning(
                    f"Skipping {strategy} encoding for '{column}': it is not one of the feature "
                    "columns (or was dropped earlier)"
                )
                continue

            if strategy == "one_hot":
                if not item.get("dropFirst", False):
                    one_hot_no_drop_columns.add(column)
                continue

            if strategy == "label":
                categories = X_train[column].astype("category").cat.categories
                mapping = {category: code for code, category in enumerate(categories)}
                label_encodings[column] = mapping
                X_train[column] = X_train[column].map(mapping).astype(int)
                if X_val is not None:
                    X_val[column] = X_val[column].map(mapping).fillna(-1).astype(int)

            elif strategy == "ordinal":
                # Keys come from JSON (always strings) while values may be
                # numbers or text with stray spaces - normalize both sides the
                # same way so e.g. 2 and "2", or " High" and "High", match.
                mapping = {
                    ml_utils.ordinal_key(k): v
                    for k, v in (item.get("ordinalMapping") or {}).items()
                }
                splits = [("training", X_train)] + ([("validation", X_val)] if X_val is not None else [])
                encoded = {}
                for split_name, split in splits:
                    keys = split[column].map(ml_utils.ordinal_key)
                    unmapped = sorted({k for k in keys.dropna().unique() if k not in mapping})
                    if unmapped:
                        # Never silently turn a value into "missing": an
                        # unmapped value means the configured order is
                        # incomplete, and training on NaNs would hide that.
                        raise AppException(
                            error_key=ErrorKey.INTERNAL_ERROR,
                            error_detail=(
                                f"Ordinal encoding for column '{column}': {len(unmapped)} value(s) in the "
                                f"{split_name} data have no position in the configured order: "
                                f"{unmapped[:10]}{' ...' if len(unmapped) > 10 else ''}. "
                                f"Configured order: {list(mapping)}. Add the missing values to the "
                                "order in the Train Model node."
                            ),
                        )
                    encoded[split_name] = keys.map(mapping).astype("float64")
                ordinal_encodings[column] = mapping
                X_train[column] = encoded["training"]
                if X_val is not None:
                    X_val[column] = encoded["validation"]
                logger.info(f"Ordinal-encoded '{column}' using order {mapping}")

        return X_train, X_val, label_encodings, ordinal_encodings, one_hot_no_drop_columns

    def _fit_one_hot(self, X_train, X_val, columns, drop):
        """Fit a OneHotEncoder on X_train[columns] only and apply it to both splits."""
        encoder = OneHotEncoder(drop=drop, handle_unknown="ignore", sparse_output=False)
        encoded_train = encoder.fit_transform(X_train[columns])
        encoded_columns = encoder.get_feature_names_out(columns).tolist()
        X_train = pd.concat(
            [
                X_train.drop(columns=columns).reset_index(drop=True),
                pd.DataFrame(encoded_train, columns=encoded_columns),
            ],
            axis=1,
        )
        if X_val is not None:
            encoded_val = encoder.transform(X_val[columns])
            X_val = pd.concat(
                [
                    X_val.drop(columns=columns).reset_index(drop=True),
                    pd.DataFrame(encoded_val, columns=encoded_columns),
                ],
                axis=1,
            )
        return X_train, X_val, encoder

    def _handle_missing_values(
        self, X_train, y_train, X_val, y_val, missing_value_handling,
        baseline_train=None, baseline_val=None,
    ):
        """
        Apply per-column missing-value overrides.

        Fill values (mean/median/mode) are computed from X_train only, then
        applied to X_val - never the other way around - so a validation row
        can never influence how a missing training value gets filled.

        baseline_train/baseline_val (if given) back an optional targetTransform
        ratio target - kept row-aligned with X_train/X_val through any
        drop_rows row drops, same as y_train/y_val.

        Returns the (possibly mutated) splits plus a per-column fill dict
        (constant/mean/median/mode value actually used), for model metadata -
        inference reapplies the same fill instead of defaulting to 0.
        """
        fills: Dict[str, Any] = {}
        for item in missing_value_handling:
            column = item.get("columnName")
            strategy = item.get("strategy", "no_action")
            if strategy == "no_action" or column not in X_train.columns:
                continue

            if strategy == "drop_column":
                X_train = X_train.drop(columns=[column])
                if X_val is not None and column in X_val.columns:
                    X_val = X_val.drop(columns=[column])
            elif strategy == "drop_rows":
                train_mask = X_train[column].notna()
                X_train, y_train = (
                    X_train[train_mask].reset_index(drop=True),
                    y_train[train_mask].reset_index(drop=True),
                )
                if baseline_train is not None:
                    baseline_train = baseline_train[train_mask].reset_index(drop=True)
                if X_val is not None:
                    val_mask = X_val[column].notna()
                    X_val, y_val = (
                        X_val[val_mask].reset_index(drop=True),
                        y_val[val_mask].reset_index(drop=True),
                    )
                    if baseline_val is not None:
                        baseline_val = baseline_val[val_mask].reset_index(drop=True)
            elif strategy == "impute_constant":
                fill_value = self._coerce_fill_value(X_train[column], item.get("imputeValue", 0))
                X_train[column] = self._fill_missing(X_train[column], fill_value)
                if X_val is not None:
                    X_val[column] = self._fill_missing(X_val[column], fill_value)
                fills[column] = fill_value
            elif strategy in ("impute_mean", "impute_median", "impute_mode"):
                if strategy == "impute_mean":
                    fill_value = X_train[column].mean()
                elif strategy == "impute_median":
                    fill_value = X_train[column].median()
                else:
                    mode_values = X_train[column].mode()
                    fill_value = mode_values[0] if not mode_values.empty else None
                X_train[column] = self._fill_missing(X_train[column], fill_value)
                if X_val is not None:
                    X_val[column] = self._fill_missing(X_val[column], fill_value)
                fills[column] = fill_value

        return X_train, y_train, X_val, y_val, baseline_train, baseline_val, fills

    @staticmethod
    def _coerce_fill_value(series: pd.Series, fill_value: Any) -> Any:
        """Match a constant fill value to its column's type.

        The value comes from a text box, so a numeric column often gets "0"
        or "2.5" as a string - filling with that would turn the column into
        mixed text/numbers (object), dropping it out of scaling and outlier
        handling and sending it to one-hot encoding instead.
        """
        if isinstance(fill_value, str) and pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
            try:
                number = float(fill_value.strip())
            except ValueError:
                raise AppException(
                    error_key=ErrorKey.INTERNAL_ERROR,
                    error_detail=(
                        f"Missing-value fill '{fill_value}' for numeric column '{series.name}' "
                        "is not a number"
                    ),
                )
            return int(number) if number.is_integer() and pd.api.types.is_integer_dtype(series) else number
        return fill_value

    @staticmethod
    def _fill_missing(series: pd.Series, fill_value: Any) -> pd.Series:
        """fillna without pandas' "Downcasting object dtype arrays" FutureWarning.

        On an object column, fillna silently downcasts the result (e.g. to
        int) and warns that this will stop in a future version. Opting in to
        the future behavior and inferring the dtype explicitly gives the same
        result today without the warning, and keeps working after pandas
        changes the default.
        """
        try:
            with pd.option_context("future.no_silent_downcasting", True):
                filled = series.fillna(fill_value)
        except (KeyError, AttributeError):
            # pandas < 2.2 has no such option (and doesn't warn either).
            filled = series.fillna(fill_value)
        return filled.infer_objects()

    def _engineer_features(
        self, X_train, X_val, feature_engineering, label_encodings=None, ordinal_encodings=None
    ):
        """
        Create derived features from existing columns.

        Bin edges (bin_numeric), polynomial features and (retired)
        normalize/standardize statistics are computed from X_train only, then
        applied to X_val - never the other way around. custom_expression and polynomial don't fit anything from
        the data (a deterministic per-row formula and a fixed-degree feature
        map, respectively), so leakage isn't a concern for those, but they
        live here too so all feature configuration lives in one place.

        Also returns a list of replay steps - everything inference needs to
        recompute these same derived columns from a raw input row (the fitted
        bin edges / mean+std / PolynomialFeatures transformer, not just the
        config), since without it inference has no way to reconstruct columns
        the model was actually trained on.

        label_encodings/ordinal_encodings are the mappings already applied to
        those columns - a Custom Expression comparing one to text has the text
        translated to its code (see translate_category_literals).
        """
        steps: List[Dict[str, Any]] = []

        for item in feature_engineering:
            strategy = item.get("strategy")
            new_col = item.get("newColumnName")

            if strategy == "custom_expression":
                expression = item.get("expression")
                # DataFrame.eval() only exposes column references and basic
                # arithmetic/comparison operators (via numexpr/Python parser)
                # - no access to builtins or arbitrary Python, unlike eval().
                # Columns are referenced by name; the older df["col"] form is
                # rewritten to that first (see normalize_feature_expression).
                eval_expression = ml_utils.normalize_feature_expression(expression)
                try:
                    # Label/ordinal columns hold codes by now, so size == "High"
                    # would be False on every row - compare against the code.
                    eval_expression = ml_utils.translate_category_literals(
                        eval_expression, label_encodings or {}, ordinal_encodings or {}
                    )
                except ValueError as e:
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=f"Feature engineering '{new_col}': the expression `{expression}` {e}.",
                    ) from e
                try:
                    X_train[new_col] = X_train.eval(eval_expression)
                    if X_val is not None:
                        X_val[new_col] = X_val.eval(eval_expression)
                except Exception as e:
                    # Fail instead of skipping: a skipped feature used to
                    # train a "successful" model silently missing a column
                    # the user configured.
                    raise AppException(
                        error_key=ErrorKey.INTERNAL_ERROR,
                        error_detail=(
                            f"Feature engineering '{new_col}': the expression `{expression}` could not "
                            f"be evaluated ({e}). Reference columns by name, e.g. price * quantity "
                            "(use `backticks` for a name with spaces, e.g. `unit price` * quantity)."
                        ),
                    ) from e
                steps.append({
                    "strategy": "custom_expression",
                    "new_col": new_col,
                    "expression": eval_expression,
                })

            elif strategy == "bin_numeric":
                bin_column = item.get("binColumn")
                num_bins = item.get("numBins")
                bin_strategy = item.get("binStrategy", "uniform")
                if bin_column not in X_train.columns or not pd.api.types.is_numeric_dtype(X_train[bin_column]):
                    logger.warning(f"Skipping bin_numeric for '{new_col}': column '{bin_column}' not found or not numeric")
                    continue
                if bin_strategy == "quantile":
                    # Equal-frequency edges from train percentiles. Heavily
                    # repeated values (e.g. many zeros) collapse duplicate
                    # edges, leaving fewer bins than requested.
                    _, bin_edges = pd.qcut(X_train[bin_column], q=num_bins, retbins=True, duplicates="drop")
                    if len(bin_edges) < 2:
                        logger.warning(f"Skipping bin_numeric for '{new_col}': column '{bin_column}' has too few distinct values for quantile bins")
                        continue
                else:
                    _, bin_edges = pd.cut(X_train[bin_column], bins=num_bins, retbins=True, duplicates="drop")
                X_train[new_col] = pd.cut(
                    X_train[bin_column], bins=bin_edges, labels=False, include_lowest=True
                )
                if X_val is not None:
                    # Clip to the train-derived range first so a val value
                    # outside it still gets binned instead of becoming NaN.
                    clipped = X_val[bin_column].clip(lower=bin_edges[0], upper=bin_edges[-1])
                    X_val[new_col] = pd.cut(clipped, bins=bin_edges, labels=False, include_lowest=True)
                steps.append({
                    "strategy": "bin_numeric",
                    "new_col": new_col,
                    "bin_column": bin_column,
                    "bin_strategy": bin_strategy,
                    "bin_edges": list(bin_edges),
                })

            elif strategy in ("normalize", "standardize"):
                source_columns = [
                    c for c in (item.get("sourceColumns") or [])
                    if c in X_train.columns and pd.api.types.is_numeric_dtype(X_train[c])
                ]
                column_stats: Dict[str, Dict[str, float]] = {}
                for col in source_columns:
                    out_col = new_col if len(source_columns) == 1 else f"{new_col}_{col}"
                    if strategy == "normalize":
                        min_val, max_val = X_train[col].min(), X_train[col].max()
                        if max_val == min_val:
                            continue
                        X_train[out_col] = (X_train[col] - min_val) / (max_val - min_val)
                        if X_val is not None:
                            X_val[out_col] = (X_val[col] - min_val) / (max_val - min_val)
                        column_stats[col] = {"out_col": out_col, "min": float(min_val), "max": float(max_val)}
                    else:
                        mean_val, std_val = X_train[col].mean(), X_train[col].std()
                        if std_val == 0:
                            continue
                        X_train[out_col] = (X_train[col] - mean_val) / std_val
                        if X_val is not None:
                            X_val[out_col] = (X_val[col] - mean_val) / std_val
                        column_stats[col] = {"out_col": out_col, "mean": float(mean_val), "std": float(std_val)}
                if column_stats:
                    steps.append({
                        "strategy": strategy,
                        "new_col": new_col,
                        "column_stats": column_stats,
                    })

            elif strategy == "polynomial":
                poly_columns = [
                    c for c in (item.get("polynomialColumns") or [])
                    if c in X_train.columns and pd.api.types.is_numeric_dtype(X_train[c])
                ]
                if not poly_columns:
                    logger.warning(f"Skipping polynomial for '{new_col}': no valid numeric polynomialColumns")
                    continue
                degree = item.get("polynomialDegree", 2)
                poly = PolynomialFeatures(degree=degree, include_bias=False)
                train_poly = poly.fit_transform(X_train[poly_columns])
                poly_names = poly.get_feature_names_out(poly_columns).tolist()
                # Skip the first len(poly_columns) outputs - those are just the
                # original columns echoed back by PolynomialFeatures, already
                # present in X_train/X_val.
                new_names = [f"{new_col}_{n}" for n in poly_names[len(poly_columns):]]
                new_train_cols = pd.DataFrame(
                    train_poly[:, len(poly_columns):], columns=new_names, index=X_train.index
                )
                X_train = pd.concat([X_train, new_train_cols], axis=1)
                if X_val is not None:
                    val_poly = poly.transform(X_val[poly_columns])
                    new_val_cols = pd.DataFrame(
                        val_poly[:, len(poly_columns):], columns=new_names, index=X_val.index
                    )
                    X_val = pd.concat([X_val, new_val_cols], axis=1)
                steps.append({
                    "strategy": "polynomial",
                    "new_col": new_col,
                    "poly_columns": poly_columns,
                    "poly": poly,
                    "new_names": new_names,
                })

            elif strategy in ml_utils.COLUMN_TRANSFORM_STRATEGY_LABELS:
                X_train, X_val, step = self._apply_column_transform(X_train, X_val, item)
                steps.append(step)

            elif strategy == "datetime_features":
                X_train, X_val, step = self._apply_datetime_features(X_train, X_val, item, label_encodings, ordinal_encodings)
                steps.append(step)

        return X_train, X_val, steps

    @staticmethod
    def _validate_datetime_features_config(item: Dict[str, Any]) -> None:
        """Config checks for Date-Time Features, before any data is loaded."""
        name = item.get("newColumnName")

        def fail(problem: str) -> None:
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=f"Feature engineering '{name}' (Date-Time Features): {problem}",
            )

        if not item.get("datetimeColumn"):
            fail("choose the date/time column")
        parts = item.get("datetimeParts")
        if parts is not None:
            if not isinstance(parts, list) or not parts:
                fail("choose at least one part (e.g. year, month)")
            unknown = [p for p in parts if p not in ml_utils.DATETIME_PARTS]
            if unknown:
                fail(f"unknown part(s) {unknown} - choose from {', '.join(ml_utils.DATETIME_PARTS)}")

    def _apply_datetime_features(self, X_train, X_val, item, label_encodings=None, ordinal_encodings=None):
        """Date-Time Features: calendar parts of one date/time column.

        Nothing is fitted - each part is read from the row's own date - so
        there's no leakage. The parts chosen (all by default) become numeric
        columns <newColumnName>_<part>; "hour" is left out when no training
        value has a time of day. The date/time column itself is removed from
        what the model trains on (one-hot encoding raw timestamps would make a
        column per distinct value), but it is still collected as a raw input
        at inference, where the same parts are recomputed.
        """
        column = item.get("datetimeColumn")
        new_col = item.get("newColumnName")

        def fail(problem: str) -> None:
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=f"Feature engineering '{new_col}' (Date-Time Features): {problem}",
            )

        if column not in X_train.columns:
            fail(f"column '{column}' not found - it must be one of the feature columns")
        if column in (label_encodings or {}) or column in (ordinal_encodings or {}):
            fail(f"column '{column}' has a label or ordinal Categorical Encoding - remove it to use its dates")
        if pd.api.types.is_numeric_dtype(X_train[column]) or pd.api.types.is_bool_dtype(X_train[column]):
            fail(f"column '{column}' holds numbers, not dates or times (e.g. 2024-03-15 or 2024-03-15 14:30)")

        splits = {"training": X_train, "validation": X_val}
        # One day/month order for the whole column (both splits), saved with
        # the step so prediction reads values like 01/02/2024 the same way.
        all_values = pd.concat([split[column] for split in splits.values() if split is not None])
        date_order = ml_utils.numeric_date_order(all_values)
        if date_order["order"] == "mixed":
            fail(
                f"'{column}' mixes day-first and month-first dates, e.g. "
                f"{date_order['day_first_example']!r} (day first) and "
                f"{date_order['month_first_example']!r} (month first) - write them all one way, "
                f"ideally as YYYY-MM-DD"
            )
        if date_order["order"] == "ambiguous":
            fail(
                f"the dates in '{column}' (e.g. 01/02/2024) could be day-first or month-first, and no value "
                f"shows which - write them as YYYY-MM-DD, or include a date with a day over 12"
            )
        day_first = date_order["order"] == "day_first"
        parsed = {
            name: ml_utils.parse_datetime_values(split[column], day_first=day_first).set_axis(split.index)
            for name, split in splits.items() if split is not None
        }
        for name, values in parsed.items():
            unreadable = values.isna()
            if unreadable.any():
                example = splits[name][column][unreadable].iloc[0]
                fail(
                    f"{int(unreadable.sum())} value(s) of '{column}' in the {name} data could not be read "
                    f"as a date/time, e.g. {example!r}"
                )

        parts = list(dict.fromkeys(item.get("datetimeParts") or ml_utils.DATETIME_PARTS))
        if "hour" in parts and not ml_utils.has_time_of_day(parsed["training"]):
            logger.info(f"Date-Time Features '{new_col}': '{column}' has no time of day, so no hour feature")
            parts.remove("hour")
        if not parts:
            fail(f"only the hour was chosen, but the values of '{column}' have no time of day")

        output_columns = [f"{new_col}_{part}" for part in parts]
        kept_columns = [c for c in X_train.columns if c != column]
        clashes = [c for c in output_columns if c in kept_columns]
        if clashes:
            fail(f"output column(s) {clashes} already exist - choose another New Column Name")

        def with_parts(split, dates):
            new = pd.DataFrame(
                {out: ml_utils.datetime_part_values(dates, part) for out, part in zip(output_columns, parts)},
                index=split.index,
            )
            return pd.concat([split[kept_columns], new], axis=1)

        X_train = with_parts(X_train, parsed["training"])
        if X_val is not None:
            X_val = with_parts(X_val, parsed["validation"])

        return X_train, X_val, {
            "strategy": "datetime_features",
            "new_col": new_col,
            "column": column,
            "parts": parts,
            "output_columns": output_columns,
            "day_first": day_first,
        }

    @staticmethod
    def _validate_column_transform_config(item: Dict[str, Any]) -> None:
        """Config checks for log/quantile/power/math/PCA features, before any data is loaded."""
        strategy = item.get("strategy")
        label = ml_utils.COLUMN_TRANSFORM_STRATEGY_LABELS[strategy]
        name = item.get("newColumnName")

        def fail(problem: str) -> None:
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=f"Feature engineering '{name}' ({label}): {problem}",
            )

        columns = item.get("sourceColumns") or []
        if not columns:
            fail("choose at least one column")
        if strategy == "pca":
            if len(set(columns)) < 2:
                fail("choose at least 2 columns to combine")
            components = item.get("pcaComponents", 2)
            is_count = isinstance(components, int) and not isinstance(components, bool)
            is_share = isinstance(components, float) and 0 < components < 1
            if not (is_count and components >= 1) and not is_share:
                fail(
                    "number of components must be a whole number of 1 or more, or a share of "
                    f"variance to keep between 0 and 1 (e.g. 0.95) - got {components!r}"
                )
            if is_count and components > len(set(columns)):
                fail(f"asks for {components} components from only {len(set(columns))} columns")
        if strategy == "math_transform" and item.get("mathFunction") not in ml_utils.MATH_FUNCTIONS:
            fail(
                f"function must be one of {', '.join(ml_utils.MATH_FUNCTIONS)} - got {item.get('mathFunction')!r}"
            )
        if strategy == "power_transform" and item.get("powerMethod", "yeo-johnson") not in ("yeo-johnson", "box-cox"):
            fail(f"method must be 'yeo-johnson' or 'box-cox' - got {item.get('powerMethod')!r}")
        if strategy == "quantile_transform":
            if item.get("quantileOutputDistribution", "uniform") not in ("uniform", "normal"):
                fail(
                    "output distribution must be 'uniform' or 'normal' - "
                    f"got {item.get('quantileOutputDistribution')!r}"
                )
            n_quantiles = item.get("nQuantiles", 1000)
            if not isinstance(n_quantiles, int) or isinstance(n_quantiles, bool) or n_quantiles < 2:
                fail(f"number of quantiles must be a whole number of 2 or more - got {n_quantiles!r}")

    def _apply_column_transform(self, X_train, X_val, item):
        """Log Transform, Quantile Transformer, Power Transformer, Math
        Function (sin, cos, sqrt, ...) or PCA on numeric source columns.

        Anything fitted (quantiles, power lambdas, PCA components and the
        optional pre-PCA scaling) is fit on X_train only and applied to
        X_val. Missing values were already filled before feature
        engineering; empty or infinite values here can only come from an
        earlier feature step (e.g. a division by zero), and fail clearly
        instead of erroring inside scikit-learn.

        Output: one new column per source (named newColumnName for a single
        source, newColumnName_<source> for several), or newColumnName_1..k
        for PCA. replaceSourceColumns (default: on for PCA, off otherwise)
        removes the source columns from what the model is trained on - they
        are still collected as raw inputs at inference, since the transform
        needs them.
        """
        strategy = item["strategy"]
        label = ml_utils.COLUMN_TRANSFORM_STRATEGY_LABELS[strategy]
        new_col = item.get("newColumnName")
        columns = list(dict.fromkeys(item.get("sourceColumns") or []))
        power_method = item.get("powerMethod", "yeo-johnson")
        math_function = item.get("mathFunction") if strategy == "math_transform" else None

        def fail(problem: str) -> None:
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=f"Feature engineering '{new_col}' ({label}): {problem}",
            )

        not_found = [c for c in columns if c not in X_train.columns]
        if not_found:
            fail(
                f"column(s) {not_found} not found - they must be feature columns, or created by "
                "an earlier feature engineering step"
            )
        not_numeric = [
            c for c in columns
            if not pd.api.types.is_numeric_dtype(X_train[c]) or pd.api.types.is_bool_dtype(X_train[c])
        ]
        if not_numeric:
            fail(f"needs numeric columns, but {not_numeric} are not numeric")

        splits = {"training": X_train, "validation": X_val}
        matrices = {
            name: split[columns].astype(float).to_numpy()
            for name, split in splits.items() if split is not None
        }
        for name, values in matrices.items():
            problem = ml_utils.column_transform_value_problem(strategy, values, columns, power_method, math_function)
            if problem:
                if problem.startswith("empty or infinite"):
                    problem = (
                        f"{problem} in the {name} data. Missing values are filled before feature "
                        "engineering, so these come from an earlier feature engineering step "
                        "(e.g. a division by zero)"
                    )
                else:
                    problem = f"{problem} (in the {name} data)"
                fail(problem)

        train_values = matrices["training"]
        transformer = None
        extra: Dict[str, Any] = {}
        if strategy == "quantile_transform":
            transformer = QuantileTransformer(
                n_quantiles=min(item.get("nQuantiles", 1000), len(train_values)),
                output_distribution=item.get("quantileOutputDistribution", "uniform"),
                random_state=0,
            ).fit(train_values)
        elif strategy == "power_transform":
            # standardize=False: Scaling Method already standardizes numeric
            # features afterwards; doing it here too would scale twice.
            transformer = PowerTransformer(method=power_method, standardize=False).fit(train_values)
        elif strategy == "pca":
            components = item.get("pcaComponents", 2)
            if isinstance(components, int) and components > min(len(columns), len(train_values)):
                fail(f"asks for {components} components, but there are only {len(train_values)} training rows")
            pipeline_steps = [("scale", StandardScaler())] if item.get("pcaStandardize", True) else []
            pipeline_steps.append(("pca", PCA(n_components=components, random_state=0)))
            transformer = Pipeline(pipeline_steps).fit(train_values)
            extra["explained_variance_ratio"] = [
                float(v) for v in transformer.named_steps["pca"].explained_variance_ratio_
            ]

        transformed = {
            name: ml_utils.apply_column_transform(strategy, transformer, values, math_function)
            for name, values in matrices.items()
        }
        if strategy == "math_transform":
            for name, values in transformed.items():
                problem = ml_utils.column_transform_output_problem(values, columns)
                if problem:
                    fail(f"{problem} (in the {name} data)")
        if strategy == "pca":
            output_columns = [f"{new_col}_{i + 1}" for i in range(transformed["training"].shape[1])]
        elif len(columns) == 1:
            output_columns = [new_col]
        else:
            output_columns = [f"{new_col}_{c}" for c in columns]

        replace = bool(item.get("replaceSourceColumns", strategy == "pca"))
        kept_columns = [c for c in X_train.columns if not (replace and c in columns)]
        clashes = [c for c in output_columns if c in kept_columns]
        if clashes:
            fail(f"output column(s) {clashes} already exist - choose another New Column Name")

        def with_outputs(split, values):
            base = split[kept_columns]
            new = pd.DataFrame(values, columns=output_columns, index=split.index)
            return pd.concat([base, new], axis=1)

        X_train = with_outputs(X_train, transformed["training"])
        if X_val is not None:
            X_val = with_outputs(X_val, transformed["validation"])

        return X_train, X_val, {
            "strategy": strategy,
            "new_col": new_col,
            "columns": columns,
            "output_columns": output_columns,
            "transformer": transformer,
            "power_method": power_method if strategy == "power_transform" else None,
            "math_function": math_function,
            "replace_source_columns": replace,
            **extra,
        }

    def _is_classification_task(self, y: pd.Series, model_type: str, task_type: str = "auto") -> bool:
        """
        Determine if this is a classification or regression task.

        Args:
            y: Target variable series
            model_type: Type of model
            task_type: User-selected override - "auto", "classification", or
                       "regression". Ignored for model types that only support
                       one task (validated against those before this is called).

        Returns:
            True if classification, False if regression
        """
        # Some models are inherently classification or regression, regardless
        # of task_type (a conflicting override is rejected earlier in process()).
        if model_type in ml_utils._CLASSIFICATION_ONLY_MODEL_TYPES:
            return True
        # Ridge/Lasso/Elastic Net are regressors too: treating them as
        # classification would fit a regressor on class codes and fail at
        # inference on its decimal predictions.
        if model_type in ml_utils._REGRESSION_ONLY_MODEL_TYPES:
            return False

        # An explicit user selection takes priority over inference.
        if task_type == "classification":
            return True
        if task_type == "regression":
            return False

        # "auto": infer from the target variable
        return ml_utils.is_classification_task(y, model_type)

    def _fit_scaler(self, method: str):
        """Return a fresh, unfitted scaler instance for the given method."""
        return {
            "standard": StandardScaler(),
            "minmax": MinMaxScaler(),
            "maxabs": MaxAbsScaler(),
            "robust": RobustScaler(),
        }[method]

    def _resolve_auto_scaling_method(
        self, model_type: str, X_train: pd.DataFrame, numeric_columns: list
    ) -> str:
        """
        Resolve "auto" feature scaling to a concrete method based on model type
        and the training data's outlier profile.

        Tree-based models are scale-invariant, so scaling is skipped for them.
        Other (distance- or gradient-sensitive) models get Robust scaling when
        the training data has significant outliers, otherwise Standard.
        """
        if model_type in TREE_BASED_MODEL_TYPES:
            return "none"
        return "robust" if self._has_significant_outliers(X_train, numeric_columns) else "standard"

    def _has_significant_outliers(
        self, X_train: pd.DataFrame, numeric_columns: list, threshold: float = 0.05
    ) -> bool:
        """
        True when more than `threshold` fraction of numeric feature values fall
        outside the IQR fence [Q1 - 1.5*IQR, Q3 + 1.5*IQR].
        """
        numeric_df = X_train[numeric_columns]
        q1 = numeric_df.quantile(0.25)
        q3 = numeric_df.quantile(0.75)
        iqr = q3 - q1
        is_outlier = (numeric_df < q1 - 1.5 * iqr) | (numeric_df > q3 + 1.5 * iqr)
        return bool(is_outlier.to_numpy().mean() > threshold) if is_outlier.size else False

    async def _train_model(
        self,
        model_type: str,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        X_val: Optional[pd.DataFrame],
        y_val: Optional[pd.Series],
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """
        Train a model based on the model type.

        Args:
            model_type: Type of model to train
            X_train: Training features
            y_train: Training target
            X_val: Optional validation features
            y_val: Optional validation target
            is_classification: Whether this is a classification task
            model_parameters: Model-specific parameters

        Returns:
            Trained model
        """
        logger.info(f"Training {model_type} model (classification={is_classification})")
        model_parameters = model_registry.cap_estimator_threads(
            model_type, model_parameters, hpo_module.training_cores()
        )
        return await asyncio.to_thread(
            self._run_with_core_limit,
            self._fit_model,
            model_type,
            X_train,
            y_train,
            X_val,
            y_val,
            is_classification,
            model_parameters,
        )

    @staticmethod
    def _run_with_core_limit(fit, *args, **kwargs):
        """Run fit (in a worker thread) as a tracked fit, under the native thread limit.

        The native (BLAS, OpenMP) limit is process-wide, so it is only set in
        a background training job, which has its worker process to itself.
        Elsewhere (the API process) the estimator thread caps and the
        cross-validation worker caps still apply.
        """
        with training_progress.fitting():
            if not training_progress.in_training_job():
                return fit(*args, **kwargs)
            with hpo_module.native_thread_limit():
                return fit(*args, **kwargs)

    def _fit_model(
        self,
        model_type: str,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        X_val: Optional[pd.DataFrame],
        y_val: Optional[pd.Series],
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Fit one model with fixed parameters (runs in a worker thread)."""
        if model_type == "xgboost":
            return self._train_xgboost(X_train, y_train, X_val, y_val, is_classification, model_parameters)
        elif model_type == "lightgbm":
            return self._train_lightgbm(X_train, y_train, X_val, y_val, is_classification, model_parameters)
        elif model_type == "catboost":
            return self._train_catboost(X_train, y_train, X_val, y_val, is_classification, model_parameters)
        elif model_type == "random_forest":
            return self._train_random_forest(X_train, y_train, is_classification, model_parameters)
        elif model_type == "extra_trees":
            return self._train_extra_trees(X_train, y_train, is_classification, model_parameters)
        elif model_type == "gradient_boosting":
            return self._train_gradient_boosting(X_train, y_train, is_classification, model_parameters)
        elif model_type == "decision_tree":
            return self._train_decision_tree(X_train, y_train, is_classification, model_parameters)
        elif model_type == "linear_regression":
            return self._train_linear_regression(X_train, y_train, model_parameters)
        elif model_type == "ridge_regression":
            return self._train_ridge_regression(X_train, y_train, model_parameters)
        elif model_type == "lasso_regression":
            return self._train_lasso_regression(X_train, y_train, model_parameters)
        elif model_type == "elastic_net":
            return self._train_elastic_net(X_train, y_train, model_parameters)
        elif model_type == "logistic_regression":
            return self._train_logistic_regression(X_train, y_train, model_parameters)
        elif model_type == "svm":
            return self._train_svm(X_train, y_train, is_classification, model_parameters)
        elif model_type == "knn":
            return self._train_knn(X_train, y_train, is_classification, model_parameters)
        elif model_type == "neural_network":
            return self._train_neural_network(X_train, y_train, is_classification, model_parameters)
        else:
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=f"Unsupported model type: {model_type}",
            )

    def _train_xgboost(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        X_val: Optional[pd.DataFrame],
        y_val: Optional[pd.Series],
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train an XGBoost model."""
        default_params = {
            "n_estimators": 100,
            "max_depth": 6,
            "learning_rate": 0.1,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = xgb.XGBClassifier(**params)
        else:
            model = xgb.XGBRegressor(**params)

        if X_val is not None and y_val is not None:
            model.fit(
                X_train, y_train,
                eval_set=[(X_val, y_val)],
                verbose=False
            )
        else:
            model.fit(X_train, y_train)

        return model

    def _train_lightgbm(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        X_val: Optional[pd.DataFrame],
        y_val: Optional[pd.Series],
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a LightGBM model."""
        default_params = {
            "n_estimators": 100,
            "max_depth": -1,
            "learning_rate": 0.1,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = lgb.LGBMClassifier(**params)
        else:
            model = lgb.LGBMRegressor(**params)

        if X_val is not None and y_val is not None:
            model.fit(X_train, y_train, eval_set=[(X_val, y_val)])
        else:
            model.fit(X_train, y_train)

        return model

    def _train_catboost(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        X_val: Optional[pd.DataFrame],
        y_val: Optional[pd.Series],
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a CatBoost model."""
        default_params = {
            "iterations": 100,
            "depth": 6,
            "learning_rate": 0.1,
            "random_state": 42,
            "verbose": False,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = CatBoostClassifier(**params)
        else:
            model = CatBoostRegressor(**params)

        if X_val is not None and y_val is not None:
            model.fit(X_train, y_train, eval_set=(X_val, y_val))
        else:
            model.fit(X_train, y_train)

        return model

    def _train_random_forest(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a Random Forest model."""
        default_params = {
            "n_estimators": 100,
            "max_depth": None,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = RandomForestClassifier(**params)
        else:
            model = RandomForestRegressor(**params)

        model.fit(X_train, y_train)
        return model

    def _train_extra_trees(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train an Extra Trees model."""
        default_params = {
            "n_estimators": 100,
            "max_depth": None,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = ExtraTreesClassifier(**params)
        else:
            model = ExtraTreesRegressor(**params)

        model.fit(X_train, y_train)
        return model

    def _train_gradient_boosting(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a (sklearn) Gradient Boosting model."""
        default_params = {
            "n_estimators": 100,
            "max_depth": 3,
            "learning_rate": 0.1,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = GradientBoostingClassifier(**params)
        else:
            model = GradientBoostingRegressor(**params)

        model.fit(X_train, y_train)
        return model

    def _train_decision_tree(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a Decision Tree model."""
        default_params = {
            "max_depth": None,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = DecisionTreeClassifier(**params)
        else:
            model = DecisionTreeRegressor(**params)

        model.fit(X_train, y_train)
        return model

    def _train_linear_regression(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        model_parameters: Dict[str, Any],
    ):
        """Train a Linear Regression model."""
        params = {**model_parameters}
        model = LinearRegression(**params)
        model.fit(X_train, y_train)
        return model

    def _train_ridge_regression(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        model_parameters: Dict[str, Any],
    ):
        """Train a Ridge Regression model."""
        default_params = {
            "alpha": 1.0,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}
        model = Ridge(**params)
        model.fit(X_train, y_train)
        return model

    def _train_lasso_regression(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        model_parameters: Dict[str, Any],
    ):
        """Train a Lasso Regression model."""
        default_params = {
            "alpha": 1.0,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}
        model = Lasso(**params)
        model.fit(X_train, y_train)
        return model

    def _train_elastic_net(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        model_parameters: Dict[str, Any],
    ):
        """Train an Elastic Net model."""
        default_params = {
            "alpha": 1.0,
            "l1_ratio": 0.5,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}
        model = ElasticNet(**params)
        model.fit(X_train, y_train)
        return model

    def _train_svm(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a Support Vector Machine model."""
        default_params = {
            "kernel": "rbf",
            "C": 1.0,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = SVC(**params)
        else:
            model = SVR(**params)

        model.fit(X_train, y_train)
        return model

    def _train_knn(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a K-Nearest Neighbors model."""
        default_params = {
            "n_neighbors": 5,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = KNeighborsClassifier(**params)
        else:
            model = KNeighborsRegressor(**params)

        model.fit(X_train, y_train)
        return model

    def _train_logistic_regression(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        model_parameters: Dict[str, Any],
    ):
        """Train a Logistic Regression model."""
        default_params = {
            "max_iter": 1000,
            "random_state": 42,
        }
        params = {**default_params, **model_parameters}
        model = LogisticRegression(**params)
        model.fit(X_train, y_train)
        return model

    def _train_neural_network(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        is_classification: bool,
        model_parameters: Dict[str, Any],
    ):
        """Train a Neural Network (MLP) model."""
        default_params = {
            "hidden_layer_sizes": (100,),
            "max_iter": 500,
            "random_state": 42,
            "early_stopping": True,
            "validation_fraction": 0.1,
        }
        params = {**default_params, **model_parameters}

        if is_classification:
            model = MLPClassifier(**params)
        else:
            model = MLPRegressor(**params)

        model.fit(X_train, y_train)
        return model

    @staticmethod
    def _outside_split_gap(
        row_dates: pd.Series, train_index: pd.Index, val_index: pd.Index, gap_days: float
    ) -> Optional[np.ndarray]:
        """Which training rows are dated before the gap that ends at the first
        validation date; None when the validation rows have no date."""
        validation_start = pd.to_datetime(row_dates.reindex(val_index), errors="coerce").min()
        if pd.isna(validation_start):
            return None
        cutoff = validation_start - pd.Timedelta(days=gap_days)
        train_dates = pd.to_datetime(row_dates.reindex(train_index), errors="coerce")
        # A training row without a date is kept: it was never in the gap.
        return (train_dates.isna() | (train_dates < cutoff)).to_numpy()

    def _evaluate_model(
        self, model, X_val: pd.DataFrame, y_val: pd.Series, is_classification: bool,
        reconstruct_baseline: Optional[pd.Series] = None,
    ) -> Dict[str, Any]:
        """
        Evaluate model performance on validation data.

        Args:
            model: Trained model
            X_val: Validation features
            y_val: Validation target. When reconstruct_baseline is given, this
                        must be the real-unit target (not the ratio the model
                        was actually fit on).
            is_classification: Whether this is a classification task
            reconstruct_baseline: If the model was fit on a ratio target
                        (targetTransform), the per-row baseline to multiply
                        predictions by before scoring, so metrics land in the
                        target's real units instead of ratio units.

        Returns:
            Dictionary with evaluation metrics
        """
        y_pred = model.predict(X_val)
        if reconstruct_baseline is not None:
            y_pred = y_pred * reconstruct_baseline.values
        # Kept for the quality gate (GEN-86), which compares them with the live
        # version's on the rows the live version can score.
        self._validation_predictions = np.asarray(y_pred)

        # The same scoring as the baseline's, so the two compare exactly.
        return baselines.score_predictions(y_val, y_pred, is_classification)

    async def _save_model(
        self,
        model: Any,
        name: str,
        thread_id: str,
        metadata: Dict[str, Any],
        model_type: str = "",
    ) -> Dict[str, Any]:
        """
        Save trained model to a .pkl file.

        Args:
            model: Trained model object
            name: Model name
            thread_id: Thread ID for directory organization

        Returns:
            Dictionary with:
                - model_file_path: Path to saved .pkl file
        """
        try:
            # Create models directory within the project's data volume
            models_dir = DATA_VOLUME / "ml_models" / thread_id
            models_dir.mkdir(parents=True, exist_ok=True)
            # The file's format (model + metadata), read by the model manager;
            # not the model's version, which registration assigns.
            payload_format = "v2.0"

            # Named after the model, the node and its type (GEN-88), not the
            # node's name alone for every model.
            file_path = models_dir / model_file_name(self._model_file_label(name), model_type, name)

            # Save model + metadata using pickle
            payload = {"model": model, "metadata": metadata, "version": payload_format}
            with open(file_path, "wb") as f:

                pickle.dump(payload, f)

            logger.info(f"Saved model to: {file_path}")
            return {"model_file_path": str(file_path)}

        except Exception as e:
            logger.error(f"Error saving model: {str(e)}", exc_info=True)
            raise AppException(
                error_key=ErrorKey.INTERNAL_ERROR,
                error_detail=f"Failed to save model: {str(e)}",
            ) from e

    @staticmethod
    def _stored_metrics(
        metrics: Dict[str, Any], baseline_result: Optional[Dict[str, Any]], scoring: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """The scores kept on the version: the metrics, the baseline scored next
        to them, and how they were made."""
        stored: Dict[str, Any] = dict(metrics)
        if baseline_result:
            stored["baseline"] = baseline_result
        if metrics and scoring:
            stored["scoring"] = scoring
        return stored

    def _remember_version(self, version: Any) -> None:
        """Keep the version registration recorded, for the node's output."""
        number = getattr(version, "version_number", None)
        if isinstance(number, int):
            self._registered_version = {
                "version_id": str(version.id),
                "version_number": number,
                "version_stage": "candidate" if getattr(version, "stage", None) == "candidate" else "retired",
            }

    async def _remember_active_version(self, ml_service: Any, model: Any) -> None:
        """Keep the model's Active version (the one this run just recorded)."""
        versions = getattr(ml_service, "versions", None)
        active_id = getattr(model, "active_version_id", None)
        if versions is None or active_id is None:
            return
        try:
            self._remember_version(await versions.get_version(model.id, active_id))
        except Exception as e:  # the output only loses the version label
            logger.warning(f"Could not read the version just registered: {e}")
            return
        if self._registered_version:
            self._registered_version["version_stage"] = "active"

    def _registered_version_output(self) -> dict:
        """The version fields of the node's output: model_version is "v<n>", or
        None when no version was registered."""
        version = getattr(self, "_registered_version", None)
        if not version:
            return {"model_version": None}
        return {"model_version": f"v{version['version_number']}", **version}

    def _node_marker(self) -> str:
        # Old pods and models from before the owner columns still match on this text.
        return f"[train-model-node:{self.node_id}]"

    @staticmethod
    def _columns_used(target_column: str, feature_columns: List[str], config: Dict[str, Any]) -> List[str]:
        """The data's columns this training reads."""
        columns = [*feature_columns, target_column, data_checks.date_column_for(config)]
        if config.get("splitMethod") == "time_based":
            columns.append(config.get("groupColumn"))
        columns.append((config.get("targetTransform") or {}).get("baselineColumn"))
        return [c for c in dict.fromkeys(columns) if c]

    def _pipeline_run_id(self) -> Optional[UUID]:
        return coerce_uuid((self.state.initial_values or {}).get("pipeline_run_id"))

    def _model_file_label(self, node_name: str) -> str:
        """The name the model's file starts with: the registered model a
        pipeline run trains, else the Train Model node's name."""
        model_name = (self.state.initial_values or {}).get("model_name") if self.state else None
        return str(model_name or node_name or "model")

    def _trained_by(self) -> Optional[tuple[UUID, str]]:
        config = self.state.workflow.get("config") or {}
        workflow_id = coerce_uuid(config.get(SAVED_WORKFLOW_ID_KEY) or config.get("id"))
        if workflow_id is None:
            return None
        return workflow_id, self.node_id

    async def _model_for_name(
        self, ml_service: Any, name: str, target_column: str
    ) -> tuple[Optional[Any], Optional[str]]:
        from app.dependencies.injector import injector
        from app.services.workflow import WorkflowService

        by_name = await ml_service.get_by_name(name)
        if by_name is None:
            return None, None
        taken = (
            f"A model named '{name}' already exists and was not trained by this node in this "
            "workflow, so it was left unchanged. Rename this node to train its own model."
        )
        trained_by = self._trained_by()
        if trained_by is None:
            return None, taken
        workflow_id, node_id = trained_by
        if by_name.trained_by_node_id is not None:
            owned = by_name.trained_by_node_id == node_id and await injector.get(
                WorkflowService
            ).same_lineage(workflow_id, by_name.trained_by_workflow_id)
            return (by_name, None) if owned else (None, taken)
        if self._node_marker() in (by_name.description or ""):
            if await injector.get(WorkflowService).node_in_another_lineage(workflow_id, node_id, name):
                return None, (
                    "Another workflow has a copy of this node with the same name, so the model "
                    f"'{name}' was left unchanged. Rename this node, or the node in the copy, to "
                    "train separate models."
                )
            return by_name, None
        if adopts_legacy_test_model(by_name, self.state.workflow_id, target_column):
            return by_name, None
        return None, taken

    async def _name_refusal(self, name: str, target_column: str) -> Optional[str]:
        try:
            from app.dependencies.injector import injector
            from app.services.ml_models import MLModelsService

            _, refusal = await self._model_for_name(injector.get(MLModelsService), name, target_column)
        except Exception as e:
            logger.warning(f"Could not check the model name '{name}' before training: {e}")
            return None
        return refusal

    async def _target_model_type_mismatch(
        self, target_model_id: Optional[str], model_type: str
    ) -> Optional[str]:
        """
        Message explaining why this pipeline run can't train for its model, or None.

        Only a pipeline run names a target model. A lookup failure isn't
        treated as a mismatch: registration falls back to the name lookup for
        a missing model, as before.
        """
        if not target_model_id:
            return None
        try:
            from app.dependencies.injector import injector
            from app.services.ml_models import MLModelsService, model_type_mismatch_message

            model = await injector.get(MLModelsService).get_by_id(UUID(str(target_model_id)))
        except Exception as e:
            logger.warning(
                f"Could not check pipeline target model {target_model_id} before training: {e}"
            )
            return None
        if model is None:
            return None
        return model_type_mismatch_message(model.name, model.model_type, model_type)

    async def _run_quality_gate(
        self,
        *,
        target_model_id: str,
        model_type: str,
        feature_columns: List[str],
        target_column: str,
        target_transform: Optional[dict],
        is_classification: bool,
        metrics: Dict[str, Any],
        baseline_result: Optional[Dict[str, Any]],
        df: pd.DataFrame,
        val_row_ids: Optional[np.ndarray],
        y_val: Optional[pd.Series],
        target_classes: Optional[List[Any]],
        score_baseline: Optional[Callable[[Dict[str, Any], np.ndarray], Optional[Dict[str, Any]]]] = None,
        training_rows_record: Optional[Dict[str, Any]] = None,
        row_key_columns: Sequence[str] = (),
        row_dates: Optional[pd.Series] = None,
        date_column: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Decide whether this scheduled run's candidate goes live (GEN-86, item 1.5),
        or None when the model has no Active version to compare it with.

        The live version is scored again on this run's validation rows, from
        their raw values, the way Inference scores it, so the candidate, the
        live version and the baseline are compared on the same rows, without
        those either version was trained on. It is scored only when the inputs
        didn't change: otherwise the run is not promoted anyway. Never raises:
        what can't be checked keeps the live version.
        """
        rows = int(len(val_row_ids)) if val_row_ids is not None else 0
        has_live_version: Optional[bool] = None
        live = None
        decide_args = dict(
            is_classification=is_classification,
            candidate_metrics=metrics,
            baseline_metrics=baseline_result,
            rows=rows,
            min_rows=settings.ML_PROMOTION_MIN_VALIDATION_ROWS,
            min_improvement=(
                settings.ML_PROMOTION_MIN_ACCURACY_GAIN
                if is_classification
                else settings.ML_PROMOTION_MIN_RMSE_IMPROVEMENT
            ),
        )
        try:
            from app.dependencies.injector import injector
            from app.services.ml_models import _RATIO_BASELINE_PARAM, MLModelsService

            ml_service = injector.get(MLModelsService)
            live = await ml_service.get_by_id(UUID(str(target_model_id)))
            has_live_version = getattr(live, "active_version_id", None) is not None
            if not has_live_version:
                # Nothing is live: the run's version goes Active as any first run's.
                return None
            baseline_column = target_transform.get("baselineColumn") if target_transform else None
            inputs_changed = (
                gate.changed_inputs(
                    gate.model_inputs(
                        live.model_type,
                        live.features,
                        live.target_variable,
                        (live.inference_params or {}).get(_RATIO_BASELINE_PARAM),
                    ),
                    gate.model_inputs(model_type, feature_columns, target_column, baseline_column),
                )
                if has_live_version
                else []
            )
            live_metrics, live_error = None, None
            candidate_live_metrics, skipped_rows = None, 0
            unseen_rows: Optional[int] = None
            different_rows: Optional[int] = None
            different_scored_rows: Optional[int] = None
            unseen_hashes: Optional[np.ndarray] = None
            unseen: Optional[np.ndarray] = None
            if not inputs_changed and rows and y_val is not None:
                unseen, unseen_hashes, live_error = await self._rows_not_trained_on(
                    live, ml_service, training_rows_record, df, val_row_ids, row_key_columns, row_dates, date_column
                )
                if unseen is not None:
                    unseen_rows, different_rows = int(unseen.sum()), len(np.unique(unseen_hashes))
            if unseen is not None and unseen_rows and different_rows >= decide_args["min_rows"]:
                to_label = (
                    (lambda codes: [target_classes[int(code)] for code in codes])
                    if is_classification and target_classes is not None
                    else (lambda values: list(values))
                )
                candidate_predictions = getattr(self, "_validation_predictions", None)
                if candidate_predictions is not None:
                    candidate_predictions = (
                        np.asarray(candidate_predictions)[unseen] if len(candidate_predictions) == rows else None
                    )
                y_unseen = np.asarray(y_val)[unseen]
                if unseen_rows < rows:
                    decide_args["candidate_metrics"], decide_args["baseline_metrics"] = None, None
                    if candidate_predictions is not None and score_baseline is not None:
                        own = baselines.score_predictions(y_unseen, candidate_predictions, is_classification)
                        decide_args["candidate_metrics"] = own
                        decide_args["baseline_metrics"] = await asyncio.to_thread(score_baseline, own, unseen)
                live_predictions, live_error = await self._live_predictions(
                    target_model_id,
                    df,
                    val_row_ids[unseen],
                    # A ratio baseline column can also be a feature: send it once.
                    list(dict.fromkeys(feature_columns + ([baseline_column] if baseline_column else []))),
                )
                if live_predictions is not None:
                    try:
                        scored = gate.score_on_live_rows(
                            live_predictions,
                            to_label(y_unseen),
                            to_label(candidate_predictions) if candidate_predictions is not None else None,
                            is_classification,
                        )
                    except (TypeError, ValueError, IndexError) as e:
                        live_error = f"its predictions could not be scored ({type(e).__name__})"
                    else:
                        live_metrics, skipped_rows = scored["live"], scored["skipped"]
                        different_scored_rows = len(np.unique(unseen_hashes[scored["rows"]]))
                        candidate_live_metrics = scored["candidate"]
                        if skipped_rows and candidate_live_metrics is None and live_metrics is not None:
                            live_error = "the candidate's predictions were not kept to compare on the same rows"
                            live_metrics = None
            result = gate.decide(
                **decide_args,
                has_live_version=has_live_version,
                inputs_changed=inputs_changed,
                live_metrics=live_metrics,
                live_error=live_error,
                candidate_live_metrics=candidate_live_metrics,
                skipped_rows=skipped_rows,
                unseen_rows=unseen_rows,
                different_rows=different_rows,
                different_scored_rows=different_scored_rows,
            )
            # The version the candidate was compared with: the task promotes it
            # only if that version is still the live one.
            result["live_version_id"] = str(live.active_version_id)
            return result
        except Exception as e:
            logger.warning(f"Quality gate could not check the run: {e}", exc_info=True)
            if not has_live_version:
                # The model couldn't be read: whether anything is live is
                # unknown, so the run isn't gated rather than reported as kept.
                return None
            result = gate.decide(
                **decide_args,
                has_live_version=True,
                live_error=f"the check failed ({type(e).__name__})",
            )
            result["live_version_id"] = str(getattr(live, "active_version_id", "") or "") or None
            return result

    async def _rows_not_trained_on(
        self,
        live: Any,
        ml_service: Any,
        own_record: Optional[Dict[str, Any]],
        df: pd.DataFrame,
        row_ids: np.ndarray,
        columns: Sequence[str],
        row_dates: Optional[pd.Series],
        date_column: Optional[str],
    ) -> tuple[Optional[np.ndarray], Optional[np.ndarray], Optional[str]]:
        """Which of these rows neither the live version nor this model was trained
        on and their hashes, or None and why that can't be told.

        A validation row this model wasn't given can still equal one it was
        (repeated rows), so its own record is checked too.
        """
        from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import _model_record
        from app.services.ml_model_manager import get_ml_model_manager, local_model_file

        live = _model_record(live)
        if await local_model_file(live, ml_service) is None:
            return None, None, "its model file was not found"
        payload = await get_ml_model_manager().get_model(
            model_id=live.id, pkl_file=live.pkl_file, pkl_file_id=live.pkl_file_id, updated_at=live.updated_at
        )
        metadata = payload.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        hashes = await asyncio.to_thread(training_rows.row_hashes, df, row_ids, columns)
        by_live = training_rows.trained_on(metadata.get(training_rows.RECORD_KEY), hashes, columns)
        if by_live is None:
            by_live = training_rows.dated_by_the_end_of_training(metadata, date_column, row_dates, row_ids)
        by_this = training_rows.trained_on(own_record, hashes, columns)
        if by_live is None:
            return None, None, (
                "there is no usable record of which rows it was trained on. Promote a run by hand once, "
                "and later runs can be checked"
            )
        if by_this is None:
            return None, None, "the rows this run was trained on could not be recorded"
        unseen = ~(by_live | by_this)
        return unseen, hashes[unseen], None

    async def _live_predictions(
        self,
        model_id: str,
        df: pd.DataFrame,
        row_ids: np.ndarray,
        columns: List[str],
    ) -> tuple[Optional[List[Any]], Optional[str]]:
        """The live version's prediction for each row (None for a row Inference
        rejected), or why it couldn't predict at all.

        All rows go in one call. If Inference rejects the batch (say, one row
        has a category the live version never saw), the rows are sent one by
        one, so one value doesn't decide the outcome. Reasons are generic: the
        details, which can hold data values, stay in the log.
        """
        from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import MLModelInferenceNode

        missing = [column for column in columns if column not in df.columns]
        if missing:
            return None, f"the data has no {', '.join(missing)} column"
        inference = MLModelInferenceNode(f"{self.node_id}-quality-gate", {}, self.state)

        async def predict(ids: np.ndarray) -> List[Any]:
            output = await inference.process(
                {
                    "modelId": str(model_id),
                    "inferenceInputs": gate.validation_inputs(df, ids, columns),
                }
            )
            predictions = output.get("prediction") or []
            if len(predictions) != len(ids):
                raise ValueError(f"{len(predictions)} predictions for {len(ids)} rows")
            return list(predictions)

        try:
            return await predict(row_ids), None
        except AppException as e:
            # The detail can hold data values: debug only.
            logger.debug(f"Quality gate: Inference rejected the batch: {e.error_detail}")
            if e.error_key != ErrorKey.ML_INFERENCE_INPUT_INVALID or len(row_ids) > MAX_ROW_BY_ROW_SCORING:
                logger.info(f"Quality gate: the live version could not score the rows ({e.error_key.value})")
                return None, f"Inference could not score its rows ({e.error_key.value})"
            logger.info("Quality gate: Inference rejected some rows; scoring the live version row by row")
        except ValueError as e:
            return None, f"it returned {e}"
        predictions: List[Any] = []
        for row_id in row_ids:
            try:
                predictions.extend(await predict(np.asarray([row_id])))
            except AppException as e:
                logger.debug(f"Quality gate: the live version rejected row {row_id}: {e.error_detail}")
                predictions.append(None)
            except ValueError as e:
                return None, f"it returned {e}"
        return predictions, None

    async def _register_trained_model(
        self,
        name: str,
        model_type: str,
        feature_columns: list,
        target_column: str,
        local_pkl_path: str,
        training_metrics: Optional[Dict[str, Any]] = None,
        target_model_id: Optional[str] = None,
        target_transform: Optional[dict] = None,
        categorical_feature_contracts: Optional[Dict[str, Any]] = None,
        recipe: Optional[Dict[str, Any]] = None,
    ) -> tuple[Optional[str], Optional[str], Optional[str], List[str]]:
        """
        Upload the trained .pkl through the file manager and create/update the
        matching ``ml_models`` row, so an ML Model Inference node can find it
        immediately after training (via ``pkl_file_id``) instead of only a
        local path on disk that other containers/processes can't see.

        Which version goes Active:
            - A new model, or one with no Active version yet: this file.
            - A retrain in an ML Model Pipeline run: a candidate, whatever the
              ML redesign switch says; Promote on the run makes it Active.
            - Any other retrain (Agent Studio, API, Workflow schedule), found
              by name or given ``model_id``: a candidate with the
              ``workflow.mlRedesign`` switch on (Promote on the version). With
              it off, it goes Active at once, as before versions: there is no
              versions list or Promote to review it with.

        Args:
            local_pkl_path: Local path to the freshly fit model to upload.
            training_metrics: Validation metrics calculated for this training
                run. The new file replaces the model's, so ``None`` and an empty
                dictionary both record that it has no validation metrics.
            target_model_id: When set (an ML Model Pipeline run targets a
                specific model), the run is kept as a candidate version of that
                model, which goes Active only when the run is promoted. Otherwise
                falls back to looking the model up by ``name`` — which is
                usually just the node's generic display label ("Train
                Model") for ad-hoc/test-node runs with no pipeline context.
            go_live: False when the quality gate kept the live version (GEN-86):
                the pipeline's model keeps its file, and the new one is kept as
                a version that isn't live, which promoting the run makes live.

        Returns:
            Tuple of (ml_model_id, pkl_file_id, error message, warnings). A
            registration failure doesn't fail a training run that already
            produced a valid .pkl on disk. When registering fails
            after the upload, the file is deleted and pkl_file_id is None,
            except on a pipeline run, whose run is promoted from that file.

        Raises:
            ModelTypeMismatchError: a pipeline's model is registered as another
                type. Nothing is uploaded and the model is left as it was.
            ModelNameTakenError: the name belongs to a model this node did not
                train in this workflow. Nothing is uploaded and the model is left
                as it was.
        """
        resolved_pkl_file_id = None
        self._registered_version = None
        try:
            from app.schemas.ml_model import MLModelCreate, MLModelUpdate
            from app.dependencies.injector import injector
            from app.services.ml_models import (
                MLModelsService,
                STALE_CATEGORICAL_DEFAULT_WARNING_PREFIX,
                merge_model_inference_params,
                model_type_mismatch_message,
                stale_categorical_defaults,
            )
            from app.core.config.settings import file_storage_settings
            from app.schemas.file import FileBase
            from app.services.app_settings import AppSettingsService
            from app.services.file_manager import FileManagerService
            from app.services.ml_model_artifacts import ModelArtifactContract, sha256_of_file
            from app.services.ml_model_versions import VersionOrigin

            ml_service = injector.get(MLModelsService)
            pipeline_target = None
            if target_model_id:
                try:
                    pipeline_target = await ml_service.get_by_id(UUID(str(target_model_id)))
                except Exception as e:
                    logger.warning(
                        f"Pipeline target model {target_model_id} not found ({str(e)}); "
                        f"falling back to lookup by name '{name}'"
                    )
            # A pipeline's model keeps its registered type: a file trained as
            # another type would be served under the wrong type. process()
            # refuses this before training; this covers a pre-check that
            # couldn't read the model. Checked before the upload so a refused
            # run leaves no orphaned file, and raised so the run fails.
            if pipeline_target is not None:
                type_mismatch = model_type_mismatch_message(
                    pipeline_target.name, pipeline_target.model_type, model_type
                )
                if type_mismatch:
                    raise ModelTypeMismatchError(type_mismatch)

            # A pipeline run whose model can't be read registers nothing: finding
            # a model by name instead would make the run's file Active with no
            # Promote. Its file is still uploaded, so Promote can use it.
            target_unreadable = (
                bool(target_model_id) and pipeline_target is None and self._pipeline_run_id() is not None
            )

            trained_by = None
            existing = pipeline_target
            if existing is None and not target_unreadable:
                trained_by = self._trained_by()
                existing, refusal = await self._model_for_name(ml_service, name, target_column)
                # A pipeline run whose model wasn't found still uploads, so it can be promoted.
                if refusal and not target_model_id:
                    raise ModelNameTakenError(refusal)

            fm = injector.get(FileManagerService)
            app_cfg = await injector.get(AppSettingsService).get_by_type_and_name(
                "FileManagerSettings", "File Manager Settings"
            )
            provider = await fm.initialize(
                base_url=(file_storage_settings.APP_URL or "http://localhost:8000").rstrip("/"),
                base_path=str(DATA_VOLUME),
                app_settings=app_cfg,
            )

            file_name = os.path.basename(local_pkl_path)
            file_base = FileBase(
                name=file_name,
                storage_path=provider.get_base_path(),
                path="ml_models",
                storage_provider=provider.name,
                file_extension="pkl",
            )
            uploaded_file = await fm.create_file_from_local_path(
                local_pkl_path,
                file_base=file_base,
                original_filename=file_name,
                mime_type="application/octet-stream",
                delete_source=False,
            )
            resolved_pkl_file_id = str(uploaded_file.id)
            # The new version records the workflow and node that trained it, on a
            # pipeline run too, where the model's own owner columns stay as they are.
            try:
                file_sha256 = await asyncio.to_thread(sha256_of_file, local_pkl_path)
            except OSError:
                file_sha256 = None  # the service reads the uploaded file instead
            version_origin = VersionOrigin(
                source="training",
                trained_by=self._trained_by(),
                file_sha256=file_sha256,
                # A pipeline run trains its own model: the version names the run.
                pipeline_run_id=self._pipeline_run_id() if target_model_id else None,
                recipe=recipe,
            )

            model_fields = {
                "features": feature_columns,
                "target_variable": target_column,
                "pkl_file_id": resolved_pkl_file_id,
                # The uploaded file is now the source of truth; a stale local
                # path from a previous run shouldn't be preferred over it.
                "pkl_file": None,
            }

            if pipeline_target is None and existing is not None:
                # The node's own ad-hoc model is this node's output, so its type
                # follows the node's Model Type.
                model_fields["model_type"] = model_type

            model_fields["inference_params"] = merge_model_inference_params(
                getattr(existing, "inference_params", None),
                feature_columns,
                target_transform.get("baselineColumn") if target_transform else None,
            )
            stale_defaults = stale_categorical_defaults(
                model_fields["inference_params"], categorical_feature_contracts
            )
            registration_warnings = []
            if stale_defaults:
                registration_warnings.append(
                    f"{STALE_CATEGORICAL_DEFAULT_WARNING_PREFIX}: "
                    f"{', '.join(stale_defaults)}. Update or remove these defaults before "
                    "relying on them during inference."
                )

            # These are the feature_columns/target_column this node wrote into the
            # artifact metadata, so registration need not download and re-read it.
            artifact_contract = ModelArtifactContract(
                features=tuple(feature_columns),
                target_variable=target_column,
                feature_count=len(feature_columns),
            )
            if target_unreadable:
                return (
                    None,
                    resolved_pkl_file_id,
                    f"Could not read the model this pipeline trains ({target_model_id}); "
                    "the trained file is kept for Promote and no model was changed.",
                    registration_warnings,
                )
            has_active = getattr(existing, "active_version_id", None) is not None
            keep_as_candidate = False
            if has_active:
                keep_as_candidate = self._pipeline_run_id() is not None or await _ml_redesign_on()
            elif existing is not None and await _ml_redesign_on():
                # Nothing has gone live and a version, such as an uploaded file,
                # waits for someone to promote it.
                keep_as_candidate = await ml_service.awaits_first_promotion(existing)
            if keep_as_candidate:
                # A retrain keeps its result as a candidate: the model's Active
                # version, and so what Inference serves, changes only when
                # someone promotes the version (or its run). Pipeline runs always
                # work this way (their runs have Promote). A workflow run does
                # only with the ML redesign switch on, which shows Promote on the
                # model's versions; with it off, it goes Active below, as before,
                # also when the run was given the model (model_id) without being
                # a pipeline run.
                # A model with no Active version yet has nothing to keep serving,
                # so it goes Active below too, unless a version waits to be
                # promoted: a run must not make that choice, nor retire an uploaded file.
                if trained_by is not None and _owner(existing) != _owner_key(trained_by):
                    # A model found by name (one from before nodes owned their
                    # models, or a copy's) becomes this node's, as a retrain that
                    # went Active did before; its file and inputs don't change.
                    # Done first: a failure here must not leave a candidate
                    # pointing at a file the error path below deletes.
                    await ml_service.update(existing.id, MLModelUpdate(), trained_by=trained_by)
                version = await ml_service.register_candidate(
                    existing.id,
                    MLModelUpdate(**model_fields),
                    version_origin,
                    artifact_contract=artifact_contract,
                    training_metrics=training_metrics,
                )
                self._remember_version(version)
                number = getattr(version, "version_number", None)
                registration_warnings.append(
                    f"{f'v{number}' if number else 'The new version'} is a candidate: "
                    + (
                        "Inference keeps using the model's Active version until it is promoted."
                        if has_active
                        else "the model has no Active version, so Inference can't use it until one is promoted."
                    )
                )
                return str(existing.id), resolved_pkl_file_id, None, registration_warnings
            if existing:
                # The file goes Active at once: a model with no Active version,
                # or a workflow retrain with the ML redesign switch off.
                updated = await ml_service.update(
                    existing.id,
                    MLModelUpdate(**model_fields),
                    artifact_contract=artifact_contract,
                    training_metrics=training_metrics,
                    trained_by=trained_by,
                    version_origin=version_origin,
                )
                await self._remember_active_version(ml_service, updated)
                return str(updated.id), resolved_pkl_file_id, None, registration_warnings

            # The description is written only when this node registers the
            # model. On update it belongs to the user, who may have edited it,
            # so a run leaves it alone (as it does a pipeline model's type).
            created = await ml_service.create(
                MLModelCreate(
                    name=name,
                    description=(
                        f"Trained by workflow Train Model node (thread {self.state.thread_id}) "
                        f"{self._node_marker()}"
                    ),
                    model_type=model_type,
                    **model_fields,
                ),
                artifact_contract=artifact_contract,
                training_metrics=training_metrics,
                trained_by=trained_by,
                version_origin=version_origin,
            )
            await self._remember_active_version(ml_service, created)
            return str(created.id), resolved_pkl_file_id, None, registration_warnings

        except (ModelTypeMismatchError, ModelNameTakenError):
            raise
        except Exception as e:
            logger.error(f"Failed to register trained model '{name}': {str(e)}", exc_info=True)
            if not target_model_id:
                # No model points at the uploaded file, so nothing could ever
                # use it (TM-19). A pipeline run keeps it: promoting the run
                # later attaches it to the model.
                await self._delete_unregistered_file(resolved_pkl_file_id)
                resolved_pkl_file_id = None
            # An OSError's message names the file it failed on, which is a
            # server path; the output only gets the reason (TDS-24).
            if isinstance(e, OSError):
                reason = e.strerror or type(e).__name__
                return None, resolved_pkl_file_id, f"Could not store the model file: {reason}", []
            return None, resolved_pkl_file_id, str(e), []

    @staticmethod
    async def _delete_unregistered_file(pkl_file_id: Optional[str]) -> None:
        """Remove a model file uploaded for a registration that then failed."""
        if not pkl_file_id:
            return
        try:
            from app.dependencies.injector import injector
            from app.services.file_manager import FileManagerService

            await injector.get(FileManagerService).delete_file(UUID(pkl_file_id))
        except Exception as e:
            logger.warning(f"Could not delete unregistered model file {pkl_file_id}: {e}")
