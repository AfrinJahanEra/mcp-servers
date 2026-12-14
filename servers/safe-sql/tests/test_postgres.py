"""PostgreSQL, when SAFE_SQL_TEST_POSTGRES_URL points at a database this test may create tables in (CI sets it)."""

import os
import uuid

import pytest

from safe_sql_mcp.database import DatabaseError, open_database
from safe_sql_mcp.guard import check_sql
from safe_sql_mcp.policy import parse_policy

URL = os.environ.get("SAFE_SQL_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="SAFE_SQL_TEST_POSTGRES_URL is not set")


@pytest.fixture
async def schema():
    import asyncpg

    name = f"safe_sql_test_{uuid.uuid4().hex[:8]}"
    connection = await asyncpg.connect(URL)
    await connection.execute(f"create schema {name}")
    await connection.execute(f"create table {name}.sites (id text primary key, name text, owner_email text)")
    await connection.execute(f"insert into {name}.sites values ('a', 'Lake A', 'a@example.org')")
    yield name
    await connection.execute(f"drop schema {name} cascade")
    await connection.close()


async def test_reads_with_a_pinned_schema_and_hidden_columns(schema):
    policy = parse_policy(
        {"dialect": "postgres", "tables": [{"name": f"{schema}.sites", "hidden_columns": ["owner_email"]}]}
    )
    database = open_database(URL, "postgres")
    try:
        result = await database.run(check_sql("select id, name from sites", policy).sql, timeout=5)
        assert result.columns == ["id", "name"] and result.rows == [["a", "Lake A"]]
        columns = await database.columns(schema, "sites")
        assert [c.name for c in columns] == ["id", "name", "owner_email"]
    finally:
        await database.close()


async def test_the_transaction_is_read_only_and_timed(schema):
    database = open_database(URL, "postgres")
    try:
        # Straight to the database, past the guard: the READ ONLY transaction still refuses it.
        with pytest.raises(DatabaseError, match="read-only"):
            await database.run(f"insert into {schema}.sites values ('b', 'B', null)", timeout=5)
        with pytest.raises(DatabaseError, match="longer than"):
            await database.run("select pg_sleep(2)", timeout=0.2)
    finally:
        await database.close()
