"""iCalendar (RFC 5545) events: build an invitation, read one back, and make an "Add to Google Calendar" link.

Pure functions with no network and no MCP, so they can be used and tested on their own. Times are written in UTC
(`...Z`), which every calendar app reads the same way, so no VTIMEZONE block is needed; the event's own time zone is
kept for the Google link and for reading the result back.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PRODID = "-//ics-calendar-mcp//EN"
MAX_ICS_BYTES = 1_000_000
MAX_EVENTS = 500
MAX_ATTENDEES = 200
EMAIL = re.compile(r"^[^@\s<>\"]+@[^@\s<>\"]+\.[^@\s<>\"]+$")


class CalendarError(ValueError):
    """Bad input, in words a person can act on."""


@dataclass(frozen=True)
class Person:
    email: str
    name: str = ""


@dataclass(frozen=True)
class Event:
    title: str
    start: date | datetime  # a date for an all-day event, else an aware datetime
    end: date | datetime  # exclusive: an all-day event on 20 Dec ends on 21 Dec
    time_zone: str = "UTC"
    description: str = ""
    location: str = ""
    url: str = ""
    uid: str = field(default_factory=lambda: f"{uuid.uuid4()}@ics-calendar-mcp")
    reminder_minutes: int | None = None
    organizer: Person | None = None
    attendees: tuple[Person, ...] = ()

    @property
    def all_day(self) -> bool:
        return not isinstance(self.start, datetime)


# --- reading what people and AI tools send ----------------------------------------------------------------------------


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo((name or "UTC").strip())
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise CalendarError(
            f"Unknown time zone '{name}'. Use an IANA name such as Asia/Dhaka or Europe/London."
        ) from error


def _when(value: str, tz: ZoneInfo) -> date | datetime:
    text = (value or "").strip()
    if not text:
        raise CalendarError("Give a start, as a date (2026-12-20) or a date and time (2026-12-20T10:00).")
    try:
        if "T" not in text and " " not in text:
            return date.fromisoformat(text)
        moment = datetime.fromisoformat(text.replace(" ", "T", 1))
    except ValueError as error:
        raise CalendarError(
            f"'{value}' is not a date or time in ISO form, e.g. 2026-12-20 or 2026-12-20T10:00."
        ) from error
    return moment if moment.tzinfo else moment.replace(tzinfo=tz)


def _person(value: Person | dict | str, what: str) -> Person:
    if isinstance(value, str):
        value = Person(email=value)
    elif isinstance(value, dict):
        value = Person(email=str(value.get("email", "")), name=str(value.get("name") or ""))
    email = value.email.strip()
    if not EMAIL.match(email):
        raise CalendarError(f"The {what}'s email '{email}' does not look like an email address.")
    # A line break in a name or address would start a new iCalendar property.
    name = re.sub(r"[\r\n\"]", " ", value.name).strip()
    return Person(email=email, name=name)


def make_event(
    title: str,
    start: str,
    *,
    end: str | None = None,
    duration_minutes: int | None = None,
    time_zone: str = "UTC",
    description: str = "",
    location: str = "",
    url: str = "",
    reminder_minutes: int | None = None,
    organizer: Person | dict | str | None = None,
    attendees: list[Person | dict | str] | None = None,
    uid: str | None = None,
) -> Event:
    """An event from the kind of values a person types. A start without a time makes an all-day event; then `end` is
    the last day (inclusive). A timed event ends at `end`, or after `duration_minutes` (60 if neither is given)."""
    title = (title or "").strip()
    if not title:
        raise CalendarError("Give the event a title.")
    tz = zone(time_zone)
    begins = _when(start, tz)
    if isinstance(begins, datetime):
        if end:
            ends = _when(end, tz)
            if not isinstance(ends, datetime):
                raise CalendarError("A timed event needs its end as a time too, e.g. 2026-12-20T11:30.")
        else:
            ends = begins + timedelta(minutes=duration_minutes or 60)
        if ends <= begins:
            raise CalendarError("The event must end after it starts.")
    else:
        last = _when(end, tz) if end else begins
        if isinstance(last, datetime):
            raise CalendarError("An all-day event needs its end as a date too, e.g. 2026-12-21.")
        if last < begins:
            raise CalendarError("The last day comes before the first.")
        ends = last + timedelta(days=1)
    if reminder_minutes is not None and not 0 <= reminder_minutes <= 40_320:
        raise CalendarError("A reminder can be from 0 minutes to 4 weeks before.")
    people = [_person(item, "attendee") for item in attendees or []]
    if len(people) > MAX_ATTENDEES:
        raise CalendarError(f"At most {MAX_ATTENDEES} attendees.")
    return Event(
        title=title,
        start=begins,
        end=ends,
        time_zone=tz.key,
        description=description or "",
        location=location or "",
        url=(url or "").strip(),
        reminder_minutes=reminder_minutes,
        organizer=_person(organizer, "organizer") if organizer else None,
        attendees=tuple(people),
        **({"uid": uid.strip()} if uid and uid.strip() else {}),
    )


# --- writing ----------------------------------------------------------------------------------------------------------


def escape_text(value: str | None) -> str:
    """RFC 5545 §3.3.11: backslash, newline, comma and semicolon are escaped."""
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def fold(line: str) -> list[str]:
    """RFC 5545 §3.1: lines of at most 75 octets; a longer one continues on the next line after a single space.
    Never splits a multi-byte character."""
    out, current = [], ""
    for char in line:
        if len((current + char).encode()) > (75 if not out else 74):
            out.append(current)
            current = ""
        current += char
    out.append(current)
    return [out[0], *[" " + part for part in out[1:]]]


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _day(day: date) -> str:
    return day.strftime("%Y%m%d")


def _cn(person: Person) -> str:
    return f'CN="{person.name or person.email}"'


def to_ics(event: Event, *, method: str | None = None, now: datetime | None = None) -> str:
    """The event as an .ics file. With an organizer and attendees it is an invitation (METHOD:REQUEST) that mail apps
    show with Yes / Maybe / No; otherwise a plain event to import (METHOD:PUBLISH)."""
    method = method or ("REQUEST" if event.organizer and event.attendees else "PUBLISH")
    if method == "REQUEST" and not event.organizer:
        raise CalendarError("An invitation needs an organizer.")
    when = (
        [f"DTSTART;VALUE=DATE:{_day(event.start)}", f"DTEND;VALUE=DATE:{_day(event.end)}"]
        if event.all_day
        else [f"DTSTART:{_utc(event.start)}", f"DTEND:{_utc(event.end)}"]
    )
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        f"METHOD:{method}",
        "BEGIN:VEVENT",
        f"UID:{escape_text(event.uid)}",
        f"DTSTAMP:{_utc(now or datetime.now(UTC))}",
        *when,
        f"SUMMARY:{escape_text(event.title)}",
    ]
    if event.description:
        lines.append(f"DESCRIPTION:{escape_text(event.description)}")
    if event.location:
        lines.append(f"LOCATION:{escape_text(event.location)}")
    if event.url:
        lines.append(f"URL:{event.url}")
    if event.organizer:
        lines.append(f"ORGANIZER;{_cn(event.organizer)}:mailto:{event.organizer.email}")
    for person in event.attendees:
        lines.append(
            f"ATTENDEE;{_cn(person)};ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{person.email}"
        )
    lines += ["SEQUENCE:0", "STATUS:CONFIRMED"]
    if event.reminder_minutes is not None:
        minutes = event.reminder_minutes
        trigger = f"-P{minutes // 1440}D" if minutes and minutes % 1440 == 0 else f"-PT{minutes}M"
        lines += [
            "BEGIN:VALARM",
            f"TRIGGER:{trigger}",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{escape_text('Reminder: ' + event.title)}",
            "END:VALARM",
        ]
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(part for line in lines for part in fold(line)) + "\r\n"


def google_calendar_link(event: Event) -> str:
    """A link that opens Google Calendar with the event filled in, ready to save."""
    dates = f"{_day(event.start)}/{_day(event.end)}" if event.all_day else f"{_utc(event.start)}/{_utc(event.end)}"
    params = {"action": "TEMPLATE", "text": event.title, "dates": dates}
    if event.description:
        params["details"] = event.description
    if event.location:
        params["location"] = event.location
    if not event.all_day:
        params["ctz"] = event.time_zone
    return "https://calendar.google.com/calendar/render?" + urlencode(params)


def filename(event: Event) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", event.title).strip("-").lower()[:60] or "event"
    return f"{stem}.ics"


# --- reading ----------------------------------------------------------------------------------------------------------


@dataclass
class ParsedEvent:
    uid: str = ""
    title: str = ""
    description: str = ""
    location: str = ""
    url: str = ""
    status: str = ""
    all_day: bool = False
    start: date | datetime | None = None
    end: date | datetime | None = None
    time_zone: str | None = None
    organizer: Person | None = None
    attendees: list[Person] = field(default_factory=list)
    recurrence: str | None = None


def unescape_text(value: str) -> str:
    out, chars = [], iter(value)
    for char in chars:
        if char != "\\":
            out.append(char)
            continue
        following = next(chars, "")
        out.append("\n" if following in "nN" else following)
    return "".join(out)


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _split(line: str) -> tuple[str, dict[str, str], str]:
    """NAME;PARAM=VALUE;PARAM="QUOTED:VALUE":value. A colon inside quotes is not the separator."""
    quoted, cut = False, -1
    for i, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif char == ":" and not quoted:
            cut = i
            break
    if cut < 0:
        return line.upper(), {}, ""
    head, value = line[:cut], line[cut + 1 :]
    name, *params = re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', head)
    parsed = {}
    for param in params:
        key, _, val = param.partition("=")
        parsed[key.upper()] = val.strip('"')
    return name.upper(), parsed, value


def _time(value: str, params: dict[str, str]) -> tuple[date | datetime, str | None]:
    value = value.strip()
    try:
        if params.get("VALUE") == "DATE" or len(value) == 8:
            return datetime.strptime(value[:8], "%Y%m%d").date(), None
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), "UTC"
        naive = datetime.strptime(value, "%Y%m%dT%H%M%S")
    except ValueError as error:
        raise CalendarError(f"'{value}' is not an iCalendar date or time.") from error
    tzid = params.get("TZID")
    if tzid:
        try:
            return naive.replace(tzinfo=ZoneInfo(tzid)), tzid
        except (ZoneInfoNotFoundError, ValueError):
            return naive, tzid  # a Windows zone name such as "Bangladesh Standard Time": kept as written
    return naive, None  # "floating": the same wall-clock time everywhere


def _mail(value: str) -> str:
    return re.sub(r"(?i)^mailto:", "", value.strip())


def parse_ics(text: str) -> list[ParsedEvent]:
    """Every VEVENT in an .ics file. Times come back as they were written (UTC, a named zone, or floating)."""
    if len((text or "").encode()) > MAX_ICS_BYTES:
        raise CalendarError(f"That calendar is larger than {MAX_ICS_BYTES // 1000} kB.")
    lines = _unfold(text or "")
    if not lines or lines[0].strip().upper() != "BEGIN:VCALENDAR":
        raise CalendarError("That is not an iCalendar file: it should start with BEGIN:VCALENDAR.")
    events: list[ParsedEvent] = []
    current: ParsedEvent | None = None
    depth = 0  # inside a VALARM or other block within the event
    for line in lines:
        name, params, value = _split(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            current, depth = ParsedEvent(), 0
            continue
        if current is None:
            continue
        if name == "BEGIN":
            depth += 1
        elif name == "END" and value.upper() == "VEVENT":
            events.append(current)
            current = None
            if len(events) > MAX_EVENTS:
                raise CalendarError(f"At most {MAX_EVENTS} events are read from one file.")
        elif name == "END":
            depth = max(depth - 1, 0)
        elif depth:
            continue
        elif name == "UID":
            current.uid = value
        elif name == "SUMMARY":
            current.title = unescape_text(value)
        elif name == "DESCRIPTION":
            current.description = unescape_text(value)
        elif name == "LOCATION":
            current.location = unescape_text(value)
        elif name == "URL":
            current.url = value
        elif name == "STATUS":
            current.status = value.upper()
        elif name == "RRULE":
            current.recurrence = value
        elif name in ("DTSTART", "DTEND"):
            moment, tzid = _time(value, params)
            setattr(current, "start" if name == "DTSTART" else "end", moment)
            if name == "DTSTART":
                current.all_day = not isinstance(moment, datetime)
                current.time_zone = tzid
        elif name == "ORGANIZER":
            current.organizer = Person(email=_mail(value), name=params.get("CN", ""))
        elif name == "ATTENDEE":
            current.attendees.append(Person(email=_mail(value), name=params.get("CN", "")))
    for event in events:
        if event.end is None and event.start is not None:
            event.end = event.start + timedelta(days=1) if event.all_day else event.start
    return events


def as_text(moment: date | datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.isoformat()


__all__ = [
    "CalendarError",
    "Event",
    "ParsedEvent",
    "Person",
    "as_text",
    "escape_text",
    "filename",
    "fold",
    "google_calendar_link",
    "make_event",
    "parse_ics",
    "to_ics",
    "zone",
]
