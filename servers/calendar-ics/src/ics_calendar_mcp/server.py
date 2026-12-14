"""The MCP server: three tools over ics.py. Run it with `ics-calendar-mcp` (stdio) or `ics-calendar-mcp --http`."""

from __future__ import annotations

import argparse
from datetime import timedelta
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ics_calendar_mcp import __version__
from ics_calendar_mcp.ics import (
    CalendarError,
    Event,
    as_text,
    filename,
    google_calendar_link,
    make_event,
    parse_ics,
    to_ics,
)

INSTRUCTIONS = """\
Makes calendar events people can add with one click. make_invite returns an .ics file (send it as an attachment or save
it) and a Google Calendar link; add_to_google_link returns only the link; parse_ics reads an .ics file back.
Dates and times are ISO 8601 (2026-12-20 or 2026-12-20T10:00) in the event's IANA time zone (e.g. Asia/Dhaka).
A start without a time makes an all-day event. Nothing is sent or saved by these tools."""

PURE = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


class Attendee(BaseModel):
    email: str
    name: str = ""


class Invite(BaseModel):
    summary: str
    filename: str
    ics: str = Field(description="The .ics file's text. Save it with the filename, or attach it to an email.")
    google_calendar_link: str
    all_day: bool
    starts: str = Field(description="ISO 8601, in the event's time zone (a date for an all-day event).")
    ends: str = Field(description="ISO 8601. For an all-day event, the day after the last day.")
    time_zone: str


class GoogleLink(BaseModel):
    url: str


class ParsedPerson(BaseModel):
    email: str
    name: str


class ParsedEvent(BaseModel):
    uid: str
    title: str
    description: str
    location: str
    url: str
    status: str
    all_day: bool
    starts: str | None
    ends: str | None
    time_zone: str | None = Field(description="UTC, a named zone, or None for a 'floating' local time.")
    organizer: ParsedPerson | None
    attendees: list[ParsedPerson]
    recurrence: str | None = Field(description="The RRULE as written, if the event repeats.")


class ParsedCalendar(BaseModel):
    count: int
    events: list[ParsedEvent]


Title = Annotated[str, Field(description="What the event is called.")]
Start = Annotated[str, Field(description="2026-12-20 for all day, or 2026-12-20T10:00 for a time.")]
End = Annotated[
    str | None,
    Field(description="Last day (all-day) or end time. Leave out for one day, or for duration_minutes."),
]
Duration = Annotated[int | None, Field(ge=1, le=10_080, description="For a timed event without an end. Default 60.")]
TimeZone = Annotated[str, Field(description="IANA time zone of start and end, e.g. Asia/Dhaka. Default UTC.")]


def _event(**values) -> Event:
    try:
        return make_event(**values)
    except CalendarError as error:
        raise ToolError(str(error)) from error


def _describe(event: Event) -> str:
    if event.all_day:
        days = (event.end - event.start).days
        last = event.end - timedelta(days=1)
        when = f"all day on {event.start}" if days == 1 else f"all day, {event.start} to {last}"
    else:
        when = f"{event.start:%Y-%m-%d %H:%M} to {event.end:%H:%M} ({event.time_zone})"
    guests = f", {len(event.attendees)} invited" if event.attendees else ""
    return f"'{event.title}', {when}{guests}."


def build_server() -> MCPServer:
    server = MCPServer(
        name="ics-calendar",
        title="Calendar invites",
        description="Make .ics calendar invitations and Google Calendar links; read .ics files.",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    @server.tool(title="Make a calendar invitation", annotations=PURE)
    def make_invite(
        title: Title,
        start: Start,
        end: End = None,
        duration_minutes: Duration = None,
        time_zone: TimeZone = "UTC",
        description: str = "",
        location: str = "",
        url: str = "",
        organizer_email: Annotated[str | None, Field(description="Needed to invite attendees.")] = None,
        organizer_name: str = "",
        attendees: Annotated[list[Attendee] | None, Field(description="People to invite.")] = None,
        reminder_minutes: Annotated[int | None, Field(ge=0, le=40_320, description="Alert this long before.")] = None,
        uid: Annotated[str | None, Field(description="Reuse an earlier invite's uid to update that event.")] = None,
    ) -> Invite:
        """An .ics calendar file for an event, and a Google Calendar link for it. With an organizer and attendees it is
        an invitation that mail apps show with Yes / Maybe / No; without, a plain event to import."""
        if attendees and not organizer_email:
            raise ToolError("Give organizer_email to invite attendees.")
        event = _event(
            title=title,
            start=start,
            end=end,
            duration_minutes=duration_minutes,
            time_zone=time_zone,
            description=description,
            location=location,
            url=url,
            reminder_minutes=reminder_minutes,
            organizer={"email": organizer_email, "name": organizer_name} if organizer_email else None,
            attendees=[item.model_dump() for item in attendees or []],
            uid=uid,
        )
        return Invite(
            summary=_describe(event),
            filename=filename(event),
            ics=to_ics(event),
            google_calendar_link=google_calendar_link(event),
            all_day=event.all_day,
            starts=as_text(event.start),
            ends=as_text(event.end),
            time_zone=event.time_zone,
        )

    @server.tool(title="Google Calendar link", annotations=PURE)
    def add_to_google_link(
        title: Title,
        start: Start,
        end: End = None,
        duration_minutes: Duration = None,
        time_zone: TimeZone = "UTC",
        description: str = "",
        location: str = "",
    ) -> GoogleLink:
        """A link that opens Google Calendar with the event filled in, for the person to save."""
        event = _event(
            title=title,
            start=start,
            end=end,
            duration_minutes=duration_minutes,
            time_zone=time_zone,
            description=description,
            location=location,
        )
        return GoogleLink(url=google_calendar_link(event))

    @server.tool(name="parse_ics", title="Read an .ics file", annotations=PURE)
    def parse_ics_file(
        ics: Annotated[str, Field(description="The text of an .ics file (up to 1 MB).")],
    ) -> ParsedCalendar:
        """Every event in an .ics file: title, times, place, organizer, attendees and whether it repeats."""
        try:
            events = parse_ics(ics)
        except CalendarError as error:
            raise ToolError(str(error)) from error
        out = [
            ParsedEvent(
                uid=event.uid,
                title=event.title,
                description=event.description,
                location=event.location,
                url=event.url,
                status=event.status,
                all_day=event.all_day,
                starts=as_text(event.start),
                ends=as_text(event.end),
                time_zone=event.time_zone,
                organizer=ParsedPerson(email=event.organizer.email, name=event.organizer.name)
                if event.organizer
                else None,
                attendees=[ParsedPerson(email=person.email, name=person.name) for person in event.attendees],
                recurrence=event.recurrence,
            )
            for event in events
        ]
        return ParsedCalendar(count=len(out), events=out)

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ics-calendar-mcp", description=__doc__)
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP address (default 127.0.0.1: this machine only)")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    server = build_server()
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
