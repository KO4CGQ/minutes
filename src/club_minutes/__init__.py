import argparse
import json
import os
from pathlib import Path

RESTART = "Restart the web service (systemctl restart club-minutes) so it shows the change."  # it keeps minutes in memory


def dt_date(s: str):
    import datetime as dt
    return dt.date.fromisoformat(s)


def main() -> None:
    ap = argparse.ArgumentParser(prog="club-minutes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="import historical minutes (PDFs + *CORRECTED*.txt) into the archive")
    imp.add_argument("src", type=Path)
    ic = sub.add_parser("import-correction", help="imported minutes corrected later: the original PDF stays version 1, this PDF becomes version 2 (no notice)")
    ic.add_argument("date", help="YYYY-MM-DD")
    ic.add_argument("pdf", type=Path, help="the corrected minutes, as a PDF")
    ic.add_argument("--by", required=True, help="callsign of who corrected them (e.g. the Secretary)")
    ic.add_argument("--reason", required=True, help="a line members see with the minutes")
    ic.add_argument("--on", type=dt_date, help="YYYY-MM-DD they were really corrected (the footer's date); default today")
    sub.add_parser("roster", help="rebuild the roster cache (roster.json) from the roster (roster-sheet.json)")
    lk = sub.add_parser("login-link", help="print a one-time sign-in link for a member (admin recovery)")
    lk.add_argument("who", help="callsign, member id, or the member's email")
    lk.add_argument("--base-url", help="defaults to https://<auth.rp_id>")
    fm = sub.add_parser("first-member", help="a new club, once: start the roster with its first member (an admin) and print their sign-in link")
    fm.add_argument("callsign", nargs="?", default="", help="optional (none for a club that isn't amateur radio)")
    fm.add_argument("--first", required=True)
    fm.add_argument("--last", required=True)
    fm.add_argument("--email", required=True, help="their sign-in links go here")
    fm.add_argument("--class", dest="license_class", default="", help="license class: Technician, General or \"Amateur Extra\" (optional)")
    fm.add_argument("--base-url", help="defaults to https://<auth.rp_id>")
    rn = sub.add_parser("rename-id", help="finish a callsign change that stopped partway (the log says so): with the service stopped")
    rn.add_argument("old", help="the old id: the old callsign in lowercase")
    rn.add_argument("new", help="the new id")
    rm = sub.add_parser("delete-meeting", help="delete one meeting's minutes, e.g. after a test (restart the service afterwards)")
    rm.add_argument("date", help="YYYY-MM-DD")
    ci = sub.add_parser("chow-import", help="one-time import of the Secretary's chow .xlsx (prints it; --write saves)")
    ci.add_argument("xlsx", type=Path)
    ci.add_argument("--order", required=True, help="rotation order: surnames, comma-separated")
    ci.add_argument("--next", help="who the rotation continues with (surname)")
    ci.add_argument("--year", type=int, default=2026, help="year for dates written like 5-Mar")
    ci.add_argument("--write", action="store_true", help="save it (refuses if a chow schedule already exists)")
    rem = sub.add_parser("reminders", help="daily: business item and chow reminders, and the meeting-day email")
    rem.add_argument("--dry-run", action="store_true", help="print what would be sent; send and record nothing")
    sub.add_parser("webhooks", help="every minute: send the event webhooks that are due (and retry failed ones)")
    sub.add_parser("auto-update", help="nightly: install a newer release that needs no steps by hand, after a backup (if turned on)")
    bk = sub.add_parser("backup", help="an encrypted backup of the data folder, checked, kept and sent off the server")
    bk.add_argument("--if-due", action="store_true", help="only if the schedule on the Backups page says one is due (the hourly timer)")
    rs = sub.add_parser("restore", help="unpack a backup into an empty folder (asks for the passphrase)")
    rs.add_argument("file", type=Path)
    rs.add_argument("dest", type=Path)
    un = sub.add_parser("data-undo", help="put back the data folder's copy from before an upgrade (update.sh, when the new version didn't start)")
    un.add_argument("was", type=int, help="the data version before the update")
    sub.add_parser("plugins-check", help="update.sh: turn off a plugin that has no release for this version, or make the update wait for it")
    srv = sub.add_parser("serve", help="run the web UI")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)
    srv.add_argument("--reload", action="store_true")
    a = ap.parse_args()
    from . import upgrade
    if a.cmd == "data-undo":
        print("Put back the data from before the upgrade." if upgrade.undo(a.was) else "No upgrade to undo.")
        return
    if a.cmd == "plugins-check":  # before the data upgrade: the version before is still running on that data
        from . import plugins
        raise SystemExit(plugins.check())
    if a.cmd not in ("restore", "webhooks"):  # webhooks only reads the queue and settings: deliver() checks the version
        for what in upgrade.run():  # every command sees the data in this version's shape
            print(f"Data upgraded: {what}")

    if a.cmd == "import":
        from .importer import import_archive
        ms = import_archive(a.src)
        print(f"imported {len(ms)} meetings. {RESTART}")
    elif a.cmd == "import-correction":
        import datetime as dt

        from .importer import import_correction
        from .store import Archive
        try:
            m = import_correction(Archive(), dt.date.fromisoformat(a.date), a.pdf, a.by.lower(), a.reason, a.on)
        except ValueError as e:
            raise SystemExit(str(e)) from None
        print(f"{m.slug}: now version {m.version}. {RESTART}")
    elif a.cmd == "backup":
        from . import backup
        from .club import Club
        if a.if_due and not backup.due():
            return
        club = Club()
        st = backup.run(club, f"https://{club.auth.get('rp_id', 'localhost')}")
        print(json.dumps(st))
        if not st.get("ok"):
            raise SystemExit(1)
    elif a.cmd == "restore":
        import getpass

        from . import backup
        n = backup.restore(a.file, os.environ.get("CLUB_MINUTES_BACKUP_PASSPHRASE") or getpass.getpass("Passphrase: "), a.dest)
        print(f"Restored {n} files into {a.dest}. Stop the app, move them into the data folder (chown minutes), start it.")
    elif a.cmd == "roster":
        from .roster import sync
        ms = sync()
        print(f"synced {len(ms)} members, {sum(m['officer'] for m in ms)} officers")
    elif a.cmd == "login-link":
        from .auth import Auth
        from .club import Club
        auth = Auth(Club())
        mid = auth.club.resolve(a.who) or auth.member_by_email(a.who)
        if not mid or not auth.is_active(mid):
            raise SystemExit(f"No active member matches {a.who!r}")
        print(f"Sign-in link for {auth.club.name(mid)} (one use, 15 minutes):")
        print(auth.create_link(mid, base_url=a.base_url))
    elif a.cmd == "first-member":
        from . import membership, roster
        from .auth import Auth
        from .club import Club
        sheet = roster.Sheet(roster._local())
        if sheet.path.exists():  # never over a roster: a missing one on a running club means restore, not start again
            raise SystemExit(f"There's already a roster ({sheet.path}). Add members in the app: Roster → Add a member.")
        if not a.email:
            raise SystemExit("--email is needed: sign-in links go there.")
        club = Club()
        sheet.save({"Member Roster": [roster.HEADER], "Membership Log": [roster.LOG_HEADER]})
        try:
            mid = membership.add_member(club, {"callsign": a.callsign, "first": a.first, "last": a.last, "email": a.email,
                                               "license_class": a.license_class}, by="first-member", admin_ok=True)
        except Exception as e:  # noqa: BLE001
            sheet.path.unlink(missing_ok=True)  # as if never run: fix the details and run it again
            raise SystemExit(str(e)) if isinstance(e, ValueError) else e
        print(f"Started the roster with {club.name(mid)} ({club.members[mid].callsign or mid}).")
        if not club.is_admin(mid):
            print(f"Note: {club.members[mid].callsign or mid} isn't under admins: in club.yaml, so they can't turn on admin mode yet. "
                  "Add it there, then restart the app.")
        print("Their sign-in link (one use, 15 minutes), then add a passkey and the other members in the app:")
        print(Auth(club).create_link(mid, base_url=a.base_url))
    elif a.cmd == "rename-id":
        from .callsign import rename_id
        print(f"Renamed {a.old} to {a.new}: {rename_id(a.old.lower(), a.new.lower())}. Start the service again.")
    elif a.cmd == "delete-meeting":
        import datetime as dt
        import shutil

        from .club import MEETINGS
        d = MEETINGS / dt.date.fromisoformat(a.date).isoformat()
        if not (d / "minutes.md").exists():
            raise SystemExit(f"No minutes for {a.date}")
        shutil.rmtree(d)
        from . import business
        s = business.load()
        if n := business.forget_meeting(s, d.name):
            print(f"Removed {n} business item(s) added at that meeting.")
        business.save(s)
        print(f"Deleted {d}. {RESTART}")
    elif a.cmd == "webhooks":
        from . import webhooks
        webhooks.deliver()
    elif a.cmd == "reminders":
        import datetime as dt

        from . import auth, business, prefs
        from .club import Club
        club = Club()
        url = f"https://{club.auth.get('rp_id')}"
        today = dt.date.today()
        if not a.dry_run:
            try:
                from . import recovery
                if recovery.tick(club, url):
                    print("recovered admin access (recovery.py)")
            except Exception as e:  # noqa: BLE001
                print(f"couldn't check the admin recovery: {e}")
            from .auth import Auth
            try:  # each housekeeping step on its own: one failing never stops the reminders below
                if n := Auth(club).prune():
                    print(f"pruned {n} old sign-in records")
            except Exception as e:  # noqa: BLE001
                print(f"couldn't prune the sign-in records: {e}")
            try:
                auth.prune_email_log()  # a quiet site sends no email to trigger it
            except Exception as e:  # noqa: BLE001
                print(f"couldn't prune the Email log: {e}")
            for name in ("admin-log.jsonl", "api-log.jsonl", "plugin-calls.jsonl"):
                try:
                    auth.prune_old_lines(name)
                except Exception as e:  # noqa: BLE001
                    print(f"couldn't prune {name}: {e}")
            years = club.treasurer_log_years  # a number, or "forever"
            for name, days in (("chow-log.jsonl", auth.AUDIT_LOG_DAYS), ("calendar-log.jsonl", auth.AUDIT_LOG_DAYS),
                               ("profile-changes.jsonl", auth.AUDIT_LOG_DAYS),
                               ("treasurer-log.jsonl", None if years == "forever" else years * 365)):
                try:
                    if days:  # age only, no line cap; a line with no readable time stays
                        auth.prune_old_lines(name, days, 0, keep_unreadable=True)
                except Exception as e:  # noqa: BLE001
                    print(f"couldn't prune {name}: {e}")
            try:
                from . import plugins
                if n := plugins.drop_stale_temp_files():
                    print(f"deleted {n} leftover add-on temp file(s)")
            except Exception as e:  # noqa: BLE001
                print(f"couldn't clear the add-on temp files: {e}")
            try:
                n, purged = prefs.purge_removed()
                if n:
                    print(f"dropped the settings and sign-ins of {n} member(s) now Inactive, a Silent Key or off the roster")
                if purged:
                    print(f"deleted the personal details of {purged} member(s) who left {prefs.PURGE_DAYS} days ago")
            except Exception as e:  # noqa: BLE001
                print(f"couldn't drop the settings of members who left: {e}")
            try:
                from . import applications, papers
                if n := applications.purge(club):
                    print(f"deleted or trimmed {n} old membership application(s)")
                papers.daily(club)
            except Exception as e:  # noqa: BLE001
                print(f"couldn't purge old membership applications: {e}")
            try:
                if upgrade.forget_copy():
                    print("deleted the copy of the data kept from before the last update (a week old)")
            except Exception as e:  # noqa: BLE001
                print(f"couldn't delete the copy kept from before the last update: {e}")
            try:
                from . import pictures
                from .store import Archive
                if n := pictures.prune_unused(Archive(club=club)):
                    print(f"deleted {n} picture(s) nothing uses any more")
            except Exception as e:  # noqa: BLE001
                print(f"couldn't prune the pictures: {e}")
            try:  # minutes and corrected-minutes emails that failed or never went (a restart mid-send)
                from . import console, corrections, pdf
                from .store import Archive
                archive = Archive(club=club)
                for note in console.drop_old_pending(archive):
                    print(f"dropped the unsent-email note {note} (over {console.PENDING_DAYS} days old)")
                if n := corrections.retry_pending(archive, lambda m: pdf.kept(archive, m, club.auth.get("rp_id"))):
                    print(f"sent {n} minutes email(s) again")
            except Exception as e:  # the reminders below still go  # noqa: BLE001
                print(f"couldn't retry the minutes emails: {e}")
        with business.locked():
            s = business.load()
            due = business.due_reminders(s, today, int(club.info.get("remind_days_before", 3)))
            for mid, items in due.items():
                m = club.members.get(mid)
                if not m or not m.email or m.status.lower() in ("inactive", "silent key") or prefs.wants(mid, "business") != "now":
                    continue
                subject, body = business.reminder_email(club, mid, items, today, url)
                if a.dry_run:
                    print(f"--- to {m.name} <{m.email}>: {subject}\n{body}\n")
                    continue
                try:
                    auth.send_email(m.email, subject, body, only_to=club.email_only_to())
                except Exception as e:  # one bad address shouldn't stop the others  # noqa: BLE001
                    print(f"couldn't email {m.name}: {e}")
                    continue
                business.mark_reminded(items)
                print(f"reminded {m.name} about {len(items)} item(s)")
            if not a.dry_run:
                business.save(s)
        # members who just reached the arrears line, to the Treasurer and the Board (when the Treasurer turned alerts on)
        from . import treasurer
        with treasurer.locked():
            ts = treasurer.load()
            alert = treasurer.arrears_alert(club, ts, today)
            if alert and a.dry_run:
                print(f"--- to {', '.join(alert[0])}: {alert[1]}\n{alert[2]}\n")
            elif alert:
                try:
                    auth.send_email(alert[0], alert[1], alert[2], only_to=club.email_only_to())
                    treasurer.save(ts)  # only once it went: a failed send tries again tomorrow
                    print(alert[1])
                except Exception as e:  # noqa: BLE001
                    print(f"couldn't send the dues alert: {e}")
        # chow reminders and the meeting-day email, each sent once even if this runs twice
        from .club import MEETINGS
        from .store import Archive
        extra = prefs.chow_reminders(club, today, url) + prefs.digest(club, Archive(MEETINGS, club), today, url) + prefs.purge_list(club, today, url)
        new, sent = prefs.unsent([k for _, k, _, _ in extra]), []
        for mid, key, subject, body in extra:
            if key not in new:
                continue
            m = club.members[mid]
            if a.dry_run:
                print(f"--- to {m.name} <{m.email}>: {subject}\n{body}\n")
                continue
            try:
                auth.send_email(m.email, subject, body, only_to=club.email_only_to())
            except Exception as e:  # one bad address shouldn't stop the others  # noqa: BLE001
                print(f"couldn't email {m.name}: {e}")
                continue
            sent.append(key)
            print(f"{key.split(':')[0]} to {m.name}")
        if sent:
            prefs.mark_sent(sent, today)
        if not due and not new:
            print("nothing to remind")
    elif a.cmd == "auto-update":
        from . import updates
        from .club import Club
        club = Club()
        print(updates.auto(club, f"https://{club.auth.get('rp_id', 'localhost')}"))
    elif a.cmd == "chow-import":
        from . import chow
        from .club import Club
        club = Club()
        s, problems = chow.import_xlsx(club, a.xlsx, [x.strip() for x in a.order.split(",")], "import", a.year)
        if a.next:
            s["next"] = chow.match_name(club, a.next) or problems.append(f"--next: no member matches {a.next!r}")
        for d, x in sorted(s["nights"].items()):
            print(d, club.name(x["member"]) if x["member"] else f"no chow ({x.get('note') or ''})")
        print("Rotation:", ", ".join(club.name(m) for m in s["order"]))
        print("Next up:", club.name(chow.next_up(club, s)))
        print("Not in the rotation yet:", ", ".join(club.name(m) for m in s["pending"]) or "nobody")
        for p in problems:
            print("CHECK:", p)
        if a.write:
            if chow._path().exists():
                raise SystemExit(f"{chow._path()} already exists; not overwriting it.")
            chow.save(s)
            chow._log("import", "import", file=a.xlsx.name, nights=len(s["nights"]))
            print(f"Saved {len(s['nights'])} nights to {chow._path()}")
    elif a.cmd == "serve":
        import uvicorn
        # the app itself decides which proxies to believe (proxies.py)
        uvicorn.run("club_minutes.web:app", host=a.host, port=a.port, reload=a.reload, proxy_headers=False)
