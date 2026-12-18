"""
AgentRAGService Manager - Tenant-aware singleton for efficient service management

This module provides a tenant-aware singleton manager that creates and caches AgentRAGService
instances per knowledge base, ensuring tenant isolation while avoiding repeated initialization
and connection overhead.
"""

import asyncio
import contextvars
import functools
import logging
import os
import socket
import tempfile
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import boto3
import httpcore
import httpx
from botocore import UNSIGNED
from botocore.config import Config

from app.core.config.settings import file_storage_settings
from app.core.utils.web_scraping_utils import _is_blocked_ip
from app.db.models import StorageProvider
from app.modules.data.utils import FileTextExtractor
from app.modules.data.utils.file_extractor import reads_extension
from app.schemas.agent_knowledge import KBBase, KBRead

from .load_result import EmbeddingFailedError, FileLinkNotAllowedError, FileTooLargeToReadError, has_text
from .providers import KnowledgeSearchError, SearchResult
from .providers.models import StoredDocument
from .service import AgentRAGService, search_failure_reason
from .utils.doc import bulk_delete_documents, format_search_results

logger = logging.getLogger(__name__)

# Knowledge base files are read off the request loop, two at a time, so saves cannot stack up large reads
_FILE_READERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kb-file-reader")
_FILE_LINK_TIMEOUT = 30.0  # seconds
_FILE_LINK_MAX_REDIRECTS = 5

ARTICLE_SYNC_KB_TYPES = ("zendesk", "salesforce")
FILE_SYNC_KB_TYPES = ("s3", "sharepoint", "smb_share_folder", "azure_blob", "google_bucket")
SYNC_OWNED_KB_TYPES = ARTICLE_SYNC_KB_TYPES + FILE_SYNC_KB_TYPES
SAVE_INDEXED_KB_TYPES = ("text", "file", "url")
STORES_UNAVAILABLE_ERROR = "the embedding model or the document store could not be started"
LOAD_FAILED_ERROR = "the documents could not be loaded"
FILE_NOT_STORED_ERROR = "the file has no stored path or link"
FILE_UNREADABLE_ERROR = "the file could not be read"
NO_TEXT_ERROR = "no readable text"
UNSUPPORTED_FILE_TYPE_ERROR = "file type not supported"


EMBEDDING_STORAGE_FIELDS = ("type", "model_name", "model_id", "max_length", "normalize_embeddings")
LEGRA_STORAGE_FIELDS = (
    "enabled", "embedding_model", "min_sents", "max_sents", "min_sent_length", "n_neighbors", "metric",
    "cluster_resolution", "working_dir",
)
LIGHTRAG_STORAGE_FIELDS = (
    "enabled", "working_dir", "embedding_func_name", "llm_model_func_name", "chunk_token_size",
    "chunk_overlap_token_size", "vector_storage", "vector_db_storage_cls_kwargs",
)


def _pick(section: Optional[Dict[str, Any]], fields: tuple) -> Optional[Dict[str, Any]]:
    return {field: section.get(field) for field in fields} if section else None


def _vector_storage_setup(vector: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Vector settings that decide what is stored and where; pgvector always uses the tenant database."""
    if not vector:
        return None
    database = vector["vector_db"]
    uses_own_server = database["type"] != "pgvector"
    database_fields = ("type", "collection_name") + (("host", "port", "persist_directory") if uses_own_server else ())
    return {
        "enabled": vector["enabled"],
        "chunking": vector["chunking"],
        "embedding": _pick(vector["embedding"], EMBEDDING_STORAGE_FIELDS),
        "vector_db": _pick(database, database_fields),
    }


def _stored_content_setup(rag_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The settings a KB's stored documents depend on; settings only used when searching are left out."""
    setup = AgentRAGService.from_kb_config("", rag_config).config.model_dump()
    return {
        "vector": _vector_storage_setup(setup.get("vector_config")),
        "legra": _pick(setup.get("legra_config"), LEGRA_STORAGE_FIELDS),
        "lightrag": _pick(setup.get("lightrag_config"), LIGHTRAG_STORAGE_FIELDS),
    }


def _rag_config_changed(stored: Optional[Dict[str, Any]], incoming: Dict[str, Any]) -> bool:
    """True when the saved settings change what the KB stores; unreadable settings count as unchanged."""
    try:
        return _stored_content_setup(stored) != _stored_content_setup(incoming)
    except Exception:
        return False


def _first_url(urls: Optional[List[str]]) -> Optional[str]:
    return urls[0] if urls else None


def _file_sync_source_changed(current: KBRead, incoming: KBBase) -> bool:
    """True when a save points a file-synced KB at another data source or SharePoint site."""
    source_changed = incoming.sync_source_id is not None and current.sync_source_id != incoming.sync_source_id
    site_given = incoming.type == "sharepoint" and incoming.urls is not None
    site_changed = site_given and _first_url(current.urls) != _first_url(incoming.urls)
    return source_changed or site_changed


def save_load_action(current: KBRead, incoming: KBBase) -> str:
    """Return "clear" when a save makes a synced KB's documents outdated, otherwise "update"."""
    if incoming.type not in SYNC_OWNED_KB_TYPES:
        return "update"
    type_changed = current.type != incoming.type
    rag_config_changed = incoming.rag_config is not None and _rag_config_changed(current.rag_config, incoming.rag_config)
    file_sync_inputs_changed = incoming.type in FILE_SYNC_KB_TYPES and (
        rag_config_changed or _file_sync_source_changed(current, incoming)
    )
    return "clear" if type_changed or file_sync_inputs_changed else "update"


def _named(entry: Dict[str, Any], name: Optional[str]) -> Dict[str, Any]:
    """The load result with the name the user knows the document by, when there is one."""
    return {**entry, "name": name} if name else entry


def _not_indexed(document_id: str, reason: str, name: Optional[str] = None) -> Dict[str, Any]:
    """The load result of a document that was not stored, with the reason in plain words."""
    return _named({"id": document_id, "result": {}, "error": reason}, name)


def _is_web_link(location: str) -> bool:
    return location.startswith("http://") or location.startswith("https://")


def _stored_location(file_item: Any) -> tuple[Optional[str], bool]:
    """Where a file of a knowledge base is kept and whether it is a link to download; None when not stored."""
    if isinstance(file_item, str):
        return file_item, _is_web_link(file_item)
    if not isinstance(file_item, dict):
        return None, False
    default_provider = file_storage_settings.FILE_MANAGER_PROVIDER or StorageProvider.LOCAL
    provider = file_item.get("storage_provider") or default_provider
    file_url = file_item.get("file_url")
    is_stored_remotely = provider == StorageProvider.S3 and bool(file_url) and _is_web_link(file_url)
    if is_stored_remotely:
        return file_url, True
    if provider == "local" and file_item.get("file_path"):
        return file_item["file_path"], False
    return None, False


def _endpoint_of(url: Optional[str]) -> frozenset[tuple[str, int]]:
    """Host and port a link connects to; empty when it names none."""
    parsed = urllib.parse.urlparse(url or "")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return frozenset()
    return frozenset({(parsed.hostname, port)}) if parsed.hostname else frozenset()


@functools.cache
def _storage_endpoints() -> frozenset[tuple[str, int]]:
    """Host and port of the S3 endpoint boto3 builds file links with, resolved once from boto3's own settings."""
    try:
        # Own session and unsigned, so it shares no boto3 state and looks up no credentials
        client = boto3.session.Session().client(
            "s3", region_name=file_storage_settings.AWS_REGION or None, config=Config(signature_version=UNSIGNED)
        )
    except Exception as e:
        # No store is known then, so no link gets the store's exception
        logger.warning(f"No S3 storage endpoint, boto3 settings are invalid: {e}")
        return frozenset()
    return _endpoint_of(client.meta.endpoint_url)


def _file_key(file_item: Any, location: Optional[str], is_web_link: bool) -> str:
    """The part of a file's article id that names the file; an uploaded file kept behind a download link is named by its record, not the link."""
    is_uploaded_link = isinstance(file_item, dict) and is_web_link
    if not is_uploaded_link:
        return location or ""
    # Split by hand: a malformed link must fail only when it is read, not while its id is built
    stored_name = (location or "").split("?", 1)[0].rsplit("/", 1)[-1]
    return str(file_item.get("file_id") or stored_name)


def _file_name(file_item: Any, location: Optional[str]) -> Optional[str]:
    """The name the file was uploaded with, else the name it is stored under."""
    original_name = file_item.get("original_file_name") if isinstance(file_item, dict) else None
    return original_name or os.path.basename(urllib.parse.urlparse(location or "").path) or None


def _service_setup(kb_id: str, rag_config: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The full setup a KB's service is built from; None when the settings cannot be read."""
    try:
        return AgentRAGService.from_kb_config(kb_id, rag_config).config.model_dump()
    except Exception:
        return None


class AgentRAGServiceManager:
    """
    Tenant-aware singleton manager for AgentRAGService instances.

    This manager:
    1. Creates and caches service instances per knowledge base
    2. Provides tenant isolation - each tenant gets their own cache
    3. Reuses connections to avoid overhead
    4. Provides simplified API for common operations
    5. Handles initialization and cleanup
    """

    def __init__(self):
        self._services: Dict[str, AgentRAGService] = {}
        self._service_setups: Dict[str, Optional[Dict[str, Any]]] = {}
        self._initialization_locks: Dict[str, asyncio.Lock] = {}
        self._lock = asyncio.Lock()
        logger.info("AgentRAGServiceManager initialized")

    def _cached_service_is_current(self, kb_id: str, requested_setup: Optional[Dict[str, Any]]) -> bool:
        """True when the cached service is ready and was built from the settings the KB has now."""
        service = self._services.get(kb_id)
        if not service or not service.is_initialized():
            return False
        settings_unreadable = requested_setup is None
        return settings_unreadable or self._service_setups.get(kb_id) == requested_setup

    async def get_service(self, kb_obj: KBRead) -> Optional[AgentRAGService]:
        """
        Get or create an AgentRAGService for a knowledge base

        Args:
            kb_obj: Knowledge base object with rag_config
            kb_id: Optional KB ID override

        Returns:
            AgentRAGService instance or None if creation fails
        """
        kb_id = str(kb_obj.id)
        # Each process keeps its own cache, so a settings change saved elsewhere is caught here.
        requested_setup = _service_setup(kb_id, kb_obj.rag_config)

        if self._cached_service_is_current(kb_id, requested_setup):
            return self._services[kb_id]
        if kb_id in self._services:
            logger.warning(f"Rebuilding service for KB {kb_id}: it is not initialized or its settings changed")
            await self._remove_service(kb_id)

        # Ensure we have a lock for this KB
        if kb_id not in self._initialization_locks:
            self._initialization_locks[kb_id] = asyncio.Lock()

        # Use lock to prevent concurrent initialization
        async with self._initialization_locks[kb_id]:
            # Double-check pattern - service might have been created while waiting
            if self._cached_service_is_current(kb_id, requested_setup):
                return self._services[kb_id]

            try:
                # Create service
                service = AgentRAGService.from_kb_config(
                    kb_id, kb_obj.rag_config)
                if not service:
                    logger.error(
                        f"Failed to create AgentRAGService for KB {kb_id}")
                    return None

                # Initialize service
                success = await service.initialize()
                if not success:
                    logger.error(
                        f"Failed to initialize AgentRAGService for KB {kb_id}")
                    return None

                # Cache the service
                self._services[kb_id] = service
                self._service_setups[kb_id] = requested_setup
                logger.info(
                    f"[AgentRAGServiceManager] Created and cached AgentRAGService for KB {kb_id}")
                return service

            except Exception as e:
                logger.error(
                    f"Error creating AgentRAGService for KB {kb_id}: {e}")
                return None

    async def add_document(
        self,
        kb_obj: KBRead,
        doc_id: str,
        content: str,
        metadata: Dict[str, Any] = None,
        legra_finalize: bool = False,
    ) -> Dict[str, bool]:
        """
        Add a document to a knowledge base

        Args:
            kb_obj: Knowledge base object
            doc_id: Document identifier
            content: Document content
            metadata: Document metadata
            legra_finalize: Whether to finalize LEGRA

        Returns:
            Dictionary with provider results
        """
        service = await self.get_service(kb_obj)
        if not service:
            logger.error(f"Could not get service for KB {kb_obj.id}")
            return {}

        return await service.add_document(doc_id, content, metadata, legra_finalize)

    async def delete_document(self, kb_obj: KBRead, doc_id: str) -> Dict[str, bool]:
        """
        Delete a document from a knowledge base

        Args:
            kb_obj: Knowledge base object
            doc_id: Document identifier

        Returns:
            Dictionary with provider results
        """
        service = await self.get_service(kb_obj)
        if not service:
            logger.error(f"Could not get service for KB {kb_obj.id}")
            return {}

        return await service.delete_document(doc_id)

    async def clear_documents(self, kb_obj: KBRead) -> None:
        """Delete every document of a knowledge base from the stores its settings point to."""
        try:
            service = await self.get_service(kb_obj)
            if not service:
                logger.warning(f"Could not get service for KB {kb_obj.id}")
                return
            delete_result = await service.delete_by_metadata({"kb_id": str(kb_obj.id)})
            # Stores without a bulk delete (such as LEGRA) still list their documents.
            remaining_ids = await service.get_document_ids()
            if remaining_ids:
                await bulk_delete_documents(service, remaining_ids)
            logger.info(f"Cleared documents of KB {kb_obj.id}: {delete_result}, {len(remaining_ids)} removed one by one")
        except Exception as e:
            logger.error(f"Failed to clear documents of KB {kb_obj.id}: {e}")

    async def _search_knowledge_base(self, kb_obj: KBRead, query: str, limit: int) -> List[SearchResult]:
        """Search one knowledge base; raises KnowledgeSearchError when it cannot be searched."""
        service = await self.get_service(kb_obj)
        if not service:
            raise KnowledgeSearchError(
                "its search could not be started (embedding model or document store unavailable)"
            )
        return await service.search(query, limit)

    async def search(
        self,
        kb_objects: List[KBRead],
        query: str,
        limit: int = 5,
        format_results: bool = False,
        force_limit: bool = False,
    ) -> List[SearchResult] | str:
        """
        Search across multiple knowledge bases

        Args:
            kb_objects: List of knowledge base objects
            query: Search query
            limit: Maximum results
            format_results: Whether to format as string

        Returns:
            Search results or formatted string

        Raises:
            KnowledgeSearchError: part of the search failed; its results hold what the rest found
        """
        all_results = []
        failures: List[str] = []
        error_types: List[str] = []

        for kb_obj in kb_objects:
            try:
                all_results.extend(await self._search_knowledge_base(kb_obj, query, limit))
            except KnowledgeSearchError as e:
                all_results.extend(e.results)
                failures.append(f'Search failed for knowledge base "{kb_obj.name}": {e}')
                error_types.extend(e.error_types or [type(e).__name__])
            except Exception as e:
                failures.append(f'Search failed for knowledge base "{kb_obj.name}": {search_failure_reason(e)}')
                error_types.append(type(e).__name__)

        # Sort by score and limit
        all_results.sort(key=lambda x: x.score, reverse=True)
        final_results = all_results[:limit]

        if failures:
            raise KnowledgeSearchError("; ".join(failures), results=final_results, error_types=error_types)

        if format_results:
            return format_search_results(final_results, include_metadata=False)

        return final_results

    async def get_document_ids(self, kb_obj: KBRead) -> List[str]:
        """
        Get document IDs for a knowledge base

        Args:
            kb_obj: Knowledge base object

        Returns:
            List of document IDs
        """
        service = await self.get_service(kb_obj)
        if not service:
            return []

        return await service.get_document_ids()

    async def get_documents(self, kb_obj: KBRead) -> List[StoredDocument]:
        """Every stored document of a knowledge base with its text"""
        service = await self.get_service(kb_obj)
        if not service:
            return []
        return await service.get_documents()

    async def get_stored_document_ids(self, kb_obj: KBRead) -> List[str]:
        """Ids of the stored documents of a knowledge base whose text can be read back"""
        service = await self.get_service(kb_obj)
        if not service:
            return []
        return await service.get_stored_document_ids()

    async def finalize_legra(self, kb_obj: KBRead) -> bool:
        """
        Finalize LEGRA for a knowledge base

        Args:
            kb_obj: Knowledge base object

        Returns:
            Success status
        """
        service = await self.get_service(kb_obj)
        if not service:
            return False

        if service.has_legra_provider():
            return await service.finalize_legra()
        else:
            logger.warning(f"No LEGRA provider for KB {kb_obj.id}")
            return False

    async def load_knowledge_items(
        self, knowledge_items: List[KBRead], action: str, store_links: frozenset[str] = frozenset()
    ) -> List[Dict[str, Any]]:
        """
        Load multiple knowledge items efficiently

        Args:
            knowledge_items: List of knowledge base items
            store_links: file links the server built from stored files; only these may use the storage endpoint

        Returns:
            List of processing results
        """
        results = []

        # Initialize the file text extractor
        extractor = FileTextExtractor()

        # Group by KB for efficient processing
        kb_groups = {}
        for item in knowledge_items:
            kb_id = str(item.id)
            if kb_id not in kb_groups:
                kb_groups[kb_id] = []
            kb_groups[kb_id].append(item)

        for kb_id, items in kb_groups.items():
            if not items:
                continue

            # Use first item to get service
            representative_item = items[0]

            # Leave synced KBs untouched because their sync tasks own their documents.
            kb_type = getattr(representative_item, "type", "")
            if kb_type in SYNC_OWNED_KB_TYPES:
                logger.info(
                    f"Skipping generic RAG load for {kb_type} KB {kb_id}; "
                    "handled by its sync task"
                )
                continue

            service = await self.get_service(representative_item)

            if not service:
                logger.warning(f"Could not get service for KB {kb_id}")
                results.append(_not_indexed(f"KB:{kb_id}", STORES_UNAVAILABLE_ERROR))
                continue

            if action == "update":
                # Get all existing document IDs from RAG storage and delete them
                existing_ids = await service.get_document_ids()
                if existing_ids:
                    delete_result: dict = await bulk_delete_documents(service, existing_ids)
                    logger.debug(
                        f"KB document deletion results: {delete_result}")

            for item in items:
                try:
                    for document in await self._item_documents(kb_id, item, extractor, store_links):
                        results.append(await self._store_document(service, kb_id, item, document))
                except Exception as e:
                    logger.error(f"Error loading item {item.id}: {e}")
                    results.append(_not_indexed(f"KB:{kb_id}", LOAD_FAILED_ERROR))

        return results

    async def _item_documents(
        self, kb_id: str, item: Any, extractor: FileTextExtractor, store_links: frozenset[str] = frozenset()
    ) -> List[Dict[str, Any]]:
        """The documents of a knowledge base item: one per file, otherwise its content."""
        has_files = getattr(item, "type", "") == "file" and bool(getattr(item, "files", None))
        if has_files:
            return [
                await self._file_document(kb_id, position, file_item, extractor, store_links)
                for position, file_item in enumerate(item.files)
            ]
        if getattr(item, "type", "") == "url":
            from app.core.utils.bi_utils import set_url_content_if_has_rag

            await set_url_content_if_has_rag(item)
        return [{"id": f"KB:{kb_id}#content", "content": getattr(item, "content", "")}]

    async def _file_document(
        self,
        kb_id: str,
        position: int,
        file_item: Any,
        extractor: FileTextExtractor,
        store_links: frozenset[str] = frozenset(),
    ) -> Dict[str, Any]:
        """A file as a document to store, or as a not-indexed entry when it cannot be read."""
        location, is_web_link = _stored_location(file_item)
        name = _file_name(file_item, location)
        document_id = f"KB:{kb_id}#file_{position}:{_file_key(file_item, location, is_web_link)}"
        if not location:
            logger.warning(f"File item {position} missing file_path or url: {file_item}")
            return _not_indexed(document_id, FILE_NOT_STORED_ERROR, name)
        try:
            suffix = self._reading_suffix(location, is_web_link, name)
            # Only a link the server built for a stored file may use the configured store, which can be internal
            is_store_link = is_web_link and location in store_links
            store = await _internal_store(location) if is_store_link else frozenset()
            content = await self._file_text(location, is_web_link, extractor, suffix, store)
        except (FileTooLargeToReadError, FileLinkNotAllowedError) as e:
            logger.warning(f"File {_without_query(location)} not read: {e}")
            return _not_indexed(document_id, str(e), name)
        except Exception as e:
            logger.error(f"Error extracting file {_without_query(location)}: {e}")
            return _not_indexed(document_id, FILE_UNREADABLE_ERROR, name)
        is_unsupported_type = not has_text(content) and not reads_extension(suffix)
        if is_unsupported_type:
            return _not_indexed(document_id, UNSUPPORTED_FILE_TYPE_ERROR, name)
        return {"id": document_id, "name": name, "content": content}

    def _reading_suffix(self, location: str, is_web_link: bool, name: Optional[str]) -> str:
        """The extension the reader goes by: the stored path's; for a link, the uploaded name's when it has a reader."""
        if not is_web_link:
            return os.path.splitext(location)[1]
        name_suffix = os.path.splitext(name or "")[1]
        if reads_extension(name_suffix):
            return name_suffix
        # A stored file's link has no extension, so the uploaded name's is the last resort
        return self._url_to_suffix(location) or name_suffix

    async def _file_text(
        self,
        location: str,
        is_web_link: bool,
        extractor: FileTextExtractor,
        suffix: str,
        store: frozenset[tuple[str, int]] = frozenset(),
    ) -> str:
        """The text of a stored file, read in a reader thread; a linked file is downloaded first."""
        if is_web_link:
            return await self._download_url_to_temp_file(
                location, extractor, delete_file=True, suffix=suffix, store=store
            )
        return await _read_off_loop(extractor, location)

    async def _store_document(
        self, service: AgentRAGService, kb_id: str, item: Any, document: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Add a document to the stores; returns its load result, or why it was not indexed."""
        if document.get("error"):
            return document
        document_id, name = document["id"], document.get("name")
        if not has_text(document["content"]):
            return _not_indexed(document_id, NO_TEXT_ERROR, name)
        metadata = {
            "name": name or getattr(item, "name", ""),
            "description": getattr(item, "description", ""),
            "id": document_id,
            "kb_id": kb_id,
        }
        try:
            result = await service.add_document(
                document_id, document["content"], metadata, legra_finalize=getattr(item, "legra_finalize", False)
            )
        except EmbeddingFailedError as e:
            return _not_indexed(document_id, str(e), name)
        return _named({"id": document_id, "result": result}, name)

    async def _remove_service(self, kb_id: str):
        """Remove a service from cache"""
        if kb_id in self._services:
            del self._services[kb_id]
        self._service_setups.pop(kb_id, None)
        if kb_id in self._initialization_locks:
            del self._initialization_locks[kb_id]

    async def cleanup_service(self, kb_id: str):
        """
        Clean up a specific service (useful when KB is deleted)

        Args:
            kb_id: Knowledge base ID
        """
        async with self._lock:
            await self._remove_service(str(kb_id))
            logger.info(f"Cleaned up service for KB {kb_id}")

    async def cleanup_all(self):
        """Clean up all services"""
        async with self._lock:
            self._services.clear()
            self._service_setups.clear()
            self._initialization_locks.clear()
            logger.info("Cleaned up all AgentRAGService instances")

    def get_stats(self) -> Dict[str, Any]:
        """Get statistics about cached services"""
        return {
            "total_services": len(self._services),
            "initialized_services": sum(
                1 for s in self._services.values() if s.is_initialized()
            ),
            "service_ids": list(self._services.keys()),
        }

    def _url_to_suffix(self, url: str) -> str:
        """Return a file suffix from URL path (e.g. .html, .pdf) for temp file extraction."""
        last_segment = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]
        return os.path.splitext(last_segment)[1]

    async def _download_url_to_temp_file(
        self,
        url: str,
        extractor: FileTextExtractor,
        delete_file: bool = False,
        suffix: Optional[str] = None,
        store: frozenset[tuple[str, int]] = frozenset(),
    ) -> str:
        """Download a URL to a temporary file, extract its content, and optionally delete it."""

        tmp_path: str | None = None
        if suffix is None:
            suffix = self._url_to_suffix(url)
        try:
            # Always create a non-deleting temp file so downstream extractors
            # can safely reopen it on all platforms.
            with tempfile.NamedTemporaryFile(
                delete=False,
                suffix=suffix,
            ) as tmp:
                tmp_path = tmp.name
            await _download_checked_link(url, tmp_path, store=store)

            return await _read_off_loop(extractor, tmp_path)
        finally:
            if delete_file and tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass


class _CheckedAddressBackend(httpcore.AsyncNetworkBackend):
    """Connects only to an address that passed the check: the name is resolved once, here, and that address is used.

    Checking a name and then letting the client resolve it again would let a host answer a public
    address to the check and an internal one to the connect. TLS still checks the certificate
    against the host name, since httpcore passes the name, not the address, to the TLS handshake.
    The configured storage endpoint (exact host and port) is the one place allowed on an internal address.
    """

    def __init__(self, store: frozenset[tuple[str, int]] = frozenset()) -> None:
        self._backend = httpcore.AnyIOBackend()
        self._store = store

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        last_error: Optional[Exception] = None
        is_store = (host.lower(), port) in self._store
        for address in await _checked_addresses(host, port, check=not is_store):
            try:
                return await self._backend.connect_tcp(
                    address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except httpcore.ConnectError as e:
                last_error = e
        raise last_error or httpcore.ConnectError(f"Could not connect to {host!r}")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise FileLinkNotAllowedError()

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


async def _resolved_addresses(host: str, port: int) -> List[str]:
    """The addresses a host resolves to, looked up off the event loop."""
    loop = asyncio.get_running_loop()
    try:
        results = await loop.run_in_executor(None, socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise httpcore.ConnectError(f"DNS resolution failed for {host!r}: {e}") from e
    return list(dict.fromkeys(sockaddr[0] for *_, sockaddr in results))


async def _internal_store(link: str) -> frozenset[tuple[str, int]]:
    """The store a server-built link is on, if that store is internal; a public one needs no exception."""
    # The first call loads botocore's endpoint data, so it runs off the event loop
    store = _endpoint_of(link) & await asyncio.to_thread(_storage_endpoints)
    for host, port in store:
        if any(_is_blocked_ip(address) for address in await _resolved_addresses(host, port)):
            return store
    return frozenset()


async def _checked_addresses(host: str, port: int, check: bool = True) -> List[str]:
    """The addresses a host resolves to; refused when any of them is internal or otherwise blocked."""
    addresses = await _resolved_addresses(host, port)
    blocked = [address for address in addresses if check and _is_blocked_ip(address)]
    if blocked or not addresses:
        logger.warning(f"Refused to download a file link from {host!r}: resolves to blocked address {blocked}")
        raise FileLinkNotAllowedError()
    return addresses


def _checked_address_transport(store: frozenset[tuple[str, int]] = frozenset()) -> httpx.AsyncHTTPTransport:
    """An httpx transport that connects only to checked addresses and ignores proxy settings from the environment."""
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    # httpx (pinned in requirements-main.txt) takes no network backend, so its connection pool is built with ours
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(), network_backend=_CheckedAddressBackend(store)
    )
    return transport


async def _download_checked_link(url: str, path: str, store: frozenset[tuple[str, int]] = frozenset()) -> None:
    """Download a file link to a path; every address it or its redirects connect to is checked first."""
    current_url = url
    async with httpx.AsyncClient(
        transport=_checked_address_transport(store), timeout=_FILE_LINK_TIMEOUT, follow_redirects=False, trust_env=False
    ) as client:
        for _ in range(_FILE_LINK_MAX_REDIRECTS + 1):
            if urllib.parse.urlparse(current_url).scheme not in ("http", "https"):
                logger.warning(f"Refused to download file link {_without_query(current_url)}: not http or https")
                raise FileLinkNotAllowedError()
            async with client.stream("GET", current_url) as response:
                if response.is_redirect and store:
                    # A store link does not redirect; a hop could reuse the store's open connection unchecked
                    logger.warning(f"Refused a redirect from storage link {_without_query(current_url)}")
                    raise FileLinkNotAllowedError()
                if response.is_redirect:
                    current_url = urllib.parse.urljoin(current_url, response.headers["location"])
                    continue
                response.raise_for_status()
                with open(path, "wb") as f:
                    async for chunk in response.aiter_bytes():
                        await asyncio.to_thread(f.write, chunk)
                return
    raise httpx.TooManyRedirects(f"More than {_FILE_LINK_MAX_REDIRECTS} redirects", request=None)


async def _read_off_loop(extractor: FileTextExtractor, path: str) -> str:
    """The file's text, read in the knowledge base's own reader threads."""
    read = functools.partial(contextvars.copy_context().run, extractor.extract, path=path)
    return await asyncio.get_running_loop().run_in_executor(_FILE_READERS, read)


def _without_query(location: str) -> str:
    """The file location without its query, which for a signed storage link holds the signature."""
    return location.split("?", 1)[0]
