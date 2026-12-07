import hashlib
import re
import secrets
import string
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional
from uuid import UUID

from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from passlib.context import CryptContext
from starlette_context import context

API_KEY_HEADER_NAME = "X-API-Key"

api_key_header = APIKeyHeader(name=API_KEY_HEADER_NAME, auto_error=False)

oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/token",
                                     auto_error=False)

socket_user_id: ContextVar[Optional[UUID]] = ContextVar("socket_user_id", default=None)
# The user a background job works for (see run_as_user). Kept apart from
# socket_user_id so it never stands in for a real request or socket user.
background_user_id: ContextVar[Optional[UUID]] = ContextVar("background_user_id", default=None)


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def has_permission(available, *required:  str) -> bool:
    if "*" in available:
        return True

    if not all([permission in available or "*" in available for permission in required]):
        return False
    return True


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def generate_api_key(length: int = 40) -> str:
    return secrets.token_urlsafe(length)

def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()

def get_acting_user_id() -> Optional[UUID]:
    """The user making this request or socket call; None in background jobs."""
    return socket_user_id.get() or (context.get("user_id") if context.exists() else None)

def get_current_user_id() -> Optional[UUID]:
    """The user rows are credited to: the acting user, or else the user a
    background job runs for (run_as_user)."""
    return get_acting_user_id() or background_user_id.get()

@contextmanager
def run_as_user(user_id: Optional[UUID]):
    """Credit rows written inside the block to `user_id` when nobody is acting.

    Background jobs have no request user, so rows they create or change would
    get no created_by / updated_by. Wrap the job's work in this with the user
    it runs for (for example the owner of what it works on). The previous
    value comes back when the block ends, also on error.

    It never replaces a real user: inside a request or socket call,
    get_current_user_id() still returns that user. Audit log rows record only
    the acting user (get_acting_user_id), so a job's changes stay marked as
    not made by a person.
    """
    token = background_user_id.set(user_id)
    try:
        yield
    finally:
        background_user_id.reset(token)


def get_current_operator_id() -> UUID:
    return context.get("operator_id") if context.exists() else None

def get_current_auth_mode() -> Optional[str]:
    """The auth mode the auth chain selected for this request:
    'token' (a logged-in staff JWT), 'api_key', or 'guest_token' (an embedded
    widget visitor). None when no auth context is set."""
    return context.get("auth_mode") if context.exists() else None

def current_user_is_supervisor() -> bool:
     roles = context.get("user_roles") if context.exists() else None
     if roles:
         return "supervisor" in [role.name for role in roles]
     return False


def authorized_supervised_group_ids(user) -> list[UUID]:
    """Supervised-group assignments only count while the user still holds the supervisor role."""
    if user is None:
        return []
    role_names = {role.name for role in (getattr(user, "roles", None) or [])}
    if "supervisor" not in role_names:
        return []
    return list(getattr(user, "supervised_group_ids", None) or [])


def current_user_is_admin() -> bool:
    roles = context.get("user_roles") if context.exists() else None
    if roles:
        return "admin" in [role.name for role in roles]
    return False

def is_current_user_internal():
    roles = context.get("user_roles") if context.exists() else None
    if roles:
        internal_roles = ["admin", "operator", "supervisor"]
        return any(role.name in internal_roles for role in roles)
    return False


def generate_password(length: int = 14) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


async def generate_unique_username(user_repository, first: str, last: str) -> str:
    # slugify → "brendon_shuke"
    base = unicodedata.normalize("NFKD", f"{first}_{last}") \
           .encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9_]+", "_", base).strip("_")
    candidate = base
    suffix = 1
    while await user_repository.get_by_username(candidate):
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def is_current_user_supervisor_or_admin():
    current_user_roles = context.get("user_roles") if context.exists() else None
    if current_user_roles:
        return any(role.name in ["supervisor", "admin"] for role in current_user_roles)
    return False
