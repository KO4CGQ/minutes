"""The audit logs (chow, calendar, roster changes, treasurer) are trimmed by age by the daily job, under the log lock."""
import contextlib
import json
import time

from club_minutes import auth, chow, events, profile, treasurer

DAY = 86400


def test_audit_log_trim_drops_old_lines_keeps_new_and_unreadable_and_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DATA", tmp_path)
    p = tmp_path / "chow-log.jsonl"
    old, new = json.dumps({"at": time.time() - 731 * DAY}), json.dumps({"at": time.time() - 729 * DAY})
    p.write_text("\n".join([old, new, "{torn", json.dumps({"x": 1}), json.dumps({"at": "soon"})]) + "\n")
    auth.prune_old_lines("chow-log.jsonl", auth.AUDIT_LOG_DAYS, 0, keep_unreadable=True)
    assert p.read_text().splitlines() == [new, "{torn", json.dumps({"x": 1}), json.dumps({"at": "soon"})]
    assert p.stat().st_mode & 0o777 == 0o600
    # no line cap: many new lines all stay
    p.write_text("".join(new + "\n" for _ in range(auth.LOG_MAX_LINES + 5)))
    auth.prune_old_lines("chow-log.jsonl", auth.AUDIT_LOG_DAYS, 0, keep_unreadable=True)
    assert len(p.read_text().splitlines()) == auth.LOG_MAX_LINES + 5


def test_every_audit_log_append_takes_the_log_lock(tmp_path, monkeypatch):
    """The trim rewrites the file under auth._log_locked; an append outside it could be lost."""
    held = []

    @contextlib.contextmanager
    def locked():
        held.append(1)
        yield
    monkeypatch.setattr(auth, "_log_locked", locked)
    for mod in (chow, events, profile, treasurer):
        monkeypatch.setattr(mod, "DATA", tmp_path)
    chow._log("add", "n0call")
    treasurer._log("add", "n0call")
    events.log("n0call", "add", {"cal": "events", "title": "T", "start": "2026-01-01"})
    profile._append({"id": "a", "at": int(time.time()), "member": "n0call"})
    assert len(held) == 4
    assert all(len((tmp_path / n).read_text().splitlines()) == 1
               for n in ("chow-log.jsonl", "treasurer-log.jsonl", "calendar-log.jsonl", "profile-changes.jsonl"))
