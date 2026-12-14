# safe-sql-mcp

An MCP server that lets an AI tool answer questions from your SQL database without being able to change it, see tables
you did not list, or read the personal data you marked hidden. It works with PostgreSQL and SQLite.

You write a short policy file listing the tables. Each query then passes two locks:

1. **The guard** reads the query's syntax tree (sqlglot) before anything reaches the database. It allows exactly one
   `SELECT`, `WITH … SELECT` or `UNION` that:
   - reads only the listed tables, and in PostgreSQL pins them to their schema so the search path cannot redirect them;
   - calls only functions on a safe list, so no `pg_read_file`, `set_config`, `pg_sleep`, `load_extension` or
     `dblink`;
   - never names a hidden column, in the output or in `WHERE`, `JOIN`, a CTE or a `UNION`;
   - never uses `*` or a whole-row reference on a table that has hidden columns;
   - returns at most `max_rows` rows: a missing `LIMIT` is added and a larger one is lowered.
2. **The connection** is read-only as well. SQLite is opened with `mode=ro`. PostgreSQL runs each query in a
   `READ ONLY` transaction with a `statement_timeout`.

Last, every text value in the results is checked, and emails and phone numbers that people typed into free text are
replaced (`[email hidden]`, `[phone hidden]`).

## Tools

| Tool | What it does |
|---|---|
| `describe_schema` | The allowed tables and their visible columns with types, the dialect and the row limit. Hidden columns are left out and only counted |
| `check_sql` | Whether a query would be allowed, and the exact SQL that would run. Nothing is sent to the database |
| `run_query` | Runs the query and returns `columns`, `rows`, `row_count`, `truncated`, `hidden_values` and the SQL that ran |

A refused query comes back as a tool error with a short reason, such as `forbidden_table`, `hidden_column`,
`forbidden_function` or `not_select`, so the AI can correct the query.

## Policy

```toml
dialect = "postgres"        # or "sqlite"
max_rows = 200              # 1 to 10,000
timeout_seconds = 10

[redact]                    # both on by default
emails = true
phone_numbers = true

[functions]                 # optional: add to the safe list, or `replace = [...]`
extra = ["regexp_replace"]

[[tables]]
name = "public.community_reports"
description = "Problems residents reported"
hidden_columns = ["reporter_name", "reporter_email", "reporter_contact", "latitude", "longitude"]
```

A policy cannot add functions that read files, change settings or reach other systems (`pg_*`, `sqlite_*`, `lo_*`,
`dblink`, `set_config`, `load_extension` and others). The server refuses to start with such a policy. See
[`examples/policy.toml`](examples/policy.toml).

## Install and run

```bash
pip install "./servers/safe-sql[postgres]"     # leave out [postgres] for SQLite only
export SAFE_SQL_DATABASE_URL="postgresql://readonly_user:…@db.example.org/app"   # or sqlite:///path/to/file.db
safe-sql-mcp --policy policy.toml               # stdio
safe-sql-mcp --policy policy.toml --http        # Streamable HTTP at http://127.0.0.1:8000/mcp
```

The database URL is read from the environment and never from the policy or from a tool call. To use another variable,
pass `--database-url-env NAME`.

**For PostgreSQL, connect as a role that can only `SELECT` the listed tables.** The guard and the read-only transaction
already stop writes. A narrow role means that even a flaw in either one could not reach anything else.

```sql
create role ai_reader login password '…';
grant usage on schema public to ai_reader;
grant select on public.sites, public.tasks to ai_reader;
```

### Claude Code

```bash
claude mcp add safe-sql --env SAFE_SQL_DATABASE_URL=sqlite:///C:/data/lakes.db -- safe-sql-mcp --policy C:/data/policy.toml
```

### Claude Desktop

```json
{
  "mcpServers": {
    "safe-sql": {
      "command": "safe-sql-mcp",
      "args": ["--policy", "/path/to/policy.toml"],
      "env": { "SAFE_SQL_DATABASE_URL": "postgresql://ai_reader:…@localhost/app" }
    }
  }
}
```

## What it does not do

- It does not decide who may ask. Run one server per audience, each with its own policy and database role. Over HTTP,
  put it behind your own authentication.
- Redacting free text catches the usual written forms of emails and phone numbers, not names. Keep the columns that hold
  names hidden.
- MySQL, SQL Server and other databases are not supported yet. The guard's dialect list and `database.py` are where
  they would be added.

## Develop

```bash
pip install -e "./servers/safe-sql[postgres,test]"
cd servers/safe-sql && pytest && ruff check . && ruff format --check .
SAFE_SQL_TEST_POSTGRES_URL=postgresql://postgres:test@127.0.0.1:5432/postgres pytest tests/test_postgres.py
```

Licensed under Apache-2.0. The guard was first written for [TerraLink](https://github.com/AfrinJahanEra/TerraLink)'s
assistant, which answers staff questions from a role-scoped set of database views.
