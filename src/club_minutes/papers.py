"""A membership application as an unchanging document: the PDF made when the applicant signed is kept (applications/<id>.pdf
in the data folder, readable only by the app) and never drawn again. What comes later (the sponsor's signature, the dates
in "For the club", an officer's signature) is ink, added on top of it once each (applications.ink says what, pdf.stamp
puts it on). An app update, a rebrand or a name change leaves it as it was."""
from __future__ import annotations

import logging
from pathlib import Path

from . import applications, atomic, pdf
from .club import Club

log = logging.getLogger("club_minutes.papers")


def _dir() -> Path:
    return applications.DATA / "applications"


def path(aid: str) -> Path:
    return _dir() / f"{aid}.pdf"


def _item(items: list, aid: str) -> dict | None:
    return next((x for x in items if isinstance(x, dict) and x.get("id") == aid and x.get("form")), None)


def _todo(a: dict) -> list[dict]:
    return [i for i in a.get("ink") or [] if not i.get("done")]


def read(club: Club, aid: str, rp_id: str | None = None) -> bytes | None:
    """The application's PDF with all its ink, making the paper if it isn't there yet. None: no such signed application.
    Under the applications' lock when there's something to add, so two readers never add the same ink twice."""
    a = _item(applications.load()["items"], aid)
    if not a:
        return None
    p = path(a["id"])
    if a.get("slots") is not None and p.exists() and not _todo(a):
        return p.read_bytes()
    with applications.edit() as items:
        a = _item(items, aid)
        if not a:
            return None
        if a.get("slots") is not None and p.exists():
            data = p.read_bytes()
        else:
            if a.get("slots") is not None:
                log.warning("the PDF of application %s is missing: made again, as the app draws it now", a["id"])
            data, a["slots"] = pdf.application_base(club, a, rp_id)
            p.parent.mkdir(mode=0o700, exist_ok=True)
            atomic.write(p, data)  # kept before any ink: a failure there never draws it again
        on = pdf.inked(data)  # what the PDF itself says is on it: a crash, or an older applications.json restored, adds nothing twice
        try:
            if todo := [i for i in a.get("ink") or [] if i["slot"] not in on]:
                data = pdf.stamp(data, a["slots"], todo, x=not a.get("paper"))
                atomic.write(p, data)
            for i in a.get("ink") or []:
                i["done"] = True
        except Exception:
            log.exception("couldn't add to the PDF of application %s; it's as it was", a["id"])
    return data


def daily(club: Club, rp_id: str | None = None) -> None:
    """The daily job: the Treasurer's payments become ink, every paper gets its ink, and the PDFs of deleted applications go."""
    applications.ink_fees(club)
    for a in applications.load()["items"]:
        if isinstance(a, dict) and a.get("form") and (_todo(a) or a.get("slots") is None):
            try:
                read(club, a["id"], rp_id)
            except Exception:  # one that can't be drawn mustn't stop the rest
                log.exception("couldn't bring the PDF of application %s up to date", a.get("id"))
    if not applications._path().exists():  # lost, or not restored yet: its PDFs are all that's left, so none is an orphan
        return
    with applications.edit() as items:  # under the lock: one being made right now isn't taken for an orphan
        kept = {x["id"] for x in items if isinstance(x, dict) and x.get("id") and x.get("form")}
        for f in _dir().iterdir() if _dir().exists() else ():
            if f.name.endswith(".tmp") or f.suffix == ".pdf" and f.stem not in kept:  # .tmp: a write a crash stopped (none is under way: the lock)
                f.unlink(missing_ok=True)
