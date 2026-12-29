"""Who may put an ML model live by hand (GEN-91, scope item 1.10).

With the ML redesign switch on, putting a different model file live needs
promote:ml_model: promoting a version or a pipeline run, or an edit that
removes the model's file. An edit that brings a new file only makes a
candidate, so update:ml_model is enough. Off, a new file goes live and needs
update:ml_model, as before. Admins hold "*". A
scheduled run put live automatically runs in the pipeline task, not through
these routes, so it needs neither.

Running a workflow's Train Model node needs no check here either: with the
switch on, a retrain of a model that has an Active version is kept as a
candidate (TrainModelNode._register_trained_model), so only Promote puts it
live (GEN-173).
"""

from typing import Any, Optional

from fastapi import Request
from fastapi_injector import Injected

from app.auth.dependencies import permissions
from app.auth.utils import has_permission
from app.core.permissions.constants import Permissions as P
from app.services.feature_flag import ML_REDESIGN_FLAG, FeatureFlagService


async def promote_permission(flags: FeatureFlagService) -> str:
    """The permission a hand promote needs right now."""
    return P.MlModel.PROMOTE if await flags.is_enabled(ML_REDESIGN_FLAG) else P.MlModel.UPDATE


async def require_promote_permission(
    request: Request, flags: FeatureFlagService = Injected(FeatureFlagService)
) -> None:
    await permissions(await promote_permission(flags))(request)


def caller_permissions(request: Request) -> list[str]:
    """The permissions of the request's guest token, API key or user."""
    state = request.state
    if getattr(state, "guest_token", None):
        return list(state.guest_token.get("permissions", []))
    if getattr(state, "api_key", None):
        return list(state.api_key.permissions or [])
    if getattr(state, "user", None):
        return list(state.user.permissions or [])
    return []


def may_read_workflows(request: Request) -> bool:
    return has_permission(caller_permissions(request), P.Workflow.READ)


async def may_promote(request: Request, flags: FeatureFlagService) -> bool:
    return has_permission(caller_permissions(request), await promote_permission(flags))


def _same(sent: Any, current: Any) -> bool:
    return str(sent or "") == str(current or "")


def replaces_model_file(sent: dict, current: Optional[Any]) -> bool:
    """Whether an edit puts a different model file live.

    Mirrors MLModelsService.update: with an uploaded file (pkl_file_id) that
    isn't changing, the sent pkl_file is ignored, so it changes nothing.
    """
    if current is None:
        return False
    if "pkl_file_id" in sent and not _same(sent["pkl_file_id"], current.pkl_file_id):
        return True
    if current.pkl_file_id:
        return False
    return "pkl_file" in sent and not _same(sent["pkl_file"], current.pkl_file)


def brings_new_model_file(sent: dict, current: Any) -> bool:
    """Whether an edit attaches a file the model doesn't serve yet, rather than
    removing the one it has."""
    return replaces_model_file(sent, current) and bool(sent.get("pkl_file_id") or sent.get("pkl_file"))
