"""Integration tests: the conversation list and count filtered by the replies' logged facts"""

from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from starlette_context import context, request_cycle_context

from app.core.config.settings import settings
from app.db.models.agent import AgentModel
from app.db.models.agent_response_log import AgentResponseLogModel
from app.db.models.conversation import ConversationModel
from app.db.models.message_model import TranscriptMessageModel
from app.db.models.operator import OperatorModel
from app.repositories.conversations_read import ConversationReadRepository
from app.schemas.filter import ConversationFilter, ToolOptionsFilter


@pytest_asyncio.fixture
async def db(app_def):
    engine = create_async_engine(settings.DATABASE_URL)
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        try:
            yield session
        finally:
            await session.rollback()
    await engine.dispose()


@pytest_asyncio.fixture
async def operator_id(db):
    found = (await db.execute(select(OperatorModel.id).limit(1))).scalar()
    if found is None:
        pytest.skip("need an operator to own the seeded conversations")
    return found


@contextmanager
def _admin_context():
    with request_cycle_context():
        context["user_id"] = uuid4()
        context["group_id"] = None
        context["supervised_group_ids"] = []
        context["user_roles"] = [SimpleNamespace(name="admin")]
        yield


async def _conversation(
    db, operator_id: UUID, customer_id: UUID, *replies: dict, conversation_date: datetime | None = None
) -> UUID:
    conversation_id = uuid4()
    db.add(
        ConversationModel(
            id=conversation_id,
            operator_id=operator_id,
            customer_id=customer_id,
            conversation_type="chat",
            conversation_date=conversation_date,
        )
    )
    await db.flush()
    for index, reply in enumerate(replies):
        message_id = uuid4()
        db.add(
            TranscriptMessageModel(
                id=message_id,
                conversation_id=conversation_id,
                start_time=float(index),
                end_time=float(index + 1),
                speaker="agent",
                text=f"reply {index}",
                type="text",
                sequence_number=index + 1,
                is_deleted=0,
            )
        )
        await db.flush()
        db.add(
            AgentResponseLogModel(
                id=uuid4(),
                transcript_message_id=message_id,
                conversation_id=conversation_id,
                raw_response="{}",
                is_deleted=reply.pop("is_deleted", 0),
                **reply,
            )
        )
    await db.flush()
    return conversation_id


async def _matches(db, customer_id: UUID, **reply_filter) -> tuple[set[UUID], int]:
    conversation_filter = ConversationFilter(
        conversation_status=None,
        conversation_topics=None,
        conversation_subtopics=None,
        customer_id=customer_id,
        **reply_filter,
    )
    repo = ConversationReadRepository(db)
    with _admin_context():
        rows = await repo.fetch_conversations_with_relations(conversation_filter, include_messages=False)
        count = await repo.count_conversations(conversation_filter)
    return {row.id for row in rows}, count


@pytest.mark.asyncio
async def test_failed_step_matches_failed_status_or_failed_steps(db, operator_id):
    customer = uuid4()
    failed_status = await _conversation(db, operator_id, customer, {"status": "failed", "failed_steps": []})
    failed_step = await _conversation(db, operator_id, customer, {"status": "success", "failed_steps": ["Look up order"]})
    await _conversation(db, operator_id, customer, {"status": "success", "failed_steps": []})
    await _conversation(db, operator_id, customer, {"status": None, "failed_steps": None})
    await _conversation(db, operator_id, customer, {"status": "failed", "failed_steps": [], "is_deleted": 1})

    assert await _matches(db, customer, failed_step=True) == ({failed_status, failed_step}, 2)


@pytest.mark.asyncio
async def test_slow_over_is_strictly_longer_than_the_seconds(db, operator_id):
    customer = uuid4()
    slow = await _conversation(db, operator_id, customer, {"response_time_ms": 10001})
    await _conversation(db, operator_id, customer, {"response_time_ms": 10000})
    await _conversation(db, operator_id, customer, {"response_time_ms": None})
    await _conversation(db, operator_id, customer, {"response_time_ms": 12000, "is_deleted": 1})

    assert await _matches(db, customer, slow_over=10) == ({slow}, 1)


@pytest.mark.asyncio
async def test_cost_over_sums_the_live_replies(db, operator_id):
    customer = uuid4()
    over = await _conversation(db, operator_id, customer, {"cost_usd": 0.03}, {"cost_usd": 0.03})
    equal = await _conversation(db, operator_id, customer, {"cost_usd": 0.05})
    with_deleted = await _conversation(
        db, operator_id, customer, {"cost_usd": 0.03}, {"cost_usd": 0.03, "is_deleted": 1}
    )
    await _conversation(db, operator_id, customer, {"cost_usd": None}, {"cost_usd": None})

    assert await _matches(db, customer, cost_over=0.05) == ({over}, 1)
    assert await _matches(db, customer, cost_over=0) == ({over, equal, with_deleted}, 3)


@pytest.mark.asyncio
async def test_tool_failed_matches_the_same_call(db, operator_id):
    customer = uuid4()
    lookup_failed = await _conversation(
        db, operator_id, customer, {"tool_calls": [{"name": "look_up_order", "status": "failed"}]}
    )
    other_failed = await _conversation(
        db,
        operator_id,
        customer,
        {"tool_calls": [{"name": "look_up_order", "status": "success"}, {"name": "refund_order", "status": "failed"}]},
    )
    refund_only = await _conversation(
        db, operator_id, customer, {"tool_calls": [{"name": "refund_order", "status": "success"}]}
    )
    no_tools = await _conversation(db, operator_id, customer, {"tool_calls": None})

    assert await _matches(db, customer, tool="look_up_order") == ({lookup_failed, other_failed}, 2)
    assert await _matches(db, customer, tool="look_up_order", tool_failed=True) == ({lookup_failed}, 1)
    assert await _matches(db, customer, tool_failed=True) == ({lookup_failed, other_failed, refund_only, no_tools}, 4)


@pytest.mark.asyncio
async def test_two_reply_filters_can_match_different_replies(db, operator_id):
    customer = uuid4()
    both = await _conversation(
        db,
        operator_id,
        customer,
        {"status": "failed", "failed_steps": [], "response_time_ms": 2000},
        {"status": "success", "failed_steps": [], "response_time_ms": 15000},
    )
    await _conversation(db, operator_id, customer, {"status": "failed", "failed_steps": [], "response_time_ms": 2000})

    assert await _matches(db, customer, failed_step=True, slow_over=10) == ({both}, 1)


@pytest.mark.asyncio
async def test_tool_names_follow_agent_and_dates(db):
    agent = (
        await db.execute(select(AgentModel.id, AgentModel.operator_id).where(AgentModel.is_deleted == 0).limit(1))
    ).first()
    if agent is None:
        pytest.skip("need an agent whose operator owns the seeded conversations")
    customer = uuid4()
    in_march = datetime(2001, 3, 10, tzinfo=timezone.utc)
    await _conversation(
        db,
        agent.operator_id,
        customer,
        {"tool_calls": [{"name": "refund_order", "status": "success"}, {"name": "look_up_order", "status": "failed"}]},
        conversation_date=in_march,
    )
    await _conversation(
        db,
        agent.operator_id,
        customer,
        {"tool_calls": [{"name": "look_up_order", "status": "success"}]},
        {"tool_calls": None},
        {"tool_calls": [{"name": "deleted_tool", "status": "success"}], "is_deleted": 1},
        conversation_date=in_march,
    )
    await _conversation(
        db,
        agent.operator_id,
        customer,
        {"tool_calls": [{"name": "other_tool", "status": "success"}]},
        conversation_date=datetime(2001, 5, 1, tzinfo=timezone.utc),
    )
    window = {"from_date": date(2001, 3, 1), "to_date": datetime(2001, 3, 31, 23, 59, 59)}
    repo = ConversationReadRepository(db)

    with _admin_context():
        assert await repo.get_tool_names(ToolOptionsFilter(agent_id=agent.id, **window)) == [
            "look_up_order",
            "refund_order",
        ]
        assert await repo.get_tool_names(ToolOptionsFilter(agent_id=uuid4(), **window)) == []


REPLY_PARAMS = {"failed_step": "true", "slow_over": 10, "cost_over": 0.05, "tool": "look_up_order", "tool_failed": "true"}


def test_list_accepts_reply_filters(authorized_client):
    response = authorized_client.get("/api/conversations", params=REPLY_PARAMS)

    assert response.status_code == 200, response.text
    assert isinstance(response.json()["items"], list)


def test_count_accepts_reply_filters(authorized_client):
    response = authorized_client.get("/api/conversations/filter/count", params=REPLY_PARAMS)

    assert response.status_code == 200, response.text
    assert isinstance(response.json(), int)


def test_slow_over_zero_is_rejected(authorized_client):
    response = authorized_client.get("/api/conversations", params={"slow_over": 0})

    assert response.status_code == 422, response.text


def test_tool_options_route_lists_tools(authorized_client):
    response = authorized_client.get("/api/conversations/tool-options", params={"from_date": "2001-03-01"})

    assert response.status_code == 200, response.text
    assert isinstance(response.json()["tools"], list)
