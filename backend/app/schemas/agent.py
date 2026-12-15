from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from fastapi import UploadFile

from app.schemas.operator import OperatorReadMinimal
from app.schemas.agent_security_settings import (
    AgentSecuritySettingsRead,
    AgentSecuritySettingsCreate,
    AgentSecuritySettingsUpdate,
)
from app.schemas.common import PaginatedResponse
from app.core.utils.html_utils import clean_disclaimer_html


class AgentBase(BaseModel):
    name: str = Field(..., max_length=100,
                      description="Agent name. Limited to 100 characters.")
    description: str = Field(..., max_length=200,
                             description="Agent description. Limited to 200 characters.")
    is_active: bool = False
    welcome_message: str = Field(..., max_length=500,
                                 description="Welcome message returned when starting a conversation with an agent.")
    welcome_image: Optional[bytes] = Field(None,
                                           description="Welcome image blob displayed when starting a conversation with an agent.")
    welcome_title: Optional[str] = Field(None, max_length=200,
                                         description="Welcome title displayed when starting a conversation with an agent.")
    input_disclaimer_html: Optional[str] = Field(None,
                                                  description="HTML disclaimer shown below the chat input. Supports text, bold, font-size, and links.")
    greet_on_start: bool = Field(False,
                                 description="When true, the agent greets the visitor as the conversation opens (and triggers a Human In The Loop node wired right after Chat Input).")
    greeting_prompt: Optional[str] = Field(None,
                                           description="Optional extra instructions appended to the default greeting prompt used when greet_on_start is enabled.")
    possible_queries: list[str] = Field(...,
                                        description="Possible queries, suggested when starting a conversation with an agent.")
    thinking_phrases: Optional[list[str]] = Field(
        description="Thinking phrases, suggested when starting a conversation with an agent.", default=[])
    thinking_phrase_delay: Optional[int] = Field(None, ge=0,
                                                 description="Delay in seconds before showing thinking phrases.")
    security_settings: Optional[AgentSecuritySettingsCreate] = Field(
        None,
        description="Security settings for this agent. If null, uses global defaults."
    )
    model_config = ConfigDict(
        extra='forbid', from_attributes=True)  # shared rules
    workflow_id: Optional[UUID] = None
    llm_analyst_id: Optional[UUID] = None

    @field_validator("input_disclaimer_html")
    @classmethod
    def clean_input_disclaimer_html(cls, v: Optional[str]) -> Optional[str]:
        return clean_disclaimer_html(v)


class AgentCreate(AgentBase):
    id: Optional[UUID] = None


class AgentUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=200)
    is_active: Optional[bool] = None
    welcome_message: Optional[str] = None
    welcome_image: Optional[bytes] = None
    welcome_title: Optional[str] = None
    input_disclaimer_html: Optional[str] = None
    greet_on_start: Optional[bool] = None
    greeting_prompt: Optional[str] = None
    possible_queries: Optional[list[str]] = None
    thinking_phrases: Optional[list[str]] = None
    thinking_phrase_delay: Optional[int] = None
    workflow_id: Optional[UUID] = None
    llm_analyst_id: Optional[UUID] = None
    security_settings: Optional[AgentSecuritySettingsUpdate] = None

    model_config = ConfigDict(extra='ignore', from_attributes=True)

    @field_validator("input_disclaimer_html")
    @classmethod
    def clean_input_disclaimer_html(cls, v: Optional[str]) -> Optional[str]:
        return clean_disclaimer_html(v)


class AgentRead(AgentBase):
    id: UUID
    user_id: Optional[UUID] = None
    operator_id: UUID
    operator: Optional[OperatorReadMinimal] = None
    workflow_id: UUID
    workflow: Optional[Dict[str, Any]] = None  # Workflow dict (from workflow.to_dict()) - needed for RegistryItem
    test_input: Optional[dict] = None
    security_settings: Optional[AgentSecuritySettingsRead] = None
    # Exclude the image blob from serialization
    welcome_image: Optional[bytes] = Field(None, exclude=True)
    # Flag to indicate if agent has a welcome image (avoids unnecessary fetch)
    has_welcome_image: bool = False
    is_system: bool = False

    model_config = ConfigDict(extra='ignore')  # shared rules

    @model_validator(mode='before')
    @classmethod
    def convert_workflow_to_dict(cls, data: Any) -> Any:
        """Convert SQLAlchemy WorkflowModel to dict during validation"""
        # Handle SQLAlchemy model with workflow relationship
        if hasattr(data, 'workflow') and data.workflow is not None:
            if hasattr(data.workflow, 'to_dict'):
                # It's a SQLAlchemy WorkflowModel - convert to dict
                workflow_dict = data.workflow.to_dict()
                # Need to convert SQLAlchemy model to dict for Pydantic to process
                if not isinstance(data, dict):
                    # Convert SQLAlchemy model attributes to dict
                    data_dict = {}
                    for key in dir(data):
                        if not key.startswith('_') and key not in ['metadata', 'registry']:
                            try:
                                value = getattr(data, key)
                                # Skip methods and relationships except workflow and security_settings
                                if not callable(value):
                                    data_dict[key] = value
                            except Exception:
                                pass
                    data_dict['workflow'] = workflow_dict
                    # Handle security_settings relationship
                    if hasattr(data, 'security_settings') and data.security_settings is not None:
                        data_dict['security_settings'] = data.security_settings
                    # Set has_welcome_image flag
                    data_dict['has_welcome_image'] = bool(data_dict.get('welcome_image'))
                    return data_dict
                else:
                    data['workflow'] = workflow_dict

        # Set has_welcome_image for dict data
        if isinstance(data, dict):
            data['has_welcome_image'] = bool(data.get('welcome_image'))
        elif hasattr(data, 'welcome_image'):
            # For SQLAlchemy models without workflow
            if not isinstance(data, dict):
                data_dict = {k: getattr(data, k) for k in dir(data)
                           if not k.startswith('_') and not callable(getattr(data, k, None))}
                data_dict['has_welcome_image'] = bool(data.welcome_image)
                return data_dict
        return data

    @field_validator("possible_queries", mode="before")
    @classmethod
    def deserialize_possible_queries(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            return v.split(";") if v else []
        return v

    @field_validator("thinking_phrases", mode="before")
    @classmethod
    def deserialize_thinking_phrases(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return v.split(";") if v else []
        return v

    @field_validator("thinking_phrase_delay", mode="before")
    @classmethod
    def deserialize_thinking_phrase_delay(cls, v: Any) -> Optional[int]:
        if v is None or v == "":
            return None
        if isinstance(v, str):
            try:
                return int(v)
            except ValueError:
                return None
        return v


class AgentImageUpload(BaseModel):
    """Schema for agent image upload"""
    image: UploadFile


class QueryRequest(BaseModel):
    query: str
    metadata: Optional[Dict[str, Any]] = None


class QueryFailedNode(BaseModel):
    node_id: str
    name: str = ""
    type: str = ""


class QueryResponse(BaseModel):
    status: Optional[str] = None
    response: Any = None
    agent_id: str
    thread_id: Optional[str] = None
    rag_used: bool = False
    # Past its size budget the engine's sanitizer swaps a value for a marker string
    token_usage: Dict[str, Any] | str = Field(default_factory=dict)
    cost_usd: float | str | None = None
    has_failures: bool = False
    failed_nodes: List[QueryFailedNode] = Field(default_factory=list)


class AgentListItem(BaseModel):
    """Minimal agent data for list view - optimized for performance"""
    id: UUID
    name: str
    workflow_id: Optional[UUID] = None
    possible_queries: List[str] = Field(default_factory=list, description="FAQ queries")
    is_active: bool = False
    is_system: bool = False
    # The signed-in user created it: the list offers "Save as template" on these and on system agents.
    is_mine: bool = False

    model_config = ConfigDict(from_attributes=True)

    @field_validator("possible_queries", mode="before")
    @classmethod
    def deserialize_possible_queries(cls, v: Any) -> List[str]:
        if isinstance(v, str):
            return v.split(";") if v else []
        return v if v else []

    @field_validator("is_active", mode="before")
    @classmethod
    def deserialize_is_active(cls, v: Any) -> bool:
        if isinstance(v, int):
            return bool(v)
        return v


# Re-export PaginatedResponse for backward compatibility
__all__ = ["PaginatedResponse"]
