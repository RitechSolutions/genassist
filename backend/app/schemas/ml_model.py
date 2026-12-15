import os
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Literal, Optional
from datetime import datetime
from enum import Enum
from math import isfinite


FEATURE_DEFAULTS_PARAM = "featureDefaults"
# When true, inference fills missing inputs with the values saved at training
# time (e.g. the median). Off by default: a missing input is an error.
TRAINING_FILLS_PARAM = "useTrainingFills"

from app.core.project_path import DATA_VOLUME

# Local .pkl files of ML models must stay inside this folder.
ML_MODELS_DIR = str(DATA_VOLUME / "ml_models")


def is_in_ml_models_dir(path: str) -> bool:
    """True if path, with symlinks and '..' resolved, is a file path inside ML_MODELS_DIR."""
    root = os.path.realpath(ML_MODELS_DIR)
    resolved = os.path.realpath(path)
    return resolved != root and os.path.commonpath([root, resolved]) == root


class ModelType(str, Enum):
    XGBOOST = "xgboost"
    LIGHTGBM = "lightgbm"
    CATBOOST = "catboost"
    RANDOM_FOREST = "random_forest"
    EXTRA_TREES = "extra_trees"
    GRADIENT_BOOSTING = "gradient_boosting"
    DECISION_TREE = "decision_tree"
    LINEAR_REGRESSION = "linear_regression"
    RIDGE_REGRESSION = "ridge_regression"
    LASSO_REGRESSION = "lasso_regression"
    ELASTIC_NET = "elastic_net"
    LOGISTIC_REGRESSION = "logistic_regression"
    SVM = "svm"
    KNN = "knn"
    NEURAL_NETWORK = "neural_network"


class MLModelBase(BaseModel):
    name: Optional[str] = Field(None, max_length=255, description="Unique name for the ML model")
    description: Optional[str] = Field(None, description="Description of what the model does")
    model_type: Optional[ModelType] = Field(None, description="Type of machine learning model")
    pkl_file: Optional[str] = Field(None, max_length=500, description="Path to the uploaded .pkl file")
    pkl_file_id: Optional[str] = Field(None, max_length=500, description="File manager ID for the uploaded .pkl file")
    features: Optional[list[str]] = Field(None, description="List of feature names used by the model")
    target_variable: Optional[str] = Field(None, max_length=255, description="The prediction target variable")
    inference_params: Optional[dict] = Field(
        None,
        description=(
            "Per-model inference configuration. `ratioBaselineColumn` identifies an extra "
            "caller input needed to reconstruct ratio-target predictions. `featureDefaults` "
            "maps model feature names to deliberate fallback values for omitted or null inputs. "
            "`useTrainingFills` (default false) lets the values saved at training time "
            "(e.g. the median) fill the remaining missing inputs."
        ),
    )


class MLModelWriteBase(MLModelBase):
    @field_validator("inference_params")
    @classmethod
    def validate_inference_params(cls, value):
        if value is None:
            return value

        feature_defaults = value.get(FEATURE_DEFAULTS_PARAM)
        if feature_defaults is not None:
            if not isinstance(feature_defaults, dict):
                raise ValueError(f"{FEATURE_DEFAULTS_PARAM} must be an object")
            invalid_defaults = [
                name
                for name, default in feature_defaults.items()
                if not isinstance(name, str)
                or not name.strip()
                or isinstance(default, (dict, list))
                or default is None
                or (isinstance(default, float) and not isfinite(default))
            ]
            if invalid_defaults:
                raise ValueError(
                    f"{FEATURE_DEFAULTS_PARAM} values must be non-null JSON scalars for: "
                    + ", ".join(str(name) for name in invalid_defaults)
                )

        use_training_fills = value.get(TRAINING_FILLS_PARAM)
        if use_training_fills is not None and not isinstance(use_training_fills, bool):
            raise ValueError(f"{TRAINING_FILLS_PARAM} must be true or false")

        ratio_baseline = value.get("ratioBaselineColumn")
        if ratio_baseline is not None and (
            not isinstance(ratio_baseline, str) or not ratio_baseline.strip()
        ):
            raise ValueError("ratioBaselineColumn must be a non-empty string")

        return value


class MLModelCreate(MLModelWriteBase):
    name: str = Field(..., max_length=255, description="Unique name for the ML model")
    description: str = Field(..., description="Description of what the model does")
    model_type: ModelType = Field(..., description="Type of machine learning model")
    features: list[str] = Field(..., min_length=1, description="List of feature names (must not be empty)")
    target_variable: str = Field(..., max_length=255, description="The prediction target variable")

    @field_validator('features')
    @classmethod
    def validate_features_not_empty(cls, v):
        if not v or len(v) == 0:
            raise ValueError('Features list must not be empty')
        return v

    # Update is checked in MLModelsService.update instead, where the stored path is known:
    # the edit form sends an older model's stored pkl_file back unchanged.
    @field_validator('pkl_file')
    @classmethod
    def validate_pkl_file_in_ml_models_dir(cls, v):
        if v and not is_in_ml_models_dir(v):
            raise ValueError('pkl_file must be a file inside the ML models folder')
        return v


class MLModelUpdate(MLModelWriteBase):
    """Update schema - all fields are optional"""


class MLModelRead(MLModelBase):
    id: UUID
    training_metrics: Optional[dict] = Field(
        None,
        description=(
            "Validation metrics of the model's current file. Set only by Train Model "
            "registration and pipeline-run promotion, never by clients. An empty object "
            "means the current file has no recorded metrics; null means none were stored."
        ),
    )
    active_version_id: Optional[UUID] = Field(
        None,
        description=(
            "The model's Active version, whose file and inputs this row shows. Null only "
            "for a model with no usable file."
        ),
    )
    created_at: datetime
    updated_at: datetime
    registration_notices: list[str] = Field(
        default_factory=list,
        description=(
            "Notes from checking the model file on this create or update, such as features "
            "saved in the file's order or a target the file does not record. Not stored: "
            "always empty when reading a model."
        ),
    )

    model_config = ConfigDict(
        from_attributes=True,
    )


class MLModelVersionRead(BaseModel):
    """One version of a model. Versions never change once made, except their stage."""

    id: UUID
    model_id: UUID
    version_number: int
    stage: Literal["active", "candidate", "retired"] = Field(
        description="active when the model's pointer names this version; otherwise candidate or retired."
    )
    pkl_file_id: Optional[str] = None
    pkl_file: Optional[str] = None
    file_sha256: Optional[str] = None
    model_type: ModelType
    features: list[str]
    target_variable: str
    inference_params: Optional[dict] = None
    training_metrics: Optional[dict] = None
    score_status: Literal["scored", "not_scored", "migrated"]
    score_note: Optional[str] = None
    source: Literal["migration", "training", "upload", "edit"]
    trained_by_workflow_id: Optional[UUID] = None
    trained_by_workflow_version: Optional[str] = None
    trained_by_node_id: Optional[str] = None
    pipeline_run_id: Optional[UUID] = None
    recipe: Optional[dict] = Field(
        default=None,
        description=(
            "How the version was trained (GEN-87): data rows, dates and fingerprint, steps, "
            "parameters given and used, tuning, library versions and random seed. None for "
            "versions not made by training, or made before recipes were recorded."
        ),
    )
    created_at: datetime
    created_by: Optional[UUID] = None

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def of(cls, version, active_version_id: Optional[UUID]) -> "MLModelVersionRead":
        data = {field: getattr(version, field) for field in cls.model_fields if field != "stage"}
        data["stage"] = "active" if version.id == active_version_id else version.stage
        return cls(**data)
