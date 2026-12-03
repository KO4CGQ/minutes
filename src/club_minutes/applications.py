"""Membership applications: a guest who has visited enough is emailed a private link, fills in the form (the core
details, the club's own questions, the club's statement, a typed signature and a sponsor), and the sponsor confirms.

Kept in applications.json in the data folder ({"items": [...]}, mode 0600), read and changed under applications.lock
(`edit`), by the web app and the daily job alike. One item per application:
  id, guest (the name on the Guests page), email, state, updated (when it last changed),
  token_hash, sent, expires, used     the link: only a hash is kept; it works until `expires` and once
  code {for, hash, until, tries}, codes  a changed email's code, until it's sent in (`_confirm`): hashes only; codes: how many this link has sent
  name, invited                       once sent in: the name they wrote, and the address the link went to (`email` is then theirs)
  form {name, callsign, first_licensed, license_class, expires, street, city, state, zip, phone, email, occupation, share}
                                      share: which of email, phone, address members may see once they're one (only when the club asks)
  answers [{label, type, value, half}]  the club's questions as they were asked, so a later edit of them changes nothing
  statement, accepted, signed {name, at, font}  the club's statement shown above the signature, the sentence beside the box they ticked (none on paper), and the typed signature (name and time; no address is kept)
  sponsor {typed, id, asked, answer, at}  what the applicant typed; the member id (None until it matched exactly one
                                      Active member, or someone on the Guests page picked one); answer None, "yes" or "no";
                                      likely: the one member it may be (`likely_sponsors`), asked to claim it; not_me: who said it isn't them;
                                      declined: who said no; name: the sponsor's when they signed (the PDF's signature)
  club {voted, initiated, fee_paid, bond_paid, ballot}   "For the club" on the PDF, empty until the vote and the fees
                                      (the fees are read from the Treasurer's records when the PDF is made); ballot: the
                                      vote recorded in a meeting's console {meeting, yes, no, passed} or {meeting, accepted,
                                      passed}, settled when those minutes are submitted (`settle`)
  doc {club, contact, logo, second, ham, certificate, requirements, order, size, confirms, headings, club_lines, amounts, dates, credit}   what the PDF shows of the club, as
                                      it stood when the application was signed (`_doc`), so later changes to Site or the
                                      Treasurer's amounts leave it as it was; sponsor.name and paper_by_name likewise
  ink [{slot, text, font, who, by, at, done}], slots   what's added to the kept PDF after signing, once for each place on it (done:
                                      it's on the PDF), and where the places are (papers.py)
  left                                when their member was first seen gone (off the roster, Inactive or a Silent Key)
  ended, member                       when it was turned down or withdrawn; the member id it led to
  paper, paper_by                     True for one handed in on paper and recorded on the Guests page (`record_paper`), and
                                      the member who recorded it: no link, no email, the form holding only the name
state: sent (link out), submitted (waiting for the sponsor), declined (the sponsor said no: another may be asked, or the applicant sent a
new link to pick another), candidate (sponsored: for the club to vote on), turned_down, withdrawn, member.
Part of this is personal: `purge` (the daily job) deletes what the settings say, and nothing here is logged.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from zoneinfo import ZoneInfo

from . import auth, branding, meetings, richtext, signatures, theme
from .club import (
    DATA,
    DATES,
    DETAIL_LABELS,
    INVITE_WORDS,
    NO_LICENSE,
    PDF_HEADINGS,
    STATEMENT_WORDS,
    VOTE_PASSES,
    WELCOME_WORDS,
    Club,
    answer_choices,
    must_answer,
    show_date,
    shown,
    valid_email,
)
from .membership import split_name

log = logging.getLogger("club_minutes.applications")
SHOWN = {"sent": "Application sent", "submitted": "Waiting for the sponsor", "declined": "Sponsor declined",
         "candidate": "Candidate", "turned_down": "Turned down", "withdrawn": "Withdrawn", "member": "Became a member"}
MONTH = 30.4375 * 86400
LEAVER_DAYS = 90  # a leaver's application goes with their other details (prefs.PURGE_DAYS)
CODE_SECONDS, CODE_TRIES, CODES = 900, 5, 5  # a changed email's code: how long it works, wrong tries, and codes sent per link
OWN_COPY_SECONDS = 3600  # the applicant may download their own PDF from the thank-you page this long after sending it
SECTION = "Membership Applications"  # the minutes' section for candidates, made by the console


def _path():
    return DATA / "applications.json"


def load() -> dict:
    try:
        return json.loads(_path().read_text()) if _path().exists() else {"items": []}
    except ValueError:
        log.exception("%s is damaged", _path())
        raise


@contextlib.contextmanager
def edit():
    """The file read under its lock, and written back (atomically, mode 0600) when the block ends without an error."""
    DATA.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(DATA / "applications.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        s = load()
        yield s["items"]
        tmp = _path().with_name("applications.tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # never readable by others, even briefly
            f.write(json.dumps(s, indent=1))
        tmp.replace(_path())


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _same(a: str, b: str) -> bool:
    # cut to 100 as send/record_paper store the guest's name, or a longer name never matches its own application
    return " ".join(a.lower().split())[:100] == " ".join(b.lower().split())[:100]


def find(token: str) -> dict | None:
    h = _hash(token or "")
    return next((a for a in load()["items"] if a.get("token_hash") == h), None)


def usable(a: dict | None, now: float | None = None) -> bool:
    """A link that works: not used, not expired, and the applicant not past the form."""
    return bool(a) and a["state"] == "sent" and not a.get("used") and a["expires"] > (now or time.time())


def for_guest(items: list[dict], name: str) -> dict | None:
    """The guest's latest application."""
    mine = [a for a in items if _same(a["guest"], name)]
    return max(reversed(mine), key=lambda a: a["sent"], default=None)  # a tie (the same second): the one added last


def step(a: dict | None, now: float | None = None) -> str:
    """Where a guest's application stands when no new link should be offered (a link out and still working, sent in, a
    candidate or a member), in the Guests page's words; "" otherwise (none, expired, declined, ended)."""
    if not a or a["state"] == "sent" and a["expires"] <= (now or time.time()) or a["state"] not in ("sent", "submitted", "candidate", "member"):
        return ""
    return state_label(a)


def state_label(a: dict) -> str:
    """An application's state in the Guests page's words, ended ones included."""
    return "Application received, no sponsor yet" if a["state"] == "submitted" and not a["sponsor"]["id"] else SHOWN[a["state"]]


def turned_down_recently(club: Club, name: str, email: str, now: float | None = None) -> bool:
    """Someone turned down less than `reapply_months` ago, by a name or an email they were invited with or wrote."""
    window = club.membership["reapply_months"] * MONTH
    return any(a["state"] == "turned_down" and a["ended"] + window > (now or time.time())
               and (_same(a["guest"], name) or _same(a.get("name", ""), name) or (email and email.lower() in (a["email"].lower(), a.get("invited", "").lower())))
               for a in load()["items"])  # a paper one has no email


def invited(a: dict) -> str:
    """The name and email the club invited, when the application has another name or email; else ""."""
    if not a.get("form") or "invited" not in a:
        return ""
    same = _same(a["guest"], a["form"]["name"]) and a["invited"].lower() == a["form"]["email"].lower()
    return "" if same else f"{a['guest']}, {a['invited']}"


def club_name(club: Club) -> str:
    return " ".join(str(club.info.get("name") or club.label).split())


def next_meeting(club: Club, now: float) -> str:
    """"Thursday, December 3 at 7:30 PM": the next club meeting not yet started, in the club's time zone; empty if none."""
    here = dt.datetime.fromtimestamp(now, ZoneInfo(club.timezone)).replace(tzinfo=None)
    for d in meetings.nights(club, here.date(), here.date() + dt.timedelta(days=60)):
        at = dt.datetime.combine(d, dt.time.fromisoformat(meetings.time_on(club, d)))
        if at > here:
            return f"{show_date(d, 'weekday')} at {at:%-I:%M %p}"
    return ""


def fill(text: str, words: dict, allowed: dict) -> str:
    """text with each {word} it may use filled in, in one pass (a name with {link} in it stays as typed); a word with
    no value (an amount since removed) is left empty."""
    return re.sub(r"\{(" + "|".join(allowed) + r")\}", lambda m: words.get(m[1], ""), text)


def club_words(club: Club) -> dict:
    """CLUB_WORDS' values: the club's name, callsign, address, phone and website as on Site → Club."""
    return {"club": club_name(club), "short": club.label,
            **{k: " ".join(str(club.info.get(k) or "").split()) for k in ("address", "phone", "website")}}


def statement(club: Club, text: str, now: float | None = None, guest: str | None = None) -> str:
    """The statement (or what the sponsor confirms) with its words filled in, the amounts as on that day: shown on the
    form, the statement kept with the application. guest: the form's welcome text, which may also name its guest."""
    from . import treasurer
    words = club_words(club) | treasurer.fee_words(dt.date.fromtimestamp(now or time.time()).isoformat())
    if guest is None:
        return fill(text, words, STATEMENT_WORDS)
    return fill(text, words | {"guest": guest, "first_name": split_name(guest)[0]}, WELCOME_WORDS)


def _doc(club: Club, now: float, keep: bool = True, m: dict | None = None) -> dict:
    """The club's side of the application's PDF as it is now, kept with the application (the docstring's `doc`).
    keep=False: for a PDF never stored (the preview), today's pictures rather than kept copies; m: its settings as typed."""
    from . import treasurer
    m = m or club.membership
    w = treasurer.fee_words(dt.date.fromtimestamp(now).isoformat())
    return {"club": club_name(club), "contact": [v for k in ("address", "phone", "website") if (v := club.info.get(k))],
            "logo": branding.keep_logo() if keep else None, "second": branding.keep_logo("second") if keep else None,
            "ham": club.ham, "certificate": club.certificate["name"] if club.certificate else "",
            "requirements": statement(club, m["requirements"], now) if m["requirements_pdf"] else "", "order": m["pdf_order"], "size": m["pdf_size"],
            "confirms": statement(club, m["sponsor_confirms"], now), "headings": {k: m["pdf_headings"][k] or v for k, v in PDF_HEADINGS.items()},
            "club_lines": list(m["club_lines"]), "amounts": {"initiation": w.get("initiation_fee"), "certificate": w.get("certificate_fee")},
            "dates": DATES["list"], "credit": not club.info.get("supports_app"), "sheet": sheet_colour()}


def sheet_colour() -> str:
    """The club's section-heading colour (the minutes' too), for the application PDF's headings."""
    return theme.palette(**branding.colours())[0]["--sheet-h"]


def send(club: Club, guest: str, email: str, url: str, now: float | None = None, visits: int = 0) -> None:
    """Email the guest their application link, replacing an unused or declined one. ValueError says why not."""
    now = now or time.time()
    email = " ".join(email.split())
    if not valid_email(email):
        raise ValueError("That doesn't look like an email address.")
    if turned_down_recently(club, guest, email, now):
        raise ValueError(f"They applied before, and the club turned them down less than {club.membership['reapply_months']} months ago.")
    token = secrets.token_urlsafe(32)
    with edit() as items:
        a = for_guest(items, guest)
        if a and a["state"] in ("submitted", "candidate", "member"):
            raise ValueError(f"They have applied already ({SHOWN[a['state']].lower()}).")
        if not a or a["state"] in ("turned_down", "withdrawn"):
            a = {"id": "a" + secrets.token_hex(5), "guest": " ".join(guest.split())[:100], "club": dict.fromkeys(
                ("voted", "initiated", "fee_paid", "bond_paid"), "")}
            items.append(a)
        for k in ("paper", "code", "codes", "name", "invited"):  # a new link (after a paper one the sponsor declined: online from here)
            a.pop(k, None)
        a.update(email=email, state="sent", token_hash=_hash(token), sent=int(now), used=None, updated=int(now),
                 expires=int(now + club.membership["link_days"] * 86400))
    days = club.membership["link_days"]
    words = club_words(club) | {"guest": guest, "first_name": split_name(guest)[0], "link": f"{url}/apply/{token}",
             "days": f"{days} day{'s' * (days != 1)}", "until": show_date(dt.datetime.fromtimestamp(now + days * 86400).date(), "document"),
             "next_meeting": next_meeting(club, now), "visits": str(visits), "bylaws": f"{url}/apply/{token}/bylaws"}
    from . import treasurer
    body = fill(club.membership["invite"], words | treasurer.fee_words(dt.date.fromtimestamp(now).isoformat()), INVITE_WORDS)
    auth.send_email(email, f"Your application to {club_name(club)}", only_to=club.email_only_to(), to_self=True,
                    body=f"{body}\n\n{club.sign_off}\n{branding.name(club)}")


def sponsor_match(club: Club, typed: str) -> str | None:
    """The Active member's id when what was typed (full name, case and spaces ignored, or callsign) fits exactly one."""
    hits = [m.id for m in club.members.values() if m.status.lower() == "active"
            and (_same(m.name, typed) or (club.ham and m.callsign and _same(m.callsign, typed)))]
    return hits[0] if len(hits) == 1 else None


def to_answer(items: list[dict], mid: str) -> list[dict]:
    """Applications waiting for this member's answer as sponsor: named and asked, or the one member it may be."""
    return [a for a in items if a["state"] == "submitted" and not a.get("paper") and mid and mid == (a["sponsor"]["id"] or a["sponsor"].get("likely"))]


def likely_sponsors(club: Club, typed: str, skip: str = "") -> list[str]:
    """Active members (ids, best first) who may be the sponsor typed when it matched no one: every typed word fits one of their
    name words or callsign (the same word 2, one starts the other, as an initial does, 1, the same first letter 0.5, a
    callsign one letter off 1.5) and at least one fits better than a first letter. "James F" finds Jim Flattery."""
    said = re.findall(r"\w+", typed.casefold())
    out = []
    for m in club.members.values():
        if m.status.lower() != "active" or m.id == skip:
            continue
        words, call = re.findall(r"\w+", m.name.casefold()), (m.callsign or "").casefold() if club.ham else ""
        fits = [max([2 if w in words else 1 if any(x.startswith(w) or w.startswith(x) for x in words) else 0.5 if any(x[0] == w[0] for x in words) else 0,
                     2 if w == call else 1.5 if call and len(w) == len(call) and sum(a != b for a, b in zip(w, call)) == 1 else 0]) for w in said]
        if fits and min(fits) > 0 and max(fits) >= 1:
            out.append((-sum(fits), m.name.casefold(), m.id))
    return [i for *_, i in sorted(out)]


def qhash(club: Club) -> str:
    """A short hash of the club's questions and field settings, carried in the form to notice a change between showing and sending it."""
    return hashlib.sha256(json.dumps([club.membership["questions"], club.membership["fields"], club.membership["directory"]], sort_keys=True).encode()).hexdigest()[:12]


def _year(v: str) -> str:
    if v and not (v.isascii() and v.isdecimal() and 1900 <= int(v) <= dt.date.today().year):
        raise ValueError("First licensed: a year, like 1998.")
    return v


def _clean(v: str, keep_newlines: bool = False) -> str:
    """Without control and format characters (bidi marks, zero-width and the like): they can hide or reorder what's shown."""
    return "".join(c for c in v if (keep_newlines and c == "\n") or unicodedata.category(c) not in ("Cc", "Cf"))


def _text(form, key: str, label: str, size: int, need: bool = True) -> str:
    v = _clean(" ".join(str(form.get(key) or "").split()))
    if need and not v:
        raise ValueError(f"{label} is needed.")
    if len(v) > size:
        raise ValueError(f"{label} is too long (at most {size} characters).")
    return v


def conditions(questions: list[dict], details: dict) -> dict[int, list[list[tuple]]]:
    """For the form: each dependent question's place -> the ways it shows, any one enough; each way a list of
    (a question's place or a built-in field, the answer's place) that must all be picked: a question under a hidden one
    stays hidden too, as its question's own ways come first."""
    place, out = {q["id"]: i for i, q in enumerate(questions)}, {}
    for i, q in enumerate(questions):
        ways = []
        for c in q.get("show_if") or []:
            if c["q"] in details:
                ways.append([(c["q"], details[c["q"]].index(c["is"]))])
            else:
                p = place[c["q"]]
                ways += [[*w, (p, answer_choices(questions[p]).index(c["is"]))] for w in out.get(p, [[]])]
        if ways:
            out[i] = ways
    return out


def _answers(form, f: dict, questions: list[dict]) -> list[dict]:
    """The answers to the questions asked: one whose show_if isn't met is skipped (not required, its answer dropped).
    f: the built-in details as checked, which a question may depend on."""
    out, asked = [], {k: f.get(k, "") for k in DETAIL_LABELS}
    for i, q in enumerate(questions):
        if not shown(q, asked):
            continue
        got, must = form.getlist(f"q{i}"), must_answer(q)
        if q["type"] in ("yesno", "one"):
            value = got[0] if got else ""
            if value not in (("Yes", "No") if q["type"] == "yesno" else q["options"]) and (must or value):
                raise ValueError(f"Please answer: {q['label']}")
        elif q["type"] == "several":
            if bad := [g for g in got if g not in q["options"]]:
                raise ValueError(f"{q['label']}: {bad[0]!r} isn't one of the choices.")
            value = [o for o in q["options"] if o in got]
        elif q["type"] == "grid":
            ticks = set(got)
            if bad := ticks - {f"{r}.{c}" for r in range(len(q["rows"])) for c in range(len(q["cols"]))}:
                raise ValueError(f"{q['label']}: that tick isn't in the grid.")
            value = {"cols": q["cols"], "rows": {row: [c for ci, c in enumerate(q["cols"]) if f"{ri}.{ci}" in ticks]
                                                  for ri, row in enumerate(q["rows"])}}
        else:
            value = _clean(str(got[0]).replace("\r\n", "\n"), True).strip() if got else ""
            if len(value) > (200 if q["type"] == "short" else 3000):
                raise ValueError(f"{q['label']} is too long.")
        if must and not (any(value["rows"].values()) if q["type"] == "grid" else value):
            raise ValueError(f"Please answer: {q['label']}")
        asked[q["id"]] = value
        out.append({"label": q["label"], "type": q["type"], "value": value, **({"half": True} if q.get("half") else {})})
    return out


def shareable(fields: dict) -> list[str]:
    """The details an applicant may let members see in the roster: the ones the form asks for (never the birthday)."""
    return ["email", *(["phone"] if fields["phone"] != "hidden" else []), *(["address"] if fields["street"] != "hidden" else [])]


def check(club: Club, form, m: dict | None = None) -> tuple[dict, list[dict], str]:
    """(the core details, the answers, the sponsor as typed) from the form, or a ValueError saying what's wrong.
    m: the settings to check against (Site → Membership's form preview: as typed on the tab); none: the club's, which
    the form must still match."""
    if m is None:
        m = club.membership
        if form.get("qh") != qhash(club):
            raise ValueError("The club changed its questions while you were filling this in. Please look over your answers below and send it again.")
    if re.search(r"://|www\.", str(form.get("name") or ""), re.IGNORECASE):  # the name goes in the minutes, which link web addresses
        raise ValueError("Your name can't include a web address.")
    modes = m["fields"]

    def field(key: str, label: str, size: int) -> str:  # hidden: never read from the form
        return "" if modes[key] == "hidden" else _text(form, key, label, size, modes[key] == "required")
    f = {"name": _text(form, "name", "Your name", 100), "email": _text(form, "email", "Email", 254),
         "street": field("street", "Street address", 100), "city": field("city", "City", 60),
         "state": field("state", "State", 40), "zip": field("zip", "ZIP code", 12),
         "phone": field("phone", "Phone", 30), "occupation": field("occupation", "Occupation", 100)}
    if not valid_email(f["email"]):
        raise ValueError("That doesn't look like an email address.")
    if f["phone"] and not re.fullmatch(r"[\d\s()+.\-x]{7,30}", f["phone"]):
        raise ValueError("Phone: digits, spaces and + ( ) - . only.")
    if club.ham:
        f["callsign"] = field("callsign", "Callsign", 7).upper()
        if f["callsign"] and not re.fullmatch(r"[A-Z0-9]{3,7}", f["callsign"]):
            raise ValueError(f"{f['callsign']} doesn't look like a callsign.")
        f["first_licensed"] = _year(field("first_licensed", "First licensed", 4))
        f["license_class"] = field("license_class", "License class", 30)
        if f["license_class"] not in ("", NO_LICENSE, *club.license_classes):
            raise ValueError("Pick a license class from the list.")
        if f["license_class"] == NO_LICENSE and modes["license_class"] == "required":
            raise ValueError("The club asks for a license: pick your license class.")
        f["expires"] = field("expires", "License expiry", 10)
        try:
            f["expires"] = dt.date.fromisoformat(f["expires"]).isoformat() if f["expires"] else ""
        except ValueError:
            raise ValueError("License expiry isn't a date.") from None
        if f["expires"] and modes["expires"] == "required" and f["expires"] < dt.date.today().isoformat():
            raise ValueError("Your license has expired: the club asks for a current one.")
    if m["directory"]:  # which of their details members may see, once a member; never one they left empty
        f["share"] = [k for k in shareable(modes) if k in form.getlist("share") and (f["street"] if k == "address" else f[k])]
    answers = _answers(form, f, m["questions"])
    if not form.get("accept"):
        raise ValueError("Tick that you accept the conditions.")
    if not _same(_text(form, "signature", "Your signature", 100), f["name"]):
        raise ValueError("Type your full name exactly as you wrote it above, to sign.")
    return f, answers, field("sponsor", "Your sponsor", 100)


def sample_form(club: Club, m: dict) -> list[tuple[str, str]]:
    """sample() as the application form's fields, to open Site → Membership's Preview the form filled in (signed too)."""
    s = sample(club, m)
    out = [(k, x) for k, v in s["form"].items() for x in (v if isinstance(v, list) else [v]) if x] + [("sponsor", "John Doe"), ("accept", "1"), ("signature", s["signed"]["name"]), ("sigfont", s["signed"]["font"])]
    answers, asked = iter(s["answers"]), {k: s["form"].get(k, "") for k in DETAIL_LABELS}
    for i, q in enumerate(m["questions"]):  # sample()'s answers are the shown questions', in order
        if not shown(q, asked):
            continue
        asked[q["id"]] = v = next(answers)["value"]
        if q["type"] == "grid":
            out += [(f"q{i}", f"{ri}.{q['cols'].index(c)}") for ri, r in enumerate(q["rows"]) for c in v["rows"].get(r, [])]
        else:
            out += [(f"q{i}", x) for x in (v if isinstance(v, list) else [v])]
    return out


def _font(form) -> str:
    """The signature font picked on the form; a random one if it isn't one of ours."""
    k = str(form.get("sigfont") or "")
    return k if k in signatures.FONTS else signatures.pick()


def ink(a: dict, slot: str, text: str, **more) -> None:
    """Something to add to the kept PDF (papers.py), once: a place already written on stays as it is."""
    if text and not any(i["slot"] == slot for i in a.get("ink") or []):
        a.setdefault("ink", []).append({"slot": slot, "text": text, **more})


def _day(a: dict, iso: str) -> str:
    """A date as the application's club wrote dates."""
    return dt.date.fromisoformat(iso).strftime(a["doc"]["dates"])


def _when(a: dict, at: float) -> str:
    return dt.datetime.fromtimestamp(at).strftime(a["doc"]["dates"] + ", %-I:%M %p")


def _printed(club: Club, mid: str) -> str:
    m = club.members[mid]
    return club.name(mid) + (f" {m.callsign}" if club.ham and m.callsign else "")


def ink_fees(club: Club) -> None:
    """The daily job: the Treasurer's dates for a new member's initiation fee and certificate, written on their application."""
    if any(isinstance(a, dict) and a.get("state") == "member" and a.get("doc") and any(fees(a)) for a in load()["items"]):
        with edit() as items:
            for a in items:
                if isinstance(a, dict) and a.get("state") == "member" and a.get("doc"):
                    for slot, day in zip(("fee", "bond"), fees(a), strict=True):
                        if day:
                            ink(a, slot, _day(a, day))


def signable(a: dict) -> list[tuple[int, str]]:
    """The club's own lines on the application an officer may sign: not written on yet, and not a Date line (filled in by
    signing the line before it). [(number, label)], once the club has voted. None on a paper application: they sign the paper."""
    if a.get("paper") or not a.get("doc") or not (a["state"] == "member" or a["state"] == "candidate" and a["club"].get("voted")):
        return []
    taken = {i["slot"] for i in a.get("ink") or []}
    return [(n, x) for n, x in enumerate(a["doc"]["club_lines"]) if f"line-{n}" not in taken and x.strip().lower() != "date"]


def sign_line(club: Club, aid: str, mid: str, n: int, now: float | None = None) -> dict:
    """An officer signs one of the club's lines in the app: their signature on it, and the date on the line after it if
    that's a Date line. ValueError says why not."""
    from . import prefs
    now = now or time.time()
    with edit() as items:
        a = next((x for x in items if x["id"] == aid), None)
        if not a or n not in dict(signable(a)):
            raise ValueError("That line can't be signed: it may be signed already.")
        if a.get("member") == mid:
            raise ValueError("Someone else signs your own application.")
        ink(a, f"line-{n}", club.name(mid), font=prefs.settings(mid)["signature"], who=_printed(club, mid), by=mid, at=int(now))  # by, at: who signed and when, in the record
        lines = a["doc"]["club_lines"]
        if n + 1 < len(lines) and lines[n + 1].strip().lower() == "date":
            ink(a, f"line-{n + 1}", _day(a, dt.date.fromtimestamp(now).isoformat()))
        return json.loads(json.dumps(a))


def from_preview(club: Club, form, m: dict) -> dict:
    """What's typed on Site → Membership's form preview, for its Preview the PDF: sample()'s record with the typed
    details, answers and signature, checked as a guest's form is (ValueError says what's missing). Never stored."""
    f, answers, typed = check(club, form, m)
    signed, a = _text(form, "signature", "Your signature", 100), sample(club, m)
    return a | {"form": f, "answers": answers, "signed": {"name": signed, "at": int(time.time()), "font": _font(form)}, "sponsor": a["sponsor"] | {"typed": typed}}


def _confirm(a: dict, token: str, email: str, form, now: int) -> tuple[str, str]:
    """(what they must do first, the code to email): both "" when the email is the one the link went to, or its code was
    typed. Nothing they wrote is kept for it: the code and its address only as hashes, with the link's token in them."""
    if email.lower() == a["email"].lower():
        return "", ""
    key, c = f"{token}:{email.lower()}", a.get("code") or {}
    if c.get("for") == _hash(key) and c["until"] > now and c["tries"] < CODE_TRIES and not form.get("newcode"):
        typed = re.sub(r"\D", "", str(form.get("code") or "")[:20])
        if not typed:
            return f"Type the code we emailed to {email}.", ""
        if hmac.compare_digest(_hash(f"{key}:{typed}"), c["hash"]):
            return "", ""
        c["tries"] += 1
        return "That isn't the code we emailed." + (" Ask for a new one." if c["tries"] >= CODE_TRIES else ""), ""
    if a.get("codes", 0) >= CODES:
        return "No more codes can be sent. Use the email address your link came to, or ask the club for a new link.", ""
    code = f"{secrets.randbelow(10 ** 6):06d}"
    a.update(codes=a.get("codes", 0) + 1, code={"for": _hash(key), "hash": _hash(f"{key}:{code}"), "until": now + CODE_SECONDS, "tries": 0})
    return f"Your link went to another email address, so we've emailed a code to {email} to confirm that one is yours.", code


def code_wanted(a: dict | None, email: str) -> bool:
    """The form asks for a code: one was sent, and the email typed isn't the one the link went to."""
    return bool(a and a.get("code")) and " ".join(email.split()).lower() != a["email"].lower()


def submit(club: Club, token: str, form, now: float | None = None) -> dict:
    """Store a filled-in application and use up its link. Raises ValueError (what's wrong, a link that no longer works, or a
    changed email's code still to be typed, which is emailed from here)."""
    now = int(now or time.time())
    with edit() as items:
        a = next((x for x in items if x.get("token_hash") == _hash(token)), None)
        if not usable(a, now):
            raise ValueError("This link has expired or was already used.")
        f, answers, typed = check(club, form)
        todo, code = _confirm(a, token, f["email"], form, now)
        if not todo:
            sponsor = sponsor_match(club, typed)
            likely = [] if sponsor or not typed else [i for i in likely_sponsors(club, typed) if club.members[i].email]
            a.pop("code", None)
            a.update(state="submitted", used=now, updated=now, form=f, answers=answers, statement=statement(club, club.membership["statement"], now), accepted=club.membership["accept"], doc=_doc(club, now), ink=[], slots=None,
                     signed={"name": _text(form, "signature", "Your signature", 100), "at": now, "font": _font(form)},
                     sponsor={"typed": typed, "id": sponsor, "asked": now if sponsor else None, "answer": None, "at": None,
                              **({"likely": likely[0]} if len(likely) == 1 else {})}, name=f["name"], invited=a["email"], email=f["email"])
            return json.loads(json.dumps(a))
    if code:  # after the lock, once the code's hash is saved
        try:
            auth.send_email(f["email"], f"Confirm your email for {club_name(club)}", only_to=club.email_only_to(), to_self=True, body=(
                f"Hello,\n\nSomeone applying to {club_name(club)} gave this email address. If that was you, type this code on the application form.\n\n"
                f"Your code is {code}\n\nIt works for {CODE_SECONDS // 60} minutes. If it wasn't you, ignore this email.\n\n{club.sign_off}\n{branding.name(club)}"))
        except Exception:
            log.exception("couldn't email the code for application %s", a["id"])
            raise ValueError("The email with the code couldn't be sent. Check the address, then ask for a new code.") from None
    raise ValueError(todo)


def holders(club: Club) -> list[str]:
    """Email addresses of those who receive applications (the permission), Active members with an address."""
    return [m.email for m in club.members.values() if m.email and m.status.lower() == "active" and club.may(m.id, "applications")]


def _ask(club: Club, a: dict, url: str) -> None:
    sponsor, name = club.members[a["sponsor"]["id"]], a["form"]["name"]
    if sponsor.email:
        auth.send_email(sponsor.email, f"Will you sponsor {name}?", only_to=club.email_only_to(), body=(
            f"Hello {sponsor.first},\n\n{name} has applied to join {club_name(club)} and named you as their sponsor. "
            f"Please sign in and say whether you will:\n\n{url}/applications/{a['id']}/sponsor\n\n{club.sign_off}\n{branding.name(club)}"))


def _ask_likely(club: Club, a: dict, url: str) -> None:
    m, name = club.members[a["sponsor"]["likely"]], a["form"]["name"]
    auth.send_email(m.email, f"Are you {name}'s sponsor?", only_to=club.email_only_to(), body=(
        f"Hello {m.first},\n\n{name} has applied to join {club_name(club)} and typed \"{a['sponsor']['typed']}\" as their sponsor, "
        f"which may be you. Please sign in and say whether you sponsor them, or that it isn't you:\n\n{url}/applications/{a['id']}/sponsor\n\n"
        f"{club.sign_off}\n{branding.name(club)}"))


def notify_submitted(club: Club, a: dict, url: str) -> None:
    """After the form: the sponsor is asked (when the typed name matched a member); the holders are told it's on the Guests
    page and the applicant that it arrived. No PDF goes by email (it's on the Guests page). A failure to send is only logged."""
    name, only, sid = a["form"]["name"], club.email_only_to(), a["sponsor"]["id"]
    likely = a["sponsor"].get("likely")
    who = f"Their sponsor, {club.name(sid)}, has been asked to confirm." if sid else (
        f"They typed \"{a['sponsor']['typed']}\" as their sponsor, which may be {club.name(likely)}: they have been asked whether it's them. "
        "If it isn't, pick a member on the Guests page.") if likely else (
        (f"They typed \"{a['sponsor']['typed']}\" as their sponsor, which isn't one member" if a["sponsor"]["typed"] else "They named no sponsor")
        + ": pick a member on the Guests page.")
    try:
        if sid:
            _ask(club, a, url)
        elif likely:
            _ask_likely(club, a, url)
        if to := holders(club):
            auth.send_email(to, f"Membership application: {name}", only_to=only, body=(
                f"{name} has submitted a membership application. {who}\n\n"
                + (f"Invited as {was}: the application has another name or email address.\n\n" if (was := invited(a)) else "")
                + f"It's on the Guests page: {url}/guests\n\n{club.sign_off}\n{branding.name(club)}"))
        if a["invited"].lower() != a["form"]["email"].lower():
            auth.send_email(a["invited"], f"Your application to {club_name(club)}", only_to=only, to_self=True, body=(
                f"Hello,\n\nThe application to {club_name(club)} we sent you a link for has arrived, with another email address. "
                f"The club will write to that one from now on. If it wasn't you who sent it, please tell the club.\n\n{club.sign_off}\n{branding.name(club)}"))
        auth.send_email(a["form"]["email"], f"Your application to {club_name(club)}", only_to=only, to_self=True, body=(
            f"Hello {name},\n\nThank you for applying to {club_name(club)}: your application has arrived. "
            f"{'Your sponsor will be asked to confirm, and the club' if sid else 'The club'} will be in touch.\n\n{club.sign_off}\n{branding.name(club)}"))
    except Exception:
        log.exception("couldn't send the emails for application %s", a["id"])


def _typed_day(raw: str, today: dt.date, what: str) -> dt.date:
    """A typed ISO date (empty: today), not in the future and not over a year back; ValueError says why not."""
    try:
        d = dt.date.fromisoformat(raw) if raw else today
    except ValueError:
        raise ValueError(f"Pick the date {what}.") from None
    if d > today or d < today - dt.timedelta(days=365):
        raise ValueError(f"The date {what} can't be in the future or more than a year ago.")
    return d


def _paper_ink(club: Club, a: dict, mid: str, on_paper: bool, at_meeting: bool, signed_on: dt.date | None, by: str) -> str:
    how = [*([f"signed the paper form on {_day(a, signed_on.isoformat())}"] if on_paper else []), *(["confirmed at the meeting"] if at_meeting else [])]
    return f"{club.name(mid)} {' and '.join(how)} (as recorded by {club.name(by)})"


def record_paper(club: Club, guest: str, mid: str, signed_on: str, url: str, by: str, now: float | None = None, received: str = "") -> dict:
    """A paper application handed in at a meeting: from here it follows the online path once its sponsor has signed the
    paper (then listed, voted on, added); nobody is asked or signs in the app, as its details are on the paper. The details stay on the paper until Add a
    member. `by`: who recorded it (kept, and on the PDF: no one confirmed a signed one in the app). No `mid`: no sponsor
    yet; it waits, submitted, until the sponsor is recorded: signed on paper (Guests), or in person (the console).
    signed_on: the day the sponsor signed the paper ("": they didn't); received: the day it was handed in (default today). Both are
    checked by `_typed_day`. ValueError says why not."""
    now = int(now or time.time())
    today = dt.datetime.fromtimestamp(now, ZoneInfo(club.timezone)).date()
    day = _typed_day(received, today, "they handed it in")
    signed = bool(signed_on)
    signed_day = _typed_day(signed_on, today, "the sponsor signed it") if signed else None
    if not mid and signed:
        raise ValueError("Pick the sponsor who signed the paper, or clear the date they signed it.")
    if mid and (mid not in club.members or club.members[mid].status.lower() != "active"):
        raise ValueError("Pick an Active member as the sponsor.")
    if mid and not signed:  # nobody signs a paper application in the app: its details are on the paper
        raise ValueError("Give the day the sponsor signed the paper form, or leave the sponsor empty: one who hasn't signed confirms in person, at a meeting (the console).")
    if turned_down_recently(club, guest, "", now):
        raise ValueError(f"They applied before, and the club turned them down less than {club.membership['reapply_months']} months ago.")
    form = dict.fromkeys(("name", "email", "street", "city", "state", "zip", "phone", "occupation"), "") | {"name": " ".join(guest.split())[:100]}
    if club.ham:
        form |= dict.fromkeys(("callsign", "first_licensed", "license_class", "expires"), "")
    with edit() as items:
        a = for_guest(items, guest)
        if a and a["state"] in ("submitted", "candidate", "member"):
            raise ValueError(f"They have applied already ({SHOWN[a['state']].lower()}).")
        if not a or a["state"] != "sent":  # an unfilled link is replaced; one filled in online (declined, ended) is kept as it was
            a = {"id": "a" + secrets.token_hex(5), "guest": form["name"], "club": dict.fromkeys(("voted", "initiated", "fee_paid", "bond_paid"), "")}
            items.append(a)
        a.update(paper=True, received=day.isoformat(), paper_by=by, paper_by_name=club.name(by), doc=_doc(club, now), email="", state="candidate" if signed else "submitted", token_hash=None, sent=now, used=now, updated=now,
                 expires=now, form=form, answers=[], statement="", signed={"name": form["name"], "at": now},
                 sponsor={"typed": "", "id": mid or None, "asked": now if mid else None, "answer": "yes" if signed else None, "at": now if signed else None, "on_paper": signed,
                          **({"name": club.name(mid), "signed_on": signed_day.isoformat()} if signed else {})}, ink=[], slots=None)
        if signed:
            ink(a, "sponsor", _paper_ink(club, a, mid, True, False, signed_day, by))
        a = json.loads(json.dumps(a))
    return a


def ask_sponsor(club: Club, aid: str, mid: str, url: str, now: float | None = None) -> None:
    """Someone with the permission picks the member for a sponsor the applicant typed that matched no one, or another one
    after a sponsor said no: they are asked as if the name had matched. ValueError says why not."""
    now = int(now or time.time())
    with edit() as items:
        a = next((x for x in items if x["id"] == aid), None)
        if not a or not (a["state"] == "declined" or a["state"] == "submitted" and not a["sponsor"].get("id")):
            raise ValueError("That application isn't waiting for a sponsor to be picked.")
        if a.get("paper"):
            raise ValueError("A paper application's sponsor signs the paper form or confirms in person: record it under Their sponsor, or in the console.")
        if mid in a["sponsor"].get("declined", []):
            raise ValueError("They've said they can't sponsor this applicant: pick someone else.")
        if mid not in club.members or club.members[mid].status.lower() != "active":
            raise ValueError("Pick an Active member.")
        a["sponsor"].update(id=mid, asked=now, answer=None, at=None)
        a["sponsor"].pop("likely", None)
        a.update(state="submitted", updated=now)
        a = json.loads(json.dumps(a))
    try:
        _ask(club, a, url)
    except Exception:
        log.exception("couldn't send the emails for application %s", aid)


def sponsor_answer(club: Club, aid: str, mid: str, yes: bool, now: float | None = None) -> dict:
    """The sponsor's answer, or the likely member's (`likely_sponsors`): yes makes them the sponsor; no, from them, means it
    isn't them (or they can't), and the application waits for someone to pick one. ValueError if this isn't theirs to answer."""
    from . import prefs
    now = int(now or time.time())
    with edit() as items:
        a = next((x for x in items if x["id"] == aid), None)
        claim = bool(a) and not a["sponsor"]["id"] and a["sponsor"].get("likely") == mid
        if not a or a["state"] != "submitted" or a.get("paper") or (a["sponsor"]["id"] != mid and not claim):
            raise ValueError("This application doesn't need your answer.")
        if claim:
            a["sponsor"].pop("likely")
            if not yes:
                a["sponsor"]["not_me"] = mid
                a["updated"] = now
                return json.loads(json.dumps(a))
            a["sponsor"].update(id=mid, asked=now)
        a["sponsor"].update(answer="yes" if yes else "no", at=now)
        if yes:
            a["sponsor"]["confirmed"] = a["doc"]["confirms"]  # what they confirmed: the words on the form when it was signed
            a["sponsor"]["name"] = club.name(mid)
            ink(a, "sponsor", club.name(mid), font=prefs.settings(mid)["signature"], who=_printed(club, mid))
            ink(a, "sponsor-when", f"Signed electronically on {_when(a, now)}")
        else:  # nothing on the paper: the place stays open for another sponsor (ask_sponsor)
            a["sponsor"].setdefault("declined", []).append(mid)
        a.update(state="candidate" if yes else "declined", updated=now)
        return json.loads(json.dumps(a))


def sponsor_at_meeting(club: Club, aid: str, mid: str, at_meeting: bool, signed_on: str, by: str, now: float | None = None, *, handles: bool = False) -> dict:
    """A leader records the sponsor at the meeting for an application waiting for one (sent in and not answered, or
    declined): they confirmed it there (`at_meeting`), signed the paper form on `signed_on` ("": no), or both.
    It's a candidate at once. The leader is the sponsor only if they handle applications (`handles`) or the
    application already names them (the sponsor typed matched them, or they were asked). ValueError says why not."""
    now = int(now or time.time())
    if not (at_meeting or signed_on):
        raise ValueError("Tick that they confirmed here, or give the day they signed the paper form.")
    signed_day = _typed_day(signed_on, dt.datetime.fromtimestamp(now, ZoneInfo(club.timezone)).date(), "the sponsor signed it") if signed_on else None
    on_paper = bool(signed_day)
    if mid not in club.members or club.members[mid].status.lower() != "active":
        raise ValueError("Pick an Active member as the sponsor.")
    with edit() as items:
        a = next((x for x in items if x["id"] == aid), None)
        if not a or a["state"] not in ("submitted", "declined"):
            raise ValueError("That application isn't waiting for a sponsor.")
        if mid == by and not handles and mid not in (a["sponsor"].get("id"), a["sponsor"].get("likely")):
            raise ValueError("The application doesn't name you as the sponsor: someone who receives applications records it.")
        if mid in a["sponsor"].get("declined", []):
            raise ValueError("They've said they can't sponsor this applicant: pick someone else.")
        a["sponsor"].update(id=mid, asked=now, answer="yes", at=now, on_paper=on_paper, at_meeting=at_meeting, name=club.name(mid),
                           **({"signed_on": signed_day.isoformat()} if signed_day else {}))
        a["sponsor"].pop("likely", None)
        a.update(state="candidate", updated=now)
        ink(a, "sponsor", _paper_ink(club, a, mid, on_paper, at_meeting, signed_day, by))
        return json.loads(json.dumps(a))


def notify_sponsor_answered(club: Club, a: dict, url: str) -> None:
    """The holders are told (a link to the PDF on the Guests page, not the PDF again); a no also tells the applicant, unless
    it was the likely member saying it isn't them."""
    name, sponsor, only = a["form"]["name"], club.name(a["sponsor"]["id"] or a["sponsor"].get("not_me", "")), club.email_only_to()
    try:
        if to := holders(club):
            if a["state"] == "submitted":
                auth.send_email(to, f"Pick a sponsor for {name}", only_to=only, body=(
                    f"{name} typed \"{a['sponsor']['typed']}\" as their sponsor. {sponsor} says it isn't them, or they can't sponsor {name}. "
                    f"Pick a member on the Guests page: {url}/guests\n\n{club.sign_off}\n{branding.name(club)}"))
            elif a["state"] == "candidate":
                auth.send_email(to, f"{name} is sponsored", only_to=only, body=(
                    f"{sponsor} has confirmed they sponsor {name}, who is now a candidate. The application, with their confirmation, is "
                    f"on the Guests page ({url}/guests): sign in to download the PDF.\n\n{club.sign_off}\n{branding.name(club)}"))
            else:
                auth.send_email(to, f"{sponsor} can't sponsor {name}", only_to=only, body=(
                    f"{sponsor} can't sponsor {name}. The application waits: pick another sponsor on the Guests page ({url}/guests), or send {name} a new link there.\n\n"
                    f"{club.sign_off}\n{branding.name(club)}"))
        if a["state"] == "declined" and a["form"]["email"]:  # a paper one has no email
            auth.send_email(a["form"]["email"], f"Your application to {club_name(club)}", only_to=only, to_self=True, body=(
                f"Hello {name},\n\nYour sponsor couldn't confirm your application to {club_name(club)}. The club will be in touch.\n\n"
                f"{club.sign_off}\n{branding.name(club)}"))
    except Exception:
        log.exception("couldn't send the emails for application %s", a["id"])


def _end(aid: str, state: str, now: float | None, note=None) -> None:
    """note(a): a line for its PDF (the status place in its header), if it has one."""
    with edit() as items:
        a = next((x for x in items if x["id"] == aid), None)
        if not a:
            raise ValueError("No such application.")
        a.update(state=state, ended=int(now or time.time()), updated=int(now or time.time()))
        if note and a.get("doc"):
            ink(a, "status", note(a))


def turn_down(aid: str, now: float | None = None) -> None:
    """The club turned them down (for part B's vote): they can't be sent a new link for `reapply_months`."""
    _end(aid, "turned_down", now)


def withdraw(aid: str, now: float | None = None, club: Club | None = None, by: str = "") -> None:
    """They withdrew, or the club set it aside without turning them down. With `club` and `by` (who withdrew it), its
    PDF says so, so a copy downloaded later can't pass for a live application."""
    now = now or time.time()
    day = (dt.datetime.fromtimestamp(now, ZoneInfo(club.timezone)).date().isoformat()) if club else ""
    _end(aid, "withdrawn", now, (lambda a: f"Withdrawn on {_day(a, day)} (by {club.name(by)})") if club and by else None)


def _since(a: dict) -> float:
    """A candidate's clock for the purge: the day the vote passed, else the day they became a candidate."""
    voted = a["club"].get("voted")
    return dt.datetime.fromisoformat(voted).timestamp() if voted else a["sponsor"]["at"]


def kept_for(m: dict, what: str) -> float:
    """How long, in seconds, an application is kept (what: member, turned or withdrawn), as Site → Membership says."""
    return m[f"keep_{what}_n"] * {"days": 86400, "months": MONTH, "years": 12 * MONTH}[m[f"keep_{what}_unit"]]


def _member_done(club: Club, a: dict, now: float) -> bool:
    """Whether a member's application has been kept long enough. Leaving is when they're first seen gone; back, and it's undone."""
    m = club.membership
    if m["keep_member"] == "signed":
        return (a.get("signed") or {}).get("at", a["updated"]) + kept_for(m, "member") < now
    if not club.members:  # a roster that didn't load isn't everyone leaving
        return False
    from . import prefs
    if a["member"] in prefs.held():  # a big night, waiting for an admin: no clock starts for them here either
        return False
    who = club.members.get(a["member"])
    if who and who.status.lower() not in ("inactive", "silent key"):
        a.pop("left", None)
        return False
    left = a.setdefault("left", int(now))
    return left + (kept_for(m, "member") if m["keep_member"] == "left" else LEAVER_DAYS * 86400) < now


def _purge_one(a: dict, items: list[dict], now: float, club: Club) -> int:
    """Delete or trim one application as `purge` says; 1 if it changed."""
    s, m = a["state"], club.membership
    keep, window = m["keep_days"] * 86400, m["reapply_months"] * MONTH
    if s == "turned_down":
        turned = kept_for(m, "turned")
        if a["ended"] + max(window, turned) < now:
            items.remove(a)
        elif a["ended"] + turned < now and "form" in a:
            for k in ("form", "answers", "statement", "accepted", "signed", "sponsor", "club", "token_hash", "doc", "paper_by_name", "ink", "slots"):
                a.pop(k, None)
        else:
            return 0
    elif s == "member" and _member_done(club, a, now) or s == "candidate" and _since(a) + keep < now or (s == "sent" and a["expires"] + keep < now) \
            or (s in ("submitted", "declined") and a["updated"] + keep < now) or (s == "withdrawn" and a["ended"] + kept_for(m, "withdrawn") < now):
        items.remove(a)
    else:
        return 0
    return 1


def purge(club: Club, now: float | None = None) -> int:
    """The daily job: delete what's kept too long: `keep_days` after the link ran out unused, or after the sponsor said no
    or never answered; a withdrawn one, one turned down and a member's own for as long as the club says (`kept_for`; a
    member's by default until LEAVER_DAYS after they leave). A turn-down that has lost its answers keeps name and email
    until the reapply period ends, so the refusal can still be checked; a candidate never added as a member goes
    `keep_days` after the vote passed, or after becoming a candidate if no vote passed. The PDFs follow (papers.daily).
    Returns how many items were changed or deleted."""
    now = now or time.time()
    n = 0
    for a in load()["items"]:  # added to the roster but the link was lost (a restart between the two): same name and email
        try:
            if a["state"] == "candidate" and a["club"].get("voted") and (m := next((m for m in club.members.values() if m.email and m.email.lower() == a["form"]["email"].lower()
                                                                                    and m.name.lower().split() == a["form"]["name"].lower().split()), None)):
                try:  # the day they joined, not today: it's inked on their application
                    joined = dt.datetime.combine(dt.date.fromisoformat(m.member_since or ""), dt.time(12)).timestamp()
                except ValueError:
                    joined = now
                became_member(a["id"], m.id, joined)
        except Exception:
            log.exception("Purge couldn't link application %s", a.get("id") if isinstance(a, dict) else "?")
    with edit() as items:
        for a in list(items):
            try:  # one damaged item must not stop the rest
                n += _purge_one(a, items, now, club)
            except Exception:
                log.exception("Purge skipped application %s", a.get("id") if isinstance(a, dict) else "?")
    return n


# ---- part B: the candidate in the minutes, the vote, becoming a member ----

def passed(rule: str, yes: int, no: int) -> bool:
    """Whether a vote passes under `vote_passes`: unanimous (no "no" and at least one yes), two_thirds (of yes + no), majority."""
    if rule == "unanimous":
        return yes > 0 and no == 0
    if rule == "two_thirds":
        return yes > 0 and yes * 3 >= 2 * (yes + no)
    return yes > no


def listed(club: Club, items: list[dict], date: dt.date, dates: list[dt.date]) -> list[tuple[dict, str | None]]:
    """[(application, None if the vote may be recorded at `date`, else when it may be)] for candidates not yet voted on,
    listed at a meeting on `date`: every meeting after the day they became a candidate (`dates`: the meetings). The vote
    waits `listed_days` days after the first of those, or with `listed_by: meetings`, that many meetings listed. With
    no wait (0 days), the meeting of the day they became a candidate counts too: one sponsored there is voted on there."""
    out, n = [], club.membership["listed_days"]
    same_day = n == 0 and club.membership["listed_by"] == "days"
    for a in items:
        if a["state"] != "candidate" or a["club"].get("voted") or date < (since := dt.datetime.fromtimestamp(a["sponsor"]["at"], ZoneInfo(club.timezone)).date()) or (date == since and not same_day):
            continue
        ms = sorted(d for d in {*dates, date} if d > since or same_day and d == since)
        if club.membership["listed_by"] == "meetings":
            left = n - ms.index(date)
            out.append((a, None if left <= 0 else "at the next meeting" if left == 1 else f"{left} meetings from now"))
        else:
            due = ms[0] + dt.timedelta(days=n)
            out.append((a, None if date >= due else "from " + show_date(due, "long")))
    return out


def _who(club: Club, a: dict, markup: bool = False) -> str:
    """Name (and callsign) as typed by the applicant; `markup`: escaped, for a line of the minutes' richtext."""
    return (richtext.escape(a["form"]["name"]) if markup else a["form"]["name"]) + (f" ({a['form']['callsign']})" if club.ham and a["form"].get("callsign") else "")


def section_lines(club: Club, items: list[dict], slug: str, dates: list[dt.date]) -> list[str]:
    """The minutes' lines for the candidates: names only, and the vote's counts once recorded at this meeting."""
    out = []
    for a, _ in listed(club, items, dt.date.fromisoformat(slug), dates):
        b, name = a["club"].get("ballot") or {}, richtext.escape(a["form"]["name"])
        if b.get("meeting") != slug:
            out.append(f"{_who(club, a, True)} has applied for membership, sponsored by {club.name(a['sponsor']['id'])}.")
        elif b.get("accepted"):
            out.append(f"{name}'s application was accepted.")
        else:
            out.append(f"{name}'s application was voted on: {'passed' if b['passed'] else 'not passed'} ({b['yes']}\u2013{b['no']}).")
    return out


def received_text(club: Club, a: dict) -> str:
    """How and when it came in, for the console: "Applied online on Tue Dec 1" or "Handed in on paper on Thu Nov 26 (recorded Dec 2 by Jane Doe)"."""
    at = dt.datetime.fromtimestamp((a.get("signed") or {}).get("at") or a.get("updated") or 0, ZoneInfo(club.timezone)).date()
    if not a.get("paper"):
        return f"Applied online on {show_date(at, 'day')}"
    on = f" on {show_date(a['received'], 'day')}" if a.get("received") else ""
    return f"Handed in on paper{on} (recorded {show_date(at, 'short')} by {a.get('paper_by_name') or club.name(a.get('paper_by'))})"


def console_view(club: Club, items: list[dict], slug: str, dates: list[dt.date]) -> dict:
    """What the console shows for this meeting: each candidate, when their vote may be recorded, and what was recorded."""
    date = dt.date.fromisoformat(slug)
    waiting = [{"id": a["id"], "name": _who(club, a), "asked": club.name(a["sponsor"]["id"]) if a["sponsor"]["id"] else "", "asked_id": a["sponsor"]["id"] or "",
                "declined": a["sponsor"].get("declined", []), "received": received_text(club, a)}
               for a in items if a["state"] in ("submitted", "declined") and a.get("form")]
    return {"waiting": waiting, "vote": club.membership["vote"], "rule": VOTE_PASSES[club.membership["vote_passes"]], "lines": section_lines(club, items, slug, dates),
            "people": [{"id": a["id"], "name": _who(club, a), "sponsor": club.name(a["sponsor"]["id"]) + (f" (signed {show_date(s, 'short')})" if (s := a["sponsor"].get("signed_on")) else ""), "can_vote": not when, "due": when, "received": received_text(club, a),
                        "ballot": b if (b := a["club"].get("ballot") or {}).get("meeting") == slug else None}
                       for a, when in listed(club, items, date, dates)]}


def record_vote(club: Club, aid: str, slug: str, dates: list[dt.date], yes=None, no=None) -> None:
    """The count from the paper ballot (or, with `vote` off, that the officers accepted them), replacing one recorded
    earlier at this meeting. ValueError says why not."""
    date = dt.date.fromisoformat(slug)
    with edit() as items:
        found = next(((a, when) for a, when in listed(club, items, date, dates) if a["id"] == aid), None)
        if not found:
            raise ValueError("That application isn't up for a vote at this meeting.")
        a, when = found
        if when:
            raise ValueError(f"The vote can't be recorded yet: it can be {when}.")
        if not club.membership["vote"]:
            a["club"]["ballot"] = {"meeting": slug, "accepted": True, "passed": True}
            return
        if not all(type(n) is int and 0 <= n <= 9999 for n in (yes, no)):
            raise ValueError("Enter the yes and no counts as whole numbers (0 if none).")
        a["club"]["ballot"] = {"meeting": slug, "yes": yes, "no": no, "passed": passed(club.membership["vote_passes"], yes, no)}


def settle(slug: str) -> None:
    """When a meeting's minutes are submitted: a vote recorded there that passed (or an acceptance) sets the date voted on;
    one that didn't turns the application down."""
    failed = []
    with edit() as items:
        for a in items:
            b = a.get("club", {}).get("ballot") or {}
            if a["state"] == "candidate" and not a["club"].get("voted") and b.get("meeting") == slug:
                if b["passed"]:
                    a["club"]["voted"] = slug
                    if a.get("doc"):
                        ink(a, "voted", _day(a, slug))
                else:
                    failed.append(a["id"])
    for aid in failed:
        turn_down(aid)


def became_member(aid: str, mid: str, now: float | None = None) -> None:
    """They were added to the roster from their application: it points at the member, with today as the initiation date."""
    from . import prefs
    now = now or time.time()
    with edit() as items:
        a = next((x for x in items if x["id"] == aid), None)
        if a and a["state"] == "candidate" and a["club"].get("voted"):
            a.update(state="member", member=mid, updated=int(now))
            a["club"]["initiated"] = dt.date.fromtimestamp(now).isoformat()
            if a.get("doc"):
                ink(a, "initiated", _day(a, a["club"]["initiated"]))
            if font := (a.get("signed") or {}).get("font"):  # the signature they chose is theirs from here on (Your profile → Settings)
                prefs.save_settings(mid, {"signature": font})


def fees(a: dict) -> tuple[str, str]:
    """(initiation fee paid, certificate paid): the dates of the new member's payments in the Treasurer's records, else
    what's written on the application. Read when the PDF is made."""
    from . import treasurer
    mine = [e for e in treasurer.load()["entries"] if a.get("member") and e.get("member") == a["member"]]
    return tuple(max((e["date"] for e in mine if e["kind"] == k), default=a["club"].get(f"{f}_paid", "")) for k, f in (("initiation", "fee"), ("certificate", "bond")))


def prefill(a: dict) -> dict:
    """The new-member form from an application: what `membership.add_member` takes, nothing typed twice."""
    f = a["form"]
    first, last = split_name(f["name"])
    return {"first": first, "last": last, "callsign": f.get("callsign", ""), "email": f["email"], "phone": f["phone"],
            "license_class": "" if f.get("license_class") == NO_LICENSE else f.get("license_class", ""),
            "address": "\n".join(x for x in (f["street"], ", ".join(y for y in (f["city"], f"{f['state']} {f['zip']}".strip()) if y)) if x)}  # empty parts left out (paper, details not asked)


def on_paper(questions: list[dict]) -> list[dict]:
    """The questions for the blank form, where every one prints: n, its number (one that depends on a single other question
    takes that one's: 6a, under it 6a-1), and cond, when to answer it, in words."""
    num, kids, ids, out = {}, {}, {q["id"]: q for q in questions}, []
    for q in questions:
        by: dict[str, list[str]] = {}
        for c in q.get("show_if") or []:
            by.setdefault(c["q"], []).append(c["is"])
        up = next(iter(by)) if len(by) == 1 else ""
        if up in num:
            kids[up] = n = kids.get(up, 0) + 1
            num[q["id"]] = num[up] + (chr(96 + n) if num[up].isdigit() and n <= 26 else f"-{n}")
        else:
            num[q["id"]] = str(sum(x.isdigit() for x in num.values()) + 1)
        ways = [f"if {' or '.join(v)} {'in' if ids[k]['type'] in ('one', 'several') else 'to'} {num[k]}" if k in num
                else f"only if your {DETAIL_LABELS[k].lower()} is {' or '.join(v)}" for k, v in by.items()]
        cond = ", or ".join(ways)
        out.append(q | {"n": num[q["id"]], "cond": cond[:1].upper() + cond[1:], "sub": up in num})
    return out


def blank(club: Club, now: float | None = None) -> dict:
    """What the blank form to print shows (pdf.application_blank), from the settings as they are. Never stored."""
    m, now = club.membership, int(now or time.time())
    classes = [*club.license_classes, *([NO_LICENSE] if m["fields"].get("license_class") != "required" else [])]
    return {"statement": statement(club, m["statement"], now), "accept": m["accept"], "questions": on_paper(m["questions"]), "fields": m["fields"], "doc": _doc(club, now, keep=False),
            "classes": classes if club.ham and m["fields"].get("license_class") != "hidden" else [],
            "share": [x.capitalize() for x in shareable(m["fields"])] if m["directory"] else []}


def sample(club: Club, m: dict, now: float | None = None) -> dict:
    """A made-up filled application for Site → Membership's Preview the PDF: a fictional applicant, a sample answer to
    each of m's questions, m's details asked and statement (m: the tab's settings as typed). Never stored."""
    def ask(k, v):
        return "" if m["fields"].get(k) == "hidden" else v
    f = {"name": "Jane Doe", "email": "jane.doe@example.org", "street": ask("street", "123 Main St"), "city": ask("city", "Anytown"),
         "state": ask("state", "OH"), "zip": ask("zip", "45000"), "phone": ask("phone", "555-0100"), "occupation": ask("occupation", "Nurse")}
    if club.ham:
        f |= {"callsign": ask("callsign", "N0CALL"), "first_licensed": ask("first_licensed", "2019"),
              "license_class": ask("license_class", club.license_classes[0]), "expires": ask("expires", f"{dt.date.today().year + 3}-06-30")}
    if m["directory"]:
        f["share"] = shareable(m["fields"])[:2]
    answers, asked = [], {k: f.get(k, "") for k in DETAIL_LABELS}
    for q in m["questions"]:
        if not shown(q, asked):
            continue
        value = {"yesno": "Yes", "one": (q.get("options") or [""])[0], "several": q.get("options", [])[:2], "short": "A short sample answer",
                 "long": "A longer sample answer.\nIt can run over several lines.",
                 "grid": {"cols": q.get("cols", []), "rows": {r: q.get("cols", [])[:1] for r in q.get("rows", [])}}}[q["type"]]
        asked[q["id"]] = value
        answers.append({"label": q["label"], "type": q["type"], "value": value, **({"half": True} if q.get("half") else {})})
    now = int(now or time.time())
    return {"form": f, "answers": answers, "statement": statement(club, m["statement"], now), "accepted": m["accept"], "signed": {"name": "Jane Doe", "at": now, "font": "delafield"},
            "sponsor": {"typed": "", "id": None, "name": "John Doe", "asked": now, "answer": "yes", "at": now},
            "ink": [{"slot": "sponsor", "text": "John Doe", "font": "sacramento", "who": "John Doe" + " W0DEMO" * club.ham},
                    {"slot": "sponsor-when", "text": f"Signed electronically on {dt.datetime.fromtimestamp(now).strftime(DATES['list'] + ', %-I:%M %p')}"}],
            "club": dict.fromkeys(("voted", "initiated", "fee_paid", "bond_paid"), ""), "doc": _doc(club, now, False, m)}
