"""Checks over the source itself, for kinds of bug that reviews found: data files that miss a rename-id, writes
that can leave half a file, and SQL that breaks when a table gains a column."""
import re
from pathlib import Path

from club_minutes import callsign

SRC = sorted((Path(__file__).parents[1] / "src" / "club_minutes").glob("*.py"))

# JSON files in the data folder that `club-minutes rename-id` (callsign.STATE_FILES; a callsign change no longer renames) doesn't rewrite, and why.
NO_MEMBER_IDS = {
    "webhook-queue.json": "events waiting to be sent: dates, titles, links, never a member",
    "webhook-failure.json": "the last failed event's kind, time and error",
    "webhook-sent.json": "the last event sent: its kind and time",
    "backup-status.json": "when the last backup ran",
    "branding.json": "the club's look",
    "limits.json": "the upload limit",
    "links.json": "the club's links",
    "reminders-sent.json": "keys of reminders already sent (an id inside only stops a repeat; dropped after 60 days)",
    "roster.json": "the roster cache: rebuilt from the sheet (it holds the ids, which a callsign change keeps)",
    "roster-sheet.json": "the sheet itself: its id column keeps each id when a callsign changes",
    "preview-sheet.json": "the preview's sheet, as roster-sheet.json",
    "site-settings.json": "club-wide settings",
    "stage-sync-status.json": "when stage last synced",
    "update-check.json": "the latest release on GitHub",
    "update-check-next.json": "the next branch's latest commit on GitHub",
    "update-request.json": "an update asked for (a member id is the asker, gone once it runs)",
    "update-running.json": "that request while the updater runs it",
    "update-settings.json": "update times",
    "meet-rooms.json": "1.3's upgrade only: moved into the meet plugin's file, then deleted",
}


def test_every_data_file_with_member_ids_follows_a_callsign_change():
    """A file of member ids left out of callsign.STATE_FILES keeps the old callsign (a suspension lifted by a rename)."""
    pattern = r'\b[Dd][Aa][Tt][Aa] / "([\w.-]+\.json)"|\b_(?:read|write|path)\("([\w.-]+\.json)"'  # prefs.py: _path("...")
    found = {m for p in SRC for g in re.findall(pattern, p.read_text()) for m in g if m}
    assert found - set(callsign.STATE_FILES) - set(NO_MEMBER_IDS) == set(), "add to callsign.STATE_FILES, or to NO_MEMBER_IDS with a reason"
    assert not set(callsign.STATE_FILES) & set(NO_MEMBER_IDS)


# Writes that aren't a temporary file then .replace(), by (source file, the data file written): locks and markers have
# nothing to tear; the rest are "not atomic yet". A write whose target the scan can't name is keyed by its expression.
NOT_ATOMIC = {
    ("applications.py", "applications.lock"): "a lock",
    ("auth.py", "email-log.lock"): "a lock",
    ("business.py", "business.lock"): "a lock",
    ("calview.py", "calendar-feeds.lock"): "a lock",
    ("club.py", "roster.lock"): "a lock",
    ("events.py", "events.lock"): "a lock",
    ("prefs.py", "prefs.lock"): "a lock",
    ("recovery.py", "recovery.lock"): "a lock",
    ("treasurer.py", "treasurer.lock"): "a lock",
    ("updates.py", "update-settings.lock"): "a lock",
    ("upgrade.py", "upgrade.lock"): "a lock",
    ("corrections.py", ".send.lock"): "a lock",
    ("webhooks.py", "clubmod.DATA / name"): "webhook-queue.lock, webhook-send.lock: empty lock files",
    ("events.py", "events-meeting-added"): "a marker file",
    ("upgrade.py", "upgrade-started"): "a marker file (only that it exists counts; written after the copy is whole)",
    ("web.py", "stage-sync-request"): "a request file the sync timer reads",
    ("web.py", "stage-sync-paused"): "the stage sync's pause marker",
    ("console.py", "opened"): "when the console opened the meeting: one number, written once",
    ("console.py", "state_path(archive, slug)"): "a console's saved state",
    ("testing.py", "club.yaml"): "a throwaway club.yaml for plugins' tests, in a temp folder",
}
DATA_NAME = re.compile(r'["\']([\w.-]+\.(?:jsonl?|sqlite|lock|md|txt|yaml)|webhook-secret|upgrade-started|events-meeting-added|'
                       r'stage-sync-\w+|pdf-credit-from|data-version|plugins)["\']')


def _write_sites():
    """(file, line, target, atomic) for each place the app writes a file whole: .write_text/.write_bytes, open(…, "w"),
    os.fdopen(os.open(…), "w") and NamedTemporaryFile. Appends ("a") are fine and aren't looked at. `target` is the data
    file named nearest before the write in its function (constants resolved), else the expression written to."""
    for p in SRC:
        if p.name == "atomic.py":  # the atomic writer itself
            continue
        text = p.read_text()
        consts = dict(re.findall(r'^([A-Z_]+) = "([\w.-]+)"', text, re.MULTILINE))
        lines = text.splitlines()
        for i, line in enumerate(lines):
            code = line.split("  #")[0]
            if m := re.search(r"(\S.*?)\.write_(?:text|bytes)\(", code):
                what = m.group(1).removeprefix("with ").strip()
            elif m := re.search(r'fdopen\(os\.open\(([^,]+),.*"wb?"\)', code) or re.search(r'\bopen\(([^)]*), "wb?"\)', code):
                what = m.group(1).strip()
            elif "NamedTemporaryFile(" in code:
                what = "tmp"
            else:
                continue
            start = next((j for j in range(i, -1, -1) if re.match(r"\s*(?:async )?def ", lines[j])), 0)
            body = "\n".join(lines[start:i + 1])
            for const, value in consts.items():
                body = re.sub(rf"\b{const}\b", f'"{value}"', body)
            names = DATA_NAME.findall(body)
            atomic = "tmp" in what.lower() and ".replace(" in "\n".join(lines[i + 1:i + 7])
            yield p.name, i + 1, (names[-1] if names else what), atomic


def test_every_data_file_write_is_atomic_or_listed():
    """A crash mid-write leaves half a file: write to a .tmp path and .replace() it (or use atomic.write), or be on
    NOT_ATOMIC, by the file written, with a reason."""
    sites = list(_write_sites())
    bad = [f"{f}:{n} {target}" for f, n, target, atomic in sites if not atomic and (f, target) not in NOT_ATOMIC]
    assert not bad, bad
    listed = {(f, t) for f, _, t, atomic in sites if not atomic}
    assert set(NOT_ATOMIC) <= listed, f"{set(NOT_ATOMIC) - listed}: no longer written like that, drop them from NOT_ATOMIC"
    # the scan reaches the kinds of write it once missed: a secret, a marker, add-on files (NamedTemporaryFile: plugins.py), logs rewritten
    seen = {(f, t) for f, _, t, _ in sites}
    assert {("webhooks.py", "webhook-secret"), ("upgrade.py", "upgrade-started"), ("plugins.py", "tmp")} <= seen, seen
    assert any(f == "auth.py" and atomic for f, _, _, atomic in sites), "the email log's rewrite (a .jsonl)"


# Append-only logs the daily job doesn't trim, and why.
NOT_TRIMMED = {
    "chow-log.jsonl": "an audit trail of the chow list, one line per human change: kept",
    "treasurer-log.jsonl": "an audit trail of the money records, one line per human change: kept",
    "calendar-log.jsonl": "an audit trail of calendar edits, one line per human change: kept",
    "profile-changes.jsonl": "the roster's change log: a leaver's lines go with prefs.purge_removed, the rest are kept",
    "preview-outbox.jsonl": "a preview server's emails only (never a live site)",
}


def test_every_growing_log_is_trimmed_by_the_daily_job():
    """Every .jsonl log the app appends to is trimmed by the daily job (__init__.py), or is on NOT_TRIMMED with a reason."""
    logs = {m for p in SRC for m in re.findall(r'"([\w-]+\.jsonl)"', p.read_text())}
    daily = (SRC[0].parent / "__init__.py").read_text()
    trimmed = set(re.findall(r'"([\w-]+\.jsonl)"', daily))  # the prune_old_lines tuple
    if "auth.prune_email_log()" in daily:
        trimmed.add("email-log.jsonl")
    left = logs - trimmed - set(NOT_TRIMMED)
    assert not left, f"{sorted(left)} grow forever: trim in the daily job (auth.prune_old_lines), or add to NOT_TRIMMED with a reason"
    assert not set(NOT_TRIMMED) & trimmed, "trimmed after all: drop it from NOT_TRIMMED"


# What backup.py does with each name the app writes under the data folder. A new name fails the test until it's listed.
BACKED_UP = {
    "admin-log.jsonl": "who did what as admin", "api-log.jsonl": "API calls", "plugin-calls.jsonl": "add-on calls",
    "calendar-log.jsonl": "calendar edits", "chow-log.jsonl": "chow changes", "treasurer-log.jsonl": "treasurer changes",
    "profile-changes.jsonl": "roster changes", "email-log.jsonl": "the Email log", "preview-outbox.jsonl": "a preview's emails",
    "auth.sqlite": "sign-ins: copied with SQLite's backup API",
    "admins.json": "settings", "admins-suspended.json": "settings", "applications.json": "membership applications", "applications": "their kept PDFs",
    "ask-about.json": "members' settings", "branding.json": "the club's look", "business.json": "business items",
    "calendar-feeds.json": "feed links", "chow.json": "the chow list", "email-prefs.json": "members' email choices",
    "events.json": "club calendars", "limits.json": "upload limit", "links.json": "the club's links",
    "preview-sheet.json": "a preview's sheet", "purge-hold.json": "the leavers' hold", "recovery.json": "admin recovery state",
    "reminders-sent.json": "reminders already sent", "removed.json": "the leavers' clocks", "roles.json": "roles",
    "roster-sheet.json": "the sheet itself", "roster.json": "the roster cache", "settings.json": "members' settings",
    "site-settings.json": "club-wide settings", "treasurer.json": "the money records", "update-settings.json": "update times",
    "update-status.json": "the updater's last result (a restored one only shows an old status)",
    "stage-sync-status.json": "when stage last synced", "backup-status.json": "when the last backup ran",
    "webhook-sent.json": "the last event sent", "webhook-secret": "the webhooks' signing secret: needed after a restore",
    "bylaws.md": "the club's bylaws", "pdf-credit-from": "the first day the PDF credit was added",
    "data-version": "which shape the files are in: a restore must bring it", "events-meeting-added": "a marker",
    "upgrade-started": "a marker only there during an upgrade; without before-upgrade/ a restored one is ignored",
    "stage-sync-request": "a stage-only marker", "stage-sync-paused": "a stage-only marker",
    "jitsi-secret": "1.2's file, deleted by an upgrade step", "meet-rooms.json": "1.2's file, deleted by an upgrade step",
    ".undo-new": "folders only there during an undo", ".undo-old": "folders only there during an undo",
    "avatars": "pictures", "branding": "the club's logos", "pictures": "pictures", "plugins": "add-ons' own data",
    "meetings": "the minutes",
}
LEFT_OUT = {
    "backup-settings.json": "holds the S3 secret: re-enter it after a restore",
    "update-request.json": "a restore must not start an update", "update-running.json": "a restore must not leave an update running",
    "update-check.json": "a cache of GitHub", "update-check-next.json": "a cache of GitHub",
    "webhook-queue.json": "a restore must never replay events already sent",
    "webhook-failure.json": "a restore must never replay events already sent",
    "backups": "the backups themselves", "before-upgrade": "a copy of the data taken before an upgrade",
}
# Names in the source that aren't files at the top of the data folder.
NOT_IN_DATA = {"console.json", "emailed.json", "simple_icons.json", "google-service-account.json", "meet.json"}
FOLDERS = {"avatars", "branding", "pictures", "plugins", "meetings", "backups", "before-upgrade", ".undo-new", ".undo-old"}


def _data_file_names() -> set[str]:
    pats = [r'\b[Dd][Aa][Tt][Aa] / "([\w.-]+)"', r'\b_(?:read|write|path)\("([\w.-]+)"', r'"([\w-]+\.(?:jsonl?|sqlite))"',
            r'^(?:STARTED|COPY|SETTINGS|[A-Z_]*LOG) = "([\w.-]+)"', r'DATA / \("([\w.-]+)" if', r'"(webhook-secret)"']
    found = {m for p in SRC for pat in pats for m in re.findall(pat, p.read_text(), re.MULTILINE)}
    return {n for n in found if not n.endswith((".lock", ".tmp"))} - NOT_IN_DATA  # those endings are skipped by backup.py


def test_every_data_file_is_backed_up_or_left_out_on_purpose(tmp_path):
    """backup.py copies the whole data folder except what it skips: every name the app writes there is in BACKED_UP or
    LEFT_OUT, and each is really copied or skipped as listed."""
    import sqlite3
    import tarfile

    from club_minutes import backup
    new = _data_file_names() - set(BACKED_UP) - set(LEFT_OUT)
    assert not new, f"{sorted(new)}: decide whether backup.py should copy them, and list each in BACKED_UP or LEFT_OUT with a reason"
    assert not set(BACKED_UP) & set(LEFT_OUT)
    data = tmp_path / "data"
    data.mkdir()
    for n in [*BACKED_UP, *LEFT_OUT]:
        if n in FOLDERS:
            (data / n).mkdir()
            (data / n / "x").write_text("x")
        elif n.endswith(".sqlite"):
            sqlite3.connect(data / n).close()
        else:
            (data / n).write_text("x")
    out = tmp_path / "b.tar.gz"
    with open(out, "wb") as f:
        backup.archive_to(f, data)
    with tarfile.open(out) as t:
        top = {name.split("/")[0] for name in t.getnames()}
    assert {n for n in BACKED_UP if n not in top} == set(), "listed BACKED_UP but backup.py skips it"
    assert top & set(LEFT_OUT) == set(), "listed LEFT_OUT but backup.py copies it"


# A fixed temp-file name (two writers would share it) is fine only under a lock that holds across processes (the website
# and the daily jobs): (file, function) -> that lock. Everything else uses atomic.write (a unique name), or a pid/random name.
FIXED_TMP_UNDER_LOCK = {
    ("applications.py", "edit"): "applications.lock (flock, held around the read and this write)",
    ("calview.py", "_feeds"): "calendar-feeds.lock (flock, held around the read and this write)",
    ("upgrade.py", "_roles_file"): "upgrade.lock (flock held by run() across all the steps)",
    ("upgrade.py", "_v5"): "upgrade.lock (flock held by run() across all the steps)",
    ("upgrade.py", "_save"): "upgrade.lock (flock held by run() across all the steps)",
    ("upgrade.py", "_set"): "upgrade.lock (flock held by run() and undo())",
}


def test_a_fixed_temp_file_name_is_only_used_under_a_lock():
    """`x.with_suffix(".tmp")` and the like name one temp file for every writer: a second writer truncates the first's
    half-written file, which the first then renames into place. Use atomic.write, or list the (file, function) with its lock."""
    bad, seen = [], set()
    for p in SRC:
        fn = ""
        for i, line in enumerate(p.read_text().splitlines(), 1):
            if m := re.match(r"\s*(?:async )?def (\w+)", line):
                fn = m.group(1)
            code = line.split("#")[0]
            if re.search(r'\.tmp["\')]|with_suffix\(', code) and "tmp" in code and "=" in code and not re.search(
                    r"getpid|token_hex|get_ident|NamedTemporaryFile|mkstemp|SKIP_SUFFIXES|glob|\.stem", code):
                seen.add((p.name, fn))
                if (p.name, fn) not in FIXED_TMP_UNDER_LOCK:
                    bad.append(f"{p.name}:{i} {fn}")
    assert not bad, f"{bad}: write with atomic.write(), or list (file, function) in FIXED_TMP_UNDER_LOCK with its cross-process lock"
    assert set(FIXED_TMP_UNDER_LOCK) <= seen, f"{set(FIXED_TMP_UNDER_LOCK) - seen}: no longer a fixed temp name, drop it from the list"


def test_atomic_write_keeps_its_mode_and_leaves_no_temp_file(tmp_path):
    from club_minutes import atomic
    (tmp_path / "w").mkdir()
    p = tmp_path / "w" / "x.json"
    atomic.write(p, "one", 0o600)
    atomic.write(p, "two", 0o600)
    assert p.read_text() == "two" and (p.stat().st_mode & 0o777) == 0o600
    assert [f.name for f in p.parent.iterdir()] == ["x.json"]


def test_every_sql_insert_names_its_columns():
    """`insert into t values (...)` breaks when a new release adds a column to t: name the columns."""
    bad = [p.name for p in SRC if re.search(r"insert\s+(?:or\s+\w+\s+)?into\s+\w+\s+values", p.read_text(), re.IGNORECASE)]
    assert not bad, bad
