import logging
from typing import Awaitable, Callable, Optional
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import Depends, Header, Query, Request, WebSocket, WebSocketException, status
from fastapi_injector import Injected
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError
from starlette_context import context

from app.auth.utils import (
    api_key_header,
    authorized_supervised_group_ids,
    current_user_is_admin,
    has_permission,
    oauth2,
)
from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.tenant_scope import set_tenant_context
from app.schemas.socket_principal import SocketPrincipal
from app.schemas.user import UserReadAuth
from app.services.auth import AuthService

logger = logging.getLogger(__name__)


async def get_current_user(
    request: Request,
    token: Optional[str] = Depends(oauth2),
    api_key: Optional[str] = Depends(api_key_header),
    auth_service: AuthService = Injected(AuthService),
):
    # A guest token is no sign-in: conversation routes check it themselves (GEN-182)
    if token is not None and auth_service.is_guest_token(token):
        token = None
    if token is None:
        if api_key is None:
            return None
        api_key_object = await auth_service.authenticate_api_key(api_key)
        if api_key_object is None:
            return None
        request.state.api_key = api_key_object
        return api_key_object.user

    user = await auth_service.decode_jwt(token)
    return user


# Checks for api key header or user JWT token
def _set_user_context(user, roles, granted_permissions=None) -> None:
    """Populate starlette context with user identity and group info.

    Centralised so HTTP auth (auth()) and WebSocket auth (socket_auth) stay in sync.
    ``roles`` is passed separately because API-key auth takes roles from the key
    object, not directly from the user.
    """
    context["user_id"] = user.id if user else None
    context["user_roles"] = roles
    context["user_permissions"] = (
        granted_permissions
        if granted_permissions is not None
        else getattr(user, "permissions", []) if user else []
    )
    context["operator_id"] = user.operator.id if user and user.operator else None
    context["group_id"] = user.group_id if user and hasattr(user, "group_id") else None
    context["supervised_group_ids"] = authorized_supervised_group_ids(user)


def _set_guest_context(user_id, permissions) -> None:
    """A widget guest: the key user's id with the guest's own permissions, and none of its roles or groups."""
    context["auth_mode"] = "guest_token"
    context["user_id"] = user_id
    context["user_roles"] = []
    context["user_permissions"] = permissions
    context["operator_id"] = None
    context["group_id"] = None
    context["supervised_group_ids"] = []


async def auth(
    request: Request,
    api_key: Optional[str] = Depends(api_key_header),
    user: Optional[UserReadAuth] = Depends(get_current_user),
):
    """
    Authenticates the API key or the JWT Token. If there is a valid authentication then continues.
    """
    if getattr(request.state, "api_key", None):
        # Authenticate API Key if provided
        context["auth_mode"] = "api_key"
        _set_user_context(
            user,
            request.state.api_key.roles,
            request.state.api_key.permissions,
        )
    elif user:
        request.state.user = user  # Attach user to the state
        context["auth_mode"] = "token"
        _set_user_context(user, user.roles)
    else:
        raise AppException(status_code=401, error_key=ErrorKey.NOT_AUTHENTICATED)


def permissions(*permissions: str) -> Callable[[Request], Awaitable[None]]:
    async def wrapper(request: Request):
        # Check for guest token first
        if hasattr(request.state, "guest_token") and request.state.guest_token:
            guest_permissions = request.state.guest_token.get("permissions", [])
            if not has_permission(guest_permissions, *permissions):
                raise AppException(ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, status_code=403)
            return

        if hasattr(request.state, "api_key") and request.state.api_key:
            if not has_permission(request.state.api_key.permissions, *permissions):
                raise AppException(ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, status_code=403)

        elif hasattr(request.state, "user") and request.state.user:
            user = request.state.user
            user_has_permission = has_permission(user.permissions, *permissions)
            if not user_has_permission:
                raise AppException(ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, status_code=403)
        else:
            raise AppException(status_code=403, error_key=ErrorKey.NOT_AUTHORIZED)

    return wrapper


async def require_admin_user():
    """Caller must use after Depends(auth) so starlette_context has user_roles."""
    if not current_user_is_admin():
        raise AppException(
            error_key=ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE,
            status_code=403,
        )


async def require_user_session(request: Request):
    """Caller must use after Depends(auth); refuses API keys, which can sit in public pages."""
    if getattr(request.state, "api_key", None) or not getattr(request.state, "user", None):
        raise AppException(
            error_key=ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE,
            status_code=403,
        )


def socket_auth(required_permissions: list[str], allow_guests: bool = False):
    """
    Returns a *dependency function* that:
      • authenticates via JWT or API key
      • verifies `required_permission`
      • closes the socket on auth failures
      • returns a SocketPrincipal on success
    """

    async def _auth_dependency(
        websocket: WebSocket,
        access_token: str | None = Query(default=None),
        api_key: str | None = Query(default=None),
        auth_service=Injected(AuthService),
    ) -> SocketPrincipal:
        try:
            # Extract tenant information from WebSocket (priority: query param > header > subdomain)
            resolved_tenant_id = None
            tenant_slug = None

            # lowercase the tenant header name to make the check case-insensitive
            tenant_header_name = settings.TENANT_HEADER_NAME.lower()

            if settings.MULTI_TENANT_ENABLED:
                # Method 1: Extract from query parameter (highest priority)
                # Check both the header name as query param and also try direct query string parsing
                query_params = {}
                if websocket.url.query:
                    query_params = parse_qs(websocket.url.query)
                    # parse_qs returns lists, so get first item if exists
                    tenant_query_param = (
                        query_params.get(tenant_header_name, [None])[0]
                        or query_params.get("tenant_id", [None])[0]
                        or query_params.get("tenant", [None])[0]
                    )
                    if tenant_query_param:
                        tenant_slug = tenant_query_param
                        resolved_tenant_id = tenant_slug
                        logger.debug(f"WebSocket tenant resolved from query parameter: {tenant_slug}")

                # Method 2: Extract from header (only if not found in query)
                if not resolved_tenant_id and tenant_header_name in websocket.headers:
                    tenant_slug = websocket.headers[tenant_header_name]
                    resolved_tenant_id = tenant_slug
                    logger.debug(f"WebSocket tenant resolved from header: {tenant_slug}")

                # Method 3: Extract from subdomain (if enabled, only if not found above)
                if not resolved_tenant_id and settings.TENANT_SUBDOMAIN_ENABLED:
                    host = websocket.headers.get("host", "")
                    if "." in host:
                        subdomain = host.split(".")[0]
                        if subdomain and subdomain != "www":
                            tenant_slug = subdomain
                            resolved_tenant_id = tenant_slug
                            logger.debug(f"WebSocket tenant resolved from subdomain: {tenant_slug}")

            resolved_tenant_id = resolved_tenant_id or "master"
            # Set tenant context for dependency injection during WebSocket session
            set_tenant_context(resolved_tenant_id)
            logger.debug(f"WebSocket tenant context set: {resolved_tenant_id}")

            guest = None
            if access_token:
                try:
                    guest = await auth_service.decode_guest_token(access_token)
                except AppException:
                    guest = None  # not a valid guest token: checked as a user token below
            if guest is not None:
                # A guest keeps only its own permissions, in its own tenant (GEN-182)
                if guest.get("tenant_id") != resolved_tenant_id:
                    raise WebSocketException(code=4403, reason="Token is not valid for this tenant")
                user = await _guest_token_user(guest)
                principal, user_id, perms = user, user.id, list(guest.get("permissions", []))
                _set_guest_context(user.id, perms)
            elif access_token:
                user = await auth_service.decode_jwt(access_token)
                principal, user_id, perms = user, user.id, user.permissions
                _set_user_context(user, user.roles)
            elif api_key:
                key_obj = await auth_service.authenticate_api_key(api_key)
                principal, user_id, perms = (
                    key_obj,
                    key_obj.user.id,
                    key_obj.permissions,
                )
                _set_user_context(key_obj.user, key_obj.roles, key_obj.permissions)
            else:
                raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Missing credentials")

            # A route widget visitors use lets any valid guest in, as the widget key would (GEN-182)
            guest_let_in = guest is not None and allow_guests
            if not guest_let_in and "*" not in perms and not set(required_permissions).issubset(set(perms)):
                raise WebSocketException(code=4403, reason="Invalid permissions")

            return SocketPrincipal(principal, user_id, perms, resolved_tenant_id, guest)

        except ExpiredSignatureError:
            raise WebSocketException(code=4401, reason="Token expired")
        except InvalidTokenError:
            raise WebSocketException(code=4401, reason="Invalid token")

    return Depends(_auth_dependency)


async def _guest_token_user(guest: dict) -> UserReadAuth:
    """The active user of the API key a guest token was issued through."""
    from app.dependencies.injector import injector
    from app.services.users import UserService

    guest_user_id = guest.get("user_id")
    user = await injector.get(UserService).get_by_id_for_auth(UUID(str(guest_user_id))) if guest_user_id else None
    if user is None or not user.is_active:
        raise WebSocketException(code=4401, reason="Invalid guest token")
    return user


async def _handle_guest_token(
    request: Request,
    token_str: str,
    conversation_id: UUID,
    auth_service: AuthService,
    agent,
) -> bool:
    """
    Handle guest token authentication.
    Returns True if guest token was successfully processed, False otherwise.
    """
    try:
        guest_token_data = await auth_service.decode_guest_token(token_str)

        # Validate token is for this conversation
        if guest_token_data["conversation_id"] != str(conversation_id):
            raise AppException(
                status_code=403,
                error_key=ErrorKey.NOT_AUTHORIZED,
                error_detail="Token is not valid for this conversation",
            )

        # Extract and convert user_id
        guest_user_id = guest_token_data.get("user_id")
        user_id_uuid = UUID(guest_user_id) if guest_user_id and isinstance(guest_user_id, str) else guest_user_id

        # Set context for guest token
        request.state.guest_token = guest_token_data
        request.state.user = None
        context["auth_mode"] = "guest_token"
        context["user_id"] = user_id_uuid
        context["user_roles"] = []
        context["user_permissions"] = guest_token_data.get("permissions", [])
        context["operator_id"] = agent.operator.id if agent.operator else None

        return True
    except AppException as e:
        # Re-raise guest token validation errors
        if "guest token" in str(e.error_detail).lower() or "conversation" in str(e.error_detail).lower():
            raise
        # Not a guest token, return False to continue with regular auth
        return False


async def _handle_authenticated_agent(
    request: Request,
    conversation_id: UUID,
    agent,
    api_key: Optional[str],
    user: Optional[UserReadAuth],
    auth_service: AuthService,
):
    """Handle authentication when agent.security_settings.token_based_auth is true (JWT only)."""
    # Reject API keys for token_based_auth agents
    if getattr(request.state, "api_key", None):
        raise AppException(
            status_code=403,
            error_key=ErrorKey.NOT_AUTHORIZED,
            error_detail="This agent requires JWT token authentication. API keys are not allowed.",
        )

    # Try guest token first
    try:
        token_str = await oauth2(request)
        if token_str and await _handle_guest_token(request, token_str, conversation_id, auth_service, agent):
            return
    except (AppException, Exception):
        # If oauth2 fails or guest token handling fails, continue to regular JWT
        pass

    # Regular JWT token authentication
    if not user:
        raise AppException(
            status_code=401,
            error_key=ErrorKey.NOT_AUTHENTICATED,
            error_detail="JWT token required for token_based_auth agents",
        )

    request.state.user = user
    context["auth_mode"] = "token"
    context["user_id"] = user.id
    context["user_roles"] = user.roles
    context["user_permissions"] = user.permissions
    context["operator_id"] = user.operator.id if user.operator else None


async def auth_for_conversation_update(
    request: Request,
    conversation_id: UUID,
    api_key: Optional[str] = Depends(api_key_header),
    user: Optional[UserReadAuth] = Depends(get_current_user),
    auth_service: AuthService = Injected(AuthService),
):
    """
    Custom authentication for conversation update endpoint.
    If agent.security_settings.token_based_auth is true, only accepts JWT tokens (rejects API keys).
    If agent.security_settings.token_based_auth is false, accepts both API keys and JWT tokens.

    Optimized to fetch conversation with agent in a single database query.
    """
    # check if agent exists set in the state
    agent = request.state.agent if hasattr(request.state, "agent") else None

    if not agent:
        # fallback to standard auth
        await auth(request, api_key, user)
        return

    # check if agent.security_settings.token_based_auth is true
    # Check if security_settings exists and token_based_auth is enabled
    token_based_auth = (
        agent.security_settings.token_based_auth
        if agent.security_settings and agent.security_settings.token_based_auth
        else False
    )
    if token_based_auth:
        await _handle_authenticated_agent(request, conversation_id, agent, api_key, user, auth_service)
    else:
        # Standard auth accepts both API key and JWT
        await auth(request, api_key, user)


def verify_internal_secret(x_internal_secret: str = Header(...)):
    """Validate the shared secret header for internal service-to-service calls."""
    if not settings.WS_INTERNAL_SECRET:
        raise AppException(
            status_code=503, error_key=ErrorKey.INTERNAL_SERVER_ERROR, error_detail="WS_INTERNAL_SECRET not configured"
        )
    if x_internal_secret != settings.WS_INTERNAL_SECRET:
        raise AppException(
            status_code=403, error_key=ErrorKey.NOT_AUTHORIZED_ACCESS_RESOURCE, error_detail="Invalid internal secret"
        )
