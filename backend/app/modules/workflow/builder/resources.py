"""
Tenant resources the Workflow Builder can attach to nodes.

A person asks for "the Northstar knowledge base" or "our Zendesk"; the node
needs an id. This lists what exists (id, name, type only, never credentials)
so the builder can fill those fields itself instead of leaving every workflow
half configured.
"""

import logging
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)

KINDS = {
    "knowledge_bases": "set as knowledgeBaseNode.selectedBases (a list of ids)",
    "integrations": "set as app_settings_id on Zendesk, Slack, WhatsApp, Salesforce and Jira nodes",
    "data_sources": "set as dataSourceId on Gmail, Calendar, Read Mails and SQL nodes",
}


# The seeded knowledge base that queries the platform's own database (conversations,
# operators). Tenants seeded before it was marked internal still have it unmarked, so it is
# also recognised by its seeded name: a customer-facing bot must never be wired to it.
SEEDED_SQL_KNOWLEDGE_BASE = "Genassist SQL Database Knowledge Base"


def is_platform_knowledge_base(kb: Any) -> bool:
    """The platform's own knowledge bases, never the tenant's content: not offered to the builder."""
    return (getattr(kb, "source", None) or "") == "internal" or (
        (getattr(kb, "name", None) or "").strip() == SEEDED_SQL_KNOWLEDGE_BASE
    )


async def _knowledge_bases() -> List[Dict[str, Any]]:
    from app.dependencies.injector import injector
    from app.services.agent_knowledge import KnowledgeBaseService

    items = await injector.get(KnowledgeBaseService).get_all()
    return [
        {"id": str(kb.id), "name": kb.name, "type": kb.type, "description": kb.description or ""}
        for kb in items
        if not is_platform_knowledge_base(kb)
    ]


async def _integrations() -> List[Dict[str, Any]]:
    from app.dependencies.injector import injector
    from app.services.app_settings import AppSettingsService

    items = await injector.get(AppSettingsService).get_all()
    return [
        {"id": str(item.id), "name": item.name, "type": str(getattr(item.type, "value", item.type))}
        for item in items
        if getattr(item, "is_active", 1)
    ]


async def _data_sources() -> List[Dict[str, Any]]:
    from app.dependencies.injector import injector
    from app.services.datasources import DataSourceService

    items = await injector.get(DataSourceService).get_all()
    return [
        {"id": str(item.id), "name": item.name, "type": item.source_type}
        for item in items
        if getattr(item, "is_active", 1)
    ]


_LOADERS: Dict[str, Callable] = {
    "knowledge_bases": _knowledge_bases,
    "integrations": _integrations,
    "data_sources": _data_sources,
}


async def describe_resources(kind: str) -> str:
    kind = str(kind or "").strip().lower().replace(" ", "_").replace("-", "_")
    if kind not in _LOADERS:
        return f"ERROR: unknown kind '{kind}'. Use one of: {', '.join(KINDS)}."
    try:
        items = await _LOADERS[kind]()
    except Exception as exc:
        logger.warning("Workflow builder could not list %s: %s", kind, exc, exc_info=True)
        return f"ERROR: could not list {kind}: {exc}"
    if not items:
        return (
            f"No {kind.replace('_', ' ')} exist yet. Leave the field unset and tell the person "
            f"they need to create one and select it on the node."
        )
    lines = [f"{kind} ({KINDS[kind]}):"]
    for item in items:
        extra = f" — {item['description'][:120]}" if item.get("description") else ""
        lines.append(f"- {item['name']} [{item.get('type', '')}] id={item['id']}{extra}")
    return "\n".join(lines)


SUMMARY_LIMIT = 12
SUMMARY_DESCRIPTION_CHARS = 60


def _summary_item(item: Dict[str, Any]) -> str:
    """name [type] id=…, plus the start of its description: what it is about decides whether it fits."""
    text = f"{item['name']} [{item.get('type', '')}] id={item['id']}"
    description = " ".join(str(item.get("description") or "").split())
    if description:
        clipped = description if len(description) <= SUMMARY_DESCRIPTION_CHARS else description[: SUMMARY_DESCRIPTION_CHARS - 1] + "…"
        text += f" (\"{clipped}\")"
    return text


async def summary() -> str:
    """
    All kinds in one compact block, for the workflow outline. The builder then knows
    what it can attach without a lookup call; the full listing stays available.
    """
    lines: List[str] = []
    for kind, loader in _LOADERS.items():
        try:
            items = await loader()
        except Exception as exc:
            logger.warning("Workflow builder could not list %s: %s", kind, exc)
            continue
        if not items:
            lines.append(f"- {kind.replace('_', ' ')}: none yet")
            continue
        shown = ", ".join(_summary_item(item) for item in items[:SUMMARY_LIMIT])
        more = f" … and {len(items) - SUMMARY_LIMIT} more (list_resources)" if len(items) > SUMMARY_LIMIT else ""
        lines.append(f"- {kind.replace('_', ' ')}: {shown}{more}")
    if not lines:
        return ""
    return "Workspace resources (set an id on the node only when it fits the request; none fits: leave it for Setup; several fit: ask):\n" + "\n".join(lines)


# ── Model names (GEN-142) ─────────────────────────────────────────────────
# A Train Model step registers its model under the step's name, and the run refuses to
# train when another step already registered a model with that name. The builder checks
# its Train steps' names the same way before a test, so it renames instead of failing.

FREE_NAME_TRIES = 8


def model_trained_by(model: Any, node_id: str) -> bool:
    """Whether ``model`` was registered by the Train step ``node_id`` (TrainModelNode._model_for_name)."""
    owner = getattr(model, "trained_by_node_id", None)
    if owner is not None:
        return str(owner) == node_id
    # Models from before the owner columns carry the node in their description.
    return f"[train-model-node:{node_id}]" in (getattr(model, "description", None) or "")


async def taken_model_names(train_steps: Dict[str, str]) -> Dict[str, Dict[str, str]]:
    """
    For each Train step (node id -> its name) whose name another step's model already has:
    {node id: {"name": the taken name, "free": a similar name nobody uses}}. A step that
    registered the model itself keeps its name: its runs add versions to it. A lookup that
    fails reports nothing; the run still refuses a taken name with its own message.
    """
    if not train_steps:
        return {}
    from app.dependencies.injector import injector
    from app.services.ml_models import MLModelsService

    service = injector.get(MLModelsService)
    in_use = {str(name).strip() for name in train_steps.values()}
    taken: Dict[str, Dict[str, str]] = {}
    try:
        for node_id, raw_name in train_steps.items():
            name = str(raw_name or "").strip()
            if not name:
                continue
            model = await service.get_by_name(name)
            if model is None or model_trained_by(model, node_id):
                continue
            free = ""
            for number in range(2, 2 + FREE_NAME_TRIES):
                candidate = f"{name} {number}"
                if candidate not in in_use and await service.get_by_name(candidate) is None:
                    free = candidate
                    in_use.add(candidate)
                    break
            taken[node_id] = {"name": name, "free": free}
    except Exception as exc:
        logger.warning("Workflow builder could not check model names: %s", exc)
        return {}
    return taken
