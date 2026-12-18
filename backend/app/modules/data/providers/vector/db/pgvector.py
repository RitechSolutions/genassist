"""
pgvector vector database implementation
"""

import logging
import json
from typing import List, Dict, Any, Optional
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from app.db.multi_tenant_session import multi_tenant_manager
from app.core.tenant_scope import get_tenant_context

from .base import BaseVectorDB, VectorDBConfig, SearchResult

logger = logging.getLogger(__name__)


class PgVectorDB(BaseVectorDB):
    """pgvector vector database provider using PostgreSQL"""

    # add_vectors writes in one transaction with ON CONFLICT (id) DO UPDATE
    replaces_existing_ids = True

    def __init__(self, config: VectorDBConfig):
        super().__init__(config)
        self.engine: Optional[AsyncEngine] = None
        self.base_collection_name: str = config.collection_name.replace('-', '_').replace('.', '_')
        self.table_name: Optional[str] = None  # Will be set when dimension is known
        self.dimension: Optional[int] = None
    
    def _get_table_name(self, dimension: int) -> str:
        """Generate table name based on collection name and dimension"""
        # Include dimension in table name to ensure each model gets its own table
        sanitized_name = self.base_collection_name
        return f"vector_store_{sanitized_name}_dim{dimension}"

    async def initialize(self) -> bool:
        """Initialize the pgvector connection"""
        try:
            # Get tenant context for multi-tenant support
            tenant_id = get_tenant_context()

            # Get the database engine for the current tenant
            self.engine = multi_tenant_manager.get_tenant_engine(tenant_id)

            # Ensure pgvector extension is enabled
            async with self.engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

            logger.info(f"Initialized pgvector connection for tenant: {tenant_id}")
            return True

        except Exception as e:
            logger.error(f"Failed to initialize pgvector: {e}")
            return False

    async def _table_exists(self, table_name: str) -> bool:
        """Check if a table exists"""
        try:
            if not self.engine:
                return False
            
            async with self.engine.begin() as conn:
                check_sql = text("""
                    SELECT EXISTS (
                        SELECT FROM pg_class 
                        WHERE relname = left(lower(:table_name), 63)
                        AND relkind = 'r'
                    )
                """)
                result = await conn.execute(
                    check_sql,
                    {"table_name": table_name}
                )
                return result.scalar() or False
        except Exception as e:
            logger.debug(f"Could not check if table exists: {e}")
            return False

    async def create_collection(self, dimension: int) -> bool:
        """
        Create a new collection (table) with dimension-specific table name.
        
        The table name includes the dimension, so each model automatically gets
        its own table. If the table doesn't exist, it will be created.
        This approach is scalable and prevents dimension conflicts.
        """
        try:
            if not self.engine:
                if not await self.initialize():
                    return False

            # Set dimension and generate dimension-specific table name
            self.dimension = dimension
            self.table_name = self._get_table_name(dimension)
            
            # Check if table already exists
            table_exists = await self._table_exists(self.table_name)
            
            if table_exists:
                logger.info(f"Table {self.table_name} already exists, reusing it")
                return True

            # Create table with vector column
            # Table name includes dimension to ensure uniqueness per model
            create_table_sql = f"""
            CREATE TABLE {self.table_name} (
                id TEXT PRIMARY KEY,
                embedding vector({dimension}),
                content TEXT NOT NULL,
                metadata JSONB DEFAULT '{{}}'::jsonb,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """

            # Create index based on distance metric
            if not self.engine:
                return False
            async with self.engine.begin() as conn:  # type: ignore[union-attr]
                await conn.execute(text(create_table_sql))

                # Create index for efficient vector search
                # For cosine similarity, we use the <=> operator
                # For L2 distance, we use the <-> operator
                if self.config.distance_metric == "cosine":
                    # Cosine distance index
                    index_sql = f"""
                    CREATE INDEX IF NOT EXISTS {self.table_name}_embedding_idx
                    ON {self.table_name}
                    USING ivfflat (embedding vector_cosine_ops)
                    WITH (lists = 100)
                    """
                elif self.config.distance_metric == "euclidean":
                    # L2 distance index
                    index_sql = f"""
                    CREATE INDEX IF NOT EXISTS {self.table_name}_embedding_idx
                    ON {self.table_name}
                    USING ivfflat (embedding vector_l2_ops)
                    WITH (lists = 100)
                    """
                else:  # dot_product
                    # Inner product index
                    index_sql = f"""
                    CREATE INDEX IF NOT EXISTS {self.table_name}_embedding_idx
                    ON {self.table_name}
                    USING ivfflat (embedding vector_ip_ops)
                    WITH (lists = 100)
                    """

                await conn.execute(text(index_sql))

                # Create GIN index on metadata for efficient filtering
                metadata_index_sql = f"""
                CREATE INDEX IF NOT EXISTS {self.table_name}_metadata_idx
                ON {self.table_name}
                USING GIN (metadata)
                """
                await conn.execute(text(metadata_index_sql))

            logger.info(f"Created/accessed pgvector table: {self.table_name}")
            return True

        except Exception as e:
            logger.error(f"Failed to create pgvector collection: {e}")
            return False

    async def delete_collection(self) -> bool:
        """Delete the collection (table)"""
        try:
            if not self.engine:
                return True  # Nothing to delete

            if not self.table_name:
                logger.warning("No table name set, nothing to delete")
                return True

            async with self.engine.begin() as conn:
                # Quote the identifier via the dialect's preparer instead of raw
                # interpolation to avoid SQL identifier injection.
                quoted_table = self.engine.dialect.identifier_preparer.quote(self.table_name)
                await conn.execute(text(f"DROP TABLE IF EXISTS {quoted_table}"))

            logger.info(f"Deleted pgvector table: {self.table_name}")
            self.table_name = None
            self.dimension = None
            return True

        except Exception as e:
            logger.error(f"Failed to delete pgvector collection: {e}")
            return False

    async def add_vectors(
        self,
        ids: List[str],
        vectors: List[List[float]],
        metadatas: List[Dict[str, Any]],
        contents: List[str]
    ) -> bool:
        """Add vectors to the collection"""
        try:
            if not self.engine:
                logger.error("Engine not initialized")
                return False

            if not self.table_name or self.dimension is None:
                logger.error("Collection not initialized. Call create_collection() first.")
                return False

            # Validate vector dimensions
            if not vectors:
                logger.warning("No vectors provided")
                return True

            # Validate all vectors have the correct dimension
            for i, vector in enumerate(vectors):
                if len(vector) != self.dimension:
                    error_msg = (
                        f"Vector dimension mismatch at index {i}: "
                        f"expected {self.dimension}, got {len(vector)}. "
                        f"Table {self.table_name} expects dimension {self.dimension}."
                    )
                    logger.error(error_msg)
                    raise ValueError(error_msg)

            # Prepare data for batch insert
            async with self.engine.begin() as conn:
                for doc_id, vector, metadata, content in zip(ids, vectors, metadatas, contents):
                    # Sanitize content to ensure it is valid UTF-8 for PostgreSQL.
                    # In particular, asyncpg/PostgreSQL reject strings containing the NULL byte (\x00).
                    if content is not None:
                        # Remove any NULL bytes that might have come from upstream extractors.
                        if "\x00" in content:
                            logger.warning(
                                "Detected NULL byte in document content for id %s; stripping it "
                                "before inserting into pgvector.",
                                doc_id,
                            )
                            content = content.replace("\x00", "")

                    # Convert vector to PostgreSQL array format
                    vector_str = "[" + ",".join(map(str, vector)) + "]"
                    metadata_json = json.dumps(metadata)

                    # Use CAST() function instead of :: syntax to avoid asyncpg parameter binding issues
                    insert_sql = text(f"""
                        INSERT INTO {self.table_name} (id, embedding, content, metadata)
                        SELECT
                            :id,
                            CAST(:embedding_array AS vector),
                            :content,
                            CAST(:metadata_json AS jsonb)
                        ON CONFLICT (id) DO UPDATE SET
                            embedding = EXCLUDED.embedding,
                            content = EXCLUDED.content,
                            metadata = EXCLUDED.metadata
                    """)

                    await conn.execute(
                        insert_sql,
                        {
                            "id": doc_id,
                            "embedding_array": vector_str,
                            "content": content,
                            "metadata_json": metadata_json
                        }
                    )

            logger.info(f"Added {len(ids)} vectors to pgvector table")
            return True

        except Exception as e:
            logger.error(f"Failed to add vectors to pgvector: {e}")
            return False

    async def delete_vectors(self, ids: List[str]) -> bool:
        """Delete vectors by IDs"""
        try:
            if not self.engine:
                logger.error("Engine not initialized")
                return False

            if not ids:
                return True

            async with self.engine.begin() as conn:
                # Use parameterized query for safety
                placeholders = ",".join([f":id_{i}" for i in range(len(ids))])
                delete_sql = text(f"""
                    DELETE FROM {self.table_name}
                    WHERE id IN ({placeholders})
                """)

                params = {f"id_{i}": doc_id for i, doc_id in enumerate(ids)}
                await conn.execute(delete_sql, params)

            logger.info(f"Deleted {len(ids)} vectors from pgvector table")
            return True

        except Exception as e:
            logger.error(f"Failed to delete vectors from pgvector: {e}")
            return False

    async def delete_other_pieces(self, doc_id: str, kept_ids: List[str]) -> bool:
        """Delete the document's pieces whose ids are not in kept_ids, in one statement."""
        try:
            if not self.engine or not self.table_name:
                logger.error("Collection not initialized. Call create_collection() first.")
                return False

            async with self.engine.begin() as conn:
                delete_sql = text(f"""
                    DELETE FROM {self.table_name}
                    WHERE metadata->>'doc_id' = :doc_id
                    AND NOT (id = ANY(:kept_ids))
                """)
                result = await conn.execute(delete_sql, {"doc_id": doc_id, "kept_ids": list(kept_ids)})

            logger.debug(f"Deleted {result.rowcount} pieces of the previous version of document {doc_id}")
            return True

        except Exception as e:
            logger.error(f"Failed to delete previous pieces of document {doc_id} from pgvector: {e}")
            return False

    async def delete_vectors_by_metadata(self, filter_dict: Dict[str, Any]) -> bool:
        """
        Delete vectors by metadata filters (efficient for bulk operations)
        
        Args:
            filter_dict: Dictionary of metadata field-value pairs to filter by
            
        Returns:
            Success status
        """
        try:
            if not self.engine:
                logger.error("Engine not initialized")
                return False

            if not self.table_name:
                logger.error("Collection not initialized. Call create_collection() first.")
                return False

            if not filter_dict:
                logger.warning("No metadata filters provided for deletion")
                return True

            async with self.engine.begin() as conn:
                # Build WHERE clause for metadata filtering
                where_conditions = []
                params = {}
                
                for key, value in filter_dict.items():
                    param_key = f"filter_{key}"
                    where_conditions.append(f"metadata->>'{key}' = :{param_key}")
                    params[param_key] = str(value)

                if not where_conditions:
                    logger.warning("No valid filter conditions generated")
                    return True

                where_clause = " AND ".join(where_conditions)
                delete_sql = text(f"""
                    DELETE FROM {self.table_name}
                    WHERE {where_clause}
                """)

                result = await conn.execute(delete_sql, params)
                deleted_count = result.rowcount

            logger.info(f"Deleted {deleted_count} vectors from pgvector table using metadata filters: {filter_dict}")
            return True

        except Exception as e:
            logger.error(f"Failed to delete vectors by metadata from pgvector: {e}")
            return False

    async def search(
        self,
        query_vector: List[float],
        limit: int = 5,
        filter_dict: Optional[Dict[str, Any]] = None
    ) -> List[SearchResult]:
        """Search for similar vectors"""
        if not self.engine:
            raise RuntimeError("The vector database connection is not initialized")

        if not self.table_name or self.dimension is None:
            raise RuntimeError("The vector collection is not initialized")

        # Validate query vector dimension
        if len(query_vector) != self.dimension:
            error_msg = (
                f"Query vector dimension mismatch: "
                f"expected {self.dimension}, got {len(query_vector)}. "
                f"Table {self.table_name} expects dimension {self.dimension}."
            )
            raise ValueError(error_msg)

        # Convert query vector to PostgreSQL array format
        vector_str = "[" + ",".join(map(str, query_vector)) + "]"

        # Build WHERE clause for metadata filtering
        where_clause = ""
        params = {"query_vector": vector_str, "limit": limit}

        if filter_dict:
            # Containment uses the metadata GIN index; filter values match metadata stored as strings
            params["metadata_filter"] = json.dumps({key: str(value) for key, value in filter_dict.items()})
            where_clause = "WHERE metadata @> CAST(:metadata_filter AS jsonb)"

        # Build query based on distance metric
        # Use CAST() instead of :: syntax to avoid asyncpg parameter binding issues
        if self.config.distance_metric == "cosine":
            # Cosine distance (<=> operator)
            distance_expr = "embedding <=> CAST(:query_vector AS vector)"
        elif self.config.distance_metric == "euclidean":
            # L2 distance (<-> operator)
            distance_expr = "embedding <-> CAST(:query_vector AS vector)"
        else:  # dot_product
            # Inner product (negative for similarity, since lower is better)
            distance_expr = "embedding <#> CAST(:query_vector AS vector)"

        search_sql = text(self._search_statement(distance_expr, where_clause))

        async with self.engine.begin() as conn:
            db_result = await conn.execute(search_sql, params)
            rows = db_result.fetchall()

        # Convert to SearchResult objects
        search_results = []
        for row in rows:
            search_result = SearchResult(
                id=row.id,
                content=row.content,
                metadata=json.loads(row.metadata) if isinstance(row.metadata, str) else row.metadata,
                score=None,  # Will be calculated from distance
                distance=float(row.distance)
            )
            search_results.append(search_result)

        return search_results

    def _search_statement(self, distance_expr: str, where_clause: str) -> str:
        """The search query; a filtered search ranks every matching row exactly instead of going through the vector index."""
        if not where_clause:
            return f"""
            SELECT id, content, metadata, {distance_expr} as distance
            FROM {self.table_name}
            ORDER BY {distance_expr}
            LIMIT :limit
        """
        # OFFSET 0 keeps the inner query separate, so the outer ORDER BY cannot be served by the vector index
        return f"""
            SELECT id, content, metadata, distance
            FROM (
                SELECT id, content, metadata, {distance_expr} as distance
                FROM {self.table_name}
                {where_clause}
                OFFSET 0
            ) matching
            ORDER BY distance
            LIMIT :limit
        """

    async def get_by_ids(self, ids: List[str]) -> List[SearchResult]:
        """Get vectors by their IDs"""
        try:
            if not self.engine:
                logger.error("Engine not initialized")
                return []

            if not self.table_name:
                logger.error("Collection not initialized. Call create_collection() first.")
                return []

            if not ids:
                return []

            async with self.engine.begin() as conn:
                placeholders = ",".join([f":id_{i}" for i in range(len(ids))])
                select_sql = text(f"""
                    SELECT id, content, metadata
                    FROM {self.table_name}
                    WHERE id IN ({placeholders})
                """)

                params = {f"id_{i}": doc_id for i, doc_id in enumerate(ids)}
                db_result = await conn.execute(select_sql, params)
                rows = db_result.fetchall()

            # Convert to SearchResult objects
            search_results = []
            for row in rows:
                search_result = SearchResult(
                    id=row.id,
                    content=row.content,
                    metadata=json.loads(row.metadata) if isinstance(row.metadata, str) else row.metadata,
                    score=1.0,  # No distance for direct retrieval
                    distance=0.0
                )
                search_results.append(search_result)

            return search_results

        except Exception as e:
            logger.error(f"Failed to get vectors by IDs from pgvector: {e}")
            return []

    async def get_all_ids(self, filter_dict: Optional[Dict[str, Any]] = None) -> List[str]:
        """Get all document IDs in the collection"""
        try:
            if not self.engine:
                logger.error("Engine not initialized")
                return []

            if not self.table_name:
                logger.error("Collection not initialized. Call create_collection() first.")
                return []

            where_clause = ""
            params = {}

            if filter_dict:
                filter_conditions = []
                for i, (key, value) in enumerate(filter_dict.items()):
                    param_key = f"filter_{i}"
                    filter_conditions.append(f"metadata->>'{key}' = :{param_key}")
                    params[param_key] = str(value)

                if filter_conditions:
                    where_clause = "WHERE " + " AND ".join(filter_conditions)

            async with self.engine.begin() as conn:
                select_sql = text(f"""
                    SELECT id
                    FROM {self.table_name}
                    {where_clause}
                """)
                db_result = await conn.execute(select_sql, params)
                rows = db_result.fetchall()

            return [row.id for row in rows]

        except Exception as e:
            logger.error(f"Failed to get all IDs from pgvector: {e}")
            return []

    async def count(self, filter_dict: Optional[Dict[str, Any]] = None) -> int:
        """Count documents in the collection"""
        try:
            if not self.engine:
                logger.error("Engine not initialized")
                return 0

            if not self.table_name:
                logger.error("Collection not initialized. Call create_collection() first.")
                return 0

            where_clause = ""
            params = {}

            if filter_dict:
                filter_conditions = []
                for i, (key, value) in enumerate(filter_dict.items()):
                    param_key = f"filter_{i}"
                    filter_conditions.append(f"metadata->>'{key}' = :{param_key}")
                    params[param_key] = str(value)

                if filter_conditions:
                    where_clause = "WHERE " + " AND ".join(filter_conditions)

            async with self.engine.begin() as conn:
                count_sql = text(f"""
                    SELECT COUNT(*) as count
                    FROM {self.table_name}
                    {where_clause}
                """)
                db_result = await conn.execute(count_sql, params)
                row = db_result.fetchone()

            return int(row.count) if row and row.count is not None else 0

        except Exception as e:
            logger.error(f"Failed to count documents in pgvector: {e}")
            return 0

    def close(self):
        """Close the database connection"""
        # The engine is managed by MultiTenantSessionManager, so we don't dispose it here
        # Just clear the reference
        self.engine = None
        logger.debug("Closed pgvector connection")
