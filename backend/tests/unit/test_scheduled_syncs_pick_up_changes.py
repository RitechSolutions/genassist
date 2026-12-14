"""Scheduled S3 and SharePoint syncs load edited files again and read every page of the file list."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.db.transaction_manager import TransactionManager
from app.modules.data.scheduled_sync_files import LoadedVersions, save_loaded_versions
from app.modules.integration.office365_connector import Office365Connector
from app.schemas.agent_knowledge import KBRead
from app.tasks import kb_batch_tasks, s3_tasks, sharepoint_tasks

FIRST_UPLOAD = "2026-11-07T09:00:00+00:00"
LATER_UPLOAD = "2026-11-21T09:00:00+00:00"


class _KnowledgeBase:
    """The stored documents and the saved KB row, kept between sync runs."""

    def __init__(self, kb_type: str, **fields):
        self.id = uuid.uuid4()
        self.kb_type = kb_type
        self.fields = fields
        self.extra_metadata: dict = {}
        self.documents: dict = {}
        self.loaded: list = []
        self.deleted: list = []
        self.refused: set = set()
        self.partly_refused: set = set()
        self.stop_after_loads = None
        self.sync_fields: dict = {}
        self.delete_answer = {"vector": True}

    def row(self) -> KBRead:
        return KBRead(
            id=self.id, name="Acme KB", type=self.kb_type, sync_source_id=uuid.uuid4(), sync_schedule="* * * * *",
            sync_active=True, rag_config={}, extra_metadata=self.extra_metadata, **self.fields,
        )

    def rag_manager(self):
        async def add_document(kb, doc_id, content, *_, **__):
            if doc_id in self.refused:
                return {"vector": False}
            if len(self.loaded) == self.stop_after_loads:
                raise asyncio.CancelledError()
            self.documents[doc_id] = content
            self.loaded.append(doc_id)
            if doc_id in self.partly_refused:
                return {"vector": True, "legra": False}
            return {"vector": True}

        async def delete_document(kb, doc_id):
            if isinstance(self.delete_answer, Exception):
                raise self.delete_answer
            if self.delete_answer != {"vector": True}:
                return self.delete_answer
            self.documents.pop(doc_id, None)
            self.deleted.append(doc_id)
            return self.delete_answer

        return SimpleNamespace(
            get_document_ids=AsyncMock(side_effect=lambda kb: list(self.documents)),
            add_document=AsyncMock(side_effect=add_document),
            delete_document=AsyncMock(side_effect=delete_document),
        )

    def kb_service(self):
        async def update(kb_id, data):
            self.extra_metadata = data.extra_metadata

        row = self.row()
        return SimpleNamespace(get_by_id=AsyncMock(return_value=row), update=AsyncMock(side_effect=update))

    async def save_versions(self, kb_service, transactions, started_kb, key, versions, sync_fields=None):
        self.extra_metadata = {**self.extra_metadata, key: versions}
        self.sync_fields = dict(sync_fields or {})

    def forget_calls(self):
        self.loaded, self.deleted = [], []

    def id_of(self, path: str) -> str:
        return f"KB:{self.id}#{path}"


class _Bucket:
    """An S3 folder listed in pages, like list_objects_v2."""

    def __init__(self, page_size: int = 1000):
        self.page_size = page_size
        self.files: dict = {}
        self.listing_fails = False

    def upload(self, key: str, text: str, modified_at: str = FIRST_UPLOAD, etag: str = '"v1"'):
        self.files[key] = (text, modified_at, etag)

    def client_class(self):
        bucket = self

        class FakeS3Client:
            def __init__(self, **_):
                pass

            def list_files(self, prefix=None, continuation_token=None):
                if bucket.listing_fails:
                    raise RuntimeError("AccessDenied")
                keys = sorted(bucket.files)
                start = int(continuation_token or 0)
                page_keys = keys[start:start + bucket.page_size]
                has_more = start + bucket.page_size < len(keys)
                return {
                    "files": [
                        {"key": key, "size": len(bucket.files[key][0]), "last_modified": bucket.files[key][1],
                         "etag": bucket.files[key][2]}
                        for key in page_keys
                    ],
                    "next_token": str(start + bucket.page_size) if has_more else None,
                    "is_truncated": has_more,
                }

            def download_file(self, key, local_path):
                with open(local_path, "w") as f:
                    f.write(bucket.files[key][0])
                return True

        return FakeS3Client


async def _run_s3_sync(kb: _KnowledgeBase, bucket: _Bucket, saved_row=None) -> dict:
    """Run the scheduled S3 sync; with saved_row, its results are saved onto that row by the real save."""
    data_source = SimpleNamespace(
        name="Acme bucket", source_type="s3",
        connection_data={"prefix": "", "bucket_name": "acme", "access_key": "k", "secret_key": "s", "region": "us-east-1"},
    )
    kb_service = kb.kb_service()
    save = kb.save_versions
    if saved_row is not None:
        kb_service.repository = _kb_service_holding(saved_row).repository
        save = save_loaded_versions
    services = {
        s3_tasks.KnowledgeBaseService: kb_service,
        s3_tasks.DataSourceService: SimpleNamespace(get_by_id=AsyncMock(return_value=data_source)),
        s3_tasks.AgentRAGServiceManager: kb.rag_manager(),
        TransactionManager: _transactions([]),
    }
    with patch.object(s3_tasks, "injector") as fake_injector, patch.object(s3_tasks, "S3Client", bucket.client_class()), \
            patch.object(s3_tasks, "save_loaded_versions", save):
        fake_injector.get.side_effect = lambda dependency: services[dependency]
        return await s3_tasks.import_s3_files_to_kb_async(kb_id=kb.id)


@pytest.mark.asyncio
async def test_s3_sync_loads_a_file_edited_under_the_same_name_again():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/prices.txt", "delivery costs 1.50")
    bucket.upload("docs/hours.txt", "open 8 to 6")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    bucket.upload("docs/prices.txt", "delivery costs 2.50", modified_at=LATER_UPLOAD, etag='"v2"')
    await _run_s3_sync(kb, bucket)

    assert kb.loaded == [kb.id_of("docs/prices.txt")]
    assert kb.documents[kb.id_of("docs/prices.txt")] == "delivery costs 2.50"
    assert kb.deleted == []


@pytest.mark.asyncio
async def test_s3_sync_leaves_unchanged_files_alone():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/hours.txt", "open 8 to 6")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    result = await _run_s3_sync(kb, bucket)

    assert kb.loaded == [] and kb.deleted == []
    assert result["errors"] is None


@pytest.mark.asyncio
async def test_s3_sync_copies_every_page_of_a_large_folder_and_keeps_earlier_files():
    kb, bucket = _KnowledgeBase("s3"), _Bucket(page_size=2)
    for number in range(5):
        bucket.upload(f"docs/file{number}.txt", f"text {number}")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    await _run_s3_sync(kb, bucket)

    assert set(kb.documents) == {kb.id_of(f"docs/file{number}.txt") for number in range(5)}
    assert kb.deleted == []


@pytest.mark.asyncio
async def test_s3_sync_that_cannot_list_the_folder_removes_nothing():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/hours.txt", "open 8 to 6")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    bucket.listing_fails = True
    result = await _run_s3_sync(kb, bucket)

    assert kb.deleted == []
    assert kb.id_of("docs/hours.txt") in kb.documents
    assert result["kbs_failed"] == 1
    assert "could not list the files in bucket acme" in result["errors"][0]


@pytest.mark.asyncio
async def test_s3_sync_tells_a_file_from_another_whose_name_starts_the_same():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    kb.documents[kb.id_of("docs/faq.md.old")] = "old answers"
    bucket.upload("docs/faq.md", "new answers")

    await _run_s3_sync(kb, bucket)

    assert kb.documents == {kb.id_of("docs/faq.md"): "new answers"}


@pytest.mark.asyncio
async def test_s3_sync_loads_files_stored_before_any_version_was_kept_once():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    kb.documents[kb.id_of("docs/hours.txt")] = "open 8 to 5"
    bucket.upload("docs/hours.txt", "open 8 to 6")

    await _run_s3_sync(kb, bucket)
    first_run = list(kb.loaded)
    kb.forget_calls()
    await _run_s3_sync(kb, bucket)

    assert first_run == [kb.id_of("docs/hours.txt")]
    assert kb.loaded == []
    assert kb.documents[kb.id_of("docs/hours.txt")] == "open 8 to 6"


@pytest.mark.asyncio
async def test_s3_sync_tries_a_file_that_failed_to_load_again():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/hours.txt", "open 8 to 6")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    bucket.upload("docs/hours.txt", "open 8 to 7", modified_at=LATER_UPLOAD, etag='"v2"')
    kb.refused.add(kb.id_of("docs/hours.txt"))
    await _run_s3_sync(kb, bucket)
    kb.refused.clear()
    await _run_s3_sync(kb, bucket)

    assert kb.loaded == [kb.id_of("docs/hours.txt")]
    assert kb.documents[kb.id_of("docs/hours.txt")] == "open 8 to 7"


@pytest.mark.asyncio
async def test_s3_sync_keeps_versions_only_for_files_still_in_the_folder():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/hours.txt", "open 8 to 6")
    bucket.upload("docs/old.txt", "retired page")
    await _run_s3_sync(kb, bucket)

    del bucket.files["docs/old.txt"]
    await _run_s3_sync(kb, bucket)

    assert set(kb.extra_metadata["s3_scheduled_loaded_files"]) == {"docs/hours.txt"}
    assert kb.id_of("docs/old.txt") not in kb.documents


@pytest.mark.asyncio
async def test_s3_sync_loads_a_file_a_store_refused_again_on_the_next_run():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/hours.txt", "open 8 to 6")
    kb.partly_refused.add(kb.id_of("docs/hours.txt"))
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    kb.partly_refused.clear()
    await _run_s3_sync(kb, bucket)

    assert kb.loaded == [kb.id_of("docs/hours.txt")]


@pytest.mark.asyncio
async def test_s3_sync_stopped_part_way_keeps_the_files_it_loaded():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    for number in range(30):
        bucket.upload(f"docs/file{number:02}.txt", f"text {number}")
    kb.stop_after_loads = 26
    with pytest.raises(asyncio.CancelledError):
        await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    kb.stop_after_loads = None
    await _run_s3_sync(kb, bucket)

    assert kb.loaded == [kb.id_of(f"docs/file{number:02}.txt") for number in range(25, 30)]


class _SharePointFolder:
    def __init__(self):
        self.files: dict = {}

    def upload(self, name: str, text: str, modified_at: str = FIRST_UPLOAD, ctag: str = "c1"):
        self.files[name] = (text, modified_at, ctag)

    def connector(self):
        connector = MagicMock()
        connector.list_files = AsyncMock(side_effect=lambda: {"files": [
            {"id": name, "name": name, "path": f"docs/{name}", "download_url": name, "last_modified": modified_at,
             "size": len(text), "ctag": ctag}
            for name, (text, modified_at, ctag) in sorted(self.files.items())
        ]})
        connector.download_file = AsyncMock(side_effect=lambda item_id: self.files[item_id][0].encode())
        return connector


async def _run_sharepoint_sync(kb: _KnowledgeBase, folder: _SharePointFolder) -> dict:
    data_source = SimpleNamespace(
        source_type="o365",
        connection_data={"app_settings_id": str(uuid.uuid4()), "refresh_token": "r", "redirect_uri": "https://acme.example/cb"},
    )
    app_settings = SimpleNamespace(values={"microsoft_client_id": "c", "microsoft_client_secret": "s", "microsoft_tenant_id": "t"})
    services = {
        sharepoint_tasks.KnowledgeBaseService: kb.kb_service(),
        sharepoint_tasks.DataSourceService: SimpleNamespace(get_by_id=AsyncMock(return_value=data_source)),
        sharepoint_tasks.AppSettingsService: SimpleNamespace(get_by_id=AsyncMock(return_value=app_settings)),
        sharepoint_tasks.AgentRAGServiceManager: kb.rag_manager(),
        TransactionManager: SimpleNamespace(),
    }
    with patch.object(sharepoint_tasks, "injector") as fake_injector, patch.object(
        sharepoint_tasks, "Office365Connector", return_value=folder.connector()
    ), patch.object(sharepoint_tasks, "decrypt_key", side_effect=lambda value: value), \
            patch.object(sharepoint_tasks, "save_loaded_versions", kb.save_versions):
        fake_injector.get.side_effect = lambda dependency: services[dependency]
        return await sharepoint_tasks.import_sharepoint_files_to_kb_async(kb_id=kb.id)


@pytest.mark.asyncio
async def test_sharepoint_sync_loads_a_file_edited_under_the_same_name_again():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    folder.upload("prices.txt", "delivery costs 1.50")
    folder.upload("hours.txt", "open 8 to 6")
    await _run_sharepoint_sync(kb, folder)
    kb.forget_calls()

    folder.upload("prices.txt", "delivery costs 2.50", modified_at=LATER_UPLOAD, ctag="c2")
    await _run_sharepoint_sync(kb, folder)

    assert kb.loaded == [kb.id_of("docs/prices.txt")]
    assert kb.documents[kb.id_of("docs/prices.txt")] == "delivery costs 2.50"
    assert kb.deleted == []


@pytest.mark.asyncio
async def test_sharepoint_sync_leaves_unchanged_files_alone():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    folder.upload("hours.txt", "open 8 to 6")
    await _run_sharepoint_sync(kb, folder)
    kb.forget_calls()

    await _run_sharepoint_sync(kb, folder)

    assert kb.loaded == [] and kb.deleted == []


def _graph_item(name: str, **fields) -> dict:
    return {"name": name, "file": {}, "@microsoft.graph.downloadUrl": f"https://download.example/{name}", **fields}


def _connector_listing(pages_by_url: dict) -> Office365Connector:
    connector = Office365Connector(
        client_id="c", client_secret="s", tenant_id="t", refresh_token="r", redirect_uri="https://acme.example/cb",
        site_id="site", drive_id="drive", access_token="token",
    )
    client = SimpleNamespace(get=AsyncMock(side_effect=lambda url, headers=None: SimpleNamespace(
        status_code=200, json=lambda: pages_by_url[url], text=""
    )))
    connector._session = _session_with(client)
    return connector


@pytest.mark.asyncio
async def test_sharepoint_listing_reads_every_page_of_a_folder():
    first_page_url = "https://graph.microsoft.com/v1.0/sites/site/drives/drive/root:/docs:/children"
    connector = _connector_listing({
        first_page_url: {"value": [_graph_item("a.txt")], "@odata.nextLink": "https://graph.example/page2"},
        "https://graph.example/page2": {"value": [_graph_item("b.txt")]},
    })

    result = await connector.list_files(folder_path="docs")

    assert [file_info["path"] for file_info in result["files"]] == ["docs/a.txt", "docs/b.txt"]


@pytest.mark.asyncio
async def test_sharepoint_listing_gives_what_tells_an_edited_file_apart():
    first_page_url = "https://graph.microsoft.com/v1.0/sites/site/drives/drive/root:/docs:/children"
    connector = _connector_listing({
        first_page_url: {"value": [_graph_item("a.txt", lastModifiedDateTime=LATER_UPLOAD, size=12, cTag="c2")]},
    })

    result = await connector.list_files(folder_path="docs")

    listed = result["files"][0]
    assert (listed["last_modified"], listed["size"], listed["ctag"]) == (LATER_UPLOAD, 12, "c2")


ITEM_CONTENT_URL = "https://graph.microsoft.com/v1.0/sites/site/drives/drive/items/item-1/content"


def _connector_downloading(answers: list) -> tuple[Office365Connector, list]:
    connector = _connector_listing({})
    requests = []

    async def get(url, headers=None, follow_redirects=False):
        requests.append((url, headers["Authorization"], follow_redirects))
        status_code, body = answers.pop(0)
        return SimpleNamespace(status_code=status_code, content=body, text="")

    connector._session = _session_with(SimpleNamespace(get=get))
    return connector, requests


def _session_with(client):
    @asynccontextmanager
    async def session():
        yield client

    return session


@pytest.mark.asyncio
async def test_sharepoint_listing_gives_the_id_a_file_is_downloaded_by():
    first_page_url = "https://graph.microsoft.com/v1.0/sites/site/drives/drive/root:/docs:/children"
    connector = _connector_listing({first_page_url: {"value": [_graph_item("a.txt", id="item-1")]}})

    result = await connector.list_files(folder_path="docs")

    assert result["files"][0]["id"] == "item-1"


@pytest.mark.asyncio
async def test_sharepoint_download_asks_for_the_file_by_id_when_it_is_needed():
    connector, requests = _connector_downloading([(200, b"new text")])

    content = await connector.download_file("item-1")

    assert content == b"new text"
    assert requests == [(ITEM_CONTENT_URL, "Bearer token", True)]


@pytest.mark.asyncio
async def test_sharepoint_download_signs_in_again_when_the_sign_in_expired_during_the_run():
    connector, requests = _connector_downloading([(401, b""), (200, b"new text")])

    with patch.object(connector, "refresh_access_token", return_value="renewed"):
        content = await connector.download_file("item-1")

    assert content == b"new text"
    assert [authorization for _, authorization, _ in requests] == ["Bearer token", "Bearer renewed"]


@pytest.mark.asyncio
async def test_sharepoint_download_reports_a_file_it_still_cannot_get():
    connector, _ = _connector_downloading([(401, b""), (401, b"")])

    with patch.object(connector, "refresh_access_token", return_value=None), pytest.raises(Exception, match="401"):
        await connector.download_file("item-1")


@pytest.mark.asyncio
async def test_sharepoint_sync_loads_a_file_a_store_refused_again_on_the_next_run():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    folder.upload("hours.txt", "open 8 to 6")
    kb.partly_refused.add(kb.id_of("docs/hours.txt"))
    await _run_sharepoint_sync(kb, folder)
    kb.forget_calls()

    kb.partly_refused.clear()
    await _run_sharepoint_sync(kb, folder)

    assert kb.loaded == [kb.id_of("docs/hours.txt")]


@pytest.mark.asyncio
async def test_sharepoint_sync_stopped_part_way_keeps_the_files_it_loaded():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    for number in range(30):
        folder.upload(f"file{number:02}.txt", f"text {number}")
    kb.stop_after_loads = 26
    with pytest.raises(asyncio.CancelledError):
        await _run_sharepoint_sync(kb, folder)
    kb.forget_calls()

    kb.stop_after_loads = None
    await _run_sharepoint_sync(kb, folder)

    assert kb.loaded == [kb.id_of(f"docs/file{number:02}.txt") for number in range(25, 30)]


def _kb_service_holding(row):
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: row))
    repository = SimpleNamespace(db=SimpleNamespace(execute=AsyncMock(return_value=result)), update=AsyncMock())
    return SimpleNamespace(repository=repository)


VECTOR_CONFIG = {"vector": {"enabled": True, "chunk_size": 1000}}
SOURCE_ID = uuid.uuid4()


def _kb_settings(rag_config=None, **fields):
    return SimpleNamespace(
        id=uuid.uuid4(), type="s3", rag_config=rag_config or VECTOR_CONFIG, sync_source_id=SOURCE_ID, urls=None,
        **fields,
    )


def _transactions(calls):
    return SimpleNamespace(
        commit=AsyncMock(side_effect=lambda: calls.append("commit")),
        rollback=AsyncMock(side_effect=lambda: calls.append("rollback")),
    )


@pytest.mark.asyncio
async def test_saving_versions_keeps_the_rest_of_the_current_row_and_commits():
    row = _kb_settings(extra_metadata={"processing_mode": "extract", "s3_scheduled_loaded_files": {"old.txt": "v0"}})
    calls = []

    await save_loaded_versions(_kb_service_holding(row), _transactions(calls), _kb_settings(), "s3_scheduled_loaded_files", {"a.txt": "v1"})

    assert row.extra_metadata == {"processing_mode": "extract", "s3_scheduled_loaded_files": {"a.txt": "v1"}}
    assert calls == ["commit", "commit"]


@pytest.mark.asyncio
async def test_saving_versions_keeps_none_when_a_save_during_the_run_cleared_the_documents():
    row = _kb_settings(extra_metadata={})
    row.sync_source_id = uuid.uuid4()

    await save_loaded_versions(
        _kb_service_holding(row), _transactions([]), _kb_settings(), "s3_scheduled_loaded_files", {"a.txt": "v1"}
    )

    assert row.extra_metadata == {"s3_scheduled_loaded_files": {}}


@pytest.mark.asyncio
async def test_a_failed_save_rolls_back_only_itself_and_the_sync_goes_on():
    kb_service = _kb_service_holding(None)
    kb_service.repository.db.execute = AsyncMock(side_effect=RuntimeError("connection lost"))
    calls = []

    await save_loaded_versions(kb_service, _transactions(calls), _kb_settings(), "s3_scheduled_loaded_files", {"a.txt": "v1"})

    assert calls == ["commit", "rollback"]


def test_a_file_without_a_modified_date_is_always_loaded():
    versions = LoadedVersions({}, "key", stored_document_ids=["KB:1#a.txt"])
    versions.remember("a.txt", None)

    assert versions.needs_loading("a.txt", "KB:1#a.txt", None)


def test_a_file_loaded_by_another_sync_at_the_same_version_is_not_loaded_again():
    versions = LoadedVersions({}, "key", ["KB:1#a.txt"], loaded_by_another_sync={"a.txt": "v1"})

    assert not versions.needs_loading("a.txt", "KB:1#a.txt", "v1")
    assert versions.needs_loading("a.txt", "KB:1#a.txt", "v2")


@pytest.mark.asyncio
async def test_s3_sync_removes_the_old_text_of_a_file_emptied_in_the_bucket():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/prices.txt", "delivery costs 1.50")
    bucket.upload("docs/hours.txt", "open 8 to 6")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    bucket.upload("docs/prices.txt", "", modified_at=LATER_UPLOAD, etag='"v2"')
    result = await _run_s3_sync(kb, bucket)
    removed = list(kb.deleted)
    kb.forget_calls()
    await _run_s3_sync(kb, bucket)

    assert removed == [kb.id_of("docs/prices.txt")]
    assert result["files_deleted"] == 1
    assert set(kb.documents) == {kb.id_of("docs/hours.txt")}
    assert set(kb.extra_metadata["s3_scheduled_loaded_files"]) == {"docs/hours.txt"}
    assert kb.loaded == [] and kb.deleted == []


@pytest.mark.asyncio
async def test_sharepoint_sync_removes_the_old_text_of_a_file_emptied_in_the_folder():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    folder.upload("prices.txt", "delivery costs 1.50")
    folder.upload("hours.txt", "open 8 to 6")
    await _run_sharepoint_sync(kb, folder)
    kb.forget_calls()

    folder.upload("prices.txt", "", modified_at=LATER_UPLOAD, ctag="c2")
    result = await _run_sharepoint_sync(kb, folder)

    assert kb.deleted == [kb.id_of("docs/prices.txt")]
    assert result["files_deleted"] == 1
    assert set(kb.documents) == {kb.id_of("docs/hours.txt")}


@pytest.mark.asyncio
async def test_s3_sync_keeps_settings_saved_during_the_run_and_empties_the_record():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/hours.txt", "open 8 to 6")
    saved_during_run = _kb_settings(
        rag_config={"vector": {"enabled": True, "chunk_size": 800}}, extra_metadata={"processing_mode": "extract"}
    )
    saved_during_run.sync_source_id = uuid.uuid4()

    result = await _run_s3_sync(kb, bucket, saved_row=saved_during_run)

    assert saved_during_run.rag_config == {"vector": {"enabled": True, "chunk_size": 800}}
    assert saved_during_run.extra_metadata == {"processing_mode": "extract", "s3_scheduled_loaded_files": {}}
    assert saved_during_run.last_synced is not None
    assert saved_during_run.last_successful_sync == saved_during_run.last_synced
    assert result["kbs_failed"] == 0


@pytest.mark.asyncio
async def test_sharepoint_sync_saves_only_its_own_fields():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    folder.upload("hours.txt", "open 8 to 6")

    await _run_sharepoint_sync(kb, folder)

    assert set(kb.sync_fields) == {"last_synced", "last_file_date", "last_successful_sync"}
    assert kb.extra_metadata["sharepoint_scheduled_loaded_files"] == {"docs/hours.txt": f"{FIRST_UPLOAD}|11|c1"}


@pytest.mark.asyncio
async def test_saving_the_sync_result_keeps_what_was_saved_during_the_run():
    row = _kb_settings(extra_metadata={}, description="edited during the run")

    await save_loaded_versions(
        _kb_service_holding(row), _transactions([]), _kb_settings(description="before the run"),
        "s3_scheduled_loaded_files", {"a.txt": "v1"}, {"last_synced": "now"},
    )

    assert row.description == "edited during the run"
    assert row.last_synced == "now"
    assert row.extra_metadata == {"s3_scheduled_loaded_files": {"a.txt": "v1"}}


async def _save_form(kb_type, stored_metadata, form_metadata, form_source_id=SOURCE_ID):
    row = SimpleNamespace(
        type=kb_type, rag_config=VECTOR_CONFIG, sync_source_id=SOURCE_ID, urls=None, extra_metadata=stored_metadata
    )
    form = SimpleNamespace(
        type=kb_type, rag_config=VECTOR_CONFIG, sync_source_id=form_source_id, urls=None, extra_metadata=form_metadata
    )
    with patch.object(kb_batch_tasks, "_current_kb_row", AsyncMock(return_value=row)):
        await kb_batch_tasks.keep_loaded_files_on_save(MagicMock(), uuid.uuid4(), form)
    return form.extra_metadata


@pytest.mark.asyncio
@pytest.mark.parametrize("kb_type, key", [
    ("s3", "s3_scheduled_loaded_files"),
    ("sharepoint", "sharepoint_scheduled_loaded_files"),
])
async def test_a_form_opened_before_a_run_keeps_the_run_s_record_on_save(kb_type, key):
    saved = await _save_form(kb_type, {key: {"docs/a.txt": "v1"}}, {"processing_mode": "extract"})

    assert saved == {key: {"docs/a.txt": "v1"}, "processing_mode": "extract"}


@pytest.mark.asyncio
async def test_a_form_save_that_clears_the_documents_empties_the_run_s_record():
    saved = await _save_form("s3", {"s3_scheduled_loaded_files": {"docs/a.txt": "v1"}}, {}, form_source_id=uuid.uuid4())

    assert saved["s3_scheduled_loaded_files"] == {}


@pytest.mark.asyncio
async def test_s3_sync_removes_the_old_text_of_a_file_left_with_no_readable_text():
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/prices.txt", "delivery costs 1.50")
    await _run_s3_sync(kb, bucket)
    kb.forget_calls()

    bucket.upload("docs/prices.txt", " \n \n", modified_at=LATER_UPLOAD, etag='"v2"')
    result = await _run_s3_sync(kb, bucket)

    assert kb.deleted == [kb.id_of("docs/prices.txt")]
    assert kb.documents == {}
    assert result["files_deleted"] == 1
    assert any("prices.txt has no readable text" in error for error in result["errors"])


@pytest.mark.asyncio
async def test_sharepoint_sync_removes_the_old_text_of_a_file_left_with_no_readable_text():
    kb = _KnowledgeBase("sharepoint", urls=["https://acme.sharepoint.com/sites/help/Shared Documents/docs"])
    folder = _SharePointFolder()
    folder.upload("prices.txt", "delivery costs 1.50")
    await _run_sharepoint_sync(kb, folder)
    kb.forget_calls()

    folder.upload("prices.txt", " \n \n", modified_at=LATER_UPLOAD, ctag="c2")
    result = await _run_sharepoint_sync(kb, folder)

    assert kb.deleted == [kb.id_of("docs/prices.txt")]
    assert kb.documents == {}
    assert result["files_deleted"] == 1
    assert any("prices.txt has no readable text" in error for error in result["errors"])


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_answer, reason", [
    ({"vector": False}, "still in vector"),
    ({}, "no store answered"),
    (TimeoutError(), "TimeoutError"),
])
async def test_s3_sync_reports_old_text_of_an_emptied_file_it_could_not_remove(delete_answer, reason):
    kb, bucket = _KnowledgeBase("s3"), _Bucket()
    bucket.upload("docs/prices.txt", "delivery costs 1.50")
    await _run_s3_sync(kb, bucket)

    kb.delete_answer = delete_answer
    bucket.upload("docs/prices.txt", "", modified_at=LATER_UPLOAD, etag='"v2"')
    result = await _run_s3_sync(kb, bucket)

    assert result["files_deleted"] == 0
    assert any("Could not remove the old text" in error and reason in error for error in result["errors"])
    assert kb.id_of("docs/prices.txt") in kb.documents
