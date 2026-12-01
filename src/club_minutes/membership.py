"""Adding a new member: a row on the roster sheet, a "Joined" row on its Membership Log tab, and the app
updated at once (the nightly sync then reads the same values back). Guests who've come often enough to be
invited are offered as a starting point.

Only cell values are written, into the first empty row of each tab; rows are never inserted.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import secrets
import string

from . import atomic, auth, branding, chow, prefs, profile
from .club import (
    CALLSIGN,
    DEFAULT_CLASSES,
    ROSTER_CACHE,
    Club,
    one_line,
    roster_locked,
    show_date,
    valid_email,
)
from .roster import SHAREABLE, Sheet, SheetError

log = logging.getLogger("club_minutes.membership")
LOG_TAB = "Membership Log"


def ready_guests(guests: list[dict], invite_after: int) -> list[dict]:
    """Guests who aren't members yet and have visited at least invite_after times, most visits first."""
    return [g for g in guests if not g.get("member") and len(g["visits"]) >= invite_after]


def split_name(name: str) -> tuple[str, str]:
    first, _, last = name.strip().rpartition(" ")
    return (first, last) if first else (last, "")


def clean(form: dict, ham: bool = True, classes: list[str] | None = None) -> dict:
    """The form checked. Callsign and license class are optional; not asked for at all (dropped) when the club isn't an
    amateur radio club."""
    f = {k: (form.get(k) or "").strip() for k in ("first", "last", "callsign", "email", "phone", "address",
                                                    "license_class", "joined")}
    f["callsign"] = f["callsign"].upper()
    if not ham:
        f["callsign"] = f["license_class"] = ""
    f["address"] = "\n".join(line.strip() for line in f["address"].splitlines() if line.strip())
    if not f["first"] or not f["last"]:
        raise ValueError("First and last name are both needed.")
    if f["callsign"] and not re.fullmatch(r"[A-Z0-9]{3,7}", f["callsign"]):
        raise ValueError(f"{f['callsign']} doesn't look like a callsign.")
    if f["email"] and not valid_email(f["email"]):
        raise ValueError(f"{f['email']} doesn't look like an email address.")
    classes = classes or DEFAULT_CLASSES
    if f["license_class"] and f["license_class"] not in classes:
        raise ValueError(f"Unknown license class: use one of {', '.join(classes)}.")
    try:
        f["joined"] = dt.date.fromisoformat(f["joined"]).isoformat() if f["joined"] else dt.date.today().isoformat()
    except ValueError:
        raise ValueError("The joined date isn't a date.")
    return f


def new_id(club: Club) -> str:
    """A random member id, "m" and six letters or digits: no one's current or former id, and never one that reads as a callsign."""
    while True:
        mid = "m" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
        if club.resolve(mid) is None and not CALLSIGN.match(mid):
            return mid


@roster_locked
def add_member(club: Club, form: dict, by: str, sheet: Sheet | None = None, url: str = "", admin_ok: bool = False,
               share: list[str] | tuple = ()) -> str:
    """Add a member to the roster sheet and the app. Returns their id. Raises ValueError or SheetError. A callsign on the
    admins lists (which would make them an admin) only with admin_ok: an admin in admin mode, or the server's own commands.
    share: the details they chose on their application for members to see (never from `form`, what the keeper sent)."""
    f = clean(form, club.ham, club.license_classes)
    share = [k for k in SHAREABLE if k in share and f.get(k)]
    name = f"{f['first']} {f['last']}"
    for m in club.members.values():
        if f["callsign"] and m.callsign == f["callsign"]:
            raise ValueError(f"{f['callsign']} is already on the roster ({m.name}).")
        if not f["callsign"] and m.name.lower() == name.lower():
            raise ValueError(f"{name} is already on the roster.")
    if f["callsign"] and (other := club.resolve(f["callsign"])):  # someone's earlier call, or an id: it would point at them
        raise ValueError(f"{f['callsign']} was {club.name(other)}'s callsign, so it can't be given to someone new here.")
    mid = new_id(club)
    if not admin_ok and any(x and club.admin_listed(x) for x in (f["callsign"], mid)):
        raise ValueError("That callsign is on the admins list: only an admin, in admin mode, can give it to a member (or remove it from the list first).")
    sheet = sheet or Sheet()
    sheet.add_row({"id": mid, "callsign": f["callsign"], "full_name": name, "email": f["email"], "phone": f["phone"],
                   "address": f["address"], "class": f["license_class"], "status": "Active", "share": ", ".join(share)},
                  optional=("phone", "address", "class", "share"))
    try:
        sheet.add_row({"callsign": f["callsign"], "full_name": name, "date": f["joined"], "event": "Joined",
                       "note": "The roster's first member, added on the server" if by == "first-member"
                       else f"Added in the app by {club.name(by)}"}, tab=LOG_TAB, optional=("note", "callsign"))
    except SheetError as e:  # the roster row is the part that matters
        log.warning("new member %s: Membership Log not written: %s", name, e)

    rows = json.loads(ROSTER_CACHE.read_text()) if ROSTER_CACHE.exists() else []
    rows.append({"id": mid, "first": f["first"], "last": f["last"], "callsign": f["callsign"] or None,
                 "email": f["email"] or None, "role": None, "officer": False, "board": False,
                 "license_class": f["license_class"] or None, "aliases": [], "minutes_editor": False,
                 "status": "Active", "phone": f["phone"] or None, "address": f["address"] or None,
                 "birthday": None, "share": share, "member_since": f["joined"],
                 "events": [{"date": f["joined"], "event": "Joined", "note": None}]})
    ROSTER_CACHE.parent.mkdir(parents=True, exist_ok=True)
    atomic.write(ROSTER_CACHE, json.dumps(rows, indent=1), 0o600)
    club._load(rows)

    # New members join the chow rotation at the end of the current round (an officer can move or remove them).
    if club.has("chow") and mid not in (s := chow.load())["order"]:
        chow.add_to_rotation(club, s, mid, by)
        chow.save(s)

    # Who added them: in Recent changes (here), the Membership Log note (sheet) and the Secretary's email.
    profile.log_added(mid, by, {k: f[k] for k in ("callsign", "email", "phone", "address", "license_class", "joined") if f[k]})
    log.info("new member %s (%s) added by %s", one_line(name), one_line(mid), one_line(by))
    to = [club.members[x].email for x in club.secretaries if x != by and club.members[x].email and prefs.wants(x, "roster") == "now"]
    if to:
        try:
            auth.send_email(to, f"New member: {name}",
                            f"{club.name(by)} added {name}{f' ({f['callsign']})' if f['callsign'] else ''} to the roster, "
                            f"joined {show_date(f['joined'], 'document')}. The roster sheet and its Membership Log have a new row.\n\n"
                            f"{url}{club.member_url(mid)}\n\nYou get these because you keep the roster. To stop them: {url}/profile/email\n\n{club.sign_off}\n{branding.name(club)}", only_to=club.email_only_to())
        except Exception:
            log.exception("couldn't email the Secretary about new member %s", mid)
    return mid


EVENTS = ("Joined", "Rejoined", "Suspended", "Reinstated", "Left", "Silent Key", "Callsign Change", "Other")


@roster_locked
def add_event(club: Club, mid: str, event: str, date: str, note: str, by: str, sheet: Sheet | None = None) -> dict:
    """A Membership Log row (Joined, Left, Silent Key, ...): on the sheet, then in the app. "Member since" follows
    the latest Joined or Rejoined. Status isn't changed here; the editor's Status box does that."""
    if event not in EVENTS:
        raise ValueError("Pick what happened.")
    note = " ".join(note.split())[:200]
    if event == "Other" and not note:
        raise ValueError("Say what happened in the note.")
    try:
        date = dt.date.fromisoformat(date).isoformat()
    except ValueError:
        raise ValueError("Give the date it happened.")
    m = club.members[mid]
    (sheet or Sheet()).add_row({"callsign": m.callsign or "", "full_name": m.name, "date": date,
                                "event": note if event == "Other" else event, "note": "" if event == "Other" else note},
                               tab=LOG_TAB, optional=("callsign", "note"))
    e = {"date": date, "event": note if event == "Other" else event, "note": (None if event == "Other" else note) or None}
    m.events.append(e)
    joins = [x["date"] for x in m.events if x["event"] in ("Joined", "Rejoined") and x.get("date")]
    m.member_since = max(joins) if joins else m.member_since
    rows = json.loads(ROSTER_CACHE.read_text()) if ROSTER_CACHE.exists() else []
    for r in rows:
        if r["id"] == mid:
            r.update(events=m.events, member_since=m.member_since)
    if rows:
        atomic.write(ROSTER_CACHE, json.dumps(rows, indent=1), 0o600)
    profile._append({"id": profile.secrets.token_hex(6), "at": int(profile.time.time()), "member": mid, "by": by,
                     "logged": True, "old": {}, "new": {"membership_log": f"{e['event']}, {date}" + (f" ({e['note']})" if e["note"] else "")}})
    log.info("membership log: %s %s %s, by %s", one_line(mid), one_line(e["event"]), date, one_line(by))
    return e
