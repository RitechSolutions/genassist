import logging
from app.core.utils.sensitive_data_utils import redact_sensitive_substrings
from app.core.utils.string_utils import truncate_for_log
from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi_injector import Injected
from app.core.permissions.constants import Permissions as P
from app.auth.dependencies import auth, permissions
from app.auth.dependencies_agent_security import require_own_agent
from app.auth.utils import api_key_header
from app.cache.redis_cache import invalidate_agent_cache
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils.db_connection_utils import release_idle_connection
from app.modules.workflow.agents.attachment_trust import strip_server_attachment_fields
from app.modules.workflow.engine.nodes.agent_node import AGENT_ERROR_MESSAGE
from app.modules.workflow.engine.pii_anonymizer import INPUT_REDACTION_ENTITIES, PIIAnonymizer
from app.modules.workflow.registry import RegistryItem
from app.schemas.agent import QueryRequest, QueryResponse
from app.services.agent_config import AgentConfigService
from app.services.guardrails import record_events_without_conversation

logger = logging.getLogger(__name__)
router = APIRouter()
_pii_redactor = PIIAnonymizer(entities=INPUT_REDACTION_ENTITIES)
_RESERVED_METADATA_ROOTS = {"message", "session", "initial_values", "__dict__"}


def caller_metadata(metadata: Optional[Dict[str, Any]], *, allow_live_result: bool = False) -> Dict[str, Any]:
    """The caller's metadata without the keys that would set the server's own workflow state.

    The workflow state expands dotted keys by walking its attributes, so a reserved root
    (the message, the session, the initial values) or any `__dunder__` segment
    (`__dict__.attachments`) would set values around the server's own checks. Only the live
    voice route may supply `live_result`; a client's copy would replace the agent's reply.
    """
    kept: Dict[str, Any] = {}
    for key, value in (metadata or {}).items():
        segments = str(key).split(".")
        if segments[0] in _RESERVED_METADATA_ROOTS or any(s.startswith("__") for s in segments):
            continue
        if not allow_live_result and "live_result" in segments:
            continue
        kept[key] = value
    return kept


def _is_failed_reply(engine_result: Dict[str, Any]) -> bool:
    if "state" not in engine_result:
        return False
    if engine_result.get("status") == "failed":
        return True
    reply = engine_result.get("output")
    state = engine_result["state"]
    statuses = state.get("nodeExecutionStatus") if isinstance(state, dict) else None
    if not reply or not isinstance(statuses, dict):
        return False
    return any(
        isinstance(entry, dict) and entry.get("status") == "failed" and entry.get("output") == reply
        for entry in statuses.values()
    )


@router.post("/switch/{agent_id}", response_model=Dict[str, Any], dependencies=[
        Depends(auth),
        Depends(permissions(P.Agent.SWITCH))
    ])
async def switch_agent(
        agent_id: UUID,
        config_service: AgentConfigService = Injected(AgentConfigService),
        ):
    """
    Switch an agent between active and inactive states.

    Updates the database directly - all server instances will see the change
    immediately on the next agent query (database is source of truth).

    Invalidates the cache for this agent to ensure fresh data is fetched.
    """
    # Get the agent configuration
    agent_model = await config_service.get_by_id_full(agent_id)
    if agent_model.is_active:
        await config_service.switch_agent(agent_id, switch=False)
        # Invalidate cache after updating the agent
        await invalidate_agent_cache(agent_id, agent_model.operator.user.id)
        logger.info(f"Agent {agent_id} switched to inactive and cache invalidated")
        return {"status": "success", "message": "Agent switched to inactive"}
    else:
        await config_service.switch_agent(agent_id, switch=True)
        # Invalidate cache after updating the agent
        await invalidate_agent_cache(agent_id, agent_model.operator.user.id)
        logger.info(f"Agent {agent_id} switched to active and cache invalidated")
        return {"status": "success", "message": "Agent switched to active"}


@router.post("/{agent_id}/query/{thread_id}", response_model=QueryResponse, dependencies=[
        Depends(auth),
        Depends(require_own_agent),
    ])
async def query_agent(
        agent_id: UUID,
        thread_id: str,
        request: QueryRequest,
        agent_service: AgentConfigService = Injected(AgentConfigService),
        api_key: Optional[str] = Depends(api_key_header),
):
    if api_key and thread_id == api_key:
        logger.warning("API key used as thread_id for agent %s; send a per-conversation id instead", str(agent_id)[:8])
    metadata = caller_metadata(request.metadata)
    # This route has no conversation, so nothing here resolves an attachment: the caller's
    # copy must not carry the server's own file fields (a local path the agent would read).
    strip_server_attachment_fields(metadata)
    result = await run_query_agent_logic(
        agent_service, str(agent_id), _pii_redactor.redact(request.query), {**metadata, "thread_id": thread_id}
    )
    engine_result = result.get("row_agent_response") or {}
    record_events_without_conversation(agent_id, engine_result)
    if _is_failed_reply(engine_result):
        result["response"] = AGENT_ERROR_MESSAGE
    return result


async def run_query_agent_logic(
        agent_service: AgentConfigService,
        agent_id: str,
        session_message: str,
        metadata: Optional[Dict[str, Any]] = None,
        persist: bool = True,
        live_voice: bool = False,
        ):
    """
    Run a query against an agent.

    Fetches agent from database on demand - always gets latest configuration.

    persist=False skips writing this turn to the conversation memory — used by the
    start greeting trigger so its synthetic instruction never leaks into chat history.
    """

    # Fetch agent from database and execute
    agent = await agent_service.get_by_id_full(UUID(agent_id))
    if not agent.is_active:
        raise AppException(ErrorKey.AGENT_INACTIVE, status_code=400)

    # Release the pooled connection before the workflow/LLM run so it isn't held
    # idle-in-transaction for the duration of the call (see
    # genassist-outage-report-2026-09-03.md, release point #2).
    await release_idle_connection(context=f"agent {agent_id}")

    agent = RegistryItem(agent)

    logger.debug(f"Workflow Metadata: {metadata}")

    result = await agent.execute(
            session_message=session_message,
            metadata=metadata,
            persist=persist,
            live_voice=live_voice,
            )
    logger.debug("Workflow Final Result: %s", truncate_for_log(redact_sensitive_substrings(str(result))))

    backward_compatibility_result = {
                "status": result.get("status"),
                "response": result.get("output"),
                "agent_id": agent_id,
                "thread_id": metadata.get("thread_id"),
                "rag_used": False,
                "row_agent_response": result,
                "token_usage": result.get("token_usage", {}),
                "cost_usd": result.get("cost_usd", 0.0),
                "has_failures": result.get("has_failures", False),
                "failed_nodes": result.get("failed_nodes", []),
    }

    logger.debug("Result: %s", truncate_for_log(redact_sensitive_substrings(str(result))))
    logger.debug("Backward compatibility result: %s", truncate_for_log(redact_sensitive_substrings(str(backward_compatibility_result))))
    if backward_compatibility_result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message"))
    return backward_compatibility_result