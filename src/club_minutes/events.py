"""The club calendars, kept by the app: events on the Club events, Planning and Community calendars.

events.json in the data folder: {"events": [event, ...]}. An event:
    id, cal ("events" | "planning" | "community"), title, where, online (a meeting link, http(s) only), notes,
    start: "YYYY-MM-DD" (all day) or "YYYY-MM-DDTHH:MM", end: the same forms or None (the first date's end),
    repeat: None or {"freq": "daily" | "weekly" | "monthly" | "monthly_weekday" | "yearly" | "yearly_weekday", "interval": 1,
                     "last": False, "until": "YYYY-MM-DD" or None, "weeks": [1, 3] (monthly_weekday on several weeks:
                     the 1st and 3rd Tuesday; with it, "last" adds the last one), "days": [1, 3] (weekly on several days,
                     Monday 0: Tuesday and Thursday), "count": 10 (it ends after that many dates: "until" is the last one)},
    skip: [dates taken out of a repeating event], changes: {date: {title, where, notes, start, end}} (one date changed),
    tz: the IANA time zone start/end are in (timed events), when not the club's (club.yaml timezone), e.g. "UTC",
    uid: the .ics UID it was imported from, if any,
    quiet: left out of the leader console's "From the calendar" list (default: only the weekly meeting),
    (A business item attached to one date is kept in business.json: item["event"] = {"id", "date"}, the date being the
    occurrence's original date. change, delete and import_ics take the items, so they follow the event. An item can be due
    `due_offset` days from the day that date is held: its `due` is recomputed whenever that day can change, by `redue`.)
    meeting: True on a Club events series that is a club meeting (meetings.py: its dates are the meeting nights, and
    `changes` can hold a date's cancel or move record), chow: chow goes with that meeting (default True).
"""
from __future__ import annotations

import calendar as monthcal
import datetime as dt
import fcntl
import html
import json
import re
import secrets
import time
from contextlib import contextmanager
from zoneinfo import ZoneInfo, available_timezones

from . import atomic, auth
from .club import DATA, show_date

CALS = {"events": "Club events", "planning": "Planning", "community": "Community"}
WEEKSETS = {"weekend": (5, 6), "mwf": (0, 2, 4), "tuth": (1, 3), "weekdays": (0, 1, 2, 3, 4)}  # the form's "on Saturday & Sunday" and the like
REPEATS = ("", "daily", "weekly", "biweekly", *WEEKSETS, "weekly_days", "monthly", "monthly_weekday", "monthly_last", "monthly_weeks", "yearly",
           "yearly_weekday")  # the form's choices
UNITS = {"daily": "day", "weekly": "week", "biweekly": "week", **dict.fromkeys(WEEKSETS, "week"), "weekly_days": "week", "monthly": "month",
         "monthly_weekday": "month", "monthly_last": "month", "monthly_weeks": "month", "yearly": "year", "yearly_weekday": "year"}  # the form's "every 2 [week]": which choices go with each
DAYNAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SCOPES = {"this": "This date only", "following": "This and following dates", "all": "Every date"}
ORDINAL = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}
ONLINE_RE = re.compile(r"https?://[^\s<>\"']+")  # only a web link: it becomes a link's href
FIELDS = ("title", "where", "online", "notes", "start", "end")


# ---------------- storage ----------------

def _path():
    return DATA / "events.json"


@contextmanager
def locked():
    """One change at a time (the web app has several threads)."""
    with open(DATA / "events.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def load() -> list[dict]:
    p = _path()
    return json.loads(p.read_text())["events"] if p.exists() else []


def save(evs: list[dict]) -> None:
    atomic.write(_path(), json.dumps({"events": evs}, indent=1))


def ensure_meeting(club) -> None:
    """On a new install, put the weekly meeting on the Club events calendar once, from club.yaml's seed (meeting_day and
    meeting_time), as a real repeating event leaders can change. No seed: nothing made. Not again if a leader deletes it."""
    marker = DATA / "events-meeting-added"
    if marker.exists() or club.meeting_weekday is None or club.meeting_time is None:
        return
    with locked():
        if marker.exists():
            return
        wd = club.meeting_weekday
        today = dt.date.today()
        first = today + dt.timedelta(days=(wd - today.weekday()) % 7)
        at = club.meeting_time
        start = dt.datetime.fromisoformat(f"{first}T{at}")
        evs = load()
        e = add(evs, "events", {"title": f"{club.label} meeting", "where": "", "notes": "",
                                "start": _iso(start, True), "end": _iso(start + dt.timedelta(hours=2), True),
                                "repeat": {"freq": "weekly", "interval": 1, "last": False, "until": None}}, "the app")
        e["meeting"] = True
        save(evs)
        marker.write_text(e["id"])


def quiet(e: dict) -> bool:
    """Left out of the console's read-out: ticked on the event, or the weekly meeting unless unticked."""
    return e.get("quiet", bool(e.get("meeting")))


def get(evs: list[dict], eid: str) -> dict:
    e = next((x for x in evs if x["id"] == eid), None)
    if not e:
        raise KeyError(eid)
    return e


# ---------------- dates ----------------

def _dt(v: str) -> dt.datetime:
    return dt.datetime.fromisoformat(v)


def _iso(d: dt.datetime, timed: bool) -> str:
    return d.strftime("%Y-%m-%dT%H:%M") if timed else d.date().isoformat()


def length(e: dict) -> dt.timedelta:
    """How long each date lasts (for all-day events, the extra days)."""
    return _dt(e["end"]) - _dt(e["start"]) if e.get("end") else dt.timedelta(0)


def _and(names: list[str]) -> str:
    return " & ".join(names) if len(names) < 3 else f"{', '.join(names[:-1])} & {names[-1]}"


def repeat_label(start: str, r: dict | None) -> str:
    if not r:
        return "Doesn't repeat"
    d = _dt(start)
    n = r.get("interval", 1)
    ends = f", {r['count']} times" if r.get("count") else f", until {show_date(_dt(r['until']).date())}" if r.get("until") else ""
    if r.get("weeks"):  # "Monthly on the 1st, 3rd and last Tuesday"
        names = [ORDINAL[k] for k in r["weeks"]] + (["last"] if r.get("last") else [])
        every = f"Monthly on the {', '.join(names[:-1])} and {names[-1]} {d:%A}".replace("the  and ", "the ")
        return every.replace("Monthly", f"Every {n} months" if n > 1 else "Monthly") + ends
    if r.get("days"):  # "Every week on Tuesday & Thursday", "Every 2 weeks on weekdays"
        on = "weekdays" if tuple(r["days"]) == WEEKSETS["weekdays"] else _and([DAYNAMES[k] for k in r["days"]])
        return f"Every {'week' if n == 1 else f'{n} weeks'} on {on}{ends}"
    every = {"daily": "Every day" if r.get("interval", 1) == 1 else f"Every {r['interval']} days",
             "weekly": f"Every {d:%A}" if r.get("interval", 1) == 1 else f"Every {r['interval']} weeks on {d:%A}",
             "monthly": f"Monthly on the {d.day}{'th' if 10 <= d.day % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(d.day % 10, 'th')}",
             "monthly_weekday": f"Monthly on the {'last' if r.get('last') else ORDINAL.get((d.day - 1) // 7 + 1, 'last')} {d:%A}",
             "yearly": f"Every year on {show_date(d.date(), 'long')}",
             "yearly_weekday": f"Every year on the {'last' if r.get('last') else ORDINAL.get((d.day - 1) // 7 + 1, 'last')} {d:%A} of {d:%B}"}[r["freq"]]
    if n > 1:  # every 3 months, every 2 years
        every = every.replace("Monthly", f"Every {n} months").replace("Every year", f"Every {n} years")
    return every + ends


def _nth_weekday(year: int, month: int, weekday: int, n: int, last: bool) -> dt.date | None:
    days = [d for d in range(1, monthcal.monthrange(year, month)[1] + 1) if dt.date(year, month, d).weekday() == weekday]
    if last:
        return dt.date(year, month, days[-1])
    return dt.date(year, month, days[n - 1]) if n <= len(days) else None


def dates(e: dict, lo: dt.date, hi: dt.date) -> list[dt.date]:
    """The original dates of an event that fall in lo..hi (counting multi-day events by their first day),
    skipped dates left out."""
    first = _dt(e["start"]).date()
    r = e.get("repeat")
    span = length(e).days
    if not r:
        return [first] if lo - dt.timedelta(days=span) <= first <= hi else []
    until = min(hi, dt.date.fromisoformat(r["until"])) if r.get("until") else hi
    lo = max(lo - dt.timedelta(days=span), first)
    out, n = [], r.get("interval", 1)
    if r.get("days"):  # weekly on several days: every n-th week from the start's, each of its days
        monday = first - dt.timedelta(days=first.weekday())
        w = monday + dt.timedelta(days=max(0, (lo - monday).days // (7 * n)) * 7 * n)
        while w <= until:
            out += [d for k in r["days"] if lo <= (d := w + dt.timedelta(days=k)) <= until]
            w += dt.timedelta(days=7 * n)
    elif r["freq"] in ("weekly", "daily"):
        step = (7 if r["freq"] == "weekly" else 1) * n
        k = max(0, -(-((lo - first).days) // step))
        d = first + dt.timedelta(days=k * step)
        while d <= until:
            out.append(d)
            d += dt.timedelta(days=step)
    else:
        nth, months = (first.day - 1) // 7 + 1, 12 * n if r["freq"] in ("yearly", "yearly_weekday") else n
        i = 0
        while True:
            y, m = divmod(first.month - 1 + i * months, 12)
            y, m = first.year + y, m + 1
            if dt.date(y, m, 1) > until:
                break
            if r.get("weeks"):  # several weeks of the month (and maybe the last)
                ds = sorted({_nth_weekday(y, m, first.weekday(), k, False) for k in r["weeks"]} - {None}
                            | ({_nth_weekday(y, m, first.weekday(), 0, True)} if r.get("last") else set()))
            elif r["freq"] in ("monthly_weekday", "yearly_weekday"):
                ds = [_nth_weekday(y, m, first.weekday(), nth, r.get("last", False))]
            else:
                ds = [dt.date(y, m, first.day) if first.day <= monthcal.monthrange(y, m)[1] else None]
            out += [d for d in ds if d and lo <= d <= until]
            i += 1
    skip = set(e.get("skip", []))
    return [d for d in out if d.isoformat() not in skip]


def last_of(start: str, repeat: dict, count: int) -> str | None:
    """The date of a repeat's count-th date ("occurs 10 times"; skipped dates count too), as its until."""
    r = {**repeat, "until": None}
    first = _dt(start).date()
    per = 1 if r.get("days") or r["freq"] == "daily" else 7 if r["freq"] == "weekly" else 31 if r["freq"].startswith("monthly") else 366
    hi = min(dt.date(9999, 12, 31) - dt.timedelta(days=400), first + dt.timedelta(days=per * r.get("interval", 1) * count * (7 if r.get("days") else 1) + 31))
    got = dates({"start": start, "end": None, "repeat": r}, first, hi)
    return got[min(count, len(got)) - 1].isoformat() if got else None


def nearby(e: dict, d: dt.date) -> tuple[dt.date | None, dt.date | None]:
    """A repeating event's dates before and after its date d (original dates; deleted ones left out)."""
    r = e.get("repeat") or {}
    far = dt.timedelta(days=366 * r.get("interval", 1) + 31)  # a yearly one every n years is the furthest apart
    before = dates(e, d - far, d - dt.timedelta(days=1))
    after = dates(e, d + dt.timedelta(days=1), d + far)
    return before[-1] if before else None, after[0] if after else None


def reach(e: dict) -> dt.timedelta:
    """How far a date of this event can sit from its original date: a day (another time zone) plus the
    furthest any one date was moved. Look that much either side of a range, then keep what lands in it."""
    return dt.timedelta(days=1 + max((abs((_dt(c["start"]).date() - dt.date.fromisoformat(d)).days)
                                      for d, c in e.get("changes", {}).items() if "start" in c), default=0))  # a cancel record has no start


def occurrence(e: dict, d: dt.date) -> dict:
    """The event as it is on date d (an original date): moved to that day, with any one-date changes."""
    start = _dt(e["start"])
    timed = "T" in e["start"]
    moved = dt.datetime.combine(d, start.time())
    o = {"title": e["title"], "where": e.get("where", ""), "online": e.get("online", ""), "notes": e.get("notes", ""),
         "start": _iso(moved, timed), "end": _iso(moved + length(e), timed) if e.get("end") else None}
    return {**o, **e.get("changes", {}).get(d.isoformat(), {})}


def in_zone(o: dict, tz: str | None, club_tz: str) -> dict:
    """An occurrence of an event kept in another time zone (tz), with its start and end in club time."""
    if not tz or tz == club_tz or "T" not in o["start"]:
        return o
    conv = lambda v: _iso(_dt(v).replace(tzinfo=ZoneInfo(tz)).astimezone(ZoneInfo(club_tz)), True) if v else v
    return {**o, "start": conv(o["start"]), "end": conv(o.get("end"))}


ZONES = sorted(available_timezones())


# ---------------- changes from the form ----------------

def from_form(f: dict, club_tz: str = "") -> dict:
    """title, where, notes, start, end and repeat from the form's fields. Raises ValueError for the form."""
    title = " ".join((f.get("title") or "").split())[:200]
    if not title:
        raise ValueError("Give the event a title.")
    try:
        day = dt.date.fromisoformat(f.get("date") or "")
    except ValueError:
        raise ValueError("Pick the day it starts.")
    t, ed, et = f.get("time") or "", f.get("end_date") or "", f.get("end_time") or ""
    start = f"{day}T{t}" if t else day.isoformat()
    try:
        _dt(start)
        if t:  # timed: an end time (that day, or the last day), or only a last day (same time)
            end = f"{ed or day}T{et or t}" if (ed or et) else None
        else:  # all day: only a later last day counts
            end = ed if ed and ed > day.isoformat() else None
        if end and _dt(end) <= _dt(start):
            raise ValueError("end")
    except ValueError as x:
        raise ValueError("The end is before the start." if str(x) == "end" else "That date or time isn't right.")
    tz = (f.get("tz") or "").strip() or club_tz
    if t and tz and tz not in ZONES:
        raise ValueError("Pick a time zone from the list, like UTC or America/Chicago.")
    rep = f.get("repeat") or ""
    if "unit" in f:  # the form's Repeat row: a switch, "every [2] [week]", then what that unit allows, and when it ends
        rep = "" if not f.get("repeat_on") else rep if UNITS.get(rep) == f["unit"] else \
            {"day": "daily", "week": "weekly", "month": "monthly", "year": "yearly"}.get(f["unit"], "?")  # a unit changed without JavaScript
        f = {**f, "repeat_until": f.get("repeat_until") if f.get("ends") == "until" else ""}
    count = str(f.get("count") or "").strip() if f.get("ends") == "count" else ""
    if count and not (count.isdigit() and 1 <= int(count) <= 999):
        raise ValueError("It occurs 1 to 999 times.")
    if rep not in REPEATS:
        raise ValueError("Pick how it repeats.")
    repeat = None
    if rep:
        until = f.get("repeat_until") or None
        if until and until < day.isoformat():
            raise ValueError("It stops repeating before it starts.")
        every, num = f.get("every") or "1", str(f.get("interval") or "").strip()  # form_values gives a number
        n = 2 if rep == "biweekly" else int(every) if every in ("1", "2") else int(num) if num.isdigit() else 0
        if not 1 <= n <= 99:
            raise ValueError("Repeat every 1 to 99 days, weeks, months or years.")
        repeat = {"freq": "weekly" if UNITS[rep] == "week" else {"monthly_last": "monthly_weekday", "monthly_weeks": "monthly_weekday"}.get(rep, rep),
                  "interval": n, "last": rep == "monthly_last" or (rep == "yearly_weekday" and day.day > 28), "until": until}
        if rep == "monthly_weeks":
            weeks, last = [k for k in (1, 2, 3, 4) if f.get(f"week{k}")], bool(f.get("week_last"))
            if not weeks and not last:
                raise ValueError("Tick the weeks of the month it's on.")
            nth, is_last = (day.day - 1) // 7 + 1, (day + dt.timedelta(days=7)).month != day.month
            if nth not in weeks and not (last and is_last):
                raise ValueError(f"It starts on the {'last' if is_last else ORDINAL[nth]} {day:%A}: tick that week too.")
            repeat.update(weeks=weeks, last=last)
        if rep in WEEKSETS or rep == "weekly_days":
            days = list(WEEKSETS.get(rep) or [k for k in range(7) if f.get(f"day{k}")])
            if day.weekday() not in days:
                raise ValueError(f"It starts on a {day:%A}: tick {day:%A} too.")
            if days != [day.weekday()]:
                repeat["days"] = days
        if count:
            repeat.update(count=int(count), until=last_of(start, repeat, int(count)))
    online = (f.get("online") or "").strip()[:500]
    if online and not ONLINE_RE.fullmatch(online):
        raise ValueError("The online link starts with https:// (copy it from the meeting app's invite).")
    return {"title": title, "where": " ".join((f.get("where") or "").split())[:200], "online": online,
            "notes": (f.get("notes") or "").strip()[:2000], "start": start, "end": end, "repeat": repeat,
            "tz": tz if t and tz != club_tz else None, "quiet": bool(f.get("quiet"))}


def form_values(e: dict, d: str | None) -> dict:
    """The form's fields for an event (on date d, for a repeating one)."""
    o = occurrence(e, dt.date.fromisoformat(d)) if d else e
    r = e.get("repeat")
    days = tuple((r or {}).get("days") or ())
    rep = ("" if not r else "monthly_weeks" if r.get("weeks") else "monthly_last" if r.get("last") and r["freq"] == "monthly_weekday" else
           next((k for k, v in WEEKSETS.items() if v == days), "weekly_days") if days else r["freq"])
    n = (r or {}).get("interval", 1)
    wd = dt.date.fromisoformat(o["start"][:10]).weekday()
    weeks = {f"week{k}": k in (r or {}).get("weeks", []) for k in (1, 2, 3, 4)} | {"week_last": bool(r and r.get("weeks") and r.get("last"))}
    weeks |= {f"day{k}": k in (days or (wd,)) for k in range(7)}  # the day boxes: the start's day ticked unless it has several
    end = o.get("end") or ""
    return {"title": o["title"], "where": o.get("where", ""), "online": o.get("online", ""), "notes": o.get("notes", ""), "cal": e["cal"],
            "date": o["start"][:10], "time": o["start"][11:16], "end_date": end[:10] if end[:10] != o["start"][:10] else "",
            "end_time": end[11:16], "repeat": rep, "repeat_on": bool(rep), "unit": UNITS.get(rep, "week"), "every": str(n) if n in (1, 2) else "n",
            "interval": n, "ends": "count" if (r or {}).get("count") else "until" if (r or {}).get("until") else "forever", "count": (r or {}).get("count") or 10, "tz": e.get("tz") or "", "repeat_until": (r or {}).get("until") or "", "quiet": quiet(e),
            "meeting": bool(e.get("meeting")), "chow": e.get("chow", True) if e.get("meeting") else False, **weeks}


def add(evs: list[dict], cal: str, v: dict, by: str) -> dict:
    e = {"id": secrets.token_hex(5), "cal": cal, **v, "skip": [], "changes": {}, "by": by, "at": int(time.time())}
    evs.append(e)
    return e


def follow(evs: list[dict], items: list[dict] | None, eid: str, to: str | None = None, shift: int = 0, since: str = "") -> None:
    """Business items attached to dates of event eid (from `since` on) follow a change: to event `to` (a series split in
    two) and `shift` days on (a series given new days). One whose date no longer exists on the event (deleted, skipped, or
    outside the new pattern) is loosened: it stays a business item with no event, keeping a due date set by hand (one
    set from the event goes with it)."""
    for x in items or []:
        ev = x.get("event")
        if not ev or ev["id"] != eid or ev["date"] < since:
            continue
        day = dt.date.fromisoformat(ev["date"]) + dt.timedelta(days=shift)
        e = next((y for y in evs if y["id"] == (to or eid)), None)
        if e and day in dates(e, day, day):
            new = {"id": e["id"], "date": day.isoformat()}
            if new != ev:
                x.setdefault("was", []).append(ev)  # a draft's link to the old date finds it again (business.current_link)
                x["event"] = new
        else:
            from . import business  # imported here: business imports this module
            ch = {"event": [business._event_text(ev), None]}
            if x.pop("due_offset", None) is not None:  # due from the event: no event, no due date
                if x["due"]:
                    ch["due"] = [x["due"], None]
                x["due"] = None
            business._note(x, None, "changed " + ", ".join(ch), changes=ch)
            del x["event"]
    redue(evs, items)


def redue(evs: list[dict], items: list[dict] | None) -> bool:
    """Items due a number of days from their event date: `due` follows the day that date is held now (moved dates count).
    True if any changed."""
    moved = False
    for x in items or []:
        ev, e = x.get("event"), None
        if ev and x.get("due_offset") is not None and (e := next((y for y in evs if y["id"] == ev["id"]), None)):
            due = (dt.date.fromisoformat(occurrence(e, dt.date.fromisoformat(ev["date"]))["start"][:10]) + dt.timedelta(days=x["due_offset"])).isoformat()
            moved |= due != x["due"]
            x["due"] = due
    return moved


def change(evs: list[dict], eid: str, d: str | None, cal: str, v: dict, scope: str = "all", items: list[dict] | None = None) -> None:
    """Change an event; for one date d of a repeating event, scope says this date, this and following, or every date.
    items: the business items, which follow it (follow)."""
    e = get(evs, eid)
    if not e.get("repeat") or not d:
        was = _dt(e["start"]).date()
        e.update(cal=cal, **v)
        follow(evs, items, eid, shift=(_dt(e["start"]).date() - was).days)
        return
    first = _dt(e["start"]).date().isoformat()
    if scope == "this":  # one date keeps the series' calendar and time zone
        if e["changes"].get(d, {}).get("cancelled") or e["changes"].get(d, {}).get("moved"):
            raise ValueError("That meeting night is cancelled or moved: use Restore first, then change it.")
        if cal != e["cal"]:
            raise ValueError("To move one date to another calendar, choose This and following dates or Every date.")
        if "T" in v["start"] and v.get("tz") != e.get("tz"):
            raise ValueError("Unable to change the time zone of a single date in a series; choose This and following dates or Every date.")
        same = lambda r: r and (r["freq"], r.get("interval", 1), r.get("until"), r.get("weeks"), r.get("days")) or None
        if same(v.get("repeat")) != same(e["repeat"]):
            raise ValueError("To change how it repeats, choose This and following dates or Every date.")
        e["changes"][d] = {k: v[k] for k in FIELDS if k in v}
        e["quiet"] = v.get("quiet", quiet(e))  # the whole series: it's about the event, not one date
        e.update({k: v[k] for k in ("meeting", "chow") if k in v})
        redue(evs, items)
        return
    # every date (or following from the first date): the series moves by as much as this date moved
    was = _dt(occurrence(e, dt.date.fromisoformat(d))["start"])
    delta = _dt(v["start"]) - was
    redated = _dt(v["start"]).date() != was.date()  # only a new time keeps one-date changes and deleted dates
    if redated and any(x.get("cancelled") or x.get("moved") for k, x in e["changes"].items()
                       if k >= max(d if scope == "following" else "", dt.date.today().isoformat())):
        raise ValueError("Some meeting nights ahead are cancelled or moved, and a new day would drop them: use Restore on each first.")
    timed = "T" in v["start"]
    new_start = _dt(e["start"]) + delta if scope == "all" or d == first else _dt(v["start"])
    new_start = new_start if timed else dt.datetime.combine(new_start.date(), dt.time())
    dur = length({"start": v["start"], "end": v["end"]}) if v["end"] else None
    moved = {**v, "start": _iso(new_start, timed), "end": _iso(new_start + dur, timed) if dur else None, "cal": cal}
    if scope == "all" or d == first:
        was_first = _dt(e["start"]).date()
        e.update(moved)
        if redated or not e.get("repeat"):  # they belonged to the old dates (or there's one date now)
            e["changes"], e["skip"] = {}, []
        # items follow their date to its new day: every date moved as far as the start did
        follow(evs, items, eid, shift=(_dt(e["start"]).date() - was_first).days if redated else 0)
        return
    old_until = e["repeat"].get("until")
    e["repeat"] = {**{k: x for k, x in e["repeat"].items() if k != "count"}, "until": (dt.date.fromisoformat(d) - dt.timedelta(days=1)).isoformat()}  # cut short: ends on a date now
    later = {k: x for k, x in e["changes"].items() if k >= d}
    e["changes"] = {k: x for k, x in e["changes"].items() if k < d}
    rest = {"id": secrets.token_hex(5), **{k: x for k, x in e.items() if k not in ("id", "uid", "changes", "skip")}, **moved,
            "changes": later if not redated else {}, "skip": [s for s in e["skip"] if s >= d] if not redated else []}
    if rest["repeat"] and not v.get("repeat"):
        rest["repeat"] = None
    elif rest["repeat"]:
        rest["repeat"] = {**rest["repeat"], "until": v["repeat"].get("until") or old_until}
    evs.append(rest)
    # the dates from d on are the new event's (moved as far as d was, if the day changed)
    follow(evs, items, eid, to=rest["id"], shift=(_dt(v["start"]).date() - dt.date.fromisoformat(d)).days if redated else 0, since=d)
    follow(evs, items, eid)  # what stays: loosened if the shorter series no longer reaches it


def delete(evs: list[dict], eid: str, d: str | None, scope: str = "all", items: list[dict] | None = None) -> dict:
    """Delete an event, or for a repeating one: this date, this and following, or every date. Business items attached to
    a date that's gone become ordinary items (follow)."""
    e = get(evs, eid)
    first = _dt(e["start"]).date().isoformat()
    if e.get("repeat") and d and scope == "this":
        e.setdefault("skip", []).append(d)
        e["changes"].pop(d, None)
    elif e.get("repeat") and d and scope == "following" and d != first:
        e["repeat"] = {**{k: x for k, x in e["repeat"].items() if k != "count"}, "until": (dt.date.fromisoformat(d) - dt.timedelta(days=1)).isoformat()}
    else:
        evs.remove(e)
    follow(evs, items, eid)
    return e


def log(by: str, action: str, e: dict) -> None:
    """Who changed what on the club calendars (calendar-log.jsonl in the data folder)."""
    with auth._log_locked(), (DATA / "calendar-log.jsonl").open("a") as fh:  # the daily trim holds the lock while it rewrites
        fh.write(json.dumps({"at": int(time.time()), "by": by, "action": action, "calendar": e.get("cal"),
                             "title": e.get("title"), "start": e.get("start")}) + "\n")


def history(n: int = 50) -> list[dict]:
    p = DATA / "calendar-log.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()][::-1][:n] if p.exists() else []


# ---------------- importing an .ics file (Google, Outlook, Apple all export these) ----------------

DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _unfold(text: str) -> list[str]:
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _prop(line: str) -> tuple[str, dict, str]:
    """'DTSTART;TZID=America/New_York:20261110T200000' -> ('DTSTART', {'TZID': ...}, '20261110T200000')."""
    head, _, value = line.partition(":")
    name, *params = head.split(";")
    return name.upper(), dict(p.split("=", 1) for p in params if "=" in p), value


def _text(v: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v).strip()


def _plain(v: str) -> str:
    """Google exports descriptions as HTML: keep the text and the line breaks, drop the tags."""
    if not re.search(r"<(p|br|a|b|i|u|em|strong|ul|ol|li|div|span)\b", v, re.IGNORECASE):
        return v
    v = re.sub(r"<a\b[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", lambda m: m.group(2) if m.group(2) == m.group(1) else f"{m.group(2)} ({m.group(1)})", v, flags=re.IGNORECASE | re.DOTALL)
    v = re.sub(r"<br\s*/?>|</(p|div|li)>", "\n", v, flags=re.IGNORECASE)
    v = re.sub(r"<li\b[^>]*>", "- ", v, flags=re.IGNORECASE)
    v = html.unescape(re.sub(r"<[^>]+>", "", v))
    return re.sub(r"\n{3,}", "\n\n", v).strip()


def _when(value: str, params: dict, tz: ZoneInfo) -> tuple[dt.datetime, bool]:
    """(club-time datetime, timed?) from an .ics date or date-time."""
    v = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        return dt.datetime.strptime(v[:8], "%Y%m%d"), False
    d = dt.datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        d = d.replace(tzinfo=dt.UTC)
    else:
        try:
            d = d.replace(tzinfo=ZoneInfo(params["TZID"].strip('"'))) if "TZID" in params else d.replace(tzinfo=tz)
        except Exception:  # an unknown Windows-style TZID: take it as club time  # noqa: BLE001
            d = d.replace(tzinfo=tz)
    return d.astimezone(tz).replace(tzinfo=None), True


def _duration(v: str) -> dt.timedelta:
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v.strip())
    if not m:
        return dt.timedelta(0)
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    return dt.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def _repeat(rule: str, start: dt.datetime, tz: ZoneInfo) -> tuple[dict | None, str | None]:
    """(repeat, None) or (None, why it can't be kept) for an RRULE."""
    r = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    freq, n = r.get("FREQ"), int(r.get("INTERVAL", "1"))
    extra = set(r) - {"FREQ", "INTERVAL", "UNTIL", "COUNT", "BYDAY", "BYMONTHDAY", "BYMONTH", "WKST"}
    if extra:
        return None, f"repeats in a way the app doesn't handle ({', '.join(sorted(extra))})"
    by = r.get("BYDAY", "")
    out = {"interval": n, "last": False, "until": None}
    if freq == "WEEKLY":
        if by and by != DAYS[start.weekday()]:
            return None, "repeats on more than one day of the week" if "," in by else "repeats on a different weekday than it starts"
        out["freq"] = "weekly"
    elif freq == "DAILY" and not by:
        out["freq"] = "daily"
    elif freq == "MONTHLY" and "," in by:  # the 1st and 3rd Tuesday
        parts = [re.fullmatch(r"([+-]?\d)(MO|TU|WE|TH|FR|SA|SU)", x) for x in by.split(",")]
        nths = {int(p.group(1)) for p in parts if p}
        is_last = (start + dt.timedelta(days=7)).month != start.month
        if not all(parts) or {p.group(2) for p in parts} != {DAYS[start.weekday()]} or not nths <= {1, 2, 3, 4, -1} \
                or not ((start.day - 1) // 7 + 1 in nths or (-1 in nths and is_last)):
            return None, "repeats on more than one day of the month"
        out.update(freq="monthly_weekday", weeks=sorted(nths - {-1}), last=-1 in nths)
    elif freq == "MONTHLY":
        m = re.fullmatch(r"([+-]?\d)?(MO|TU|WE|TH|FR|SA|SU)", by) if by else None
        if by and not m:
            return None, "repeats on more than one day of the month"
        if m:
            nth = int(m.group(1) or 0)
            if m.group(2) != DAYS[start.weekday()] or nth not in (-1, (start.day - 1) // 7 + 1):
                return None, "repeats on a different day of the month than it starts"
            out.update(freq="monthly_weekday", last=nth == -1)
        else:
            out["freq"] = "monthly"
    elif freq == "YEARLY" and not by:
        out["freq"] = "yearly"
    elif freq == "YEARLY":  # the first Thursday of January
        m = re.fullmatch(r"([+-]?\d)(MO|TU|WE|TH|FR|SA|SU)", by)
        nth = int(m.group(1)) if m else 0
        if not m or m.group(2) != DAYS[start.weekday()] or nth not in (-1, (start.day - 1) // 7 + 1) \
                or r.get("BYMONTH", str(start.month)) != str(start.month):
            return None, "repeats yearly on a day the app can't match to its start"
        out.update(freq="yearly_weekday", last=nth == -1)
    else:
        return None, "repeats in a way the app doesn't handle"
    if "UNTIL" in r:
        out["until"] = _when(r["UNTIL"], {}, tz)[0].date().isoformat()
    elif "COUNT" in r:
        out["until"] = last_of(start.isoformat(), out, int(r["COUNT"]))
    return out, None


def _shown_on(evs: list[dict], title: str, day: str, tz_name: str) -> set[str]:
    """The calendars that already show `title` on `day`, as their pages and feeds do: any date of a repeating event (as
    moved or changed), in club time, and a cancelled meeting night as "No meeting"."""
    t, d0, out = title.lower(), dt.date.fromisoformat(day), set()
    for e in evs:
        for d in dates(e, d0 - reach(e), d0 + reach(e)):
            o = in_zone(occurrence(e, d), e.get("tz"), tz_name)
            if o["start"][:10] == day and (o["title"].lower() == t or (o.get("cancelled") and t.startswith("no meeting"))):
                out.add(e["cal"])
    return out


def import_ics(evs: list[dict], text: str, cal: str, by: str, tz_name: str, since: dt.date, items: list[dict] | None = None,
               others_ok: bool = False) -> dict:
    """Add the events of an .ics file to calendar `cal`. Events seen before (same UID) are updated; ones that
    look already entered (same title, a day `cal` shows it) are left alone; events that ended before `since` are
    skipped. One that another calendar shows on its day is listed in "elsewhere" (title, calendar) and not added, unless
    `others_ok`: the caller asks first and saves nothing while there are any.
    Returns {"added": [...], "updated": [...], "already": [...], "skipped": [(title, why)], "elsewhere": [(title, cal)]}."""
    tz = ZoneInfo(tz_name)
    report = {"added": [], "updated": [], "already": [], "skipped": [], "elsewhere": []}
    blocks, cur = [], None
    for line in _unfold(text):
        name, params, value = _prop(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            cur = {}
        elif name == "END" and value.upper() == "VEVENT" and cur is not None:
            blocks.append(cur)
            cur = None
        elif cur is not None:
            cur.setdefault(name, []).append((params, value))
    one = lambda b, k: b[k][0] if k in b else (None, None)
    masters, overrides = [], []
    for b in blocks:
        (overrides if "RECURRENCE-ID" in b else masters).append(b)
    by_uid, shifts = {}, {}
    for b in masters:
        title = _text(one(b, "SUMMARY")[1] or "(no title)")[:200]
        if (one(b, "STATUS")[1] or "").upper() == "CANCELLED":
            continue
        try:
            start, timed = _when(one(b, "DTSTART")[1], one(b, "DTSTART")[0], tz)
        except (TypeError, ValueError):
            report["skipped"].append((title, "has no start date the app can read"))
            continue
        if "DTEND" in b:
            end, _ = _when(one(b, "DTEND")[1], one(b, "DTEND")[0], tz)
        elif "DURATION" in b:
            end = start + _duration(one(b, "DURATION")[1])
        else:
            end = start + (dt.timedelta(days=1) if not timed else dt.timedelta(0))
        if not timed:
            end -= dt.timedelta(days=1)  # .ics all-day ends are the day after
        rule = one(b, "RRULE")[1] if "RRULE" in b else None
        weekdays = re.search(r"BYDAY=([A-Z]{2}(?:,[A-Z]{2})+)", rule or "")
        if weekdays and "FREQ=WEEKLY" in rule and "COUNT=" not in rule:
            # a net on Tuesdays and Thursdays: one weekly event per day, each starting on its first such day
            for code in weekdays.group(1).split(","):
                shift = dt.timedelta(days=(DAYS.index(code) - start.weekday()) % 7)
                part = {**b, "DTSTART": [({}, (start + shift).strftime("%Y%m%dT%H%M%S" if timed else "%Y%m%d"))],
                        "RRULE": [({}, rule.replace(weekdays.group(0), f"BYDAY={code}"))], "UID": [({}, f"{one(b, 'UID')[1]}#{code}")]}
                part.pop("DTEND", None)
                long = end - start + (dt.timedelta(days=1) if not timed else dt.timedelta(0))  # undo the all-day end shift above
                if long > dt.timedelta(0):
                    part["DURATION"] = [({}, f"PT{int(long.total_seconds()) // 60}M")]
                masters.append(part)
            continue
        repeat, why = (None, None)
        if rule:
            repeat, why = _repeat(rule, start, tz)
            if why:
                report["skipped"].append((title, why))
                continue
        last = dt.date.fromisoformat(repeat["until"]) if repeat and repeat.get("until") else end.date() if not repeat else dt.date.max
        if last < since:
            continue
        v = {"title": title, "where": _text(one(b, "LOCATION")[1] or "")[:200], "notes": _plain(_text(one(b, "DESCRIPTION")[1] or ""))[:2000],
             "start": _iso(start, timed), "end": (_iso(end, timed) if end > start else None), "repeat": repeat, "tz": None}
        skips = [_when(x, p, tz)[0].date().isoformat() for p, vals in b.get("EXDATE", []) for x in vals.split(",")]
        uid = one(b, "UID")[1]
        known = next((x for x in evs if uid and x.get("uid") == uid), None)
        if known:
            if not known.get("repeat") and not repeat:  # a single date that moved: its items go with it
                shifts[known["id"]] = (_dt(v["start"]).date() - _dt(known["start"]).date()).days
            known.update(cal=cal, **v, skip=skips, changes={})
            report["updated"].append(title)
            by_uid[uid] = known
            continue
        shown = _shown_on(evs, title, v["start"][:10], tz_name)  # an export of a calendar lists each date of a series as its own event
        if "X-CLUB-MINUTES-MADE" in b or cal in shown:
            report["already"].append(title)
            continue
        if shown and not others_ok:
            report["elsewhere"].append((title, min(shown)))
            continue
        e = add(evs, cal, v, by)
        e["skip"], e["uid"] = skips, uid
        report["added"].append(title)
        if uid:
            by_uid[uid] = e
    for b in overrides:  # one date of a repeating event changed (or cancelled) in the other calendar
        e = by_uid.get(one(b, "UID")[1])
        if not e or not e.get("repeat"):
            continue
        rid = _when(one(b, "RECURRENCE-ID")[1], one(b, "RECURRENCE-ID")[0], tz)[0].date().isoformat()
        if (one(b, "STATUS")[1] or "").upper() == "CANCELLED":
            e["skip"].append(rid)
            continue
        try:
            s, timed = _when(one(b, "DTSTART")[1], one(b, "DTSTART")[0], tz)
            f = _when(one(b, "DTEND")[1], one(b, "DTEND")[0], tz)[0] if "DTEND" in b else s
        except (TypeError, ValueError):
            continue
        f = f - dt.timedelta(days=1) if not timed and "DTEND" in b else f
        e["changes"][rid] = {"title": _text(one(b, "SUMMARY")[1] or e["title"])[:200], "where": _text(one(b, "LOCATION")[1] or "")[:200],
                             "notes": _plain(_text(one(b, "DESCRIPTION")[1] or ""))[:2000], "start": _iso(s, timed),
                             "end": _iso(f, timed) if f > s else None}
    for e in by_uid.values():  # a re-import replaced changes and added skips: items on dates that are gone are loosened
        follow(evs, items, e["id"], shift=shifts.get(e["id"], 0))
    return report
