import enum
import uuid
from typing import Optional

from sqlalchemy import Enum as SQLEnum
from sqlalchemy import DDL, event
from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class ModelType(str, enum.Enum):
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


class MLModel(Base):
    __tablename__ = "ml_models"
    __table_args__ = (Index("idx_ml_models_name", "name", unique=True),)

    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    model_type: Mapped[ModelType] = mapped_column(
        SQLEnum(ModelType, name="model_type_enum", create_constraint=True), nullable=False
    )
    pkl_file: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    pkl_file_id: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    features: Mapped[list] = mapped_column(ARRAY(String), nullable=False)
    target_variable: Mapped[str] = mapped_column(String(255), nullable=False)
    inference_params: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    training_metrics: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    trained_by_workflow_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    trained_by_node_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The Active version. The columns above mirror it, so readers that don't know
    # about versions keep working. Null only for a model with no usable file.
    active_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ml_model_versions.id", ondelete="SET NULL", use_alter=True,
                   name="ml_models_active_version_id_fkey"),
        nullable=True,
    )

    # Relationships
    pipeline_configs = relationship("MLModelPipelineConfig", back_populates="model", cascade="all, delete-orphan")
    pipeline_runs = relationship("MLModelPipelineRun", back_populates="model", cascade="all, delete-orphan")
    versions = relationship(
        "MLModelVersion",
        back_populates="model",
        foreign_keys="MLModelVersion.model_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


VERSION_STAGES = ("candidate", "retired")
VERSION_SOURCES = ("migration", "training", "upload", "edit")
VERSION_SCORE_STATUSES = ("scored", "not_scored", "migrated")


class MLModelVersion(Base):
    """One immutable version of a model: its file and the inputs it was trained on.

    Which version is Active is held by ml_models.active_version_id, not by stage.
    stage is candidate (not retired) or retired.
    """

    __tablename__ = "ml_model_versions"
    __table_args__ = (
        UniqueConstraint("model_id", "version_number", name="uq_ml_model_versions_model_number"),
        CheckConstraint(f"stage IN {VERSION_STAGES}", name="ck_ml_model_versions_stage"),
        CheckConstraint(f"source IN {VERSION_SOURCES}", name="ck_ml_model_versions_source"),
        CheckConstraint(f"score_status IN {VERSION_SCORE_STATUSES}", name="ck_ml_model_versions_score_status"),
    )

    model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ml_models.id", ondelete="CASCADE"), nullable=False
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="candidate")
    pkl_file: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    pkl_file_id: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # The local file pkl_file was copied from, which deleting the model removes.
    source_pkl_file: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    file_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    model_type: Mapped[ModelType] = mapped_column(
        SQLEnum(ModelType, name="model_type_enum", create_constraint=True), nullable=False
    )
    features: Mapped[list] = mapped_column(ARRAY(String), nullable=False)
    target_variable: Mapped[str] = mapped_column(String(255), nullable=False)
    inference_params: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    training_metrics: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    score_status: Mapped[str] = mapped_column(String(16), nullable=False)
    score_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    trained_by_workflow_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    trained_by_workflow_version: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    trained_by_node_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pipeline_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ml_model_pipeline_runs.id", ondelete="SET NULL"), nullable=True,
        index=True,
    )
    recipe: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    model = relationship("MLModel", back_populates="versions", foreign_keys=[model_id])


class MLModelValidationRows(Base):
    """The rows a version was scored on, with their actual and predicted values, as
    one Parquet value (see validation_rows.py). Kept out of ml_model_versions, so
    reading a version doesn't load them, and out of File Manager, so only someone who
    can read the model can read them."""

    __tablename__ = "ml_model_validation_rows"

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ml_model_versions.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    scored_by: Mapped[str] = mapped_column(String(32), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


# promote, roll_back and automatic are made by Promote, Roll back and the
# quality gate; training, upload and edit by a save that makes its new version
# Active at once (a new model, an edit, a model without an Active version).
PROMOTION_ACTIONS = ("promote", "roll_back", "automatic", "training", "upload", "edit")

# Postgres refuses to change or delete an entry, also for SQL that bypasses the
# ORM. Created with the table (migration 00144, and create_all in tests).
PROMOTIONS_APPEND_ONLY_SQL = (
    "CREATE OR REPLACE FUNCTION ml_model_promotions_append_only() RETURNS trigger AS $$ "
    "BEGIN RAISE EXCEPTION 'ml_model_promotions entries can''t be changed or deleted'; END; "
    "$$ LANGUAGE plpgsql",
    "CREATE TRIGGER ml_model_promotions_append_only BEFORE UPDATE OR DELETE ON ml_model_promotions "
    "FOR EACH ROW EXECUTE FUNCTION ml_model_promotions_append_only()",
)


class MLModelPromotion(Base):
    """One change of a model's Active version: from which version to which, how and why.

    created_by and created_at say who made the change and when. Entries are only
    added: the ORM and a database trigger refuse to update or delete one, and
    the keys have no ON DELETE action (SET NULL would be an update), so a model's history can't be removed with it (models
    are soft-deleted). Version numbers are kept on the entry itself.
    """

    __tablename__ = "ml_model_promotions"
    __table_args__ = (
        CheckConstraint(f"action IN {PROMOTION_ACTIONS}", name="ck_ml_model_promotions_action"),
        Index("ix_ml_model_promotions_model_created", "model_id", "created_at"),
    )

    model_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ml_models.id"), nullable=False)
    from_version_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ml_model_versions.id"), nullable=True
    )
    from_version_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    to_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ml_model_versions.id"), nullable=False
    )
    to_version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pipeline_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ml_model_pipeline_runs.id"), nullable=True
    )


def _refuse_change(mapper, connection, target):
    raise ValueError("A promotion entry can't be changed or deleted.")


event.listen(MLModelPromotion, "before_update", _refuse_change)
event.listen(MLModelPromotion, "before_delete", _refuse_change)
for _sql in PROMOTIONS_APPEND_ONLY_SQL:
    event.listen(MLModelPromotion.__table__, "after_create", DDL(_sql).execute_if(dialect="postgresql"))
