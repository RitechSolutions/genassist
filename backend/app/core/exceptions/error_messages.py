import logging
from enum import Enum

from fastapi import Request

from app.core.config.settings import settings

logger = logging.getLogger(__name__)


class ErrorKey(Enum):
    INTERNAL_ERROR = "error_500"
    TOOL_USAGE_CONFIG_INVALID = "tool_usage_config_invalid"
    RULE_CONFIG_INVALID = "rule_config_invalid"
    EVALUATION_TARGET_NOT_A_VERSION = "evaluation_target_not_a_version"
    EVALUATION_WORKFLOW_REQUIRED = "evaluation_workflow_required"
    EVALUATION_TECHNIQUES_REQUIRED = "evaluation_techniques_required"
    EVALUATION_BUNDLE_INVALID = "evaluation_bundle_invalid"
    DATASET_FILE_IMPORT_INVALID = "dataset_file_import_invalid"
    NOT_FOUND = "not_found"
    AUDIT_LOG_NOT_FOUND = "audit_log_not_found"
    SENTIMENT_OBJECT_STRUCTURE = "sentiment_object_structure"
    AGENT_NOT_FOUND = "AGENT_NOT_FOUND"
    TEMPLATE_NOT_FOUND = "TEMPLATE_NOT_FOUND"
    TEMPLATE_INVALID = "TEMPLATE_INVALID"
    TEMPLATE_NODE_IDS_INVALID = "TEMPLATE_NODE_IDS_INVALID"
    TEMPLATE_MARKETPLACE_DISABLED = "TEMPLATE_MARKETPLACE_DISABLED"
    OPERATOR_NOT_FOUND = "OPERATOR_NOT_FOUND"
    INVALID_FILE_FORMAT = "invalid_file_format"
    NO_SELECTED_FILE = "no_selected_file"
    INVALID_RECORDED_AT = "invalid_recorded_at"
    RECORDING_NOT_FOUND = "recording_not_found"
    TRANSCRIPT_NOT_FOUND = "transcript_not_found"
    TRANSCRIPT_EMPTY = "TRANSCRIPT_EMPTY"
    MISSING_TRANSCR_OR_QUEST = "missing_transcr_or_quest"
    FILE_NOT_FOUND = "file_not_found"
    NO_ANALYZED_AUDIO = "no_analyzed_audio"
    MISSING_FIELD_UPLOAD_AUDIO = "missing_field_upload_audio"
    USERNAME_ALREADY_EXISTS = "USERNAME_ALREADY_EXISTS"
    USER_NOT_FOUND = "USER_NOT_FOUND"
    USER_CANNOT_DELETE_SELF = "USER_CANNOT_DELETE_SELF"
    USER_ROLES_REQUIRED = "USER_ROLES_REQUIRED"
    TRANSCRIPT_PARSE_ERROR = "TRANSCRIPT_PARSE_ERROR"
    INVALID_USERNAME_OR_PASSWORD = "INVALID_USERNAME_OR_PASSWORD"
    INSUFFICIENT_PERMISSIONS = "INSUFFICIENT_PERMISSIONS"
    API_KEY_MISSING = "API_KEY_MISSING"
    INVALID_API_KEY = "INVALID_API_KEY"
    API_KEY_EXPIRED = "API_KEY_EXPIRED"
    COULD_NOT_VALIDATE_CREDENTIALS = "COULD_NOT_VALIDATE_CREDENTIALS"
    EXPIRED_TOKEN = "EXPIRED_TOKEN"
    NOT_AUTHENTICATED = "NOT_AUTHENTICATED"
    NOT_AUTHORIZED = "NOT_AUTHORIZED"
    ERROR_CREATE_TOKEN = "ERROR_CREATE_TOKEN"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    FILE_TYPE_NOT_ALLOWED = "FILE_TYPE_NOT_ALLOWED"
    FILE_SIZE_TOO_LARGE = "FILE_SIZE_TOO_LARGE"
    MISSING_OPEN_AI_API_KEY = "MISSING_OPEN_AI_API_KEY"
    GPT_RETURNED_INCOMPLETE_RESULT = "GPT_RETURNED_INCOMPLETE_RESULT"
    GPT_FAILED_JSON_PARSING = "GPT_FAILED_JSON_PARSING"
    GPT_TRANSCRIPT_QUESTION_ERROR = "GPT_TRANSCRIPT_QUESTION_ERROR"
    USER_TYPE_NOT_FOUND = "USER_TYPE_NOT_FOUND"
    ROLE_NOT_FOUND = "ROLE_NOT_FOUND"
    ROLE_CANNOT_DELETE_IN_USE = "ROLE_CANNOT_DELETE_IN_USE"
    INVALID_USER = "INVALID_USER"
    API_KEY_NOT_FOUND = "API_KEY_NOT_FOUND"
    API_KEY_NAME_EXISTS = "API_KEY_NAME_EXISTS"
    NOT_AUTHORIZED_ACCESS_RESOURCE = "NOT_AUTHORIZED_ACCESS_RESOURCE"
    PERMISSION_NOT_FOUND = "PERMISSION_NOT_FOUND"
    PERMISSION_ALREADY_EXISTS = "PERMISSION_ALREADY_EXISTS"
    ROLE_PERMISSION_NOT_FOUND = "ROLE_PERMISSION_NOT_FOUND"
    ROLE_NOT_ALLOWED = "ROLE_NOT_ALLOWED"
    ADMIN_ONLY_PERMISSION = "ADMIN_ONLY_PERMISSION"
    CONVERSATION_NOT_FOUND = "CONVERSATION_NOT_FOUND"
    CONVERSATIONS_NOT_FOUND = "CONVERSATIONS_NOT_FOUND"
    CONVERSATION_FINALIZED = "CONVERSATION_FINALIZED"
    CONVERSATION_TAKEN_OVER = "CONVERSATION_TAKEN_OVER"
    CONVERSATION_TAKEN_OVER_OTHER = "CONVERSATION_TAKEN_OVER_OTHER"
    DATASOURCE_NOT_FOUND = "DATASOURCE_NOT_FOUND"
    READ_ONLY_SQL_BLOCKED = "READ_ONLY_SQL_BLOCKED"
    WEBHOOK_NOT_FOUND = "WEBHOOK_NOT_FOUND"
    LLM_PROVIDER_NOT_FOUND = "LLM_PROVIDER_NOT_FOUND"
    LLM_PROVIDER_INACTIVE = "LLM_PROVIDER_INACTIVE"
    LLM_ANALYST_NOT_FOUND = "LLM_ANALYST_NOT_FOUND"
    LLM_ANALYST_INACTIVE = "LLM_ANALYST_INACTIVE"
    FALLBACK_CHAIN_NOT_FOUND = "FALLBACK_CHAIN_NOT_FOUND"
    FALLBACK_CHAIN_INVALID_PROVIDER = "FALLBACK_CHAIN_INVALID_PROVIDER"
    LLM_PROVIDER_IN_USE_BY_CHAIN = "LLM_PROVIDER_IN_USE_BY_CHAIN"
    NOT_AUTHORIZED_TO_TAKE_OVER = "NOT_AUTHORIZED_TO_TAKE_OVER"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    TOOL_CREATION_FAILED = "TOOL_CREATION_FAILED"
    TOOL_UPDATE_FAILED = "TOOL_UPDATE_FAILED"
    TOOL_DELETION_FAILED = "TOOL_DELETION_FAILED"
    KB_NOT_FOUND = "KB_NOT_FOUND"
    AGENT_NOT_ACTIVE = "AGENT_NOT_ACTIVE"
    EMAIL_ALREADY_EXISTS = "EMAIL_ALREADY_EXISTS"
    ENTRA_OID_IN_USE = "ENTRA_OID_IN_USE"
    AGENT_INACTIVE = "AGENT_INACTIVE"
    TRANSCRIPT_ERROR_PARSING = "TRANSCRIPT_ERROR_PARSING"
    APP_SETTINGS_NOT_FOUND = "APP_SETTINGS_NOT_FOUND"
    FEATURE_FLAG_NOT_FOUND = "FEATURE_FLAG_NOT_FOUND"
    WORKFLOW_NOT_FOUND = "WORKFLOW_NOT_FOUND"
    WORKFLOW_VERSION_ACTIVE = "WORKFLOW_VERSION_ACTIVE"
    WORKFLOW_VERSION_IN_USE_BY_MCP_SERVER = "WORKFLOW_VERSION_IN_USE_BY_MCP_SERVER"
    WORKFLOW_VERSION_IN_USE_BY_ML_MODEL = "WORKFLOW_VERSION_IN_USE_BY_ML_MODEL"
    AGENT_IN_USE_BY_ML_MODEL = "AGENT_IN_USE_BY_ML_MODEL"
    FILE_IN_USE_BY_ML_MODEL = "FILE_IN_USE_BY_ML_MODEL"
    SUB_AGENT_SESSION_STALE = "SUB_AGENT_SESSION_STALE"
    SUB_AGENT_INVALID_TOPOLOGY = "SUB_AGENT_INVALID_TOPOLOGY"
    SUB_AGENT_INVALID_CONFIG = "SUB_AGENT_INVALID_CONFIG"
    LOOP_INVALID_TOPOLOGY = "LOOP_INVALID_TOPOLOGY"
    OPERATOR_ROLE_MISSING = "OPERATOR_ROLE_MISSING"
    CREATE_USER_TYPE_IN_MENU = "CREATE_USER_TYPE_IN_MENU"
    LOGIN_ERROR_CONSOLE_USER = "LOGIN_ERROR_CONSOLE_USER"
    INVALID_API_KEY_ENCRYPTION = "INVALID_API_KEY_ENCRYPTION"
    CONVERSATION_MUST_START_EMPTY = "CONVERSATION_MUST_START_EMPTY"
    FORCE_PASSWORD_UPDATE = "FORCE_PASSWORD_UPDATE"
    MISSING_URL = "MISSING_URL"
    INVALID_USER_CONSOLE = "INVALID_USER_CONSOLE"
    FINALIZE_LEGRA_NOT_ENABLED = "FINALIZE_LEGRA_NOT_ENABLED"
    REQUIRED_INTERVAL_VALUES = "REQUIRED_INTERVAL_VALUES"
    FAIL_CREATE_EVENT_OFFICE_365 = "FAIL_EVENT_OFFICE_365"
    MISSING_DATA_SOURCE_ID = "MISSING_DATA_SOURCE_ID"
    TOO_MANY_RESULTS = "TOO_MANY_RESULTS"
    FAIL_SEARCH_EVENT_OFFICE_365 = "FAIL_SEARCH_EVENT_OFFICE_365"
    MISSING_PARAMETER = "MISSING_PARAMETER"
    PROVIDER_NOT_SUPPORTED = "PROVIDER_NOT_SUPPORTED"
    ID_CANT_BE_SPECIFIED = "ID_CANT_BE_SPECIFIED"
    FILE_EXTRACT_USAGE = "FILE_EXTRACT_USAGE"
    ERROR_RESPONSE_FORMAT = "ERROR_RESPONSE_FORMAT"
    ERROR_JSON_FORMAT = "ERROR_JSON_FORMAT"
    ERROR_RETURN_WHISPER_SERVICE = "ERROR_RETURN_WHISPER_SERVICE"
    ERROR_TIMEOUT_WHISPER_SERVICE = "ERROR_TIMEOUT_WHISPER_SERVICE"
    ERROR_CONNECTING_WHISPER_SERVICE = "ERROR_CONNECTING_WHISPER_SERVICE"
    ERROR_INSIDE_WHISPER_SERVICE = "ERROR_INSIDE_WHISPER_SERVICE"
    MESSAGE_NOT_FOUND = "MESSAGE_NOT_FOUND"
    ISSUE_STATUS_NOT_FOUND = "ISSUE_STATUS_NOT_FOUND"
    ISSUE_STATUS_KEY_TAKEN = "ISSUE_STATUS_KEY_TAKEN"
    ISSUE_STATUS_PROTECTED = "ISSUE_STATUS_PROTECTED"
    ISSUE_STATUS_ORDER_INVALID = "ISSUE_STATUS_ORDER_INVALID"
    ERROR_EXTRACTING_FROM_FILE = "ERROR_EXTRACTING_FROM_FILE"
    ML_EXTRACT_CONFIGURATION_INVALID = "ML_EXTRACT_CONFIGURATION_INVALID"
    ML_EXTRACT_QUERY_FAILED = "ML_EXTRACT_QUERY_FAILED"
    ML_EXTRACT_FILE_UNAVAILABLE = "ML_EXTRACT_FILE_UNAVAILABLE"
    ML_EXTRACT_FILE_ENCODING_INVALID = "ML_EXTRACT_FILE_ENCODING_INVALID"
    ML_EXTRACT_FILE_UNSUPPORTED = "ML_EXTRACT_FILE_UNSUPPORTED"
    ML_EXTRACT_FILE_INVALID = "ML_EXTRACT_FILE_INVALID"
    ML_EXTRACT_LIMIT_EXCEEDED = "ML_EXTRACT_LIMIT_EXCEEDED"
    ML_TRAINING_UPLOAD_TOO_LARGE = "ML_TRAINING_UPLOAD_TOO_LARGE"
    ML_TRAINING_SEARCH_TOO_LARGE = "ML_TRAINING_SEARCH_TOO_LARGE"
    ML_TRAINING_JOB_NOT_FOUND = "ML_TRAINING_JOB_NOT_FOUND"
    ML_TRAINING_JOB_ALREADY_RUNNING = "ML_TRAINING_JOB_ALREADY_RUNNING"
    ML_TRAINING_JOB_NEEDS_USER = "ML_TRAINING_JOB_NEEDS_USER"
    ML_EXTRACT_FAILED = "ML_EXTRACT_FAILED"
    ML_TRAINING_DATA_STORAGE_FAILED = "ML_TRAINING_DATA_STORAGE_FAILED"
    ML_MODEL_NOT_FOUND = "ML_MODEL_NOT_FOUND"
    ML_MODEL_NAME_EXISTS = "ML_MODEL_NAME_EXISTS"
    ML_MODEL_VERSION_NOT_FOUND = "ML_MODEL_VERSION_NOT_FOUND"
    ML_MODEL_IN_USE = "ML_MODEL_IN_USE"
    ML_MODEL_VERSION_IS_ACTIVE = "ML_MODEL_VERSION_IS_ACTIVE"
    ML_MODEL_VERSION_NOT_PROMOTABLE = "ML_MODEL_VERSION_NOT_PROMOTABLE"
    ML_MODEL_VERSION_INPUTS_DIFFER = "ML_MODEL_VERSION_INPUTS_DIFFER"
    ML_INFERENCE_INPUT_INVALID = "ML_INFERENCE_INPUT_INVALID"
    ML_MODEL_ARTIFACT_INVALID = "ML_MODEL_ARTIFACT_INVALID"
    ML_PIPELINE_RUN_NOT_PROMOTABLE = "ML_PIPELINE_RUN_NOT_PROMOTABLE"
    INVALID_PKL_FILE = "INVALID_PKL_FILE"
    PKL_FILE_TOO_LARGE = "PKL_FILE_TOO_LARGE"
    ERROR_UPLOAD_FILE_OPEN_AI = "ERROR_UPLOAD_FILE_OPEN_AI"
    ERROR_CREATE_JOB_OPEN_AI = "ERROR_CREATE_JOB_OPEN_AI"
    ERROR_EXIST_JOB_OPEN_AI = "ERROR_EXIST_JOB_OPEN_AI"
    ERROR_MONITOR_JOB_OPEN_AI = "ERROR_MONITOR_JOB_OPEN_AI"
    ERROR_NON_FINE_TUNED = "ERROR_NON_FINE_TUNED"
    ERROR_DELETE_FILE_JOB_PROG_OPEN_AI = "ERROR_DELETE_JOB_OPEN_AI"
    ERROR_DELETE_FILE_OPEN_AI = "ERROR_DELETE_FILE_OPEN_AI"
    ERROR_CANCEL_JOB_OPEN_AI = "ERROR_CANCEL_JOB_OPEN_AI"
    ERROR_DELETE_MODEL = "ERROR_DELETE_MODEL"
    ERROR_FETCH_FILES_OPEN_AI = "ERROR_FETCH_FILES_OPEN_AI"
    ERROR_JOB_OPEN_AI_EVENT = "ERROR_JOB_OPEN_AI_EVENT"
    ERROR_JOB_NOT_FOUND = "ERROR_JOB_NOT_FOUND"
    ERROR_JOB_EVENTS = "ERROR_JOB_EVENTS"
    ERROR_ACTIVE_JOB_EVENTS_SYNC = "ERROR_ACTIVE_JOB_EVENTS_SYNC"
    ERROR_JOB_EVENTS_SYNC = "ERROR_ERROR_JOB_EVENTS_SYNC"
    ERROR_JOB_EVENT_BY_ID = "ERROR_JOB_EVENT_BY_ID"
    ERROR_GENERATE_TRAINING_FILE = "ERROR_GENERATE_TRAINING_FILE"
    ERROR_TRAINING_FILE_TOO_LARGE = "ERROR_TRAINING_FILE_TOO_LARGE"
    ERROR_UPLOAD_FILE_BEDROCK = "ERROR_UPLOAD_FILE_BEDROCK"
    ERROR_CREATE_JOB_BEDROCK = "ERROR_CREATE_JOB_BEDROCK"
    ERROR_MONITOR_JOB_BEDROCK = "ERROR_MONITOR_JOB_BEDROCK"
    ERROR_CANCEL_JOB_BEDROCK = "ERROR_CANCEL_JOB_BEDROCK"
    ERROR_DEPLOY_MODEL_BEDROCK = "ERROR_DEPLOY_MODEL_BEDROCK"
    ERROR_UNDEPLOY_MODEL_BEDROCK = "ERROR_UNDEPLOY_MODEL_BEDROCK"
    ERROR_BEDROCK_NOT_CONFIGURED = "ERROR_BEDROCK_NOT_CONFIGURED"
    ERROR_BEDROCK_TRAINING_DATA_FORBIDDEN = "ERROR_BEDROCK_TRAINING_DATA_FORBIDDEN"
    CUSTOMER_NOT_FOUND = "CUSTOMER_NOT_FOUND"
    CUSTOMER_ALREADY_EXISTS = "CUSTOMER_ALREADY_EXISTS"
    RECAPTCHA_VERIFICATION_FAILED = "RECAPTCHA_VERIFICATION_FAILED"
    RECAPTCHA_MISCONFIGURED = "RECAPTCHA_MISCONFIGURED"
    INVALID_FILE_PATH = "INVALID_FILE_PATH"
    NO_LLM_PROVIDER_CONFIGURATION_FOUND = "NO_LLM_PROVIDER_CONFIGURATION_FOUND"
    LLM_CONTEXT_LENGTH_EXCEEDED = "LLM_CONTEXT_LENGTH_EXCEEDED"
    LLM_RATE_LIMIT_EXCEEDED = "LLM_RATE_LIMIT_EXCEEDED"
    LLM_QUOTA_EXCEEDED = "LLM_QUOTA_EXCEEDED"
    LLM_BILLING_LIMIT_REACHED = "LLM_BILLING_LIMIT_REACHED"
    LLM_INVALID_API_KEY = "LLM_INVALID_API_KEY"
    LLM_AUTHENTICATION_FAILED = "LLM_AUTHENTICATION_FAILED"
    FILE_MANAGER_INITIALIZATION_FAILED = "FILE_MANAGER_INITIALIZATION_FAILED"
    TRANSLATION_ALREADY_EXISTS = "TRANSLATION_ALREADY_EXISTS"
    LANGUAGE_ALREADY_EXISTS = "LANGUAGE_ALREADY_EXISTS"
    INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"
    EMPTY_MESSAGES_FOR_CONVERSATION = "EMPTY_MESSAGES"
    TEST_CASES_HAVE_RESULTS = "TEST_CASES_HAVE_RESULTS"
    AZURE_INIT_FAILED = "AZURE_INIT_FAILED"
    LLM_PROVIDER_RESIDENCY_VIOLATION = "LLM_PROVIDER_RESIDENCY_VIOLATION"
    SSO_MICROSOFT_DISABLED = "SSO_MICROSOFT_DISABLED"
    SSO_MICROSOFT_OAUTH_ERROR = "SSO_MICROSOFT_OAUTH_ERROR"
    SSO_MICROSOFT_USER_DENIED = "SSO_MICROSOFT_USER_DENIED"
    SSO_MICROSOFT_REDIRECT_NOT_ALLOWED = "SSO_MICROSOFT_REDIRECT_NOT_ALLOWED"
    SSO_MICROSOFT_NOT_CONFIGURED = "SSO_MICROSOFT_NOT_CONFIGURED"
    LLM_USAGE_CONTROL_NOT_FOUND = "LLM_USAGE_CONTROL_NOT_FOUND"
    LLM_USAGE_CAPTURE_NOT_ENABLED = "LLM_USAGE_CAPTURE_NOT_ENABLED"
    LLM_COST_RATE_ALREADY_EXISTS = "LLM_COST_RATE_ALREADY_EXISTS"
    LLM_CATALOG_MODEL_ALREADY_EXISTS = "LLM_CATALOG_MODEL_ALREADY_EXISTS"
    LLM_CATALOG_UNKNOWN_PROVIDER = "LLM_CATALOG_UNKNOWN_PROVIDER"
    LLM_CATALOG_PROVIDER_HAS_NO_MODEL_FIELD = "LLM_CATALOG_PROVIDER_HAS_NO_MODEL_FIELD"
    PROMPT_CONTEXT_INVALID = "PROMPT_CONTEXT_INVALID"
    PROMPT_FIELD_NOT_SUPPORTED = "PROMPT_FIELD_NOT_SUPPORTED"
    PROMPT_VERSION_CONFLICT = "PROMPT_VERSION_CONFLICT"
    PROMPT_EVAL_TECHNIQUE_UNSUPPORTED = "PROMPT_EVAL_TECHNIQUE_UNSUPPORTED"
    PROMPT_CASE_SELECTION_INVALID = "PROMPT_CASE_SELECTION_INVALID"
    PROMPT_OPTIMIZE_UNUSABLE = "PROMPT_OPTIMIZE_UNUSABLE"
    PROMPT_EXECUTION_TIMEOUT = "PROMPT_EXECUTION_TIMEOUT"
    PROMPT_MODEL_CALL_FAILED = "PROMPT_MODEL_CALL_FAILED"
    PROMPT_GOLD_DATASET_INVALID = "PROMPT_GOLD_DATASET_INVALID"
    METADATA_KEY_CONFLICT = "METADATA_KEY_CONFLICT"


ERROR_MESSAGES = {
    "en": {
        ErrorKey.INTERNAL_ERROR: "An internal server error occurred. Please try again later.",
        ErrorKey.TOOL_USAGE_CONFIG_INVALID: "The tool usage configuration could not be resolved to canonical tool ids.",
        ErrorKey.RULE_CONFIG_INVALID: "The evaluation rule configuration is not valid.",
        ErrorKey.EVALUATION_TARGET_NOT_A_VERSION: "The target workflow is not a version of the evaluation's workflow.",
        ErrorKey.EVALUATION_WORKFLOW_REQUIRED: "This evaluation has no workflow. Edit it and choose a workflow.",
        ErrorKey.EVALUATION_TECHNIQUES_REQUIRED: "Add at least one check or method to the evaluation.",
        ErrorKey.EVALUATION_BUNDLE_INVALID: "The evaluation bundle is invalid or could not be imported.",
        ErrorKey.DATASET_FILE_IMPORT_INVALID: "The dataset files could not be imported.",
        ErrorKey.NOT_FOUND: "The requested resource was not found.",
        ErrorKey.AUDIT_LOG_NOT_FOUND: "The requested log was not found.",
        ErrorKey.SENTIMENT_OBJECT_STRUCTURE: "Sentiment object must have 'positive', 'neutral', and 'negative' fields.",
        ErrorKey.AGENT_NOT_FOUND: "Agent not found.",
        ErrorKey.TEMPLATE_NOT_FOUND: "Template not found.",
        ErrorKey.TEMPLATE_INVALID: "The template is invalid or cannot be used.",
        ErrorKey.TEMPLATE_NODE_IDS_INVALID: "This template can't be reviewed. Each block needs a unique text ID.",
        ErrorKey.TEMPLATE_MARKETPLACE_DISABLED: "The Template Marketplace is turned off for this tenant.",
        ErrorKey.INVALID_FILE_FORMAT: "Invalid file format.",
        ErrorKey.NO_SELECTED_FILE: "No selected file",
        ErrorKey.INVALID_RECORDED_AT: "Invalid recorded_at format. Use ISO 8601: YYYY-MM-DDTHH:MM:SSZ",
        ErrorKey.RECORDING_NOT_FOUND: "Recording not found.",
        ErrorKey.TRANSCRIPT_NOT_FOUND: "Transcript not found.",
        ErrorKey.TRANSCRIPT_EMPTY: "Transcript is empty.",
        ErrorKey.MISSING_TRANSCR_OR_QUEST: "Missing transcror or question.",
        ErrorKey.FILE_NOT_FOUND: "File not found.",
        ErrorKey.NO_ANALYZED_AUDIO: "No analyzed audio data found.",
        ErrorKey.MISSING_FIELD_UPLOAD_AUDIO: "Missing file, agent_id, or recorded_at.",
        ErrorKey.USERNAME_ALREADY_EXISTS: "Username already exists.",
        ErrorKey.USER_NOT_FOUND: "User not found.",
        ErrorKey.USER_CANNOT_DELETE_SELF: "You cannot delete your own account.",
        ErrorKey.USER_ROLES_REQUIRED: "At least one role is required.",
        ErrorKey.OPERATOR_NOT_FOUND: "Operator not found.",
        ErrorKey.TRANSCRIPT_PARSE_ERROR: "There was an error parsing the transcript. Summary, title or metrics may be missing.",
        ErrorKey.INVALID_USERNAME_OR_PASSWORD: "Invalid username or password.",
        ErrorKey.INSUFFICIENT_PERMISSIONS: "Insufficient permissions for this action.",
        ErrorKey.API_KEY_MISSING: "Api key is required.",
        ErrorKey.INVALID_API_KEY: "Invalid API key.",
        ErrorKey.API_KEY_EXPIRED: "This API key has expired.",
        ErrorKey.COULD_NOT_VALIDATE_CREDENTIALS: "Could not validate credentials.",
        ErrorKey.EXPIRED_TOKEN: "Token has expired.",
        ErrorKey.NOT_AUTHENTICATED: "Not authenticated. Provide API Key or Login.",
        ErrorKey.NOT_AUTHORIZED: "Not authorized.",
        ErrorKey.ERROR_CREATE_TOKEN: "Error creating token.",
        ErrorKey.QUOTA_EXCEEDED: "Quota exceeded.",
        ErrorKey.FILE_TYPE_NOT_ALLOWED: f"File type not allowed. Allowed file types: {settings.SUPPORTED_AUDIO_FORMATS}",
        ErrorKey.FILE_SIZE_TOO_LARGE: f"File too large. Max allowed is {settings.MAX_CONTENT_LENGTH // (1024 * 1024)}MB.",
        ErrorKey.MISSING_OPEN_AI_API_KEY: "Missing OpenAI API Key. Set 'OPENAI_API_KEY' as an environment variable.",
        ErrorKey.GPT_RETURNED_INCOMPLETE_RESULT: "Parsing returned incomplete or invalid result.",
        ErrorKey.GPT_FAILED_JSON_PARSING: "Failed to parse GPT response as JSON after multiple attempts.",
        ErrorKey.GPT_TRANSCRIPT_QUESTION_ERROR: "Error while calling GPT for question answering.",
        ErrorKey.USER_TYPE_NOT_FOUND: "User type not found.",
        ErrorKey.ROLE_NOT_FOUND: "Role not found.",
        ErrorKey.ROLE_CANNOT_DELETE_IN_USE: (
            "This role cannot be deleted while it is assigned to users or API keys. "
            "Remove those assignments first."
        ),
        ErrorKey.INVALID_USER: "Invalid user.",
        ErrorKey.API_KEY_NOT_FOUND: "Api key not found.",
        ErrorKey.API_KEY_NAME_EXISTS: "An API key with this name already exists.",
        ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE: "Not authorized to access this resource.",
        ErrorKey.PERMISSION_NOT_FOUND: "Permission not found.",
        ErrorKey.PERMISSION_ALREADY_EXISTS: "Permission already exists.",
        ErrorKey.ROLE_PERMISSION_NOT_FOUND: "Role Permission not found.",
        ErrorKey.ROLE_NOT_ALLOWED: "You're not allowed to assign this role.",
        ErrorKey.ADMIN_ONLY_PERMISSION: "This permission can only be assigned to the admin role.",
        ErrorKey.CONVERSATION_NOT_FOUND: "Conversation not found.",
        ErrorKey.CONVERSATION_FINALIZED: "Conversation already finalized.",
        ErrorKey.CONVERSATION_TAKEN_OVER: "Conversation already taken over.",
        ErrorKey.CONVERSATION_TAKEN_OVER_OTHER: "Conversation already taken over by another user.",
        ErrorKey.DATASOURCE_NOT_FOUND: "Datasource not found.",
        ErrorKey.READ_ONLY_SQL_BLOCKED: "This SQL was rejected because it is not read-only.",
        ErrorKey.LLM_PROVIDER_NOT_FOUND: "LLM Provider not found.",
        ErrorKey.LLM_PROVIDER_INACTIVE: "This model is inactive. Pick another model.",
        ErrorKey.LLM_ANALYST_NOT_FOUND: "LLM Analyst not found.",
        ErrorKey.LLM_ANALYST_INACTIVE: "LLM Analyst is inactive.",
        ErrorKey.FALLBACK_CHAIN_NOT_FOUND: "Fallback chain not found.",
        ErrorKey.FALLBACK_CHAIN_INVALID_PROVIDER: "Fallback chain references an LLM provider that does not exist.",
        ErrorKey.LLM_PROVIDER_IN_USE_BY_CHAIN: "This LLM provider is used by one or more fallback chains. Remove it from those chains before deleting.",
        ErrorKey.NOT_AUTHORIZED_TO_TAKE_OVER: "You are not authorized to take over conversations.",
        ErrorKey.TOOL_NOT_FOUND: "Tool not found.",
        ErrorKey.TOOL_CREATION_FAILED: "Tool creation failed.",
        ErrorKey.TOOL_UPDATE_FAILED: "Tool update failed.",
        ErrorKey.TOOL_DELETION_FAILED: "Tool deletion failed.",
        ErrorKey.KB_NOT_FOUND: "KB not found.",
        ErrorKey.AGENT_NOT_ACTIVE: "Agent is not active.",
        # ErrorKey.MISSING_API_KEY_LLM_PROVIDER: "Missing Api Key in connection data.",
        ErrorKey.EMAIL_ALREADY_EXISTS: "Email already exists.",
        ErrorKey.ENTRA_OID_IN_USE: "This Microsoft Entra object ID is already linked to another user.",
        ErrorKey.AGENT_INACTIVE: "Agent is inactive.",
        ErrorKey.TRANSCRIPT_ERROR_PARSING: "Couldn't parse transcript, please try again later.",
        ErrorKey.APP_SETTINGS_NOT_FOUND: "App Settings not found.",
        ErrorKey.FEATURE_FLAG_NOT_FOUND: "Feature Flags not found.",
        ErrorKey.WORKFLOW_NOT_FOUND: "The workflow could not be found.",
        ErrorKey.WORKFLOW_VERSION_ACTIVE: "This version is active. Activate another version before deleting it.",
        ErrorKey.WORKFLOW_VERSION_IN_USE_BY_MCP_SERVER: (
            "This version cannot be deleted while an MCP server exposes it as a tool ({0}). "
            "Remove those tools first."
        ),
        ErrorKey.WORKFLOW_VERSION_IN_USE_BY_ML_MODEL: (
            "This version cannot be deleted while an ML model's pipeline configuration uses it ({0}). "
            "Remove those configurations first."
        ),
        ErrorKey.AGENT_IN_USE_BY_ML_MODEL: (
            "This agent cannot be deleted while an ML model's pipeline configuration uses one of its "
            "workflow versions ({0}). Remove those configurations first."
        ),
        ErrorKey.FILE_IN_USE_BY_ML_MODEL: (
            "This file cannot be deleted while an ML model or model version uses it ({0}). "
            "Delete those models first."
        ),
        ErrorKey.OPERATOR_ROLE_MISSING: "Operator role missing.",
        ErrorKey.CREATE_USER_TYPE_IN_MENU: "Operators and ai agents should be created in their specific menus.",
        ErrorKey.LOGIN_ERROR_CONSOLE_USER: "Failed to give access for console type user.",
        ErrorKey.INVALID_API_KEY_ENCRYPTION: "Invalid API key encryption.",
        ErrorKey.CONVERSATION_MUST_START_EMPTY: "Conversation must start empty.",
        ErrorKey.FORCE_PASSWORD_UPDATE: "Please update your password to continue.",
        ErrorKey.MISSING_URL: "Missing URL.",
        ErrorKey.INVALID_USER_CONSOLE: "Invalid user console type.",
        ErrorKey.FINALIZE_LEGRA_NOT_ENABLED: "Cannot finalize knowledge base with legra disabled.",
        ErrorKey.REQUIRED_INTERVAL_VALUES: "The fields hostility_neutral_max and hostility_positive_max are required "
        "when filtering by sentiment.",
        ErrorKey.FAIL_CREATE_EVENT_OFFICE_365: "Failed to create event with office 365.",
        ErrorKey.MISSING_DATA_SOURCE_ID: "Missing data source ID.",
        ErrorKey.TOO_MANY_RESULTS: "Too many results requested, maximum is 100.",
        ErrorKey.FAIL_SEARCH_EVENT_OFFICE_365: "Failed to search event with office 365.",
        ErrorKey.MISSING_PARAMETER: "Missing parameter.",
        ErrorKey.PROVIDER_NOT_SUPPORTED: "The provider is not supported.",
        ErrorKey.ID_CANT_BE_SPECIFIED: "Cant specify id for new conversation.",
        ErrorKey.FILE_EXTRACT_USAGE: "Provide either (path) or (filename and content).",
        ErrorKey.ERROR_RESPONSE_FORMAT: "Invalid response format from service.",
        ErrorKey.ERROR_JSON_FORMAT: "Invalid json format from service.",
        ErrorKey.ERROR_RETURN_WHISPER_SERVICE: "Failed status code from transcription service.",
        ErrorKey.ERROR_TIMEOUT_WHISPER_SERVICE: "Failed to connect to service, timeout.",
        ErrorKey.ERROR_CONNECTING_WHISPER_SERVICE: "Error connecting to transcription service.",
        ErrorKey.ERROR_INSIDE_WHISPER_SERVICE: "An error occurred in transcription service.",
        ErrorKey.MESSAGE_NOT_FOUND: "Message not found.",
        ErrorKey.ISSUE_STATUS_NOT_FOUND: "Issue status not found or no longer active.",
        ErrorKey.ISSUE_STATUS_KEY_TAKEN: "An issue status with this key already exists.",
        ErrorKey.ISSUE_STATUS_PROTECTED: "The default issue status cannot be non-active or moved out of To Do.",
        ErrorKey.ISSUE_STATUS_ORDER_INVALID: "The order must list every active issue status exactly once.",
        ErrorKey.ERROR_EXTRACTING_FROM_FILE: "Failed to extract text from file.",
        ErrorKey.ML_EXTRACT_CONFIGURATION_INVALID: "Train Data Source configuration is incomplete.",
        ErrorKey.ML_EXTRACT_QUERY_FAILED: "Could not run the Train Data Source query.",
        ErrorKey.ML_EXTRACT_FILE_UNAVAILABLE: "The uploaded training file is no longer available.",
        ErrorKey.ML_EXTRACT_FILE_ENCODING_INVALID: (
            "The uploaded CSV uses an unsupported character encoding."
        ),
        ErrorKey.ML_EXTRACT_FILE_UNSUPPORTED: "This training file type is not supported.",
        ErrorKey.ML_EXTRACT_FILE_INVALID: "The uploaded training file could not be read.",
        ErrorKey.ML_EXTRACT_LIMIT_EXCEEDED: "Training data extraction limit exceeded.",
        ErrorKey.ML_TRAINING_UPLOAD_TOO_LARGE: "The training data file is too large to upload.",
        ErrorKey.ML_TRAINING_SEARCH_TOO_LARGE: "The hyperparameter search is too large to run.",
        ErrorKey.ML_TRAINING_JOB_NOT_FOUND: "The training job was not found or has expired.",
        ErrorKey.ML_TRAINING_JOB_ALREADY_RUNNING: "You already have a training job running.",
        ErrorKey.ML_TRAINING_JOB_NEEDS_USER: "Testing a model training needs a signed-in user.",
        ErrorKey.ML_EXTRACT_FAILED: (
            "Train Data Source could not complete the test. "
            "Check its configuration and try again."
        ),
        ErrorKey.ML_TRAINING_DATA_STORAGE_FAILED: "Could not reach file storage for the training data.",
        ErrorKey.ML_MODEL_NOT_FOUND: "ML model not found.",
        ErrorKey.ML_MODEL_NAME_EXISTS: "A model with this name already exists.",
        ErrorKey.ML_MODEL_VERSION_NOT_FOUND: "This version of the model was not found.",
        ErrorKey.ML_MODEL_IN_USE: (
            "This model cannot be deleted while workflows use it ({0}). "
            "Remove it from their ML Model Inference nodes first."
        ),
        ErrorKey.ML_MODEL_VERSION_IS_ACTIVE: "The Active version can't be retired. Make another version Active first.",
        ErrorKey.ML_MODEL_VERSION_NOT_PROMOTABLE: "This version of the model can't be made Active this way.",
        ErrorKey.ML_MODEL_VERSION_INPUTS_DIFFER: (
            "This version's inputs differ from the Active version's. Confirm to make it Active anyway."
        ),
        ErrorKey.ML_INFERENCE_INPUT_INVALID: "ML model inference received invalid input values.",
        ErrorKey.ML_MODEL_ARTIFACT_INVALID: "The model file does not match the registered features or target.",
        ErrorKey.ML_PIPELINE_RUN_NOT_PROMOTABLE: "This pipeline run cannot safely replace the model artifact.",
        ErrorKey.INVALID_PKL_FILE: "Only .pkl files are allowed.",
        ErrorKey.PKL_FILE_TOO_LARGE: "PKL file too large. Maximum size is 500MB.",
        ErrorKey.ERROR_UPLOAD_FILE_OPEN_AI: "Failed to upload file to OpenAI.",
        ErrorKey.ERROR_CREATE_JOB_OPEN_AI: "Failed to create job openai.",
        ErrorKey.ERROR_EXIST_JOB_OPEN_AI: "Job not found.",
        ErrorKey.ERROR_MONITOR_JOB_OPEN_AI: "There was an error fetching the job.",
        ErrorKey.ERROR_JOB_OPEN_AI_EVENT: "There was an error fetching the job events.",
        ErrorKey.ERROR_DELETE_FILE_JOB_PROG_OPEN_AI: "There was an error deleting the file, job in progress.",
        ErrorKey.ERROR_DELETE_FILE_OPEN_AI: "There was an error deleting the file.",
        ErrorKey.ERROR_CANCEL_JOB_OPEN_AI: "There was an error canceling the job.",
        ErrorKey.ERROR_NON_FINE_TUNED: "Can't delete non fine-tuned model.",
        ErrorKey.ERROR_DELETE_MODEL: "There was an error deleting model.",
        ErrorKey.ERROR_FETCH_FILES_OPEN_AI: "Failed to fetch files from OpenAI.",
        ErrorKey.ERROR_JOB_NOT_FOUND: "Job not found in DB.",
        ErrorKey.ERROR_JOB_EVENTS: "There was an error fetching job events.",
        ErrorKey.ERROR_ACTIVE_JOB_EVENTS_SYNC: "There was an error syncing active job events.",
        ErrorKey.ERROR_JOB_EVENTS_SYNC: "There was an error syncing job events.",
        ErrorKey.ERROR_GENERATE_TRAINING_FILE: "Failed to generate training file from conversations.",
        ErrorKey.ERROR_TRAINING_FILE_TOO_LARGE: "Generated training file exceeds the 512 MB limit. Select fewer conversations.",
        ErrorKey.ERROR_JOB_EVENT_BY_ID: "There was an error fetching job events for this job id.",
        ErrorKey.ERROR_UPLOAD_FILE_BEDROCK: "Failed to upload training data to S3 for Bedrock.",
        ErrorKey.ERROR_CREATE_JOB_BEDROCK: "Failed to create Bedrock fine-tuning job.",
        ErrorKey.ERROR_MONITOR_JOB_BEDROCK: "There was an error fetching the Bedrock job.",
        ErrorKey.ERROR_CANCEL_JOB_BEDROCK: "There was an error stopping the Bedrock job.",
        ErrorKey.ERROR_DEPLOY_MODEL_BEDROCK: "Failed to deploy the customized Bedrock model.",
        ErrorKey.ERROR_UNDEPLOY_MODEL_BEDROCK: "Failed to undeploy the customized Bedrock model.",
        ErrorKey.ERROR_BEDROCK_NOT_CONFIGURED: "Bedrock fine-tuning is not configured. Set the IAM role ARN and S3 bucket.",
        ErrorKey.ERROR_BEDROCK_TRAINING_DATA_FORBIDDEN: "Training data must be uploaded through this app and belong to your account.",
        ErrorKey.CUSTOMER_NOT_FOUND: "Customer not found.",
        ErrorKey.CUSTOMER_ALREADY_EXISTS: "A customer with this external ID already exists.",
        ErrorKey.RECAPTCHA_VERIFICATION_FAILED: "reCAPTCHA verification failed. Please try again.",
        ErrorKey.RECAPTCHA_MISCONFIGURED: "Chat is unavailable: reCAPTCHA is enabled but its service account is not set up correctly. Please contact the administrator.",
        ErrorKey.INVALID_FILE_PATH: "Invalid file path.",
        ErrorKey.NO_LLM_PROVIDER_CONFIGURATION_FOUND: "No LLM provider configuration found.",
        ErrorKey.LLM_CONTEXT_LENGTH_EXCEEDED: "The input is too long for the model's context window. Please reduce the message length.",
        ErrorKey.LLM_RATE_LIMIT_EXCEEDED: "Rate limit exceeded for the LLM provider. Please try again later.",
        ErrorKey.LLM_QUOTA_EXCEEDED: "API quota exceeded for the LLM provider. Please check your usage limits.",
        ErrorKey.LLM_BILLING_LIMIT_REACHED: "Billing limit reached for the LLM provider. Please update your billing settings.",
        ErrorKey.LLM_INVALID_API_KEY: "Invalid API key for the LLM provider.",
        ErrorKey.LLM_AUTHENTICATION_FAILED: "Authentication failed with the LLM provider. Please check your credentials.",
        ErrorKey.FILE_MANAGER_INITIALIZATION_FAILED: "Failed to initialize file manager service.",
        ErrorKey.TRANSLATION_ALREADY_EXISTS: "A translation with this key already exists.",
        ErrorKey.LANGUAGE_ALREADY_EXISTS: "A language with this code already exists.",
        ErrorKey.INTERNAL_SERVER_ERROR: "An internal server error occurred. Please try again later.",
        ErrorKey.EMPTY_MESSAGES_FOR_CONVERSATION: "No messages were found for this conversation.",
        ErrorKey.TEST_CASES_HAVE_RESULTS: "This dataset has cases with existing evaluation results. "
                                          "Delete the related evaluations first, then try again.",
        ErrorKey.AZURE_INIT_FAILED: "Azure initialization failed.",
        ErrorKey.LLM_PROVIDER_RESIDENCY_VIOLATION: (
            "The selected LLM provider does not satisfy this tenant's data residency policy. "
            "Ensure the provider's allowed regions include a region permitted for this tenant."
        ),
        ErrorKey.SSO_MICROSOFT_DISABLED: "Microsoft SSO is not enabled on this server.",
        ErrorKey.SSO_MICROSOFT_OAUTH_ERROR: "Microsoft sign-in failed. Please try again or contact support.",
        ErrorKey.SSO_MICROSOFT_USER_DENIED: "Your account is not provisioned for GenAssist. Contact an administrator.",
        ErrorKey.SSO_MICROSOFT_REDIRECT_NOT_ALLOWED: "SSO redirect target is not allowed by server configuration.",
        ErrorKey.SSO_MICROSOFT_NOT_CONFIGURED: "Microsoft SSO is enabled but required settings are missing.",
        ErrorKey.LLM_USAGE_CONTROL_NOT_FOUND: "LLM usage control state is not initialized.",
        ErrorKey.LLM_USAGE_CAPTURE_NOT_ENABLED: "LLM usage capture must be activated first.",
        ErrorKey.LLM_COST_RATE_ALREADY_EXISTS: "A rate for this provider and model already exists.",
        ErrorKey.LLM_CATALOG_MODEL_ALREADY_EXISTS: "This model is already registered for that provider.",
        ErrorKey.LLM_CATALOG_UNKNOWN_PROVIDER: "Unknown LLM provider type: {0}.",
        ErrorKey.LLM_CATALOG_PROVIDER_HAS_NO_MODEL_FIELD: "The {0} provider type has no model field to extend.",
        ErrorKey.SUB_AGENT_SESSION_STALE: "The workflow changed while a sub-agent conversation was in progress. Please start a new message.",
        ErrorKey.SUB_AGENT_INVALID_TOPOLOGY: "The sub-agent connections in this workflow are invalid: {0}",
        ErrorKey.SUB_AGENT_INVALID_CONFIG: "A sub-agent in this workflow is misconfigured: {0}",
        ErrorKey.LOOP_INVALID_TOPOLOGY: "A loop in this workflow is not connected correctly: {0}",
        ErrorKey.METADATA_KEY_CONFLICT: "The metadata key '{1}' can't be set because '{0}' is not an object.",
        ErrorKey.PROMPT_CONTEXT_INVALID: "The prompt context is not valid for this workflow.",
        ErrorKey.PROMPT_FIELD_NOT_SUPPORTED: "This node has no editable prompt field with that name.",
        ErrorKey.PROMPT_VERSION_CONFLICT: "Another save completed first. Try again.",
        # No braces in any message: get_error_message calls .format() unconditionally.
        ErrorKey.PROMPT_EVAL_TECHNIQUE_UNSUPPORTED: "This matching technique is not available for an isolated prompt check.",
        ErrorKey.PROMPT_CASE_SELECTION_INVALID: "The selected gold dataset cases are not valid for this run.",
        ErrorKey.PROMPT_OPTIMIZE_UNUSABLE: "The model did not return a usable prompt suggestion.",
        ErrorKey.PROMPT_EXECUTION_TIMEOUT: "The prompt check did not finish within the time budget.",
        ErrorKey.PROMPT_MODEL_CALL_FAILED: "The LLM provider call failed.",
        ErrorKey.PROMPT_GOLD_DATASET_INVALID: "The gold dataset is missing or has no cases.",
        },
    "fr": {
        ErrorKey.INTERNAL_ERROR: "Une erreur interne du serveur est survenue. Veuillez réessayer plus tard.",
        ErrorKey.READ_ONLY_SQL_BLOCKED: "Ce SQL a été rejeté car il n'est pas en lecture seule.",
        ErrorKey.ML_EXTRACT_CONFIGURATION_INVALID: (
            "La configuration de la source de données d'entraînement est incomplète."
        ),
        ErrorKey.ML_EXTRACT_QUERY_FAILED: (
            "Impossible d'exécuter la requête de la source de données d'entraînement."
        ),
        ErrorKey.ML_EXTRACT_FILE_UNAVAILABLE: (
            "Le fichier de données d'entraînement téléversé n'est plus disponible."
        ),
        ErrorKey.ML_EXTRACT_FILE_ENCODING_INVALID: (
            "Le fichier CSV téléversé utilise un encodage de caractères non pris en charge."
        ),
        ErrorKey.ML_EXTRACT_FILE_UNSUPPORTED: (
            "Ce type de fichier de données d'entraînement n'est pas pris en charge."
        ),
        ErrorKey.ML_EXTRACT_FILE_INVALID: (
            "Le fichier de données d'entraînement téléversé n'a pas pu être lu."
        ),
        ErrorKey.ML_EXTRACT_LIMIT_EXCEEDED: (
            "La limite d'extraction des données d'entraînement a été dépassée."
        ),
        ErrorKey.ML_TRAINING_UPLOAD_TOO_LARGE: (
            "Le fichier de données d'entraînement est trop volumineux pour être téléversé."
        ),
        ErrorKey.ML_TRAINING_SEARCH_TOO_LARGE: (
            "La recherche d'hyperparamètres est trop grande pour être exécutée."
        ),
        ErrorKey.ML_TRAINING_JOB_NOT_FOUND: (
            "La tâche d'entraînement est introuvable ou a expiré."
        ),
        ErrorKey.ML_TRAINING_JOB_ALREADY_RUNNING: (
            "Vous avez déjà une tâche d'entraînement en cours."
        ),
        ErrorKey.ML_TRAINING_JOB_NEEDS_USER: (
            "Le test d'un entraînement de modèle nécessite un utilisateur connecté."
        ),
        ErrorKey.ML_EXTRACT_FAILED: (
            "La source de données d'entraînement n'a pas pu terminer le test. "
            "Vérifiez sa configuration et réessayez."
        ),
        ErrorKey.ML_TRAINING_DATA_STORAGE_FAILED: (
            "Impossible d'accéder au stockage de fichiers pour les données d'entraînement."
        ),
        ErrorKey.FILE_MANAGER_INITIALIZATION_FAILED: "Échec de l'initialisation du service de gestion des fichiers.",
        ErrorKey.INTERNAL_SERVER_ERROR: "Une erreur interne du serveur est survenue. Veuillez réessayer plus tard.",
        ErrorKey.SUB_AGENT_SESSION_STALE: "Le workflow a changé pendant une conversation avec un sous-agent. Veuillez démarrer un nouveau message.",
        ErrorKey.SUB_AGENT_INVALID_TOPOLOGY: "Les connexions de sous-agents de ce workflow sont invalides : {0}",
        ErrorKey.SUB_AGENT_INVALID_CONFIG: "Un sous-agent de ce workflow est mal configuré : {0}",
        ErrorKey.LOOP_INVALID_TOPOLOGY: "Une boucle de ce workflow n'est pas connectée correctement : {0}",
        ErrorKey.RECAPTCHA_MISCONFIGURED: "Le chat est indisponible : reCAPTCHA est activé mais son compte de service n'est pas configuré correctement. Veuillez contacter l'administrateur.",
        ErrorKey.METADATA_KEY_CONFLICT: "La clé de métadonnées '{1}' ne peut pas être définie, car '{0}' n'est pas un objet.",
    },
}


def get_error_message(
    error_key: ErrorKey, request: Request = None, lang: str = "en", error_variables: list[str] = None
):
    """
    Retrieves an error message dynamically based on the user's language preference.
    Falls back to DEFAULT_LANGUAGE if no valid language is found.
    """
    error_variables = error_variables or []

    # Ensure error_key is a valid Enum
    if not isinstance(error_key, ErrorKey):
        raise ValueError(f"Invalid error key: {error_key}")

    # Fetch language from request (query param or header)
    user_lang = (request.query_params.get("lang") or request.headers.get("Accept-Language")) if request else lang

    # Use default language if unsupported
    lang = user_lang if user_lang in settings.SUPPORTED_LANGUAGES else settings.DEFAULT_LANGUAGE

    return (ERROR_MESSAGES.get(lang, ERROR_MESSAGES[lang]).get(error_key, error_key.value)).format(*error_variables)


def validate_error_messages():
    """Logs a warning if a language is missing keys instead of failing."""
    base_lang = "en"
    base_keys = set(ERROR_MESSAGES[base_lang].keys())

    for lang, messages in ERROR_MESSAGES.items():
        missing_keys = base_keys - set(messages.keys())
        if missing_keys:
            logger.warning(f"Warning: Missing keys in '{lang}': {missing_keys}")
