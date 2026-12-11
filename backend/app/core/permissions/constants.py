"""
Permission constants for the application.

Each class represents a resource and defines its available permissions.
Use these constants in your route dependencies instead of hardcoded strings.

Example:
    from app.core.permissions.constants import Permissions as P

    @router.post("/", dependencies=[Depends(permissions(P.ApiKey.CREATE))])
    async def create_api_key(...):
        ...
"""


class AgentPermissions:
    """Agent-related permissions"""
    SWITCH = "switch:agent"


class TemplatePermissions:
    """Template Marketplace permissions"""
    READ = "read:template"
    CREATE = "create:template"
    INSTALL = "install:template"
    DELETE = "delete:template"
    PUBLISH = "publish:template"
    APPROVE = "approve:template"


class ApiKeyPermissions:
    """API Key CRUD permissions"""
    CREATE = "create:api_key"
    READ = "read:api_key"
    DECRYPT = "decrypt:api_key"
    UPDATE = "update:api_key"
    DELETE = "delete:api_key"


class AppSettingsPermissions:
    """Application settings permissions"""
    CREATE = "create:app_settings"
    READ = "read:app_settings"
    WRITE = "write:app_settings"
    UPDATE = "update:app_settings"
    DELETE = "delete:app_settings"


class AuditLogPermissions:
    """Audit log permissions"""
    READ = "read:audit_log"


class ConversationPermissions:
    """Conversation permissions"""
    READ = "read:conversation"
    UPDATE = "update:conversation"
    CREATE_IN_PROGRESS = "create:in_progress_conversation"
    UPDATE_IN_PROGRESS = "update:in_progress_conversation"
    TAKEOVER_IN_PROGRESS = "takeover_in_progress_conversation"
    READ_IN_PROGRESS = "read:in_progress_conversation"
    DELETE_GDPR = "delete:conversation:gdpr"


class DataSourcePermissions:
    """Data source CRUD permissions"""
    CREATE = "create:data_source"
    READ = "read:data_source"
    UPDATE = "update:data_source"
    DELETE = "delete:data_source"


class FeatureFlagPermissions:
    """Feature flag CRUD permissions"""
    CREATE = "create:feature_flag"
    READ = "read:feature_flag"
    UPDATE = "update:feature_flag"
    DELETE = "delete:feature_flag"


class KnowledgeBasePermissions:
    """Knowledge base permissions"""
    UPDATE = "update:knowledge_base"


class LlmAnalystPermissions:
    """LLM Analyst CRUD permissions"""
    CREATE = "create:llm_analyst"
    READ = "read:llm_analyst"
    UPDATE = "update:llm_analyst"
    DELETE = "delete:llm_analyst"


class LlmProviderPermissions:
    """LLM Provider CRUD permissions"""
    CREATE = "create:llm_provider"
    READ = "read:llm_provider"
    UPDATE = "update:llm_provider"
    DELETE = "delete:llm_provider"


class MlModelPermissions:
    """ML Model CRUD permissions"""
    CREATE = "create:ml_model"
    READ = "read:ml_model"
    UPDATE = "update:ml_model"
    DELETE = "delete:ml_model"
    # Putting a candidate live by hand (GEN-91): it changes what client
    # workflows predict, so it is granted on its own, not with update.
    PROMOTE = "promote:ml_model"


class OperatorPermissions:
    """Operator permissions"""
    READ = "read:operator"
    UPDATE = "update:operator"


class PermissionPermissions:
    """Permission CRUD permissions (meta-permissions)"""
    CREATE = "create:permission"
    READ = "read:permission"
    UPDATE = "update:permission"
    DELETE = "delete:permission"


class RecordingPermissions:
    """Recording-related permissions"""
    READ = "read:recording"
    CREATE_ANALYZE = "create:analyze_recording"
    CREATE_UPLOAD_TRANSCRIPT = "create:upload_transcript"
    CREATE_ASK_QUESTION = "create:ask_question"
    READ_FILES = "read:files"
    READ_METRICS = "read:metrics"


class RolePermissions:
    """Role CRUD permissions"""
    CREATE = "create:role"
    READ = "read:role"
    UPDATE = "update:role"
    DELETE = "delete:role"


class RolePermissionPermissions:
    """Role-Permission relationship CRUD permissions"""
    CREATE = "create:role_permission"
    READ = "read:role_permission"
    UPDATE = "update:role_permission"
    DELETE = "delete:role_permission"


class TenantPermissions:
    """Tenant CRUD permissions"""
    CREATE = "create:tenant"
    READ = "read:tenant"
    UPDATE = "update:tenant"
    DELETE = "delete:tenant"


class UserPermissions:
    """User CRUD permissions"""
    CREATE = "create:user"
    READ = "read:user"
    UPDATE = "update:user"
    DELETE = "delete:user"


class UserGroupPermissions:
    """User group CRUD permissions"""
    CREATE = "create:user_group"
    READ = "read:user_group"
    UPDATE = "update:user_group"
    DELETE = "delete:user_group"


class UserTypePermissions:
    """User type CRUD permissions"""
    CREATE = "create:user_type"
    READ = "read:user_type"
    UPDATE = "update:user_type"
    DELETE = "delete:user_type"


class WorkflowPermissions:
    """Workflow permissions"""
    CREATE = "create:workflow"
    READ = "read:workflow"
    UPDATE = "update:workflow"
    DELETE = "delete:workflow"
    EXECUTE = "execute:workflow"
    TEST = "test:workflow"

class EvaluationPermissions:
    """Workflow permissions"""
    CREATE = "create:evaluation"
    READ = "read:evaluation"
    UPDATE = "update:evaluation"
    DELETE = "delete:evaluation"
    RUN = "run:evaluation"

class OpenAIPermissions:
    """OpenAI fine-tuning permissions"""
    WRITE_FILE = "write:openai_file"
    READ_FILE = "read:openai_file"
    WRITE_JOB = "write:openai_job"
    READ_JOB = "read:openai_job"
    DELETE_FILE = "delete:openai-file"
    READ_FINE_TUNABLE_MODELS = "read:openai_fine_tunable_models"
    DELETE_FINE_TUNED_MODEL = "delete:openai_fine_tuned_model"


class BedrockPermissions:
    """Bedrock (Amazon Nova) fine-tuning permissions"""
    WRITE_TRAINING_DATA = "write:bedrock_training_data"
    WRITE_JOB = "write:bedrock_job"
    READ_JOB = "read:bedrock_job"
    READ_FINE_TUNABLE_MODELS = "read:bedrock_fine_tunable_models"
    DEPLOY_MODEL = "deploy:bedrock_model"
    UNDEPLOY_MODEL = "undeploy:bedrock_model"


class LocalFineTuningPermissions:
    """Local fine-tuning proxy permissions"""
    READ = "read:local_fine_tuning"
    CREATE = "create:local_fine_tuning"
    CANCEL = "cancel:local_fine_tuning"
    DELETE = "delete:local_fine_tuning"
    DEPLOY = "deploy:local_fine_tuning"
    TEST = "test:local_fine_tuning"

class CustomerPermissions:
    CREATE = "create:customer"
    READ = "read:customer"
    UPDATE = "update:customer"
    DELETE = "delete:customer"

class FileManagerPermissions:
    """File manager permissions"""
    READ = "read:file"
    CREATE = "create:file"
    UPDATE = "update:file"
    DELETE = "delete:file"

class DashboardPermissions:
    """Dashboard read permissions"""
    READ = "read:dashboard"


class Permissions:
    """
    Centralized access to all permission constants.

    Usage:
        from app.core.permissions.constants import Permissions as P

        # In routes
        @router.post("/", dependencies=[Depends(permissions(P.ApiKey.CREATE))])

        # In code
        if has_permission(user, P.LlmProvider.READ):
            ...
    """
    Agent = AgentPermissions
    Template = TemplatePermissions
    ApiKey = ApiKeyPermissions
    AppSettings = AppSettingsPermissions
    AuditLog = AuditLogPermissions
    Conversation = ConversationPermissions
    DataSource = DataSourcePermissions
    FeatureFlag = FeatureFlagPermissions
    KnowledgeBase = KnowledgeBasePermissions
    LlmAnalyst = LlmAnalystPermissions
    LlmProvider = LlmProviderPermissions
    MlModel = MlModelPermissions
    Operator = OperatorPermissions
    Permission = PermissionPermissions
    Recording = RecordingPermissions
    Role = RolePermissions
    RolePermission = RolePermissionPermissions
    Tenant = TenantPermissions
    User = UserPermissions
    UserGroup = UserGroupPermissions
    UserType = UserTypePermissions
    Workflow = WorkflowPermissions
    Evaluation = EvaluationPermissions
    OpenAI = OpenAIPermissions
    Bedrock = BedrockPermissions
    LocalFineTuning = LocalFineTuningPermissions
    Customer = CustomerPermissions
    Dashboard = DashboardPermissions
    FileManager = FileManagerPermissions


# Backwards compatibility: support "write:app_settings" style
class LegacyPermissions:
    """Legacy permission strings that don't follow standard naming"""
    WRITE_APP_SETTINGS = "write:app_settings"


# Name of the built-in role that is allowed to hold admin-only permissions.
ADMIN_ROLE_NAME = "admin"


# Permissions that must never be granted to a non-admin role. These govern
# tenant-wide configuration (File Manager provider, Security/data-residency
# settings, and Feature Flags) and are reserved for the `admin` role only.
ADMIN_ONLY_PERMISSIONS: set[str] = {
    AppSettingsPermissions.CREATE,
    AppSettingsPermissions.READ,
    AppSettingsPermissions.WRITE,
    AppSettingsPermissions.UPDATE,
    AppSettingsPermissions.DELETE,
    LegacyPermissions.WRITE_APP_SETTINGS,
    FeatureFlagPermissions.CREATE,
    FeatureFlagPermissions.READ,
    FeatureFlagPermissions.UPDATE,
    FeatureFlagPermissions.DELETE,
}


def is_admin_only_permission(permission_name: str) -> bool:
    """Return True if the permission is reserved for the admin role."""
    return permission_name in ADMIN_ONLY_PERMISSIONS


def get_all_permission_constants() -> set[str]:
    """
    Get all permission string constants defined in this module.

    Returns:
        Set of all permission strings
    """
    all_perms = set()

    # Get all permission classes
    permission_classes = [
        AgentPermissions, TemplatePermissions, ApiKeyPermissions, AppSettingsPermissions,
        AuditLogPermissions, ConversationPermissions, DataSourcePermissions,
        FeatureFlagPermissions, KnowledgeBasePermissions, LlmAnalystPermissions,
        LlmProviderPermissions, MlModelPermissions, OperatorPermissions,
        PermissionPermissions, RecordingPermissions, RolePermissions,
        RolePermissionPermissions, TenantPermissions, UserPermissions,
        UserGroupPermissions, UserTypePermissions, WorkflowPermissions, OpenAIPermissions,
        BedrockPermissions, LocalFineTuningPermissions, CustomerPermissions, DashboardPermissions,
        LegacyPermissions, FileManagerPermissions, EvaluationPermissions
    ]

    # Extract all string constants
    for perm_class in permission_classes:
        for attr_name in dir(perm_class):
            if not attr_name.startswith('_'):
                attr_value = getattr(perm_class, attr_name)
                if isinstance(attr_value, str):
                    all_perms.add(attr_value)

    return all_perms
