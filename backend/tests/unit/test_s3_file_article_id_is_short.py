"""A file kept on S3 gets a short article id with no download link; a local file keeps its id."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.modules.data import manager as manager_module
from app.modules.data.manager import AgentRAGServiceManager
from app.schemas.test_suite import MAX_ARTICLE_NAME_LENGTH

KB_ID = "4b1f0c3e-2d9a-4e57-9c11-8a6f2b7d5e10"
FILE_ID = "7d2e9a41-5c3b-4f08-b6e1-0a9c8d7f6e52"
SIGNED_LINK = (
    "https://acme-bucket.s3.amazonaws.com/agents_config/uploads/9f3a1c2e-guide.txt"
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIAEXAMPLE%2F20261217%2Fus-east-1%2Fs3%2Faws4_request"
    f"&X-Amz-Date=20261217T120000Z&X-Amz-Expires=3600&X-Amz-SignedHeaders=host&X-Amz-Signature={'a' * 64}"
)
LOCAL_PATH = "/data/uploads/acme-guide.txt"


def _file_kb(files):
    return SimpleNamespace(
        id=KB_ID, type="file", name="Acme guides", description="", content="", files=files, legra_finalize=False
    )


async def _stored_ids(files):
    """Index the files, each read as the same text; the article ids the store was given and the file reader."""
    service = AsyncMock()
    service.get_document_ids = AsyncMock(return_value=[])
    service.add_document = AsyncMock(return_value={"vector": True})
    manager = AgentRAGServiceManager()
    read = AsyncMock(return_value="Acme guide text")
    with patch.object(manager, "get_service", new=AsyncMock(return_value=service)), patch.object(
        manager, "_file_text", new=read
    ), patch.object(manager_module, "FileTextExtractor", new=MagicMock()), patch.object(
        manager_module, "bulk_delete_documents", new=AsyncMock(return_value={})
    ):
        results = await manager.load_knowledge_items([_file_kb(files)], action="update")
    assert all("error" not in result for result in results)
    return [call.args[0] for call in service.add_document.await_args_list], read


@pytest.mark.asyncio
async def test_a_file_on_s3_is_named_by_its_record_not_its_download_link():
    stored = {"file_url": SIGNED_LINK, "file_id": FILE_ID, "storage_provider": "s3", "original_file_name": "guide.txt"}

    ids, _ = await _stored_ids([stored])

    assert ids == [f"KB:{KB_ID}#file_0:{FILE_ID}"]
    assert len(ids[0]) <= MAX_ARTICLE_NAME_LENGTH
    assert "X-Amz" not in ids[0] and "https://" not in ids[0]


@pytest.mark.asyncio
async def test_a_file_on_s3_is_still_read_from_its_download_link():
    stored = {"file_url": SIGNED_LINK, "file_id": FILE_ID, "storage_provider": "s3", "original_file_name": "guide.txt"}

    _, read = await _stored_ids([stored])

    assert read.await_args.args[0] == SIGNED_LINK


@pytest.mark.asyncio
async def test_a_file_on_s3_without_a_record_is_named_by_its_stored_file_name():
    stored = {"file_url": SIGNED_LINK, "storage_provider": "s3", "original_file_name": "guide.txt"}

    ids, _ = await _stored_ids([stored])

    assert ids == [f"KB:{KB_ID}#file_0:9f3a1c2e-guide.txt"]


@pytest.mark.asyncio
async def test_a_local_file_keeps_the_same_id_as_before():
    stored = {"file_path": LOCAL_PATH, "file_id": FILE_ID, "storage_provider": "local", "original_file_name": "guide.txt"}

    ids, _ = await _stored_ids([stored])

    assert ids == [f"KB:{KB_ID}#file_0:{LOCAL_PATH}"]


@pytest.mark.asyncio
async def test_a_file_given_as_a_link_keeps_the_same_id_as_before():
    link = "https://files.example.com/acme-guide.txt"

    ids, _ = await _stored_ids([link])

    assert ids == [f"KB:{KB_ID}#file_0:{link}"]
