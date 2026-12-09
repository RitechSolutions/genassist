"""An article's stored version stays searchable until its new version is embedded and written."""

from types import SimpleNamespace

import pytest

from app.modules.data.providers.vector import provider as provider_module
from app.modules.data.providers.vector.chunking.base import Chunk
from app.modules.data.providers.vector.db.chroma import ChromaVectorDB
from app.modules.data.providers.vector.db.faiss import FaissVectorDB
from app.modules.data.providers.vector.db.pgvector import PgVectorDB
from app.modules.data.providers.vector.provider import VectorProvider

DOC_ID = "KB:acme#article_7"
OLD_VERSION = "Acme opens at 9:00.\n\nAcme closes at 17:00.\n\nAcme is closed on Sundays."
NEW_VERSION = "Acme opens at 8:00.\n\nAcme closes at 18:00."


class ParagraphChunker:
    def chunk_text(self, text, metadata):
        paragraphs = text.split("\n\n")
        return [
            Chunk(content=paragraph, index=index, start_char=0, end_char=len(paragraph), metadata=dict(metadata))
            for index, paragraph in enumerate(paragraphs)
        ]


class Embedder:
    def __init__(self):
        self.error = None

    async def embed_texts(self, texts):
        if self.error:
            raise self.error
        return [[0.1, 0.2, 0.3] for _ in texts]


class InPlaceStore:
    """Replaces a stored id when it is written again, all or nothing, like pgvector."""

    replaces_existing_ids = True

    def __init__(self):
        self.pieces = {}
        self.write_fails = False
        self.delete_fails = False
        self.deleted_batches = []

    async def add_vectors(self, ids, vectors, metadatas, contents):
        if self.write_fails:
            return False
        for piece_id, metadata, content in zip(ids, metadatas, contents):
            self.pieces[piece_id] = (metadata["doc_id"], content)
        return True

    async def get_all_ids(self, filter_dict=None):
        return [piece_id for piece_id, (doc_id, _) in self.pieces.items() if doc_id == filter_dict["doc_id"]]

    async def delete_vectors(self, ids):
        self.deleted_batches.append(list(ids))
        if self.delete_fails:
            return False
        for piece_id in ids:
            self.pieces.pop(piece_id, None)
        return True

    async def delete_vectors_by_metadata(self, filter_dict):
        self.pieces = {key: value for key, value in self.pieces.items() if value[0] != filter_dict["doc_id"]}
        return True

    def text_of(self, doc_id):
        ordered = sorted(
            (int(piece_id.rsplit("_chunk_", 1)[1]), content)
            for piece_id, (owner, content) in self.pieces.items() if owner == doc_id
        )
        return "\n\n".join(content for _, content in ordered)


class SecondCopyStore:
    """Keeps a second copy when an id is written again, like FAISS."""

    def __init__(self):
        self.pieces = []

    async def add_vectors(self, ids, vectors, metadatas, contents):
        self.pieces += [(metadata["doc_id"], content) for metadata, content in zip(metadatas, contents)]
        return True

    async def delete_vectors_by_metadata(self, filter_dict):
        self.pieces = [piece for piece in self.pieces if piece[0] != filter_dict["doc_id"]]
        return True

    def text_of(self, doc_id):
        return "\n\n".join(content for owner, content in self.pieces if owner == doc_id)


def _provider(store, embedder=None):
    provider = VectorProvider(SimpleNamespace(), "acme")
    provider.chunker, provider.embedder, provider.vector_db = ParagraphChunker(), embedder or Embedder(), store
    provider._initialized = True
    return provider


async def _stored_with_old_version(store):
    embedder = Embedder()
    provider = _provider(store, embedder)
    assert await provider.add_document(DOC_ID, OLD_VERSION, {}) is True
    return provider, embedder


@pytest.mark.asyncio
@pytest.mark.parametrize("store_kind", [InPlaceStore, SecondCopyStore], ids=["replaces in place", "keeps a second copy"])
async def test_the_old_version_stays_when_the_embedding_service_fails(store_kind):
    store = store_kind()
    provider, embedder = await _stored_with_old_version(store)
    embedder.error = ConnectionError("embedding service unavailable")

    assert await provider.add_document(DOC_ID, NEW_VERSION, {}) is False

    assert store.text_of(DOC_ID) == OLD_VERSION


@pytest.mark.asyncio
async def test_the_old_version_stays_when_writing_the_new_one_fails():
    store = InPlaceStore()
    provider, _ = await _stored_with_old_version(store)
    store.write_fails = True

    assert await provider.add_document(DOC_ID, NEW_VERSION, {}) is False

    assert store.text_of(DOC_ID) == OLD_VERSION
    assert store.deleted_batches == []


@pytest.mark.asyncio
@pytest.mark.parametrize("store_kind", [InPlaceStore, SecondCopyStore], ids=["replaces in place", "keeps a second copy"])
async def test_a_shorter_new_version_replaces_the_old_one_completely(store_kind):
    store = store_kind()
    provider, _ = await _stored_with_old_version(store)

    assert await provider.add_document(DOC_ID, NEW_VERSION, {}) is True

    assert store.text_of(DOC_ID) == NEW_VERSION


@pytest.mark.asyncio
async def test_other_documents_are_left_alone():
    store = InPlaceStore()
    provider, _ = await _stored_with_old_version(store)
    assert await provider.add_document("KB:acme#article_8", "Globex delivers on Mondays.", {}) is True

    assert await provider.add_document(DOC_ID, NEW_VERSION, {}) is True

    assert store.text_of("KB:acme#article_8") == "Globex delivers on Mondays."


@pytest.mark.asyncio
async def test_leftover_pieces_are_removed_in_batches():
    store = InPlaceStore()
    long_version = "\n\n".join(f"Acme note {number}." for number in range(1200))
    provider = _provider(store)
    assert await provider.add_document(DOC_ID, long_version, {}) is True

    assert await provider.add_document(DOC_ID, "Acme notes were merged.", {}) is True

    assert [len(batch) for batch in store.deleted_batches] == [500, 500, 199]
    assert store.text_of(DOC_ID) == "Acme notes were merged."


@pytest.mark.asyncio
async def test_when_leftovers_cannot_be_removed_the_new_version_is_still_stored_and_the_failure_logged(caplog):
    store = InPlaceStore()
    provider, _ = await _stored_with_old_version(store)
    store.delete_fails = True

    assert await provider.add_document(DOC_ID, NEW_VERSION, {}) is True

    assert store.text_of(DOC_ID).startswith(NEW_VERSION)
    assert "1 pieces of the previous version of document KB:acme#article_7 could not be removed" in caplog.text


def test_only_pgvector_rewrites_stored_ids_in_place():
    assert PgVectorDB.replaces_existing_ids is True
    # Chroma's upsert merges metadata, so a rewritten piece would keep keys the new version dropped
    assert ChromaVectorDB.replaces_existing_ids is False
    assert FaissVectorDB.replaces_existing_ids is False


def test_batches_stay_within_the_database_parameter_limit():
    assert provider_module.LEFTOVER_DELETE_BATCH <= 1000
