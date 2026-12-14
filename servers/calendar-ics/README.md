# ics-calendar-mcp

An MCP server that makes calendar events people can add in one click: an `.ics` invitation that works in Outlook, Apple
Calendar, Gmail and Thunderbird, and an "Add to Google Calendar" link. It reads `.ics` files too. Any IANA time zone,
all-day or timed, with organizer, attendees and a reminder.

It needs no account, no network and no API key. It sends and saves nothing: your AI tool or app decides what to do with
the file.

## Tools

| Tool | What it does |
|---|---|
| `make_invite` | An `.ics` file and a Google Calendar link. With `organizer_email` and `attendees`, it makes an invitation (`METHOD:REQUEST`) that mail apps show with Yes / Maybe / No. Without them, a plain event to import |
| `add_to_google_link` | Only the Google Calendar link |
| `parse_ics` | Every event in an `.ics` file: title, times, time zone, place, organizer, attendees, and the `RRULE` if it repeats |

Dates and times are ISO 8601. `2026-12-20` is an all-day event, and its `end` is the last day. `2026-12-20T10:00` is
a time in `time_zone`. A timed event ends at `end` or after `duration_minutes`, which defaults to 60. All tools are
read-only and give the same answer each time.

## Install and run

```bash
pip install ./servers/calendar-ics        # from this repository
ics-calendar-mcp                          # stdio, for local clients
ics-calendar-mcp --http --port 8000       # Streamable HTTP at http://127.0.0.1:8000/mcp
```

`--http` binds to `127.0.0.1` unless you pass `--host`. Put it behind your own authentication before exposing it.

### Claude Code

```bash
claude mcp add ics-calendar -- ics-calendar-mcp
```

### Claude Desktop

```json
{ "mcpServers": { "ics-calendar": { "command": "ics-calendar-mcp" } } }
```

## Example

> "Invite a@example.org and b@example.org to a lake clean-up on 20 December at 10:00 Dhaka time for 90 minutes, with a
> reminder the day before."

`make_invite` returns `lake-clean-up.ics` with `DTSTART:20261220T040000Z`, both attendees, a `TRIGGER:-P1D` alarm, and
a Google Calendar link with `ctz=Asia/Dhaka`.

## Details

- Times are written in UTC (`…Z`), which every calendar reads the same way, so the file needs no `VTIMEZONE` block. The
  event's zone is used for the Google link and kept in the result.
- Text is escaped and lines are folded at 75 octets (RFC 5545) without splitting a multi-byte character, so Bangla, Arabic
  or emoji titles survive.
- Line breaks and quotes are removed from names, so a name cannot add a property such as an extra attendee.
- `parse_ics` reads UTC times, `TZID=` zones and floating times, and skips alarms inside an event. It accepts files up to
  1 MB and reads at most 500 events.
- On Windows, the zones come from the `tzdata` package, which is installed with this server.

## Develop

```bash
pip install -e "./servers/calendar-ics[test]"
cd servers/calendar-ics && pytest && ruff check . && ruff format --check .
```

Licensed under Apache-2.0. This server was first written for [TerraLink](https://github.com/AfrinJahanEra/TerraLink), MagoByte's
wetland-monitoring app, which sends task deadlines and meetings as invitations.
