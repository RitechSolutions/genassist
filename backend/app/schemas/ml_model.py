import os
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Literal, Optional, Union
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
    created_by: Optional[UUID] = Field(
        default=None,
        description="Who created the model: the signed-in user, or the user a background job ran as. None when not recorded.",
    )
    updated_by: Optional[UUID] = Field(default=None, description="Who last changed the model. None when not recorded.")
    created_by_name: Optional[str] = Field(
        default=None, description="The creator's username. None when there is no creator or the user can't be found."
    )
    updated_by_name: Optional[str] = Field(
        default=None, description="The last editor's username. None when there is none or the user can't be found."
    )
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

    @classmethod
    def of(cls, ml_model, user_names: Optional[dict] = None, notices: Optional[list[str]] = None) -> "MLModelRead":
        """The model with its creator's and last editor's names (``user_names``:
        see MLModelsService.user_names) and this save's model-file notices."""
        names = user_names or {}
        read = cls.model_validate(ml_model)
        return read.model_copy(update={
            "created_by_name": names.get(read.created_by),
            "updated_by_name": names.get(read.updated_by),
            "registration_notices": list(notices or []),
        })


class MLModelFileDetails(BaseModel):
    """What an uploaded model file says about itself, to fill in the form."""

    features: list[str] = Field(description="The model's inputs, in the order it was trained on.")
    target_variable: Optional[str] = Field(default=None, description="None when the file doesn't record it.")
    model_type: Optional[ModelType] = Field(default=None, description="None when the file doesn't tell.")
    unreadable: list[Literal["target_variable", "model_type"]] = Field(
        default_factory=list, description="The details the file doesn't say, for the person to enter."
    )


class ValidationRow(BaseModel):
    """One row a version was scored on."""

    row: int = Field(description="The row's number in the data the Train Model node received; the first data row is 1.")
    date: Optional[str] = Field(default=None, description="The row's date, when the data has a date column.")
    actual: Optional[Union[bool, int, float, str]] = None
    predicted: Optional[Union[bool, int, float, str]] = None


class MLModelValidationRowsRead(BaseModel):
    """A page of the rows a version was scored on, in the order of the data."""

    version_id: UUID
    target_variable: str
    scored_by: Optional[Literal["validation_split", "cross_validation"]] = Field(
        default=None,
        description="cross_validation: each row was predicted by a model that was not trained on it, not by this "
        "version's own model. Null when no rows were kept.",
    )
    total: int = 0
    offset: int = 0
    rows: list[ValidationRow] = []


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
    file_name: Optional[str] = Field(
        default=None,
        description="The model file's name, without its folder. None when it isn't known.",
    )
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
    created_by_name: Optional[str] = Field(
        default=None,
        description="The creator's username. None when there is no creator or the user can't be found.",
    )
    promoted_by: Optional[UUID] = Field(
        default=None,
        description="Who last made this version Active (Promote, Roll back, or a save that made it Active).",
    )
    promoted_at: Optional[datetime] = Field(default=None, description="When that was.")
    has_been_active: bool = Field(
        default=False,
        description=(
            "Whether the version was ever the Active version. A retired version that was "
            "can be rolled back to; one retired without going live (an older candidate) "
            "is promoted instead."
        ),
    )
    based_on_version_number: Optional[int] = Field(
        default=None,
        description=(
            "For an edit: the version whose file and scores it keeps, with new settings. "
            "Promoting a version whose settings were edited since it trained makes such an "
            "edit on top of it, and the edit is what goes Active."
        ),
    )

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def of(
        cls,
        version,
        active_version_id: Optional[UUID],
        promotion=None,
        first_entry=None,
        has_been_active: bool = False,
        file_name: Optional[str] = None,
        user_names: Optional[dict] = None,
    ) -> "MLModelVersionRead":
        """``promotion``: the latest history entry that made this version Active;
        ``first_entry``: the first one, which for an edit names the version it edited;
        ``has_been_active``: the history shows it Active at some point (see
        MLModelVersionsService.has_been_active); ``file_name``: see
        MLModelVersionsService.file_names; ``user_names``: see
        MLModelsService.user_names."""
        derived = (
            "stage", "promoted_by", "promoted_at", "based_on_version_number", "has_been_active", "file_name",
            "created_by_name",
        )
        data = {field: getattr(version, field) for field in cls.model_fields if field not in derived}
        data["stage"] = "active" if version.id == active_version_id else version.stage
        data["file_name"] = file_name
        data["created_by_name"] = (user_names or {}).get(version.created_by)
        data["has_been_active"] = bool(
            has_been_active or version.id == active_version_id or version.source == "migration"
        )
        if promotion is not None:
            data["promoted_by"] = promotion.created_by
            data["promoted_at"] = promotion.created_at
        if version.source == "edit" and first_entry is not None and first_entry.action == "edit":
            data["based_on_version_number"] = first_entry.from_version_number
        return cls(**data)


class MLModelOtherVersionRead(BaseModel):
    """A version that isn't live but could be made live (GEN-101)."""

    version_number: int
    is_candidate: bool = Field(description="True while it waits to be promoted; False when retired.")
    same_target: bool = Field(description="Whether it predicts the same column as the live version.")
    training_metrics: Optional[dict] = None


class MLModelEvaluationRead(BaseModel):
    """How one model's live (Active) version is doing (GEN-101)."""

    model_id: UUID
    live_version_number: Optional[int] = Field(default=None, description="None when no version is Active.")
    training_metrics: Optional[dict] = Field(
        default=None, description="The live version's own scores, with its baseline when one was scored."
    )
    trained_at: Optional[datetime] = Field(
        default=None, description="When the live version's file was trained. None when that wasn't recorded."
    )
    file_added_at: Optional[datetime] = Field(
        default=None,
        description="When the live version's file was trained, or else uploaded. None when neither is known.",
    )
    file_known_since: Optional[datetime] = Field(
        default=None,
        description=(
            "trained_at, or else the earliest date the live version's file is known to have existed, "
            "so it was trained then or before. Set for every live version."
        ),
    )
    last_run_status: Optional[Literal["completed", "failed"]] = Field(
        default=None, description="How the newest finished pipeline run ended. None when none has finished."
    )
    last_run_ended_at: Optional[datetime] = None
    last_trained_at: Optional[datetime] = Field(
        default=None, description="When any of its versions was last trained. None when no training date was recorded."
    )
    other_versions: list[MLModelOtherVersionRead] = Field(
        default_factory=list,
        description="Newest first, the versions that could be made live: open candidates, and retired ones with scores.",
    )


class MLModelVersionPromote(BaseModel):
    """Promote or Roll back a version."""

    reason: Optional[str] = Field(default=None, max_length=1000, description="Why, shown in the history.")
    confirm: bool = Field(
        default=False,
        description=(
            "Make the version Active even though its inputs or target differ from the Active "
            "version's. Without it, such a version answers 409 with the differences."
        ),
    )


class MLModelPromotionRead(BaseModel):
    """One change of a model's Active version. Entries are never changed or deleted.

    action: promote, roll_back or automatic (the quality gate); training, upload
    or edit when a save made its new version Active at once.
    """

    id: UUID
    model_id: UUID
    action: Literal["promote", "roll_back", "automatic", "training", "upload", "edit"]
    from_version_id: Optional[UUID] = None
    from_version_number: Optional[int] = None
    to_version_id: UUID
    to_version_number: int
    reason: Optional[str] = None
    pipeline_run_id: Optional[UUID] = None
    created_by: Optional[UUID] = Field(default=None, description=(
        "Who. For an automatic promotion (action automatic), the user the scheduled run "
        "runs as, empty when it has none."
    ))
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
