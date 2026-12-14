from datetime import UTC, date, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from ics_calendar_mcp.ics import (
    CalendarError,
    escape_text,
    fold,
    google_calendar_link,
    make_event,
    parse_ics,
    to_ics,
    unescape_text,
)

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def test_a_timed_event_is_written_in_utc_from_its_own_time_zone():
    event = make_event("Lake clean-up", "2026-12-20T10:00", duration_minutes=90, time_zone="Asia/Dhaka")
    ics = to_ics(event, now=NOW)
    assert "DTSTART:20261220T040000Z" in ics  # 10:00 in Dhaka (GMT+6)
    assert "DTEND:20261220T053000Z" in ics
    assert "METHOD:PUBLISH" in ics and "ORGANIZER" not in ics


def test_daylight_saving_is_followed():
    summer = make_event("Call", "2026-07-01T09:00", time_zone="Europe/London")
    winter = make_event("Call", "2026-12-01T09:00", time_zone="Europe/London")
    assert "DTSTART:20260701T080000Z" in to_ics(summer, now=NOW)
    assert "DTSTART:20261201T090000Z" in to_ics(winter, now=NOW)


def test_an_all_day_event_ends_the_day_after_its_last_day():
    event = make_event("Survey week", "2026-12-20", end="2026-12-24")
    ics = to_ics(event, now=NOW)
    assert "DTSTART;VALUE=DATE:20261220" in ics and "DTEND;VALUE=DATE:20261225" in ics
    assert event.all_day


def test_an_invitation_has_an_organizer_attendees_and_a_reminder():
    event = make_event(
        "Site visit",
        "2026-12-20T10:00",
        time_zone="Asia/Dhaka",
        organizer={"email": "lead@example.org", "name": "Project Lead"},
        attendees=[{"email": "a@example.org", "name": "A Person"}, "b@example.org"],
        reminder_minutes=1440,
        uid="visit-1@example.org",
    )
    ics = to_ics(event, now=NOW).replace("\r\n ", "")  # unfolded
    assert "METHOD:REQUEST" in ics
    assert 'ORGANIZER;CN="Project Lead":mailto:lead@example.org' in ics
    assert 'ATTENDEE;CN="A Person";ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:a@example.org' in ics
    assert 'CN="b@example.org"' in ics
    assert "TRIGGER:-P1D" in ics and "UID:visit-1@example.org" in ics
    assert ics.endswith("\r\n") and "\r\n" in ics and "\n\n" not in ics


def test_text_is_escaped_and_long_lines_are_folded_without_breaking_characters():
    assert escape_text("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"
    assert unescape_text(escape_text("a,b;c\\d\ne")) == "a,b;c\\d\ne"
    line = "DESCRIPTION:" + "জলাশয় " * 30
    parts = fold(line)
    assert all(len(part.encode()) <= 75 for part in parts)
    assert "".join([parts[0], *(part[1:] for part in parts[1:])]) == line


def test_a_line_break_in_a_name_cannot_add_a_property():
    sneaky = {"email": "x@example.org", "name": 'Eve\r\nATTENDEE:mailto:evil@x.org"'}
    lines = to_ics(make_event("Talk", "2026-12-20", organizer=sneaky), now=NOW).split("\r\n")
    assert not any(line.startswith("ATTENDEE") for line in lines)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"title": "", "start": "2026-12-20"}, "title"),
        ({"title": "X", "start": "20/12/2026"}, "ISO"),
        ({"title": "X", "start": "2026-12-20", "time_zone": "Mars/Base"}, "Unknown time zone"),
        ({"title": "X", "start": "2026-12-20T10:00", "end": "2026-12-20T09:00"}, "end after"),
        ({"title": "X", "start": "2026-12-20", "end": "2026-12-19"}, "before the first"),
        ({"title": "X", "start": "2026-12-20", "end": "2026-12-21T10:00"}, "as a date"),
        ({"title": "X", "start": "2026-12-20", "attendees": ["not-an-email"]}, "does not look like"),
    ],
)
def test_bad_input_is_refused_in_plain_words(kwargs, message):
    title = kwargs.pop("title")
    start = kwargs.pop("start")
    with pytest.raises(CalendarError, match=message):
        make_event(title, start, **kwargs)


def test_the_google_link_carries_the_times_and_the_zone():
    event = make_event("Clean-up", "2026-12-20T10:00", time_zone="Asia/Dhaka", location="Gulshan Lake")
    query = parse_qs(urlparse(google_calendar_link(event)).query)
    assert query["dates"] == ["20261220T040000Z/20261220T050000Z"]
    assert query["ctz"] == ["Asia/Dhaka"] and query["location"] == ["Gulshan Lake"]
    all_day = parse_qs(urlparse(google_calendar_link(make_event("Day", "2026-12-20"))).query)
    assert all_day["dates"] == ["20261220/20261221"] and "ctz" not in all_day


def test_what_is_written_reads_back_the_same():
    event = make_event(
        "Clean-up, phase 2; north bank",
        "2026-12-20T10:00",
        time_zone="Asia/Dhaka",
        description="Bring gloves.\nMeet at gate 3.",
        location="Gulshan Lake",
        organizer="lead@example.org",
        attendees=[{"email": "a@example.org", "name": "A Person"}],
    )
    (back,) = parse_ics(to_ics(event, now=NOW))
    assert back.title == event.title and back.description == event.description and back.location == "Gulshan Lake"
    assert back.start == event.start and back.end == event.end and back.time_zone == "UTC"
    assert back.organizer.email == "lead@example.org"
    assert [(p.email, p.name) for p in back.attendees] == [("a@example.org", "A Person")]


def test_reading_named_zones_floating_times_dates_and_repeats():
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:1",
            "SUMMARY:Weekly",
            "DTSTART;TZID=Asia/Dhaka:20261220T100000",
            "DTEND;TZID=Asia/Dhaka:20261220T110000",
            "RRULE:FREQ=WEEKLY;COUNT=4",
            "BEGIN:VALARM",
            "DESCRIPTION:not the event's description",
            "END:VALARM",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:2",
            "SUMMARY:Floating",
            "DTSTART:20261221T090000",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:3",
            "SUMMARY:Holiday",
            "DTSTART;VALUE=DATE:20261216",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    weekly, floating, holiday = parse_ics(ics)
    assert weekly.time_zone == "Asia/Dhaka" and weekly.start.utcoffset().total_seconds() == 6 * 3600
    assert weekly.recurrence == "FREQ=WEEKLY;COUNT=4" and weekly.description == ""
    assert floating.time_zone is None and floating.start.tzinfo is None
    assert holiday.all_day and holiday.start == date(2026, 12, 16) and holiday.end == date(2026, 12, 17)


def test_folded_lines_and_quoted_parameters_are_read():
    ics = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:A long\n"
        "  title\n"
        'ORGANIZER;CN="Doe: Jane":mailto:jane@example.org\n'
        "DTSTART:20261220T100000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    (event,) = parse_ics(ics)
    assert event.title == "A long title"
    assert event.organizer.name == "Doe: Jane" and event.organizer.email == "jane@example.org"


def test_something_that_is_not_a_calendar_is_refused():
    with pytest.raises(CalendarError, match="BEGIN:VCALENDAR"):
        parse_ics("hello")
    with pytest.raises(CalendarError, match="larger than"):
        parse_ics("BEGIN:VCALENDAR\n" + "X" * 1_000_001)
