"""Meeting nights, from the calendar: every Club events series ticked "Club meeting" (events with `meeting: True`).

One source for Home, the notes picker, the console, the meeting-day email, the Start meeting button and chow. Any
schedule the calendar's repeat rules can say works; twice a week is two series. A date of a series can be cancelled
or rescheduled: one record per original date in the series' `changes` (events.py):
    {"cancelled": True, "reason": "..."}                                  no meeting that night
    {"moved": True, "start": "YYYY-MM-DDTHH:MM", "end": ..., "reason": "..."}   held on another day or time
A series has `chow` (default True when absent: the club's first series) to say whether chow goes with it.

Core fires, others react: `on(name, fn)` registers, `fire(name, **kw)` calls. Names (the plugin API's first hooks):
    meeting_cancelled(club, date, reason, by, url, chow, was)   was: the move's datetime when the date had been moved, else None
    meeting_moved(club, date, to (a datetime), reason, by, url, chow, notes)
    meeting_restored(club, date, was (the move's datetime, None for a cancel), by, url, chow, notes)
`date` is the original date. A listener may append a sentence to `notes` for the leader who made the change.
chow.py registers for all three."""
from __future__ import annotations

import datetime as dt
import logging

from . import business, events
from .club import Club, show_date

log = logging.getLogger(__name__)
_hooks: dict[str, list] = {}


def on(name: str, fn) -> None:
    _hooks.setdefault(name, []).append(fn)


def fire(name: str, **kw) -> None:
    for fn in _hooks.get(name, []):
        try:
            fn(**kw)
        except Exception:  # one listener failing mustn't undo the change or stop the others
            log.exception("%s: %s failed", name, fn.__name__)


def _all(club: Club, start: dt.date, until: dt.date, chow: bool):
    """(day it's held, "HH:MM", its record) for each meeting date held (or, cancelled, planned) from start to until."""
    events.ensure_meeting(club)
    for e in events.load():
        if not e.get("meeting") or (chow and not e.get("chow", True)):
            continue
        pad = events.reach(e)
        for d in events.dates(e, start - pad, until + pad):
            rec = e.get("changes", {}).get(d.isoformat(), {})
            o = events.in_zone(events.occurrence(e, d), e.get("tz"), club.timezone)
            day = d if rec.get("cancelled") else dt.date.fromisoformat(o["start"][:10])
            if start <= day <= until:
                yield day, o["start"][11:16] or "00:00", rec


def first(club: Club) -> tuple[int, str] | None:
    """(weekday Monday 0, "HH:MM") of the club's first meeting series, the one chow defaults to (the earliest that still has
    a date ahead): weekly dues fall on its weekday. With no series, club.yaml's seed; with neither, None."""
    today = dt.date.today()
    live = [e for e in events.load() if e.get("meeting") and events.dates(e, today, today + dt.timedelta(days=400))[:1]]
    if live:
        e = min(live, key=lambda e: e["start"])
        return dt.date.fromisoformat(e["start"][:10]).weekday(), e["start"][11:16] or "00:00"
    return (club.meeting_weekday, club.meeting_time) if club.meeting_weekday is not None else None


def has_nights(club: Club) -> bool:
    """False when no Club meeting series has a date ahead: Home tells the leaders."""
    events.ensure_meeting(club)
    return any(events.dates(e, dt.date.today(), dt.date.today() + dt.timedelta(days=400))[:1] for e in events.load() if e.get("meeting"))


def nights(club: Club, start: dt.date, until: dt.date, with_cancelled: bool = False, chow: bool = False) -> list[dt.date]:
    """The dates of every meeting from start to until, moves applied, cancelled ones left out unless `with_cancelled`.
    chow: only the series chow goes with."""
    return sorted({d for d, _t, rec in _all(club, start, until, chow) if with_cancelled or not rec.get("cancelled")})


def time_on(club: Club, day: dt.date) -> str:
    """When the meeting held on `day` starts ("19:30"): the first one, if two series meet that day."""
    return min((t for d, t, rec in _all(club, day, day, False) if d == day and not rec.get("cancelled")), default=(first(club) or (0, "00:00"))[1])


# ---------------- cancel, reschedule, put back ----------------

def _record(club: Club, eid: str, d: str, by: str, url: str, make, notes: list | None = None, untie: tuple | list = (), drop: tuple | list = (), may=None) -> bool:
    """Change the record of date d of series eid: make(e, old) returns the new record (None: remove it), or raises
    ValueError. Saves, logs, then fires and notifies; listeners' notes for the leader go in `notes`. False if nothing changed. KeyError: no such event.
    Business items tied to the date (`may(tied)`, if given, is asked inside the lock: False ignores untie and drop): those whose ids are in `untie` are let go (a due date set by hand kept, one from the event dropped); those in `drop` are closed as dropped (no longer needed); the others follow the day it's held (`due_offset`)."""
    day = dt.date.fromisoformat(d)  # ValueError for the route
    with events.locked(), business.locked():  # in this order, as the calendar's own saves
        evs = events.load()
        e = events.get(evs, eid)
        if not e.get("meeting") or day not in events.dates(e, day, day):
            raise ValueError("That isn't a date of a club meeting.")
        changes = e.setdefault("changes", {})
        old = changes.get(d)
        new = make(e, old or {})
        if new == old:
            return False
        if new is None:
            del changes[d]
        else:
            changes[d] = new
        events.save(evs)
        s = business.load()
        if may and not may([x for x in s["items"] if x.get("event") == {"id": eid, "date": d}]):
            untie = drop = ()
        for x in s["items"]:
            if x.get("event") == {"id": eid, "date": d} and x["id"] in drop:
                business.close(s, x["id"], by, how="dropped")
            elif x.get("event") == {"id": eid, "date": d} and x["id"] in untie:
                ch = {"event": [business._event_text(x["event"]), None]}
                if x.pop("due_offset", None) is not None and x["due"]:  # due from the event: it goes with it
                    ch["due"], x["due"] = [x["due"], None], None
                business._note(x, by, "changed " + ", ".join(ch), changes=ch)  # untied as the night was cancelled
                del x["event"]
        if events.redue(evs, s["items"]) or untie or drop:
            business.save(s)
    what = "restored one date of" if new is None else "cancelled one date of" if new.get("cancelled") else "moved one date of"
    events.log(by, what, {**e, "start": f"{d}{e['start'][10:]}"})
    notes = [] if notes is None else notes
    kw = {"club": club, "date": day, "by": by, "url": url, "chow": e.get("chow", True), "notes": notes}
    was = dt.datetime.fromisoformat(old["start"]) if old and old.get("moved") else None
    if new is None:  # put back: members who read "No meeting" or the move are told it's as it was
        fire("meeting_restored", was=was, **kw)
        _notify(club, day, f"{club.label}: Meeting back on {show_date(day, 'weekday')}",
                f"The club meeting on {show_date(day, 'weekday')} is back on" + (", at its usual date and time." if was else "."), "", url)
        return True
    kw["reason"] = new.get("reason", "")
    if new.get("cancelled"):
        fire("meeting_cancelled", was=was, **kw)
        _notify(club, day, f"{club.label}: No meeting on {show_date(day, 'weekday')}",
                f"There's no club meeting on {show_date(day, 'weekday')}.", new.get("reason", ""), url)
    else:
        to = dt.datetime.fromisoformat(new["start"])
        fire("meeting_moved", to=to, **kw)
        when = f"{show_date(to.date(), 'weekday')}" + (f" at {to:%-I:%M %p}" if "T" in new["start"] else "")
        _notify(club, day, f"{club.label}: Meeting moved: {show_date(day, 'weekday')} → {when}",
                f"The club meeting on {show_date(day, 'weekday')} has moved to {when}.", new.get("reason", ""), url)
    return True


def _reason(text: str) -> str:
    return " ".join((text or "").split())[:200]


def cancel(club: Club, eid: str, d: str, reason: str, by: str, url: str = "", untie: tuple | list = (), drop: tuple | list = (), may=None) -> bool:
    return _record(club, eid, d, by, url, lambda e, old: {"cancelled": True, "reason": _reason(reason)}, untie=untie, drop=drop, may=may)


def move(club: Club, eid: str, d: str, day: str, at: str, reason: str, by: str, url: str = "", notes: list | None = None) -> bool:
    """Hold date d on another day (and time: the meeting's own if empty)."""
    def make(e, old):
        try:
            new = dt.date.fromisoformat(day)
            t = at or e["start"][11:16]
            began = dt.datetime.fromisoformat(f"{new}T{t}" if "T" in e["start"] else new.isoformat())
        except ValueError:
            raise ValueError("Pick the new date and time.")
        if abs((new - dt.date.fromisoformat(d)).days) > 366:
            raise ValueError("Pick a date within a year of the meeting.")
        timed = "T" in e["start"]
        start = events._iso(began, timed)
        if start == events.occurrence({**e, "changes": {}}, dt.date.fromisoformat(d))["start"]:
            raise ValueError("Pick another date or time: that's when it already is.")
        end = events._iso(began + events.length(e), timed) if e.get("end") else None
        return {**{k: v for k, v in old.items() if k != "cancelled"}, "moved": True, "start": start, "end": end, "reason": _reason(reason)}
    return _record(club, eid, d, by, url, make, notes)


def restore(club: Club, eid: str, d: str, by: str, url: str = "", notes: list | None = None) -> bool:
    """Undo a cancel or a move. A move takes its chow back; a cancel's chow isn't touched: the leader can Fill again."""
    return _record(club, eid, d, by, url, lambda e, old: None, notes)


def _notify(club: Club, day: dt.date, subject: str, line: str, reason: str, url: str) -> None:
    """Email every member who gets club email and hasn't turned this off, once per change (a change that changes nothing never gets here)."""
    if day < dt.date.today():
        return
    from . import auth, branding, prefs
    to = [m.email for m in prefs.emailable(club) if prefs.wants(m.id, "meetings") != "off"]
    body = (f"{line}\n" + (f"\nReason: {reason}\n" if reason else "")
            + f"\nThe calendar: {url}/calendar?start={day}\n\n{club.sign_off}\n{branding.name(club)}")
    try:
        auth.send_email(to, subject, body, only_to=club.email_only_to()) if to else 0
    except Exception:  # the change stands even if the email doesn't go
        log.exception("couldn't send %r", subject)
