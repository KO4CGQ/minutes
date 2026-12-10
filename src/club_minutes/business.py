"""Tracked business items: the fix for follow-ups that get dropped.

Every Old/New Business line is an item with an optional owner and due date. An item stays in Old
Business every week until it's marked Done (or Dropped: no longer needed); it then appears once more, as done or dropped, in that night's
minutes. The minutes' Old and New Business sections are written from here:

  New Business  items opened at this meeting
  Old Business  items opened earlier that are still open (or were closed at this meeting)

An item can also be held for a later meeting ("on the agenda for Jan 7"): it stays out of the
minutes until that night. State is in business.json, each change in the item's own history.
The first use imports the last submitted minutes' Old and New Business, so nothing is lost.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import re
import secrets
import time

from . import atomic, branding, events
from .club import DATA, Club, show_date
from .richtext import plain, render

MAX_TEXT = 5000  # an item's text, a comment or a note (a drafted email fits); longer is refused, never cut


def _fit(text: str, what: str) -> str:
    if len(text) > MAX_TEXT:
        raise ValueError(f"The {what} is {len(text):,} characters long: {MAX_TEXT:,} at most. Shorten it and try again.")
    return text


def _path():
    return DATA / "business.json"


def load() -> dict:
    p = _path()
    s = json.loads(p.read_text()) if p.exists() else {}
    s.setdefault("items", [])
    s.setdefault("seeded", False)
    s.setdefault("notes", [])        # members' notes for an upcoming meeting (can't make it, news to pass on)
    return s


def save(s: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic.write(p, json.dumps(s, indent=1), 0o600)


@contextlib.contextmanager
def locked():
    """Held around load-change-save, by the web app and the daily reminders job alike (they're separate processes)."""
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "business.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def seed(s: dict, meetings: list, by: str | None = None) -> int:
    """Once: the last submitted minutes' Old + New Business become open items. Returns how many."""
    if s["seeded"]:
        return 0
    s["seeded"] = True
    last = next((m for m in meetings if m.status != "draft"), None)  # meetings are newest first
    if not last:
        return 0
    done = [m for m in meetings if m.status != "draft"]

    def norm(t: str) -> str:
        return " ".join(t.lower().split())

    def business_lines(m) -> set[str]:
        return {norm(i.text) for i in m.items("Old Business") + m.items("New Business")}
    for i in last.items("Old Business") + last.items("New Business"):
        # When it first came up: walk back while each earlier meeting still has the same line.
        opened = last.slug
        for m in done[done.index(last) + 1:]:
            if norm(i.text) not in business_lines(m):
                break
            opened = m.slug
        add(s, tidy(i.text)[:MAX_TEXT], by, opened=opened, note="carried over from the minutes")  # the minutes keep it whole
    return len(s["items"])


def get(s: dict, iid: str) -> dict:
    x = next((i for i in s["items"] if i["id"] == iid), None)
    if not x:
        raise ValueError("No such business item.")
    return x


def _date(v: str | None) -> str | None:
    if not v:
        return None
    try:
        return dt.date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError(f"{v} isn't a date.")


def _note(x: dict, by: str | None, what: str, **detail) -> None:
    x["history"].append({"at": int(time.time()), "by": by, "what": what, **detail})


def tidy(text: str | None) -> str:
    """An item's text: each line's spaces tidied, line breaks kept (it may hold a list), one blank line at most."""
    lines = [" ".join(x.split()) for x in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


EVENT = re.compile(r"([0-9a-f]{10})@(\d{4}-\d\d-\d\d)")  # a form's link to an event date: "<event id>@<original date>"


def _event(v: str | None) -> dict | None:
    """An item's event link {"id", "date"} from the form's "id@date" (empty: none), checked against the calendar."""
    if not v:
        return None
    try:
        m = EVENT.fullmatch(v)
        day = dt.date.fromisoformat(m.group(2))
        e = events.get(events.load(), m.group(1))
    except (AttributeError, KeyError, ValueError):
        raise ValueError("That event date isn't on the calendar.") from None
    if day not in events.dates(e, day, day):
        raise ValueError("That event date isn't on the calendar.")
    if e.get("changes", {}).get(day.isoformat(), {}).get("cancelled"):  # a page left open from before it was called off
        raise ValueError("That event date is cancelled.")
    return {"id": e["id"], "date": day.isoformat()}


REL = re.compile(r"(\d+)\s*(day|week)s?\s+(before|after)(?:\s+the\s+event)?", re.IGNORECASE)


def offset(text: str | None) -> int | None:
    """Days from an event's day (negative: before) from \"1 week before the event\" or \"3 days after\"; empty: None."""
    if not (text or "").strip():
        return None
    if re.fullmatch(r"(on\s+)?the\s+event'?s\s+day", text.strip(), re.IGNORECASE):
        return 0
    m = REL.fullmatch(text.strip())
    if not m or int(m[1]) > (52 if m[2].lower() == "week" else 365):
        raise ValueError('Write the due date relative to the event like "1 week before the event" or "3 days after the event" (up to 52 weeks or 365 days).')
    return int(m[1]) * (7 if m[2].lower() == "week" else 1) * (-1 if m[3].lower() == "before" else 1)


def offset_text(o: int | None) -> str | None:
    if o is None:
        return None
    if o == 0:
        return "on the event's day"
    n, unit = (abs(o) // 7, "week") if o and o % 7 == 0 else (abs(o), "day")
    return f"{n} {unit}{'' if n == 1 else 's'} {'before' if o < 0 else 'after'} the event"


def _rel_due(ev: dict, off: int) -> str | None:
    """The due date of an item tied to `ev`, `off` days from the day that event date is held (moved or not); None if the event has gone."""
    at = event_at(events.load(), ev)
    return (dt.date.fromisoformat(at[1]) + dt.timedelta(days=off)).isoformat() if at else None


def _event_text(ev: dict | None) -> str | None:
    at = event_at(events.load(), ev)
    return f"{at[0]}, {at[1]}" if at else None


def add(s: dict, text: str, by: str | None, owner: str | None = None, due: str | None = None,
        agenda: str | None = None, opened: str | None = None, note: str = "added", event: str | None = None,
        due_rel: str | None = None) -> dict:
    text = _fit(tidy(text), "item")
    if not text:
        raise ValueError("The item needs some text.")
    ev, off = _event(event), offset(due_rel)
    if off is not None and not ev:
        raise ValueError("A due date relative to an event needs the item tied to an event.")
    if ev and off is None and due_rel is None and _date(due) in (None, ev["date"]):
        off = 0  # due on the event's day, and moving with it; due_rel "": a fixed date, chosen
    x = {"id": secrets.token_hex(5), "text": text, "owner": owner or None,
         "due": _rel_due(ev, off) if off is not None else _date(due) or (ev["date"] if ev else None),  # due: the event's day, to start
         "agenda": _date(agenda), "opened": _date(opened) or dt.date.today().isoformat(),
         "status": "open", "closed": None, "history": []}
    if ev:
        x["event"] = ev
    if off is not None:
        x["due_offset"] = off
    _note(x, by, note)
    s["items"].append(x)
    return x


# ---------------- motions: a business item that also keeps who moved and seconded it, and the result ----------------
RESULTS = ("Passed", "Failed", "Tabled", "Withdrawn", "Died for lack of a second")


def motion_text(club: Club, m: dict) -> str:
    """The line in the minutes: "Motion: Amy Appleseed moved to buy a new antenna, seconded by Bob Bloggs. Passed." """
    what = m["what"]
    if m["result"] == "Died for lack of a second":
        return f"Motion: {club.name(m['mover'])} moved to {what}. The motion died for lack of a second."
    sec = f", seconded by {club.name(m['seconder'])}" if m.get("seconder") else ""
    return f"Motion: {club.name(m['mover'])} moved to {what}{sec}. {m['result']}."


def _motion(mover: str | None, seconder: str | None, what: str, result: str) -> dict:
    what = " ".join(what.split()).rstrip(".")
    what = what[3:] if what.lower().startswith("to ") else what
    if not mover or not what:
        raise ValueError("A motion needs who moved it and what it was.")
    if result not in RESULTS:
        raise ValueError("Pick the motion's result.")
    if seconder == mover:
        raise ValueError("The mover can't second their own motion.")
    if result == "Died for lack of a second":
        seconder = None
    return {"mover": mover, "seconder": seconder or None, "what": what[:MAX_TEXT - 100], "result": result}


def add_motion(s: dict, club: Club, by: str, mover: str | None, seconder: str | None, what: str, result: str,
               opened: str | None = None, past: bool = False) -> dict:
    """A motion made at a meeting (the console), or recorded afterwards (past=True, e.g. from old minutes: closed at
    once, so it never shows up in a later meeting's Old Business)."""
    m = _motion(mover, seconder, what, result)
    x = add(s, motion_text(club, m), by, opened=opened, note="recorded a past motion" if past else "added")
    x["motion"] = m
    if past:
        x["status"], x["closed"] = "done", x["opened"]
    return x


def set_motion(s: dict, club: Club, iid: str, by: str, mover: str | None, seconder: str | None, what: str,
               result: str) -> dict:
    """Correct a motion, or record what became of a tabled one. The item's text follows."""
    x = get(s, iid)
    if "motion" not in x:
        raise ValueError("That item isn't a motion.")
    m = _motion(mover, seconder, what, result)
    changes = {k: [x["motion"].get(k), v] for k, v in m.items() if x["motion"].get(k) != v}
    if changes:
        x["motion"], x["text"] = m, motion_text(club, m)
        _note(x, by, "changed " + ", ".join(changes), changes=changes)
    return x


def motions(s: dict) -> list[dict]:
    """Every recorded motion, newest meeting first."""
    return sorted((x for x in s["items"] if "motion" in x), key=lambda x: x["opened"], reverse=True)


def edit(s: dict, iid: str, by: str, meeting: str | None = None, **fields) -> dict:
    """Change text, owner, due or agenda (None/"" clears owner and dates). Each change keeps the old
    and new value in the item's history, with the meeting it was made at (if any)."""
    x = get(s, iid)
    changes = {}
    old_off, given = x.get("due_offset"), "due_rel" in fields  # due_rel: "1 week before the event"; empty makes it a fixed date
    off = offset(fields.pop("due_rel", None))
    if off is not None:
        fields.pop("due", None)
    for k, v in fields.items():
        if k == "text":
            v = _fit(tidy(v), "item")
            if not v:
                raise ValueError("The item needs some text.")
        elif k in ("due", "agenda"):
            v = _date(v)
        elif k == "owner":
            v = v or None
        elif k == "event":  # "id@date" attaches (the due date left as it is), "" detaches
            v = _event(v)
            if not v and x.get("event") and old_off is not None and "due" not in fields and not given and x["due"]:
                changes["due"] = [x["due"], None]  # a due date set from the event goes with it; one set by hand stays
                x["due"] = None
        else:
            continue
        if x.get(k) != v:
            changes[k] = [x.get(k), v] if k != "event" else [_event_text(x.get(k)), _event_text(v)]  # history shows "Fox Hunt, 2026-12-13"
            x[k] = v
            if v is None and k == "event":
                del x[k]
    if given and off is not None:
        if not x.get("event"):
            raise ValueError("A due date relative to an event needs the item tied to an event.")
        x["due_offset"] = off
    elif given or "due" in changes or not x.get("event"):
        x.pop("due_offset", None)  # a fixed date again (or no event): the due date stays as it is
    if x.get("event") and x.get("due_offset") is not None and (due := _rel_due(x["event"], x["due_offset"])) not in (None, x["due"]):  # event gone: the due date stays
        changes["due"] = [changes["due"][0] if "due" in changes else x["due"], due]
        x["due"] = due
    if x.get("due_offset") != old_off:
        changes["due_offset"] = [offset_text(old_off), offset_text(x.get("due_offset"))]
    if changes:
        _note(x, by, "changed " + ", ".join(changes), changes=changes, **({"meeting": meeting} if meeting else {}))
    return x


def add_pictures(s: dict, iid: str, pics: list[str]) -> None:
    """Pictures on an item (pictures.py ids): they stay with it week to week."""
    from .pictures import MAX_EACH
    x = get(s, iid)
    have = x.get("pictures") or []
    if len(have) + len(pics) > MAX_EACH:
        raise ValueError(f"An item can have {MAX_EACH} pictures at most: remove one first.")
    x["pictures"] = have + pics


def remove_picture(s: dict, iid: str, pid: str) -> None:
    x = get(s, iid)
    x["pictures"] = [p for p in x.get("pictures") or [] if p != pid]


def comment(s: dict, iid: str, by: str, text: str, pics: list[str] | None = None) -> dict:
    """Any member can add a comment to an open item (an update, a question); it's shown with the item."""
    x = get(s, iid)
    text = _fit(text.replace("\r\n", "\n").strip(), "comment")
    if not text:
        raise ValueError("The comment is empty.")
    c = {"id": secrets.token_hex(4), "at": int(time.time()), "by": by, "text": text} | ({"pictures": pics} if pics else {})
    x.setdefault("comments", []).append(c)
    return c


def said(s: dict, iid: str, recorder: str, meeting: str, text: str, speaker: str | None = None, guest: str | None = None) -> dict:
    """Something said about the item at a meeting, typed by whoever takes the minutes: a comment by the
    speaker (a member, or a guest by name: then it's the recorder's, with the guest's name), and in that meeting's minutes."""
    text = _fit(text.replace("\r\n", "\n").strip(), "comment")
    if not text:
        raise ValueError("Type what was said.")
    c = {"id": secrets.token_hex(4), "at": int(time.time()), "by": speaker or recorder, "text": text,
         "meeting": _date(meeting), "recorded_by": recorder} | ({"guest": guest} if guest and not speaker else {})
    get(s, iid).setdefault("comments", []).append(c)
    return c


def pick_comment(s: dict, iid: str, cid: str, meeting: str, on: bool) -> None:
    """A member's written comment into that meeting's minutes (the leader picks), or out again."""
    c = next((c for c in get(s, iid).get("comments", []) if c["id"] == cid), None)
    if not c or c.get("meeting"):
        raise ValueError("No such comment.")  # one said at the meeting is in its minutes already
    if on:
        c["minutes"] = _date(meeting)
    elif c.get("minutes") == _date(meeting):
        del c["minutes"]


def delete_comment(s: dict, iid: str, cid: str, by: str, leader: bool) -> None:
    x = get(s, iid)
    c = next((c for c in x.get("comments", []) if c["id"] == cid), None)
    if not c or not (leader or c["by"] == by or c.get("recorded_by") == by):  # the recorder can take back a mistyped one
        raise ValueError("You can only delete your own comments.")
    x["comments"].remove(c)


# ---------------- notes for an upcoming meeting ----------------

def add_note(s: dict, by: str, text: str, meeting: str, pics: list[str] | None = None) -> dict:
    """A member's note for a meeting: e.g. they can't make it, and here's their news."""
    text = _fit(text.replace("\r\n", "\n").strip(), "note")
    if not text:
        raise ValueError("The note is empty.")
    n = {"id": secrets.token_hex(4), "at": int(time.time()), "by": by, "text": text,
         "meeting": _date(meeting), "status": "pending"} | ({"pictures": pics} if pics else {})
    s["notes"].append(n)
    return n


def note_status(s: dict, nid: str, status: str, by: str, leader: bool) -> dict:
    """pending -> read (added to the minutes) or dismissed; the author can withdraw a pending note."""
    n = next((n for n in s["notes"] if n["id"] == nid), None)
    if not n:
        raise ValueError("No such note.")
    if status == "withdrawn":
        if n["by"] != by or n["status"] != "pending":
            raise ValueError("Only your own note, before the meeting uses it.")
        s["notes"].remove(n)
        return n
    if not leader:
        raise ValueError("Only the meeting's leader can do that.")
    n["status"], n["handled_by"] = status, by
    return n


def notes_for(s: dict, meeting: str) -> list[dict]:
    """Pending notes for this meeting, and any left over from earlier ones."""
    return [n for n in s["notes"] if n["status"] == "pending" and n["meeting"] <= meeting]


def close(s: dict, iid: str, by: str, date: str | None = None, how: str = "done") -> dict:
    """Close an item: how is "done", or "dropped" (no longer needed: the minutes say Dropped, not Done)."""
    if how not in ("done", "dropped"):
        raise ValueError("An item is closed as done or dropped.")
    x = get(s, iid)
    if x["status"] != how:
        x["status"], x["closed"] = how, _date(date) or dt.date.today().isoformat()
        _note(x, by, "marked done" if how == "done" else "dropped", **({"meeting": date} if date else {}))
    return x


def reopen(s: dict, iid: str, by: str) -> dict:
    x = get(s, iid)
    if x["status"] != "open":
        x["status"], x["closed"] = "open", None
        _note(x, by, "reopened")
    return x


def remove(s: dict, iid: str, date: str) -> None:
    """Delete an item added by mistake: only at the meeting that opened it. A past motion is a record: never."""
    x = get(s, iid)
    if x["opened"] != date or x["history"][0]["what"] == "recorded a past motion":
        raise ValueError("Only an item added at this meeting can be deleted; mark it done instead.")
    s["items"].remove(x)


def forget_meeting(s: dict, date: str) -> int:
    """A meeting deleted (practice run, test): drop the items it added and reopen the ones it closed."""
    before = len(s["items"])
    s["items"] = [x for x in s["items"] if x["opened"] != date]
    for x in s["items"]:
        if x["closed"] == date:
            x["status"], x["closed"] = "open", None
            _note(x, None, "reopened: the meeting that closed it was deleted")
    return before - len(s["items"])



def from_meeting(s: dict, date: str) -> list[dict]:
    """The items a meeting added, or that hold a comment said at it or picked into its minutes."""
    return [x for x in s["items"] if x["opened"] == date
            or any(date in (c.get("meeting"), c.get("minutes")) for c in x.get("comments", []))]


QUIET_WEEKS = 6


def quiet(x: dict, today: str) -> bool:
    """Open, and nothing has changed for QUIET_WEEKS weeks: worth asking about."""
    last = max([h["at"] for h in x["history"]] + [c["at"] for c in x.get("comments", [])], default=0)
    return x["status"] == "open" and (dt.date.fromisoformat(today) - dt.date.fromtimestamp(last)).days >= 7 * QUIET_WEEKS


# ---------------- what goes in a meeting ----------------

def for_meeting(s: dict, date: str, since: str | None = None) -> tuple[list[dict], list[dict]]:
    """(old, new) business items for the meeting on `date`. `since` is the previous meeting's date:
    items marked done between meetings show as done at this one."""
    def closed_here(x):
        c = x["closed"]
        return bool(c) and (since < c <= date if since else c == date)
    old = [x for x in s["items"] if x["opened"] < date and (
        (x["status"] == "open" and (not x["agenda"] or x["agenda"] <= date)) or closed_here(x))]
    new = [x for x in s["items"] if x["opened"] == date]
    key = lambda x: (x["opened"], s["items"].index(x))
    return sorted(old, key=key), sorted(new, key=key)


def line(club: Club, x: dict, date: str, evs: list[dict] | None = None) -> str:
    """One bullet for the minutes: the text with its formatting, who has it and by when, and Done if
    closed tonight; those end its first line, not a list the text may hold. evs: the calendar's events, to name the
    event an attached item is for (only given for minutes from `event_notes_from` on)."""
    meta = [club.shown_name(x["owner"]) if x["owner"] else None,
            f"due {show_date(x['due'], 'short')}" if x["due"] else None]
    meta = [m for m in meta if m]
    first, nl, rest = x["text"].partition("\n")
    out = first + (f" ({', '.join(meta)})" if meta and x["status"] == "open" else "")
    if evs is not None and (at := event_at(evs, x.get("event"))):
        out += f" (for {at[0]}, {show_date(at[1], 'day')})"
    if x["closed"] and x["closed"] <= date:
        out += " Dropped." if x["status"] == "dropped" else " Done."
    out += nl + rest
    for c in x.get("comments", []):  # picked for these minutes, or said at this meeting: indented under the item
        if date in (c.get("minutes"), c.get("meeting")):
            who = f"{c['guest']}:" if c.get("guest") else f"@[{club.shown_name(c['by'])}]({c['by']})"
            when = "at the meeting" if c.get("meeting") else f"comment, {show_date(dt.date.fromtimestamp(c['at']).isoformat(), 'short')}"
            text = c["text"].replace("\r\n", "\n")  # a form posts \r\n
            first, _, rest = text.partition("\n")  # the note ends its first line, not a list it may hold
            if re.match(r"\s*(>|```|[-*+]\s|\d+\.\s)", first):  # starts with a quote, code or a list: all of it under the name
                first, rest = "", text
            out += f"\n- {who} {first}{' ' if first else ''}({when})" + "".join(f"\n    {r}" for r in rest.split("\n") if rest)
    return out


def sections(s: dict, club: Club, date: str, since: str | None = None) -> dict[str, list[tuple[str, list[str]]]]:
    """Old and New Business for the minutes: each item's line and its pictures."""
    old, new = for_meeting(s, date, since)
    evs = events.load() if date >= event_notes_from() else None  # minutes before this came never name an event
    return {k: [(line(club, x, date, evs), x.get("pictures") or []) for x in v] for k, v in (("Old Business", old), ("New Business", new))}


# ---------------- items attached to a date of a calendar event (item["event"] = {"id", "date"}) ----------------

def event_notes_from() -> str:
    """The first day the minutes named an item's event (event-items-from, written the first time it's asked, as
    pdf.credit_from is): minutes of meetings before it keep their Old and New Business lines as they were."""
    p = DATA / "event-items-from"
    try:
        return dt.date.fromisoformat(p.read_text().strip()).isoformat()
    except (FileNotFoundError, ValueError):  # missing, empty or damaged: written again from today
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic.write(p, today := dt.date.today().isoformat())
        return today


def event_at(evs: list[dict], ev: dict | None) -> tuple[str, str] | None:
    """(title, day) of the event date an item is attached to, as it is now (moved or retitled dates included); None if
    it has no link or the event has gone."""
    e = next((y for y in evs if ev and y["id"] == ev["id"]), None)
    if not e:
        return None
    o = events.occurrence(e, dt.date.fromisoformat(ev["date"]))
    return o["title"], o["start"][:10]


def event_items(s: dict, club: Club, eid: str, date: str) -> list[dict]:
    """The items attached to one date of an event, as plain data for pages, feeds and the minutes' snapshot."""
    return [{"id": x["id"], "text": " ".join(plain(x["text"]).split()), "who": (club.known_name(x["owner"]) or None) if x["owner"] else None,  # never_record: no name
             "due": x["due"], "done": x["status"] != "open", "dropped": x["status"] == "dropped", "owner": x["owner"]}
            for x in s["items"] if x.get("event") == {"id": eid, "date": date}]


def current_link(s: dict, tag: str) -> str:
    """A draft's "id@date" link as it is now: an item re-pointed from that date (events.follow) says where it went."""
    eid, _, day = tag.partition("@")
    x = next((x for x in s["items"] if {"id": eid, "date": day} in x.get("was", [])), None)
    return f"{x['event']['id']}@{x['event']['date']}" if x and x.get("event") else tag


def item_line(i: dict, day: str, mark: bool = True) -> str:
    """One line: "Make a special hat — Jane D, due Dec 12" (the due date only when it isn't the event's day), "Done: " first
    once it's done; mark=False leaves that off for the pages, which show a ✓ Done tag instead."""
    meta = [i["who"], f"due {show_date(i['due'], 'short')}" if i["due"] and i["due"] != day else None]
    return (("Dropped: " if i.get("dropped") else "Done: ") if mark and i["done"] else "") + i["text"] + (f" — {', '.join(m for m in meta if m)}" if any(meta) else "")


def view(club: Club, x: dict, today: str, since: str | None = None) -> dict:
    """An item for the console and the Business page. `since`: the previous meeting, for "new comments"."""
    cutoff = dt.datetime.fromisoformat(since).timestamp() if since else 0  # from that meeting's day on
    at = event_at(events.load(), x["event"]) if x.get("event") else None  # "Fox Hunt, 2026-12-13": what the item is attached to
    return {**x, "event_key": f"{x['event']['id']}@{x['event']['date']}" if at else "", "event_at": at,
            "new_comments": [{**c, "name": c.get("guest") or club.shown_name(c["by"]), "html": str(render(c["text"], names=club))} for c in x.get("comments", []) if c["at"] >= cutoff],
            "owner_name": club.name(x["owner"]) if x["owner"] else None,
            "overdue": bool(x["status"] == "open" and x["due"] and x["due"] < today), "quiet": quiet(x, today)}


# ---------------- reminders (the daily job: `club-minutes reminders`) ----------------

def due_reminders(s: dict, today: dt.date, days_before: int = 3) -> dict[str, list[tuple[dict, str]]]:
    """Owner -> [(item, "soon" | "overdue")] not yet reminded. Each item gets at most one "soon"
    reminder (within days_before of its due date) and one "overdue" reminder (the day after)."""
    out: dict[str, list[tuple[dict, str]]] = {}
    for x in s["items"]:
        if x["status"] != "open" or not x["owner"] or not x["due"]:
            continue
        due = dt.date.fromisoformat(x["due"])
        sent = x.setdefault("reminded", {})
        if due < today and sent.get("overdue") != x["due"]:
            kind = "overdue"
        elif today <= due <= today + dt.timedelta(days=days_before) and sent.get("soon") != x["due"]:
            kind = "soon"
        else:
            continue
        out.setdefault(x["owner"], []).append((x, kind))
    return out


def reminder_email(club: Club, mid: str, items: list[tuple[dict, str]], today: dt.date, url: str) -> tuple[str, str]:
    m = club.members[mid]

    def when(x, kind):
        due = dt.date.fromisoformat(x["due"])
        if kind == "overdue":
            return f"was due {show_date(due, 'weekday')}"
        days = (due - today).days
        return f"due {show_date(due, 'weekday')}" + (" (today)" if days == 0 else " (tomorrow)" if days == 1 else "")
    late = any(k == "overdue" for _, k in items)
    lines = "\n".join(f"- {plain(x['text'])}\n  {when(x, k)}" for x, k in items)
    subject = f"{club.label} club business: " + ("past due" if late else "coming due")
    body = (f"Hi {m.first},\n\nA reminder about club business you're looking after:\n\n{lines}\n\n"
            f"If it's finished, mark it done (or change the date) here: {url}/business\n"
            f"Or just bring it up at the next meeting.\n\n"
            f"To stop these reminders, or choose which emails you get: {url}/profile/email\n\n{club.sign_off}\n{branding.name(club)}")
    return subject, body


def mark_reminded(items: list[tuple[dict, str]]) -> None:
    for x, kind in items:
        x.setdefault("reminded", {})[kind] = x["due"]
