"""Business items attached to one date of a calendar event: they follow the event, show with it, and reach the minutes."""
import datetime as dt
from pathlib import Path

from club_minutes import business, calview, console, events
from club_minutes.club import Club
from club_minutes.meeting import Item, Meeting
from club_minutes.store import Archive

FIX = Path(__file__).parent / "fixtures"
PEOPLE = [{"id": "sec", "first": "Sam", "last": "Scribe", "role": "Secretary", "officer": True},
          {"id": "jane", "first": "Jane", "last": "Doe"}]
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
    assert at(s)[0] is None and s["items"][0]["due"] == "2026-11-17"  # an ordinary business item again, due date kept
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
    assert len(hit.items) == 1 and hit.items[0]["line"].startswith("☐ Hat for 2026-11-17 — ") and "due" in hit.items[0]["line"]
    assert not [x for x in got if x.title.endswith("(due)")]  # no separate "Due" line for an attached item
    feed = calview.ics(got, "Club", "America/New_York", members=True).replace("\r\n ", "")
    assert "☐ Hat for 2026-11-17" in feed
    assert "Hat for" not in calview.ics(calview.entries(c, Archive(events.DATA, c), None, *NOV, public=True)[0], "Club", "America/New_York")
    s["items"][0]["status"] = "done"
    business.save(s)
    got = calview.entries(c, Archive(events.DATA, c), "sec", *NOV)[0]
    assert next(x for x in got if x.key == "2026-11-17").items[0]["line"].startswith("☑ ")  # done stays, ticked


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
    assert x["event"] == {"id": e["id"], "date": "2026-11-17"} and x["due"] == "2026-11-17"  # due starts as the event's day
    business.edit(s, x["id"], "sec", event="")
    assert "event" not in x and x["due"] == "2026-11-17"


def test_minutes_keep_the_items_of_an_event_and_older_minutes_read_as_they_did():
    _, e, s = hunt("2026-12-15")
    x = s["items"][0]
    x["opened"] = "2026-11-01"
    c = club()
    (business.DATA / "event-items-from").write_text("2026-12-01")
    assert "for the Fox Hunt" in business.sections(s, c, "2026-12-10")["Old Business"][0][0]
    (business.DATA / "event-items-from").write_text("2026-12-11")  # the update came after this meeting
    assert "for the" not in business.sections(s, c, "2026-12-10")["Old Business"][0][0]
    assert business.sections(s, c, "2026-12-10")["Old Business"][0][0] == "Hat for 2026-12-15 (Jane, due Dec 15)"  # as it always read
    frozen = [{"text": "Hat --> <b>", "who": "Jane D", "due": "2026-12-18", "done": True}]
    m = Meeting(date=dt.date(2026, 12, 10), status="published", sections={"Upcoming Events": [
        Item("Fox Hunt", when="2026-12-15", event=f"{e['id']}@2026-12-15", frozen=frozen), Item("Old-style event", when="2026-12-20")]})
    back = Meeting.from_markdown(m.to_markdown())
    assert back.items("Upcoming Events")[0].frozen == frozen and back.items("Upcoming Events")[0].event == f"{e['id']}@2026-12-15"
    assert back.items("Upcoming Events")[0].text == "Fox Hunt" and back.items("Upcoming Events")[1].frozen == []
    assert back.items("Upcoming Events")[0].checklist == ["☑ Hat --> <b> — Jane D, due Dec 18"]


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
