"""The Calendar page, Home's "Coming up" and the calendar feeds: the club's own calendars (events.py: Club events,
Planning, Community), the minutes' dated Upcoming Events, chow nights and shared birthdays. Nothing here needs Google.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from . import business, chow, meetings, regions
from . import events as store
from .club import DATA, Club, show_date
from .richtext import plain, title

KINDS = {"events": "Club events", "chow": "Chow", "planning": "Planning", "community": "Community", "birthday": "Birthdays",
         "holiday": "Holidays"}


@dataclass
class Entry:
    start: dt.date
    end: dt.date  # last day, inclusive
    title: str
    kind: str
    time: str | None = None  # "7:30 PM", timed events only
    where: str | None = None
    online: str = ""  # the online meeting link (checked http(s) when saved)
    id: str | None = None  # the app event's id (editable on the page)
    repeats: bool = False
    from_minutes: bool = False  # the minutes' Upcoming Events: changed in the leader console
    starts: dt.datetime | None = None  # timed events: exact start and end (club time), for the calendar feed
    ends: dt.datetime | None = None
    occ: str | None = None  # a repeating event's original date (which date to edit)
    notes: str = ""
    zone: str = ""  # an event kept in another time zone: its times there ("Sat Jun 27 18:00 – Sun Jun 28 20:59 UTC")
    meeting: bool = False  # a date of a club meeting series: it can be cancelled or rescheduled
    change: str = ""  # that date's record: "cancelled" or "moved"
    dup: str = ""  # another entry the same day that looks like the same event (a hint; nothing is hidden)
    key: str | None = None  # an app event's original date for this entry (what a business item attaches to)
    items: list[dict] = field(default_factory=list)  # business items attached to this date: {id, line} (members only)
    near: tuple = ()  # a repeating event's dates before and after this one: (original date, the day it's held) or None each

    def days(self, lo: dt.date, hi: dt.date) -> list[dt.date]:
        """The days it covers within lo..hi (a long event is listed on each day, up to two weeks)."""
        d, out = max(self.start, lo), []
        while d <= min(self.end, hi, self.start + dt.timedelta(days=13)):
            out.append(d)
            d += dt.timedelta(days=1)
        return out


def _clock(t: dt.datetime | dt.time) -> str:
    return t.strftime("%-I:%M %p")


def _entry(o: dict, kind: str, **kw) -> Entry:
    """An Entry from an occurrence's start/end strings."""
    s = dt.datetime.fromisoformat(o["start"])
    timed = "T" in o["start"]
    f = dt.datetime.fromisoformat(o["end"]) if o.get("end") else (s + dt.timedelta(hours=store_hours()) if timed else s)
    return Entry(s.date(), f.date() if not timed else max(s.date(), (f - dt.timedelta(seconds=1)).date()), o["title"], kind,
                 _clock(s) if timed else None, o.get("where") or None, starts=s if timed else None, ends=f if timed else None,
                 notes=o.get("notes", ""), online=o.get("online", ""), **kw)


def _zone(o: dict, tz: str | None, club_tz: str) -> str:
    if not tz or tz == club_tz or "T" not in o["start"]:
        return ""
    s = dt.datetime.fromisoformat(o["start"])
    f = dt.datetime.fromisoformat(o["end"]) if o.get("end") else s + dt.timedelta(hours=store_hours())
    abbr = s.replace(tzinfo=ZoneInfo(tz)).tzname()
    return f"{s:%H:%M} – {f:%H:%M} {abbr}" if s.date() == f.date() else f"{show_date(s, 'day')} {s:%H:%M} – {show_date(f, 'day')} {f:%H:%M} {abbr}"


def store_hours() -> int:
    from .meeting import EVENT_HOURS
    return EVENT_HOURS


def _birthdays(club: Club, viewer: str, lo: dt.date, hi: dt.date) -> list[Entry]:
    """Only birthdays members chose to share with everyone (and your own), for every viewer, officers too: the
    calendar is where a club-wide greeting starts, so a private birthday never shows here. A month-only one
    shows on the 1st."""
    out = []
    for m in club.members.values():
        if not m.birthday or m.status.lower() in ("inactive", "silent key") or ("birthday" not in m.share and m.id != viewer):
            continue
        for year in range(lo.year, hi.year + 1):
            try:
                month = int(m.birthday[:2])
                if len(m.birthday) == 2:
                    d, title = dt.date(year, month, 1), f"{dt.date(2000, month, 1):%B} birthday: {m.name}"
                else:
                    day = int(m.birthday[3:5])
                    d = dt.date(year, month, 28 if (month, day) == (2, 29) and year % 4 else day)  # Feb 29 in other years: the 28th
                    title = f"Birthday: {m.name}"
            except ValueError:
                continue  # something odd typed into the sheet
            if lo <= d <= hi:
                out.append(Entry(d, d, title, "birthday"))
    return out


def kinds(club: Club) -> dict[str, str]:
    """The calendars this club has: KINDS, less chow unless that module is on, and Holidays if it picked none."""
    return {k: v for k, v in KINDS.items() if (k != "chow" or club.has("chow")) and (k != "holiday" or club.calendar.get("holidays") or club.calendar.get("extra_holidays"))}


def public_kinds(club: Club) -> list[str]:
    """The calendars an admin made public (`club.public_calendars`): shown without signing in. Never chow or birthdays."""
    return [k for k in club.info.get("public_calendars") or [] if k in store.CALS or k == "holiday"]


def due_dates(club: Club, lo: dt.date, hi: dt.date) -> list[Entry]:
    """Open business items' due dates, on the Planning calendar."""
    out = []
    off = {(e["id"], d) for e in store.load() for d, c in e.get("changes", {}).items() if c.get("cancelled")}  # cancelled dates show nothing
    for x in business.load()["items"]:
        ev = x.get("event")  # an attached item is listed under its event, unless that date is cancelled
        if x["status"] == "open" and x.get("due") and (not ev or (ev["id"], ev["date"]) in off) and lo.isoformat() <= x["due"] <= hi.isoformat():
            d = dt.date.fromisoformat(x["due"])
            who = f", looked after by {club.shown_name(x['owner'])}" if x.get("owner") else ""
            out.append(Entry(d, d, f"{plain(x['text'])[:80]}{'…' if len(plain(x['text'])) > 80 else ''} (due)", "planning", id=f"due-{x['id']}",
                             notes=f"An open business item{who}. It's on the Business page."))
    return out


def elections(club: Club, lo: dt.date, hi: dt.date) -> list[Entry]:
    """Election days of the club's region (club.yaml calendar: elections), on the Community calendar."""
    return [Entry(d, d, name, "community", id=f"election-{d}", notes=notes)
            for d, name, notes in regions.elections(club.calendar.get("elections"), lo, hi)]


def holidays(club: Club, lo: dt.date, hi: dt.date) -> list[Entry]:
    """Holidays of the club's region (club.yaml calendar: holidays), on the Holidays calendar."""
    return [Entry(d, d, name, "holiday") for d, name in regions.holidays(club.calendar.get("holidays"), lo, hi, club.calendar.get("extra_holidays"))]


def entries(club: Club, archive, viewer: str | None, lo: dt.date, hi: dt.date, public: bool = False) -> tuple[list[Entry], None]:
    """Everything between lo and hi (inclusive), sorted. public: only the public calendars, no chow or birthdays.
    (The second value is kept for callers that show a note; with no outside calendar to reach, there's none.)"""
    out: list[Entry] = []
    store.ensure_meeting(club)
    kinds = public_kinds(club) if public else list(store.CALS)
    tz = club.timezone
    evs = store.load()
    attached = {} if public else business.load()  # members see the items attached to an event's dates
    rel = {x["id"] for x in attached.get("items", []) if x.get("due_offset") is not None and x["due"]}  # due from their event: Detach clears it
    for e in evs:
        if e["cal"] not in kinds:
            continue
        pad = store.reach(e)  # a date moved to another day, or another zone's date, can land in the range from outside it
        for d in store.dates(e, lo - pad, hi + pad):
            o = store.occurrence(e, d)
            rec = e.get("changes", {}).get(d.isoformat(), {}) if e.get("meeting") else {}
            if rec.get("cancelled"):  # a cancelled meeting stays on its date, as "No meeting"
                o = {**o, "title": "No meeting" + (f" ({rec['reason']})" if rec.get("reason") and not public else "")}
            x = _entry(store.in_zone(o, e.get("tz"), tz), e["cal"], id=e["id"], repeats=bool(e.get("repeat")),
                       occ=d.isoformat() if e.get("repeat") else None, zone=_zone(o, e.get("tz"), tz),
                       meeting=bool(e.get("meeting")), change="cancelled" if rec.get("cancelled") else "moved" if rec.get("moved") else "")
            if x.end >= lo and x.start <= hi:
                x.key = d.isoformat()
                if attached and not rec.get("cancelled"):
                    x.items = [{"id": i["id"], "line": business.item_line(i, x.start.isoformat()), "body": business.item_line(i, x.start.isoformat(), mark=False), "done": i["done"], "dropped": i["dropped"], "text": " ".join(business.plain(i["text"]).split()), "mine": i["owner"] == viewer, "rel": i["id"] in rel, "due": i["due"]}
                               for i in business.event_items(attached, club, e["id"], x.key)]
                out.append(x)
    minutes = []  # the minutes' dated Upcoming Events, on the calendar the leader picked (Club events by default)
    for i in (archive.meetings[0].items("Upcoming Events") if archive.meetings else []):  # the newest list (a draft counts)
        if i.when and (i.cal or "events") in kinds:
            _s, f, all_day = i.span()
            o = {"title": title(i.text), "start": i.when, "end": i.until or (None if all_day else f.strftime("%Y-%m-%dT%H:%M"))}
            x = _entry(o, i.cal or "events", from_minutes=True)
            if x.end >= lo and x.start <= hi:
                minutes.append(x)
    if "planning" in kinds and not public:
        out += due_dates(club, lo, hi)
    if "holiday" in public_kinds(club) or not public:
        out += holidays(club, lo, hi)
    if "community" in kinds:
        out += elections(club, lo, hi)
    if not public:
        at = dt.time.fromisoformat((meetings.first(club) or (0, "00:00"))[1])
        for d, x in chow.upcoming(chow.load(), lo, n=400) if club.has("chow") else []:
            if d > hi.isoformat():
                break
            if x.get("status") != "none":
                day = dt.date.fromisoformat(d)
                t = dt.datetime.combine(day, at)
                out.append(Entry(day, day, f"Chow: {club.name(x['member']) if x.get('member') else 'open'}", "chow", _clock(at),
                                 starts=t, ends=t + dt.timedelta(hours=2)))
        out += _birthdays(club, viewer, lo, hi)
    # unless the same event is already there (added from the console's calendar list: "Fox hunt, the park" for "Fox hunt")
    out += [x for x in minutes if not any(y.start == x.start and x.title.lower().startswith(y.title.lower()) for y in out)]
    out.sort(key=_order)
    mark_duplicates(out)
    return out, None


# Words that don't tell two events apart: "Club meeting" and "ARES meeting" aren't the same event
SMALL = {"the", "and", "for", "with", "at", "on", "in", "of", "an", "to", "meeting", "net", "session", "weekly", "monthly"}


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 1 and w not in SMALL}


def similar(a: str, b: str) -> bool:
    """Two titles that look like the same event: at least half the words of the shorter one are in the other
    ("VE testing" and "VE Testing session at the library"), or the same title ("Weekly net" twice, all of it
    general words). The console has the same check (console.js)."""
    if a.strip() and a.strip().lower() == b.strip().lower():
        return True
    x, y = _words(a), _words(b)
    return bool(x and y) and len(x & y) * 2 >= min(len(x), len(y))


def mark_duplicates(items: list[Entry]) -> None:
    """Flag entries that start the same day and look alike, for the Calendar page to highlight. Chow and birthdays
    are left alone (their titles are made by the app), and so is a club meeting next to a Planning entry: that's
    a note about the meeting ("Annual meeting"), not a copy of it."""
    day: dict[dt.date, list[Entry]] = {}
    for e in items:
        if e.kind not in ("chow", "birthday"):
            day.setdefault(e.start, []).append(e)
    for es in day.values():
        for i, a in enumerate(es):
            for b in es[i + 1:]:
                if {a.kind, b.kind} == {"planning", "events"} and (a.meeting or b.meeting):
                    continue
                if similar(a.title, b.title):
                    a.dup, b.dup = a.dup or b.title, b.dup or a.title


def _order(e: Entry):
    return e.start, e.time is not None, e.starts.time() if e.starts else dt.time(), e.title


# ---------------- subscribing from a calendar app (.ics feeds) ----------------

def feed_token(mid: str, reset: bool = False) -> str:
    """The secret in a member's private feed address (calendar-feeds.json). reset: a new one; the old link stops working."""
    import secrets
    with _feeds() as tokens:
        if reset or mid not in tokens:
            tokens[mid] = secrets.token_urlsafe(24)
        return tokens[mid]


def forget_feed(mid: str) -> None:
    """A member's feed address gone (they left): the link stops working."""
    with _feeds() as tokens:
        tokens.pop(mid, None)


@contextlib.contextmanager
def _feeds():
    """calendar-feeds.json, read and written back under a lock: the web app and the daily job both change it."""
    import fcntl
    p = DATA / "calendar-feeds.json"
    with open(DATA / "calendar-feeds.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        tokens = json.loads(p.read_text()) if p.exists() else {}
        before = dict(tokens)
        yield tokens
        if tokens != before:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(tokens))
            tmp.chmod(0o600)
            tmp.replace(p)


def member_for_feed(token: str) -> str | None:
    import hmac
    p = DATA / "calendar-feeds.json"
    tokens = json.loads(p.read_text()) if p.exists() else {}
    return next((m for m, t in tokens.items() if hmac.compare_digest(t.encode(), token.encode())), None)


def _ics_text(v: str) -> str:
    return v.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """iCalendar lines are at most 75 bytes; longer ones continue on lines starting with a space."""
    out, b = [], line.encode()
    while len(b) > 75:
        cut = 75 if not out else 74
        while cut and (b[cut] & 0xC0) == 0x80:  # don't split a UTF-8 character
            cut -= 1
        out.append(b[:cut].decode())
        b = b[cut:]
    out.append(b.decode())
    return "\r\n ".join(out)


def ics(items: list[Entry], name: str, tz: str, members: bool = False) -> str:
    """An iCalendar file of these entries, for Apple Calendar, Outlook, Google and phones to subscribe to. members: a
    member's own feed (notes and attached items in the description), not the public one."""
    import hashlib
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Club Minutes//Club calendar//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_ics_text(name)}", f"X-WR-TIMEZONE:{tz}", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    for e in items:
        uid = hashlib.sha1(f"{e.kind}|{e.id or e.title}|{e.start}".encode()).hexdigest()
        lines += ["BEGIN:VEVENT", f"UID:{uid}@club-minutes", f"DTSTAMP:{stamp}", f"SUMMARY:{_ics_text(e.title)}",
                  f"CATEGORIES:{_ics_text(KINDS[e.kind])}"]
        if e.starts:
            lines += [f"DTSTART;TZID={tz}:{e.starts:%Y%m%dT%H%M%S}", f"DTEND;TZID={tz}:{e.ends:%Y%m%dT%H%M%S}"]
        else:
            lines += [f"DTSTART;VALUE=DATE:{e.start:%Y%m%d}", f"DTEND;VALUE=DATE:{e.end + dt.timedelta(days=1):%Y%m%d}"]
        if not e.id or e.id.startswith(("due-", "election-")):  # made by the app (chow, birthdays, holidays, elections, due dates, the minutes' list): an import of this file leaves it out
            lines.append("X-CLUB-MINUTES-MADE:TRUE")
        if e.where:
            lines.append(f"LOCATION:{_ics_text(e.where)}")
        if e.online:  # URL for the apps that show it; DESCRIPTION for the many (Google among them) that don't
            lines.append(f"URL:{e.online}")
        # a member's feed also carries the notes and the items attached to the event; the public feed never does (they name members)
        text = [*([e.notes] if members and e.notes else []), *(i["line"] for i in e.items if members),
                *(["Join online: " + e.online] if e.online else [])]
        if text:
            lines.append(f"DESCRIPTION:{_ics_text(chr(10).join(text))}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
