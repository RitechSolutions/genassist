from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

CATEGORY_MAX_LENGTH = 60
TAG_LIMIT = 5
TAG_MAX_LENGTH = 24


def caseless(text: str) -> str:
    """Lowered letter by letter like the database's lower(), which lowers "İ" to "i"."""
    return "".join("i" if letter == "İ" else letter.lower() for letter in text)


def tidy_text(value: Any) -> Any:
    """Spaces trimmed and collapsed, blank means none. Anything but text is left to the type check."""
    if isinstance(value, str):
        return " ".join(value.split()) or None
    return value


def _storable(text: str) -> bool:
    """False for half an emoji or another lone surrogate, which the database refuses."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def tidy_tags(tags: List[str]) -> List[str]:
    """Tags with their spaces tidied, blanks and repeats in another case dropped, within the limits."""
    kept: List[str] = []
    seen = set()
    for raw in tags:
        tag = " ".join(raw.split())
        if not tag:
            continue
        # Title and category get this check from their length limit; tags are checked here.
        if not _storable(tag):
            raise ValueError("A tag must be valid Unicode text.")
        if caseless(tag) in seen:
            continue
        if len(tag) > TAG_MAX_LENGTH:
            raise ValueError(f"A tag is at most {TAG_MAX_LENGTH} characters.")
        seen.add(caseless(tag))
        kept.append(tag)
    if len(kept) > TAG_LIMIT:
        raise ValueError(f"A template has at most {TAG_LIMIT} tags.")
    return kept


class TemplateListItem(BaseModel):
    """Minimal template data for the gallery grid."""

    id: UUID
    title: str
    description: Optional[str] = None
    category: Optional[str] = None
    icon: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    node_types: List[str] = Field(default_factory=list)
    node_count: int = 0
    install_count: int = 0
    is_official: bool = False
    # True for approved, cross-tenant (community) templates served from the master DB.
    is_global: bool = False
    # For the owner's own templates that have been published: pending/approved/rejected.
    publish_status: Optional[str] = None
    # The reviewer's reason, only on the owner's own rejected template.
    rejection_reason: Optional[str] = None
    # Slug of the tenant a published/community template came from.
    source_tenant: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class TemplateRead(TemplateListItem):
    """Full template incl. the sanitized graph and default agent config."""

    graph: Dict[str, Any]
    agent_config: Optional[Dict[str, Any]] = None
    created_at: Optional[datetime] = None
    # Shown on the author's list card only, never in a full template response.
    rejection_reason: Optional[str] = Field(default=None, exclude=True)

    model_config = ConfigDict(from_attributes=True)


class TemplateCreateFromAgent(BaseModel):
    """Save one of the user's own agents as a private template."""

    agent_id: UUID
    title: str = Field(..., max_length=120)
    description: Optional[str] = Field(None, max_length=500)
    category: Annotated[Optional[str], BeforeValidator(tidy_text)] = Field(None, max_length=CATEGORY_MAX_LENGTH)
    icon: Annotated[Optional[str], BeforeValidator(tidy_text)] = Field(None, max_length=60)
    tags: Annotated[List[str], AfterValidator(tidy_tags)] = Field(default_factory=list)


class TemplateInstallRequest(BaseModel):
    """Optional overrides when installing a template into the tenant."""

    name: Optional[str] = Field(None, max_length=100)


class TemplateInstallResponse(BaseModel):
    agent_id: UUID
    workflow_id: UUID


class TemplateRejectRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)
