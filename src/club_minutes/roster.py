"""The club roster: data/roster-sheet.json, the single source of truth for people (tabs of rows, one column per
field). data/roster.json, what the rest of the app reads, is built from it.

Reads columns by header name, so adding or reordering columns doesn't break it.
Columns used: id (the member's id, kept when the callsign changes), callsign, full_name, email, Title(s), is_officer, is_board, Class,
minutes_editor and calendar_editor (read only until data/roles.json exists: Admin → Site → Roles), Status (Active / Inactive /
Silent Key / Prospect) and aliases (comma-separated spellings seen in old minutes).

Also phone, address, birthday (MM-DD, or MM for a month only) and share (which of email, phone, address,
birthday the member shows to all members; officers always see them). The cache
file is readable only by the app.

Every change goes through `Sheet`, which only writes cell values to existing columns.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .club import DATA, PREVIEW, roster_locked
from .club import ROSTER_CACHE as CACHE

HEADER = ["callsign", "full_name", "email", "Phone", "Address", "Class", "Title(s)", "Status", "birthday", "share",
          "is_officer", "is_board", "minutes_editor", "calendar_editor", "aliases", "id"]  # a new roster's columns
LOG_HEADER = ["callsign", "full_name", "date", "event", "note"]


def _truthy(v: str) -> bool:
    return v.strip().lower() in ("true", "yes", "y", "1", "x")


def _split(v: str) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()]


def _local() -> Path:
    return DATA / "roster-sheet.json"


SHAREABLE = ("email", "phone", "address", "birthday")
EDITABLE = ("email", "phone", "address", "birthday", "share")  # what members change themselves
# What roster keepers (and admins) change: member field -> roster sheet header (lowercase). Not the callsign: a change
# needs its own step (callsign.change: the old call goes to aliases, with a Membership Log row).
COLUMNS = {"name": "full_name", "license_class": "class", "status": "status", "role": "title(s)", "officer": "is_officer",
           "board": "is_board", "minutes_editor": "minutes_editor", "calendar_editor": "calendar_editor",
           "aliases": "aliases", **{f: f for f in EDITABLE}}
FLAGS = ("officer", "board", "minutes_editor", "calendar_editor")  # checkboxes in the sheet: written as true/false


class SheetError(Exception):
    pass


class Sheet:
    """Read and write the roster's tabs (grids of values, one per tab) in the local file: the roster itself
    (roster-sheet.json), or in preview mode its own copy (preview-sheet.json), built from the roster cache."""

    def __init__(self, path: Path | None = None):
        self.path = path or (DATA / "preview-sheet.json" if PREVIEW else _local())
        self.tab = "Member Roster"
        if PREVIEW and not path and not self.path.exists():
            people = json.loads(CACHE.read_text()) if CACHE.exists() else []
            rows = [[p.get("callsign") or "", f"{p['first']} {p['last']}", p.get("email") or "", p.get("phone") or "",
                     p.get("address") or "", p.get("license_class") or "", p.get("role") or "",
                     p.get("status") or "Active", p.get("birthday") or "", ", ".join(p.get("share") or []),
                     bool(p.get("officer")), bool(p.get("board")), bool(p.get("minutes_editor")),
                     bool(p.get("calendar_editor")), ", ".join(p.get("aliases") or []), p["id"]]
                    for p in people]
            self.save({"Member Roster": [HEADER] + rows, "Membership Log": [LOG_HEADER]})

    def _tabs(self) -> dict:
        if not self.path.exists():
            raise SheetError(f"The roster ({self.path.name}) is missing: restore it from a backup (docs/server-admin.md → Backups).")
        return json.loads(self.path.read_text())

    def save(self, tabs: dict) -> None:
        """Atomic, and readable only by the app: this file is the only copy of the roster."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(tabs))
        tmp.chmod(0o600)
        tmp.replace(self.path)

    def read(self, tab: str | None = None) -> list[list[str]]:
        return [[str(x) for x in row] for row in self._tabs().get(tab or self.tab, [])]

    def write(self, cells: dict[tuple[int, int], str], tab: str | None = None) -> None:
        """cells: (row, column), both counted from 0 with the header as row 0 -> value. Values as typed, never parsed."""
        tabs = self._tabs()
        grid = tabs.setdefault(tab or self.tab, [])
        for (row, col), v in cells.items():
            grid += [[] for _ in range(row + 1 - len(grid))]
            grid[row] += [""] * (col + 1 - len(grid[row]))
            grid[row][col] = v
        self.save(tabs)

    def update_member(self, mid: str, changes: dict[str, str]) -> dict[str, str]:
        """Write `changes` (field -> new value) into member `mid`'s row. Returns the old values."""
        values = self.read()
        header = [h.strip().lower() for h in values[0]]
        missing = [f for f in changes if f not in header]
        if missing:
            raise SheetError(f"The roster has no {', '.join(missing)} column yet.")
        rows = [i for i, row in enumerate(values[1:], start=2)  # the same id the sync gives the row (to_members)
                if (r := dict(zip(header, row))).get("full_name", "").strip()
                and (r.get("id", "").strip().lower() or derived_id(r["full_name"], r.get("callsign", ""))) == mid]
        if len(rows) != 1:
            raise SheetError(f"Couldn't find exactly one roster row for member id {mid}.")
        row = values[rows[0] - 1] + [""] * len(header)
        old = {f: row[header.index(f)] for f in changes}
        self.write({(rows[0] - 1, header.index(f)): v for f, v in changes.items() if old[f] != v})
        return old


    def add_row(self, values: dict[str, str], tab: str | None = None, optional: tuple[str, ...] = ()) -> int:
        """Write a new row (header name -> value) under the last row that has a full_name. Values only:
        rows are never inserted, so the sheet's formatting, dropdowns and structure are left alone.
        (Going by full_name, not "any cell", skips rows that only hold empty checkboxes or dropdowns.)"""
        grid = self.read(tab)
        header = [h.strip().lower() for h in grid[0]] if grid else []
        values = {f: v for f, v in values.items() if f in header or f not in optional}
        missing = [f for f in values if f not in header]
        if missing or "full_name" not in header:
            raise SheetError(f"The {tab or self.tab} tab has no {', '.join(missing or ['full_name'])} column.")
        key = header.index("full_name")
        row = max((i for i, r in enumerate(grid, start=1) if i > 1 and len(r) > key and str(r[key]).strip()),
                  default=1) + 1
        self.write({(row - 1, header.index(f)): v for f, v in values.items() if v}, tab)
        return row


def _dicts(values: list[list]) -> list[dict[str, str]]:
    """A grid (header row first) -> one dict per row, keyed by lowercase header."""
    if not values:
        return []
    header = [h.strip().lower() for h in values[0]]
    return [dict(zip(header, [str(x) for x in row] + [""] * (len(header) - len(row)))) for row in values[1:]]


def fetch_rows(tab: str | None = None) -> list[dict[str, str]]:
    return _dicts(Sheet(_local())._tabs().get(tab or "Member Roster", []))


def derived_id(name: str, callsign: str) -> str:
    """The id a roster row had before ids were stored: its lowercase callsign, else a slug of the name."""
    return callsign.strip().lower() or re.sub(r"[^a-z]+", "-", name.lower()).strip("-")


def to_members(rows: list[dict[str, str]]) -> list[dict]:
    out = []
    for r in rows:
        name, cs = r.get("full_name", "").strip(), r.get("callsign", "").strip().upper()
        if not name:
            continue
        first, _, last = name.partition(" ")
        titles = _split(r.get("title(s)", ""))
        out.append({
            # The row's stored id (it stays when the callsign changes); a row without one gets what it had before ids were stored.
            "id": r.get("id", "").strip().lower() or derived_id(name, cs),
            "first": first,
            "last": last,
            "callsign": cs or None,
            "email": r.get("email", "").strip() or None,
            "role": ", ".join(titles) or None,
            "officer": _truthy(r.get("is_officer", "")),
            "board": _truthy(r.get("is_board", "")),
            "license_class": r.get("class", "").strip() or None,
            "aliases": _split(r.get("aliases", "")),
            "minutes_editor": _truthy(r.get("minutes_editor", "")),
            "calendar_editor": _truthy(r.get("calendar_editor", "")),
            "status": r.get("status", "").strip() or "Active",
            "phone": r.get("phone", "").strip() or None,
            "address": r.get("address", "").strip() or None,
            "birthday": _month_day(r.get("birthday", "")),
            "share": [x.lower() for x in _split(r.get("share", "")) if x.lower() in SHAREABLE],
        })
    return out


def _iso_date(v: str) -> str | None:
    """Sheets date serial (days since 1899-12-30) or a typed date -> YYYY-MM-DD."""
    import datetime as dt
    v = v.strip()
    if not v:
        return None
    try:
        return (dt.date(1899, 12, 30) + dt.timedelta(days=int(float(v)))).isoformat()
    except ValueError:
        for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
            try:
                return dt.datetime.strptime(v, fmt).date().isoformat()
            except ValueError:
                pass
    return v


def _month_day(v: str) -> str | None:
    """Birthday as MM-DD, or MM for a month only (the year is never kept), from those, a typed date or a Sheets date serial."""
    v = v.strip()
    if re.fullmatch(r"\d{2}-\d{2}", v):
        return v
    if re.fullmatch(r"\d{1,2}", v) and 1 <= int(v) <= 12:
        return f"{int(v):02d}"
    iso = _iso_date(v) if v else None
    return iso[5:] if iso and re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso) else None


def attach_log(members: list[dict], log: list[dict[str, str]]) -> None:
    """Membership Log tab: one row per event (Joined, Left, Silent Key, Callsign Change, ...)."""
    by_cs = {m["callsign"]: m for m in members if m["callsign"]}
    by_name = {m["first"] + " " + m["last"]: m for m in members}
    for e in log:
        m = by_cs.get(e.get("callsign", "").strip().upper()) or by_name.get(e.get("full_name", "").strip())
        if m and e.get("event"):
            m.setdefault("events", []).append(
                {"date": _iso_date(e.get("date", "")), "event": e["event"].strip(), "note": e.get("note", "").strip() or None})
    for m in members:
        joins = [e["date"] for e in m.get("events", []) if e["event"] in ("Joined", "Rejoined") and e["date"]]
        m["member_since"] = max(joins) if joins else None


@roster_locked  # from fetching to writing: a profile saved meanwhile waits, so this can't write over it with an older copy
def sync() -> list[dict]:
    members = to_members(fetch_rows())
    try:
        attach_log(members, fetch_rows("Membership Log"))
    except Exception as e:  # the log is optional  # noqa: BLE001
        print(f"Membership Log not read: {e}")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(members, indent=1))
    tmp.chmod(0o600)
    tmp.replace(CACHE)
    return members


def load_cached() -> list[dict] | None:
    return json.loads(CACHE.read_text()) if CACHE.exists() else None
