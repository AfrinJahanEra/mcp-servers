"""Checks one SQL query against a policy before it reaches the database, and rewrites it to be safe to run.

What passes: exactly one SELECT (or UNION of SELECTs, or WITH ... SELECT) that reads only tables in the policy, uses
only allowed functions, never names a hidden column, and returns at most `max_rows` rows (a LIMIT is added or lowered).
Everything else is refused with a category and a sentence saying why. The database connection is read-only as well
(database.py): this is the first of two locks, not the only one.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from safe_sql_mcp.policy import Policy

# Never anywhere in the tree, not even inside a sub-query.
FORBIDDEN_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Drop, exp.Alter, exp.Create, exp.Command, exp.Into, exp.Lock,
    exp.Set, exp.Pragma, exp.Copy, exp.TruncateTable, exp.Use,
)  # fmt: skip

# Expressions sqlglot models as functions that are plain SQL syntax, not callable functions.
SYNTAX = (
    exp.And, exp.Or, exp.Not, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Is, exp.Between,
    exp.Like, exp.ILike, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Case, exp.If, exp.Cast,
    exp.TryCast, exp.Paren, exp.Bracket, exp.DPipe, exp.AtTimeZone, exp.Interval, exp.Exists, exp.Any, exp.All,
    exp.Distinct, exp.Filter, exp.WithinGroup, exp.Window, exp.Order, exp.Ordered,
)  # fmt: skip


class SqlRefused(ValueError):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category
        self.message = message


@dataclass(frozen=True)
class Checked:
    sql: str  # the query that will run: tables qualified, LIMIT added or lowered
    tables: list[str]
    limit: int


def _function_name(node: exp.Func) -> str:
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name() or "").lower()


def check_sql(sql: str, policy: Policy) -> Checked:
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise SqlRefused("empty", "The query is empty.")
    if len(cleaned) > 20_000:
        raise SqlRefused("too_long", "The query is longer than 20,000 characters.")
    try:
        statements = [s for s in sqlglot.parse(cleaned, read=policy.dialect) if s is not None]
    except sqlglot.errors.ParseError as error:
        raise SqlRefused("parse_error", f"The query could not be read: {str(error).splitlines()[0]}") from error
    if len(statements) != 1:
        raise SqlRefused("multiple_statements", "Send one SELECT statement at a time.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        raise SqlRefused("not_select", "Only SELECT queries can run here.")
    for kind in FORBIDDEN_NODES:
        if next(tree.find_all(kind), None) is not None:
            raise SqlRefused("forbidden_clause", f"{kind.__name__.upper()} is not allowed in a read-only query.")

    ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}
    by_bare: dict[str, list[str]] = {}
    for name, table in policy.tables.items():
        by_bare.setdefault(table.bare, []).append(name)

    used: list[str] = []
    row_names: set[str] = set()  # names that, used as a value, would return a whole row in Postgres
    tables = list(tree.find_all(exp.Table))
    if not tables:
        raise SqlRefused("no_table", "The query must read from one of the tables in describe_schema.")
    for table in tables:
        if isinstance(table.this, exp.Func) or not isinstance(table.this, exp.Identifier):
            raise SqlRefused("forbidden_table", "Table functions are not allowed; read from a listed table.")
        if table.catalog:
            raise SqlRefused("forbidden_table", "References to other databases are not allowed.")
        schema, bare = (table.db or "").lower(), (table.name or "").lower()
        if not schema and bare in ctes:
            continue
        if schema:
            key = f"{schema}.{bare}"
        else:
            matches = by_bare.get(bare, [])
            if len(matches) > 1:
                raise SqlRefused("ambiguous_table", f"'{bare}' is in more than one schema: write one of {matches}.")
            key = matches[0] if matches else bare
        listed = policy.table(key)
        if listed is None:
            raise SqlRefused("forbidden_table", f"'{key}' is not one of the tables you may read. See describe_schema.")
        if listed.schema and not schema:
            table.set("db", exp.to_identifier(listed.schema))  # pin it: the search path cannot send it elsewhere
        used.append(listed.name)
        row_names.add(bare)
        if table.alias:
            row_names.add(table.alias.lower())

    hidden = set().union(*(policy.tables[name].hidden_columns for name in used)) if used else set()
    if hidden:
        for select in tree.find_all(exp.Select):
            for projection in select.expressions:
                star = isinstance(projection, exp.Star) or (
                    isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star)
                )
                if star:
                    raise SqlRefused(
                        "hidden_column", "Some columns here are hidden, so name the columns you want instead of *."
                    )
        # Output names (`count(*) as reports`) may be used again in ORDER BY and GROUP BY.
        outputs = {e.alias.lower() for select in tree.find_all(exp.Select) for e in select.expressions if e.alias}
        for column in tree.find_all(exp.Column):
            name = (column.name or "").lower()
            if name in hidden:
                raise SqlRefused("hidden_column", f"Column '{name}' is hidden by the policy.")
            # In Postgres a bare table name or alias used as a value is the whole row, hidden columns included.
            reused = name in outputs and column.find_ancestor(exp.Order, exp.Group) is not None
            if not column.table and name in row_names and not reused:
                raise SqlRefused(
                    "hidden_column", f"'{name}' is also a table here: write table.column, or give the table an alias."
                )

    for node in tree.walk():
        if isinstance(node, exp.Func) and (isinstance(node, exp.Anonymous) or not isinstance(node, SYNTAX)):
            name = _function_name(node)
            if name not in policy.functions:
                raise SqlRefused("forbidden_function", f"Function '{name}' is not allowed.")

    limit = policy.max_rows
    current = tree.args.get("limit")
    value = current.expression if current is not None else None
    if isinstance(value, exp.Literal) and value.is_int and 0 <= int(value.this) <= limit:
        limit = int(value.this)
    else:
        tree = tree.limit(limit)
    return Checked(sql=tree.sql(dialect=policy.dialect), tables=sorted(set(used)), limit=limit)
