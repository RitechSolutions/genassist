"""A guest token acts only on the conversation it was issued for, never as a sign-in (GEN-182)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import jwt
import pytest
from fastapi import WebSocketException
from fastapi.routing import APIRoute
from starlette_context import context, request_cycle_context

import app.dependencies.injector as global_injector
import inspect

from app.api.v1.routes import agent_knowledge, conversations, voice, voice_live
from app.auth import dependencies
from app.auth import dependencies_conversations as conv_deps
from app.core.exceptions.exception_classes import AppException
from app.core.permissions.constants import Permissions as P
from app.schemas.socket_principal import SocketPrincipal
from app.services.auth import AuthService

SECRET = "unit-test-secret"
OWNER = uuid4()
AGENT = uuid4()
CONVERSATION = uuid4()


@pytest.fixture
def auth_service(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", SECRET)
    return AuthService()


@pytest.fixture
def owner(monkeypatch):
    # The API key's user: an admin, so a guest acting as this user would pass every check
    user = SimpleNamespace(
        id=OWNER, is_active=1, force_upd_pass_date=None, roles=[SimpleNamespace(name="admin")],
        permissions=["*"], operator=None,
    )
    users = SimpleNamespace(get_by_id_for_auth=AsyncMock(return_value=user))
    monkeypatch.setattr(global_injector, "injector", SimpleNamespace(get=lambda _cls: users))
    return SimpleNamespace(user=user, users=users)


def _guest(service, conversation=CONVERSATION, **extra):
    return service.create_guest_token(
        tenant_id="master", agent_id=str(AGENT), conversation_id=str(conversation), user_id=str(OWNER), **extra
    )


def _guest_issued_before_typ():
    payload = {
        "sub": f"guest:{CONVERSATION}", "user_id": str(OWNER), "type": "guest", "tenant_id": "master",
        "agent_id": str(AGENT), "conversation_id": str(CONVERSATION),
        "permissions": [P.Conversation.UPDATE_IN_PROGRESS],
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
    }
    return jwt.encode(payload, SECRET, algorithm="HS256")


def test_a_guest_token_carries_its_own_typ(auth_service):
    payload = jwt.decode(_guest(auth_service), SECRET, algorithms=["HS256"])
    assert (payload["type"], payload["typ"]) == ("guest", "guest")


@pytest.mark.asyncio
@pytest.mark.parametrize("expected_typ", ["access", "refresh"])
@pytest.mark.parametrize("issued", ["now", "before typ"])
async def test_a_guest_token_is_refused_where_a_user_token_is_expected(auth_service, owner, expected_typ, issued):
    token = _guest(auth_service) if issued == "now" else _guest_issued_before_typ()
    with pytest.raises(AppException) as exc:
        await auth_service.decode_jwt(token, expected_typ=expected_typ)
    assert exc.value.status_code == 401
    owner.users.get_by_id_for_auth.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_token_without_typ_is_refused(auth_service, owner):
    token = jwt.encode(
        {"sub": "someone", "user_id": str(OWNER), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        SECRET, algorithm="HS256",
    )
    with pytest.raises(AppException) as exc:
        await auth_service.decode_jwt(token)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_access_and_refresh_tokens_still_sign_in(auth_service, owner, monkeypatch):
    monkeypatch.setattr(auth_service, "_is_token_revoked", AsyncMock(return_value=False))
    data = {"sub": "someone", "user_id": str(OWNER)}
    assert await auth_service.decode_jwt(auth_service.create_access_token(data)) is owner.user
    refresh = auth_service.create_refresh_token(data)
    assert await auth_service.decode_jwt(refresh, expected_typ="refresh") is owner.user


def test_only_a_valid_guest_token_counts_as_one(auth_service):
    assert auth_service.is_guest_token(_guest(auth_service))
    assert auth_service.is_guest_token(_guest_issued_before_typ())
    assert not auth_service.is_guest_token(auth_service.create_access_token({"sub": "a", "user_id": str(OWNER)}))
    assert not auth_service.is_guest_token(_guest(auth_service, expires_delta=timedelta(seconds=-1)))
    assert not auth_service.is_guest_token("not-a-token")


@pytest.mark.asyncio
async def test_a_guest_token_is_no_sign_in(auth_service, owner):
    request = SimpleNamespace(state=SimpleNamespace())
    user = await dependencies.get_current_user(request, token=_guest(auth_service), api_key=None, auth_service=auth_service)
    assert user is None
    assert not hasattr(request.state, "api_key")


@pytest.mark.asyncio
async def test_an_api_key_sent_with_a_guest_token_still_signs_in(auth_service):
    key = SimpleNamespace(user=SimpleNamespace(id=OWNER))
    auth_service.authenticate_api_key = AsyncMock(return_value=key)
    request = SimpleNamespace(state=SimpleNamespace())

    user = await dependencies.get_current_user(
        request, token=_guest(auth_service), api_key="widget-key", auth_service=auth_service
    )

    assert user is key.user
    assert request.state.api_key is key


async def _connect(service, required, token, allow_guests=False):
    connect = dependencies.socket_auth(required, allow_guests=allow_guests).dependency
    websocket = SimpleNamespace(url=SimpleNamespace(query=""), headers={})
    with request_cycle_context():
        principal = await connect(websocket=websocket, access_token=token, api_key=None, auth_service=service)
        return principal, dict(context)


@pytest.mark.asyncio
async def test_on_a_websocket_a_guest_keeps_only_its_own_permission(auth_service, owner):
    principal, ctx = await _connect(auth_service, [P.Conversation.UPDATE_IN_PROGRESS], _guest(auth_service))

    assert principal.permissions == [P.Conversation.UPDATE_IN_PROGRESS]
    assert principal.user_id == OWNER
    assert principal.guest["conversation_id"] == str(CONVERSATION)
    assert ctx == {**ctx, **GUEST_CONTEXT}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "required", [[P.Conversation.READ_IN_PROGRESS], [P.Conversation.CREATE_IN_PROGRESS]], ids=["dashboard", "create"]
)
async def test_websockets_that_need_more_refuse_a_guest(auth_service, owner, required):
    with pytest.raises(WebSocketException) as exc:
        await _connect(auth_service, required, _guest(auth_service))
    assert exc.value.code == 4403


@pytest.mark.asyncio
async def test_a_websocket_for_widget_visitors_lets_a_guest_in(auth_service, owner):
    principal, _ = await _connect(
        auth_service, [P.Conversation.CREATE_IN_PROGRESS], _guest(auth_service), allow_guests=True
    )
    assert principal.permissions == [P.Conversation.UPDATE_IN_PROGRESS]


def test_read_aloud_is_a_websocket_for_widget_visitors():
    guard = inspect.signature(voice.ws_tts).parameters["principal"].default.dependency
    assert inspect.getclosurevars(guard).nonlocals["allow_guests"] is True


@pytest.mark.asyncio
async def test_on_the_conversation_websocket_a_guest_gets_no_roles(auth_service, owner):
    connect = conv_deps.socket_auth_conversation([P.Conversation.READ_IN_PROGRESS]).dependency
    websocket = SimpleNamespace(url=SimpleNamespace(query=""), headers={})
    with request_cycle_context():
        principal = await connect(
            websocket=websocket, conversation_id=CONVERSATION, access_token=_guest(auth_service), api_key=None,
            auth_service=auth_service,
        )
        ctx = dict(context)
    assert principal.guest["conversation_id"] == str(CONVERSATION)
    guest_context = {**GUEST_CONTEXT, "user_permissions": [P.Conversation.UPDATE_IN_PROGRESS, P.Conversation.READ_IN_PROGRESS]}
    assert ctx == {**ctx, **guest_context}


@pytest.mark.asyncio
async def test_a_guest_token_from_another_tenant_cannot_connect(auth_service, owner):
    other_tenant_token = auth_service.create_guest_token(
        tenant_id="other", agent_id=str(AGENT), conversation_id=str(CONVERSATION), user_id=str(OWNER)
    )
    with pytest.raises(WebSocketException) as exc:
        await _connect(auth_service, [P.Conversation.CREATE_IN_PROGRESS], other_tenant_token, allow_guests=True)
    assert exc.value.code == 4403

    connect = conv_deps.socket_auth_conversation([P.Conversation.READ_IN_PROGRESS]).dependency
    websocket = SimpleNamespace(url=SimpleNamespace(query=""), headers={})
    with request_cycle_context(), pytest.raises(WebSocketException) as exc:
        await connect(
            websocket=websocket, conversation_id=CONVERSATION, access_token=other_tenant_token, api_key=None,
            auth_service=auth_service,
        )
    assert exc.value.code == 4403


@pytest.mark.asyncio
async def test_a_guest_whose_key_user_is_gone_cannot_connect(auth_service, owner):
    owner.users.get_by_id_for_auth.return_value = None
    with pytest.raises(WebSocketException) as exc:
        await _connect(auth_service, [P.Conversation.UPDATE_IN_PROGRESS], _guest(auth_service))
    assert exc.value.code == 4401


GUEST_CONTEXT = {
    "auth_mode": "guest_token", "user_id": OWNER, "user_roles": [],
    "user_permissions": [P.Conversation.UPDATE_IN_PROGRESS], "group_id": None, "supervised_group_ids": [],
}


def _live_principal():
    guest = {"agent_id": str(AGENT), "conversation_id": str(CONVERSATION)}
    return SocketPrincipal(SimpleNamespace(), OWNER, [P.Conversation.UPDATE_IN_PROGRESS], "master", guest)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent_id, thread_id",
    [(str(uuid4()), str(CONVERSATION)), (str(AGENT), str(uuid4()))],
    ids=["another agent", "another conversation"],
)
async def test_live_voice_refuses_a_guest_outside_its_conversation(agent_id, thread_id):
    websocket = MagicMock(accept=AsyncMock())
    with pytest.raises(WebSocketException) as exc:
        await voice_live.ws_live_voice(websocket, agent_id, thread_id, _live_principal(), agent_service=MagicMock())
    assert exc.value.code == 4403
    websocket.accept.assert_not_awaited()


@pytest.mark.asyncio
async def test_live_voice_lets_a_guest_into_its_own_conversation():
    websocket = MagicMock(accept=AsyncMock(side_effect=RuntimeError("accepted")))
    with pytest.raises(RuntimeError, match="accepted"):
        await voice_live.ws_live_voice(
            websocket, str(AGENT), str(CONVERSATION), _live_principal(), agent_service=MagicMock()
        )


@pytest.mark.asyncio
async def test_the_guest_path_takes_the_cached_agent_the_conversation_routes_load(auth_service):
    from app.schemas.conversation import AgentMinimalForCache

    agent = AgentMinimalForCache(id=AGENT, name="Support")
    request = SimpleNamespace(state=SimpleNamespace())
    with request_cycle_context():
        handled = await conv_deps._handle_guest_token(request, _guest(auth_service), CONVERSATION, auth_service, agent)
        assert handled is True
        assert (context["auth_mode"], context["operator_id"]) == ("guest_token", None)


@pytest.fixture
def checks(monkeypatch):
    calls = SimpleNamespace(conversation=AsyncMock(), sign_in=AsyncMock())
    monkeypatch.setattr(conv_deps, "auth_for_conversation", calls.conversation)
    monkeypatch.setattr(conv_deps, "auth", calls.sign_in)
    return calls


def _send(monkeypatch, token):
    monkeypatch.setattr(conv_deps, "oauth2", AsyncMock(return_value=token))


def _services():
    return {"auth_service": None, "conversation_service": MagicMock(), "agent_config_service": MagicMock()}


@pytest.mark.asyncio
async def test_a_guest_token_is_checked_against_the_conversation_in_the_path(auth_service, checks, monkeypatch):
    _send(monkeypatch, _guest(auth_service))
    services = {**_services(), "auth_service": auth_service}

    await conv_deps.auth_for_conversation_resource(SimpleNamespace(), CONVERSATION, None, None, **services)

    assert checks.conversation.await_args.args[1] == CONVERSATION
    checks.sign_in.assert_not_awaited()


@pytest.mark.asyncio
async def test_other_callers_sign_in_as_before(auth_service, checks, monkeypatch):
    _send(monkeypatch, auth_service.create_access_token({"sub": "a", "user_id": str(OWNER)}))
    services = {**_services(), "auth_service": auth_service}

    await conv_deps.auth_for_conversation_resource(SimpleNamespace(), CONVERSATION, None, None, **services)

    checks.sign_in.assert_awaited_once()
    checks.conversation.assert_not_awaited()


def _messages(message):
    repo = SimpleNamespace(get_message_by_message_id=AsyncMock(return_value=message))
    return SimpleNamespace(transcript_message_repo=repo)


@pytest.mark.asyncio
async def test_feedback_from_a_guest_is_checked_against_the_message_conversation(auth_service, checks, monkeypatch):
    _send(monkeypatch, _guest(auth_service))
    services = {**_services(), "auth_service": auth_service}

    await conv_deps.auth_for_message(
        SimpleNamespace(), uuid4(), None, None, **services,
        transcript_message_service=_messages(SimpleNamespace(conversation_id=CONVERSATION)),
    )

    assert checks.conversation.await_args.args[1] == CONVERSATION


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message", [None, SimpleNamespace(conversation_id=uuid4())], ids=["missing", "another conversation's"]
)
async def test_feedback_from_a_guest_on_a_message_it_cannot_see_answers_404(auth_service, checks, monkeypatch, message):
    _send(monkeypatch, _guest(auth_service))
    services = {**_services(), "auth_service": auth_service}

    with pytest.raises(AppException) as exc:
        await conv_deps.auth_for_message(
            SimpleNamespace(), uuid4(), None, None, **services, transcript_message_service=_messages(message)
        )
    assert exc.value.status_code == 404
    checks.conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_guest_uploads_only_into_a_conversation_it_names(auth_service, checks, monkeypatch):
    _send(monkeypatch, _guest(auth_service))
    services = {**_services(), "auth_service": auth_service}

    await conv_deps.auth_for_chat_file(SimpleNamespace(), str(CONVERSATION), None, None, **services)
    assert checks.conversation.await_args.args[1] == CONVERSATION

    for other_spelling in ("not-a-conversation", str(CONVERSATION).upper(), f"urn:uuid:{CONVERSATION}"):
        with pytest.raises(AppException) as exc:
            await conv_deps.auth_for_chat_file(SimpleNamespace(), other_spelling, None, None, **services)
        assert exc.value.status_code == 403, other_spelling


@pytest.mark.asyncio
async def test_message_audio_lets_a_bound_guest_read_but_not_a_stale_guest_token():
    request = SimpleNamespace(
        state=SimpleNamespace(guest_token={"permissions": [P.Conversation.UPDATE_IN_PROGRESS]}, api_key=None, user=None)
    )
    with request_cycle_context():
        context["auth_mode"] = "guest_token"
        await conversations._any_conversation_read(request)

        context["auth_mode"] = "token"
        with pytest.raises(AppException) as exc:
            await conversations._any_conversation_read(request)
    assert exc.value.status_code == 403


def _guards(router, method, path):
    route = next(r for r in router.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods)
    return [depends.dependency for depends in route.dependencies]


@pytest.mark.parametrize(
    "router, method, path, guard",
    [
        (conversations.router, "PATCH", "/message/add-feedback/{message_id}", "auth_for_message"),
        (conversations.router, "GET", "/{conversation_id}/messages/{message_id}/audio",
         "auth_for_conversation_resource"),
        (agent_knowledge.router, "POST", "/upload-chat-file", "auth_for_chat_file"),
    ],
    ids=["feedback", "message audio", "chat file"],
)
def test_widget_routes_check_a_guest_token_against_its_conversation(router, method, path, guard):
    guards = _guards(router, method, path)
    assert getattr(conv_deps, guard, None) in guards
    assert dependencies.auth not in guards


def _verify_body(token, conversation_id):
    from app.schemas.auth import VerifyTokenRequest

    return VerifyTokenRequest(
        access_token=token, required_permissions=[P.Conversation.UPDATE_IN_PROGRESS], tenant_id="master",
        conversation_id=conversation_id,
    )


@pytest.mark.asyncio
async def test_the_websocket_service_check_holds_a_guest_to_its_conversation(auth_service, monkeypatch):
    from app.api.v1.routes import internal

    monkeypatch.setattr(internal, "verify_internal_secret", lambda _secret: None)
    monkeypatch.setattr(internal, "set_tenant_context", lambda _tenant: None)

    own = await internal.verify_ws_token(_verify_body(_guest(auth_service), str(CONVERSATION)), "s", auth_service)
    assert own.permissions == [P.Conversation.UPDATE_IN_PROGRESS]

    with pytest.raises(AppException) as exc:
        await internal.verify_ws_token(_verify_body(_guest(auth_service), str(uuid4())), "s", auth_service)
    assert exc.value.status_code == 403
