from dataclasses import dataclass, field
from pydantic import BaseModel
from typing import Optional


@dataclass(slots=True)
class AuthenticatedUser:
    user_id: str
    permissions: list[str]
    tenant_id: str
    token_exp: int | None = None  # Unix timestamp


class VerifyTokenRequest(BaseModel):
    access_token: Optional[str] = None
    api_key: Optional[str] = None
    required_permissions: list[str] = []
    tenant_id: str = "master"
    conversation_id: Optional[str] = None  # the backend holds a guest token to it


class VerifyTokenResponse(BaseModel):
    user_id: str
    permissions: list[str]
    tenant_id: str
    token_exp: Optional[int] = None

