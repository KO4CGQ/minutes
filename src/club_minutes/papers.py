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


def _todo(a: dict) -> list[dict]:
    return [i for i in a.get("ink") or [] if not i.get("done")]


def read(club: Club, aid: str, rp_id: str | None = None) -> bytes | None:
    """The application's PDF with all its ink, making the paper if it isn't there yet. None: no such signed application.
    Under the applications' lock when there's something to add, so two readers never add the same ink twice."""
    a = next((x for x in applications.load()["items"] if x.get("id") == aid and x.get("form")), None)
    if not a:
        return None
    p = path(a["id"])
    if a.get("slots") and p.exists() and not _todo(a):
        return p.read_bytes()
    with applications.edit() as items:
        a = next((x for x in items if x.get("id") == aid and x.get("form")), None)
        if not a:
            return None
        if a.get("slots") and p.exists():
            data = p.read_bytes()
        else:
            if a.get("slots"):
                log.warning("the PDF of application %s is missing: made again, as the app draws it now", a["id"])
            data, a["slots"] = pdf.application_base(club, a, rp_id)
            for i in a.get("ink") or []:
                i.pop("done", None)
        if todo := _todo(a):
            data = pdf.stamp(data, a["slots"], todo)
            for i in todo:
                i["done"] = True
        p.parent.mkdir(mode=0o700, exist_ok=True)
        atomic.write(p, data)
    return data


def daily(club: Club, rp_id: str | None = None) -> None:
    """The daily job: the Treasurer's payments become ink, every paper gets its ink, and the PDFs of deleted applications go."""
    applications.ink_fees(club)
    for a in applications.load()["items"]:
        if a.get("form") and (_todo(a) or not a.get("slots")):
            try:
                read(club, a["id"], rp_id)
            except Exception:  # one that can't be drawn mustn't stop the rest
                log.exception("couldn't bring the PDF of application %s up to date", a.get("id"))
    with applications.edit() as items:  # under the lock: one being made right now isn't taken for an orphan
        kept = {x["id"] for x in items if x.get("id") and x.get("form")}
        for f in _dir().glob("*.pdf") if _dir().exists() else ():
            if f.stem not in kept:
                f.unlink(missing_ok=True)
