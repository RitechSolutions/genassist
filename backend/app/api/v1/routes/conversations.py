import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request, WebSocket
from fastapi.responses import JSONResponse
from fastapi_injector import Injected
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocketDisconnect

from app.auth.dependencies import auth, permissions, require_admin_user, socket_auth
from app.auth.dependencies_agent_security import (
    get_agent_for_start,
    get_agent_for_update,
)
from app.auth.dependencies_conversations import (
    auth_for_conversation_resource,
    auth_for_conversation_update,
    auth_for_message,
    permissions_for_conversation,
    require_visible_conversation,
    socket_auth_conversation,
)
from app.auth.utils import get_current_auth_mode, get_current_user_id
from app.cache.redis_cache import invalidate_cache
from app.core.agent_security_utils import apply_agent_cors_headers
from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.exceptions.exception_handler import send_socket_error
from app.core.observability import datadog_observability
from app.core.permissions.constants import Permissions as P
from app.core.tenant_scope import get_tenant_context
from app.core.turn_stream_response import stream_turn
from app.core.utils.background_tasks import spawn
from app.core.utils.bi_utils import increment_feedback
from app.core.utils.html_utils import clean_disclaimer_html
from app.core.utils.enums.conversation_status_enum import ConversationStatus
from app.core.utils.enums.gdpr_delete_mode_enum import GdprDeleteMode
from app.core.utils.enums.message_feedback_enum import Feedback
from app.core.utils.enums.reader_role_enum import ReaderRole
from app.core.utils.recaptcha_utils import verify_recaptcha_token
from app.dependencies.injector import injector
from app.middlewares.rate_limit_middleware import (
    get_agent_rate_limit_start,
    get_agent_rate_limit_start_hour,
    get_agent_rate_limit_update,
    get_agent_rate_limit_update_hour,
    get_conversation_identifier,
    limiter,
)
from app.modules.websockets.socket_connection_manager import SocketConnectionManager
from app.modules.websockets.socket_room_enum import SocketRoomType
from app.schemas.agent import AgentRead
from app.schemas.agent_response_log import AgentResponseLogSummaryRead
from app.schemas.conversation import (
    ConversationFinalizedWithoutAnalysis,
    ConversationPaginatedResponse,
    FinalizedConversationAnalysisRead,
    ConversationRead,
    ConversationReadMarker,
    ConversationReadReceiptState,
    InProgressPollResponse,
)
from app.schemas.conversation_transcript import (
    ConversationStartWithRecaptchaToken,
    ConversationTranscriptCreate,
    ConversationUpdateWithRecaptchaToken,
    InProgConvTranscrUpdate,
    InProgressConversationTranscriptFinalize,
    TranscriptSegmentFeedback,
)
from app.schemas.common import PaginatedResponse
from app.schemas.filter import ConversationFilter, MessageIssueFilter, MessageIssueSummaryFilter, ToolOptionsFilter
from app.schemas.guardrails import GuardrailEventRead
from app.schemas.message_issue import (
    IssueHistoryEvent,
    IssueNoteCreate,
    IssueNoteRead,
    IssueStatusSummary,
    IssueUpdate,
    MessageIssueRead,
    ReportedIssueRead,
)
from app.schemas.socket_principal import SocketPrincipal
from app.schemas.tool_options import ToolOptionsRead
from app.schemas.topic_options import TopicOptionsRead
from app.services.agent_config import AgentConfigService
from app.services.agent_response_log import AgentResponseLogService
from app.services.analytics_realtime import (
    update_conversation_finalized,
    update_conversation_started,
    update_feedback_given,
)
from app.services.auth import AuthService
from app.services.conversations import ConversationService
from app.services.dashboard import DashboardService
from app.services.file_manager import FileManagerService
from app.services.guardrails import GuardrailService
from app.services.llm_analysts import LlmAnalystService
from app.services.realtime_notifications import (
    emit_notification,
    conversation_started_notification_description,
    notification_payload,
    transcript_conversation_notification_url,
)
from app.services.transcript_message_service import TranscriptMessageService
from app.services.translations import TranslationsService
from app.use_cases.chat_as_client_use_case import (
    process_attachments_from_metadata,
    process_conversation_update_with_agent,
)

logger = logging.getLogger(__name__)

async def tag_trace_with_conversation(connection: HTTPConnection) -> None:
    """Tag the trace with the conversation id from the URL, for every conversation route.

    Router-level dependencies run before each route's own dependencies and its own
    rate limit, so requests rejected by auth, the agent lookup or a route's rate limit
    are tagged too. The global per-IP limit is checked in middleware before any
    dependency runs, so a request it rejects is not tagged. Only a valid UUID is used,
    so a malformed path never ends up in a tag.

    Async so FastAPI runs it on the event loop instead of its threadpool.
    """
    raw = connection.path_params.get("conversation_id")
    if raw is None:
        return
    try:
        datadog_observability.tag_conversation(UUID(str(raw)))
    except ValueError:
        pass


router = APIRouter(dependencies=[Depends(tag_trace_with_conversation)])


async def _voice_provider_has_key(provider_id) -> bool:
    """Best-effort check that the live-voice node's provider is a Gemini provider
    with an API key. Returns False (never raises) on any problem — the widget only
    needs a yes/no, and a wrong 'not ready' is safer than failing the bootstrap."""
    if not provider_id:
        return False
    try:
        from uuid import UUID

        from app.modules.workflow.audio.provider import load_connection_data

        provider_type, connection_data = await load_connection_data(UUID(str(provider_id)))
        return provider_type == "gemini" and bool(connection_data.get("api_key"))
    except Exception as exc:
        logger.warning("Live-voice readiness check failed for provider %s: %s", provider_id, exc)
        return False


async def _localize_node_forms(
    agent_prefix: str,
    nodes: list,
    lang_codes: list[str],
    translations_service: TranslationsService,
) -> dict[str, dict]:
    """Resolve HITL node form strings per language into { lang: { node_id: {...} } }."""
    items: dict[str, str | None] = {}
    specs: list[dict] = []
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") != "humanInTheLoopNode":
            continue
        node_id = node.get("id")
        if not node_id:
            continue
        data = node.get("data") or {}
        prefix = f"{agent_prefix}.node.{node_id}"
        spec: dict = {"node_id": node_id, "has_message": bool(data.get("message")), "fields": []}
        if data.get("message"):
            items[f"{prefix}.message"] = data.get("message")
        for field in data.get("form_fields") or []:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            fkey = f"{prefix}.fields.{field['name']}"
            attrs = [a for a in ("label", "placeholder", "description") if field.get(a)]
            for attr in attrs:
                items[f"{fkey}.{attr}"] = field.get(attr)
            options = []
            for opt in field.get("options") or []:
                if isinstance(opt, dict) and opt.get("value") and opt.get("label"):
                    value = str(opt["value"])
                    items[f"{fkey}.options.{value}.label"] = opt.get("label")
                    options.append(value)
            spec["fields"].append({"name": field["name"], "attrs": attrs, "options": options})
        specs.append(spec)

    if not specs:
        return {}

    out: dict[str, dict] = {}
    for code in lang_codes:
        resolved = await translations_service.resolve_many_for_lang(items, code)
        node_locales: dict[str, dict] = {}
        for spec in specs:
            prefix = f"{agent_prefix}.node.{spec['node_id']}"
            node_slice: dict = {}
            if spec["has_message"] and resolved.get(f"{prefix}.message"):
                node_slice["message"] = resolved.get(f"{prefix}.message")
            fields_slice: dict = {}
            for field in spec["fields"]:
                fkey = f"{prefix}.fields.{field['name']}"
                field_slice = {
                    attr: resolved.get(f"{fkey}.{attr}")
                    for attr in field["attrs"]
                    if resolved.get(f"{fkey}.{attr}")
                }
                option_slice = {
                    value: resolved.get(f"{fkey}.options.{value}.label")
                    for value in field["options"]
                    if resolved.get(f"{fkey}.options.{value}.label")
                }
                if option_slice:
                    field_slice["options"] = option_slice
                if field_slice:
                    fields_slice[field["name"]] = field_slice
            if fields_slice:
                node_slice["fields"] = fields_slice
            if node_slice:
                node_locales[spec["node_id"]] = node_slice
        out[code] = node_locales
    return out


@router.get(
    "/in-progress/agent-info",
    dependencies=[
        Depends(auth),
        Depends(get_agent_for_start),  # Get agent early for CORS and auth
        Depends(permissions(P.Conversation.CREATE_IN_PROGRESS)),
    ],
)
async def get_agent_info(
    request: Request,
    translations_service: TranslationsService = Injected(TranslationsService),
):
    """
    Return agent metadata needed before a conversation starts (e.g. supported languages).
    """
    agent = getattr(request.state, "agent", None)
    if not agent:
        logger.debug("agent not found")
        raise AppException(error_key=ErrorKey.AGENT_NOT_FOUND, status_code=404)

    available_languages = await translations_service.get_languages_for_prefix(f"agent.{agent.id}.")

    # True when the agent's workflow contains a voiceAgentNode (so the widget can
    # switch to voice-only mode without an integrator prop). `live_voice_ready` then
    # tells the widget whether a usable Gemini key is configured — only a boolean is
    # exposed, never the reason, since the widget can be shown to public end users.
    live_voice_enabled = bool(getattr(request.state, "agent_live_voice_enabled", False))
    live_voice_ready = False
    if live_voice_enabled:
        live_voice_ready = await _voice_provider_has_key(
            getattr(request.state, "agent_voice_provider_id", None)
        )

    response = {
        "agent_id": str(agent.id),
        "agent_available_languages": available_languages,
        "live_voice_enabled": live_voice_enabled,
        "live_voice_ready": live_voice_ready,
        "greet_on_start": bool(getattr(request.state, "agent_trigger_start_form", False)),
    }

    agent_security_settings = agent.security_settings if hasattr(agent, "security_settings") else None
    json_response = JSONResponse(content=response)
    apply_agent_cors_headers(request, json_response, agent_security_settings)
    return json_response


def _resolved_disclaimer_html(resolved: dict[str, str | None], agent_prefix: str) -> str | None:
    """Translated disclaimers are stored outside the agent schema, so clean them here."""
    return clean_disclaimer_html(resolved.get(f"{agent_prefix}.input_disclaimer_html"))


@router.get(
    "/in-progress/agent-chat-locales",
    dependencies=[
        Depends(auth),
        Depends(get_agent_for_start),
        Depends(permissions(P.Conversation.CREATE_IN_PROGRESS)),
    ],
)
async def get_agent_chat_locales(
    request: Request,
    translations_service: TranslationsService = Injected(TranslationsService),
):
    """
    Return welcome / quick queries / thinking strings for every locale that has agent translations,
    plus the tenant default language. Lets the widget switch UI language without restarting the conversation.
    """
    agent = getattr(request.state, "agent", None)
    if not agent:
        logger.debug("agent not found")
        raise AppException(error_key=ErrorKey.AGENT_NOT_FOUND, status_code=404)

    agent_read = AgentRead.model_validate(agent)
    agent_data = agent_read.model_dump(mode="json")

    agent_prefix = f"agent.{agent.id}"
    possible_queries = agent_data.get("possible_queries") or []
    thinking_phrases = agent_data.get("thinking_phrases") or []

    translation_items: dict[str, str | None] = {
        f"{agent_prefix}.welcome_message": agent_data.get("welcome_message"),
        f"{agent_prefix}.welcome_title": agent_data.get("welcome_title"),
        f"{agent_prefix}.input_disclaimer_html": agent_data.get("input_disclaimer_html"),
    }
    for idx, query in enumerate(possible_queries):
        translation_items[f"{agent_prefix}.possible_queries.{idx}"] = query
    for idx, phrase in enumerate(thinking_phrases):
        translation_items[f"{agent_prefix}.thinking_phrases.{idx}"] = phrase

    available_languages = await translations_service.get_languages_for_prefix(f"agent.{agent.id}.")
    default_lang = (settings.DEFAULT_LANGUAGE or "en").split("-")[0].lower()
    lang_codes = sorted(set(available_languages) | {default_lang})

    # Nodes come from request.state (get_agent_for_start swaps agent.workflow for testInput).
    node_forms = await _localize_node_forms(
        agent_prefix,
        getattr(request.state, "agent_workflow_nodes", None) or [],
        lang_codes,
        translations_service,
    )

    locales: dict[str, dict[str, object]] = {}
    for code in lang_codes:
        resolved = await translations_service.resolve_many_for_lang(translation_items, code)
        welcome_message = resolved.get(f"{agent_prefix}.welcome_message")
        welcome_title = resolved.get(f"{agent_prefix}.welcome_title")
        input_disclaimer_html = _resolved_disclaimer_html(resolved, agent_prefix)
        resolved_queries = [
            resolved.get(f"{agent_prefix}.possible_queries.{idx}") or query for idx, query in enumerate(possible_queries)
        ]
        resolved_phrases = [
            resolved.get(f"{agent_prefix}.thinking_phrases.{idx}") or phrase for idx, phrase in enumerate(thinking_phrases)
        ]
        locales[code] = {
            "welcome_message": welcome_message,
            "welcome_title": welcome_title,
            "input_disclaimer_html": input_disclaimer_html,
            "possible_queries": resolved_queries,
            "thinking_phrases": resolved_phrases,
            "nodes": node_forms.get(code, {}),
        }

    response = {
        "agent_id": str(agent.id),
        "agent_available_languages": available_languages,
        "agent_thinking_phrase_delay": agent_data.get("thinking_phrase_delay"),
        "agent_chat_input_metadata": agent_data.get("workflow"),
        "agent_has_welcome_image": agent_data.get("welcome_image") is not None,
        "locales": locales,
    }

    agent_security_settings = agent.security_settings if hasattr(agent, "security_settings") else None
    json_response = JSONResponse(content=response)
    apply_agent_cors_headers(request, json_response, agent_security_settings)
    return json_response


@router.get(
    "/issues",
    response_model=PaginatedResponse[ReportedIssueRead],
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def get_message_issues(
    filter_obj: MessageIssueFilter = Depends(),
    transcript_message_service: TranscriptMessageService = Injected(
        TranscriptMessageService
    ),
):
    """Paginated list of messages with an admin/supervisor comment (reported
    issues), newest first, with conversation + agent/workflow context and the
    tracked resolution status. Group-scoped; all filters applied server-side."""
    return await transcript_message_service.get_message_issues(filter_obj)


@router.get(
    "/issues/summary",
    response_model=IssueStatusSummary,
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def get_message_issue_summary(
    filter_obj: MessageIssueSummaryFilter = Depends(),
    transcript_message_service: TranscriptMessageService = Injected(
        TranscriptMessageService
    ),
):
    """Reported issues counted per status, with the list's filters and group scope."""
    return await transcript_message_service.get_issue_status_summary(filter_obj)


@router.get(
    "/topic-options",
    response_model=TopicOptionsRead,
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def get_topic_options(
    llm_analyst_service: LlmAnalystService = Injected(LlmAnalystService),
):
    return await llm_analyst_service.get_topic_options()


@router.get(
    "/tool-options",
    response_model=ToolOptionsRead,
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def get_tool_options(
    tool_filter: ToolOptionsFilter = Depends(),
    service: ConversationService = Injected(ConversationService),
):
    return await service.get_tool_options(tool_filter)


@router.get(
    "/{conversation_id}",
    response_model=ConversationRead,
    dependencies=[
        Depends(auth),
        Depends(permissions_for_conversation(P.Conversation.READ)),
        Depends(require_visible_conversation),
    ],
)
async def get(
    conversation_id: UUID,
    conversation_filter: ConversationFilter = Depends(),
    service: ConversationService = Injected(ConversationService),
):
    conversation = await service.get_conversation_by_id_full(conversation_id, conversation_filter)
    # Attach the per-reader read markers so the console/widget can backfill Seen
    # state on load (live updates then arrive via the "read" WS event).
    result = ConversationRead.model_validate(conversation)
    result.read_state = await service.get_conversation_read_state(conversation_id)
    return result


@router.post(
    "/in-progress/start",
    dependencies=[
        Depends(auth),
        Depends(get_agent_for_start),  # Get agent early for rate limiting and CORS
        Depends(permissions(P.Conversation.CREATE_IN_PROGRESS)),
    ],
)
@limiter.limit(get_agent_rate_limit_start)
@limiter.limit(get_agent_rate_limit_start_hour)
async def start(
    request: Request,
    model: ConversationStartWithRecaptchaToken,
    service: ConversationService = Injected(ConversationService),
    auth_service: AuthService = Injected(AuthService),
    translations_service: TranslationsService = Injected(TranslationsService),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
):
    """
    Create a new in-progress conversation and store the partial transcript.
    If agent.security_settings.token_based_auth is true, returns a JWT token for secure frontend access.
    """
    # Get agent from request.state (set by get_agent_for_start dependency)
    agent = getattr(request.state, "agent", None)
    if not agent:
        logger.debug("agent not found")
        raise AppException(error_key=ErrorKey.AGENT_NOT_FOUND, status_code=404)

    logger.debug(f"agent: {agent.name}")
    datadog_observability.tag_agent(agent.id, agent.workflow_id)

    # Verify reCAPTCHA token if it is present in the request body, using agent-specific settings
    reCaptchaToken = model.recaptcha_token or None
    is_valid, score, reason = verify_recaptcha_token(reCaptchaToken, agent=agent)
    if not is_valid:
        logger.warning(f"reCAPTCHA verification failed: {reason}")
        raise AppException(error_key=ErrorKey.RECAPTCHA_VERIFICATION_FAILED, status_code=403)

    if model.messages:
        raise AppException(error_key=ErrorKey.CONVERSATION_MUST_START_EMPTY, status_code=400)

    if model.conversation_id:
        raise AppException(error_key=ErrorKey.ID_CANT_BE_SPECIFIED)

    agent_read = AgentRead.model_validate(agent)
    model.operator_id = agent.operator_id
    conversation = await service.start_in_progress_conversation(model)
    datadog_observability.tag_conversation(conversation.id)

    # Increment conversation counters in background
    spawn(update_conversation_started(agent.id), name=f"analytics:start:{agent.id}")

    # Notify dashboard that a new conversation was started (e.g. from chatbot)
    tenant_id = get_tenant_context()

    # Use model_dump with json mode to ensure all values are JSON-serializable (UUIDs converted to strings)
    agent_data = agent_read.model_dump(mode="json")

    accept_lang = request.headers.get("accept-language")

    # Build a batch of all translation keys to resolve in a single pass
    agent_prefix = f"agent.{agent.id}"
    possible_queries = agent_data.get("possible_queries") or []
    thinking_phrases = agent_data.get("thinking_phrases") or []

    translation_items: dict[str, str | None] = {
        f"{agent_prefix}.welcome_message": agent_data.get("welcome_message"),
        f"{agent_prefix}.welcome_title": agent_data.get("welcome_title"),
        f"{agent_prefix}.input_disclaimer_html": agent_data.get("input_disclaimer_html"),
    }
    for idx, query in enumerate(possible_queries):
        translation_items[f"{agent_prefix}.possible_queries.{idx}"] = query
    for idx, phrase in enumerate(thinking_phrases):
        translation_items[f"{agent_prefix}.thinking_phrases.{idx}"] = phrase

    resolved = await translations_service.resolve_many(translation_items, accept_lang)

    welcome_message = resolved.get(f"{agent_prefix}.welcome_message")
    welcome_title = resolved.get(f"{agent_prefix}.welcome_title")
    input_disclaimer_html = _resolved_disclaimer_html(resolved, agent_prefix)
    resolved_queries = [
        resolved.get(f"{agent_prefix}.possible_queries.{idx}") or query for idx, query in enumerate(possible_queries)
    ]
    resolved_phrases = [
        resolved.get(f"{agent_prefix}.thinking_phrases.{idx}") or phrase for idx, phrase in enumerate(thinking_phrases)
    ]
    available_languages = await translations_service.get_languages_for_prefix(f"agent.{agent.id}.")

    # When the agent greets on start, the dynamic greeting replaces the static welcome
    # screen — suppress the welcome message/title/FAQs/image so they don't show alongside
    # it (and so the greeting, the first agent message, isn't overridden by the welcome
    # message on the client).
    greet_on_start = bool(getattr(request.state, "agent_trigger_start_form", False))
    if greet_on_start:
        welcome_message = None
        welcome_title = None
        resolved_queries = []
    has_welcome_image = agent_data.get("welcome_image") is not None and not greet_on_start

    response = {
        "message": "Conversation started",
        "conversation_id": str(conversation.id),
        "agent_id": str(agent.id),
        "agent_welcome_message": welcome_message,
        "agent_welcome_title": welcome_title,
        "agent_possible_queries": resolved_queries,
        "agent_thinking_phrases": resolved_phrases,
        "agent_thinking_phrase_delay": agent_data.get("thinking_phrase_delay"),
        "agent_has_welcome_image": has_welcome_image,
        "agent_chat_input_metadata": agent_data.get("workflow"),
        "agent_trigger_start_form": greet_on_start,
        "agent_input_disclaimer_html": input_disclaimer_html,
        "agent_available_languages": available_languages,
    }

    # If agent requires authentication, generate and return a guest JWT token
    token_based_auth = (
        agent_read.security_settings.token_based_auth
        if agent_read.security_settings and agent_read.security_settings.token_based_auth
        else False
    )
    if token_based_auth:
        tenant_id = get_tenant_context()
        # Use agent-specific token expiration if set, otherwise use default (24 hours)
        from datetime import timedelta

        expires_delta = None
        if agent.security_settings and agent.security_settings.token_expiration_minutes:
            expires_delta = timedelta(minutes=agent.security_settings.token_expiration_minutes)
        # Include user_id from the API key used to start the conversation
        userid = get_current_user_id()
        guest_token = auth_service.create_guest_token(
            tenant_id=tenant_id,
            agent_id=str(agent.id),
            conversation_id=str(conversation.id),
            user_id=str(userid) if userid else None,
            expires_delta=expires_delta,
        )
        response["guest_token"] = guest_token

    # Apply agent-specific CORS headers
    agent_security_settings = agent.security_settings if hasattr(agent, "security_settings") else None

    json_response = JSONResponse(content=response)
    apply_agent_cors_headers(request, json_response, agent_security_settings)

    emit_notification(
        socket_connection_manager=socket_connection_manager,
        tenant_id=tenant_id,
        current_user_id=get_current_user_id(),
        payload=notification_payload(
            notification_id=f"conversation_started:{conversation.id}",
            title="Conversation Started",
            description=conversation_started_notification_description(conversation.id),
            level="info",
            action_url=transcript_conversation_notification_url(conversation.id),
            timestamp=conversation.created_at,
            group_id=getattr(conversation, "group_id", None),
            entity_kind="conversation",
            entity_id=conversation.id,
            event_key=f"conversation_started:{conversation.id}",
        ),
    )

    return json_response


@router.get(
    "/in-progress/poll/{conversation_id}",
    response_model=InProgressPollResponse,
    dependencies=[
        Depends(get_agent_for_update),
        Depends(auth_for_conversation_update),
        Depends(permissions_for_conversation(P.Conversation.UPDATE_IN_PROGRESS)),
    ],
)
@limiter.limit(get_agent_rate_limit_update, key_func=get_conversation_identifier)
@limiter.limit(get_agent_rate_limit_update_hour, key_func=get_conversation_identifier)
async def poll_in_progress(
    request: Request,
    conversation_id: UUID,
    service: ConversationService = Injected(ConversationService),
):
    """
    Heartbeat polling for in-progress conversation when WebSocket is disabled.
    Returns status and messages so the client can sync state (new messages, finalized, takeover).
    Uses a short (2s) cache to avoid DB hammering; cache is invalidated on update/finalize.
    """
    try:
        payload = await service.get_in_progress_poll_data(conversation_id)
    except AppException as e:
        if e.status_code == 404:
            raise AppException(ErrorKey.CONVERSATION_NOT_FOUND, status_code=404)
        raise
    json_response = JSONResponse(content=payload.model_dump(mode="json"))
    agent = getattr(request.state, "agent", None)
    agent_security_settings = agent.security_settings if agent and hasattr(agent, "security_settings") else None
    apply_agent_cors_headers(request, json_response, agent_security_settings)
    return json_response


def _infer_read_receipt_role() -> str:
    """Derive who a read receipt belongs to from the authenticated principal.

    A staff member on the agent console authenticates with a real JWT
    (``auth_mode == "token"``) so their read is a human *supervisor* read — this
    is what flips the visitor's messages to "Seen". The embedded widget visitor
    authenticates with a guest token or the agent API key, so their read is a
    *customer* read. The role is never trusted from the client body.
    """
    if get_current_auth_mode() == "token":
        return ReaderRole.SUPERVISOR.value
    return ReaderRole.CUSTOMER.value


@router.patch(
    "/in-progress/mark-read/{conversation_id}",
    response_model=ConversationReadReceiptState,
    dependencies=[
        Depends(get_agent_for_update),
        Depends(auth_for_conversation_update),
        Depends(permissions_for_conversation(P.Conversation.UPDATE_IN_PROGRESS)),
    ],
)
@limiter.limit(get_agent_rate_limit_update, key_func=get_conversation_identifier)
@limiter.limit(get_agent_rate_limit_update_hour, key_func=get_conversation_identifier)
async def mark_read(
    request: Request,
    conversation_id: UUID,
    marker: ConversationReadMarker,
    service: ConversationService = Injected(ConversationService),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
):
    """
    Mark the conversation read up to a message sequence for the calling party.

    The reader role (customer vs supervisor) is derived from the authenticated
    principal, never trusted from the client. Advances a monotonic per-reader
    high-water mark (clamped to the newest message) and broadcasts a ``read``
    event to the conversation room and the dashboard so the other party's live
    client can render Seen receipts.
    """
    reader_role = _infer_read_receipt_role()
    reader_user_id = get_current_user_id()

    read_state = await service.mark_conversation_read(
        conversation_id=conversation_id,
        reader_role=reader_role,
        reader_user_id=reader_user_id,
        last_read_sequence=marker.last_read_sequence,
    )

    tenant_id = get_tenant_context()
    payload = {
        "conversation_id": str(conversation_id),
        "reader_role": reader_role,
        "reader_user_id": str(reader_user_id) if reader_user_id else None,
        "read_state": read_state.model_dump(mode="json"),
    }
    for room_id in (conversation_id, SocketRoomType.DASHBOARD):
        _ = asyncio.create_task(
            socket_connection_manager.broadcast(
                msg_type="read",
                payload=payload,
                room_id=room_id,
                current_user_id=reader_user_id,
                required_topic="read",
                tenant_id=tenant_id,
            )
        )

    json_response = JSONResponse(content=read_state.model_dump(mode="json"))
    agent = getattr(request.state, "agent", None)
    agent_security_settings = agent.security_settings if agent and hasattr(agent, "security_settings") else None
    apply_agent_cors_headers(request, json_response, agent_security_settings)
    return json_response


@router.patch(
    "/in-progress/no-agent-update/{conversation_id}",
    dependencies=[
        Depends(auth),
        Depends(permissions_for_conversation(P.Conversation.UPDATE_IN_PROGRESS)),
        Depends(get_agent_for_update),  # Get agent early for rate limiting and CORS
    ],
)
@limiter.limit(get_agent_rate_limit_update, key_func=get_conversation_identifier)
@limiter.limit(get_agent_rate_limit_update_hour, key_func=get_conversation_identifier)
async def update_no_agent(
    request: Request,
    conversation_id: UUID,
    model: InProgConvTranscrUpdate,
    service: ConversationService = Injected(ConversationService),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
    agent_config_service: AgentConfigService = Injected(AgentConfigService),
):
    """
    Append segments to an existing in-progress conversation or create it if it doesn't exist.
    """

    # Get agent from request.state (set by get_agent_for_update dependency)
    agent = getattr(request.state, "agent", None)

    # create if not exists
    conversation = await service.get_conversation_by_id(conversation_id, raise_not_found=False)
    if not conversation:
        if not agent:
            userid = get_current_user_id()
            agent = await agent_config_service.get_by_user_id(userid)
            request.state.agent = agent

        new_conversation_model = ConversationTranscriptCreate(
            conversation_id=conversation_id,
            messages=[],
            operator_id=agent.operator_id,
        )
        conversation = await service.start_in_progress_conversation(new_conversation_model)

    if conversation.status == ConversationStatus.FINALIZED.value:
        raise AppException(ErrorKey.CONVERSATION_FINALIZED)

    transcript_json = [segment.model_dump() for segment in model.messages]

    tenant_id = get_tenant_context()
    if transcript_json:
        _ = asyncio.create_task(
            socket_connection_manager.broadcast(
                msg_type="message",
                payload=transcript_json[0],
                room_id=conversation_id,
                current_user_id=get_current_user_id(),
                required_topic="message",
                tenant_id=tenant_id,
            )
        )

    if conversation.status == ConversationStatus.TAKE_OVER.value:
        if any(message for message in model.messages if message.speaker.lower() != "customer"):
            if get_current_user_id() != conversation.supervisor_id:
                raise AppException(ErrorKey.CONVERSATION_TAKEN_OVER_OTHER)

    previous_hostility_score = int(conversation.in_progress_hostility_score or 0)
    updated_conversation = await service.update_in_progress_conversation(conversation_id, model)

    await invalidate_cache("conversations:in_progress_poll", conversation_id)

    # Notify dashboard a conversation is updated
    _ = asyncio.create_task(
        socket_connection_manager.broadcast(
            msg_type="update",
            payload={
                "conversation_id": updated_conversation.id,
                "in_progress_hostility_score": updated_conversation.in_progress_hostility_score,
                "transcript": updated_conversation.messages[-1].text,
                "duration": updated_conversation.duration,
                "negative_reason": updated_conversation.negative_reason,
                "topic": updated_conversation.topic,
                "thumbs_up_count": updated_conversation.thumbs_up_count,
                "thumbs_down_count": updated_conversation.thumbs_down_count,
            },
            room_id=SocketRoomType.DASHBOARD,
            current_user_id=get_current_user_id(),
            required_topic="update",
            tenant_id=tenant_id,
        )
    )

    current_hostility_score = int(updated_conversation.in_progress_hostility_score or 0)
    if previous_hostility_score <= 50 < current_hostility_score:
        emit_notification(
            socket_connection_manager=socket_connection_manager,
            tenant_id=tenant_id,
            current_user_id=get_current_user_id(),
            payload=notification_payload(
                notification_id=f"conversation_hostility:{updated_conversation.id}",
                title="High Hostility Detected",
                description=(
                    f"Conversation {str(updated_conversation.id)[:8]}... reached hostility score "
                    f"{current_hostility_score}%."
                ),
                level="warning",
                action_url=transcript_conversation_notification_url(updated_conversation.id),
                timestamp=updated_conversation.updated_at,
                group_id=getattr(updated_conversation, "group_id", None),
                entity_kind="conversation",
                entity_id=updated_conversation.id,
                event_key=f"conversation_hostility:{updated_conversation.id}",
            ),
        )

    upd_conv_pyd: ConversationRead = ConversationRead.model_validate(updated_conversation)

    # broadcast statistics
    _ = asyncio.create_task(
        socket_connection_manager.broadcast(
            msg_type="statistics",
            payload=upd_conv_pyd.model_dump(),
            room_id=conversation_id,
            current_user_id=get_current_user_id(),
            required_topic="statistics",
            tenant_id=tenant_id,
        )
    )

    # Apply agent-specific CORS headers
    agent_security_settings = agent.security_settings if agent and hasattr(agent, "security_settings") else None

    json_response = JSONResponse(content=upd_conv_pyd.model_dump())
    apply_agent_cors_headers(request, json_response, agent_security_settings)

    return json_response


@router.patch(
    "/in-progress/update/{conversation_id}",
    dependencies=[
        Depends(get_agent_for_update),
        Depends(auth_for_conversation_update),
        Depends(permissions_for_conversation(P.Conversation.UPDATE_IN_PROGRESS)),
    ],
)
@limiter.limit(get_agent_rate_limit_update, key_func=get_conversation_identifier)
@limiter.limit(get_agent_rate_limit_update_hour, key_func=get_conversation_identifier)
async def update(
    request: Request,
    conversation_id: UUID,
):
    """
    Append segments to an existing in-progress conversation.
    Accepts JSON body (text messages) or multipart/form-data (audio messages).
    If agent.security_settings.token_based_auth is true, only accepts JWT tokens (rejects API keys).
    """
    # Get agent from request.state (set by get_agent_for_update dependency)
    agent = getattr(request.state, "agent", None)
    if not agent:
        logger.debug("agent not found")
        raise AppException(error_key=ErrorKey.AGENT_NOT_FOUND, status_code=404)
    # Tag before any validation so rejected replies can be split by agent too.
    # The agent here is usually the cached AgentMinimalForCache; entries pickled
    # before workflow_id was added to it don't have the attribute at all.
    datadog_observability.tag_agent(agent.id, getattr(agent, "workflow_id", None))

    content_type = request.headers.get("content-type", "")
    audio_bytes: bytes | None = None
    audio_format: str | None = None

    if "multipart" in content_type:
        form = await request.form()
        model_json = form.get("model", "{}")
        model = ConversationUpdateWithRecaptchaToken.model_validate_json(model_json)
        audio_file = form.get("audio_file")
        if audio_file is not None:
            audio_bytes = await audio_file.read()
            audio_format = form.get("audio_format", "webm")
    else:
        body = await request.json()
        model = ConversationUpdateWithRecaptchaToken.model_validate(body)

    tenant_id = get_tenant_context()

    # validate recaptcha token
    reCaptchaToken = model.recaptcha_token or None
    is_valid, score, reason = verify_recaptcha_token(reCaptchaToken, agent=agent)
    if not is_valid:
        logger.warning(f"reCAPTCHA verification failed: {reason}")
        raise AppException(error_key=ErrorKey.RECAPTCHA_VERIFICATION_FAILED, status_code=403)

    current_user_id = get_current_user_id()
    base_url = str(request.base_url).rstrip("/")

    async def run_turn() -> dict:
        # process attachments from metadata
        await process_attachments_from_metadata(
            base_url=base_url,
            conversation_id=conversation_id,
            model=model,
            tenant_id=tenant_id,
            current_user_id=current_user_id,
            file_manager_service=injector.get(FileManagerService),
        )

        updated_conversation = await process_conversation_update_with_agent(
            conversation_id=conversation_id,
            model=model,
            tenant_id=tenant_id,
            current_user_id=current_user_id,
            audio_bytes=audio_bytes,
            audio_format=audio_format,
        )

        # invalidate the cache for the conversation
        await invalidate_cache("conversations:in_progress_poll", conversation_id)

        upd_conv_pyd: ConversationRead = ConversationRead.model_validate(updated_conversation)
        return upd_conv_pyd.model_dump(mode="json")

    if "text/event-stream" in request.headers.get("accept", ""):
        response = stream_turn(request, run_turn, conversation_id)
    else:
        response = JSONResponse(content=await run_turn())

    agent_security_settings = agent.security_settings if agent and hasattr(agent, "security_settings") else None
    apply_agent_cors_headers(request, response, agent_security_settings)

    return response


async def _any_conversation_read(request: Request):
    """Allow access if the caller has either READ or READ_IN_PROGRESS."""
    from app.auth.utils import has_permission

    # A guest was bound to this conversation by auth_for_conversation_resource (GEN-182)
    if get_current_auth_mode() == "guest_token" and getattr(request.state, "guest_token", None):
        return
    for source in ("guest_token", "api_key", "user"):
        obj = getattr(request.state, source, None)
        if obj is None:
            continue
        perms = obj.get("permissions", []) if isinstance(obj, dict) else getattr(obj, "permissions", [])
        if has_permission(perms, P.Conversation.READ) or has_permission(perms, P.Conversation.READ_IN_PROGRESS):
            return
    raise AppException(ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, status_code=403)


async def _agent_of_conversation_to_finalize(
    service: ConversationService, agent_config_service: AgentConfigService, conversation_id: UUID
):
    """The agent behind the conversation's operator, or None when it no longer exists (or the
    conversation does not: the finalize itself reports that)."""
    conversation = await service.get_conversation_by_id(conversation_id, raise_not_found=False)
    if not conversation:
        return None
    try:
        return await agent_config_service.get_by_operator_id(conversation.operator_id)
    except AppException as exc:
        if exc.error_key != ErrorKey.AGENT_NOT_FOUND:
            raise
        logger.warning(f"Finalizing conversation {conversation_id}: its agent was not found")
        return None


async def _agent_id_of_conversation(service: ConversationService, conversation_id: UUID) -> UUID | None:
    conversation = await service.get_conversation_by_id_with_operator_agent(conversation_id)
    agent = conversation.operator.agent if conversation and conversation.operator else None
    return agent.id if agent else None


@router.get(
    "/{conversation_id}/messages/{message_id}/audio",
    dependencies=[
        Depends(auth_for_conversation_resource),
        Depends(_any_conversation_read),
    ],
)
async def get_message_audio(
    conversation_id: UUID,
    message_id: UUID,
    transcript_message_service: TranscriptMessageService = Injected(TranscriptMessageService),
):
    """Stream audio data for a transcript message."""
    import io

    from fastapi.responses import StreamingResponse

    from app.core.utils.cache_headers import no_store_headers

    repo = transcript_message_service.transcript_message_repo
    message = await repo.get_message_by_message_id(message_id)

    if not message or message.conversation_id != conversation_id or not message.audio_data:
        raise AppException(error_key=ErrorKey.MESSAGE_NOT_FOUND, status_code=404)

    content_type = f"audio/{message.audio_format or 'mp3'}"
    return StreamingResponse(
        io.BytesIO(message.audio_data),
        media_type=content_type,
        headers={
            "Content-Length": str(len(message.audio_data)),
            **no_store_headers(),
        },
    )


@router.patch(
    "/in-progress/finalize/{conversation_id}",
    dependencies=[
        Depends(auth),
        Depends(permissions(P.Conversation.UPDATE_IN_PROGRESS)),
    ],
)
async def finalize(
    conversation_id: UUID,
    finalize: InProgressConversationTranscriptFinalize,
    service: ConversationService = Injected(ConversationService),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
    agent_config_service: AgentConfigService = Injected(AgentConfigService),
):
    """
    Finalize the conversation so that no more partial updates are allowed.
    Optionally trigger the final analysis or let another endpoint handle it.
    """

    def notify_socket(roomId: str):
        tenant_id = get_tenant_context()

        _ = asyncio.create_task(
            socket_connection_manager.broadcast(
                msg_type="finalize",
                room_id=roomId,
                current_user_id=get_current_user_id(),
                payload={"conversation_id": str(conversation_id)},
                required_topic="finalize",
                tenant_id=tenant_id,
            )
        )

    # Resolve analyst: explicit override > agent's configured analyst > default seed.
    # A conversation whose agent no longer exists is still finalized; the caller is told.
    agent = await _agent_of_conversation_to_finalize(service, agent_config_service, conversation_id)
    agent_id = agent.id if agent else None
    analyst_id = finalize.llm_analyst_id or (agent.llm_analyst_id if agent else None)
    default_for_missing_agent = agent is None and not finalize.llm_analyst_id

    finalized_conversation_analysis = await service.finalize_in_progress_conversation(
        conversation_id=conversation_id,
        llm_analyst_id=analyst_id,
    )

    # Notify dashboard and conversation room only once the conversation is really finalized —
    # announcing it up front makes listeners drop a conversation a failed finalize left running.
    notify_socket(conversation_id)
    notify_socket(SocketRoomType.DASHBOARD)

    # Increment finalized conversation counters in background
    if agent_id:
        spawn(update_conversation_finalized(agent_id), name=f"analytics:finalize:{conversation_id}")

    await invalidate_cache("conversations:in_progress_poll", conversation_id)
    if finalized_conversation_analysis is None:
        analyst = "the default LLM analyst" if default_for_missing_agent else "its LLM analyst"
        message = f"Conversation finalized without an analysis because {analyst} is inactive."
        if agent is None:
            message += " The conversation's agent was not found."
        return ConversationFinalizedWithoutAnalysis(
            conversation_id=conversation_id,
            reason=ErrorKey.LLM_ANALYST_INACTIVE.value,
            message=message,
            agent_not_found=agent is None,
        )
    if agent is None:
        agent_note = "The conversation's agent was not found"
        agent_note += ", so the default LLM analyst was used." if default_for_missing_agent else "."
        return FinalizedConversationAnalysisRead(
            **finalized_conversation_analysis.model_dump(),
            message=f"Conversation finalized. {agent_note}",
            agent_not_found=True,
        )
    return finalized_conversation_analysis


@router.patch(
    "/in-progress/takeover-super/{conversation_id}",
    dependencies=[
        Depends(auth),
        Depends(permissions(P.Conversation.TAKEOVER_IN_PROGRESS)),
    ],
)
async def takeover_supervisor(
    conversation_id: UUID,
    service: ConversationService = Injected(ConversationService),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
):
    """
    Take over conversation from agent by a supervisor.
    """
    conversation_taken_over = await service.supervisor_takeover_conversation(conversation_id)

    tenant_id = get_tenant_context()
    _ = asyncio.create_task(
        socket_connection_manager.broadcast(
            msg_type="takeover",
            room_id=conversation_taken_over.id,
            current_user_id=get_current_user_id(),
            required_topic="takeover",
            tenant_id=tenant_id,
        )
    )

    _ = asyncio.create_task(
        socket_connection_manager.broadcast(
            msg_type="takeover",
            room_id=SocketRoomType.DASHBOARD,
            current_user_id=get_current_user_id(),
            required_topic="takeover",
            tenant_id=tenant_id,
        )
    )

    return conversation_taken_over


@router.get(
    "",
    response_model=ConversationPaginatedResponse,
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def get_conversations_list(
    conversation_filter: ConversationFilter = Depends(),
    conversations_service: ConversationService = Injected(ConversationService),
):
    """Get paginated list of conversations with total count."""
    conversations = await conversations_service.get_conversations(conversation_filter)
    total = await conversations_service.count_conversations(conversation_filter)

    # Calculate pagination info
    page = (conversation_filter.skip // conversation_filter.limit) + 1 if conversation_filter.limit > 0 else 1
    has_more = (conversation_filter.skip + len(conversations)) < total

    return ConversationPaginatedResponse(
        items=conversations,
        total=total,
        page=page,
        page_size=conversation_filter.limit,
        has_more=has_more,
    )


@router.get(
    "/filter/count",
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def get_conversation_count(
    conversation_filter: ConversationFilter = Depends(),
    conversations_service: ConversationService = Injected(ConversationService),
):
    return await conversations_service.count_conversations(conversation_filter)


@router.patch(
    "/issues/{message_feedback_id}",
    response_model=MessageIssueRead,
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.UPDATE))],
)
async def update_message_issue(
    message_feedback_id: UUID,
    payload: IssueUpdate,
    transcript_message_service: TranscriptMessageService = Injected(
        TranscriptMessageService
    ),
):
    """Partially update a reported issue: omitted fields are kept, null clears."""
    return await transcript_message_service.update_issue(message_feedback_id, payload)


@router.get(
    "/issues/{message_feedback_id}/notes",
    response_model=list[IssueNoteRead],
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def list_message_issue_notes(
    message_feedback_id: UUID,
    transcript_message_service: TranscriptMessageService = Injected(
        TranscriptMessageService
    ),
):
    return await transcript_message_service.list_issue_notes(message_feedback_id)


@router.post(
    "/issues/{message_feedback_id}/notes",
    response_model=IssueNoteRead,
    status_code=201,
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.UPDATE))],
)
async def add_message_issue_note(
    message_feedback_id: UUID,
    payload: IssueNoteCreate,
    transcript_message_service: TranscriptMessageService = Injected(
        TranscriptMessageService
    ),
):
    return await transcript_message_service.add_issue_note(message_feedback_id, payload)


@router.get(
    "/issues/{message_feedback_id}/history",
    response_model=list[IssueHistoryEvent],
    dependencies=[Depends(auth), Depends(permissions(P.Conversation.READ))],
)
async def list_message_issue_history(
    message_feedback_id: UUID,
    transcript_message_service: TranscriptMessageService = Injected(
        TranscriptMessageService
    ),
):
    return await transcript_message_service.list_issue_history(message_feedback_id)


@router.delete(
    "/{conversation_id}/gdpr",
    dependencies=[
        Depends(auth),
        Depends(require_admin_user),
        Depends(permissions(P.Conversation.DELETE_GDPR)),
    ],
)
async def gdpr_delete_conversation(
    conversation_id: UUID,
    mode: Optional[GdprDeleteMode] = Query(
        default=None,
        description=(
            "Deletion mode for GDPR Right-to-Erasure. Defaults to the value "
            "of the GDPR_DEFAULT_DELETE_MODE setting (typically 'soft')."
        ),
    ),
    conversations_service: ConversationService = Injected(ConversationService),
):
    """Admin-only GDPR Right-to-Erasure delete for a single conversation.

    The endpoint is intentionally additive: the existing internal
    ``ConversationService.delete_conversation`` continues to work for the
    stale-cleanup path. This route simply exposes a new admin-gated entry
    point that supports the three documented modes (soft/anonymize/hard) so
    deployments can pick the policy that fits their compliance posture
    without code changes.
    """
    effective_mode = mode or GdprDeleteMode(settings.GDPR_DEFAULT_DELETE_MODE)
    return await conversations_service.gdpr_delete_conversation(
        conversation_id, effective_mode
    )


@router.patch(
    "/message/add-feedback/{message_id}",
    dependencies=[
        Depends(auth_for_message),
        Depends(permissions(P.Conversation.UPDATE_IN_PROGRESS)),
    ],
)
async def add_message_feedback(
    message_id: UUID,
    transcript_feedback: TranscriptSegmentFeedback,
    transcript_message_service: TranscriptMessageService = Injected(TranscriptMessageService),
    conversation_service: ConversationService = Injected(ConversationService),
):
    _, conversation_id, previous_feedback = await transcript_message_service.add_transcript_message_feedback(
        message_id, transcript_feedback
    )

    # Only adjust thumbs counters/analytics when an actual rating is supplied.
    # A comment-only update (feedback is None) must not affect thumbs up/down.
    if transcript_feedback.feedback is not None:
        # Get the conversation and update thumbs up/down counts
        conversation = await conversation_service.get_conversation_by_id(conversation_id, raise_not_found=True)

        # Update conversation thumbs up/down counts based on feedback type
        increment_feedback(conversation, transcript_feedback, previous_feedback)

        # Persist the updated conversation
        await conversation_service.update_conversation(conversation)

        # Fire incremental analytics update for thumbs in background
        is_thumbs_up = transcript_feedback.feedback in (Feedback.GOOD, Feedback.VERY_GOOD)
        if agent_id := await _agent_id_of_conversation(conversation_service, conversation_id):
            spawn(update_feedback_given(agent_id, is_thumbs_up), name=f"analytics:thumbs:{conversation_id}")

    return {"message": f"Successfully added message feedback, for message id:{message_id} "}


@router.patch(
    "/feedback/{conversation_id}",
    dependencies=[
        Depends(auth),
        Depends(permissions(P.Conversation.UPDATE_IN_PROGRESS)),
    ],
)
async def add_conversation_feedback(
    conversation_id: UUID,
    feedback: Feedback = Body(..., embed=True),
    feedback_message: str = Body(..., embed=True),
    conversations_service: ConversationService = Injected(ConversationService),
):
    await conversations_service.add_conversation_feedback(conversation_id, feedback, feedback_message)
    return {"message": f"Successfully added feedback, in conversation id:{conversation_id}"}


@router.get(
    "/{conversation_id}/agent-response-logs",
    response_model=list[AgentResponseLogSummaryRead],
    dependencies=[
        Depends(auth),
        Depends(permissions(P.Conversation.READ)),
        Depends(require_visible_conversation),
    ],
)
async def get_agent_response_logs_by_conversation(
    conversation_id: UUID,
    agent_response_log_service: AgentResponseLogService = Injected(AgentResponseLogService),
):
    """
    Return token usage and cost for each agent message in the conversation.
    Used by the Transcript dialog to display per-message costs when the switch is enabled.
    """
    return await agent_response_log_service.get_reply_summaries(conversation_id)


@router.get(
    "/{conversation_id}/guardrail-events",
    response_model=list[GuardrailEventRead],
    dependencies=[
        Depends(auth),
        Depends(permissions(P.Conversation.READ)),
        Depends(require_visible_conversation),
    ],
)
async def get_guardrail_events_by_conversation(
    conversation_id: UUID,
    guardrail_service: GuardrailService = Injected(GuardrailService),
):
    return await guardrail_service.list_for_conversation(conversation_id)


@router.get(
    "/message/agent-response-log/{message_id}",
    dependencies=[
        Depends(auth),
        Depends(permissions(P.Conversation.READ)),
    ],
)
async def get_agent_response_log_by_message(
    message_id: UUID,
    agent_response_log_service: AgentResponseLogService = Injected(AgentResponseLogService),
    conversations_service: ConversationService = Injected(ConversationService),
):
    """
    Return the stored agent response log associated with a given transcript (message) id.
    """
    log_entry = await agent_response_log_service.get_log_for_message(message_id)
    if not log_entry or not await conversations_service.is_conversation_visible(log_entry.conversation_id):
        raise AppException(ErrorKey.MESSAGE_NOT_FOUND, status_code=404)

    # Return a JSON-serializable view (raw_response is stored as text/json string)
    return {
        "id": str(log_entry.id),
        "conversation_id": str(log_entry.conversation_id),
        "transcript_message_id": str(log_entry.transcript_message_id),
        "raw_response": log_entry.raw_response,
        "logged_at": log_entry.logged_at.isoformat() if log_entry.logged_at else None,
        "input_tokens": log_entry.input_tokens,
        "output_tokens": log_entry.output_tokens,
        "total_tokens": log_entry.total_tokens,
        "cost_usd": float(log_entry.cost_usd) if log_entry.cost_usd is not None else None,
        **agent_response_log_service.get_reply_status(log_entry),
    }


# Legacy mode: WebSocket endpoints for backward compatibility when not using standalone WS service.
# Set VITE_WEBSOCKET_VERSION=1 to use these endpoints.
@router.websocket("/ws/{conversation_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    conversation_id: UUID,
    principal: SocketPrincipal = socket_auth_conversation([P.Conversation.READ_IN_PROGRESS]),
    lang: Optional[str] = Query(default="en"),
    topics: list[str] = Query(default=["message"]),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
):
    tenant_id = principal.tenant_id
    await socket_connection_manager.connect(
        websocket=websocket,
        room_id=conversation_id,
        user_id=principal.user_id,
        permissions=principal.permissions,
        tenant_id=tenant_id,
        topics=topics,
    )

    try:
        while True:
            data = await websocket.receive_text()
            logger.debug("Received data: %s", data)
    except WebSocketDisconnect:
        logger.debug(f"WebSocket disconnected for conversation {conversation_id} (tenant: {tenant_id})")
        await socket_connection_manager.disconnect(websocket, conversation_id, tenant_id)
    except Exception as e:
        logger.exception("Unexpected WebSocket error: %s", e)
        # Attempt to disconnect even if we don't know the exact room/tenant
        try:
            await socket_connection_manager.disconnect(websocket, conversation_id, tenant_id)
        except Exception:
            # Fallback: disconnect without room info (searches all rooms)
            await socket_connection_manager.disconnect(websocket, None, None)
        await send_socket_error(websocket, ErrorKey.INTERNAL_ERROR, lang)
        await websocket.close(code=1011)


@router.websocket("/ws/dashboard/list")
async def websocket_dashboard_endpoint(
    websocket: WebSocket,
    principal: SocketPrincipal = socket_auth([P.Conversation.READ_IN_PROGRESS]),
    lang: Optional[str] = Query(default="en"),
    topics: list[str] = Query(
        default=["message", "update", "finalize", "hostile", "statistics", "notification"]
    ),
    socket_connection_manager: SocketConnectionManager = Injected(SocketConnectionManager),
    dashboard_service: DashboardService = Injected(DashboardService),
):
    """
    Websocket endpoint for dashboard to receive messages from the server.
    Sends initial conversation_list on connect so the client gets current state immediately.
    """
    tenant_id = principal.tenant_id
    await socket_connection_manager.connect(
        websocket,
        SocketRoomType.DASHBOARD,
        principal.user_id,
        principal.permissions,
        tenant_id=tenant_id,
        topics=topics,
    )

    # Send initial conversation list on connect so the client receives data immediately.
    # Use raw websocket (same as SocketConnectionManager) for reliable delivery.
    send_ws = websocket
    if hasattr(websocket, "_websocket"):
        send_ws = websocket._websocket
    try:
        from_date = datetime.now(timezone.utc) - timedelta(days=30)
        response = await dashboard_service.get_active_conversations(
            page=1, page_size=5, from_date=from_date, to_date=datetime.now(timezone.utc)
        )
        conversations = [dashboard_service.to_active_conversation_dict(c) for c in response.conversations]
        initial_msg = json.dumps(
            {"type": "conversation_list", "payload": {"conversations": conversations, "total": response.total}},
            default=str,
        )
        await send_ws.send_text(initial_msg)
        logger.info("Sent initial conversation_list to dashboard client (%d conversations)", len(conversations))
    except Exception as exc:
        logger.warning("Failed to send initial conversation_list: %s", exc)

    try:
        while True:
            data = await websocket.receive_text()
            logger.debug("Received data: %s", data)
    except WebSocketDisconnect:
        logger.debug(f"WebSocket disconnected for dashboard (tenant: {tenant_id})")
        await socket_connection_manager.disconnect(websocket, "DASHBOARD", tenant_id)
    except Exception as e:
        logger.exception("Unexpected WebSocket error: %s", e)
        # Attempt to disconnect even if we don't know the exact room/tenant
        try:
            await socket_connection_manager.disconnect(websocket, "DASHBOARD", tenant_id)
        except Exception:
            # Fallback: disconnect without room info (searches all rooms)
            await socket_connection_manager.disconnect(websocket, None, None)
        await send_socket_error(websocket, ErrorKey.INTERNAL_ERROR, lang)
        await websocket.close(code=1011)
