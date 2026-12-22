"""A template's listing: tags within their limits, and a category matched to the shelf's spelling."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.utils.enums.template_status_enum import TemplateStatus
from app.repositories.template import TemplateRepository
from app.schemas.template import TAG_LIMIT, TAG_MAX_LENGTH, TemplateCreateFromAgent, TemplateRead
from app.services.template import SUGGESTED_CATEGORIES, TemplateService
from app.services.template_catalog import _load_template


def _listing(**fields):
    return TemplateCreateFromAgent(agent_id=uuid4(), title="Support", **fields)


def test_tags_are_tidied_and_repeats_in_another_case_dropped():
    listing = _listing(tags=["  order   status ", "Refunds", "", "   ", "refunds", "REFUNDS"])
    assert listing.tags == ["order status", "Refunds"]


def test_tags_left_out_are_an_empty_list():
    assert _listing().tags == []


def test_five_tags_of_the_longest_length_are_accepted():
    tags = [f"{index}".ljust(TAG_MAX_LENGTH, "x") for index in range(TAG_LIMIT)]
    assert _listing(tags=tags).tags == tags


def test_a_sixth_tag_is_refused():
    with pytest.raises(ValidationError, match="at most 5 tags"):
        _listing(tags=["one", "two", "three", "four", "five", "six"])


def test_repeats_do_not_count_toward_the_limit():
    tags = ["one", "two", "three", "four", "five", "One", "TWO"]
    assert _listing(tags=tags).tags == ["one", "two", "three", "four", "five"]


def test_a_tag_longer_than_the_limit_is_refused():
    with pytest.raises(ValidationError, match="at most 24 characters"):
        _listing(tags=["x" * (TAG_MAX_LENGTH + 1)])


def test_a_tag_is_measured_after_its_spaces_are_tidied():
    tag = "a" + " " * 30 + "b"
    assert _listing(tags=[tag]).tags == ["a b"]


def test_an_emoji_counts_as_one_character():
    tag = "x" * (TAG_MAX_LENGTH - 1) + "😀"
    assert _listing(tags=[tag]).tags == [tag]


def test_a_tag_with_half_an_emoji_is_refused_before_it_reaches_the_database():
    # An emoji cut in half arrives as a lone surrogate, which the database can't store.
    with pytest.raises(ValidationError, match="valid Unicode text"):
        _listing(tags=["x" * (TAG_MAX_LENGTH - 1) + "\ud83d"])


@pytest.mark.parametrize("field", ["title", "category", "icon"])
def test_half_an_emoji_in_the_other_listing_text_is_refused_too(field):
    with pytest.raises(ValidationError):
        TemplateCreateFromAgent(**{"agent_id": uuid4(), "title": "Support", field: "x\ud83d"})


@pytest.mark.parametrize("tags", ["refunds", [1, 2], None])
def test_tags_must_be_a_list_of_text(tags):
    with pytest.raises(ValidationError):
        _listing(tags=tags)


def test_category_and_icon_are_trimmed_and_blank_means_none():
    listing = _listing(category="  Billing    ops ", icon=" Mail ")
    assert (listing.category, listing.icon) == ("Billing ops", "Mail")
    blank = _listing(category="   ", icon="")
    assert (blank.category, blank.icon) == (None, None)


def test_a_category_longer_than_the_column_is_refused():
    with pytest.raises(ValidationError):
        _listing(category="x" * 61)


def test_a_category_that_is_not_text_is_refused_not_crashed():
    with pytest.raises(ValidationError):
        _listing(category=12)


def _service(*, shared=None, own=None):
    master = AsyncMock()
    master.category_spelling.return_value = shared
    repository = AsyncMock()
    repository.category_spelling.return_value = own
    service = TemplateService(repository=repository, workflow_service=AsyncMock(), agent_config_service=AsyncMock())

    @asynccontextmanager
    async def master_repo():
        yield master

    service._master_repo = master_repo
    return service, master, repository


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "typed, saved",
    [
        ("customer support", "Customer Support"),
        ("  CUSTOMER   SUPPORT ", "Customer Support"),
        ("hr", "HR"),
        # The database lowers this "İ" to "i", and so does the match.
        ("PRODUCTİVİTY", "Productivity"),
    ],
)
async def test_a_suggested_category_keeps_its_spelling_whatever_the_case(typed, saved):
    service, master, _ = _service()
    assert await service._known_category(typed) == saved
    master.category_spelling.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_shared_category_wins_over_the_users_own_spelling():
    user = uuid4()
    service, master, repository = _service(shared="Billing Ops", own="billing ops")

    assert await service._known_category("BILLING OPS", own_by=user) == "Billing Ops"

    master.category_spelling.assert_awaited_once_with("BILLING OPS", TemplateStatus.APPROVED)
    repository.category_spelling.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_users_own_spelling_is_reused_when_nothing_shared_matches():
    user = uuid4()
    service, _, repository = _service(own="Billing ops")

    assert await service._known_category("billing OPS", own_by=user) == "Billing ops"

    repository.category_spelling.assert_awaited_once_with("billing OPS", TemplateStatus.PRIVATE, user)


@pytest.mark.asyncio
async def test_a_new_category_is_saved_as_typed_after_tidying():
    service, _, _ = _service()
    assert await service._known_category("  Field   service ", own_by=uuid4()) == "Field service"


@pytest.mark.asyncio
async def test_no_category_stays_none_without_a_lookup():
    service, master, repository = _service()
    for blank in (None, "", "   "):
        assert await service._known_category(blank, own_by=uuid4()) is None
    master.category_spelling.assert_not_awaited()
    repository.category_spelling.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_official_templates_category_is_matched_too(monkeypatch):
    monkeypatch.setattr(
        "app.services.template.get_official_templates", lambda: [{"category": "Onboarding"}, {"category": None}]
    )
    service, master, _ = _service()
    assert await service._known_category("onboarding") == "Onboarding"
    master.category_spelling.assert_not_awaited()


def test_the_suggested_categories_are_the_six_with_their_own_look():
    assert SUGGESTED_CATEGORIES == ("Customer Support", "Knowledge", "HR", "Productivity", "Messaging", "Sales")


def test_an_official_template_does_not_repeat_its_category_as_a_tag():
    meta = {"file": "empty_assistant_wf_data.json", "slug": "starter", "title": "Starter", "category": "Sales"}
    loaded = _load_template(meta)
    assert (loaded["category"], loaded["tags"]) == ("Sales", [])


@pytest.mark.asyncio
async def test_the_spelling_lookup_ignores_case_and_deleted_or_other_status_rows():
    db = MagicMock()
    result = MagicMock()
    result.all.return_value = [("billing ops",), ("Billing Ops",)]
    db.execute = AsyncMock(return_value=result)
    owner = uuid4()

    spelling = await TemplateRepository(db).category_spelling("BILLING OPS", TemplateStatus.PRIVATE, owner)

    # The same spelling every time when an older save left two.
    assert spelling == "Billing Ops"
    sql = str(db.execute.call_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "lower(templates.category) = lower('BILLING OPS')" in sql
    assert "templates.status = 'private'" in sql
    assert "templates.is_deleted = 0" in sql
    assert "templates.created_by" in sql and owner.hex in sql.replace("-", "")


def _inserted(row):
    # What the database fills in on insert.
    row.id, row.install_count = uuid4(), 0
    return row


def _agent(user_id):
    return SimpleNamespace(
        is_system=False,
        created_by=user_id,
        workflow_id=uuid4(),
        description=None,
        possible_queries=None,
        welcome_message="Hi",
        welcome_title=None,
        greet_on_start=False,
        greeting_prompt=None,
    )


@pytest.mark.asyncio
async def test_saving_stores_the_listing_with_the_matched_category():
    user = uuid4()
    service, _, repository = _service(own="Billing ops")
    service.agent_config_service.get_by_id.return_value = _agent(user)
    service.workflow_service.get_by_id.return_value = SimpleNamespace(
        nodes=[{"id": "n1", "type": "chatInputNode", "data": {}}], edges=[], testInput=None, settings=None
    )
    repository.create.side_effect = _inserted

    await service.create_from_agent(
        _listing(category="billing OPS", icon="Mail", tags=["Refunds", "refunds", " returns "]), user
    )

    stored = repository.create.call_args.args[0]
    assert (stored.category, stored.icon, stored.tags) == ("Billing ops", "Mail", ["Refunds", "returns"])


@pytest.mark.asyncio
async def test_publishing_keeps_the_listing_and_matches_the_category_to_the_shared_one(monkeypatch):
    monkeypatch.setattr("app.services.template.get_tenant_context", lambda: "acme")
    user = uuid4()
    private = SimpleNamespace(
        id=uuid4(),
        is_deleted=0,
        created_by=user,
        status=TemplateStatus.PRIVATE,
        title="Support",
        description=None,
        # Saved before a tenant shared the same category in another case.
        category="billing ops",
        icon="Mail",
        tags=["Refunds"],
        node_types=[],
        graph={"nodes": [], "edges": []},
        agent_config=None,
    )
    service, master, repository = _service(shared="Billing Ops")
    repository.get_locked.return_value = private
    master.find_published.return_value = None

    master.create.side_effect = _inserted

    read = await service.publish(private.id, user)

    assert isinstance(read, TemplateRead)
    assert (read.category, read.icon, read.tags) == ("Billing Ops", "Mail", ["Refunds"])
    # The private template keeps what it was saved with.
    assert private.category == "billing ops"
