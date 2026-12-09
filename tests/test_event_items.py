"""Business items attached to one date of a calendar event: they follow the event, show with it, and reach the minutes."""
import datetime as dt
from pathlib import Path

import pytest

from club_minutes import business, calview, console, events, meetings
from club_minutes.club import Club
from club_minutes.meeting import Item, Meeting
from club_minutes.store import Archive

FIX = Path(__file__).parent / "fixtures"
PEOPLE = [{"id": "sec", "first": "Sam", "last": "Scribe", "role": "Secretary", "officer": True},
          {"id": "jane", "first": "Jane", "last": "Doe"}, {"id": "lee", "first": "Lee", "last": "Roe"}]
NOV = (dt.date(2026, 11, 1), dt.date(2026, 12, 31))


def club():
    return Club(FIX / "test-club.yaml", roster=PEOPLE)


def form(**kw):
    return events.from_form({"title": "Fox Hunt", "date": "2026-11-10", "time": "20:00", "end_time": "21:00", **kw})


def hunt(*days, repeat="weekly"):
    """A weekly event (Tuesdays from Nov 10) saved on disk, and items attached to each of `days`."""
    evs = []
    e = events.add(evs, "events", form(repeat=repeat), "sec")
    events.save(evs)
    s = {"items": [], "seeded": True, "notes": []}
    for d in days:
        business.add(s, f"Hat for {d}", "sec", owner="jane", event=f"{e['id']}@{d}")
    return evs, e, s


def at(s):
    return [x.get("event") and (x["event"]["id"], x["event"]["date"]) for x in s["items"]]


def test_items_follow_the_event_through_changes_and_deletes():
    evs, e, s = hunt("2026-11-17", "2026-11-24", "2026-12-01")
    eid = e["id"]
    events.change(evs, eid, "2026-11-17", "events", form(date="2026-11-17", title="Fox Hunt (late)", repeat="weekly"), "this", s["items"])
    assert at(s) == [(eid, "2026-11-17"), (eid, "2026-11-24"), (eid, "2026-12-01")]  # one date changed: the links still resolve
    events.change(evs, eid, "2026-11-24", "events", form(date="2026-11-24", title="Fox Hunt, new host", repeat="weekly"), "following", s["items"])
    new = evs[1]["id"]
    assert at(s) == [(eid, "2026-11-17"), (new, "2026-11-24"), (new, "2026-12-01")]  # a split series: later dates are the new event's
    events.change(evs, new, "2026-11-24", "events", form(date="2026-11-25", title="Fox Hunt, new host", repeat="weekly"), "all", s["items"])
    assert at(s)[1:] == [(new, "2026-11-25"), (new, "2026-12-02")]  # every date moved a day: the items went with their dates
    events.delete(evs, eid, "2026-11-17", "this", s["items"])
    assert at(s)[0] is None and s["items"][0]["due"] is None  # an ordinary business item again; its due date came from the event, so it went too
    events.delete(evs, new, "2026-12-02", "following", s["items"])
    assert at(s) == [None, (new, "2026-11-25"), None]
    events.delete(evs, new, None, "all", s["items"])
    assert at(s) == [None, None, None]


def test_a_reimport_that_takes_a_date_away_loosens_its_items():
    ics = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:hunt@example.org\nSUMMARY:Fox Hunt\nDTSTART:20261110T200000\nRRULE:FREQ=WEEKLY\n{}END:VEVENT\nEND:VCALENDAR\n"
    evs = []
    events.import_ics(evs, ics.format(""), "events", "sec", "America/New_York", dt.date(2026, 1, 1))
    events.save(evs)
    s = {"items": [], "seeded": True, "notes": []}
    for d in ("2026-11-17", "2026-11-24"):
        business.add(s, f"Hat {d}", "sec", event=f"{evs[0]['id']}@{d}")
    events.import_ics(evs, ics.format("EXDATE:20261117T200000\n"), "events", "sec", "America/New_York", dt.date(2026, 1, 1), s["items"])
    assert at(s) == [None, (evs[0]["id"], "2026-11-24")]


def test_the_calendar_lists_items_under_the_event_and_the_member_feed_carries_them():
    _, e, s = hunt("2026-11-17")
    s["items"][0]["due"] = "2026-11-20"
    business.save(s)
    c = club()
    got = calview.entries(c, Archive(events.DATA, c), "sec", *NOV)[0]
    hit = next(x for x in got if x.id == e["id"] and x.key == "2026-11-17")
    assert len(hit.items) == 1 and hit.items[0]["line"].startswith("Hat for 2026-11-17 — ") and "due" in hit.items[0]["line"]
    assert not [x for x in got if x.title.endswith("(due)")]  # no separate "Due" line for an attached item
    feed = calview.ics(got, "Club", "America/New_York", members=True).replace("\r\n ", "")
    assert "Hat for 2026-11-17" in feed
    assert "Hat for" not in calview.ics(calview.entries(c, Archive(events.DATA, c), None, *NOV, public=True)[0], "Club", "America/New_York")
    s["items"][0]["status"] = "done"
    business.save(s)
    got = calview.entries(c, Archive(events.DATA, c), "sec", *NOV)[0]
    assert next(x for x in got if x.key == "2026-11-17").items[0]["line"].startswith("Done: ")  # done stays, marked done


def test_attaching_needs_a_real_event_date_and_detaching_keeps_the_item():
    _, e, s = hunt()
    x = business.add(s, "Bring the hounds", "sec")
    for bad in ("nonsense", f"{e['id']}@2026-11-11", "0123456789@2026-11-10"):  # not a date of the event, not an event
        try:
            business.edit(s, x["id"], "sec", event=bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    business.edit(s, x["id"], "sec", event=f"{e['id']}@2026-11-17")
    assert x["event"] == {"id": e["id"], "date": "2026-11-17"} and x["due"] is None  # Attach leaves the due date as it was
    business.edit(s, x["id"], "sec", event="")
    assert "event" not in x and x["due"] is None  # back exactly as it was: not on the Planning calendar
    y = business.add(s, "Flags", "sec", due="2026-11-20")  # a due date set by hand survives attaching and detaching
    business.edit(s, y["id"], "sec", event=f"{e['id']}@2026-11-17")
    assert y["due"] == "2026-11-20" and "due_offset" not in y
    business.edit(s, y["id"], "sec", event="")
    assert "event" not in y and y["due"] == "2026-11-20"


def test_minutes_keep_the_items_of_an_event_and_older_minutes_read_as_they_did():
    _, e, s = hunt("2026-12-15")
    x = s["items"][0]
    x["opened"] = "2026-11-01"
    c = club()
    (business.DATA / "event-items-from").write_text("2026-12-01")
    assert "(for Fox Hunt, Tue Dec 15)" in business.sections(s, c, "2026-12-10")["Old Business"][0][0]
    (business.DATA / "event-items-from").write_text("2026-12-11")  # the update came after this meeting
    assert "for the" not in business.sections(s, c, "2026-12-10")["Old Business"][0][0]
    assert business.sections(s, c, "2026-12-10")["Old Business"][0][0] == "Hat for 2026-12-15 (Jane, due Dec 15)"  # as it always read
    frozen = [{"text": "Hat --> <b>", "who": "Jane D", "due": "2026-12-18", "done": True}]
    m = Meeting(date=dt.date(2026, 12, 10), status="published", sections={"Upcoming Events": [
        Item("Fox Hunt", when="2026-12-15", event=f"{e['id']}@2026-12-15", frozen=frozen), Item("Old-style event", when="2026-12-20")]})
    back = Meeting.from_markdown(m.to_markdown())
    assert back.items("Upcoming Events")[0].frozen == frozen and back.items("Upcoming Events")[0].event == f"{e['id']}@2026-12-15"
    assert back.items("Upcoming Events")[0].text == "Fox Hunt" and back.items("Upcoming Events")[1].frozen == []
    assert back.items("Upcoming Events")[0].checklist == ["Done: Hat --> <b> — Jane D, due Dec 18"]


def test_the_console_freezes_the_items_when_the_minutes_are_submitted(tmp_path):
    _, e, s = hunt("2026-12-15")
    business.save(s)
    cl = club()
    meetings = tmp_path / "meetings"
    meetings.mkdir()
    a = Archive(meetings, cl)
    console.start(a, dt.date(2026, 12, 10), "sec")
    data = {"meeting": {"sections": {"Upcoming Events": [{"text": "Fox Hunt", "when": "2026-12-15", "event": f"{e['id']}@2026-12-15"},
                                                         {"text": "Typed one", "when": "2026-12-16", "event": "not-a-link"}]}}}
    console.apply(a, "2026-12-10", data)
    m = console.submit(a, "2026-12-10")
    hunt_, typed = m.items("Upcoming Events")
    assert hunt_.frozen and hunt_.frozen[0]["text"] == "Hat for 2026-12-15" and not typed.event and not typed.frozen


# ---------------- a cancelled or deleted date; due dates relative to the event ----------------

def night(*days):
    """hunt(), as a club meeting series; items saved."""
    evs, e, s = hunt(*days)
    e["meeting"] = True
    events.save(evs)
    business.save(s)
    return e, s


def signed_in(tmp_path, monkeypatch, who):
    from fastapi.testclient import TestClient

    from club_minutes import web
    from club_minutes.auth import Auth
    c = club()
    a = Auth(c, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", c)
    monkeypatch.setattr(meetings, "_notify", lambda *a: None)
    c.members["lee"].minutes_editor = c.members["lee"].calendar_editor = True  # a leader who isn't an officer
    c.members["jane"].calendar_editor = True
    t = TestClient(web.app)
    return t, lambda who: t.cookies.set(web.COOKIE, a.new_session(who))


def test_cancelling_unties_only_what_is_asked_and_a_kept_item_stays_on_planning(monkeypatch):
    monkeypatch.setattr(meetings, "_notify", lambda *a: None)
    e, s = night("2026-11-17")
    business.add(s, "Second", "sec", owner="jane", event=f"{e['id']}@2026-11-17")
    business.save(s)
    keep, untie = (x["id"] for x in s["items"])
    meetings.cancel(club(), e["id"], "2026-11-17", "", "sec", untie=[untie])
    got = {x["id"]: x for x in business.load()["items"]}
    assert "event" not in got[untie] and got[untie]["due"] is None and got[keep]["event"]["date"] == "2026-11-17"  # due on the night: gone with it
    assert any(h.get("changes", {}).get("due") == ["2026-11-17", None] for h in got[untie]["history"])  # and the item's history says so
    assert [x.title for x in calview.due_dates(club(), *NOV)] == ["Hat for 2026-11-17 (due)"]  # the kept one, while cancelled
    meetings.restore(club(), e["id"], "2026-11-17", "sec")
    assert calview.due_dates(club(), *NOV) == []
    c = club()
    hit = next(x for x in calview.entries(c, Archive(events.DATA, c), "sec", *NOV)[0] if x.id == e["id"] and x.key == "2026-11-17")
    assert len(hit.items) == 1 and hit.items[0]["line"].startswith("Hat for")  # back under the meeting


def test_cancelling_can_drop_a_tied_item(monkeypatch):
    monkeypatch.setattr(meetings, "_notify", lambda *a: None)
    e, s = night("2026-11-17")
    iid = s["items"][0]["id"]
    meetings.cancel(club(), e["id"], "2026-11-17", "", "sec", drop=[iid])
    x = business.load()["items"][0]
    assert x["status"] == "dropped" and x["closed"] and x["history"][-1]["what"] == "dropped" and x["history"][-1]["by"] == "sec"


def test_only_an_officer_or_the_owner_of_every_item_unties_or_deletes(tmp_path, monkeypatch):
    from urllib.parse import unquote
    t, as_ = signed_in(tmp_path, monkeypatch, "lee")
    e, s = night("2026-11-17")
    day = {"id": e["id"], "d": "2026-11-17"}
    iid = s["items"][0]["id"]
    as_("lee")  # a leader, not an officer, and not the owner: cancelling goes ahead, the item stays tied
    page = t.get("/calendar?start=2026-11-17").text
    assert "an officer can untie them" in page
    t.post("/calendar/meeting/cancel", data={**day, "tie": f"untie:{iid}"})
    assert events.load()[0]["changes"] and business.load()["items"][0]["event"]
    t.post("/calendar/meeting/restore", data=day)
    as_("sec")
    page = t.get("/calendar?start=2026-11-17").text
    assert f'value="untie:{iid}"' in page and f'value="drop:{iid}"' in page
    assert 'data-confirm="Take “Hat for 2026-11-17” off this event?' in page  # Detach asks first, naming the item
    assert 'aria-label="Detach: Hat for 2026-11-17"' in page  # each Detach button says which item
    assert "its due date was set from the event, so it's cleared" in page  # and says the due date goes with it
    assert f'name="back" value="/calendar?start=2026-11-17#e-{e["id"]}@2026-11-17"' in page  # back with the window open
    assert '<details class="edit evadd" name="evadd' in page  # new and attach: a pair, opening one closes the other
    t.post("/calendar/meeting/cancel", data={**day, "tie": f"untie:{iid}"})
    assert "event" not in business.load()["items"][0] and business.load()["items"][0]["due"] is None  # due on the event's day: cleared
    _, e, s = hunt("2026-11-17")  # a plain event now: deleting it
    one = {"id": e["id"], "scope": "all"}
    business.save(s)
    as_("lee")
    assert "Ask an officer to delete this date" in t.get(f"/calendar/edit?id={e['id']}").text
    r = t.post("/calendar/delete", data=one, follow_redirects=False)
    assert "Ask an officer" in unquote(r.headers["location"]) and events.load()
    as_("jane")  # owns every tied item
    t.post("/calendar/delete", data=one)
    assert not events.load() and "event" not in business.load()["items"][0] and business.load()["items"][0]["due"] is None  # its due date was the event's day
    _, e, s = hunt("2026-11-17")
    business.save(s)
    as_("sec")
    t.post("/calendar/delete", data={"id": e["id"], "scope": "all"})
    assert not events.load()


def test_a_due_date_relative_to_the_event_follows_it():
    evs, e, s = hunt()
    eid = e["id"]
    x = business.add(s, "Hats", "sec", event=f"{eid}@2026-11-17", due_rel="1 week before the event")
    assert x["due"] == "2026-11-10" and x["due_offset"] == -7
    events.change(evs, eid, "2026-11-10", "events", form(date="2026-11-11", repeat="weekly"), "all", s["items"])  # every date a day later
    assert x["event"]["date"] == "2026-11-18" and x["due"] == "2026-11-11"
    events.change(evs, eid, "2026-11-18", "events", form(date="2026-11-19", repeat="weekly"), "this", s["items"])  # just that date
    assert x["due"] == "2026-11-12"
    events.delete(evs, eid, "2026-11-18", "this", s["items"])
    assert "event" not in x and "due_offset" not in x and x["due"] is None  # loosened: a due date from the event goes with it


def test_a_moved_meeting_night_moves_its_relative_due_dates_and_a_typed_date_makes_one_fixed(monkeypatch):
    monkeypatch.setattr(meetings, "_notify", lambda *a: None)
    e, s = night()
    x = business.add(s, "Hats", "sec", event=f"{e['id']}@2026-11-17", due_rel="2 days after the event")
    business.save(s)
    meetings.move(club(), e["id"], "2026-11-17", "2026-11-19", "20:00", "", "sec")
    assert business.load()["items"][0]["due"] == "2026-11-21"
    meetings.restore(club(), e["id"], "2026-11-17", "sec")
    assert business.load()["items"][0]["due"] == "2026-11-19"
    s = business.load()
    x = s["items"][0]
    business.edit(s, x["id"], "sec", due_rel="3 weeks before the event", due=x["due"])
    assert x["due"] == "2026-10-27" and x["history"][-1]["changes"]["due_offset"] == ["2 days after the event", "3 weeks before the event"]
    business.edit(s, x["id"], "sec", due_rel="3 weeks before the event", due="2026-12-01")  # the mode is explicit: a date box left over changes nothing
    assert x["due"] == "2026-10-27" and x["due_offset"] == -21
    business.edit(s, x["id"], "sec", due_rel="", due="2026-12-01")  # a fixed date chosen
    assert x["due"] == "2026-12-01" and "due_offset" not in x


def test_a_relative_due_date_is_checked_and_detaching_drops_it():
    _, e, s = hunt()
    x = business.add(s, "Hats", "sec")
    for bad in ("soon", "53 weeks before the event", "366 days after", "1.5 weeks before"):
        with pytest.raises(ValueError, match="relative to the event|up to 52"):
            business.add(s, "Bad", "sec", event=f"{e['id']}@2026-11-17", due_rel=bad)
    with pytest.raises(ValueError, match="needs the item tied"):
        business.edit(s, x["id"], "sec", due_rel="1 day before")
    business.edit(s, x["id"], "sec", event=f"{e['id']}@2026-11-17", due_rel="1 day after")
    assert x["due"] == "2026-11-18" and x["due_offset"] == 1
    business.edit(s, x["id"], "sec", event="")
    assert "due_offset" not in x and x["due"] is None


def test_an_item_due_on_its_events_day_moves_with_it_unless_given_another_date():
    evs, e, s = hunt()
    on_day = business.add(s, "Hats", "sec", event=f"{e['id']}@2026-11-17", due="2026-11-17")  # the form's pre-filled date
    fixed = business.add(s, "Flags", "sec", event=f"{e['id']}@2026-11-17", due="2026-11-20")
    attached = business.add(s, "Maps", "sec")
    business.edit(s, attached["id"], "sec", event=f"{e['id']}@2026-11-17")  # the calendar's Attach box: the due date left alone
    assert on_day["due_offset"] == 0 and "due_offset" not in fixed and "due_offset" not in attached and attached["due"] is None
    assert business.offset(business.offset_text(0)) == 0  # the edit form's pre-filled text reads back
    events.change(evs, e["id"], "2026-11-17", "events", form(date="2026-11-18", repeat="weekly"), "this", s["items"])
    assert on_day["due"] == "2026-11-18" and fixed["due"] == "2026-11-20" and attached["due"] is None


def test_the_due_choice_becomes_the_items_due_date_and_only_the_chosen_option_counts(tmp_path, monkeypatch):
    from urllib.parse import unquote
    t, as_ = signed_in(tmp_path, monkeypatch, "sec")
    as_("sec")
    e, _ = night("2026-11-17")
    base ={"event": f"{e['id']}@2026-11-17", "back": "/calendar?start=2026-11-17", "due": "2026-12-24", "rel_n": "2", "rel_unit": "weeks", "rel_dir": "before"}
    for text, mode, due, offset in (("Day", "day", "2026-11-17", 0), ("Date", "date", "2026-12-24", None), ("Rel", "rel", "2026-11-03", -14)):
        t.post("/business/add", data={**base, "text": text, "due_mode": mode})
        x = business.load()["items"][-1]
        assert (x["text"], x["due"], x.get("due_offset")) == (text, due, offset)
    n = len(business.load()["items"])
    for bad in ({"rel_n": "x"}, {"rel_n": "400"}, {"rel_n": ""}, {"rel_unit": "years"}, {"rel_dir": "around"}):
        r = t.post("/business/add", data={**base, **bad, "text": "Bad", "due_mode": "rel"}, follow_redirects=False)
        assert r.headers["location"].startswith("/calendar") and "error=" in unquote(r.headers["location"])
    r = t.post("/business/add", data={"text": "Loose", "due_mode": "day"}, follow_redirects=False)  # no event to be relative to
    assert "tied to an event" in unquote(r.headers["location"]) and len(business.load()["items"]) == n
    iid = business.load()["items"][-1]["id"]  # the 2-weeks-before one: an edit that picks it again, beside a different date box
    t.post(f"/business/{iid}/edit", data={"due_mode": "rel", "rel_n": "14", "rel_unit": "days", "rel_dir": "before", "due": "2026-12-01"})
    x = business.get(business.load(), iid)
    assert x["due"] == "2026-11-03" and x["due_offset"] == -14
    t.post(f"/business/{iid}/edit", data={"due_mode": "date", "due": "2026-12-01", "rel_n": "3"})
    x = business.get(business.load(), iid)
    assert x["due"] == "2026-12-01" and "due_offset" not in x


def test_a_wrong_owner_on_the_calendars_add_box_goes_back_to_the_calendar(tmp_path, monkeypatch):
    from urllib.parse import unquote
    t, as_ = signed_in(tmp_path, monkeypatch, "sec")
    as_("sec")
    e, _ = night("2026-11-17")
    r = t.post("/business/add", data={"text": "Hats", "owner": "Nobody Here", "event": f"{e['id']}@2026-11-17", "back": "/calendar?start=2026-11-17",
                                      "due_mode": "day"}, follow_redirects=False)
    assert r.headers["location"].startswith("/calendar?start=2026-11-17&error=") and "No member called" in unquote(r.headers["location"])
    r = t.post("/business/add", data={"text": "Hats", "owner": "Nobody Here"}, follow_redirects=False)  # the Business page's own form
    assert r.headers["location"].startswith("/business?tab=add")


def test_the_delete_form_lists_the_tied_items_and_the_refusal_once(tmp_path, monkeypatch):
    t, as_ = signed_in(tmp_path, monkeypatch, "lee")
    _, e, s = hunt("2026-11-17", "2026-11-24")
    business.save(s)
    as_("lee")  # a leader who isn't an officer and owns neither item
    page = t.get(f"/calendar/edit?id={e['id']}&d=2026-11-17").text
    assert page.count("Hat for 2026-11-17") == page.count("Hat for 2026-11-24") == 1
    assert page.count("Delete turns the items on the dates it removes") == page.count("Ask an officer to delete this date") == 1


def test_a_done_item_reads_done_in_text_and_carries_no_box():
    i = {"text": "Order the coax", "who": "Jane D", "due": "2026-11-17", "done": True}
    assert business.item_line(i, "2026-11-17") == "Done: Order the coax — Jane D"  # the email, the feed, the minutes
    assert business.item_line(i, "2026-11-17", mark=False) == "Order the coax — Jane D"  # the pages show a ✓ Done tag
    assert business.item_line({**i, "done": False}, "2026-11-17") == "Order the coax — Jane D"
