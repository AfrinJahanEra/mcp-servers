"""Running a checked query, read-only, with a time limit. SQLite (built in) and PostgreSQL (asyncpg, optional).

The guard (guard.py) has already refused anything but a SELECT on allowed tables. The connection is read-only as well:
SQLite is opened with mode=ro, and PostgreSQL runs every query in a READ ONLY transaction with a statement timeout.
For PostgreSQL, also connect as a role that can only SELECT the tables in the policy: then even a flaw in the guard
could not reach anything else.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlparse


class DatabaseError(RuntimeError):
    """The database refused or failed the query. The message is safe to show."""


@dataclass
class Result:
    columns: list[str]
    rows: list[list]


@dataclass
class Column:
    name: str
    type: str


class Database(Protocol):
    async def run(self, sql: str, *, timeout: float) -> Result: ...
    async def columns(self, schema: str, table: str) -> list[Column]: ...
    async def close(self) -> None: ...


def plain(value):
    """A value JSON can carry: dates as ISO text, decimals as numbers, bytes left out."""
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value) if value != value.to_integral_value() else int(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


class SqliteDatabase:
    def __init__(self, path: str):
        self.path = Path(path)
        if not self.path.exists():
            raise DatabaseError(f"No SQLite file at {self.path}.")

    def _connect(self) -> sqlite3.Connection:
        uri = self.path.resolve().as_uri() + "?mode=ro"
        return sqlite3.connect(uri, uri=True, check_same_thread=False)

    def _run(self, sql: str, timeout: float) -> Result:
        connection = self._connect()
        deadline = time.monotonic() + timeout
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        try:
            cursor = connection.execute(sql)
            columns = [item[0] for item in cursor.description or []]
            rows = [[plain(value) for value in row] for row in cursor.fetchall()]
            return Result(columns=columns, rows=rows)
        except sqlite3.OperationalError as error:
            if "interrupted" in str(error):
                raise DatabaseError(f"The query took longer than {timeout:g} seconds and was stopped.") from error
            raise DatabaseError(f"The database refused the query: {error}") from error
        except sqlite3.Error as error:
            raise DatabaseError(f"The database refused the query: {error}") from error
        finally:
            connection.close()

    async def run(self, sql: str, *, timeout: float) -> Result:
        return await asyncio.to_thread(self._run, sql, timeout)

    def _columns(self, table: str) -> list[Column]:
        connection = self._connect()
        try:
            rows = connection.execute("select name, type from pragma_table_info(?)", (table,)).fetchall()
            return [Column(name=name, type=kind or "") for name, kind in rows]
        finally:
            connection.close()

    async def columns(self, schema: str, table: str) -> list[Column]:
        return await asyncio.to_thread(self._columns, table)

    async def close(self) -> None:
        return None


class PostgresDatabase:
    def __init__(self, url: str):
        try:
            import asyncpg  # noqa: F401
        except ImportError as error:
            raise DatabaseError("PostgreSQL needs asyncpg: pip install 'safe-sql-mcp[postgres]'.") from error
        self.url = url
        self._pool = None

    async def _pool_ready(self):
        import asyncpg

        if self._pool is None:
            self._pool = await asyncpg.create_pool(self.url, min_size=0, max_size=4, command_timeout=300)
        return self._pool

    async def run(self, sql: str, *, timeout: float) -> Result:
        import asyncpg

        pool = await self._pool_ready()
        try:
            async with pool.acquire() as connection, connection.transaction(readonly=True):
                await connection.execute(f"set local statement_timeout = {int(timeout * 1000)}")
                statement = await connection.prepare(sql)
                columns = [attribute.name for attribute in statement.get_attributes()]
                rows = [[plain(value) for value in row] for row in await statement.fetch()]
                return Result(columns=columns, rows=rows)
        except asyncpg.QueryCanceledError as error:
            raise DatabaseError(f"The query took longer than {timeout:g} seconds and was stopped.") from error
        except asyncpg.PostgresError as error:
            raise DatabaseError(f"The database refused the query: {error.message}") from error

    async def columns(self, schema: str, table: str) -> list[Column]:
        pool = await self._pool_ready()
        rows = await pool.fetch(
            """select column_name, data_type from information_schema.columns
               where table_schema = $1 and table_name = $2 order by ordinal_position""",
            schema or "public",
            table,
        )
        return [Column(name=row["column_name"], type=row["data_type"]) for row in rows]

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()


def open_database(url: str, dialect: str) -> Database:
    """sqlite:///path/to/file.db or postgresql://user:pass@host/db, matching the policy's dialect."""
    scheme = urlparse(url).scheme.lower()
    if scheme == "sqlite":
        if dialect != "sqlite":
            raise DatabaseError(f"The database URL is for sqlite, but the policy's dialect is {dialect}.")
        path = unquote(url.split("://", 1)[1])
        if path.startswith("/") and len(path) > 2 and path[2] == ":":  # sqlite:///C:/data/x.db on Windows
            path = path[1:]
        return SqliteDatabase(path)
    if scheme in ("postgres", "postgresql"):
        if dialect != "postgres":
            raise DatabaseError(f"The database URL is for postgres, but the policy's dialect is {dialect}.")
        return PostgresDatabase(url)
    raise DatabaseError("The database URL must start with sqlite:/// or postgresql://.")
