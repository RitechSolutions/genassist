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
from app.core.utils.enums.sort_direction_enum import SortDirection
from app.core.utils.enums.sort_field_enum import SortField
from app.db.models.agent import AgentModel
from app.db.models.agent_response_log import AgentResponseLogModel
from app.db.models.conversation import ConversationModel
from app.db.models.message_model import TranscriptMessageModel
from app.db.models.operator import OperatorModel
from app.db.utils.sql_alchemy_utils import null_unloaded_attributes
from app.repositories.conversations_read import ConversationReadRepository
from app.schemas.conversation import ConversationRead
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
    await _conversation(db, operator_id, customer, {"tool_calls": [{"name": "refund_order", "status": "success"}]})
    await _conversation(db, operator_id, customer, {"tool_calls": None})

    assert await _matches(db, customer, tool="look_up_order") == ({lookup_failed, other_failed}, 2)
    assert await _matches(db, customer, tool="look_up_order", tool_failed=True) == ({lookup_failed}, 1)
    assert await _matches(db, customer, tool_failed=True) == ({lookup_failed, other_failed}, 2)


@pytest.mark.asyncio
async def test_two_reply_filters_can_match_different_replies(db, operator_id):
    customer = uuid4()
    both = await _conversation(
        db,
        operator_id,
        customer,
        {"status": "failed", "failed_steps": []},
        {"status": "success", "failed_steps": [], "tool_calls": [{"name": "look_up_order", "status": "success"}]},
    )
    await _conversation(db, operator_id, customer, {"status": "failed", "failed_steps": []})

    assert await _matches(db, customer, failed_step=True, tool="look_up_order") == ({both}, 1)


async def _sorted(db, customer_id: UUID, order_by: SortField, direction: SortDirection) -> list:
    conversation_filter = ConversationFilter(
        conversation_status=None,
        conversation_topics=None,
        conversation_subtopics=None,
        customer_id=customer_id,
        order_by=order_by,
        sort_direction=direction,
    )
    with _admin_context():
        return await ConversationReadRepository(db).fetch_conversations_with_relations(
            conversation_filter, include_messages=False
        )


async def _sorted_ids(db, customer_id: UUID, order_by: SortField, direction: SortDirection) -> list[UUID]:
    return [row.id for row in await _sorted(db, customer_id, order_by, direction)]


@pytest.mark.asyncio
async def test_slowest_reply_sort_puts_conversations_without_a_wait_last(db, operator_id):
    customer = uuid4()
    slow = await _conversation(db, operator_id, customer, {"response_time_ms": 2000}, {"response_time_ms": 15000})
    fast = await _conversation(db, operator_id, customer, {"response_time_ms": 3000})
    no_wait = await _conversation(db, operator_id, customer, {"response_time_ms": None})
    deleted_only = await _conversation(db, operator_id, customer, {"response_time_ms": 99999, "is_deleted": 1})

    descending = await _sorted_ids(db, customer, SortField.SLOWEST_REPLY, SortDirection.DESC)
    ascending = await _sorted_ids(db, customer, SortField.SLOWEST_REPLY, SortDirection.ASC)

    assert descending[:2] == [slow, fast]
    assert ascending[:2] == [fast, slow]
    assert set(descending[2:]) == set(ascending[2:]) == {no_wait, deleted_only}


@pytest.mark.asyncio
async def test_total_cost_sort_sums_live_replies(db, operator_id):
    customer = uuid4()
    big = await _conversation(db, operator_id, customer, {"cost_usd": 0.03}, {"cost_usd": 0.03})
    small = await _conversation(db, operator_id, customer, {"cost_usd": 0.05})
    with_deleted = await _conversation(
        db, operator_id, customer, {"cost_usd": 0.03}, {"cost_usd": 0.03, "is_deleted": 1}
    )
    unpriced = await _conversation(db, operator_id, customer, {"cost_usd": None}, {"cost_usd": None})

    assert await _sorted_ids(db, customer, SortField.TOTAL_COST, SortDirection.DESC) == [
        big,
        small,
        with_deleted,
        unpriced,
    ]
    assert await _sorted_ids(db, customer, SortField.TOTAL_COST, SortDirection.ASC) == [
        with_deleted,
        small,
        big,
        unpriced,
    ]


@pytest.mark.asyncio
async def test_sorted_rows_carry_reply_stats(db, operator_id):
    customer = uuid4()
    partial = await _conversation(
        db,
        operator_id,
        customer,
        {"cost_usd": 0.03, "response_time_ms": 2000},
        {"cost_usd": None, "response_time_ms": 15000},
    )
    full = await _conversation(db, operator_id, customer, {"cost_usd": 0.05, "response_time_ms": 3000})
    bare = await _conversation(db, operator_id, customer)

    unsorted = await _sorted(db, customer, SortField.CREATED_AT, SortDirection.DESC)
    assert [getattr(row, "cost_incomplete", None) for row in unsorted] == [None, None, None]

    rows = await _sorted(db, customer, SortField.TOTAL_COST, SortDirection.DESC)
    null_unloaded_attributes(rows)
    items = {row.id: ConversationRead.model_validate(row).model_dump(mode="json") for row in rows}
    # The plain lists null_unloaded_attributes leaves behind break the fixture's rollback
    db.expunge_all()

    assert items[partial]["slowest_reply_ms"] == 15000
    assert items[partial]["total_cost_usd"] == pytest.approx(0.03)
    assert items[partial]["cost_incomplete"] is True
    assert items[full]["slowest_reply_ms"] == 3000
    assert items[full]["total_cost_usd"] == pytest.approx(0.05)
    assert items[full]["cost_incomplete"] is False
    assert (items[bare]["slowest_reply_ms"], items[bare]["total_cost_usd"], items[bare]["cost_incomplete"]) == (
        None,
        None,
        False,
    )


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


REPLY_PARAMS = {"failed_step": "true", "tool": "look_up_order", "tool_failed": "true"}


def test_list_accepts_reply_filters(authorized_client):
    response = authorized_client.get("/api/conversations", params=REPLY_PARAMS)

    assert response.status_code == 200, response.text
    assert isinstance(response.json()["items"], list)


def test_count_accepts_reply_filters(authorized_client):
    response = authorized_client.get("/api/conversations/filter/count", params=REPLY_PARAMS)

    assert response.status_code == 200, response.text
    assert isinstance(response.json(), int)


@pytest.mark.parametrize("order_by", ["slowest_reply", "total_cost"])
def test_list_accepts_reply_sorts(authorized_client, order_by):
    response = authorized_client.get("/api/conversations", params={"order_by": order_by, "sort_direction": "asc"})

    assert response.status_code == 200, response.text
    assert isinstance(response.json()["items"], list)


def test_tool_options_route_lists_tools(authorized_client):
    response = authorized_client.get("/api/conversations/tool-options", params={"from_date": "2001-03-01"})

    assert response.status_code == 200, response.text
    assert isinstance(response.json()["tools"], list)
