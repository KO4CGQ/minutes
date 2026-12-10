"""Leader console: start a meeting, keep its live state, and save it as draft minutes.

A draft lives in the archive like any meeting (status "draft"). The console's own
working state (report queue, who has the floor) sits beside it in console.json.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import shutil
import threading
import time
from zoneinfo import ZoneInfo

from . import (
    applications,
    atomic,
    auth,
    business,
    chow,
    meetings,
    pictures,
    plugins,
    prefs,
    snapshot,
)
from .club import show_date
from .meeting import Item, Meeting, item_text, one_line
from .store import Archive

log = logging.getLogger("club_minutes.console")
CARRY_FORWARD = ("Upcoming Events",)  # copied from the previous meeting as a starting point (business is tracked)


EVENT = business.EVENT


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_starting = threading.RLock()  # two leaders clicking Start at once still get one meeting
_saving = threading.RLock()  # the console's save and a plugin's mark_present never overlap (each would undo the other's change)

# Who is taking an open meeting's minutes: one console (browser tab) at a time, kept while it's open (it checks in every
# 5 s, and on coming back to the front) and let go HOLD_SECONDS after it closes or loses its connection. Anyone else's console is read-only, with
# Take over. Kept in memory: the app runs as one process, so a restart lets go of every hold (the next save takes it).
HOLD_SECONDS = 120
_holds: dict[str, dict] = {}
closed_by: dict[str, str] = {}  # who submitted or discarded a meeting's minutes, for consoles still open on them
_holding = threading.Lock()


def holder(slug: str, tab: str | None = None) -> dict | None:
    """Whoever else is taking these minutes right now ({member, tab, since}), or None."""
    with _holding:
        h = _holds.get(slug)
        return dict(h) if h and h["tab"] != tab and time.time() - h["at"] < HOLD_SECONDS else None


def hold(archive: Archive, slug: str, member: str, tab: str, take: bool = False, prev: str | None = None) -> dict | None:
    """Keep (or, with take, take over) the minutes for this tab. Returns whoever else holds them (nothing changes), or
    None when this tab now does. Taking over makes the new person the recorder: they take the minutes from here.
    prev: this browser tab's id before a reload (each page load gets a new id, so a duplicated tab never shares one);
    a reloaded console carries on from it without asking."""
    with _holding:
        h = _holds.get(slug)
        now = time.time()
        mine = h and (h["tab"] == tab or (prev and h["tab"] == prev and h["member"] == member))
        other = h and not mine and now - h["at"] < HOLD_SECONDS
        if other and not take:
            return dict(h)
        _holds[slug] = {"member": member, "tab": tab, "at": now, "since": h["since"] if mine else now}
    if other and member != archive.by_slug[slug].recorder:
        m = archive.by_slug[slug]
        m.recorder = member
        m.save(archive.root)
    return None


def release(slug: str, tab: str) -> None:
    with _holding:
        if _holds.get(slug, {}).get("tab") == tab:
            del _holds[slug]


def start(archive: Archive, date: dt.date, leader: str | None, recorder: str | None = None, online: bool = False) -> Meeting:
    """Start the minutes of a meeting, or open them if that date's draft is already there. A new meeting has its recorder
    present: online when `online`, else in person (they can change it in Attendance). Only one meeting is open at a
    time: with another still in progress (say, last week's never submitted), it has to be submitted or discarded first.
    Minutes already in the archive (submitted or imported) never reopen here: they're corrected on their page."""
    with _starting:
        if (m := archive.by_slug.get(date.isoformat())):
            if m.status != "draft":
                raise ValueError(f"{show_date(date, 'long')}'s minutes are already in the archive. To fix something, "
                                 "use Correct these minutes on that page.")
            sync_applications(archive, m)  # a guest may have become a candidate since the minutes were started
            m.save(archive.root)
            archive.reload()
            return archive.by_slug[m.slug]
        if (archive.root / date.isoformat() / "minutes.md").exists():  # on disk but not loaded: unreadable
            raise ValueError(f"{show_date(date, 'long')}'s minutes exist but can't be read, so a new draft would replace them. "
                             "Ask an admin to look at the file (see the server log).")
        if (open_ := [m for m in archive.meetings if m.status == "draft"]):
            raise ValueError(f"The minutes of {show_date(open_[0].date, 'long')} are still open: continue them, or discard them, "
                             "before starting another meeting.")
        return _start(archive, date, leader, recorder, online)


def _start(archive: Archive, date: dt.date, leader: str | None, recorder: str | None, online: bool = False) -> Meeting:
    m = Meeting(date=date, status="draft", leader=leader, recorder=recorder)
    opened = archive.root / m.slug / "opened"
    opened.parent.mkdir(parents=True, exist_ok=True)
    opened.write_text(str(int(time.time())))
    if recorder:
        (m.remote if online else m.in_person).append(recorder)
    prev = previous(archive, date)
    for sec in archive.club.sections():  # the club's agenda, in its order
        m.sections[sec] = []
    if prev:
        # events already past drop off; undated ones stay until a leader removes them
        m.sections["Upcoming Events"] = [Item(i.text, when=i.when, until=i.until, cal=i.cal, event=i.event) for i in prev.items("Upcoming Events")
                                         if not i.when or (i.until or i.when)[:10] >= date.isoformat()]
    # Old Business: every tracked item still open (business.py).
    m.sections.update(business_sections(archive, m.slug))
    # The next few chow nights after tonight, from the chow schedule.
    if archive.club.has("chow"):
        later = [(d, x) for d, x in chow.upcoming(chow.load(), date + dt.timedelta(days=1), n=4)]
        m.sections["Upcoming Chow"] = [Item(chow.describe(archive.club, d, x)) for d, x in later]
    sync_applications(archive, m)
    m.save(archive.root)
    archive.reload()
    return archive.by_slug[m.slug]


def _applications(archive: Archive) -> list[dict]:
    try:
        return applications.load()["items"]
    except ValueError:  # damaged (logged by load): the meeting goes on without the candidates
        return []


def sync_applications(archive: Archive, m: Meeting) -> None:
    """The minutes' Membership Applications section: the candidates, and any vote recorded at this meeting."""
    lines = applications.section_lines(archive.club, _applications(archive), m.slug, [x.date for x in archive.meetings])
    m.sections.pop(applications.SECTION, None)
    if lines:
        m.sections[applications.SECTION] = [Item(t) for t in lines]


def applicants(archive: Archive, slug: str) -> dict:
    return applications.console_view(archive.club, _applications(archive), slug, [x.date for x in archive.meetings])


def vote(archive: Archive, slug: str, aid: str, yes, no) -> None:
    """Record the paper ballot's count (or the acceptance) for a candidate at this meeting; ValueError says why not."""
    m = archive.by_slug[slug]
    _draft(m)
    if m.date > dt.date.today():
        raise ValueError("You can record the vote at the meeting, not before.")
    here = len(m.in_person) + len(m.remote)  # 0: attendance not taken yet, so nothing to compare with
    if here and all(type(n) is int for n in (yes, no)) and yes + no > here:
        raise ValueError(f"The yes and no counts add up to more than the {here} members marked present: finish Attendance first.")
    applications.record_vote(archive.club, aid, slug, [x.date for x in archive.meetings], yes, no)
    sync_applications(archive, m)
    m.save(archive.root)
    archive.reload()


def sponsor(archive: Archive, slug: str, aid: str, mid: str, at_meeting: bool, signed_on: str, by: str, handles: bool = False) -> None:
    """Record the sponsor of an application at this meeting: a candidate at once (and up for a vote tonight when the club
    has no waiting period); ValueError says why not."""
    m = archive.by_slug[slug]
    _draft(m)
    applications.sponsor_at_meeting(archive.club, aid, mid, at_meeting, signed_on, by, handles=handles)
    sync_applications(archive, m)
    m.save(archive.root)
    archive.reload()


def business_state(archive: Archive) -> dict:
    s = business.load()
    if not s["seeded"]:
        business.seed(s, archive.meetings)
        business.save(s)
    return s


def business_sections(archive: Archive, slug: str, s: dict | None = None) -> dict[str, list[Item]]:
    s = s or business_state(archive)
    return {k: [Item(t, pictures=p) for t, p in v] for k, v in business.sections(s, archive.club, slug, _since(archive, slug)).items()}


def _since(archive: Archive, slug: str) -> str | None:
    prev = previous(archive, dt.date.fromisoformat(slug))
    return prev.slug if prev else None


def business_items(archive: Archive, slug: str, s: dict | None = None) -> dict:
    """The console's Old and New Business: tracked items as of this meeting."""
    s = s or business_state(archive)
    since = _since(archive, slug)
    old, new = business.for_meeting(s, slug, since)
    return {"old": [business.view(archive.club, x, slug, since) for x in old],
            "new": [business.view(archive.club, x, slug, since) for x in new],
            "notes": [{**n, "name": archive.club.name(n["by"])} for n in business.notes_for(s, slug)]}


def sync_business(archive: Archive, slug: str, s: dict) -> None:
    """After a business item changes, rewrite that draft's Old and New Business (the live view reads them)."""
    m = archive.by_slug.get(slug)
    if m and m.status == "draft":
        m.sections.update(business_sections(archive, slug, s))
        m.save(archive.root)


def previous(archive: Archive, date: dt.date) -> Meeting | None:
    return next((m for m in archive.meetings if m.date < date and m.status != "draft"), None)


def state_path(archive: Archive, slug: str):
    return archive.root / slug / "console.json"


def load_state(archive: Archive, slug: str) -> dict:
    p = state_path(archive, slug)
    return json.loads(p.read_text()) if p.exists() else {"done": [], "skipped": [], "current": None}


def context(archive: Archive, m: Meeting) -> dict:
    """Everything the console page needs, as JSON-able data."""
    club = archive.club
    members = sorted(
        (x for x in club.members.values() if x.status.lower() not in ("silent key", "inactive")),
        key=lambda x: (x.last, x.first))
    history = {}
    for x in members:
        past = [(mt.date.isoformat(), it.text) for mt in archive.meetings if mt.date < m.date
                for it in mt.items("Community Reports") if it.member == x.id][:3]
        history[x.id] = past
    guests = {}
    past = []  # earlier guests who aren't members, most recent first (for the quick-pick buttons)
    apps = _applications(archive)
    for g in archive.guests():
        call = g["callsign"] if club.ham else None  # not an amateur radio club: callsigns aren't shown or matched
        step = applications.step(applications.for_guest(apps, g["name"]))  # no invite for a guest who has applied
        if not g.get("member") and g["visits"][-1][0] < m.date:
            past.append({"name": g["name"], "callsign": call, "visits": len(g["visits"]),
                         "last": g["visits"][-1][0].isoformat(), "app": step})
        info = {"name": g["name"], "callsign": call, "visits": len(g["visits"]),
                "last": g["visits"][-1][0].isoformat(), "member": g.get("member"), "app": step}
        for n in g["names"]:  # as first listed, and as they spelled it on their application
            guests[_key(n)] = info
        if call:
            guests[_key(call)] = info
    people = applicants(archive, m.slug)
    waiting = people["waiting"]
    return {
        "meeting": {
            "slug": m.slug, "date": m.slug, "status": m.status, "leader": m.leader,
            "in_person": m.in_person, "remote": m.remote, "guests": m.guests, "visitors": m.visitors,
            "sections": {s: [{"text": i.text, "member": i.member, "when": i.when, "until": i.until, "cal": i.cal, "event": i.event, "pictures": i.pictures} for i in m.items(s)]
                         for s in m.section_order(club.sections())},
        },
        "state": load_state(archive, m.slug),
        "members": [{"id": x.id, "name": x.name, "short": club.shown_name(x.id), "callsign": x.callsign if club.ham else None}
                    for x in members],
        "ham": club.ham,
        "history": history,
        "guest_history": guests,
        "past_guests": sorted(past, key=lambda g: (g["last"], g["visits"]), reverse=True),
        # the console's steps, between Attendance and Review; Membership Applications too when one waits for a sponsor
        "sections": [*(order := m.section_order(club.sections())), *([applications.SECTION] if applications.SECTION not in order and waiting else [])],
        "hints": club.section_hints(),  # for the club's own sections
        "quorum": quorum_rule(club),
        "invite_after": int(club.info.get("invite_after_visits", 3)),
        "today": dt.datetime.now(ZoneInfo(club.timezone)).date().isoformat(),  # the club's, for date boxes' limits
        "events_public": "events" in (club.info.get("public_calendars") or []),  # Club events shown to anyone
        "email": {"roster": len(recipients(archive)), "only_to": club.email.get("only_to")},
        "chow": chow_tonight(archive, m) if club.has("chow") else None,
        "business": business_items(archive, m.slug),
        "applicants": people,
        "celebrations": celebrations(club, m.date),
        "paid_since": paid_since(archive, m.date),
        "video_guests": plugins.console_attendance(club),
        **calendar_ahead(archive, m.date),
    }


def attendance(archive: Archive, slug: str) -> dict:
    """The console's check-in answer: attendance as it is now (a plugin may have marked someone online since the last
    save) and the guests plugins see in a video meeting, for the open console to show."""
    guests = plugins.console_attendance(archive.club)
    m = archive.by_slug[slug]
    return {"in_person": m.in_person, "remote": m.remote, "video_guests": guests}


def open_meeting(archive: Archive) -> dict | None:
    """For plugins (Api.meeting): the draft open in the console, its date, when the console opened it (kept in the
    meeting's folder as `opened`) and that night's online link from the calendar's weekly meeting ('' if none)."""
    from . import events
    m = next((m for m in archive.meetings if m.status == "draft"), None)
    if not m:
        return None
    opened = archive.root / m.slug / "opened"
    try:
        when = int(opened.read_text())
    except (OSError, ValueError):  # drafts from before this existed, or a torn write: count from now
        when = int(time.time())
        opened.parent.mkdir(parents=True, exist_ok=True)
        opened.write_text(str(when))
    online = next((events.occurrence(e, m.date)["online"] for e in events.load()
                   if e.get("meeting") and m.date in events.dates(e, m.date, m.date)), "")
    return {"date": m.slug, "opened": when, "online": online, "present": [*m.in_person, *m.remote]}


def mark_present(archive: Archive, id: str, by: str, in_person: bool = False) -> bool:
    """For plugins (Api.mark_present): tick a member present (online, or in person) in the open meeting unless they're
    in its attendance already. The same lock and save as the console's own, so every view picks it up."""
    with _saving:
        m = next((m for m in archive.meetings if m.status == "draft"), None)
        if not m or id not in archive.club.members or id in m.in_person or id in m.remote:
            return False
        (m.in_person if in_person else m.remote).append(id)
        m.quorum = archive.club.quorum_record(m.in_person + m.remote)
        m.save(archive.root)
        archive.reload()
    log.info("%s marked %s %s in the %s meeting", by, id, "in person" if in_person else "online", m.slug)
    return True


def quorum_rule(club) -> dict | None:
    """What the console needs to count a quorum as people are ticked (the browser counts): the rule, the members needed
    and who counts. None when the club has no rule."""
    if not club.quorum:
        return None
    active, officers = club.quorum_ids()
    return {**club.quorum, "needed": club.quorum_needed(), "active": active, "officer_ids": officers}


def paid_since(archive: Archive, date: dt.date) -> list[str]:
    """What the Treasurer recorded as paid since the last meeting, for the leader to read under Bills (and add on a tap)."""
    from . import treasurer
    s = treasurer.load()
    if not treasurer.on(s):
        return []
    prev = previous(archive, date)
    lo = prev.date.isoformat() if prev else (date - dt.timedelta(days=7)).isoformat()
    return [f"Paid {treasurer.money(e['cents'])}: {e['note'] or treasurer.categories(s).get(e.get('category'), 'expense')}"
            for e in sorted(s["entries"], key=lambda e: e["date"]) if e["kind"] == "expense" and lo < e["date"] <= date.isoformat()]


def _on(year: int, mmdd: str) -> dt.date:
    """MM-DD (or MM, meaning the 1st) in a given year; Feb 29 falls on the 28th in other years."""
    month, day = int(mmdd[:2]), int(mmdd[3:5]) if len(mmdd) > 2 else 1
    return dt.date(year, month, 28 if (month, day) == (2, 29) and year % 4 else day)


READ_OUT = ("events", "community", "planning", "holiday", "birthday")  # chow has its own step


def calendar_ahead(archive: Archive, date: dt.date, days: int = 92) -> dict:
    """What's on the calendar from the meeting's day on, for the leader to read out under Upcoming Events: club and
    community events, Planning, holidays and birthdays shared with everyone. Left out: events ticked to leave out (the
    weekly meeting by default), business items' due dates (Old Business has them) and the minutes' own Upcoming Events.
    series: a repeating event's id (its dates share it), else None. next_meeting: the meeting
    event's next date, else a week on."""
    from . import calview
    from . import events as store
    evs = store.load()
    quiet = {e["id"] for e in evs if store.quiet(e)}
    items, _ = calview.entries(archive.club, archive, "", date, date + dt.timedelta(days=days))  # "": no private birthdays
    out = [{"start": e.start.isoformat(), "end": e.end.isoformat(), "time": e.time, "title": e.title, "where": e.where,
            "series": e.id if e.repeats else None,  # a repeating event's dates share it: the console can show the next only
            "event": f"{e.id}@{e.key}" if e.key else None,  # which event date (its original date), for attaching business items
            "kind": calview.KINDS[e.kind], "cal": e.kind if e.kind in store.CALS else "events",
            # for "Add to the minutes": the same form as an Upcoming Event's when/until
            "when": f"{e.starts:%Y-%m-%dT%H:%M}" if e.starts else e.start.isoformat(),
            "until": f"{e.ends:%Y-%m-%dT%H:%M}" if e.ends else (e.end.isoformat() if e.end > e.start else None)} for e in items
           if e.kind in READ_OUT and not e.from_minutes and e.id not in quiet and not (e.id or "").startswith("due-")]
    after = meetings.nights(archive.club, date + dt.timedelta(days=1), date + dt.timedelta(days=60))
    return {"calendar": out, "next_meeting": min(after, default=date + dt.timedelta(days=7)).isoformat()}


def celebrations(club, date: dt.date) -> list[str]:
    """Birthdays (shared with members only) and membership anniversaries in the week up to tonight, so each is
    greeted at exactly one weekly meeting. A month-only birthday counts from the 1st: the month's first meeting."""
    out = []
    for m in club.members.values():
        if m.status.lower() in ("inactive", "silent key"):
            continue
        for year in {date.year, (date - dt.timedelta(days=6)).year}:
            try:
                if m.birthday and "birthday" in m.share and 0 <= (date - _on(year, m.birthday)).days < 7:
                    month = len(m.birthday) == 2 and f" ({_on(year, m.birthday):%B})" or ""
                    out.append(f"Happy birthday, {m.name}!{month}")
                since = m.member_since and dt.date.fromisoformat(m.member_since)
                if since and year > since.year and 0 <= (date - _on(year, f"{since:%m-%d}")).days < 7:
                    n = year - since.year
                    out.append(f"{m.name}: {n} year{'s' if n > 1 else ''} as a member")
            except ValueError:
                continue  # something odd typed into the sheet
    return sorted(out)


def _when(v) -> str | None:
    """An event's date, or date and time, from the browser; anything else is dropped."""
    try:
        return v if v and dt.datetime.fromisoformat(v) and len(v) in (10, 16) else None
    except (TypeError, ValueError):
        return None


def _span(when, until) -> tuple[str | None, str | None]:
    """A valid start, and an end only if it's valid and not before the start."""
    when, until = _when(when), _when(until)
    if not when or not until:
        return when, None
    if len(when) == 10:  # an all-day event ends on a day: its last day, after the first
        return when, until[:10] if until[:10] > when else None
    if len(until) == 10:  # a timed event with only an end date: the last day, on or after the start's day
        return when, until if until >= when[:10] else None
    return when, until if until > when else None


class Unrecorded(ValueError):
    """Text naming someone the club never records (never_record): the leader is told, nothing is saved."""


class Unreadable(Exception):
    """A console save that isn't the shape the console sends (a 400)."""


def apply(archive: Archive, slug: str, data: dict) -> Meeting:
    """Save the console's full meeting state (last write wins)."""
    with _saving:
        return _apply(archive, slug, data)


def _apply(archive: Archive, slug: str, data: dict) -> Meeting:
    m = archive.by_slug[slug]
    _draft(m)
    d, club = data["meeting"], archive.club

    def members(v) -> list[str]:  # roster ids only, any status; an old callsign becomes the current one
        return [x for x in dict.fromkeys(club.canonical(x) for x in v if isinstance(x, str)) if x in club.members]

    def text(v, lines=False) -> str:
        if not isinstance(v, str):
            raise TypeError
        return item_text(v) if lines else one_line(v)
    try:  # everything read first: a save of the wrong shape changes nothing
        leader = d.get("leader")
        if leader is not None and not isinstance(leader, str):
            raise TypeError
        in_person = members(d.get("in_person") or [])
        remote = [x for x in members(d.get("remote") or []) if x not in in_person]
        guests = [{k: v for k, v in g.items() if k in ("name", "callsign", "notes", "online") and v and isinstance(v, str | bool)}
                  for g in d.get("guests") or [] if text(g.get("name", ""))]
        visitors = d.get("visitors") or 0
        if not isinstance(visitors, int):
            raise TypeError
        sec = d.get("sections") or {}
        sections = {s: [Item(text(i["text"], True), i.get("member") if isinstance(i.get("member"), str) and i.get("member") else None, *_span(i.get("when"), i.get("until")),
                             i.get("cal") if i.get("cal") in ("community", "planning") else None, pictures.ids(i.get("pictures")),
                             i["event"] if isinstance(i.get("event"), str) and EVENT.fullmatch(i["event"]) else None)
                        for i in sec.get(s) or [] if text(i.get("text", ""), True)]
                    for s in m.section_order(club.sections())}  # only sections these minutes have: no others from the browser
    except (TypeError, AttributeError, KeyError):
        raise Unreadable from None
    for items in sections.values():
        if any(club.is_redacted(i.text) for i in items):  # never_record, as in web._unrecorded
            raise Unrecorded("That names someone the club never records in the minutes: leave the name out.")
    m.leader = leader or m.leader
    m.in_person, m.remote, m.visitors = in_person, remote, max(0, visitors)
    m.quorum = club.quorum_record(in_person + remote)  # kept as it was that night, whatever the roster does later
    m.guests = [g for g in guests if not club.is_redacted(g["name"])]
    m.sections = sections
    m.sections.update(business_sections(archive, slug))  # tracked: never from the browser
    sync_applications(archive, m)
    m.save(archive.root)
    state_path(archive, slug).write_text(json.dumps(data.get("state") or {}))
    archive.reload()
    return archive.by_slug[slug]


def _draft(m: Meeting) -> None:
    """The console only works on drafts: minutes in the archive are changed by a correction (corrections.py), which
    keeps the old version, never by the console (whose submit would rebuild sections from today and email the club)."""
    if m.status != "draft":
        raise ValueError("These minutes are already in the archive. To fix something, use Correct these minutes on their page.")


def submit(archive: Archive, slug: str, by: str | None = None) -> Meeting:
    _draft(archive.by_slug[slug])
    plugins.console_attendance(archive.club)  # plugins settle attendance (video joins) before the minutes are final
    m = archive.by_slug[slug]
    # Upcoming Chow comes from the chow schedule as it stands now: tonight's chow, tonight's changes, what's next.
    if archive.club.has("chow"):
        m.sections["Upcoming Chow"] = [Item(t) for t in chow.minutes_section(archive.club, chow.load(), chow.history(), slug)]
    m.sections.update(business_sections(archive, slug))
    s = business_state(archive)
    for i in m.items("Upcoming Events"):  # an event added from the calendar keeps the items attached to it as they stand tonight
        if i.event and i.when:
            i.event = business.current_link(s, i.event)  # the event may have moved or split since the draft linked it
            eid, _, day = i.event.partition("@")
            i.frozen = [{"text": one_line(x["text"]), "who": one_line(x["who"] or "") or None, "due": x["due"], "done": x["done"], "dropped": x["dropped"]}
                        for x in business.event_items(s, archive.club, eid, day)]
    sync_applications(archive, m)
    m.status = "published"
    m.shown = snapshot.take(archive.club, m)  # the minutes keep what they show from today (snapshot.py)
    m.save(archive.root)
    applications.settle(slug)  # a vote recorded here: passed, or turned down
    _holds.pop(slug, None)  # finished: nobody holds them now
    if by:
        closed_by[slug] = by
    archive.reload()
    return archive.by_slug[slug]


def discard(archive: Archive, slug: str, by: str | None = None) -> None:
    """Delete a draft (e.g. a practice run). Submitted minutes can't be discarded."""
    m = archive.by_slug[slug]
    _draft(m)
    try:
        shutil.rmtree(archive.root / slug)
    except FileNotFoundError:  # already deleted on the server (delete-meeting without a restart): just forget it
        pass
    _holds.pop(slug, None)
    if by:
        closed_by[slug] = by
    s = business.load()
    business.forget_meeting(s, slug)
    business.save(s)
    archive.reload()


def recipients(archive: Archive, how: str | None = None) -> list[str]:
    """Roster addresses that get the minutes: everyone with an email who isn't Inactive or a Silent Key,
    and hasn't turned them off. `how` picks those who want the PDF ("pdf") or just a link ("link")."""
    return sorted({m.email.strip() for m in prefs.emailable(archive.club)
                   if prefs.wants(m.id, "minutes") in ((how,) if how else ("pdf", "link"))}, key=str.lower)


def email_status(archive: Archive, slug: str, name: str = "emailed.json") -> dict | None:
    p = archive.root / slug / name
    try:
        return json.loads(p.read_text()) if p.exists() else None
    except ValueError:  # torn by a crash mid-write: as failed, so Send it now offers it again
        return {"error": "the email's record is damaged"}


def reply_address(m) -> str | None:
    """A member's email for Reply-To only if they share it with members; else None (the club's address)."""
    return m.email if m and m.email and "email" in m.share else None


def reply_addresses(*members) -> str | None:
    """Reply-To for several members (the recorder and the leader): those who share their email, else None (the club's)."""
    out = []
    for m in members:
        if (a := reply_address(m)) and a.lower() not in (x.lower() for x in out):
            out.append(a)
    return ", ".join(out) or None


def mark_pending(archive: Archive, slug: str, name: str, url: str, what: list[str] | None = None) -> None:
    """Note that `name`'s email is due, so a failed or lost send (an email server error, a restart mid-send) can be sent
    again: from the meeting page, or by the daily job (corrections.retry_pending). A successful send removes it."""
    p = archive.root / slug / f"{name}.pending"
    atomic.write(p, json.dumps({"at": int(time.time()), "url": url, "what": what or []}))


PENDING_DAYS = 90  # as the Email log keeps its entries


def drop_old_pending(archive: Archive) -> list[str]:
    """Delete notes of emails still unsent after PENDING_DAYS (a send that keeps failing): they hold the "what changed"
    lines. Returns what was dropped, as meeting/note."""
    gone = []
    for p in archive.root.glob("*/*.pending"):
        if time.time() - p.stat().st_mtime > PENDING_DAYS * 86400:
            p.unlink(missing_ok=True)
            gone.append(f"{p.parent.name}/{p.name}")
    return gone


def unsent(archive: Archive, slug: str, after: int = 600) -> list[str]:
    """The emails of this meeting still due `after` seconds on (status names, e.g. emailed.json): not sent, or failed."""
    out = []
    for p in sorted((archive.root / slug).glob("*.json.pending")):
        name, st = p.name.removesuffix(".pending"), email_status(archive, slug, p.name.removesuffix(".pending"))
        if st and st.get("error") or not st and time.time() - p.stat().st_mtime > after:
            out.append(name)
    return out


def send_to_members(archive: Archive, slug: str, subject: str, body: str, pdf_note: str, make_pdf, reply_to, name: str) -> dict:
    """Email members who want the PDF (attached, from make_pdf()) and those who want a link (body less pdf_note). Test
    mode (email.only_to) applies. The outcome, or the error, is kept in the meeting's folder as `name`."""
    club = archive.club
    to, links = recipients(archive, "pdf"), recipients(archive, "link")
    try:
        pdf = make_pdf() if to else None
        sent = auth.send_email(to, subject, body, attachments=[(pdf[0], pdf[1], "application/pdf")],
                               only_to=club.email_only_to(), reply_to=reply_to) if to else 0
        sent += auth.send_email(links, subject, body.replace(pdf_note, "").replace("a link instead of the PDF", "the PDF attached instead"),
                                only_to=club.email_only_to(), reply_to=reply_to) if links else 0
        status = {"at": int(time.time()), "sent": sent, "roster": len(to) + len(links), "test_mode": club.email_only_to() is not None}
    except Exception as e:
        log.exception("emailing %s failed", subject)
        status = {"at": int(time.time()), "error": str(e)}
    atomic.write(archive.root / slug / name, json.dumps(status))
    if "error" not in status:
        (archive.root / slug / f"{name}.pending").unlink(missing_ok=True)
    return status


def email_minutes(archive: Archive, slug: str, make_pdf, url: str) -> dict:
    """Email submitted minutes (PDF from make_pdf() attached) to the roster, once.

    Test mode (email.only_to) applies. The outcome, or the error, is kept in emailed.json.
    """
    if (done := email_status(archive, slug)) and not done.get("error"):
        return done
    m = archive.by_slug[slug]
    club = archive.club
    leader = club.members.get(m.leader or "")
    recorder = club.members.get(m.recorder or "") if m.recorder != m.leader else None
    repliers = [x for x in (recorder or leader, leader) if reply_address(x)]  # the recorder and the leader
    repliers = list({x.id: x for x in repliers}.values())
    date = show_date(m.date, "document")
    body = (f"Here are the minutes of the {club.label} meeting of {date}"
            f"{f', led and recorded by {leader.name}' if leader and m.recorder == m.leader else f', led by {leader.name}' if leader else ''}"
            f"{f', recorded by {recorder.name}' if recorder else ''}. The PDF is attached.\n\n"
            f"Read them online, along with past minutes: {url}\n\n"
            f"Replies go to {' and '.join(x.first for x in repliers) or 'the club'}.\n\n"
            f"To get a link instead of the PDF, or stop these emails: {url.split('/meetings/')[0]}/profile/email\n\n{club.sign_off}\n{club.label}")
    subject, reply_to = f"{club.label} meeting minutes, {date}", reply_addresses(*repliers)
    return send_to_members(archive, slug, subject, body, " The PDF is attached.", make_pdf, reply_to, "emailed.json")


def chow_tonight(archive: Archive, m: Meeting) -> dict:
    """Tonight's chow for the console panel, and the members who could have covered it."""
    s = chow.load()
    x = s["nights"].get(m.slug) or {}
    nxt = chow.upcoming(s, m.date + dt.timedelta(days=1), n=1)
    club = archive.club
    return {"date": m.slug, "member": x.get("member"), "name": club.name(x["member"]) if x.get("member") else None,
            "status": x.get("status", "scheduled") if x else None, "covered_by": x.get("covered_by"),
            "note": x.get("note", ""), "next": chow.describe(club, *nxt[0]) if nxt else None,
            "section": chow.minutes_section(club, s, chow.history(), m.slug), "missed_note": _missed_note(club, m.date)}


def _missed_note(club, date: dt.date) -> str:
    """What "Not provided" costs the member, for the console to say before recording it: the Treasurer's fee for a
    missed night, while dues are tracked, and the bylaws section if club.yaml gives one."""
    from . import treasurer
    s = treasurer.load()
    fee = treasurer.rate(treasurer.config(s), "missed_chow", date.isoformat()) if treasurer.members_see(s) else 0
    return f"{treasurer.money(fee)} is added to their dues{club.cite('missed_chow')}." if fee else ""
