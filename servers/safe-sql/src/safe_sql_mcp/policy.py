"""The policy file: which tables an AI tool may read, which columns stay hidden, and the limits.

    dialect = "postgres"          # or "sqlite"
    max_rows = 200
    timeout_seconds = 10

    [redact]                      # scrubbed from every text value in results (default: both on)
    emails = true
    phone_numbers = true

    [functions]
    extra = ["regexp_replace"]    # added to the built-in safe list

    [[tables]]
    name = "public.sites"         # schema.table (or just table for SQLite)
    description = "Lakes and wetlands"
    hidden_columns = ["owner_phone"]

Anything not listed is refused. The database address is never in this file: it comes from an environment variable.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DIALECTS = ("postgres", "sqlite")
MOST_ROWS = 10_000

# Functions that only compute: no I/O, no settings, no sleeping, no other databases. Names as sqlglot gives them,
# which maps several spellings onto one (string_agg and group_concat, date_trunc and timestamp_trunc).
SAFE_FUNCTIONS = frozenset(
    {
        "abs", "array_agg", "avg", "bool_and", "bool_or", "btrim", "cast", "ceil", "ceiling", "char_length",
        "coalesce", "concat", "concat_ws", "count", "current_date", "current_timestamp", "date", "date_part",
        "date_trunc", "extract", "floor", "greatest", "group_concat", "if", "initcap", "julianday", "least", "left",
        "length", "lower", "ltrim", "max", "min", "now", "nullif", "replace", "right", "round", "rtrim",
        "split_part", "stddev", "str_position", "string_agg", "substr", "substring", "sum", "time_to_str",
        "timestamp_trunc", "to_char", "total", "trim", "ts_or_ds_to_timestamp", "upper", "variance",
    }
)  # fmt: skip


class PolicyError(ValueError):
    """The policy file is missing, unreadable or inconsistent."""


@dataclass(frozen=True)
class TablePolicy:
    name: str  # lower case, "schema.table" or "table"
    description: str = ""
    hidden_columns: frozenset[str] = frozenset()

    @property
    def schema(self) -> str:
        return self.name.rpartition(".")[0]

    @property
    def bare(self) -> str:
        return self.name.rpartition(".")[2]


@dataclass(frozen=True)
class Policy:
    dialect: str
    tables: dict[str, TablePolicy]
    functions: frozenset[str] = SAFE_FUNCTIONS
    max_rows: int = 200
    timeout_seconds: float = 10.0
    redact_emails: bool = True
    redact_phone_numbers: bool = True
    source: str = field(default="", compare=False)

    def table(self, name: str) -> TablePolicy | None:
        return self.tables.get(name.lower())


def _names(values, what: str) -> list[str]:
    if not isinstance(values, list) or not all(isinstance(value, str) and value.strip() for value in values):
        raise PolicyError(f"{what} must be a list of names.")
    return [value.strip().lower() for value in values]


def parse_policy(data: dict, source: str = "") -> Policy:
    dialect = str(data.get("dialect", "")).lower()
    if dialect not in DIALECTS:
        raise PolicyError(f"dialect must be one of {', '.join(DIALECTS)}.")
    tables: dict[str, TablePolicy] = {}
    for entry in data.get("tables") or []:
        name = str(entry.get("name", "")).strip().lower()
        if not name or name.count(".") > 1:
            raise PolicyError(f"Table name '{name}' must be 'table' or 'schema.table'.")
        if name in tables:
            raise PolicyError(f"Table '{name}' is listed twice.")
        tables[name] = TablePolicy(
            name=name,
            description=str(entry.get("description", "")),
            hidden_columns=frozenset(_names(entry.get("hidden_columns", []), f"{name}.hidden_columns")),
        )
    if not tables:
        raise PolicyError("List at least one table under [[tables]].")
    functions_section = data.get("functions") or {}
    if "replace" in functions_section:
        functions = frozenset(_names(functions_section["replace"], "functions.replace"))
    else:
        functions = SAFE_FUNCTIONS | frozenset(_names(functions_section.get("extra", []), "functions.extra"))
    risky = {name for name in functions if name.startswith(("pg_", "sqlite_", "lo_", "dblink")) or name in RISKY}
    if risky:
        raise PolicyError(f"These functions can read files, change settings or reach other systems: {sorted(risky)}.")
    max_rows = int(data.get("max_rows", 200))
    if not 1 <= max_rows <= MOST_ROWS:
        raise PolicyError(f"max_rows must be from 1 to {MOST_ROWS}.")
    timeout = float(data.get("timeout_seconds", 10))
    if not 0 < timeout <= 300:
        raise PolicyError("timeout_seconds must be above 0 and at most 300.")
    redact = data.get("redact") or {}
    return Policy(
        dialect=dialect,
        tables=tables,
        functions=functions,
        max_rows=max_rows,
        timeout_seconds=timeout,
        redact_emails=bool(redact.get("emails", True)),
        redact_phone_numbers=bool(redact.get("phone_numbers", True)),
        source=source,
    )


# Never allowed, even if a policy lists them.
RISKY = frozenset(
    {
        "set_config", "current_setting", "query_to_xml", "query_to_json", "load_extension", "readfile", "writefile",
        "edit", "fts3_tokenizer", "copy", "lo_import", "lo_export", "dblink", "version", "txid_current",
    }
)  # fmt: skip


def load_policy(path: str | Path) -> Policy:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise PolicyError(f"No policy file at {path}.") from error
    except tomllib.TOMLDecodeError as error:
        raise PolicyError(f"{path} is not valid TOML: {error}") from error
    return parse_policy(data, source=str(path))
