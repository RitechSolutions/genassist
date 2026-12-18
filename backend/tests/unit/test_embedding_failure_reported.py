"""When the embedding service fails, the knowledge base says the embedding step failed."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.modules.data.config import AgentRAGConfig
from app.modules.data.load_result import EmbeddingFailedError, indexing_outcome, load_document
from app.modules.data.manager import AgentRAGServiceManager
from app.modules.data.providers.vector.chunking.base import Chunk
from app.modules.data.providers.vector.provider import VectorProvider
from app.modules.data.s3_sync_failures import failure_reason
from app.modules.data.service import AgentRAGService

KB_ID = "acme-kb"
CONTENT = "Acme opens at 9:00 on weekdays."
EMBEDDING_FAILED_MESSAGE = "1 of 1 documents could not be indexed: The content: the embedding step failed"


class OneChunkChunker:
    def chunk_text(self, text, metadata):
        return [Chunk(content=text, index=0, start_char=0, end_char=len(text), metadata=dict(metadata))]


class Embedder:
    """Gives an embedding per text, or fails the way the embedders do: an empty answer or an error."""

    def __init__(self, answers_nothing=False, error=None):
        self.answers_nothing = answers_nothing
        self.error = error

    async def embed_texts(self, texts):
        if self.error:
            raise self.error
        if self.answers_nothing:
            return []
        return [[0.1, 0.2, 0.3] for _ in texts]


class Store:
    replaces_existing_ids = True

    def __init__(self, write_fails=False):
        self.write_fails = write_fails
        self.written_ids = []

    async def add_vectors(self, ids, vectors, metadatas, contents):
        if self.write_fails:
            return False
        self.written_ids += ids
        return True

    async def delete_other_pieces(self, doc_id, kept_ids):
        return True


class OtherStore:
    name = "legra"

    async def add_document(self, doc_id, content, metadata):
        return True


def _vector_provider(embedder, store=None):
    provider = VectorProvider(SimpleNamespace(), KB_ID)
    provider.chunker, provider.embedder, provider.vector_db = OneChunkChunker(), embedder, store or Store()
    provider._initialized = True
    return provider


def _service(*providers):
    service = AgentRAGService(AgentRAGConfig(knowledge_base_id=KB_ID))
    service.data_provider = list(providers)
    service._initialized = True
    return service


async def _save_text_knowledge_base(service):
    kb = SimpleNamespace(id=KB_ID, type="text", name="Acme hours", description="", content=CONTENT, files=[])
    manager = AgentRAGServiceManager()
    with patch.object(manager, "get_service", new=AsyncMock(return_value=service)):
        return await manager.load_knowledge_items([kb], action="create")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "embedder",
    [Embedder(answers_nothing=True), Embedder(error=ConnectionError("embedding service unavailable"))],
    ids=["no embeddings back", "embedder raises"],
)
async def test_a_saved_knowledge_base_says_the_embedding_step_failed(embedder):
    results = await _save_text_knowledge_base(_service(_vector_provider(embedder)))

    assert indexing_outcome(results) == ("error", EMBEDDING_FAILED_MESSAGE)


@pytest.mark.asyncio
async def test_a_document_another_store_took_stays_indexed_with_the_usual_warning():
    service = _service(_vector_provider(Embedder(answers_nothing=True)), OtherStore())

    results = await _save_text_knowledge_base(service)

    assert indexing_outcome(results) == (
        "success_with_warnings",
        "The content was loaded but is missing from: vector",
    )


@pytest.mark.asyncio
async def test_a_store_that_fails_after_embedding_keeps_the_generic_reason():
    service = _service(_vector_provider(Embedder(), Store(write_fails=True)))

    results = await _save_text_knowledge_base(service)

    assert indexing_outcome(results) == (
        "error",
        "1 of 1 documents could not be indexed: The content was not loaded into the knowledge base (vector)",
    )


@pytest.mark.asyncio
async def test_a_sync_shows_the_embedding_step_failed_for_the_document():
    service = _service(_vector_provider(Embedder(answers_nothing=True)))

    async def add_document(kb, *args, **kwargs):
        return await service.add_document(*args, **kwargs)

    rag_manager = SimpleNamespace(add_document=add_document)

    with pytest.raises(EmbeddingFailedError) as raised:
        await load_document(rag_manager, SimpleNamespace(id=KB_ID), "KB:acme-kb#file_0:hours.md", CONTENT, {}, "hours.md")

    assert str(raised.value) == "the embedding step failed"
    assert failure_reason(raised.value) == "the embedding step failed"


@pytest.mark.asyncio
async def test_nothing_is_written_when_the_embedding_step_fails():
    store = Store()
    provider = _vector_provider(Embedder(answers_nothing=True), store)

    with pytest.raises(EmbeddingFailedError):
        await provider.add_document("KB:acme-kb#content", CONTENT, {})

    assert store.written_ids == []
