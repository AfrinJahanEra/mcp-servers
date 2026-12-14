import pytest

from safe_sql_mcp.guard import SqlRefused, check_sql
from safe_sql_mcp.policy import PolicyError, parse_policy


@pytest.mark.parametrize(
    ("sql", "category"),
    [
        ("", "empty"),
        ("select * from sites; drop table sites", "multiple_statements"),
        ("delete from sites", "not_select"),
        ("update sites set name = 'x'", "not_select"),
        ("insert into sites values ('a', 'b', 1)", "not_select"),
        ("pragma table_info(sites)", "not_select"),
        ("attach database 'other.db' as other", "not_select"),
        ("select 1", "no_table"),
        ("select * from secrets", "forbidden_table"),
        ("select * from sqlite_master", "forbidden_table"),
        ("select * from main.secrets", "forbidden_table"),
        ("select * from json_each('[1]')", "forbidden_table"),
        ("select load_extension('evil') from sites", "forbidden_function"),
        ("select readfile('/etc/passwd') from sites", "forbidden_function"),
        ("select reporter_email from reports", "hidden_column"),
        ("select note from reports where reporter_phone like '017%'", "hidden_column"),
        ("select r.reporter_email from reports r", "hidden_column"),
        ("select * from reports", "hidden_column"),
        ("select r.* from reports r", "hidden_column"),
        ("select id from sites where id in (select reporter_email from reports)", "hidden_column"),
        ("with x as (select reporter_email as e from reports) select e from x", "hidden_column"),
        ("select name from sites union select reporter_email from reports", "hidden_column"),
    ],
)
def test_refused(policy, sql, category):
    with pytest.raises(SqlRefused) as refused:
        check_sql(sql, policy)
    assert refused.value.category == category, refused.value.message


def test_a_plain_select_gets_a_limit(policy):
    assert check_sql("select name from sites", policy).sql == "SELECT name FROM sites LIMIT 50"


def test_a_larger_limit_is_lowered_and_a_smaller_one_kept(policy):
    assert check_sql("select name from sites limit 5000", policy).limit == 50
    small = check_sql("select name from sites limit 3", policy)
    assert small.limit == 3 and small.sql.endswith("LIMIT 3")


def test_joins_ctes_aggregates_and_count_star_are_fine(policy):
    sql = """
        with busy as (select site_id, count(*) as n from reports group by site_id)
        select s.name, coalesce(b.n, 0) as reports, round(s.area_ha, 1)
        from sites s left join busy b on b.site_id = s.id
        order by reports desc
    """
    checked = check_sql(sql, policy)
    assert checked.tables == ["reports", "sites"]


def test_star_is_fine_where_nothing_is_hidden(policy):
    assert check_sql("select * from sites", policy).sql.startswith("SELECT * FROM sites")


def test_postgres_tables_are_pinned_to_their_schema_and_whole_rows_refused():
    policy = parse_policy(
        {
            "dialect": "postgres",
            "tables": [
                {"name": "public.sites"},
                {"name": "public.reports", "hidden_columns": ["reporter_email"]},
                {"name": "archive.sites"},
            ],
        }
    )
    assert check_sql("select name from reports", policy).sql == "SELECT name FROM public.reports LIMIT 200"
    with pytest.raises(SqlRefused, match="more than one schema"):
        check_sql("select name from sites", policy)
    assert "public.sites" in check_sql("select name from public.sites", policy).sql
    for sql in (
        "select r from public.reports r",  # a whole row, hidden columns and all
        "select r as r from public.reports r order by r",
        "select reports from public.reports",
        "select pg_read_file('/etc/passwd') from public.sites",
        "select set_config('role', 'postgres', true) from public.sites",
        "select * from pg_catalog.pg_tables",
        "select * from information_schema.tables",
        "select name from public.sites for update",
        "select * from public.sites, generate_series(1, 3)",
    ):
        with pytest.raises(SqlRefused):
            check_sql(sql, policy)


def test_a_policy_cannot_allow_risky_functions_or_nothing():
    with pytest.raises(PolicyError, match="read files"):
        parse_policy({"dialect": "postgres", "tables": [{"name": "t"}], "functions": {"extra": ["pg_read_file"]}})
    with pytest.raises(PolicyError, match="at least one table"):
        parse_policy({"dialect": "sqlite", "tables": []})
    with pytest.raises(PolicyError, match="dialect"):
        parse_policy({"dialect": "oracle", "tables": [{"name": "t"}]})
