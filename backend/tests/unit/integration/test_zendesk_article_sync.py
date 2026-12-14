"""Unit tests for which Zendesk articles the knowledge sync copies (all services faked)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.db.transaction_manager import TransactionManager
from app.schemas.agent_knowledge import KBRead
from app.services.agent_knowledge import KnowledgeBaseService
from app.services.datasources import DataSourceService

TASK_MODULE = "app.tasks.zendesk_article_sync_tasks"


def _article(article_id, draft=False, segment_id=None, segment_ids=None):
    return {
        "id": article_id,
        "title": f"Article {article_id}",
        "body": f"<p>Body {article_id}</p>",
        "draft": draft,
        "user_segment_id": segment_id,
        "user_segment_ids": segment_ids or [],
        "updated_at": "2026-01-01T00:00:00Z",
        "html_url": f"https://help.example.com/articles/{article_id}",
        "locale": "en-us",
        "section_id": 1,
    }


PUBLIC = _article(1)
SIGNED_IN_ONLY = _article(2, segment_id=900)
STAFF_ONLY = _article(3, segment_id=901)
GROUP_ONLY = _article(4, segment_ids=[902])
DRAFT = _article(5, draft=True)


class _FakeRagManager:
    def __init__(self, existing_ids=None):
        self.existing = list(existing_ids or [])
        self.added = []
        self.deleted = []
        self.contents = {}

    async def get_document_ids(self, kb):
        return list(self.existing)

    async def add_document(self, kb, doc_id, content, metadata, **_):
        self.added.append(doc_id)
        self.contents[doc_id] = content
        return {"vector": True}

    async def delete_document(self, kb, doc_id):
        self.deleted.append(doc_id)
        return {"vector": True}


def _make_kb(kb_id, extra_metadata=None, sync_active=True):
    return KBRead(
        id=kb_id,
        name="ZD KB",
        type="zendesk",
        sync_active=sync_active,
        sync_source_id=uuid.uuid4(),
        sync_schedule="0 8 * * 1-5",
        extra_metadata=extra_metadata or {},
    )


_SAME_AS_STARTED = object()
CONNECTION = {"subdomain": "acme", "email": "a@example.com", "api_token": "t"}


def _stored_row(kb, **changes):
    """The KB row as stored in the database."""
    row = SimpleNamespace(**kb.model_dump())
    row.extra_metadata = dict(kb.extra_metadata or {})
    for name, value in changes.items():
        setattr(row, name, value)
    return row


def _make_kb_service(kb, current_row=_SAME_AS_STARTED, row_at_start=None):
    """The KB row read when its turn starts (unlocked) and when its result is written (locked)."""
    start = row_at_start if row_at_start is not None else _stored_row(kb)
    row = _stored_row(kb) if current_row is _SAME_AS_STARTED else current_row

    async def _execute(stmt):
        lookup = MagicMock()
        lookup.scalars.return_value.first.return_value = row if stmt._for_update_arg is not None else start
        return lookup

    service = MagicMock()
    service.get_by_id = AsyncMock(return_value=kb)
    service.get_all = AsyncMock(return_value=[kb])
    service.repository.db.execute = AsyncMock(side_effect=_execute)
    service.repository.update = AsyncMock(side_effect=lambda written: written)
    service.transactions.commit = AsyncMock()
    service.transactions.rollback = AsyncMock()
    return service


def _written_row(kb_service):
    return kb_service.repository.update.await_args.args[0]


async def _run_sync(
    kb,
    rag,
    articles,
    current_row=_SAME_AS_STARTED,
    row_at_start=None,
    scheduled=False,
    connection_data=CONNECTION,
):
    from app.tasks.zendesk_article_sync_tasks import import_zendesk_articles_to_kb_async

    kb_service = _make_kb_service(kb, current_row, row_at_start)
    ds_service = MagicMock()
    ds_service.get_by_id = AsyncMock(
        return_value=SimpleNamespace(name="ZD DS", source_type="zendesk", connection_data=connection_data)
    )

    def _get(dependency):
        if dependency is TransactionManager:
            return kb_service.transactions
        if dependency is KnowledgeBaseService:
            return kb_service
        if dependency is DataSourceService:
            return ds_service
        return rag

    connector = MagicMock()
    connector._require_credentials = MagicMock()
    if isinstance(articles, Exception):
        connector.fetch_articles = AsyncMock(side_effect=articles)
    else:
        connector.fetch_articles = AsyncMock(return_value=articles)
    with patch(f"{TASK_MODULE}.injector") as fake_injector, patch(f"{TASK_MODULE}.ZendeskConnector", return_value=connector):
        fake_injector.get.side_effect = _get
        if scheduled:
            result = await import_zendesk_articles_to_kb_async()
        else:
            result = await import_zendesk_articles_to_kb_async(kb_id=kb.id, sync_now=True)
    return result, kb_service


def _doc(kb_id, article):
    return f"KB:{kb_id}#article_{article['id']}"


@pytest.mark.asyncio
async def test_only_published_articles_visible_to_everyone_are_copied():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager()

    await _run_sync(_make_kb(kb_id), rag, [PUBLIC, SIGNED_IN_ONLY, STAFF_ONLY, GROUP_ONLY, DRAFT])

    assert rag.added == [_doc(kb_id, PUBLIC)]


@pytest.mark.asyncio
async def test_include_restricted_articles_copies_segmented_ones_but_not_drafts():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager()

    await _run_sync(_make_kb(kb_id, {"include_restricted_articles": True}), rag, [PUBLIC, SIGNED_IN_ONLY, GROUP_ONLY, DRAFT])

    assert sorted(rag.added) == sorted(_doc(kb_id, a) for a in [PUBLIC, SIGNED_IN_ONLY, GROUP_ONLY])


@pytest.mark.asyncio
async def test_include_unpublished_articles_still_copies_public_drafts_only():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager()

    await _run_sync(_make_kb(kb_id, {"allow_unpublished_articles": True}), rag, [PUBLIC, DRAFT, STAFF_ONLY])

    assert sorted(rag.added) == sorted(_doc(kb_id, a) for a in [PUBLIC, DRAFT])


@pytest.mark.asyncio
async def test_restricted_articles_already_copied_are_removed():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC), _doc(kb_id, SIGNED_IN_ONLY), _doc(kb_id, STAFF_ONLY)])

    result, _ = await _run_sync(_make_kb(kb_id), rag, [PUBLIC, SIGNED_IN_ONLY, STAFF_ONLY])

    assert {_doc(kb_id, SIGNED_IN_ONLY), _doc(kb_id, STAFF_ONLY)} <= set(rag.deleted)
    assert rag.added == [_doc(kb_id, PUBLIC)]
    assert result["articles_deleted"] == 2


@pytest.mark.asyncio
async def test_all_restricted_reply_still_removes_copies():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, STAFF_ONLY)])

    await _run_sync(_make_kb(kb_id), rag, [STAFF_ONLY])

    assert rag.deleted == [_doc(kb_id, STAFF_ONLY)]


@pytest.mark.asyncio
async def test_empty_reply_from_zendesk_keeps_existing_copies():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC)])

    result, kb_service = await _run_sync(_make_kb(kb_id), rag, [])

    assert rag.deleted == []
    assert _written_row(kb_service).last_sync_status == "success"


@pytest.mark.asyncio
async def test_failed_fetch_keeps_existing_copies():
    kb_id = uuid.uuid4()
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC), _doc(kb_id, STAFF_ONLY)])

    _, kb_service = await _run_sync(_make_kb(kb_id), rag, RuntimeError("Zendesk API error 503"))

    assert rag.deleted == []
    assert _written_row(kb_service).last_sync_status == "error"


class _FailingLoadRagManager(_FakeRagManager):
    """Reports a failed load for the given articles, the way an embedding outage does."""

    def __init__(self, failing_articles, existing_ids=None):
        super().__init__(existing_ids)
        self.failing_ids = {f"article_{article['id']}" for article in failing_articles}

    async def add_document(self, kb, doc_id, content, metadata, **_):
        await super().add_document(kb, doc_id, content, metadata)
        return {"vector": doc_id.rsplit("#", 1)[-1] not in self.failing_ids}


@pytest.mark.asyncio
async def test_failed_load_is_an_error_not_an_added_article():
    kb = _make_kb(uuid.uuid4())
    second = _article(6)
    rag = _FailingLoadRagManager(failing_articles=[second])

    result, kb_service = await _run_sync(kb, rag, [PUBLIC, second])

    assert result["articles_added"] == 1
    saved = _written_row(kb_service)
    assert saved.last_sync_status == "success_with_warnings"
    assert saved.last_sync_error.startswith("1 of 2 articles could not be copied")
    assert set(saved.extra_metadata["zendesk_article_updated_at"]) == {str(PUBLIC["id"])}


@pytest.mark.asyncio
async def test_sync_where_every_load_fails_ends_in_error():
    kb = _make_kb(uuid.uuid4())
    rag = _FailingLoadRagManager(failing_articles=[PUBLIC])

    result, kb_service = await _run_sync(kb, rag, [PUBLIC])

    assert result["articles_added"] == 0
    saved = _written_row(kb_service)
    assert saved.last_sync_status == "error"
    assert saved.extra_metadata["zendesk_article_updated_at"] == {}


class _PartlyLoadingRagManager(_FakeRagManager):
    """One store takes every article and the other refuses it."""

    async def add_document(self, kb, doc_id, content, metadata, **_):
        await super().add_document(kb, doc_id, content, metadata)
        return {"vector": True, "legra": False}


@pytest.mark.asyncio
async def test_partly_loaded_article_is_counted_and_reported_as_a_warning():
    kb = _make_kb(uuid.uuid4())

    result, kb_service = await _run_sync(kb, _PartlyLoadingRagManager(), [PUBLIC])

    assert result["articles_added"] == 1
    saved = _written_row(kb_service)
    assert saved.last_sync_status == "success_with_warnings"
    assert "was loaded but is missing from: legra" in saved.last_sync_error
    assert "could not be copied" not in saved.last_sync_error
    assert set(saved.extra_metadata["zendesk_article_updated_at"]) == {str(PUBLIC["id"])}


@pytest.mark.asyncio
async def test_partly_loaded_article_is_not_copied_again_on_the_next_sync():
    kb_id = uuid.uuid4()
    _, kb_service = await _run_sync(_make_kb(kb_id), _PartlyLoadingRagManager(), [PUBLIC])
    saved_dates = _written_row(kb_service).extra_metadata["zendesk_article_updated_at"]
    kb = _make_kb(kb_id, extra_metadata={"zendesk_article_updated_at": saved_dates})
    rag = _PartlyLoadingRagManager(existing_ids=[_doc(kb_id, PUBLIC)])

    result, _ = await _run_sync(kb, rag, [PUBLIC])

    assert rag.added == []
    assert rag.deleted == []
    assert result["articles_updated"] == 0


@pytest.mark.asyncio
async def test_failed_update_keeps_the_old_copy_date_so_it_is_retried():
    kb_id = uuid.uuid4()
    kb = _make_kb(kb_id, extra_metadata={"zendesk_article_updated_at": {str(PUBLIC["id"]): "2025-12-01T00:00:00Z"}})
    rag = _FailingLoadRagManager(failing_articles=[PUBLIC], existing_ids=[_doc(kb_id, PUBLIC)])

    result, kb_service = await _run_sync(kb, rag, [PUBLIC])

    assert result["articles_updated"] == 0
    saved = _written_row(kb_service)
    assert saved.last_sync_status == "success_with_warnings"
    assert saved.last_sync_error.startswith("1 of 1 articles could not be copied")
    assert saved.extra_metadata["zendesk_article_updated_at"] == {str(PUBLIC["id"]): "2025-12-01T00:00:00Z"}


@pytest.mark.asyncio
async def test_failed_update_leaves_the_stored_article_in_place():
    kb_id = uuid.uuid4()
    kb = _make_kb(kb_id, extra_metadata={"zendesk_article_updated_at": {str(PUBLIC["id"]): "2025-12-01T00:00:00Z"}})
    rag = _FailingLoadRagManager(failing_articles=[PUBLIC], existing_ids=[_doc(kb_id, PUBLIC)])

    await _run_sync(kb, rag, [PUBLIC])

    assert rag.deleted == []


class _UnreachableRagManager(_FakeRagManager):
    """Answers the way the manager does when the stores of the knowledge base cannot be reached."""

    async def add_document(self, kb, doc_id, content, metadata, **_):
        return {}


@pytest.mark.asyncio
async def test_unreachable_stores_end_in_error_and_nothing_is_counted():
    kb = _make_kb(uuid.uuid4())

    result, kb_service = await _run_sync(kb, _UnreachableRagManager(), [PUBLIC])

    assert result["articles_added"] == 0
    saved = _written_row(kb_service)
    assert saved.last_sync_status == "error"
    assert "no store reached" in saved.last_sync_error
    assert saved.extra_metadata["zendesk_article_updated_at"] == {}


@pytest.mark.asyncio
async def test_failed_new_article_on_a_filled_knowledge_base_is_a_warning_not_an_error():
    kb_id = uuid.uuid4()
    copied_before = _article(7)
    kb = _make_kb(kb_id, extra_metadata={"zendesk_article_updated_at": {"7": copied_before["updated_at"]}})
    rag = _FailingLoadRagManager(failing_articles=[PUBLIC], existing_ids=[_doc(kb_id, copied_before)])

    result, kb_service = await _run_sync(kb, rag, [copied_before, PUBLIC])

    assert result["articles_added"] == 0
    assert rag.deleted == []
    saved = _written_row(kb_service)
    assert saved.last_sync_status == "success_with_warnings"
    assert saved.last_sync_error.startswith("1 of 1 articles could not be copied")
    assert set(saved.extra_metadata["zendesk_article_updated_at"]) == {"7"}


@pytest.mark.asyncio
async def test_successful_sync_records_its_time_as_the_last_successful_sync():
    result, kb_service = await _run_sync(_make_kb(uuid.uuid4()), _FakeRagManager(), [PUBLIC])

    saved = _written_row(kb_service)
    assert saved.last_sync_status == "success"
    assert saved.last_successful_sync is not None
    assert saved.last_successful_sync == saved.last_synced
    assert result["kbs_failed"] == 0


@pytest.mark.asyncio
async def test_failed_sync_keeps_the_last_successful_sync():
    result, kb_service = await _run_sync(_make_kb(uuid.uuid4()), _FakeRagManager(), RuntimeError("Zendesk is down"))

    saved = _written_row(kb_service)
    assert saved.last_sync_status == "error"
    assert saved.last_synced is not None  # still moves: it schedules the next run
    assert saved.last_successful_sync is None
    assert result["kbs_failed"] == 1


COPY_DATES = {"zendesk_article_updated_at": {str(PUBLIC["id"]): "2026-01-01T00:00:00Z"}}
BY_SIZE = {"vector": {"chunk_strategy": "recursive"}}
BY_SECTIONS = {"vector": {"chunk_strategy": "sections"}}


def _stored_kb(kb_id, extra_metadata, rag_config=None):
    return _make_kb(kb_id, extra_metadata=extra_metadata).model_copy(update={"rag_config": rag_config})


def _saved_page(extra_metadata, rag_config=None):
    from app.schemas.agent_knowledge import KBBase

    return KBBase(name="ZD KB", type="zendesk", extra_metadata=extra_metadata, rag_config=rag_config)


def test_chunking_change_on_save_clears_the_copy_dates():
    from app.tasks.salesforce_article_sync_tasks import clear_copy_dates_on_content_change

    page = _saved_page({**COPY_DATES}, rag_config=BY_SECTIONS)
    clear_copy_dates_on_content_change(_stored_kb(uuid.uuid4(), {**COPY_DATES}, rag_config=BY_SIZE), page)

    assert page.extra_metadata["zendesk_article_updated_at"] == {}


def test_content_format_change_on_save_clears_the_copy_dates():
    from app.tasks.salesforce_article_sync_tasks import clear_copy_dates_on_content_change

    page = _saved_page({**COPY_DATES, "content_format": "markdown"})
    clear_copy_dates_on_content_change(_stored_kb(uuid.uuid4(), {**COPY_DATES, "content_format": "text"}), page)

    assert page.extra_metadata["zendesk_article_updated_at"] == {}


def test_save_without_content_changes_keeps_the_stored_copy_dates():
    from app.tasks.salesforce_article_sync_tasks import clear_copy_dates_on_content_change

    older_page = _saved_page({"zendesk_article_updated_at": {"1": "2025-06-01T00:00:00Z"}}, rag_config=BY_SIZE)
    clear_copy_dates_on_content_change(_stored_kb(uuid.uuid4(), {**COPY_DATES}, rag_config=BY_SIZE), older_page)

    assert older_page.extra_metadata["zendesk_article_updated_at"] == COPY_DATES["zendesk_article_updated_at"]


@pytest.mark.asyncio
async def test_save_reads_the_copy_dates_under_a_row_lock():
    from sqlalchemy.dialects import postgresql

    from app.tasks.salesforce_article_sync_tasks import apply_stored_copy_dates_on_save

    kb_id = uuid.uuid4()
    stored_row = SimpleNamespace(extra_metadata={**COPY_DATES}, rag_config=BY_SIZE)
    lookup = MagicMock()
    lookup.scalars.return_value.first.return_value = stored_row
    kb_service = MagicMock()
    kb_service.repository.db.execute = AsyncMock(return_value=lookup)
    page = _saved_page({"zendesk_article_updated_at": {}}, rag_config=BY_SIZE)

    await apply_stored_copy_dates_on_save(kb_service, kb_id, page)

    statement = kb_service.repository.db.execute.await_args.args[0]
    assert "FOR NO KEY UPDATE" in str(statement.compile(dialect=postgresql.dialect()))
    assert page.extra_metadata["zendesk_article_updated_at"] == COPY_DATES["zendesk_article_updated_at"]


@pytest.mark.asyncio
async def test_after_a_chunking_change_the_next_sync_copies_every_article_again():
    from app.tasks.salesforce_article_sync_tasks import clear_copy_dates_on_content_change

    kb_id = uuid.uuid4()
    _, kb_service = await _run_sync(_stored_kb(kb_id, {}, rag_config=BY_SIZE), _FakeRagManager(), [PUBLIC])
    after_first_sync = _written_row(kb_service).extra_metadata
    page = _saved_page(dict(after_first_sync), rag_config=BY_SECTIONS)
    clear_copy_dates_on_content_change(_stored_kb(kb_id, after_first_sync, rag_config=BY_SIZE), page)
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC)])

    result, _ = await _run_sync(_stored_kb(kb_id, page.extra_metadata, rag_config=BY_SECTIONS), rag, [PUBLIC])

    assert rag.added == [_doc(kb_id, PUBLIC)]
    assert result["articles_updated"] == 1


class _MetadataRecordingRagManager(_FakeRagManager):
    def __init__(self, existing_ids=None):
        super().__init__(existing_ids)
        self.metadata = {}

    async def add_document(self, kb, doc_id, content, metadata, **_):
        self.metadata[doc_id] = metadata
        return await super().add_document(kb, doc_id, content, metadata)


@pytest.mark.asyncio
async def test_new_article_is_stored_with_its_title_as_the_document_title():
    kb_id = uuid.uuid4()
    rag = _MetadataRecordingRagManager()

    await _run_sync(_make_kb(kb_id), rag, [PUBLIC])

    assert rag.metadata[_doc(kb_id, PUBLIC)]["document_title"] == PUBLIC["title"]


@pytest.mark.asyncio
async def test_updated_article_is_stored_with_its_title_as_the_document_title():
    kb_id = uuid.uuid4()
    kb = _make_kb(kb_id, extra_metadata={"zendesk_article_updated_at": {str(PUBLIC["id"]): "2025-12-01T00:00:00Z"}})
    rag = _MetadataRecordingRagManager(existing_ids=[_doc(kb_id, PUBLIC)])

    await _run_sync(kb, rag, [PUBLIC])

    assert rag.metadata[_doc(kb_id, PUBLIC)]["document_title"] == PUBLIC["title"]


FORM_RAG_CONFIG = {
    "vector": {
        "enabled": True,
        "vector_db_type": "pgvector",
        "chunk_strategy": "recursive",
        "chunk_size": 1000,
        "chunk_overlap": 200,
        "chunk_separators": "\\n\\n,\\n, ,",
        "chunk_keep_separator": True,
        "embedding_type": "bedrock",
        "embedding_model_id": "amazon.titan-embed-text-v2:0",
    },
    "legra": {"enabled": False},
}
MARKDOWN_COPIED = {"content_format": "markdown", "zendesk_article_updated_at": {str(PUBLIC["id"]): PUBLIC["updated_at"]}}


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled", [False, True])
async def test_copied_knowledge_base_with_unchanged_settings_copies_nothing_again(scheduled):
    kb_id = uuid.uuid4()
    kb = _stored_kb(kb_id, dict(MARKDOWN_COPIED), rag_config=FORM_RAG_CONFIG)
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC)])

    result, kb_service = await _run_sync(kb, rag, [PUBLIC], scheduled=scheduled)

    assert (rag.added, rag.deleted) == ([], [])
    assert (result["articles_added"], result["articles_updated"]) == (0, 0)
    written = _written_row(kb_service)
    assert written.extra_metadata == MARKDOWN_COPIED
    assert written.rag_config == FORM_RAG_CONFIG
    assert written.last_sync_status == "success"


@pytest.mark.asyncio
async def test_settings_saved_during_a_sync_are_kept():
    kb = _make_kb(uuid.uuid4())
    saved_meanwhile = _stored_row(
        kb, name="Renamed KB", sync_schedule="0 9 * * 1-5", extra_metadata={"include_restricted_articles": True}
    )

    _, kb_service = await _run_sync(kb, _FakeRagManager(), [PUBLIC], current_row=saved_meanwhile)

    written = _written_row(kb_service)
    assert (written.name, written.sync_schedule) == ("Renamed KB", "0 9 * * 1-5")
    assert written.extra_metadata == {
        "include_restricted_articles": True,
        "zendesk_article_updated_at": {str(PUBLIC["id"]): PUBLIC["updated_at"]},
    }
    assert written.last_sync_status == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "saved_change",
    [
        {"extra_metadata": {"content_format": "html", "zendesk_article_updated_at": {}}},
        {"rag_config": {"vector": {"chunk_size": 500}}, "extra_metadata": {"zendesk_article_updated_at": {}}},
    ],
)
async def test_content_settings_saved_during_a_sync_are_kept_and_every_article_is_copied_next_time(saved_change):
    from app.tasks.salesforce_article_sync_tasks import SETTINGS_CHANGED_WARNING

    kb_id = uuid.uuid4()
    kb = _stored_kb(kb_id, dict(MARKDOWN_COPIED), rag_config=FORM_RAG_CONFIG)
    saved_meanwhile = _stored_row(kb, **saved_change)
    second = _article(6)

    result, kb_service = await _run_sync(
        kb, _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC)]), [PUBLIC, second], current_row=saved_meanwhile
    )

    written = _written_row(kb_service)
    assert written.extra_metadata == saved_change["extra_metadata"]
    assert written.rag_config == saved_meanwhile.rag_config
    assert (written.last_sync_status, written.last_sync_error) == ("success_with_warnings", SETTINGS_CHANGED_WARNING)
    assert result["per_kb"][0]["status"] == "success_with_warnings"
    next_kb = _stored_kb(kb_id, written.extra_metadata, rag_config=written.rag_config)
    rag = _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC), _doc(kb_id, second)])
    next_result, _ = await _run_sync(next_kb, rag, [PUBLIC, second])
    assert next_result["articles_updated"] == 2


@pytest.mark.asyncio
async def test_form_defaults_saved_during_a_sync_keep_the_copy_dates():
    from app.tasks.salesforce_article_sync_tasks import _with_rag_editor_defaults

    kb = _stored_kb(uuid.uuid4(), {"content_format": "markdown"}, rag_config={})
    saved_meanwhile = _stored_row(kb, rag_config=_with_rag_editor_defaults({}))

    _, kb_service = await _run_sync(kb, _FakeRagManager(), [PUBLIC], current_row=saved_meanwhile)

    written = _written_row(kb_service)
    assert written.extra_metadata["zendesk_article_updated_at"] == {str(PUBLIC["id"]): PUBLIC["updated_at"]}
    assert written.last_sync_status == "success"


@pytest.mark.asyncio
async def test_scheduled_sync_uses_the_settings_saved_before_the_knowledge_base_turn():
    kb_id = uuid.uuid4()
    listed = _make_kb(kb_id, extra_metadata={"content_format": "text"})
    saved_before_turn = _stored_row(listed, extra_metadata={"content_format": "markdown"})
    bold = {**_article(8), "body": "<p><strong>Bold</strong></p>"}
    rag = _FakeRagManager()

    _, kb_service = await _run_sync(
        listed, rag, [bold], current_row=saved_before_turn, row_at_start=saved_before_turn, scheduled=True
    )

    assert "**Bold**" in rag.contents[_doc(kb_id, bold)]
    assert _written_row(kb_service).extra_metadata["zendesk_article_updated_at"] == {"8": bold["updated_at"]}


@pytest.mark.asyncio
async def test_scheduled_sync_skips_a_knowledge_base_with_its_schedule_off():
    kb = _make_kb(uuid.uuid4(), sync_active=False)
    rag = _FakeRagManager()

    result, kb_service = await _run_sync(kb, rag, [PUBLIC], scheduled=True)

    assert result["per_kb"][0]["reason"] == "sync_inactive_or_no_source"
    assert rag.added == []
    kb_service.repository.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_fetch_rolls_back_and_keeps_settings_saved_meanwhile():
    kb = _make_kb(uuid.uuid4())
    saved_meanwhile = _stored_row(kb, name="Renamed KB")

    _, kb_service = await _run_sync(
        kb, _FakeRagManager(), RuntimeError("Zendesk API error 503"), current_row=saved_meanwhile
    )

    kb_service.transactions.rollback.assert_awaited_once()
    written = _written_row(kb_service)
    assert (written.name, written.last_sync_status, written.last_sync_error) == (
        "Renamed KB",
        "error",
        "Zendesk API error 503",
    )


@pytest.mark.asyncio
async def test_incomplete_connection_is_saved_as_an_error_on_the_current_row():
    kb = _make_kb(uuid.uuid4())
    saved_meanwhile = _stored_row(kb, name="Renamed KB")

    result, kb_service = await _run_sync(
        kb, _FakeRagManager(), [PUBLIC], current_row=saved_meanwhile, connection_data={"email": "a@example.com"}
    )

    written = _written_row(kb_service)
    assert written.name == "Renamed KB"
    assert written.last_sync_status == "error"
    assert written.last_sync_error.startswith("Incomplete Zendesk connection")
    assert result["kbs_failed"] == 1


@pytest.mark.asyncio
async def test_knowledge_base_deleted_during_a_sync_is_not_written():
    _, kb_service = await _run_sync(_make_kb(uuid.uuid4()), _FakeRagManager(), [PUBLIC], current_row=None)

    kb_service.repository.update.assert_not_awaited()
    kb_service.transactions.commit.assert_awaited()


@pytest.mark.asyncio
async def test_result_is_written_onto_a_fresh_locked_row():
    from sqlalchemy.dialects import postgresql

    _, kb_service = await _run_sync(_make_kb(uuid.uuid4()), _FakeRagManager(), [PUBLIC])

    lookup = kb_service.repository.db.execute.await_args.args[0]
    assert "FOR NO KEY UPDATE" in str(lookup.compile(dialect=postgresql.dialect()))
    assert lookup.get_execution_options()["populate_existing"] is True


@pytest.mark.asyncio
async def test_settings_change_clears_copy_dates_written_by_another_sync_in_the_meantime():
    kb_id = uuid.uuid4()
    kb = _stored_kb(kb_id, dict(MARKDOWN_COPIED), rag_config=FORM_RAG_CONFIG)
    other_sync_dates = {str(PUBLIC["id"]): "2026-02-01T00:00:00Z"}
    saved_meanwhile = _stored_row(
        kb, extra_metadata={"content_format": "html", "zendesk_article_updated_at": other_sync_dates}
    )

    _, kb_service = await _run_sync(
        kb, _FakeRagManager(existing_ids=[_doc(kb_id, PUBLIC)]), [PUBLIC], current_row=saved_meanwhile
    )

    written = _written_row(kb_service)
    assert written.extra_metadata == {"content_format": "html", "zendesk_article_updated_at": {}}
    assert written.last_sync_status == "success_with_warnings"
