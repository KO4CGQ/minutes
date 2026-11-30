"""Every nightly clean-up survives one damaged entry: the good ones are still cleaned up, and the job doesn't crash.
(prefs.purge_removed's is in test_purge_leavers.py.)"""
import json
import os
import time
from pathlib import Path

import pytest

from club_minutes import applications, auth, business, pictures
from club_minutes import club as clubmod
from club_minutes.auth import Auth
from club_minutes.club import Club
from club_minutes.store import Archive

FIX = Path(__file__).parent / "fixtures"
LONG_AGO = 1_000_000


@pytest.fixture
def data(tmp_path, monkeypatch):
    for mod in (clubmod, applications, auth, pictures, business):
        monkeypatch.setattr(mod, "DATA", tmp_path)
    return tmp_path


def test_applications_purge_skips_a_damaged_item(data):
    club = Club(FIX / "test-club.yaml", roster=[])
    good = {"id": "a1", "state": "sent", "expires": LONG_AGO}
    items = ["not an item", {"id": "a2"}, {"id": "a3", "state": "sent"}, {"id": "a4", "state": "candidate", "club": {}},
             {"id": "a5", "state": "turned_down", "ended": "yesterday"}, good]
    (data / "applications.json").write_text(json.dumps({"items": items}))
    assert applications.purge(club, time.time()) == 1
    assert [a["id"] if isinstance(a, dict) else a for a in applications.load()["items"]] == ["not an item", "a2", "a3", "a4", "a5"]


def test_sign_in_prune_goes_on_past_odd_rows(data):
    a = Auth(Club(FIX / "test-club.yaml", roster=[]), data / "auth.sqlite")
    a.db.execute("insert into signins (at, member) values ('soon', 'n0call')")  # text where a time goes
    a.db.execute("insert into signins (at, member) values (?, 'n0call')", (LONG_AGO,))
    a.db.execute("insert into signins (at, member) values (?, 'n0call')", (LONG_AGO + 1,))  # their latest: stays
    a.db.execute("insert into events (at, kind) values ('x', 'bad')")
    a.db.execute("insert into events (at, kind) values (?, 'old')", (LONG_AGO,))
    a.db.execute("insert into links (token_hash, member, created, expires) values ('h', 'n0call', 'x', 'y')")
    a.db.execute("insert into links (token_hash, member, created, expires) values ('h2', 'n0call', ?, ?)", (LONG_AGO, LONG_AGO))
    assert a.prune() >= 3
    assert a.db.execute("select count(*) from events where kind='old'").fetchone()[0] == 0
    assert a.db.execute("select count(*) from links where token_hash='h2'").fetchone()[0] == 0
    assert a.db.execute("select count(*) from signins where at=?", (LONG_AGO,)).fetchone()[0] == 0


ODD_LINES = ["not json at all", "[1, 2]", "7", '{"at": "yesterday"}', '{"at": null}', '{"no": "date"}']


def test_email_log_prune_goes_on_past_odd_lines(data):
    now = int(time.time())
    old, new = json.dumps({"at": LONG_AGO, "x": "old"}), json.dumps({"at": now, "x": "new"})
    (data / "email-log.jsonl").write_text("\n".join([old, *ODD_LINES, new]) + "\n")
    auth.prune_email_log()
    assert (data / "email-log.jsonl").read_text().splitlines() == [new]


def test_old_lines_prune_goes_on_past_odd_lines(data):
    now = int(time.time())
    old, new = json.dumps({"at": LONG_AGO, "x": "old"}), json.dumps({"at": now, "x": "new"})
    (data / "admin-log.jsonl").write_text("\n".join([old, *ODD_LINES, new]) + "\n")
    auth.prune_old_lines("admin-log.jsonl")
    assert (data / "admin-log.jsonl").read_text().splitlines() == [new]


def test_picture_prune_goes_on_past_odd_files(data):
    old = time.time() - 3 * 86400
    (data / "pictures").mkdir()
    (data / "meetings").mkdir()
    names = ["0123456789abcdef", "fedcba9876543210", "aaaaaaaaaaaaaaaa"]  # stray, used, used in a damaged file's folder
    for n in names:
        for suffix in (".jpg", "-s.jpg"):
            (data / "pictures" / (n + suffix)).write_bytes(b"x")
    (data / "pictures" / "junk.txt").write_bytes(b"x")
    (data / "pictures" / "a-folder").mkdir()
    for f in (data / "pictures").iterdir():
        os.utime(f, (old, old))
    (data / "meetings" / "minutes.md").write_text(f"pictures: {names[1]}")
    (data / "meetings" / "damaged.json").write_bytes(b"\xff\xfe not json")
    club = Club(FIX / "test-club.yaml", roster=[])
    business.save(business.load())  # without business.json nothing is deleted
    n = pictures.prune_unused(Archive(data / "meetings", club))
    assert n == 2 and pictures.exists(names[1]) and not (data / "pictures" / "junk.txt").exists()
