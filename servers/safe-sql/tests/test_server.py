"""The tools through a real MCP client, on a real (read-only) SQLite file."""

import sqlite3

import pytest
from mcp import Client

from safe_sql_mcp.database import DatabaseError, open_database
from safe_sql_mcp.policy import load_policy
from safe_sql_mcp.server import build_server


@pytest.fixture
def server(policy, db_path):
    return build_server(policy, open_database(f"sqlite:///{db_path.as_posix()}", "sqlite"))


async def call(server, tool, **arguments):
    async with Client(server) as client:
        return await client.call_tool(tool, arguments)


async def test_describe_schema_lists_only_allowed_tables_and_visible_columns(server):
    data = (await call(server, "describe_schema")).structured_content
    assert data["dialect"] == "sqlite" and data["max_rows"] == 50
    tables = {table["name"]: table for table in data["tables"]}
    assert set(tables) == {"sites", "reports"}
    assert [c["name"] for c in tables["reports"]["columns"]] == ["id", "site_id", "note"]
    assert tables["reports"]["hidden_column_count"] == 2


async def test_run_query_returns_rows_and_hides_personal_data_in_text(server):
    result = await call(server, "run_query", sql="select site_id, note from reports order by id")
    data = result.structured_content
    assert not result.is_error
    assert data["columns"] == ["site_id", "note"] and data["row_count"] == 3
    assert data["rows"][1][1] == "Call me on [phone hidden] or mail [email hidden]"
    assert data["hidden_values"] == 2 and data["truncated"] is False


async def test_results_are_capped_at_max_rows(server):
    data = (await call(server, "run_query", sql="select id from sites")).structured_content
    assert data["row_count"] == 50 and data["truncated"] is True and data["sql"].endswith("LIMIT 50")


async def test_refused_queries_never_reach_the_database(server):
    result = await call(server, "run_query", sql="select token from secrets")
    assert result.is_error and "forbidden_table" in result.content[0].text
    result = await call(server, "run_query", sql="select reporter_email from reports")
    assert result.is_error and "hidden" in result.content[0].text


async def test_check_sql_explains_without_running(server):
    ok = (await call(server, "check_sql", sql="select name from sites limit 2")).structured_content
    assert ok == {"allowed": True, "sql": "SELECT name FROM sites LIMIT 2", "category": None, "problem": None}
    no = (await call(server, "check_sql", sql="drop table sites")).structured_content
    assert no["allowed"] is False and no["category"] == "not_select"


async def test_the_sqlite_file_is_opened_read_only(db_path):
    database = open_database(f"sqlite:///{db_path.as_posix()}", "sqlite")
    with pytest.raises(DatabaseError, match="readonly|read-only"):
        await database.run("insert into sites values ('x', 'y', 1)", timeout=5)
    assert sqlite3.connect(db_path).execute("select count(*) from sites where id = 'x'").fetchone() == (0,)


async def test_a_slow_query_is_stopped(policy, db_path):
    database = open_database(f"sqlite:///{db_path.as_posix()}", "sqlite")
    slow = "with recursive n(x) as (select 1 union all select x + 1 from n) select count(*) from n"
    with pytest.raises(DatabaseError, match="longer than"):
        await database.run(slow, timeout=0.2)


def test_the_example_policy_loads():
    from pathlib import Path

    policy = load_policy(Path(__file__).parents[1] / "examples" / "policy.toml")
    assert "reporter_email" in policy.tables["public.community_reports"].hidden_columns


def test_the_url_must_match_the_dialect(db_path):
    with pytest.raises(DatabaseError, match="policy's dialect is postgres"):
        open_database(f"sqlite:///{db_path.as_posix()}", "postgres")
    with pytest.raises(DatabaseError, match="must start with"):
        open_database("mysql://x", "sqlite")
