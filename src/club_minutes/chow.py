"""Chow list: who brings the snack on each meeting night. The app is the source of truth.

State lives in chow.json in the data directory; every change is appended to chow-log.jsonl.

- Nights: date -> member, plus status: scheduled (default), provided, missed, covered (someone else
  brought it, e.g. a "pizza bomb" delivered by a member who wasn't there; not a miss), or none
  (no chow that night, e.g. a holiday).
- Rotation: the same order every round; new members go to the bottom. Members waiting to be added
  (`pending`) aren't scheduled until a leader adds them.
- Constraints: weeks of the month a member can't do, and date ranges they're away.
- Swaps: a member asks another to trade nights; the other approves or declines. Leaders can swap or
  assign directly. Changes made on a night with a draft meeting are added to its minutes on Submit.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from . import atomic, auth, branding, meetings, regions
from .club import DATA, WEEKDAYS, Club, show_date  # noqa: F401  (WEEKDAYS: others import it from here)

log = logging.getLogger("club_minutes.chow")
lock = threading.Lock()  # one change to chow.json at a time (the web app has several threads)
STATUSES = ("scheduled", "provided", "missed", "covered", "none")


def _path() -> Path:
    return DATA / "chow.json"


def load() -> dict:
    p = _path()
    s = json.loads(p.read_text()) if p.exists() else {}
    for k, v in (("nights", {}), ("order", []), ("pending", []), ("constraints", {}), ("swaps", [])):
        s.setdefault(k, v)
    return s


def save(s: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic.write(p, json.dumps(s, indent=1, sort_keys=True), 0o600)


def history(limit: int = 500) -> list[dict]:
    p = DATA / "chow-log.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()][::-1][:limit]


def _log(action: str, by: str, **details) -> dict:
    e = {"id": secrets.token_hex(5), "at": int(time.time()), "action": action, "by": by, **details}
    p = DATA / "chow-log.jsonl"
    with auth._log_locked():  # the daily trim holds it while it rewrites the file
        with p.open("a") as f:
            f.write(json.dumps(e) + "\n")
        os.chmod(p, 0o600)
    return e


def night(s: dict, date: str) -> dict:
    return s["nights"].setdefault(date, {"member": None, "status": "scheduled"})


def upcoming(s: dict, today: dt.date | None = None, n: int = 12) -> list[tuple[str, dict]]:
    today = (today or dt.date.today()).isoformat()
    return [(d, x) for d, x in sorted(s["nights"].items()) if d >= today][:n]


def past(s: dict, today: dt.date | None = None, n: int = 20) -> list[tuple[str, dict]]:
    today = (today or dt.date.today()).isoformat()
    return [(d, x) for d, x in sorted(s["nights"].items(), reverse=True) if d < today][:n]


def describe(club: Club, date: str, x: dict) -> str:
    """One line for the minutes' Upcoming Chow section."""
    day = show_date(date, "short")
    if x.get("status") == "none":
        return f"{day}: no chow{f' ({x['note']})' if x.get('note') else ''}"
    return f"{day}: {club.name(x['member'])}" if x.get("member") else f"{day}: (open)"


# ---------------- rotation ----------------

def eligible(club: Club, s: dict, mid: str, date: dt.date) -> bool:
    m = club.members.get(mid)
    if not m or m.status.lower() in ("inactive", "silent key"):
        return False
    c = s["constraints"].get(mid) or {}
    if (date.day - 1) // 7 + 1 in (c.get("not_weeks") or []):
        return False
    return not any(a <= date.isoformat() <= b for a, b in c.get("away") or [])


def next_up(club: Club, s: dict) -> str | None:
    """Who the rotation continues with: set by a leader (swaps can make the last night misleading),
    else the member after whoever has the last assigned night."""
    order = [m for m in s["order"] if m in club.members]
    if s.get("next") in order:
        return s["next"]
    assigned = [x["member"] for _, x in sorted(s["nights"].items()) if x.get("member") and x.get("status") != "none"]
    if assigned and assigned[-1] in order:
        return order[(order.index(assigned[-1]) + 1) % len(order)]
    return order[0] if order else None


def add_to_rotation(club: Club, s: dict, mid: str, by: str) -> None:
    """A new member joins at the end of the current round: just before whoever is next up, so everyone
    already in the rotation takes their turn first."""
    if mid in s["order"]:
        return
    nxt = next_up(club, s)
    order = list(s["order"])
    order.insert(order.index(nxt) if nxt in order else len(order), mid)
    if nxt:
        s["next"] = nxt  # otherwise "after the last night's member" would now point at the newcomer
    set_order(s, order, by)


def generate(club: Club, s: dict, until: dt.date, by: str, today: dt.date | None = None) -> list[str]:
    """Fill empty meeting nights up to `until`, continuing the rotation from next_up().

    A member who can't do a night (constraint) keeps their turn and gets the next night they can do.
    Returns the dates filled.
    """
    today = today or dt.date.today()
    if until > today + dt.timedelta(days=731):
        raise ValueError("Fill nights up to two years ahead at most.")
    order = [m for m in s["order"] if m in club.members]
    if not order:
        return []
    assigned = [d for d, x in sorted(s["nights"].items()) if x.get("member") and x.get("status") != "none"]
    start = max(today, dt.date.fromisoformat(assigned[-1]) + dt.timedelta(days=1)) if assigned else today
    i = order.index(next_up(club, s))
    waiting: list[str] = []  # skipped by a constraint, first in line for the next night they can do
    skipped: list[str] = []  # turns passed over on purpose ("skip their next turn")
    filled = []
    for d in meetings.nights(club, start, until, chow=True):
        x = s["nights"].get(d.isoformat())
        if x and (x.get("member") or x.get("status") == "none"):
            continue
        pick = next((w for w in waiting if eligible(club, s, w, d)), None)
        if pick:
            waiting.remove(pick)
        for _ in range(len(order)):
            if pick:
                break
            cand, i = order[i], (i + 1) % len(order)
            c = s["constraints"].get(cand) or {}
            if c.get("skip", 0) > 0:  # e.g. they covered this turn early: pass over them once, no make-up night
                c["skip"] -= 1
                skipped.append(cand)
                continue
            if eligible(club, s, cand, d):
                pick = cand
            elif club.members.get(cand) and club.members[cand].status.lower() not in ("inactive", "silent key"):
                waiting.append(cand)
        if not pick:
            continue
        s["nights"][d.isoformat()] = {"member": pick, "status": "scheduled"}
        filled.append(d.isoformat())
    if filled:
        s["next"] = order[i] if not waiting else waiting[0]  # whoever's turn comes next
        _log("generate", by, dates=filled, **({"skipped": skipped} if skipped else {}))
    return filled


# ---------------- changes by leaders ----------------

def assign(club: Club, s: dict, date: str, mid: str | None, by: str, url: str = "") -> None:
    x = night(s, date)
    old = x.get("member")
    x.update(member=mid or None, status="scheduled")
    x.pop("note", None)
    e = _log("assign", by, date=date, old=old, new=mid)
    _tell(club, [old, mid], f"Chow night changed: {_day(date)}",
          f"{club.name(by)} changed chow for {_day(date)}: {club.name(old) if old else '(open)'} -> "
          f"{club.name(mid) if mid else '(open)'}.", url, e)


def set_none(s: dict, date: str, note: str, by: str) -> None:
    x = night(s, date)
    old = x.get("member")
    s["nights"][date] = {"member": None, "status": "none", "note": note.strip()[:80]}
    _log("no_chow", by, date=date, old=old, note=note.strip()[:80])


def swap(club: Club, s: dict, a: str, b: str, by: str, url: str = "", request: str | None = None) -> dict:
    """Trade the members of two nights. Both members, and the Secretary, are emailed."""
    if a == b:
        raise ValueError("Pick two different nights.")
    xa, xb = night(s, a), night(s, b)
    if not (xa.get("member") and xb.get("member")):
        raise ValueError("Both nights need someone assigned to swap them.")
    ma, mb = xa["member"], xb["member"]
    xa["member"], xb["member"] = mb, ma
    e = _log("swap", by, dates=[a, b], members=[ma, mb], request=request)
    _tell(club, [ma, mb], f"Chow swap: {club.name(ma)} and {club.name(mb)}",
          f"{club.name(ma)} now brings chow on {_day(b)}, and {club.name(mb)} on {_day(a)}."
          + (f" (Arranged by {club.name(by)}.)" if by not in (ma, mb) else ""), url, e)
    return e


def record(club: Club, s: dict, date: str, status: str, by: str, covered_by: str | None = None, note: str = "") -> None:
    """On meeting night: did the scheduled member provide chow? (a missed night can carry a fee: Treasurer settings)."""
    if status not in ("provided", "missed", "covered", "scheduled"):
        raise ValueError("Unknown status")
    x = night(s, date)
    x["status"] = status
    x["covered_by"] = covered_by if status == "covered" else None
    x["note"] = note.strip()[:80] if status in ("provided", "covered") else ""  # what they brought
    _log("record", by, date=date, member=x.get("member"), status=status, covered_by=x["covered_by"], note=x["note"])


def set_order(s: dict, order: list[str], by: str) -> None:
    s["order"] = list(dict.fromkeys(order))
    s["pending"] = [p for p in s["pending"] if p not in s["order"]]
    _log("order", by, order=s["order"])


def set_constraints(s: dict, mid: str, not_weeks: list[int], away: list[list[str]], note: str, by: str,
                    skip: int = 0) -> None:
    """skip: how many of their coming turns Fill passes over (e.g. they covered one early)."""
    c = {"not_weeks": sorted({w for w in not_weeks if 1 <= w <= 5}),
         "away": [[a, b] for a, b in away if a and b and a <= b], "note": note.strip()[:120],
         "skip": max(0, min(int(skip or 0), 5))}
    if any(c.values()):
        s["constraints"][mid] = c
    else:
        s["constraints"].pop(mid, None)
    _log("constraints", by, member=mid, **c)


# ---------------- swap requests between members ----------------

def request_swap(club: Club, s: dict, requester: str, mine: str, theirs: str, url: str = "") -> dict:
    xa, xb = s["nights"].get(mine) or {}, s["nights"].get(theirs) or {}
    if xa.get("member") != requester:
        raise ValueError("You can only offer one of your own chow nights.")
    other = xb.get("member")
    if not other or other == requester:
        raise ValueError("Pick someone else's night.")
    if min(mine, theirs) < dt.date.today().isoformat():
        raise ValueError("Only upcoming nights can be swapped.")
    if any(r["status"] == "pending" and {r["mine"], r["theirs"]} & {mine, theirs} for r in s["swaps"]):
        raise ValueError("One of those nights already has a swap waiting for an answer.")
    r = {"id": secrets.token_hex(5), "at": int(time.time()), "requester": requester, "with": other,
         "mine": mine, "theirs": theirs, "status": "pending"}
    s["swaps"].append(r)
    e = _log("swap_request", requester, request=r["id"], dates=[mine, theirs], members=[requester, other])
    _tell(club, [other], f"Chow swap request from {club.name(requester)}",
          f"{club.name(requester)} asks to swap chow nights: you would bring chow on {_day(mine)} "
          f"instead of {_day(theirs)}, and they would take {_day(theirs)}.\n\nApprove or decline on the Chow page.",
          url, e, secretary=False)
    return r


def decide_swap(club: Club, s: dict, rid: str, by: str, approve: bool, url: str = "") -> dict:
    r = next((x for x in s["swaps"] if x["id"] == rid), None)
    if not r or r["status"] != "pending":
        raise ValueError("That request has already been answered.")
    if by == r["requester"] and not approve:
        r["status"] = "cancelled"
    elif by != r["with"]:
        raise ValueError("Only the member asked can answer this request.")
    elif not approve:
        r["status"] = "declined"
    else:
        xa, xb = s["nights"].get(r["mine"]) or {}, s["nights"].get(r["theirs"]) or {}
        if xa.get("member") != r["requester"] or xb.get("member") != r["with"]:
            r["status"] = "stale"
            raise ValueError("Those nights have changed since the request; ask again.")
        r["status"] = "approved"
        swap(club, s, r["mine"], r["theirs"], by, url, request=rid)
    r["decided_at"] = int(time.time())
    if r["status"] in ("declined", "cancelled"):
        e = _log("swap_" + r["status"], by, request=rid)
        if r["status"] == "declined":
            _tell(club, [r["requester"]], "Chow swap declined",
                  f"{club.name(r['with'])} declined swapping {_day(r['mine'])} for {_day(r['theirs'])}.",
                  url, e, secretary=False)
    return r


# ---------------- one-time import of the Secretary's spreadsheet ----------------

def match_name(club: Club, text: str) -> str | None:
    """'Doe, Jane', 'Jane Doe', a misspelled 'Do' or 'Jayne Dough' -> member id (spelling drift allowed)."""
    import difflib
    t = " ".join(str(text).replace(",", " , ").split())
    if not t:
        return None
    if "," in t:
        last, first = [x.strip() for x in t.split(",", 1)]
    else:
        parts = t.split()
        first, last = (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else ("", parts[0])
    people = list(club.members.values())
    lasts = {m.last.lower() for m in people}
    hit = difflib.get_close_matches(last.lower(), lasts, n=1, cutoff=0.75)
    cands = [m for m in people if hit and m.last.lower() == hit[0]]
    if len(cands) > 1 and first:
        cands = [m for m in cands if m.first.lower().startswith(first.lower()[:3])]
    return cands[0].id if len(cands) == 1 else None


def import_xlsx(club: Club, path: Path, order: list[str], by: str, year: int) -> tuple[dict, list[str]]:
    """Dated rows (name in column A, date in B or C) become nights; blank-name dates become no-chow nights.

    `order` is the rotation as names. Returns (state, problems) without saving, so it can be checked first.
    """
    import openpyxl
    s = {"nights": {}, "order": [], "pending": [], "constraints": {}, "swaps": []}
    problems = []
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    for row in ws.iter_rows(min_row=2, max_col=3):
        name, dates = row[0].value, [c.value for c in row[1:3]]
        date = next((d for d in dates if isinstance(d, dt.datetime)), None)
        if date is None and any(isinstance(d, str) and d.strip() for d in dates):
            date = next((_parse_day(d, year) for d in dates if isinstance(d, str) and _parse_day(d, year)), None)
        if date is None:
            continue
        day = date.date() if isinstance(date, dt.datetime) else date
        wd = (meetings.first(club) or (None,))[0]
        if wd is not None and day.weekday() != wd:  # a typo'd date: use the nearest meeting night
            fixed = day + dt.timedelta(days=(wd - day.weekday() + 3) % 7 - 3)
            problems.append(f"Row {row[0].row}: {show_date(day, 'day')} isn't a meeting night; used {show_date(fixed, 'day')}")
            day = fixed
        d = day.isoformat()
        if not name or not str(name).strip():
            s["nights"][d] = {"member": None, "status": "none", "note": holiday(club, day) or ""}
            continue
        mid = match_name(club, name)
        if not mid:
            problems.append(f"Row {row[0].row}: no member matches {name!r}")
            continue
        s["nights"][d] = {"member": mid, "status": "scheduled"}
    for n in order:
        mid = match_name(club, n)
        if mid:
            s["order"].append(mid)
        else:
            problems.append(f"Rotation: no member matches {n!r}")
    s["order"] = list(dict.fromkeys(s["order"]))
    # Active members missing from the spreadsheet join the way new members do: at the end of the current round.
    active = sorted((m for m in club.members.values() if m.status.lower() not in ("inactive", "silent key")),
                    key=lambda m: (m.last, m.first))
    missing = [m.id for m in active if m.id not in s["order"]]
    if missing:
        problems.append("Not on the spreadsheet, added at the end of the current round: "
                        + ", ".join(club.name(m) for m in missing))
    for m in missing:
        add_to_rotation(club, s, m, by)
    return s, problems


def holiday(club: Club, d: dt.date) -> str | None:
    """A holiday of the club's region on that night (why a night has no chow), if any."""
    return next((name for day, name in regions.holidays(club.calendar.get("holidays"), d, d, club.calendar.get("extra_holidays"))), None)


def _parse_day(text: str, year: int) -> dt.date | None:
    for fmt in ("%d-%b", "%d %b", "%b %d"):
        try:
            return dt.datetime.strptime(f"{text.strip()} {year}", f"{fmt} %Y").date()
        except ValueError:
            pass
    return None


# ---------------- minutes and email ----------------

def tonight_line(club: Club, date: str, x: dict | None) -> str | None:
    """The minutes' line on whether tonight's chow was brought (and what), once it's been recorded."""
    if not x or not x.get("member"):
        return None
    what = f" ({x['note']})" if x.get("note") else ""
    if x.get("status") == "provided":
        return f"Chow tonight provided by {club.name(x['member'])}{what}."
    if x.get("status") == "covered" and x.get("covered_by"):
        return f"Chow tonight provided by {club.name(x['covered_by'])} for {club.name(x['member'])}{what}."
    if x.get("status") == "missed":
        return f"Chow tonight: {club.name(x['member'])} did not provide chow."
    return None


def meeting_notes(s_log: list[dict], club: Club, date: str) -> list[str]:
    """Schedule changes made on a meeting's date (swaps, reassignments, no-chow nights), oldest first."""
    out = []
    for e in reversed(s_log):
        if dt.date.fromtimestamp(e["at"]).isoformat() != date:
            continue
        if e["action"] == "swap":
            a, b = e["dates"]
            ma, mb = e["members"]
            out.append(f"Chow swap: {club.name(ma)} now has {_day(b)} and {club.name(mb)} has {_day(a)}.")
        elif e["action"] == "assign":
            out.append(f"Chow for {_day(e['date'])} changed to {club.name(e['new']) if e['new'] else '(open)'}.")
        elif e["action"] == "no_chow":
            out.append(f"No chow on {_day(e['date'])}{f' ({e['note']})' if e.get('note') else ''}.")
    return out


def minutes_section(club: Club, s: dict, s_log: list[dict], date: str, n: int = 4) -> list[str]:
    """The minutes' Upcoming Chow section: tonight's chow, changes made tonight, then the next few nights."""
    tonight = tonight_line(club, date, s["nights"].get(date))
    later = upcoming(s, dt.date.fromisoformat(date) + dt.timedelta(days=1), n=n)
    return ([tonight] if tonight else []) + meeting_notes(s_log, club, date) + [describe(club, d, x) for d, x in later]


# ---------------- the printable chow list (PDF), emailed when a leader releases it ----------------

def _list(s: dict, today: dt.date | None = None) -> dict[str, list]:
    return {d: [x.get("member"), x.get("status"), x.get("note") or ""] for d, x in upcoming(s, today, n=10_000)}


def list_changed(s: dict, today: dt.date | None = None) -> bool:
    """Do the nights still to come differ from the list last emailed (ignoring nights since passed)?"""
    sent = s.get("emailed")
    if not sent:
        return True
    today_s = (today or dt.date.today()).isoformat()
    return _list(s, today) != {d: v for d, v in sent["nights"].items() if d >= today_s}


def email_list(club: Club, s: dict, pdf: tuple[str, bytes], to: list[str], by: str, url: str, link_to: list[str] = ()) -> int:
    """Send the chow list (the PDF to `to`, a link to `link_to`, as each chose on their Email tab) and remember what was
    sent, so the Chow page can tell when it has changed."""
    callsign = club.label
    rest = (f"Can't make your night? Ask someone to swap on the chow page: {url}/chow\n\nTo change or stop getting the "
            f"chow list: {url}/profile/email\n\n{club.sign_off}\n{branding.name(club)}")
    sent = auth.send_email(to, f"{callsign} chow list", f"The chow list as of {show_date(dt.date.today(), 'document')} is attached: "
                           f"who brings chow on each meeting night still to come.\n\n{rest}",
                           attachments=[(pdf[0], pdf[1], "application/pdf")], only_to=club.email_only_to()) if to else 0
    if link_to:
        sent += auth.send_email(list(link_to), f"{callsign} chow list", f"The chow list has been updated ({show_date(dt.date.today(), 'document')}): "
                                f"who brings chow on each meeting night still to come.\n\nSee it: {url}/chow\n"
                                f"Or as a PDF to print: {url}/chow/list.pdf\n\n{rest}", only_to=club.email_only_to())
    s["emailed"] = {"at": int(time.time()), "by": by, "nights": _list(s)}
    _log("email_list", by, sent=sent)
    return sent


def _day(date: str) -> str:
    return show_date(date, "weekday")


def _tell(club: Club, members: list[str | None], subject: str, text: str, url: str, e: dict,
          secretary: bool = True) -> None:
    ids = [m for m in dict.fromkeys(members) if m]
    if secretary:
        ids += [x for x in club.secretaries if x not in ids]
    to = [club.members[m].email for m in ids if m in club.members and club.members[m].email]
    if not to:
        return
    try:
        auth.send_email(to, subject, f"{text}\n\nThe chow schedule: {url}/chow\n\n{club.sign_off}\n{branding.name(club)}",
                        only_to=club.email_only_to())
    except Exception:
        log.exception("couldn't send %r (chow change %s)", subject, e["id"])


# ---------------- when the calendar cancels or moves a meeting (meetings.py) ----------------

def _on_cancelled(club: Club, date: dt.date, reason: str, by: str, url: str, chow: bool, was: dt.datetime | None = None, **_) -> None:
    """The night has no chow; whoever had it is told and is first in line for the next night (Fill, then, gives it)."""
    d = date.isoformat()
    with lock:
        s = load()
        w = was.date().isoformat() if was else d
        if (s["nights"].get(d) or {}).get("status") != "scheduled" and (s["nights"].get(w) or {}).get("status") == "scheduled":
            s["nights"][d] = s["nights"].pop(w)  # the night went with the move (_carry): bring it back, then cancel as usual
        x = s["nights"].get(d) or {}
        if not (club.has("chow") and chow and x.get("status") == "scheduled"):
            return
        old = x.get("member")
        set_none(s, d, "No meeting" + (f" ({reason})" if reason else ""), by)
        nxt = next_up(club, s)
        if old in s["order"] and old != nxt:  # back in line just before whoever is next, so nobody else's turn comes twice
            order = [m for m in s["order"] if m != old]
            order.insert(order.index(nxt) if nxt in order else len(order), old)
            set_order(s, order, by)
            s["next"] = old
        save(s)
    if old:
        e = {"id": d}
        _tell(club, [old], f"No meeting on {_day(d)}: your chow night is off",
              f"There's no club meeting on {_day(d)}, so no chow that night. You're first in line for the next one.", url, e,
              secretary=False)


def _carry(club: Club, src: dt.date, dst: dt.date, by: str, url: str, notes: list, what: str) -> None:
    """Move the scheduled chow night of date src to dst with its member, who is told. Not onto a night that has someone
    already: both stay as they were and `notes` says to fix it on the Chow page."""
    a, b = src.isoformat(), dst.isoformat()
    with lock:
        s = load()
        x = s["nights"].get(a) or {}
        if not (club.has("chow") and x.get("status") == "scheduled" and a != b):
            return
        if (s["nights"].get(b) or {}).get("member"):
            notes.append("chow-busy")  # web.CALENDAR_NOTES has the words
            return
        del s["nights"][a]
        s["nights"][b] = x
        e = _log("assign", by, date=b, old=None, new=x.get("member"))
        save(s)
    _tell(club, [x.get("member")], f"Meeting {what}: your chow night is now {_day(b)}",
          f"The club meeting on {_day(a)} {what}, and so has your chow night: it's now {_day(b)}.", url, e, secretary=False)


def _on_moved(club: Club, date: dt.date, to: dt.datetime, by: str, url: str, chow: bool, notes: list, **_) -> None:
    if chow:
        _carry(club, date, to.date(), by, url, notes, "has moved")


def _on_restored(club: Club, date: dt.date, was: dt.datetime | None, by: str, url: str, chow: bool, notes: list, **_) -> None:
    if chow and was:
        _carry(club, was.date(), date, by, url, notes, "has moved back")


meetings.on("meeting_cancelled", _on_cancelled)
meetings.on("meeting_moved", _on_moved)
meetings.on("meeting_restored", _on_restored)
