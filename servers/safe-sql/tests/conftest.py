import sqlite3

import pytest

from safe_sql_mcp.policy import parse_policy

POLICY = {
    "dialect": "sqlite",
    "max_rows": 50,
    "tables": [
        {"name": "sites", "description": "Lakes"},
        {
            "name": "reports",
            "description": "Residents' reports",
            "hidden_columns": ["reporter_email", "reporter_phone"],
        },
    ],
}


@pytest.fixture
def policy():
    return parse_policy(POLICY)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "lakes.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        create table sites (id text primary key, name text, area_ha real);
        create table reports (
          id integer primary key, site_id text, note text, reporter_email text, reporter_phone text
        );
        create table secrets (token text);
        insert into sites values ('gulshan', 'Gulshan Lake', 40.5), ('hatirjheel', 'Hatirjheel', 120.0);
        insert into reports (site_id, note, reporter_email, reporter_phone) values
          ('gulshan', 'Plastic near gate 3', 'rahima@example.org', '01712345678'),
          ('gulshan', 'Call me on +880 1712-345678 or mail rahima@example.org', 'rahima@example.org', '01712345678'),
          ('hatirjheel', 'Oil on the water in 2026', 'karim@example.org', '01812345678');
        insert into secrets values ('do-not-read');
        """
    )
    for n in range(100):
        connection.execute("insert into sites values (?, ?, ?)", (f"pond-{n}", f"Pond {n}", n))
    connection.commit()
    connection.close()
    return path
