import logging
from typing import Optional, Tuple
from urllib.parse import quote, unquote, urlparse

from pydantic import AliasChoices, ConfigDict, Field, computed_field, field_validator
from pydantic_settings import BaseSettings

from app.core.project_path import DATA_VOLUME

# Ceiling for replica reads when DB_READ_STATEMENT_TIMEOUT is unset; the small read pool cannot afford the writer's default.
DEFAULT_READ_STATEMENT_TIMEOUT = 600  # seconds


class ProjectSettings(BaseSettings):
    def __init__(self, **values):
        super().__init__(**values)

    # === Redis Configuration ===
    REDIS_HOST: Optional[str] = None
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: Optional[str] = None  # Auth; included in REDIS_URL when set
    REDIS_USER: Optional[str] = None  # Auth; included in REDIS_URL when set
    REDIS_FOR_CONVERSATION: bool = True
    REDIS_SSL: Optional[bool] = False
    REDIS_OVERRIDE_URL: Optional[str] = None

    # Redis connection pool settings
    REDIS_MAX_CONNECTIONS: int = 10  # Max connections in pool
    REDIS_MAX_CONNECTIONS_FOR_ENDPOINT_CACHE: int = 5  # Used to cache agents, etc, in services
    REDIS_SOCKET_TIMEOUT: int = 10  # Socket timeout in seconds
    REDIS_SOCKET_CONNECT_TIMEOUT: int = 15  # Socket connect timeout in seconds
    REDIS_HEALTH_CHECK_INTERVAL: int = 30  # Health check interval in seconds

    # Memory efficiency settings for Redis conversations
    CONVERSATION_MAX_MEMORY_MESSAGES: int = 50  # Max messages kept in memory
    CONVERSATION_REDIS_EXPIRY_DAYS: int = 30  # Redis data expiration
    # Redis connection pool settings
    # For 300-500 concurrent WebSocket users, 30-40 connections is optimal
    # Each publish takes ~5ms, so connections are rapidly reused

    # Celery Redis connection pool settings
    CELERY_REDIS_MAX_CONNECTIONS: int = 50  # Max connections for the Celery broker
    # Socket bounds for Celery's broker Redis connections; without
    # them a silently dead connection blocks the worker or beat indefinitely.
    CELERY_REDIS_SOCKET_TIMEOUT: int = 30
    CELERY_REDIS_SOCKET_CONNECT_TIMEOUT: int = 15
    # Redelivery delay for unacknowledged messages; above the 2h task timeout
    CELERY_BROKER_VISIBILITY_TIMEOUT: int = 8400
    # Only one beat replica dispatches; the others stand by and take over within the TTL
    CELERY_BEAT_LEADER_LOCK_ENABLED: bool = True
    CELERY_BEAT_LEADER_LOCK_TTL_SECONDS: int = 60
    # The solo pool cannot enforce task time limits; the watchdog stops the worker instead
    CELERY_SOLO_WATCHDOG_ENABLED: bool = True

    # Celery Beat task toggles (enable/disable periodic jobs)
    CELERY_ENABLE_RUN_EXAMPLE_TASK: bool = True
    CELERY_ENABLE_CLEANUP_STALE_CONVERSATIONS_TASK: bool = True
    CELERY_BACKFILL_MISSING_CONVERSATION_ANALYSIS: bool = True
    CELERY_ENABLE_IMPORT_S3_FILES_TASK: bool = True
    CELERY_ENABLE_TRANSCRIBE_S3_FILES_TASK: bool = True
    CELERY_ENABLE_ZENDESK_ANALYSIS_TASK: bool = True
    CELERY_ENABLE_IMPORT_ZENDESK_ARTICLES_TASK: bool = True
    CELERY_ENABLE_IMPORT_SALESFORCE_ARTICLES_TASK: bool = True
    CELERY_ENABLE_IMPORT_SHAREPOINT_FILES_TASK: bool = True
    CELERY_ENABLE_TRANSCRIBE_AUDIO_FILES_FROM_SMB_TASK: bool = True
    CELERY_ENABLE_SYNC_ACTIVE_FINE_TUNING_JOBS_TASK: bool = True
    CELERY_ENABLE_SYNC_ACTIVE_BEDROCK_FINE_TUNING_JOBS_TASK: bool = True
    CELERY_ENABLE_CHECK_SCHEDULED_PIPELINE_RUNS_TASK: bool = True
    CELERY_ENABLE_CHECK_SCHEDULED_WORKFLOW_RUNS_TASK: bool = True
    CELERY_ENABLE_RECONCILE_STUCK_WORKFLOW_RUNS_TASK: bool = True
    # A scheduled run still PENDING after this many seconds is presumed orphaned
    # (its worker never picked it up / crashed before starting) and marked FAILED.
    WORKFLOW_SCHEDULE_PENDING_MAX_AGE_SECONDS: int = 900  # 15 minutes
    # A scheduled run still RUNNING after this many seconds is presumed orphaned
    # (worker died mid-run). Kept above the 2h execution timeout and the broker
    # redelivery delay so a lost run is re-run before it is declared dead.
    WORKFLOW_SCHEDULE_RUNNING_MAX_AGE_SECONDS: int = 9000  # 2h30m
    # Loop node: the most iterations one Loop may run, and the most a single run
    # may spend across all of its loops (bounds nested loops).
    WORKFLOW_LOOP_MAX_ITERATIONS: int = 1000
    WORKFLOW_LOOP_MAX_TOTAL_ITERATIONS: int = 5000
    # Webhook Trigger node ingress (public /webhook/execute/{id} for workflow_trigger rows).
    WEBHOOK_TRIGGER_MAX_BODY_BYTES: int = 1_048_576  # 1 MiB
    WEBHOOK_TRIGGER_HMAC_TOLERANCE_SECONDS: int = 300
    # Evaluation (test) runs use the same orphaned-run reconciliation.
    CELERY_ENABLE_RECONCILE_STUCK_TEST_RUNS_TASK: bool = True
    TEST_RUN_QUEUED_MAX_AGE_SECONDS: int = 900  # 15 minutes
    TEST_RUN_RUNNING_MAX_AGE_SECONDS: int = 9000  # 2h30m, above the broker redelivery delay
    CELERY_ENABLE_SUMMARIZE_FILES_FROM_AZURE_TASK: bool = True
    CELERY_ENABLE_AGGREGATE_AGENT_ANALYTICS_TASK: bool = True
    CELERY_ENABLE_BACKFILL_CUSTOM_ATTRIBUTES_TASK: bool = True
    # Periodic cleanup of stale direct-S3 upload sessions (companion to
    # FILES_DIRECT_S3_UPLOAD_ENABLED). Safe to leave on even when the feature
    # flag is off: with no direct-S3 rows the task simply finds nothing to do.
    CELERY_ENABLE_CLEANUP_STALE_DIRECT_UPLOADS_TASK: bool = True

    # Worker pool. Only "prefork" enforces task time limits and answers health pings
    # during a task; the default worker runs it. The ml worker stays "solo": workflow
    # Python code nodes run user code in a subprocess, which a prefork child (daemonic)
    # is not allowed to start. Task modules load ML libs lazily so the master stays
    # fork-safe either way; test_celery_worker_boot_clean.py guards this.
    CELERY_WORKER_POOL: str = "solo"

    # Role selector for the two-worker split. When True (default), the app includes
    # the ML/evaluation task modules; the "default" worker sets it False and those
    # tasks are routed to the dedicated "ml" queue instead.
    CELERY_INCLUDE_ML_TASKS: bool = True

    # Explicit prefork concurrency (number of child worker processes). Leave None to
    # use Celery's default (CPU count) — but for the prefork "default" worker set a
    # modest value (e.g. 2-4): each child holds its own DB/Redis connections, and
    # background tasks use NullPool (a fresh connection per query), so unbounded
    # concurrency can exhaust Postgres max_connections / Redis maxclients.
    CELERY_WORKER_CONCURRENCY: int | None = None

    # === Conversation Cleanup Settings ===
    CONVERSATION_CLEANUP_STALE_MINUTES: int = 30
    # Backfill gives up on a conversation after 3 runs, each run makes up to 3 LLM calls
    CONVERSATION_ANALYSIS_BACKFILL_MAX_ATTEMPTS: int = 3
    # Only conversations created within 30 days are backfilled, 0 disables the window
    CONVERSATION_ANALYSIS_BACKFILL_MAX_AGE_DAYS: int = 30
    # Minimum 60 minutes wait between runs for one conversation
    CONVERSATION_ANALYSIS_BACKFILL_RETRY_DELAY_MINUTES: int = 60

    # === GDPR Right-to-Erasure ===
    # Default mode used by the admin GDPR delete endpoint when the caller does
    # not pass an explicit `mode` query parameter. Allowed values: "soft",
    # "anonymize", "hard". "soft" preserves backward compatibility because it
    # only flips the existing `is_deleted` flag and scrubs PII, leaving the
    # row in place for a manual hard purge later.
    GDPR_DEFAULT_DELETE_MODE: str = "soft"

    # Number of latest message/audio rows used for in-progress hostility scoring.
    # If the conversation has fewer, or this is 0 or less, all of them are used.
    HOSTILITY_SCORE_MESSAGE_COUNT: int = 20
    # Scored on every Nth customer message
    HOSTILITY_SCORE_EVERY_N_MESSAGES: int = Field(default=3, ge=1)

    FERNET_KEY: Optional[str]

    # === LLM Keys ===
    OPENAI_API_KEY: Optional[str] = None
    GOOGLE_API_KEY: Optional[str] = None
    HUGGINGFACE_TOKEN: Optional[str] = None

    # === Whisper Model Defaults ===
    DEFAULT_WHISPER_MODEL: str = "base.en"
    SUPPORTED_AUDIO_FORMATS: Tuple[str, ...] = (
        "mp3",
        "mp4",
        "mpeg",
        "mpga",
        "m4a",
        "wav",
        "webm",
    )
    WHISPER_TRANSCRIBE_SERVICE: str = "http://localhost:8001/transcribe"
    LOCAL_FINE_TUNE_API_URL: Optional[str] = None
    LOCAL_FINE_TUNE_JWT_SECRET: Optional[str] = None
    LOCAL_FINE_TUNING_CALL_ORIGIN: str = "dev"
    WHISPER_CHUNK_DURATION_MS: int = 5 * 60 * 1000  # 5 minutes in milliseconds
    WHISPER_MAX_PARALLEL_CHUNKS: int = 2  # Max concurrent chunk transcriptions
    WHISPER_TIMEOUT_SECONDS: float = 200.0  # Longest wait for one transcription request

    # === File Storage ===
    UPLOAD_FOLDER: str = str(DATA_VOLUME / "uploads")
    AGENT_FOLDER: str = str(DATA_VOLUME / "uploads/agents")
    RECORDINGS_DIR: str = str(DATA_VOLUME / "recordings")

    # === Limits ===
    # Canonical max request body / upload size (aligned with frontend nginx client_max_body_size).
    MAX_CONTENT_LENGTH: int = 200 * 1024 * 1024  # 200MB
    # Knowledge-base uploads (legacy /upload and chunked /upload-session).
    KNOWLEDGE_MAX_UPLOAD_BYTES: int = 200 * 1024 * 1024  # 200MB
    KNOWLEDGE_UPLOAD_MAX_CHUNK_BYTES: int = 20 * 1024 * 1024  # 20MB per chunk
    # File-manager uploads (canonical). Defaults match knowledge settings for backward compatibility.
    FILES_MAX_UPLOAD_BYTES: int = 100 * 1024 * 1024  # 100MB
    FILES_UPLOAD_MAX_CHUNK_BYTES: int = 20 * 1024 * 1024  # 20MB per chunk
    # Train Data Source extraction ceilings. Workflow nodes may request lower
    # values, but these settings remain the operator-controlled upper bounds.
    ML_EXTRACT_MAX_ROWS: int = 2_000_000
    ML_EXTRACT_MAX_BYTES: int = 2 * 1024**3  # 2 GiB
    # Largest Train Data Source file a user can upload (purpose="training_data"
    # on /file-manager/upload, /upload-session and /upload-session/presign).
    # Other File Manager uploads keep FILES_MAX_UPLOAD_BYTES / MAX_CONTENT_LENGTH.
    # The effective limit never exceeds ML_EXTRACT_MAX_BYTES.
    ML_TRAINING_UPLOAD_MAX_BYTES: int = Field(default=2 * 1024**3, gt=0)  # 2 GiB
    ML_EXTRACT_TIMEOUT_SECONDS: int = Field(
        default=600,
        validation_alias=AliasChoices(
            "ML_EXTRACT_TIMEOUT_SECONDS",
            "ML_EXTRACT_QUERY_TIMEOUT_SECONDS",
        ),
    )
    ML_EXTRACT_CHUNK_ROWS: int = Field(default=2_000, gt=0)
    # CPU cores one Train Model job may use, for cross-validation workers and
    # estimator threads together.
    ML_TRAINING_MAX_CORES: int = Field(default=2, gt=0)
    # Largest hyperparameter search (candidates x cross-validation folds) a
    # Train Model node may run. A bigger search is refused before it starts.
    ML_HPO_MAX_FITS: int = Field(default=1_000, gt=0)
    # What a scheduled run's model needs to go live by itself: how much it must
    # beat the live version and the baseline by (RMSE: a share of theirs, 0.05 is
    # 5% lower; accuracy: 0.02 is 2 points higher), on at least how many
    # validation rows neither version was trained on.
    ML_PROMOTION_MIN_RMSE_IMPROVEMENT: float = Field(default=0.05, ge=0, lt=1)
    ML_PROMOTION_MIN_ACCURACY_GAIN: float = Field(default=0.02, ge=0, lt=1)
    ML_PROMOTION_MIN_VALIDATION_ROWS: int = Field(default=200, gt=0)
    # How long a background training job's status and result stay readable.
    ML_TRAINING_JOB_TTL_SECONDS: int = Field(default=24 * 60 * 60, gt=0)
    # A .json array upload is parsed in one piece (JSON Lines and the other
    # formats stream), so it gets its own, lower ceiling.
    ML_EXTRACT_JSON_MAX_BYTES: int = Field(default=512 * 1024 * 1024, gt=0)
    # Profiling builds an in-memory DataFrame and therefore uses lower limits
    # than a streamed training-data extraction.
    ML_PROFILE_MAX_ROWS: int = Field(default=100_000, gt=0)
    # Direct browser -> S3 presigned PUT uploads (Phase 1: single PUT).
    # Off by default; enables a new opt-in /file-manager/upload-session/presign + /finalize flow
    # used only when FILE_MANAGER_PROVIDER == "s3". Existing /upload and /upload-session paths
    # remain fully functional regardless of this flag.
    FILES_DIRECT_S3_UPLOAD_ENABLED: bool = False
    FILES_DIRECT_S3_PRESIGN_EXPIRES_SECONDS: int = 600  # 10 min
    DEFAULT_WINDOW_SECONDS: int = 60

    # === Language ===
    DEFAULT_LANGUAGE: str = "en"
    SUPPORTED_LANGUAGES: Tuple[str, ...] = ("en",)
    DEFAULT_OPEN_AI_GPT_MODEL: str = "gpt-4o"

    # === Database ===
    DB_HOST: Optional[str]
    DB_USER: Optional[str]
    DB_PASS: Optional[str]
    DB_NAME: Optional[str]
    DB_PORT: Optional[int]
    # Aurora cluster reader endpoint. Empty sends every read to DB_HOST.
    DB_READ_HOST: Optional[str] = None
    CREATE_DB: bool = False
    DB_ASYNC: bool = True
    # SQLAlchemy async engine pool settings
    DB_POOL_SIZE: int = 100
    DB_MAX_OVERFLOW: int = 100
    DB_POOL_TIMEOUT: int = 30  # seconds
    DB_POOL_RECYCLE: int = 1800  # seconds
    # Read-replica pool, per tenant per process. Deliberately smaller than the writer
    # pool: only dashboard, analytics and list queries use it.
    DB_READ_POOL_SIZE: int = 20
    DB_READ_MAX_OVERFLOW: int = 20
    # Fail fast rather than tying a request up waiting for a read connection.
    DB_READ_POOL_TIMEOUT: int = 5  # seconds
    # None uses the writer's ceiling capped at DEFAULT_READ_STATEMENT_TIMEOUT; 0 disables.
    DB_READ_STATEMENT_TIMEOUT: Optional[int] = Field(default=None, ge=0)  # seconds
    # Seconds a client keeps reading from the writer after one of its own writes, so
    # replica lag never hides a change from the user who made it. 0 disables.
    DB_READ_PIN_AFTER_WRITE_SECONDS: int = 5
    # After a replica fault, how long every read is served by the writer before the
    # replica is tried again. 0 keeps reads on the replica. See app/db/replica_health.py.
    DB_READ_FAILURE_COOLDOWN_SECONDS: int = 30
    # Hard ceiling on how long a single interactive (FastAPI) query may run.
    # Prevents runaway searches from pinning DB CPU indefinitely. 0 disables.
    DB_STATEMENT_TIMEOUT: int = 1800  # seconds (30 minutes)
    # Lock wait cap for startup migrations (0 waits forever) and the retries after a lock timeout
    MIGRATION_LOCK_TIMEOUT_SECONDS: int = Field(default=5, ge=0, le=2147483)  # Postgres maximum
    MIGRATION_LOCK_RETRIES: int = Field(default=5, ge=0)
    # Celery workers wait at startup until the databases are at the migration head of
    # this image, so they never query columns a pending migration adds (see migrations.py)
    CELERY_WAIT_FOR_SCHEMA: bool = True
    SCHEMA_WAIT_TIMEOUT_SECONDS: int = Field(default=900, ge=0)
    SCHEMA_WAIT_INTERVAL_SECONDS: int = Field(default=5, ge=1)

    # === Multi-Tenancy ===
    MULTI_TENANT_ENABLED: bool = False
    TENANT_HEADER_NAME: str = "x-tenant-id"
    TENANT_SUBDOMAIN_ENABLED: bool = False

    DEBUG: bool = True
    DEV: bool = False
    FASTAPI_DEBUG: bool = True
    LOG_LEVEL: str = "DEBUG"
    # Datadog logs (JSON on stdout) and trace tags, see app/core/observability/datadog_observability.py.
    # Off by default; only deployments that ship to Datadog turn it on.
    DATADOG_ENABLED: bool = False
    SQLALCHEMY_LOG_LEVEL: str = "ERROR"
    FASTAPI_RUN_PORT: int = 8000
    # Address callers outside the load balancer use, e.g. https://api.example.com/api
    PUBLIC_API_URL: Optional[str] = None
    # Run Alembic migrations on startup
    AUTO_MIGRATE: bool = True
    API_VERSION: Optional[str] = "1.0"
    OPENAPI_PATH: str = "openapi.json"
    WHATSAPP_TOKEN: str = "<enter-value-here>"

    SLACK_TOKEN: str = "<enter-value-here>"
    SLACK_SIGNING_SECRET: str = "<enter-value-here>"

    GMAIL_CLIENT_ID: Optional[str] = "<enter-value-here>"
    GMAIL_CLIENT_SECRET: Optional[str] = "<enter-value-here>"

    MICROSOFT_CLIENT_ID: Optional[str] = "<enter-value-here>"
    MICROSOFT_CLIENT_SECRET: Optional[str] = "<enter-value-here>"
    MICROSOFT_TENANT_ID: Optional[str] = "<enter-value-here>"

    ZENDESK_SUBDOMAIN: Optional[str] = "<enter-value-here>"
    ZENDESK_EMAIL: Optional[str] = "<enter-value-here>"
    ZENDESK_API_TOKEN: Optional[str] = "<enter-value-here>"
    # Zendesk is deprecating API tokens (removed 2027-04-30). OAuth2 client-credentials
    # is the forward path; "api_token" stays the default for backward compatibility.
    ZENDESK_AUTH_METHOD: Optional[str] = "api_token"
    ZENDESK_CLIENT_ID: Optional[str] = None
    ZENDESK_CLIENT_SECRET: Optional[str] = None
    ZENDESK_OAUTH_SCOPE: Optional[str] = "read write"
    ZENDESK_CUSTOM_FIELD_CONVERSATION_ID: Optional[int] = 0

    SALESFORCE_INSTANCE_URL: Optional[str] = None
    SALESFORCE_CLIENT_ID: Optional[str] = None
    SALESFORCE_CLIENT_SECRET: Optional[str] = None

    # Help Center → company Azure DevOps Boards (platform ops; not user App Settings)
    AZURE_DEVOPS_ORGANIZATION_URL: Optional[str] = None
    AZURE_DEVOPS_PROJECT: Optional[str] = None
    AZURE_DEVOPS_PAT: Optional[str] = None
    AZURE_DEVOPS_WORK_ITEM_TYPE: Optional[str] = "Bug"
    AZURE_DEVOPS_FEATURE_WORK_ITEM_TYPE: Optional[str] = None
    AZURE_DEVOPS_TASK_WORK_ITEM_TYPE: Optional[str] = None
    AZURE_DEVOPS_DEFAULT_AREA_PATH: Optional[str] = None
    AZURE_DEVOPS_WEBHOOK_SECRET: Optional[str] = None
    HELP_CENTER_PUBLIC_BASE_URL: Optional[str] = None

    # === SMTP / Email ===
    # Global fallback SMTP account. Used when a tenant has no SMTP entry in its
    # App Settings (mirrors the Zendesk env-var fallback pattern). Per-tenant
    # config in AppSettings (type="SMTP") always takes precedence.
    EMAIL_ENABLED: bool = True  # Master switch; when False, EmailService logs instead of sending.
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587  # 587 = STARTTLS, 465 = implicit TLS, 25 = plain
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM_EMAIL: Optional[str] = None
    SMTP_FROM_NAME: str = "GenAssist"
    SMTP_USE_TLS: bool = True  # STARTTLS for port 587
    SMTP_TIMEOUT: int = 15

    AWS_RECORDINGS_BUCKET: Optional[str] = "genassist-dev-temp-bucket"
    AWS_S3_TEST_BUCKET: Optional[str] = "genassist-dev-temp-bucket"

    # Service calling
    DEFAULT_TIMEOUT: float = 200.0
    CONNECT_TIMEOUT: float = 5.0
    MAX_CONNECTIONS: int = 20
    MAX_KEEPALIVE_CONNECTIONS: int = 10

    # Test credentials
    TEST_USERNAME: Optional[str] = "test"
    TEST_PASSWORD: Optional[str] = "test"

    # NOTE: the former mutable ``BACKGROUND_TASK`` global was removed. Background-task
    # state is now context-local — see ``app.core.tenant_scope.background_task_context``
    # / ``is_background_task`` (avoids the cross-task race under concurrency).
    BEDROCK_MAX_RETRY_QUERY_EMBEDDING: int = 3
    BEDROCK_TIMEOUT_QUERY_EMBEDDING_SECONDS: int = 8

    # S3 data sources without keys use the server's AWS access; keep off on servers shared by several tenants.
    S3_DATA_SOURCES_USE_SERVER_ROLE: bool = False

    # === CORS Configuration ===
    CORS_ALLOWED_ORIGINS: Optional[str] = None  # Comma-separated list of additional allowed origins
    # Optional regex an *unknown* (per-agent) Origin must match before AgentCORSMiddleware
    # will reflect it with Access-Control-Allow-Credentials. When unset, dynamic origins are
    # reflected unrestricted (current behavior) — set this to close the CSRF vector if agent
    # endpoints ever move to cookie-based auth. Example: r"https://.*\.example\.com"
    CORS_AGENT_ALLOWED_ORIGIN_REGEX: Optional[str] = None

    # === WebSocket Configuration ===
    USE_WS: bool = True  # Enable/disable WebSocket backend (connect, broadcast, rooms)
    WS_INTERNAL_SECRET: Optional[str] = None  # Shared secret for internal WS service auth

    # === OpenTelemetry (USE_OTEL + optional Opik OTLP HTTP) ===
    USE_OTEL: bool = False
    OTEL_SERVICE_NAME: str = "genassist-api"
    OPIK_OTEL_EXPORT: bool = False
    OPIK_OTEL_TRACES_ENDPOINT: Optional[str] = None
    OPIK_URL_OVERRIDE: Optional[str] = None
    OPIK_WORKSPACE: Optional[str] = None
    OPIK_API_KEY: Optional[str] = None
    OPIK_PROJECT_NAME: Optional[str] = None
    OTEL_EXPORTER_OTLP_GRPC_ENDPOINT: Optional[str] = None
    OTEL_METRICS_VIA_GRPC: bool = True

    # Native Opik LLM tracing for workflow nodes (OpikTracer LangChain callback).
    # Connection config is read from OPIK_* above / .opik.config by the opik SDK.
    USE_OPIK: bool = False

    # === Rate Limiting Configuration ===
    RATE_LIMIT_ENABLED: bool = False
    # Global rate limit: requests per time window
    RATE_LIMIT_PER_MINUTE: int = 60
    RATE_LIMIT_PER_HOUR: int = 1000
    # Auth endpoints rate limit (stricter)
    RATE_LIMIT_AUTH_PER_MINUTE: int = 5
    RATE_LIMIT_AUTH_PER_HOUR: int = 20
    # Conversation endpoints rate limits
    RATE_LIMIT_CONVERSATION_START_PER_MINUTE: int = 10
    RATE_LIMIT_CONVERSATION_START_PER_HOUR: int = 100
    RATE_LIMIT_CONVERSATION_UPDATE_PER_MINUTE: int = 30
    RATE_LIMIT_CONVERSATION_UPDATE_PER_HOUR: int = 500
    # Rate limit storage backend (redis or memory)
    RATE_LIMIT_STORAGE_BACKEND: str = "redis"  # "redis" or "memory"

    # === Microsoft Entra ID SSO (OIDC, confidential client) ===
    SSO_MICROSOFT_ENABLED: bool = False
    SSO_MICROSOFT_ENTRA_TENANT_ID: Optional[str] = None
    SSO_MICROSOFT_CLIENT_ID: Optional[str] = None
    SSO_MICROSOFT_CLIENT_SECRET: Optional[str] = None
    SSO_MICROSOFT_REDIRECT_URI: Optional[str] = None
    # Frontend base URL (e.g. https://app.example.com). Success redirect: {base}/login/sso-callback?sso_code=...
    SSO_MICROSOFT_POST_LOGIN_FRONTEND_URL: Optional[str] = None
    # Optional comma-separated extra allowed origins for that redirect (merged with CORS_ALLOWED_ORIGINS and POST_LOGIN URL)
    SSO_MICROSOFT_POST_LOGIN_ORIGINS_ALLOWLIST: Optional[str] = None
    SSO_MICROSOFT_AUTO_PROVISION: bool = False
    SSO_MICROSOFT_DEFAULT_USER_TYPE_ID: Optional[str] = None
    SSO_MICROSOFT_DEFAULT_ROLE_IDS: Optional[str] = None

    # === Chroma Configuration ===
    CHROMA_HOST: str = Field(default="localhost", description="Database host")
    CHROMA_PORT: int = Field(default=8005, description="Database port")

    # MSSQL Driver
    MSSQL_DRIVER: str = "ODBC+Driver+18+for+SQL+Server"

    # Conversation history max messages for chat input node
    CONVERSATION_HISTORY_NODE_MAX_MESSAGES: int = 100

    # === Python Sandbox ===
    # Comma-separated IPs or CIDR ranges user Python code may reach besides public addresses, for every tenant
    SANDBOX_ALLOWED_NETWORKS: Optional[str] = None

    # === Web Search Node ===
    # Kill switch: when False every search returns a structured failure envelope
    # immediately and no upstream traffic is sent.
    WEB_SEARCH_ENABLED: bool = True
    # Max searches per tenant per minute. Only the request that actually runs the
    # search counts; duplicate in-flight requests reuse that result and are not charged.
    WEB_SEARCH_TENANT_PER_MINUTE: int = 30

    # === Analytics Aggregation ===
    # Rollout flag: off restores the legacy discovery strategy. Not a full revert,
    # the shared UTC date alignment stays active either way.
    ANALYTICS_AGG_V2: bool = True
    ANALYTICS_AGG_PREVIEW_ENABLED: bool = False
    # First-cutover seed window below the MAX(last_aggregated_at).
    ANALYTICS_AGG_HEAL_LOOKBACK_HOURS: int = 12
    # Discovery overlap absorbing in-flight commits; recompute is idempotent.
    ANALYTICS_AGG_SCAN_OVERLAP_MINUTES: int = 15

    @property
    def _zendesk_base(self) -> str:
        return f"https://{self.ZENDESK_SUBDOMAIN}.zendesk.com/api/v2"

    @property
    def _zendesk_auth(self) -> tuple[str, str]:
        return (f"{self.ZENDESK_EMAIL}/token", self.ZENDESK_API_TOKEN)

    @computed_field
    @property
    def REDIS_URL(self) -> str:
        if self.REDIS_OVERRIDE_URL:
            return self.REDIS_OVERRIDE_URL
        host = self.REDIS_HOST or "localhost"

        if self.REDIS_PASSWORD:
            auth = f"{quote(self.REDIS_USER or '', safe='')}:{quote(self.REDIS_PASSWORD or '', safe='')}@"
        else:
            auth = ""
        # use rediss for ssl if ssl is enabled
        redis_scheme = "rediss" if self.REDIS_SSL else "redis"
        return unquote(f"{redis_scheme}://{auth}{host}:{self.REDIS_PORT}/{self.REDIS_DB}")

    @computed_field
    @property
    def DATABASE_URL(self) -> str:
        user = quote(self.DB_USER or "", safe="")
        password = quote(self.DB_PASS or "", safe="")
        return unquote(f"postgresql+asyncpg://{user}:{password}@{self.DB_HOST}/{self.DB_NAME}")

    @computed_field
    @property
    def DATABASE_URL_SYNC(self) -> str:
        user = quote(self.DB_USER or "", safe="")
        password = quote(self.DB_PASS or "", safe="")
        return unquote(f"postgresql+psycopg2://{user}:{password}@{self.DB_HOST}/{self.DB_NAME}")

    @computed_field
    @property
    def POSTGRES_URL(self) -> str:
        user = quote(self.DB_USER or "", safe="")
        password = quote(self.DB_PASS or "", safe="")
        return unquote(f"postgresql://{user}:{password}@{self.DB_HOST}/postgres")

    def get_tenant_database_name(self, tenant: str = "master") -> str:
        if tenant == "master":
            return self.DB_NAME
        else:
            return f"{self.DB_NAME}_tenant_{tenant.replace('-', '_')}"

    @property
    def read_replica_enabled(self) -> bool:
        return bool((self.DB_READ_HOST or "").strip())

    @field_validator("DB_READ_STATEMENT_TIMEOUT", mode="before")
    @classmethod
    def _blank_read_timeout_means_inherit(cls, value: object) -> object:
        # Blank, whitespace, "none" and "null" all mean unset.
        is_unset_spelling = isinstance(value, str) and value.strip().lower() in ("", "none", "null")
        return None if is_unset_spelling else value

    @field_validator("PUBLIC_API_URL", mode="before")
    @classmethod
    def _public_api_url_is_the_api_root(cls, value: object) -> Optional[str]:
        text = str(value or "").strip().rstrip("/")
        if text.lower() in ("", "none", "null"):
            return None
        try:
            parsed = urlparse(text)
            is_api_root = (
                parsed.scheme in ("http", "https")
                and bool(parsed.hostname)
                and (parsed.port is None or parsed.port > 0)
                and parsed.path.endswith("/api")
                and not (parsed.username or parsed.password or parsed.params or parsed.query or parsed.fragment)
                and not any(char.isspace() for char in text)
            )
        except ValueError:
            is_api_root = False
        if is_api_root:
            return text
        # Dropped rather than raised so a typo can't stop startup; not echoed as it can hold credentials
        logging.getLogger(__name__).error(
            "Ignoring PUBLIC_API_URL: it must be the API's public root, e.g. https://api.example.com/api"
        )
        return None

    @property
    def read_statement_timeout(self) -> int:
        if self.DB_READ_STATEMENT_TIMEOUT is not None:
            return self.DB_READ_STATEMENT_TIMEOUT
        writer_is_unbounded = self.DB_STATEMENT_TIMEOUT <= 0
        if writer_is_unbounded:
            return DEFAULT_READ_STATEMENT_TIMEOUT
        return min(self.DB_STATEMENT_TIMEOUT, DEFAULT_READ_STATEMENT_TIMEOUT)

    def _tenant_async_database_url(self, host: str, tenant: str) -> str:
        tenant_db = self.get_tenant_database_name(tenant)
        user = quote(self.DB_USER or "", safe="")
        password = quote(self.DB_PASS or "", safe="")
        return unquote(f"postgresql+asyncpg://{user}:{password}@{host}/{tenant_db}")

    def get_tenant_database_url(self, tenant: str = "master") -> str:
        """Generate database URL for a specific tenant"""
        return self._tenant_async_database_url(self.DB_HOST, tenant)

    def get_tenant_read_database_url(self, tenant: str = "master") -> str:
        """Database URL for read-only queries; the writer URL when no replica is configured"""
        if not self.read_replica_enabled:
            return self.get_tenant_database_url(tenant)
        return self._tenant_async_database_url(self.DB_READ_HOST.strip(), tenant)

    def get_tenant_database_url_sync(self, tenant: str = "master") -> str:
        """Generate SYNC database URL for a specific tenant (psycopg2)"""
        tenant_db = self.get_tenant_database_name(tenant)
        user = quote(self.DB_USER or "", safe="")
        password = quote(self.DB_PASS or "", safe="")
        return unquote(f"postgresql+psycopg2://{user}:{password}@{self.DB_HOST}/{tenant_db}")

    def microsoft_sso_allowed_origins(self) -> list[str]:
        """Origins (scheme://host[:port]) allowed as targets for the post-SSO browser redirect."""
        raw: list[str] = []
        if self.SSO_MICROSOFT_POST_LOGIN_ORIGINS_ALLOWLIST:
            raw.extend(
                p.strip()
                for p in self.SSO_MICROSOFT_POST_LOGIN_ORIGINS_ALLOWLIST.split(",")
                if p.strip()
            )
        if self.CORS_ALLOWED_ORIGINS:
            raw.extend(p.strip() for p in self.CORS_ALLOWED_ORIGINS.split(",") if p.strip())
        if self.SSO_MICROSOFT_POST_LOGIN_FRONTEND_URL:
            parsed = urlparse(self.SSO_MICROSOFT_POST_LOGIN_FRONTEND_URL.strip())
            if parsed.scheme and parsed.netloc:
                raw.append(f"{parsed.scheme}://{parsed.netloc}")
        seen: set[str] = set()
        out: list[str] = []
        for o in raw:
            normalized = o.rstrip("/")
            if normalized not in seen:
                seen.add(normalized)
                out.append(normalized)
        return out

    def is_microsoft_sso_redirect_url_allowed(self, url: str) -> bool:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        allowed = {o.rstrip("/") for o in self.microsoft_sso_allowed_origins()}
        return origin in allowed

    def microsoft_sso_is_configured(self) -> bool:
        return bool(
            self.SSO_MICROSOFT_ENABLED
            and self.SSO_MICROSOFT_ENTRA_TENANT_ID
            and self.SSO_MICROSOFT_CLIENT_ID
            and self.SSO_MICROSOFT_CLIENT_SECRET
            and self.SSO_MICROSOFT_REDIRECT_URI
            and self.SSO_MICROSOFT_POST_LOGIN_FRONTEND_URL
        )

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # ignore unknown fields instead of raising an error
    )


settings = ProjectSettings()

# === File Storage Settings ===


class FileStorageSettings(BaseSettings):
    FILE_MANAGER_ENABLED: bool = False
    FILE_MANAGER_PROVIDER: str = "local"

    AZURE_CONNECTION_STRING: Optional[str] = None
    AZURE_ACCOUNT_NAME: Optional[str] = None
    AZURE_ACCOUNT_KEY: Optional[str] = None
    AZURE_CONTAINER_NAME: Optional[str] = None

    GOOGLE_APPLICATION_CREDENTIALS: Optional[str] = None
    GOOGLE_STORAGE_BUCKET: Optional[str] = None

    AWS_ACCESS_KEY_ID: Optional[str] = None
    AWS_SECRET_ACCESS_KEY: Optional[str] = None
    AWS_SESSION_TOKEN: Optional[str] = None
    AWS_STORAGE_BUCKET: Optional[str] = None
    AWS_REGION: Optional[str] = None
    AWS_S3_ENDPOINT_URL: Optional[str] = None
    AWS_BUCKET_NAME: Optional[str] = None

    # Bedrock fine-tuning (Amazon Nova). Nova model customization is only
    # available in us-east-1. BEDROCK_FINE_TUNING_ROLE_ARN is the IAM service
    # role Bedrock assumes to read the training data and write the output.
    BEDROCK_FINE_TUNING_REGION: str = "us-east-1"
    BEDROCK_FINE_TUNING_ROLE_ARN: Optional[str] = None
    BEDROCK_FINE_TUNING_S3_BUCKET: Optional[str] = None

    GCP_PROJECT_ID: Optional[str] = None
    GCP_REGION: Optional[str] = None

    APP_URL: Optional[str] = "http://localhost:8000"

    @computed_field
    @property
    def default_provider_name(self) -> str:
        return self.FILE_MANAGER_PROVIDER or "local"

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # ignore unknown fields instead of raising an error
    )


file_storage_settings = FileStorageSettings()
