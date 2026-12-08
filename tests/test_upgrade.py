"""Automatic data upgrades (upgrade.py): the data folder's version, steps run once at start, the copy taken before
them, and putting it back when the new version doesn't start."""
import json

import pytest

from club_minutes import backup, upgrade


def _rename_key(data):  # a made-up step: business.json's "items" become "entries"
    p = data / "business.json"
    d = json.loads(p.read_text())
    if "items" in d:
        d["entries"] = d.pop("items")
    p.write_text(json.dumps(d))


@pytest.fixture
def steps(monkeypatch):
    monkeypatch.setattr(upgrade, "STEPS", [(2, "business items renamed", _rename_key)])
    monkeypatch.setattr(upgrade, "CURRENT", 2)


def test_new_or_older_folder_is_marked_with_this_version(tmp_path, monkeypatch):
    monkeypatch.setattr(upgrade, "STEPS", [])
    monkeypatch.setattr(upgrade, "CURRENT", 1)
    assert upgrade.version(tmp_path) == 1  # no file: 1.0.0's shape (0.x data is the same)
    assert upgrade.run(tmp_path) == []
    assert (tmp_path / "data-version").read_text() == f"{upgrade.CURRENT}\n"
    assert not (tmp_path / upgrade.COPY).exists()  # nothing to do, nothing copied


def test_step_runs_once_after_a_copy(tmp_path, steps):
    (tmp_path / "business.json").write_text('{"items": [1]}')
    (tmp_path / "backups").mkdir()
    (tmp_path / "backups" / "big.enc").write_text("x")
    assert upgrade.run(tmp_path) == ["business items renamed"]
    assert json.loads((tmp_path / "business.json").read_text()) == {"entries": [1]}
    assert upgrade.version(tmp_path) == 2
    copy = tmp_path / upgrade.COPY
    assert json.loads((copy / "business.json").read_text()) == {"items": [1]} and upgrade.version(copy) == 1
    assert not (copy / "backups").exists()
    assert upgrade.run(tmp_path) == []  # already done


def test_newer_data_stops_the_start(tmp_path):
    (tmp_path / "data-version").write_text("99\n")
    with pytest.raises(RuntimeError, match="newer version"):
        upgrade.run(tmp_path)


def test_undo_works_when_a_step_ran_but_its_data_version_was_never_written(tmp_path, steps, monkeypatch):
    (tmp_path / "business.json").write_text('{"items": [1]}')
    upgrade._set(tmp_path, 1)
    real = upgrade._set

    def full_disk(data, v):
        if data == tmp_path:
            raise OSError(28, "No space left on device")
        real(data, v)
    monkeypatch.setattr(upgrade, "_set", full_disk)
    with pytest.raises(OSError):
        upgrade.run(tmp_path)  # the first step ran; data-version still says 1
    monkeypatch.setattr(upgrade, "_set", real)
    assert upgrade.version(tmp_path) == 1 and (tmp_path / upgrade.STARTED).exists()
    assert upgrade.undo(1, tmp_path) and not (tmp_path / upgrade.STARTED).exists()
    assert json.loads((tmp_path / "business.json").read_text()) == {"items": [1]}


def test_undo_puts_back_the_copy_from_this_update_only(tmp_path, steps):
    (tmp_path / "business.json").write_text('{"items": [1]}')
    upgrade.run(tmp_path)
    (tmp_path / "written-after.json").write_text("{}")
    assert not upgrade.undo(2, tmp_path)  # the update started at 2: the copy (from 1) isn't this update's
    assert upgrade.undo(1, tmp_path)
    assert json.loads((tmp_path / "business.json").read_text()) == {"items": [1]}
    assert upgrade.version(tmp_path) == 1 and not (tmp_path / "written-after.json").exists()
    assert not upgrade.undo(1, tmp_path)  # once: the data is at 1 again



def test_undo_stopped_halfway_runs_again(tmp_path, steps, monkeypatch):
    """Expert sweep (1.1 freeze): a crash (a reboot) in the middle of an undo must not leave the data folder half
    empty with the undo refusing to run again."""
    import shutil
    (tmp_path / "business.json").write_text('{"items": [1]}')
    (tmp_path / "links.json").write_text("[]")
    upgrade.run(tmp_path)
    real = shutil.copytree
    monkeypatch.setattr(shutil, "copytree", lambda *a, **k: (_ for _ in ()).throw(OSError("power cut")))
    with pytest.raises(OSError):
        upgrade.undo(1, tmp_path)  # the copy fails first: the data is as it was, never emptied
    assert (tmp_path / "links.json").exists() and upgrade.version(tmp_path) == upgrade.CURRENT
    monkeypatch.setattr(shutil, "copytree", real)
    assert upgrade.undo(1, tmp_path)
    assert json.loads((tmp_path / "business.json").read_text()) == {"items": [1]} and (tmp_path / "links.json").exists()
    assert upgrade.version(tmp_path) == 1

def test_backups_leave_out_the_copy(tmp_path, steps):
    (tmp_path / "business.json").write_text('{"items": []}')
    upgrade.run(tmp_path)
    import io
    import tarfile
    with tarfile.open(fileobj=io.BytesIO(backup.archive(tmp_path))) as t:
        names = t.getnames()
    assert "business.json" in names and "data-version" in names
    assert not any(n.startswith(upgrade.COPY) for n in names)


def test_step_2_moves_the_editor_ticks_to_roles_json(tmp_path):
    """The roster's minutes_editor / calendar_editor ticks become roles.json; a roles.json already there is kept."""
    grid = [["callsign", "full_name", "minutes_editor", "calendar_editor"],
            ["N0AAAA", "Jane Doe", "TRUE", ""], ["N0BBBB", "John Doe", "FALSE", "TRUE"], ["", "Pat Doe", "", "yes"]]
    (tmp_path / "roster-sheet.json").write_text(json.dumps({"Member Roster": grid}))
    upgrade._roles_file(tmp_path)
    assert json.loads((tmp_path / "roles.json").read_text()) == {"minutes_editor": ["n0aaaa"], "calendar_editor": ["n0bbbb", "pat-doe"]}
    (tmp_path / "roles.json").write_text('{"minutes_editor": [], "calendar_editor": []}')
    upgrade._roles_file(tmp_path)  # run again (stopped part way): roles.json stays as it is
    assert json.loads((tmp_path / "roles.json").read_text()) == {"minutes_editor": [], "calendar_editor": []}
    empty = tmp_path / "new"
    empty.mkdir()
    upgrade._roles_file(empty)  # a new server, no roster yet: nothing written, the roster's ticks are read until Site saves
    assert not (empty / "roles.json").exists()


def test_step_3_marks_1_1_data_so_a_failed_update_puts_the_copy_back(tmp_path):
    """Data & reliability sweep: 1.1 writes what 1.0 misreads, so it's data version 3: the copy from before is kept
    (and put back by data-undo), and 1.0 (which knows up to 2) refuses it instead of misreading it."""
    (tmp_path / "data-version").write_text("2\n")
    (tmp_path / "admins.json").write_text('["n0call"]')
    assert upgrade.run(tmp_path)[0].startswith("1.1.0's data") and upgrade.version(tmp_path) == upgrade.CURRENT
    assert upgrade.version(tmp_path / upgrade.COPY) == 2 and (tmp_path / upgrade.COPY / "admins.json").exists()
    (tmp_path / "admins-suspended.json").write_text('["n0call"]')  # written by 1.1
    assert upgrade.undo(2, tmp_path) and upgrade.version(tmp_path) == 2 and not (tmp_path / "admins-suspended.json").exists()


def test_a_sqlite_file_is_copied_as_a_valid_database_and_put_back(tmp_path, steps):
    import sqlite3
    (tmp_path / "business.json").write_text("{}")
    db = sqlite3.connect(tmp_path / "auth.sqlite")
    db.execute("create table t (x)")
    db.execute("insert into t values (7)")
    db.commit()
    (tmp_path / "auth.sqlite-wal").write_text("junk")
    upgrade.run(tmp_path)
    db.close()
    copy = tmp_path / upgrade.COPY
    assert not (copy / "auth.sqlite-wal").exists()
    assert sqlite3.connect(copy / "auth.sqlite").execute("select x from t").fetchall() == [(7,)]
    (tmp_path / "auth.sqlite").write_text("ruined")
    assert upgrade.undo(1, tmp_path)
    assert sqlite3.connect(tmp_path / "auth.sqlite").execute("select x from t").fetchall() == [(7,)]


def test_step_5_stores_each_members_id_as_it_is_today_and_nothing_else(tmp_path):
    """The roster gets an id column holding exactly the id worked out until now (lowercase callsign, else a name slug);
    a row that has one keeps it; running again changes nothing."""
    grid = [["callsign", "full_name", "email"], ["N0AAAA", "Jane Doe", "jane@example.org"], ["", "John Q. Doe", ""], []]
    (tmp_path / "roster-sheet.json").write_text(json.dumps({"Member Roster": grid, "Membership Log": [["callsign"]]}))
    (tmp_path / "chow.json").write_text('{"order": ["n0aaaa"]}')
    upgrade._v6(tmp_path)
    tabs = json.loads((tmp_path / "roster-sheet.json").read_text())
    assert tabs["Member Roster"][0] == ["callsign", "full_name", "email", "id"] and tabs["Membership Log"] == [["callsign"]]
    assert [r[3] for r in tabs["Member Roster"][1:3]] == ["n0aaaa", "john-q-doe"]
    from club_minutes.roster import _dicts, to_members
    assert [m["id"] for m in to_members(_dicts(tabs["Member Roster"]))] == ["n0aaaa", "john-q-doe"]
    tabs["Member Roster"][1][3] = "m1x2y3"  # an id once stored is never worked out again
    (tmp_path / "roster-sheet.json").write_text(json.dumps(tabs))
    upgrade._v6(tmp_path)
    assert json.loads((tmp_path / "roster-sheet.json").read_text()) == tabs and (tmp_path / "chow.json").read_text() == '{"order": ["n0aaaa"]}'
    upgrade._v6(tmp_path / "empty")  # no roster yet: nothing to do


def test_step_7_turns_deleted_dates_and_no_meeting_entries_into_cancel_records(tmp_path):
    """A skipped date of a meeting series, and a single "No meeting" entry on a meeting date (its title the reason), become
    cancel records; anything else stays; running again changes nothing."""
    from club_minutes import events
    weekly = {"freq": "weekly", "interval": 1, "until": None}
    evs = []
    meet = events.add(evs, "events", {"title": "Club meeting", "start": "2026-11-05T19:30", "end": None, "repeat": weekly}, "x")
    meet["meeting"], meet["skip"] = True, ["2026-11-12"]
    events.add(evs, "events", {"title": "No meeting (Thanksgiving)", "start": "2026-11-26", "end": None}, "x")
    events.add(evs, "events", {"title": "No meeting for the net", "start": "2026-11-27", "end": None}, "x")  # not a meeting date
    other = events.add(evs, "events", {"title": "Fox hunt", "start": "2026-11-14", "end": None, "repeat": weekly}, "x")
    other["skip"] = ["2026-11-21"]  # not a meeting series: stays a skipped date
    (tmp_path / "events.json").write_text(json.dumps({"events": evs}))
    upgrade._v7(tmp_path)
    got = json.loads((tmp_path / "events.json").read_text())["events"]
    assert [e["title"] for e in got] == ["Club meeting", "No meeting for the net", "Fox hunt"]
    assert got[0]["skip"] == [] and got[0]["changes"] == {"2026-11-12": {"cancelled": True, "reason": ""},
                                                          "2026-11-26": {"cancelled": True, "reason": "Thanksgiving"}}
    assert got[2]["skip"] == ["2026-11-21"]
    upgrade._v7(tmp_path)
    assert json.loads((tmp_path / "events.json").read_text())["events"] == got
    upgrade._v7(tmp_path / "empty")  # no calendar yet: nothing to do


def test_step_8_moves_video_meetings_into_the_meet_plugin(tmp_path, monkeypatch):
    """Everything Jitsi had (club.yaml's and Site's settings, own rooms, the app-made secret, the permission) lands in
    plugins/meet.json, the plugin is ticked on, and the update can be undone; a club that never used it is left alone."""
    import stat
    cfg = tmp_path / "club.yaml"
    cfg.write_text("modules: {jitsi: true}\njitsi: {domain: meet.example.org, app_id: club-minutes, room: net}\n")
    monkeypatch.setenv("CLUB_MINUTES_CONFIG", str(cfg))
    data = tmp_path / "data"
    data.mkdir()
    (data / "data-version").write_text("6\n")
    (data / "site-settings.json").write_text(json.dumps({"club": {"name": "Test"}, "modules": {"chow": True, "jitsi": True},
                                                         "jitsi": {"rooms": [{"slug": "board", "name": "Board"}], "adhoc": {"on": True}}}))
    (data / "meet-rooms.json").write_text('{"room:x": {"by": "m1", "at": 1}}')
    (data / "jitsi-secret").write_text("s" * 64 + "\n")
    (data / "roles.json").write_text(json.dumps({"table": {"treasurer": {"perms": ["treasurer", "meet_host"]}, "mine": {"name": "Mine", "perms": ["meet_host"]}}}))
    done = upgrade.run(data)
    assert done[-2].startswith("video meetings moved") and done[-1].startswith("each passkey records")
    plugin = json.loads((data / "plugins" / "meet.json").read_text())
    assert plugin["domain"] == "meet.example.org" and plugin["room"] == "net" and plugin["rooms"] == [{"slug": "board", "name": "Board"}]
    assert plugin["adhoc"] == {"on": True} and plugin["openers"] == {"room:x": {"by": "m1", "at": 1}} and plugin["secret"] == "s" * 64
    assert stat.S_IMODE((data / "plugins" / "meet.json").stat().st_mode) == 0o600
    assert not (data / "meet-rooms.json").exists() and not (data / "jitsi-secret").exists()
    site = json.loads((data / "site-settings.json").read_text())
    assert site == {"club": {"name": "Test"}, "modules": {"chow": True}, "plugins": {"meet": True}}
    table = json.loads((data / "roles.json").read_text())["table"]
    assert table["treasurer"]["perms"] == ["treasurer", "meet.host"] and table["mine"]["perms"] == ["meet.host"]
    assert "meet.host" in table["officer"]["perms"] and "meet.host" in table["minutes_editor"]["perms"] and "lead" in table["officer"]["perms"]  # as shipped, plus it
    upgrade._v8(data)  # again, as after a stop part way: nothing lost
    assert json.loads((data / "plugins" / "meet.json").read_text())["secret"] == "s" * 64
    assert upgrade.undo(6, data) and (data / "jitsi-secret").exists() and not (data / "plugins").exists()  # put back as it was
    fresh = tmp_path / "other"
    fresh.mkdir()
    cfg.write_text("club: {}\n")
    upgrade._v8(fresh)
    assert not (fresh / "plugins").exists() and not (fresh / "roles.json").exists()


def test_the_kept_copy_goes_a_week_after_a_good_update(tmp_path, steps):
    import os
    import time
    (tmp_path / "business.json").write_text('{"items": [1]}')
    upgrade.run(tmp_path)
    copy = tmp_path / upgrade.COPY
    assert not upgrade.forget_copy(tmp_path) and copy.is_dir()  # too soon: an undo may still need it
    week_ago = time.time() - 8 * 86400
    os.utime(copy / "data-version", (week_ago, week_ago))
    (tmp_path / upgrade.STARTED).write_text("1\n")
    assert not upgrade.forget_copy(tmp_path)  # an upgrade under way keeps it
    (tmp_path / upgrade.STARTED).unlink()
    assert upgrade.forget_copy(tmp_path) and not copy.exists()


def test_step_8_rerun_after_a_crash_keeps_what_the_plugin_file_has(tmp_path, monkeypatch):
    cfg = tmp_path / "club.yaml"
    cfg.write_text("jitsi: {domain: old.example.org}\n")
    monkeypatch.setenv("CLUB_MINUTES_CONFIG", str(cfg))
    data = tmp_path / "data"
    data.mkdir()
    (data / "site-settings.json").write_text(json.dumps({"jitsi": {"domain": "meet.example.org"}}))
    upgrade._v8(data)
    # the crash state: the Site file saved without jitsi, but the old files not yet removed
    (data / "site-settings.json").write_text("{}")
    (data / "jitsi-secret").write_text("old-secret\n")
    (data / "meet-rooms.json").write_text('{"room:y": {"by": "m2", "at": 2}}')
    upgrade._v8(data)
    plugin = json.loads((data / "plugins" / "meet.json").read_text())
    assert plugin["domain"] == "meet.example.org"


def test_step_8_keeps_the_rosters_editor_ticks_as_roles(tmp_path, monkeypatch):
    """A 1.2 folder has no roles.json: the roster's ticks are the roles. Step 8 writes roles.json, so it must carry them."""
    cfg = tmp_path / "club.yaml"
    cfg.write_text("jitsi: {domain: meet.example.org}\n")
    monkeypatch.setenv("CLUB_MINUTES_CONFIG", str(cfg))
    data = tmp_path / "data"
    data.mkdir()
    grid = [["callsign", "full_name", "minutes_editor", "calendar_editor"],
            ["N0AAAA", "Jane Doe", "TRUE", ""], ["N0BBBB", "John Doe", "", "TRUE"]]
    (data / "roster-sheet.json").write_text(json.dumps({"Member Roster": grid}))
    upgrade._v8(data)
    roles = json.loads((data / "roles.json").read_text())
    assert roles["minutes_editor"] == ["n0aaaa"] and roles["calendar_editor"] == ["n0bbbb"] and "table" in roles
    upgrade._v8(data)
    assert json.loads((data / "roles.json").read_text()) == roles


def test_step_7_keeps_the_events_files_other_keys(tmp_path):
    (tmp_path / "events.json").write_text(json.dumps({"events": [], "extra": 1}))
    upgrade._v7(tmp_path)
    assert json.loads((tmp_path / "events.json").read_text()) == {"events": [], "extra": 1}
