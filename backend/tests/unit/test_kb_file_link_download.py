"""A knowledge base file link is downloaded only from an allowed address (GEN-128)."""

import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpcore
import httpx
import pytest

from app.modules.data import manager as manager_module
from app.modules.data.load_result import FILE_LINK_NOT_ALLOWED, FileLinkNotAllowedError, indexing_outcome
from app.core.utils.web_scraping_utils import _is_blocked_ip
from app.modules.data.manager import (
    FILE_UNREADABLE_ERROR,
    AgentRAGServiceManager,
    _CheckedAddressBackend,
    _storage_endpoints,
)

KB_ID = "4b1f0c3e-2d9a-4e57-9c11-8a6f2b7d5e10"
PUBLIC_LINK = "https://files.example.com/9f3a-guide.txt?sig=abc"
PUBLIC_ADDRESS = "93.184.216.34"
METADATA_LINK = "http://169.254.169.254/latest/meta-data/iam/security-credentials/"
REAL_TRANSPORT = manager_module._checked_address_transport


def _file_kb(files):
    return SimpleNamespace(
        id=KB_ID, type="file", name="Acme guides", description="", content="", files=files, legra_finalize=False
    )


def _store():
    service = AsyncMock()
    service.get_document_ids = AsyncMock(return_value=[])
    service.add_document = AsyncMock(return_value={"vector": True})
    return service


class _Web(httpx.AsyncBaseTransport):
    """Answers files.example.com from the handler; any other host goes through the real checked transport."""

    def __init__(self, handler, requests):
        self._handler = handler
        self._requests = requests
        self._real = REAL_TRANSPORT()

    async def handle_async_request(self, request):
        self._requests.append(str(request.url))
        if request.url.host == "files.example.com":
            return self._handler(request)
        return await self._real.handle_async_request(request)


async def _load(files, service, handler=None, requests=None, store_links=frozenset()):
    """Index the files; with a handler, files.example.com answers from it."""
    manager = AgentRAGServiceManager()
    extractor = SimpleNamespace(extract=MagicMock(side_effect=lambda path: open(path).read()))
    requests = requests if requests is not None else []
    patches = [
        patch.object(manager, "get_service", new=AsyncMock(return_value=service)),
        patch.object(manager_module, "FileTextExtractor", new=lambda: extractor),
        patch.object(manager_module, "bulk_delete_documents", new=AsyncMock(return_value={})),
    ]
    if handler is not None:
        patches.append(
            patch.object(manager_module, "_checked_address_transport", new=lambda *_: _Web(handler, requests))
        )
    for p in patches:
        p.start()
    try:
        return await manager.load_knowledge_items([_file_kb(files)], action="update", store_links=store_links)
    finally:
        for p in patches:
            p.stop()


def _resolves_to(address):
    return lambda host, port, *args: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "link",
    [
        METADATA_LINK,
        "http://127.0.0.1:8000/api/health.txt",
        "http://10.0.0.5/notes.txt",
        "http://[::1]/notes.txt",
        "http://[64:ff9b::7f00:1]/notes.txt",
        "http://[64:ff9b::a9fe:a9fe]/latest/meta-data/",
        "http://[2002:7f00:1::]/notes.txt",
        "http://[::ffff:0:7f00:1]/notes.txt",
        "http://[::ffff:0:a9fe:a9fe]/latest/meta-data/",
        "http://[::ffff:0:a00:1]/notes.txt",
    ],
)
async def test_a_link_to_an_internal_address_is_not_downloaded_and_the_save_reports_it(link):
    service = _store()
    connect = AsyncMock()

    with patch.object(httpcore.AnyIOBackend, "connect_tcp", new=connect):
        results = await _load([link], service)

    connect.assert_not_awaited()
    service.add_document.assert_not_awaited()
    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED
    status, message = indexing_outcome(results)
    assert status == "error"
    assert FILE_LINK_NOT_ALLOWED in message


@pytest.mark.asyncio
async def test_an_s3_file_link_with_an_internal_address_is_not_downloaded():
    stored = {"file_url": METADATA_LINK, "storage_provider": "s3"}

    results = await _load([stored], _store())

    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


@pytest.mark.asyncio
async def test_a_host_name_that_resolves_to_an_internal_address_is_not_downloaded():
    connect = AsyncMock()

    with patch.object(manager_module.socket, "getaddrinfo", new=_resolves_to("169.254.169.254")), patch.object(
        httpcore.AnyIOBackend, "connect_tcp", new=connect
    ):
        results = await _load(["https://rebind.example.net/guide.txt"], _store())

    connect.assert_not_awaited()
    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


@pytest.mark.asyncio
async def test_the_connection_goes_to_the_address_that_was_checked():
    connect = AsyncMock(return_value="stream")

    with patch.object(manager_module.socket, "getaddrinfo", new=_resolves_to(PUBLIC_ADDRESS)), patch.object(
        httpcore.AnyIOBackend, "connect_tcp", new=connect
    ):
        stream = await _CheckedAddressBackend().connect_tcp("files.example.com", 443, timeout=5)

    assert stream == "stream"
    assert connect.await_args.args[:2] == (PUBLIC_ADDRESS, 443)


@pytest.mark.asyncio
async def test_a_host_with_one_internal_address_among_public_ones_is_refused():
    def mixed(host, port, *args):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port)),
        ]

    with patch.object(manager_module.socket, "getaddrinfo", new=mixed), pytest.raises(FileLinkNotAllowedError):
        await _CheckedAddressBackend().connect_tcp("files.example.com", 443)


@pytest.mark.asyncio
async def test_a_file_on_the_storage_host_downloads_as_before():
    service, requests = _store(), []
    stored = {"file_url": PUBLIC_LINK, "storage_provider": "s3", "original_file_name": "guide.txt"}

    results = await _load(
        [stored], service, handler=lambda r: httpx.Response(200, content=b"Acme guide text"), requests=requests
    )

    assert requests == [PUBLIC_LINK]
    assert service.add_document.await_args.args[1] == "Acme guide text"
    assert "error" not in results[0]


@pytest.mark.asyncio
async def test_a_redirect_to_an_allowed_address_is_followed():
    service, requests = _store(), []

    def answer(request):
        if request.url.path == "/old/guide.txt":
            return httpx.Response(301, headers={"Location": "/new/guide.txt"})
        return httpx.Response(200, content=b"Acme guide text")

    results = await _load(["http://files.example.com/old/guide.txt"], service, handler=answer, requests=requests)

    assert requests == ["http://files.example.com/old/guide.txt", "http://files.example.com/new/guide.txt"]
    assert service.add_document.await_args.args[1] == "Acme guide text"
    assert "error" not in results[0]


@pytest.mark.asyncio
async def test_a_redirect_to_an_internal_address_is_not_followed():
    service, requests = _store(), []
    connect = AsyncMock()

    def redirect(request):
        return httpx.Response(302, headers={"Location": METADATA_LINK})

    with patch.object(httpcore.AnyIOBackend, "connect_tcp", new=connect):
        results = await _load([PUBLIC_LINK], service, handler=redirect, requests=requests)

    connect.assert_not_awaited()
    service.add_document.assert_not_awaited()
    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


@pytest.mark.asyncio
async def test_a_redirect_to_a_non_web_address_is_not_followed():
    def redirect(request):
        return httpx.Response(302, headers={"Location": "file:///etc/passwd"})

    results = await _load([PUBLIC_LINK], _store(), handler=redirect)

    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


@pytest.mark.asyncio
async def test_a_redirect_loop_stops_and_the_file_is_reported_unreadable():
    requests = []

    def loop(request):
        return httpx.Response(302, headers={"Location": PUBLIC_LINK})

    results = await _load([PUBLIC_LINK], _store(), handler=loop, requests=requests)

    assert len(requests) == manager_module._FILE_LINK_MAX_REDIRECTS + 1
    assert results[0]["error"] == FILE_UNREADABLE_ERROR


STORE_ENDPOINT = "http://minio.internal:9000"
STORE_ADDRESS = "10.0.0.7"
STORE_LINK = "http://minio.internal:9000/genassist-bucket/kb/hours.txt?X-Amz-Signature=abc"


@pytest.fixture
def internal_store(monkeypatch):
    """A self-hosted S3-compatible store on an internal address, set up as the backend's storage endpoint."""
    monkeypatch.delenv("AWS_ENDPOINT_URL_S3", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setattr(manager_module.file_storage_settings, "AWS_S3_ENDPOINT_URL", STORE_ENDPOINT)
    monkeypatch.setattr(manager_module.socket, "getaddrinfo", _resolves_to(STORE_ADDRESS))


@pytest.mark.asyncio
async def test_a_link_the_server_built_for_a_stored_file_may_use_the_internal_store(internal_store):
    download = AsyncMock()
    stored = {"file_url": STORE_LINK, "storage_provider": "s3", "original_file_name": "hours.txt"}

    with patch.object(manager_module, "_download_checked_link", new=download):
        await _load([stored], _store(), store_links=frozenset({STORE_LINK}))

    assert download.await_args.kwargs["store"] == frozenset({("minio.internal", 9000)})


@pytest.mark.asyncio
async def test_a_stored_file_item_the_client_wrote_cannot_read_the_internal_store(internal_store):
    connect = AsyncMock()
    hand_built = {
        "file_url": "http://minio.internal:9000/genassist-bucket/tenants/other/kb/contract.txt",
        "storage_provider": "s3",
        "original_file_name": "contract.txt",
    }

    with patch.object(httpcore.AnyIOBackend, "connect_tcp", new=connect):
        results = await _load([hand_built], _store(), store_links=frozenset({STORE_LINK}))

    connect.assert_not_awaited()
    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


@pytest.mark.asyncio
async def test_a_store_link_that_redirects_is_not_followed(internal_store, tmp_path):
    requests = []

    def redirect(request):
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://minio.internal:9000/genassist-bucket/private.txt"})

    transport = httpx.MockTransport(redirect)
    with patch.object(manager_module, "_checked_address_transport", new=lambda *_: transport), pytest.raises(
        FileLinkNotAllowedError
    ):
        await manager_module._download_checked_link(STORE_LINK, str(tmp_path / "f"), store=_storage_endpoints())

    assert requests == [STORE_LINK]


@pytest.mark.asyncio
async def test_a_public_link_that_redirects_to_the_store_is_refused(internal_store):
    connect = AsyncMock()
    redirect = lambda request: httpx.Response(302, headers={"location": STORE_LINK})  # noqa: E731

    with patch.object(httpcore.AnyIOBackend, "connect_tcp", new=connect):
        results = await _load([PUBLIC_LINK], _store(), handler=redirect)

    connect.assert_not_awaited()
    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


@pytest.mark.asyncio
async def test_the_configured_store_connects_to_its_internal_address(internal_store):
    connect = AsyncMock(return_value="stream")
    backend = _CheckedAddressBackend(_storage_endpoints())

    with patch.object(httpcore.AnyIOBackend, "connect_tcp", new=connect):
        stream = await backend.connect_tcp("minio.internal", 9000)

    assert stream == "stream"
    assert connect.await_args.args[:2] == (STORE_ADDRESS, 9000)


@pytest.mark.asyncio
async def test_another_port_on_the_store_host_is_refused(internal_store):
    with pytest.raises(FileLinkNotAllowedError):
        await _CheckedAddressBackend(_storage_endpoints()).connect_tcp("minio.internal", 22)


@pytest.mark.asyncio
async def test_a_plain_link_to_the_configured_store_is_refused(internal_store):
    connect = AsyncMock()

    with patch.object(httpcore.AnyIOBackend, "connect_tcp", new=connect):
        results = await _load([STORE_LINK], _store())

    connect.assert_not_awaited()
    assert results[0]["error"] == FILE_LINK_NOT_ALLOWED


def test_the_endpoint_for_every_aws_service_is_not_treated_as_the_store(monkeypatch):
    monkeypatch.setattr(manager_module.file_storage_settings, "AWS_S3_ENDPOINT_URL", None)
    monkeypatch.delenv("AWS_ENDPOINT_URL_S3", raising=False)
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://emulator.internal:4566")

    assert _storage_endpoints() == frozenset()


def test_the_store_endpoint_is_read_from_boto3s_endpoint_variable(monkeypatch):
    monkeypatch.setattr(manager_module.file_storage_settings, "AWS_S3_ENDPOINT_URL", None)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "https://Store.Internal")

    assert _storage_endpoints() == frozenset({("store.internal", 443)})


def test_no_store_endpoint_is_allowed_when_none_is_set(monkeypatch):
    monkeypatch.setattr(manager_module.file_storage_settings, "AWS_S3_ENDPOINT_URL", None)
    monkeypatch.delenv("AWS_ENDPOINT_URL_S3", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)

    assert _storage_endpoints() == frozenset()


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::7f00:1",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b::a00:5",
        "64:ff9b:1::808:808",
        "::7f00:1",
        "2002:a9fe:a9fe::",
        "::ffff:0:7f00:1",
        "::ffff:0:a9fe:a9fe",
        "::ffff:0:a00:1",
    ],
)
def test_an_internal_ipv4_address_inside_ipv6_is_blocked(address):
    assert _is_blocked_ip(address)


# 6to4 (2002::/16) is left out: from Python 3.12.4 on it is never global, so it is always blocked
@pytest.mark.parametrize("address", ["64:ff9b::808:808", "::ffff:0:808:808", "2606:4700::1111", "8.8.8.8"])
def test_a_public_address_is_not_blocked(address):
    assert not _is_blocked_ip(address)


@pytest.mark.asyncio
async def test_only_links_built_from_a_stored_file_of_this_tenant_are_returned_as_store_links():
    from app.services.agent_knowledge_utils import populate_remote_file_metadata

    stored_id = "0d5e2a71-6c3b-4f8e-9a14-2b7c9e0f4d63"
    files = [
        {"file_id": stored_id, "file_url": "http://minio.internal:9000/other/contract.txt"},
        {"storage_provider": "s3", "file_url": "http://minio.internal:9000/hand-written.txt"},
        "https://files.example.com/plain.txt",
    ]
    file_manager = SimpleNamespace(
        get_file_by_id=AsyncMock(return_value=SimpleNamespace(storage_provider="s3")),
        get_file_url=AsyncMock(return_value=STORE_LINK),
    )

    store_links = await populate_remote_file_metadata(SimpleNamespace(files=files), file_manager)

    assert store_links == frozenset({STORE_LINK})
    assert files[0]["file_url"] == STORE_LINK
