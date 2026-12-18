from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.conversation import ConversationRead
from app.schemas.operator_statistics import OperatorStatisticsCreate, OperatorStatisticsRead
from app.schemas.user_minimal import UserCreateMinimal, UserReadMinimal


class OperatorBase(BaseModel):
    """Shared attributes for Operators"""
    first_name: str = Field(..., alias="firstName", description="First name of the agent")
    last_name: str = Field(..., alias="lastName", description="Last name of the agent")
    avatar: Optional[bytes] = None
    user: UserCreateMinimal


class OperatorCreate(OperatorBase):
    """Used when creating a new Operator with statistics.

    The 2-character minimum is checked only here, on input. Reads take stored
    names as they are: an agent's operator is named after the agent, and an
    agent name can be a single character.
    """
    first_name: str = Field(..., min_length=2, alias="firstName", description="First name of the agent")
    last_name: str = Field(..., min_length=2, alias="lastName", description="Last name of the agent")
    operator_statistics: OperatorStatisticsCreate  # Embedded in request

class OperatorRead(OperatorBase):
    """Used for returning Operator data with statistics"""
    id: UUID = Field(default_factory=uuid4)
    created_at: datetime
    updated_at: datetime
    operator_statistics: Optional[OperatorStatisticsRead] = None  # Only one statistics entry
    latest_conversation_analysis: Optional[ConversationRead] = None
    is_active: Optional[int] = 1

    model_config = ConfigDict(
            from_attributes = True,
            populate_by_name=True
            )

class OperatorReadMinimal(BaseModel):
    user: UserReadMinimal

    model_config = ConfigDict(
            from_attributes = True,
            populate_by_name=True
            )

class OperatorReadAfterCreate(OperatorRead):
    user: UserReadMinimal


class OperatorListItem(BaseModel):
    """Row of the paginated operator list"""
    id: UUID
    first_name: str = Field(..., alias="firstName")
    last_name: str = Field(..., alias="lastName")
    avatar: Optional[bytes] = None
    created_at: datetime
    operator_statistics: Optional[OperatorStatisticsRead] = None

    model_config = ConfigDict(
            from_attributes=True,
            populate_by_name=True
            )
