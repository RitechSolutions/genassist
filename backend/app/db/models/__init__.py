from app.db.models.agent_execution_daily_stats import AgentExecutionDailyStatsModel
from app.db.models.agent_response_log import AgentResponseLogModel
from app.db.models.analytics_aggregation_state import AnalyticsAggregationStateModel

from app.db.models.api_key import ApiKeyModel
from app.db.models.api_key_role import ApiKeyRoleModel
from app.db.models.audio_provider import AudioProvidersModel
from app.db.models.audit_log import AuditLogModel
from app.db.models.conversation import ConversationAnalysisModel, ConversationModel
from app.db.models.conversation_read_receipt import ConversationReadReceiptModel
from app.db.models.customer import CustomerModel
from app.db.models.datasource import DataSourceModel
from app.db.models.fallback_chain import FallbackChainModel
from app.db.models.job import JobModel
from app.db.models.job_logs import JobLogsModel
from app.db.models.llm import LlmAnalystModel, LlmProvidersModel
from app.db.models.llm_cost_rate import LlmCostRateModel
from app.db.models.llm_model_catalog import LlmModelCatalogModel
from app.db.models.llm_usage import (
    LlmUsageCaptureRunModel,
    LlmUsageControlModel,
    LlmUsageEventModel,
)
from app.db.models.node_execution_daily_stats import NodeExecutionDailyStatsModel
from app.db.models.notification import NotificationModel
from app.db.models.notification_recipient import NotificationRecipientModel
from app.db.models.notification_type import NotificationTypeModel
from app.db.models.operator import OperatorModel, OperatorStatisticsModel
from app.db.models.permission import PermissionModel
from app.db.models.recording import RecordingModel
from app.db.models.role import RoleModel
from app.db.models.role_permission import RolePermissionModel
from app.db.models.translation import LanguageModel, TranslationKeyModel, TranslationValueModel
from app.db.models.user import UserModel
from app.db.models.user_notification import UserNotificationModel
from app.db.models.user_role import UserRoleModel
from app.db.models.user_type import UserTypeModel
from app.db.utils.event_hooks_config import auto_register_updated_by

from .agent import AgentModel
from .agent_security_settings import AgentSecuritySettingsModel
from .app_settings import AppSettingsModel
from .file import FileModel, StorageProvider
from .files_upload_session import FilesUploadSessionModel
from .fine_tuning import (
    BedrockFineTuningJobModel,
    FineTuningEventModel,
    FineTuningJobModel,
    OpenAIFileModel,
)
from .guardrail_event import GuardrailEventModel
from .issue_status import IssueStatusModel
from .knowledge_base import KnowledgeBaseModel
from .mcp_server import MCPServerModel, MCPServerWorkflowModel
from .message_issue import MessageIssueModel, MessageIssueNoteModel
from .ml_model import MLModel, MLModelPromotion, MLModelValidationRows, MLModelVersion
from .ml_model_pipeline import (
    ArtifactType,
    MLModelPipelineArtifact,
    MLModelPipelineConfig,
    MLModelPipelineRun,
    PipelineRunStatus,
)
from .prompt_editor import PromptConfigModel, PromptVersionModel
from .support_ticket import (
    SupportTicketCommentModel,
    SupportTicketEventModel,
    SupportTicketModel,
    TicketSyncOutboxModel,
)
from .template import TemplateModel
from .tenant import TenantModel
from .test_suite import (
    TestCaseModel,
    TestEvaluationModel,
    TestResultModel,
    TestRunModel,
    TestSuiteModel,
    TestToolRuleResultModel,
)
from .tool import ToolModel
from .user_group import UserGroupModel
from .user_supervised_group import UserSupervisedGroupModel
from .webhook import WebhookModel
from .workflow import WorkflowModel
from .workflow_schedule import WorkflowScheduleModel, WorkflowScheduleRunModel
from .workflow_trigger_run import WorkflowTriggerRunModel

__all__ = [
    "WorkflowScheduleModel",
    "WorkflowScheduleRunModel",
    "WorkflowTriggerRunModel",
    # Primary model class names
    "OperatorModel",
    "OperatorStatisticsModel",
    "RecordingModel",
    "RoleModel",
    "PermissionModel",
    "RolePermissionModel",
    "UserTypeModel",
    "UserRoleModel",
    "UserModel",
    "NotificationRecipientModel",
    "NotificationModel",
    "UserNotificationModel",
    "NotificationTypeModel",
    "LlmAnalystModel",
    "LlmProvidersModel",
    "LlmCostRateModel",
    "LlmModelCatalogModel",
    "LlmUsageEventModel",
    "LlmUsageCaptureRunModel",
    "LlmUsageControlModel",
    "JobModel",
    "JobLogsModel",
    #    "ApiKeyPermissionModel",
    "ApiKeyModel",
    "AuditLogModel",
    "ApiKeyRoleModel",
    "ConversationModel",
    "ConversationAnalysisModel",
    "ConversationReadReceiptModel",
    "AgentResponseLogModel",
    "AgentExecutionDailyStatsModel",
    "AnalyticsAggregationStateModel",
    "NodeExecutionDailyStatsModel",
    "CustomerModel",
    "DataSourceModel",
    "LanguageModel",
    "TranslationKeyModel",
    "TranslationValueModel",
    "ToolModel",
    "KnowledgeBaseModel",
    "AgentModel",
    "AgentSecuritySettingsModel",
    "GuardrailEventModel",
    "WorkflowModel",
    "TemplateModel",
    "MLModel",
    "MLModelVersion",
    "MLModelPromotion",
    "MLModelValidationRows",
    "MLModelPipelineConfig",
    "MLModelPipelineRun",
    "MLModelPipelineArtifact",
    "PipelineRunStatus",
    "ArtifactType",
    "TenantModel",
    "OpenAIFileModel",
    "FineTuningJobModel",
    "BedrockFineTuningJobModel",
    "AppSettingsModel",
    "WebhookModel",
    "FineTuningEventModel",
    "MCPServerModel",
    "MCPServerWorkflowModel",
    "FileModel",
    "StorageProvider",
    "UserGroupModel",
    "UserSupervisedGroupModel",
    "PromptVersionModel",
    "PromptConfigModel",
    "TestSuiteModel",
    "TestCaseModel",
    "TestEvaluationModel",
    "TestRunModel",
    "TestResultModel",
    "TestToolRuleResultModel",
    "FilesUploadSessionModel",
    "AudioProvidersModel",
    "FallbackChainModel",
    "MessageIssueModel",
    "MessageIssueNoteModel",
    "IssueStatusModel",
    "SupportTicketModel",
    "SupportTicketCommentModel",
    "SupportTicketEventModel",
    "TicketSyncOutboxModel",
]

models = [
    ConversationModel,
    ConversationAnalysisModel,
    ConversationReadReceiptModel,
    AgentResponseLogModel,
    AgentExecutionDailyStatsModel,
    AnalyticsAggregationStateModel,
    NodeExecutionDailyStatsModel,
    UserModel,
    NotificationRecipientModel,
    NotificationModel,
    UserNotificationModel,
    NotificationTypeModel,
    RoleModel,
    PermissionModel,
    RolePermissionModel,
    RecordingModel,
    OperatorModel,
    OperatorStatisticsModel,
    LlmAnalystModel,
    LlmProvidersModel,
    LlmCostRateModel,
    LlmModelCatalogModel,
    JobLogsModel,
    JobModel,
    DataSourceModel,
    CustomerModel,
    LanguageModel,
    TranslationKeyModel,
    TranslationValueModel,
    ApiKeyModel,
    ApiKeyRoleModel,
    UserTypeModel,
    AuditLogModel,
    UserRoleModel,
    KnowledgeBaseModel,
    AgentModel,
    AgentSecuritySettingsModel,
    GuardrailEventModel,
    WorkflowModel,
    TemplateModel,
    MLModel,
    MLModelVersion,
    MLModelPromotion,
    MLModelValidationRows,
    MLModelPipelineConfig,
    MLModelPipelineRun,
    MLModelPipelineArtifact,
    TenantModel,
    AppSettingsModel,
    FineTuningEventModel,
    BedrockFineTuningJobModel,
    MCPServerModel,
    MCPServerWorkflowModel,
    FileModel,
    LlmCostRateModel,
    PromptVersionModel,
    PromptConfigModel,
    AudioProvidersModel,
    FallbackChainModel,
    MessageIssueModel,
    MessageIssueNoteModel,
    IssueStatusModel,
    SupportTicketModel,
    SupportTicketCommentModel,
    SupportTicketEventModel,
    TicketSyncOutboxModel,
]

auto_register_updated_by(models)
