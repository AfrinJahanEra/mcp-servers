"""The MCP server: describe_schema, check_sql and run_query over one database and one policy file.

SAFE_SQL_DATABASE_URL=sqlite:///data.db safe-sql-mcp --policy policy.toml
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from safe_sql_mcp import __version__
from safe_sql_mcp.database import Database, DatabaseError, open_database
from safe_sql_mcp.guard import SqlRefused, check_sql
from safe_sql_mcp.policy import Policy, PolicyError, load_policy
from safe_sql_mcp.redact import redact_rows

DATABASE_URL_ENV = "SAFE_SQL_DATABASE_URL"
log = logging.getLogger("safe_sql_mcp")

READS = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

INSTRUCTIONS = """\
Reads a SQL database through a policy. Call describe_schema first: it lists the only tables and columns you may use.
Write one SELECT at a time in the database's dialect. check_sql says whether a query would be allowed without running
it; run_query runs it. Results are capped, and emails and phone numbers in text are hidden."""


class ColumnInfo(BaseModel):
    name: str
    type: str


class TableInfo(BaseModel):
    name: str
    description: str
    columns: list[ColumnInfo] = Field(description="Columns you may use. Hidden ones are left out.")
    hidden_column_count: int


class Schema(BaseModel):
    dialect: str
    max_rows: int
    tables: list[TableInfo]


class Check(BaseModel):
    allowed: bool
    sql: str | None = Field(description="The query as it would run (tables qualified, LIMIT added).")
    category: str | None = Field(description="Why it was refused, as a short code.")
    problem: str | None


class Rows(BaseModel):
    sql: str = Field(description="The query that ran.")
    columns: list[str]
    rows: list[list] = Field(description="One list per row, in column order.")
    row_count: int
    truncated: bool = Field(description="True when more rows may exist than the limit returned.")
    hidden_values: int = Field(description="Emails and phone numbers replaced in text values.")
    duration_ms: float


def build_server(policy: Policy, database: Database) -> MCPServer:
    server = MCPServer(
        name="safe-sql",
        title="Safe SQL",
        description="Read-only SQL over the tables a policy file allows.",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    @server.tool(title="Describe the tables", annotations=READS)
    async def describe_schema() -> Schema:
        """The tables and columns you may query, with the dialect and the row limit."""
        tables = []
        for table in policy.tables.values():
            try:
                columns = await database.columns(table.schema, table.bare)
            except DatabaseError as error:
                raise ToolError(str(error)) from error
            visible = [
                ColumnInfo(name=c.name, type=c.type) for c in columns if c.name.lower() not in table.hidden_columns
            ]
            tables.append(
                TableInfo(
                    name=table.name,
                    description=table.description,
                    columns=visible,
                    hidden_column_count=len(columns) - len(visible),
                )
            )
        return Schema(dialect=policy.dialect, max_rows=policy.max_rows, tables=tables)

    @server.tool(name="check_sql", title="Check a query", annotations=READS)
    async def check(sql: Annotated[str, Field(description="One SELECT statement.")]) -> Check:
        """Whether a query would be allowed, and the exact SQL that would run. Nothing is sent to the database."""
        try:
            checked = check_sql(sql, policy)
        except SqlRefused as refused:
            return Check(allowed=False, sql=None, category=refused.category, problem=refused.message)
        return Check(allowed=True, sql=checked.sql, category=None, problem=None)

    @server.tool(title="Run a query", annotations=READS)
    async def run_query(sql: Annotated[str, Field(description="One SELECT statement.")]) -> Rows:
        """Runs one SELECT on the allowed tables, read-only, and returns at most max_rows rows."""
        try:
            checked = check_sql(sql, policy)
        except SqlRefused as refused:
            raise ToolError(f"Refused ({refused.category}): {refused.message}") from refused
        started = time.perf_counter()
        try:
            result = await database.run(checked.sql, timeout=policy.timeout_seconds)
        except DatabaseError as error:
            raise ToolError(str(error)) from error
        took = round((time.perf_counter() - started) * 1000, 1)
        rows, hidden = redact_rows(result.rows, emails=policy.redact_emails, phones=policy.redact_phone_numbers)
        log.info("run_query tables=%s rows=%d hidden=%d ms=%s", ",".join(checked.tables), len(rows), hidden, took)
        return Rows(
            sql=checked.sql,
            columns=result.columns,
            rows=rows,
            row_count=len(rows),
            truncated=len(rows) >= checked.limit,
            hidden_values=hidden,
            duration_ms=took,
        )

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="safe-sql-mcp", description="Read-only SQL for AI tools, through a policy.")
    parser.add_argument("--policy", required=True, help="the policy file (TOML)")
    parser.add_argument(
        "--database-url-env",
        default=DATABASE_URL_ENV,
        help=f"environment variable holding the database URL (default {DATABASE_URL_ENV})",
    )
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        url = os.environ.get(args.database_url_env, "").strip()
        if not url:
            raise DatabaseError(f"Set {args.database_url_env} to the database URL.")
        database = open_database(url, policy.dialect)
    except (PolicyError, DatabaseError) as error:
        parser.exit(2, f"safe-sql-mcp: {error}\n")
    server = build_server(policy, database)
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
