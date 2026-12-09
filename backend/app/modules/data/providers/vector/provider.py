"""
Vector Provider Implementation

Implements the BaseDataProvider interface for vector-based search using
chunking, embedding, and vector database components.
"""

import logging
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Union, cast
from .db import SearchResult as DBSearchResult
from ..base import BaseDataProvider
from ..models import KnowledgeSearchError, SearchResult, StoredDocument
from .stored_documents import joined_document, pieces_by_document
from .config import VectorConfig
from .embedding.base import BaseEmbedder
from .db.base import BaseVectorDB
from .chunking.base import BaseChunker

logger = logging.getLogger(__name__)

# Leftover pieces of a previous version are deleted in batches; pgvector uses one query parameter per id
LEFTOVER_DELETE_BATCH = 500


@dataclass
class _NewPieces:
    """A document's new pieces, embedded and ready to store."""

    ids: List[str]
    vectors: List[List[float]]
    metadatas: List[Dict[str, Any]]
    contents: List[str]


class VectorProvider(BaseDataProvider):
    """
    Orchestrates chunking, embedding, and vector database operations
    based on knowledge base configuration
    """
    name = "vector"
    embedder: BaseEmbedder
    vector_db: BaseVectorDB
    chunker: BaseChunker

    def __init__(
        self,
        config: VectorConfig,
        knowledge_base_id: str
    ):
        super().__init__(knowledge_base_id)
        self.config = config

    async def initialize(self) -> bool:
        """Initialize all components"""
        self.embedder = self.config.embedding.get()
        self.vector_db = self.config.vector_db.get()
        self.chunker = self.config.chunking.get()
        try:
            # Initialize embedder
            if not await self.embedder.initialize():
                logger.error("Failed to initialize embedder")
                return False

            # Initialize vector database
            if not await self.vector_db.initialize():
                logger.error("Failed to initialize vector database")
                return False

            # Create collection with the right dimension
            dimension = await self.embedder.get_dimension()
            if not await self.vector_db.create_collection(dimension):
                logger.error("Failed to create vector database collection")
                return False

            self._initialized = True
            logger.info("VectorProvider initialized successfully")
            return True

        except Exception as e:
            logger.error(f"Failed to initialize VectorProvider: {e}")
            return False

    async def add_document(
        self,
        doc_id: str,
        content: str,
        metadata: Union[Dict[str, Any], None] = None
    ) -> bool:
        """
        Add or replace a document; a stored version stays until the new one is embedded and written.

        Args:
            doc_id: Document identifier
            content: Document content
            metadata: Optional metadata

        Returns:
            Success status
        """
        try:
            if not self._initialized:
                if not await self.initialize():
                    return False

            if not content.strip():
                logger.warning(f"Empty content for document {doc_id}")
                return False

            # Add knowledge base ID to metadata
            if metadata is None:
                metadata = {}
            metadata["kb_id"] = self.knowledge_base_id
            metadata["doc_id"] = doc_id

            pieces = await self._embedded_pieces(doc_id, content, metadata)
            if pieces is None:
                return False
            return await self._store_pieces(doc_id, pieces)

        except Exception as e:
            logger.error(f"Failed to add document {doc_id}: {e}")
            return False

    async def _embedded_pieces(self, doc_id: str, content: str, metadata: Dict[str, Any]) -> Optional[_NewPieces]:
        """The new version's pieces with their embeddings, or None; nothing stored is touched here."""
        chunks = self.chunker.chunk_text(content, metadata)
        if not chunks:
            logger.warning(f"No chunks created for document {doc_id}")
            return None
        texts_to_embed = [chunk.embedding_text or chunk.content for chunk in chunks]
        embeddings = await self.embedder.embed_texts(texts_to_embed)
        if len(embeddings) != len(chunks):
            logger.error(f"Embedding count mismatch for document {doc_id}")
            return None
        return _NewPieces(
            ids=[f"{doc_id}_chunk_{chunk.index}" for chunk in chunks],
            vectors=embeddings,
            metadatas=[chunk.metadata for chunk in chunks],
            contents=[chunk.content for chunk in chunks],
        )

    async def _store_pieces(self, doc_id: str, pieces: _NewPieces) -> bool:
        replaces_in_place = getattr(self.vector_db, "replaces_existing_ids", False)
        if replaces_in_place:
            return await self._replace_in_place(doc_id, pieces)
        # A store that would keep a second copy of a rewritten id is cleared first, as before
        await self.delete_document(doc_id)
        return await self._write_pieces(doc_id, pieces)

    async def _replace_in_place(self, doc_id: str, pieces: _NewPieces) -> bool:
        """Writes over the stored pieces, then removes the stored pieces the new version no longer has."""
        stored_ids = await self.vector_db.get_all_ids({"doc_id": doc_id})
        if not await self._write_pieces(doc_id, pieces):
            return False
        new_ids = set(pieces.ids)
        leftover_ids = [piece_id for piece_id in stored_ids if piece_id not in new_ids]
        await self._delete_leftover_pieces(doc_id, leftover_ids)
        return True

    async def _delete_leftover_pieces(self, doc_id: str, leftover_ids: List[str]) -> None:
        for start in range(0, len(leftover_ids), LEFTOVER_DELETE_BATCH):
            batch = leftover_ids[start:start + LEFTOVER_DELETE_BATCH]
            if not await self.vector_db.delete_vectors(batch):
                logger.error(
                    f"{len(leftover_ids) - start} pieces of the previous version of document {doc_id} "
                    f"could not be removed; the next update removes them"
                )
                return

    async def _write_pieces(self, doc_id: str, pieces: _NewPieces) -> bool:
        success = await self.vector_db.add_vectors(
            ids=pieces.ids, vectors=pieces.vectors, metadatas=pieces.metadatas, contents=pieces.contents
        )
        if success:
            logger.debug(f"Added document {doc_id} with {len(pieces.ids)} chunks")
        else:
            logger.error(f"Failed to add document {doc_id} to vector database")
        return success

    async def delete_document(self, doc_id: str) -> bool:
        """
        Delete a document from the vector store

        Args:
            doc_id: Document identifier

        Returns:
            Success status
        """
        try:
            if not self._initialized:
                if not await self.initialize():
                    return False

            # Use conditional delete by metadata for efficiency
            # This avoids the parameter limit issue with large documents
            filter_dict = {"doc_id": doc_id}
            success = await self.vector_db.delete_vectors_by_metadata(filter_dict)

            if success:
                logger.info(f"Deleted document {doc_id} from vector store")
            return success

        except Exception as e:
            logger.error(f"Failed to delete document {doc_id}: {e}")
            return False

    async def delete_by_metadata(self, filter_dict: Dict[str, Any]) -> bool:
        """
        Delete vectors by metadata filters (bulk delete).

        This is used by GDPR purge flows to remove all embeddings for a
        conversation/chat without needing to enumerate document IDs.
        """
        try:
            if not self._initialized:
                if not await self.initialize():
                    return False
            return await self.vector_db.delete_vectors_by_metadata(filter_dict)
        except Exception as e:
            logger.error(f"Failed to delete vectors by metadata {filter_dict}: {e}")
            return False

    async def search(
        self,
        query: str,
        limit: int = 5,
        filter_dict: Union[Dict[str, Any], None] = None,
        **kwargs
    ) -> List[SearchResult]:
        """
        Search the vector store

        Args:
            query: Search query
            limit: Maximum number of results
            filter_dict: Optional metadata filters

        Returns:
            List of search results
        """
        if not self._initialized:
            if not await self.initialize():
                raise KnowledgeSearchError("the embedding model or the vector database could not be started")

        if not query.strip():
            return []

        # Add knowledge base filter if not provided
        if filter_dict is None:
            filter_dict = {}
        if self.knowledge_base_id and "kb_id" not in filter_dict:
            filter_dict["kb_id"] = self.knowledge_base_id

        # Generate query embedding
        query_embedding = await self.embedder.embed_query(query)
        if not query_embedding:
            raise KnowledgeSearchError("the embedding model returned no vector for the query")

        # Search vector database
        search_results = await self.vector_db.search(
            query_vector=query_embedding,
            # Get more results to consolidate chunks
            limit=limit * 3,
            filter_dict=filter_dict,
        )

        # Group results by document and consolidate chunks
        doc_results = self._consolidate_chunks(search_results, limit)

        # Convert to SearchResult format
        formatted_results = []
        for doc_result in doc_results:
            search_result = SearchResult(
                id=doc_result["doc_id"],
                content=doc_result["content"],
                metadata=doc_result["metadata"],
                score=doc_result["score"],
                source="vector",
                chunk_count=doc_result["chunk_count"]
            )
            formatted_results.append(search_result)

        return formatted_results

    async def get_document_ids(self, kb_id: Union[str, None] = None) -> List[str]:
        """
        Get all document IDs for the knowledge base

        Args:
            kb_id: Knowledge base ID (uses instance kb_id if not provided)

        Returns:
            List of document IDs
        """
        try:
            if not self._initialized:
                if not await self.initialize():
                    return []

            # Use provided kb_id or fall back to instance kb_id
            filter_kb_id = kb_id or self.knowledge_base_id
            if not filter_kb_id:
                logger.warning("No knowledge base ID provided")
                return []

            # Get all IDs with knowledge base filter
            all_ids = await self.vector_db.get_all_ids({"kb_id": filter_kb_id})

            # Extract unique document IDs (remove chunk suffixes)
            doc_ids = set()
            for chunk_id in all_ids:
                if "_chunk_" in chunk_id:
                    doc_id = chunk_id.split("_chunk_")[0]
                    doc_ids.add(doc_id)
                else:
                    doc_ids.add(chunk_id)

            return list(doc_ids)

        except Exception as e:
            logger.error(f"Failed to get document IDs: {e}")
            return []

    async def get_documents(self, kb_id: Union[str, None] = None) -> List[StoredDocument]:
        """Every stored document of the knowledge base, its pieces joined in reading order"""
        piece_ids = await self._piece_ids(kb_id)
        documents = []
        for doc_id, ids in pieces_by_document(piece_ids).items():
            pieces = await self.vector_db.get_by_ids(ids)
            if pieces:
                documents.append(joined_document(doc_id, pieces))
        return documents

    async def get_stored_document_ids(self, kb_id: Union[str, None] = None) -> List[str]:
        """Ids of the stored documents, grouped from their pieces the way get_documents groups them"""
        return list(pieces_by_document(await self._piece_ids(kb_id)))

    async def _piece_ids(self, kb_id: Union[str, None] = None) -> List[str]:
        """Ids of every stored piece of the knowledge base; none when the store or the id is missing"""
        if not self._initialized and not await self.initialize():
            return []
        filter_kb_id = kb_id or self.knowledge_base_id
        if not filter_kb_id:
            return []
        return await self.vector_db.get_all_ids({"kb_id": filter_kb_id})

    def _consolidate_chunks(self, search_results: List[DBSearchResult], limit: int) -> List[Dict[str, Any]]:
        """
        Consolidate search results by document, combining chunks

        Args:
            search_results: List of search results
            limit: Maximum number of documents to return

        Returns:
            List of consolidated document results
        """
        doc_groups: Dict[str, Dict[str, Any]] = {}

        # Group chunks by document ID
        for result in search_results:
            doc_id = result.metadata.get("doc_id", "unknown")

            if doc_id not in doc_groups:
                doc_groups[doc_id] = {
                    "chunks": [],
                    "best_score": result.score,
                    "metadata": {k: v for k, v in result.metadata.items()
                                 if k not in ["chunk_index", "chunk_id", "start_char", "end_char"]}
                }

            chunks_list = cast(List[Dict[str, Any]],
                               doc_groups[doc_id]["chunks"])
            chunks_list.append({
                "content": result.content,
                "score": result.score,
                "chunk_index": result.metadata.get("chunk_index", 0)
            })

            # Update best score
            current_best = cast(float, doc_groups[doc_id]["best_score"])
            if result.score > current_best:
                doc_groups[doc_id]["best_score"] = result.score

        # Consolidate and sort
        consolidated_results = []
        for doc_id, data in doc_groups.items():
            # Sort chunks by index
            chunks_data = cast(List[Dict[str, Any]], data["chunks"])
            sorted_chunks = sorted(chunks_data, key=lambda x: x["chunk_index"])

            # Combine content
            combined_content = "\n".join(
                [chunk["content"] for chunk in sorted_chunks])

            consolidated_results.append({
                "doc_id": doc_id,
                "content": combined_content,
                "metadata": data["metadata"],
                "score": data["best_score"],
                "chunk_count": len(sorted_chunks)
            })

        # Sort by score and limit
        consolidated_results.sort(key=lambda x: x["score"], reverse=True)
        return consolidated_results[:limit]

    def close(self):
        """Close database connections"""
        if self.vector_db:
            self.vector_db.close()

    def get_stats(self) -> Dict[str, Any]:
        """Get statistics about the vector provider"""
        return {
            "provider_type": "vector",
            "knowledge_base_id": self.knowledge_base_id,
            "initialized": self._initialized
        }
