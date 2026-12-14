"""The tools through a real MCP client, connected in-process."""

from mcp import Client

from ics_calendar_mcp.server import build_server


async def call(tool, **arguments):
    async with Client(build_server()) as client:
        return await client.call_tool(tool, arguments)


async def test_the_server_lists_three_read_only_tools():
    async with Client(build_server()) as client:
        tools = (await client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == ["add_to_google_link", "make_invite", "parse_ics"]
    for tool in tools:
        assert tool.annotations.read_only_hint and tool.output_schema


async def test_make_invite_returns_the_file_and_the_link():
    result = await call(
        "make_invite",
        title="Lake clean-up",
        start="2026-12-20T10:00",
        duration_minutes=90,
        time_zone="Asia/Dhaka",
        organizer_email="lead@example.org",
        attendees=[{"email": "a@example.org", "name": "A Person"}],
    )
    data = result.structured_content
    assert not result.is_error
    assert data["filename"] == "lake-clean-up.ics" and "METHOD:REQUEST" in data["ics"]
    assert data["starts"] == "2026-12-20T10:00:00+06:00" and data["time_zone"] == "Asia/Dhaka"
    assert data["summary"] == "'Lake clean-up', 2026-12-20 10:00 to 11:30 (Asia/Dhaka), 1 invited."
    assert data["google_calendar_link"].startswith("https://calendar.google.com/calendar/render?")


async def test_an_all_day_invite_is_described_by_its_days():
    data = (await call("make_invite", title="Survey", start="2026-12-20", end="2026-12-22")).structured_content
    assert data["all_day"] and data["summary"] == "'Survey', all day, 2026-12-20 to 2026-12-22."


async def test_attendees_need_an_organizer():
    result = await call("make_invite", title="X", start="2026-12-20", attendees=[{"email": "a@example.org"}])
    assert result.is_error and "organizer_email" in result.content[0].text


async def test_mistakes_come_back_as_tool_errors():
    result = await call("add_to_google_link", title="X", start="2026-12-20", time_zone="Nowhere/Here")
    assert result.is_error and "Unknown time zone" in result.content[0].text


async def test_parse_ics_reads_what_make_invite_wrote():
    made = (
        await call("make_invite", title="Visit", start="2026-12-20T10:00", time_zone="Asia/Dhaka")
    ).structured_content
    read = (await call("parse_ics", ics=made["ics"])).structured_content
    assert read["count"] == 1
    assert read["events"][0]["title"] == "Visit" and read["events"][0]["starts"] == "2026-12-20T04:00:00+00:00"
