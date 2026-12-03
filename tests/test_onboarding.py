"""Guest to member: the candidate in the minutes, the vote, Add as a member, the fees on the PDF, the purge."""
import dataclasses
import datetime as dt
import time

import pytest
import test_applications as ta

from club_minutes import applications, console, treasurer, web
from club_minutes.store import Archive

with_env = ta.env  # the applications tests' club, sign-ins and data folder
keep_pillow = ta._keep_pillow_strict
good, send_link = ta.good, ta.send_link


def test_sponsored_late_on_meeting_night_is_voted_on_that_night_on_a_server_in_another_zone(with_env, monkeypatch):
    from zoneinfo import ZoneInfo
    club = with_env[0]
    monkeypatch.setenv("TZ", "UTC")  # 23:30 in New York is tomorrow in UTC
    time.tzset()
    try:
        club.save_site_settings({("membership", "listed_days"): 0})
        night = dt.datetime(2026, 11, 12, 23, 30, tzinfo=ZoneInfo(club.timezone))
        a = {"state": "candidate", "club": {}, "sponsor": {"at": night.timestamp()}}
        assert applications.listed(club, [a], night.date(), []) == [(a, None)]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_three_rules_and_their_edges():
    p = applications.passed
    assert [p("unanimous", *v) for v in ((12, 0), (12, 1), (0, 0), (1, 0))] == [True, False, False, True]
    assert [p("two_thirds", *v) for v in ((8, 4), (7, 4), (0, 0), (0, 3), (1, 0))] == [True, False, False, False, True]
    assert [p("majority", *v) for v in ((3, 2), (2, 2), (0, 0), (1, 0))] == [True, False, False, True]


def candidate(with_env):
    club, as_, sent, tmp = with_env
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    aid = applications.find(token)["id"]
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "yes"})
    with applications.edit() as items:
        items[0]["sponsor"]["at"] = int(dt.datetime(2026, 11, 10).timestamp())  # a candidate since the 10th
    return club, as_, aid, Archive(tmp / "minutes", club)


def meeting(a, day):
    console.start(a, dt.date.fromisoformat(day), "n0aaaa")
    return a.by_slug[day]


def test_listed_until_the_vote_which_waits_for_listed_days_and_a_failed_vote_turns_them_down(with_env):
    club, _, aid, a = candidate(with_env)
    club.save_site_settings({("membership", "listed_days"): 7})
    m = meeting(a, "2026-11-12")
    line = [i.text for i in m.items(applications.SECTION)]
    assert line == ["Pat Visitor (N0CALL) has applied for membership, sponsored by Bob Member."]  # names only
    with pytest.raises(ValueError, match="recorded yet: it can be from November 19"):
        console.vote(a, "2026-11-12", aid, 3, 0)
    console.submit(a, "2026-11-12")
    assert applications.load()["items"][0]["state"] == "candidate"  # still listed
    m = meeting(a, "2026-11-19")
    assert m.items(applications.SECTION)
    with pytest.raises(ValueError, match="whole numbers"):
        console.vote(a, "2026-11-19", aid, None, 0)
    console.vote(a, "2026-11-19", aid, 3, 1)
    console.vote(a, "2026-11-19", aid, 5, 2)  # the second count replaces the first
    text = [i.text for i in a.by_slug["2026-11-19"].items(applications.SECTION)]
    assert text == ["Pat Visitor's application was voted on: not passed (5–2)."]
    assert console.context(a, a.by_slug["2026-11-19"])["applicants"]["people"][0]["ballot"]["yes"] == 5
    console.submit(a, "2026-11-19")
    item = applications.load()["items"][0]
    assert item["state"] == "turned_down" and item["ended"]


def test_listed_by_meetings_waits_for_that_many_meetings(with_env):
    club, _, aid, a = candidate(with_env)
    club.save_site_settings({("membership", "listed_days"): 2, ("membership", "listed_by"): "meetings"})
    meeting(a, "2026-11-12")
    with pytest.raises(ValueError, match="it can be 2 meetings from now"):
        console.vote(a, "2026-11-12", aid, 3, 0)
    console.submit(a, "2026-11-12")
    meeting(a, "2026-11-13")  # the count is meetings, not days
    with pytest.raises(ValueError, match="it can be at the next meeting"):
        console.vote(a, "2026-11-13", aid, 3, 0)
    console.submit(a, "2026-11-13")
    meeting(a, "2026-11-26")
    console.vote(a, "2026-11-26", aid, 3, 0)


def test_a_passed_vote_then_add_as_a_member_marks_it_and_the_fees_come_from_the_treasurer(with_env, monkeypatch):
    club, as_, aid, a = candidate(with_env)
    meeting(a, "2026-11-12")
    console.vote(a, "2026-11-12", aid, 9, 0)
    console.submit(a, "2026-11-12")
    item = applications.load()["items"][0]
    assert item["state"] == "candidate" and item["club"]["voted"] == "2026-11-12"
    assert not [i for i in meeting(a, "2026-11-19").items(applications.SECTION)]  # voted on: no longer listed
    assert "Add as a member" in as_("n0bbbb").get("/guests").text and "Add as a member" not in as_("n0cccc").get("/guests").text
    page = as_("n0bbbb").get(f"/roster/add?application={aid}").text
    assert 'value="Pat"' in page and 'value="Visitor"' in page and "123 Main St" in page and "pat@example.org" in page and f'value="{aid}"' in page
    got = []
    monkeypatch.setattr(web.membership, "add_member", lambda club, form, by, **kw: got.append(form) or "mnew001")
    assert as_("n0bbbb").post("/roster/add", data={"first": "Pat", "last": "Visitor", "application": aid}, follow_redirects=False).status_code == 303
    item = applications.load()["items"][0]
    assert item["state"] == "member" and item["member"] == "mnew001" and item["club"]["initiated"] == dt.date.today().isoformat()
    assert "Add as a member" not in as_("n0bbbb").get("/guests").text  # once added, no longer offered
    as_("n0bbbb").post("/roster/add", data={"first": "Pat", "last": "Visitor", "application": aid})  # a second time: nothing to the application
    assert applications.load()["items"][0]["member"] == "mnew001" and "application" not in got[-1]
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": [{"member": "mnew001", "kind": "initiation", "date": "2026-11-20"},
                                                                 {"member": "n0cccc", "kind": "certificate", "date": "2026-01-01"}]})
    assert applications.fees(item) == ("2026-11-20", "")
    now = time.time()
    assert applications.purge(club, now) == 0  # not on the roster: the 90 days start (the default: while they're a member)
    assert applications.purge(club, now + 89 * 86400) == 0 and applications.purge(club, now + 91 * 86400) == 1
    assert applications.load()["items"] == []  # the whole item goes, nothing reads it after that


def test_what_members_may_see_is_the_applicants_choice_applied_when_added(with_env, monkeypatch):
    import io

    import pypdf

    from club_minutes import membership
    from club_minutes import pdf as pdfmod
    club, as_, sent, _ = with_env
    _, token = send_link(as_, sent)
    assert 'name="share"' not in as_(None).get(f"/apply/{token}").text  # not asked unless the club turns it on
    club.save_site_settings({("membership", "directory"): True, ("membership", "fields"): {**club.membership["fields"], "phone": "hidden"}})
    page = as_(None).get(f"/apply/{token}").text
    assert 'name="share" value="email"' in page and 'value="address"' in page and 'name="share" value="phone"' not in page
    as_(None).post(f"/apply/{token}", data=good(club, token) | {"share": ["email", "phone", "birthday"]})
    a = applications.find(token)
    assert a["form"]["share"] == ["email"]  # never one not asked for, nor the birthday
    text = " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages).split())
    assert "MEMBERS MAY SEE, IN THE ROSTER Email" in text.replace("Members may see, in the roster", "MEMBERS MAY SEE, IN THE ROSTER")
    with applications.edit() as items:
        items[0].update(state="candidate")
        items[0]["club"]["voted"] = "2026-11-12"
    assert "members may see: email;" in as_("n0bbbb").get(f"/roster/add?application={a['id']}").text
    got, real = {}, membership.add_member
    monkeypatch.setattr(web.membership, "add_member", lambda club, form, by, **kw: got.update(kw, form=form) or "mnew001")
    as_("n0bbbb").post("/roster/add", data={"first": "Pat", "last": "Visitor", "application": a["id"], "share": "address"})  # a keeper can't choose for them
    assert got["share"] == ["email"] and "share" not in got["form"]
    rows = []

    class Sheet:
        def add_row(self, values, tab=None, optional=()):
            rows.append(values)
    monkeypatch.setattr(membership, "ROSTER_CACHE", with_env[3] / "roster.json")
    monkeypatch.setattr(membership.profile, "log_added", lambda *a: None)
    monkeypatch.setattr(membership.chow, "load", lambda: {"order": []})
    monkeypatch.setattr(membership.chow, "add_to_rotation", lambda *a: None)
    monkeypatch.setattr(membership.chow, "save", lambda s: None)
    monkeypatch.setattr(membership.auth, "send_email", lambda *a, **k: None)
    mid = real(club, {"first": "Pat", "last": "New", "email": "pat@example.org", "share": "address"}, by="n0bbbb", sheet=Sheet(), share=["email", "phone"])
    assert rows[0]["share"] == "email" and club.members[mid].share == ["email"]  # no phone given: nothing to share


def test_one_malformed_item_does_not_stop_the_purge(with_env, caplog):
    club, _, _aid, _a = candidate(with_env)
    since = applications.load()["items"][0]["sponsor"]["at"]
    with applications.edit() as items:
        items.insert(0, {"id": "abad", "state": "sent", "expires": None, "updated": 0})  # None where a time belongs
        items.insert(0, {"id": "bbad"})  # no state
    assert applications.purge(club, since + 91 * 86400) == 1  # the good candidate still goes
    assert [x["id"] for x in applications.load()["items"]] == ["bbad", "abad"]
    assert "abad" in caplog.text and "bbad" in caplog.text


def test_a_vote_is_refused_before_the_meeting_and_above_the_members_present(with_env):
    _club, _, aid, a = candidate(with_env)
    m = meeting(a, "2026-11-12")
    m.in_person, m.remote = ["n0aaaa", "n0bbbb"], ["n0cccc"]
    with pytest.raises(ValueError, match="more than the 3 members marked present"):
        console.vote(a, "2026-11-12", aid, 3, 1)
    console.vote(a, "2026-11-12", aid, 2, 1)
    console.submit(a, "2026-11-12")
    future = (dt.date.today() + dt.timedelta(days=7)).isoformat()
    meeting(a, future)
    with pytest.raises(ValueError, match="at the meeting, not before"):
        console.vote(a, future, aid, 1, 0)


def test_a_candidate_never_added_is_deleted_after_keep_days(with_env):
    club, _, _aid, _a = candidate(with_env)
    since = applications.load()["items"][0]["sponsor"]["at"]
    assert applications.purge(club, since + 89 * 86400) == 0 and applications.purge(club, since + 91 * 86400) == 1  # no vote passed
    club, _, _aid, _a = candidate(with_env)
    with applications.edit() as items:
        items[0]["club"]["voted"] = "2026-12-01"
    voted = dt.datetime(2026, 12, 1).timestamp()
    assert applications.purge(club, voted + 89 * 86400) == 0 and applications.purge(club, voted + 91 * 86400) == 1


def test_minutes_started_before_the_sponsor_confirmed_list_the_candidate_when_reopened(with_env):
    club, _, _, tmp = with_env
    a = Archive(tmp / "minutes", club)
    meeting(a, "2026-11-12")  # started first: nobody to list yet
    assert not a.by_slug["2026-11-12"].items(applications.SECTION)
    candidate(with_env)
    assert meeting(a, "2026-11-12").items(applications.SECTION)  # Start meeting again (Continue) picks them up


def test_a_voted_candidate_already_on_the_roster_becomes_a_member_at_the_daily_run(with_env):
    club, _, _aid, _a = candidate(with_env)
    with applications.edit() as items:
        items[0]["club"]["voted"] = "2026-12-01"
    pat = dataclasses.replace(club.members["n0cccc"], id="mnew001", first="Pat", last="Visitor", email="pat@example.org", member_since="2026-12-03")
    club.members["mnew001"] = pat  # added to the roster, but the link back to the application was lost
    voted = dt.datetime(2026, 12, 1).timestamp()
    assert applications.purge(club, voted + 91 * 86400) == 0  # not deleted as an unfinished candidate
    item = applications.load()["items"][0]
    assert item["state"] == "member" and item["member"] == "mnew001"
    assert item["club"]["initiated"] == "2026-12-03"  # the day they joined, not the day the job linked it


def test_a_leader_records_themselves_as_sponsor_only_if_they_receive_applications_or_the_application_names_them(with_env):
    club, as_, sent, _ = with_env
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token, sponsor=""))
    aid, night = applications.find(token)["id"], dt.datetime(2026, 11, 12, 20).timestamp()
    with pytest.raises(ValueError, match="doesn't name you"):
        applications.sponsor_at_meeting(club, aid, "n0cccc", True, "", "n0cccc", night)
    applications.sponsor_at_meeting(club, aid, "n0cccc", True, "", "n0cccc", night, handles=True)
    assert applications.load()["items"][0]["state"] == "candidate"
    with applications.edit() as items:  # back to waiting, the sponsor they typed matching Bob
        items[0]["state"] = "submitted"
        items[0]["sponsor"].update(id=None, likely="n0cccc")
    applications.sponsor_at_meeting(club, aid, "n0cccc", True, "", "n0cccc", night)
    assert applications.load()["items"][0]["state"] == "candidate"


def test_a_sponsor_recorded_at_the_meeting_makes_a_candidate_voted_on_that_night_only_without_a_waiting_period(with_env):
    club, as_, sent, tmp = with_env
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token, sponsor=""))
    aid = applications.find(token)["id"]
    a, night, day = Archive(tmp / "minutes", club), dt.datetime(2026, 11, 12, 20).timestamp(), dt.date(2026, 11, 12)
    club.save_site_settings({("membership", "listed_days"): 0})
    assert [w["id"] for w in console.applicants(a, "2026-11-12")["waiting"]] == [aid]
    assert applications.step(applications.load()["items"][0]) == "Application received, no sponsor yet"  # the console invites no one who has applied
    for who, at, on, why in (("n0aaaa", True, "", "doesn't name you"), ("n0dddd", True, "", "Active member"), ("n0cccc", False, "", "Tick that they confirmed"),
                             ("n0cccc", False, "2026-11-13", "future"), ("n0cccc", False, "2025-11-11", "year ago")):
        with pytest.raises(ValueError, match=why):
            applications.sponsor_at_meeting(club, aid, who, at, on, "n0aaaa", night)
    applications.sponsor_at_meeting(club, aid, "n0cccc", True, "2026-11-10", "n0aaaa", night)
    item = applications.load()["items"][0]
    assert item["state"] == "candidate" and item["sponsor"]["on_paper"] and item["sponsor"]["at_meeting"] and item["sponsor"]["signed_on"] == "2026-11-10"
    assert item["ink"][0]["text"] == "Bob Member signed the paper form on Nov 10, 2026 and confirmed at the meeting (as recorded by Jane Doe)"
    with pytest.raises(ValueError, match="isn't waiting"):
        applications.sponsor_at_meeting(club, aid, "n0cccc", True, "", "n0aaaa", night)
    assert [w for _, w in applications.listed(club, applications.load()["items"], day, [])] == [None]  # no wait: voted on that night
    for settings in ({"listed_days": 7}, {"listed_days": 0, "listed_by": "meetings"}):
        club.save_site_settings({("membership", k): v for k, v in settings.items()})
        assert applications.listed(club, applications.load()["items"], day, []) == []  # a wait: not that night
    club.save_site_settings({("membership", "listed_days"): 0, ("membership", "listed_by"): "days"})
    assert meeting(a, "2026-11-12").items(applications.SECTION)[0].text.endswith("sponsored by Bob Member.")
    console.vote(a, "2026-11-12", aid, 3, 0)
