import datetime as dt
from pathlib import Path

from club_minutes import business, chow, console, events, prefs
from club_minutes.club import Club
from club_minutes.meeting import Item, Meeting
from club_minutes.store import Archive

FIX = Path(__file__).parent / "fixtures"
THU = dt.date(2026, 11, 12)
URL = "https://minutes.example.org"


def club():
    return Club(FIX / "test-club.yaml", roster=[
        {"id": "n0aaaa", "first": "Amy", "last": "Appleseed", "email": "amy@example.org"},
        {"id": "n0bbbb", "first": "Bob", "last": "Bloggs", "email": "bob@example.org"},
        {"id": "n0cccc", "first": "Cal", "last": "Customer", "email": "cal@example.org", "status": "Silent Key"}])


def test_defaults_and_validation():
    assert prefs.get("n0aaaa") == {"digest": "on", "meetings": "on", "minutes": "pdf", "business": "now", "roster": "now", "chowlist": "pdf", "chow_days": [3]}
    p = prefs.save("n0aaaa", {"minutes": "link", "business": "nonsense", "roster": "on", "evil": "x", "chow_days": ["7", "1", "5", "x"]})
    assert p == {"digest": "on", "meetings": "on", "minutes": "link", "business": "now", "roster": "now", "chowlist": "pdf", "chow_days": [7, 1]}
    assert prefs.save("n0aaaa", {"chow_days": []})["chow_days"] == []  # none ticked: off


def test_minutes_go_only_to_those_who_want_them_now(tmp_path):
    c = club()
    prefs.save("n0bbbb", {"minutes": "off"})
    assert console.recipients(Archive(tmp_path, c)) == ["amy@example.org"]  # Bob: off; Cal: Silent Key


def test_chow_reminders_on_the_chosen_days(tmp_path, monkeypatch):
    monkeypatch.setattr(chow, "DATA", tmp_path)
    s = chow.load()
    s["nights"] = {THU.isoformat(): {"member": "n0aaaa", "status": "scheduled"}}
    chow.save(s)
    c = club()
    [(mid, key, subject, body)] = prefs.chow_reminders(c, THU - dt.timedelta(days=3), URL)
    assert (mid, key) == ("n0aaaa", "chow:2026-11-12:n0aaaa:3") and "in 3 days" in subject and f"{URL}/chow" in body
    assert prefs.chow_reminders(c, THU - dt.timedelta(days=1), URL) == []  # not chosen
    c.members["n0aaaa"].email = None
    assert prefs.chow_reminders(c, THU - dt.timedelta(days=3), URL) == []  # no address
    c = club()
    prefs.save("n0aaaa", {"chow_days": ["1"]})
    assert "tomorrow" in prefs.chow_reminders(c, THU - dt.timedelta(days=1), URL)[0][2]
    # sent once, even if the daily run happens twice
    assert prefs.unsent(["chow:2026-11-12:n0aaaa:1"]) == {"chow:2026-11-12:n0aaaa:1"}
    prefs.mark_sent(["chow:2026-11-12:n0aaaa:1"], THU)
    assert prefs.unsent(["chow:2026-11-12:n0aaaa:1"]) == set()


def test_meeting_day_email(tmp_path, monkeypatch):
    monkeypatch.setattr(chow, "DATA", tmp_path)
    s = chow.load()
    s["nights"] = {THU.isoformat(): {"member": "n0aaaa", "status": "scheduled"}}
    chow.save(s)
    with business.locked():
        b = business.load()
        business.add(b, "Fix the tower", "n0bbbb", owner="n0aaaa", due="2026-11-20")
        business.save(b)
    Meeting(date=dt.date(2026, 11, 5), status="published", sections={"Upcoming Events": [Item("Hamfest in the spring")]}).save(tmp_path)
    with events.locked():
        evs = []
        events.add(evs, "events", events.from_form({"title": "Club meeting", "date": "2026-01-01", "time": "19:30", "repeat": "weekly"}), "x")["meeting"] = True
        events.add(evs, "events", events.from_form({"title": "VE testing", "date": "2026-11-14", "time": "10:00"}), "x")
        events.add(evs, "events", events.from_form({"title": "Next month", "date": "2026-12-14"}), "x")
        events.save(evs)
    c = club()
    arch = Archive(tmp_path, c)
    assert prefs.digest(c, arch, THU - dt.timedelta(days=1), URL) == []  # not meeting day
    prefs.save("n0bbbb", {"digest": "off"})
    [(mid, key, subject, body)] = prefs.digest(c, arch, THU, URL)  # on by default; Bob turned it off
    assert mid == "n0aaaa" and key == "digest:2026-11-12:n0aaaa" and subject.endswith("meeting tonight")
    assert "Next month" not in body and "Chow" not in body
    for want in ("tonight at 7:30 PM", "bringing chow tonight", "Fix the tower (due Nov 20)", "Sat Nov 14 10:00 AM: VE testing",
                 "Hamfest in the spring", f"{URL}/calendar", f"{URL}/meetings/2026-11-05", f"{URL}/profile/email"):
        assert want in body, want


def test_email_tab(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from club_minutes import web
    from club_minutes.auth import Auth
    c = club()
    a = Auth(c, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", c)
    t = TestClient(web.app)
    t.cookies.set(web.COOKIE, a.new_session("n0aaaa"))
    r = t.get("/profile/email")
    assert r.status_code == 200 and "Roster changes" not in r.text  # Secretaries only
    r = t.post("/profile/email", data={"digest": "off", "meetings": "on", "minutes": "off", "business": "now", "chow_days": ["7", "1"]}, follow_redirects=False)
    assert r.headers["location"] == "/profile/email?saved=1"
    assert prefs.get("n0aaaa") == {"digest": "off", "meetings": "on", "minutes": "off", "business": "now", "roster": "now", "chowlist": "pdf", "chow_days": [7, 1]}


def test_week_start_setting_and_month_grid(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from club_minutes import web
    from club_minutes.auth import Auth
    for who in ("n0aaaa", None):  # their signature: a random font, theirs alone (test_applications)
        assert prefs.settings(who) | {"signature": None} == {"week_start": "sunday", "support_link": "show", "signature": None}
    assert prefs.save_settings("n0aaaa", {"week_start": "friday", "evil": "x"})["week_start"] == "sunday"  # not a choice
    c = club()
    a = Auth(c, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", c)
    t = TestClient(web.app)
    t.cookies.set(web.COOKIE, a.new_session("n0aaaa"))
    month = lambda: t.get("/calendar?view=month&month=2026-11").text
    assert "<th>Sun</th><th>Mon</th>" in month() and 'aria-label="Sunday, November 1"' in month()
    assert 'aria-label="Saturday, December 5"' in month() and 'aria-label="Sunday, December 6"' not in month()  # ends with the week of the 30th
    r = t.post("/profile/settings", data={"week_start": "monday"}, follow_redirects=False)
    assert r.headers["location"] == "/profile/settings?saved=1" and 'value="monday" checked' in t.get("/profile/settings").text
    page = month()
    assert "<th>Mon</th><th>Tue</th>" in page and page.index("<th>Sun</th>") > page.index("<th>Sat</th>")
    assert 'aria-label="Monday, October 26"' in page and 'aria-label="Sunday, December 6"' in page


def test_support_link_member_hides_it_club_turns_it_off(tmp_path, monkeypatch):
    """The menu's Support Club Minutes link (Ko-fi): on by default; a member hides it or brings it back on Your
    profile → Settings; an admin's "the club supports Club Minutes" takes it away for everyone."""
    from fastapi.testclient import TestClient

    from club_minutes import web
    from club_minutes.auth import Auth
    c = club()
    a = Auth(c, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", c)
    t = TestClient(web.app)
    t.cookies.set(web.COOKIE, a.new_session("n0aaaa"))
    link = 'class="kofi" href="https://ko-fi.com/jflattery"'  # at the foot of the menu, on by default
    assert link in t.get("/").text and "ko-fi.com/jflattery" in t.get("/about").text
    prefs.save_settings("n0aaaa", {"week_start": "monday"})
    t.post("/profile/settings", data={"support_link": "hide"})
    assert link not in t.get("/").text and "I already give toward the app" in (st := t.get("/profile/settings").text)
    assert 'href="https://github.com/sponsors/jflattery"' in st and 'href="https://ko-fi.com/jflattery"' in st
    assert prefs.settings("n0aaaa") | {"signature": None} == {"week_start": "monday", "support_link": "hide", "signature": None}  # a form with one setting keeps the other
    t.post("/profile/settings", data={"support_link": "<script>"})  # not a choice: nothing changes
    assert prefs.settings("n0aaaa")["support_link"] == "hide"
    t.post("/profile/settings", data={"support_link": "show"})
    assert link in t.get("/").text
    c.info["supports_app"] = True  # Site → Features (or club.yaml): the club supports the app
    about = t.get("/about").text
    assert link not in t.get("/").text and "Your club supports Club Minutes" in about and "ko-fi.com/jflattery" in about
    assert "isn't shown to anyone" in t.get("/profile/settings").text  # the setting says why


def test_sign_in_page_credit_until_the_club_supports_the_app(monkeypatch):
    from fastapi.testclient import TestClient

    from club_minutes import web
    c = club()
    monkeypatch.setattr(web.archive, "club", c)
    page = TestClient(web.app).get("/login").text
    assert '<p class="madewith small">' in page and 'href="https://github.com/KO4CGQ/minutes">Made with Club Minutes<br>by KO4CGQ</a>' in page
    c.info["supports_app"] = True
    assert "Made with Club Minutes" not in TestClient(web.app).get("/login").text


def test_settings_saved_at_once_all_survive():
    import threading
    ts = [threading.Thread(target=prefs.save_settings, args=(f"member-{i}", {"week_start": "monday"})) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(prefs.settings(f"member-{i}")["week_start"] == "monday" for i in range(20))


def test_a_removed_members_choices_are_dropped_and_no_one_elses(tmp_path, monkeypatch):
    prefs.save("n0aaaa", {"minutes": "link"})
    prefs.save("n0gone", {"minutes": "link"})
    prefs.save("n0bbbb", {"minutes": "link"})
    prefs.save_settings("n0gone", {"support_link": "hide"})
    prefs.save_settings("n0cccc", {"support_link": "hide"})  # a Silent Key: theirs go too (Jim, 2026-11-16)
    from club_minutes import auth
    monkeypatch.setattr(auth, "DATA", tmp_path)  # its own sign-in database, not the session's shared one
    a = auth.Auth(club())
    a.new_session("n0gone", "Mozilla/5.0", "192.0.2.1", "passkey")
    a.new_session("n0aaaa", "Mozilla/5.0", "192.0.2.2", "passkey")
    a.new_session("n0cccc", "Mozilla/5.0", "192.0.2.3", "passkey")
    a.new_session("n0bbbb", "Mozilla/5.0", "192.0.2.4", "passkey")
    assert prefs.purge_removed(lambda: Club(FIX / "test-club.yaml", roster=[]))[0] == 0  # a roster that didn't load: nothing goes
    assert prefs.purge_removed(club)[0] == 2 and prefs.purge_removed(club)[0] == 0
    assert prefs.get("n0aaaa")["minutes"] == "link" and prefs.settings("n0cccc")["support_link"] == "show"
    assert prefs.get("n0gone")["minutes"] == "pdf" and prefs.settings("n0gone")["support_link"] == "show"
    members = {r[0] for t in ("sessions", "signins") for r in a.db.execute(f"select member from {t}")}
    assert members == {"n0aaaa", "n0bbbb"}                                                   # their sign-ins went too, no one else's


def test_a_roster_missing_most_members_purges_nothing(tmp_path, monkeypatch):
    from club_minutes import auth
    monkeypatch.setattr(auth, "DATA", tmp_path)
    for m in ("n0aaaa", "n0bbbb", "n0zzzz"):
        prefs.save(m, {"minutes": "link"})
    assert prefs.purge_removed(lambda: Club(FIX / "test-club.yaml", roster=[{"id": "n0aaaa", "first": "Amy", "last": "A"}]))[0] == 0
    assert prefs.get("n0bbbb")["minutes"] == "link"


def _big_club(inactive):
    rows = [{"id": f"m{i:03d}", "first": "Jane", "last": f"D{i}", "email": f"j{i}@example.org",
             "status": "Inactive" if i in inactive else "Active"} for i in range(80)]
    return lambda: Club(FIX / "test-club.yaml", roster=rows)


def test_a_damaged_leaver_file_skips_the_pass_and_is_left_alone(tmp_path, monkeypatch, caplog):
    from club_minutes import auth
    monkeypatch.setattr(auth, "DATA", tmp_path)
    prefs.save("n0gone", {"minutes": "link"})
    (prefs.DATA / "removed.json").write_text("{torn")
    assert prefs.purge_removed(club) == (0, 0)
    assert (prefs.DATA / "removed.json").read_text() == "{torn" and prefs.get("n0gone")["minutes"] == "link"
    assert "Restore it from a backup" in caplog.text


def test_leavers_over_a_week_trip_the_hold_not_just_one_night(tmp_path, monkeypatch):
    from club_minutes import auth
    monkeypatch.setattr(auth, "DATA", tmp_path)
    day = dt.date(2026, 3, 1)
    for n in range(2):
        prefs.purge_removed(_big_club(set(range(15 * (n + 1)))), day + dt.timedelta(days=n))
    assert len(prefs._read("removed.json")) == 15 and len(prefs.purge_hold()) == 15  # night 2: 30 of 80 is over a quarter
    prefs.confirm_hold(day + dt.timedelta(days=1))  # the admin confirms the held ones
    prefs.purge_removed(_big_club(set(range(31))), day + dt.timedelta(days=2))  # one more leaver the next night
    assert prefs.purge_hold() == [] and len(prefs._read("removed.json")) == 31  # not held again for the confirmed batch


def test_meeting_change_emails_skip_those_who_turned_them_off(monkeypatch):
    from club_minutes import meetings
    sent = []
    monkeypatch.setattr("club_minutes.auth.send_email", lambda to, *a, **k: sent.append(to))
    c = club()
    assert prefs.wants("n0bbbb", "meetings") == "on"  # the default
    prefs.save("n0bbbb", {"meetings": "off"})
    meetings._notify(c, dt.date.today(), "Cancelled", "Not this week.", "", "https://example.org")
    assert sent == [["amy@example.org"]]
