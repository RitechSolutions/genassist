"""A filtered pgvector search ranks every matching row exactly, so a knowledge base's rows are found right after indexing."""

import json
from contextlib import asynccontextmanager

import pytest

from app.modules.data.providers.vector.db.base import VectorDBConfig
from app.modules.data.providers.vector.db.pgvector import PgVectorDB

DIMENSION = 3


class RecordingConnection:
    """Keeps the statement and parameters of the last query and answers with no rows."""

    def __init__(self):
        self.statement = ""
        self.parameters: dict = {}

    async def execute(self, statement, parameters):
        self.statement = " ".join(str(statement).split())
        self.parameters = parameters
        return self

    def fetchall(self) -> list:
        return []


class RecordingEngine:
    def __init__(self, connection: RecordingConnection):
        self.connection = connection

    @asynccontextmanager
    async def begin(self):
        yield self.connection


def pgvector_with(connection: RecordingConnection, distance_metric: str = "cosine") -> PgVectorDB:
    database = PgVectorDB.__new__(PgVectorDB)
    database.config = VectorDBConfig(type="pgvector", distance_metric=distance_metric)
    database.engine = RecordingEngine(connection)
    database.table_name = "vector_store_tenant_acme_default_dim3"
    database.dimension = DIMENSION
    return database


@pytest.mark.asyncio
@pytest.mark.parametrize("distance_metric, operator", [("cosine", "<=>"), ("euclidean", "<->"), ("dot_product", "<#>")])
async def test_search_in_one_knowledge_base_ranks_all_of_its_rows_before_the_limit(distance_metric, operator):
    connection = RecordingConnection()

    await pgvector_with(connection, distance_metric).search([0.1, 0.2, 0.3], limit=15, filter_dict={"kb_id": "kb-1"})

    assert connection.statement == (
        "SELECT id, content, metadata, distance FROM ( SELECT id, content, metadata, "
        f"embedding {operator} CAST(:query_vector AS vector) as distance "
        "FROM vector_store_tenant_acme_default_dim3 WHERE metadata @> CAST(:metadata_filter AS jsonb) OFFSET 0 ) matching "
        "ORDER BY distance LIMIT :limit"
    )
    assert json.loads(connection.parameters["metadata_filter"]) == {"kb_id": "kb-1"}
    assert connection.parameters["limit"] == 15


@pytest.mark.asyncio
async def test_filter_values_are_matched_as_text():
    connection = RecordingConnection()

    await pgvector_with(connection).search([0.1, 0.2, 0.3], filter_dict={"kb_id": "kb-1", "page": 2})

    assert json.loads(connection.parameters["metadata_filter"]) == {"kb_id": "kb-1", "page": "2"}


@pytest.mark.asyncio
async def test_search_without_a_filter_is_unchanged():
    connection = RecordingConnection()

    await pgvector_with(connection).search([0.1, 0.2, 0.3], limit=5)

    assert connection.statement == (
        "SELECT id, content, metadata, embedding <=> CAST(:query_vector AS vector) as distance "
        "FROM vector_store_tenant_acme_default_dim3 "
        "ORDER BY embedding <=> CAST(:query_vector AS vector) LIMIT :limit"
    )
    assert "metadata_filter" not in connection.parameters
