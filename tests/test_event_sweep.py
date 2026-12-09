"""Business items tied to calendar dates: the edges (a moved or split event, a gone event, refused changes)."""
import datetime as dt
from pathlib import Path

import pytest

from club_minutes import business, console, events, web
from club_minutes.club import Club
from club_minutes.meeting import Meeting
from club_minutes.store import Archive

FIX = Path(__file__).parent / "fixtures"
PEOPLE = [{"id": "sec", "first": "Sam", "last": "Scribe", "role": "Secretary", "officer": True},
          {"id": "jane", "first": "Jane", "last": "Doe"}]


def form(**kw):
    return events.from_form({"title": "Fox Hunt", "date": "2026-11-10", "time": "20:00", "end_time": "21:00", **kw})


def hunt(*days):
    evs = []
    e = events.add(evs, "events", form(repeat="weekly"), "sec")
    events.save(evs)
    s = {"items": [], "seeded": True, "notes": []}
    for d in days:
        business.add(s, f"Hat for {d}", "sec", owner="jane", event=f"{e['id']}@{d}")
    return evs, e, s


def test_a_draft_linked_before_the_series_split_still_freezes_its_items(tmp_path):
    evs, e, s = hunt("2026-12-15")
    cl = Club(FIX / "test-club.yaml", roster=PEOPLE)
    (tmp_path / "meetings").mkdir()
    a = Archive(tmp_path / "meetings", cl)
    console.start(a, dt.date(2026, 12, 10), "sec")
    console.apply(a, "2026-12-10", {"meeting": {"sections": {"Upcoming Events": [
        {"text": "Fox Hunt", "when": "2026-12-15", "event": f"{e['id']}@2026-12-15"}]}}})
    events.change(evs, e["id"], "2026-12-08", "events", form(date="2026-12-08", title="Fox Hunt 2", repeat="weekly"), "following", s["items"])
    events.save(evs)
    business.save(s)
    got = console.submit(a, "2026-12-10").items("Upcoming Events")[0]
    assert [i["text"] for i in got.frozen] == ["Hat for 2026-12-15"] and got.event == f"{evs[1]['id']}@2026-12-15"


ICS = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:hunt@example.org\nSUMMARY:Fox Hunt\nDTSTART:{}\nEND:VEVENT\nEND:VCALENDAR\n"


def test_a_reimported_single_event_that_moved_takes_its_items_along():
    evs = []
    events.import_ics(evs, ICS.format("20261110T200000"), "events", "sec", "America/New_York", dt.date(2026, 1, 1))
    events.save(evs)
    s = {"items": [], "seeded": True, "notes": []}
    x = business.add(s, "Hat", "sec", event=f"{evs[0]['id']}@2026-11-10", due_rel="1 week after the event")
    events.import_ics(evs, ICS.format("20261111T200000"), "events", "sec", "America/New_York", dt.date(2026, 1, 1), s["items"])
    assert x["event"]["date"] == "2026-11-11" and x["due"] == "2026-11-18"


def test_an_item_whose_date_goes_says_so_and_an_item_whose_event_is_gone_can_still_be_edited():
    evs, e, s = hunt("2026-11-17")
    x = s["items"][0]
    events.delete(evs, e["id"], None, "all", s["items"])
    assert "event" not in x and x["history"][-1]["what"].startswith("changed event")
    evs, e, s = hunt("2026-11-17")
    x = s["items"][0]
    events.save([])
    business.edit(s, x["id"], "sec", text="Bigger hat")  # was a TypeError
    assert x["text"] == "Bigger hat"


def test_a_cancelled_date_takes_no_new_items():
    evs, e, s = hunt()
    e["changes"]["2026-11-17"] = {"cancelled": True, "reason": ""}
    events.save(evs)
    with pytest.raises(ValueError):
        business.add(s, "Hat", "sec", event=f"{e['id']}@2026-11-17")


def test_a_change_that_unties_someone_elses_items_needs_an_officer(monkeypatch):
    evs, e, s = hunt("2026-11-17")
    run = lambda e2, i2: events.change(e2, e["id"], "2026-11-10", "events", form(repeat=""), "all", i2)
    monkeypatch.setattr(web, "_owns_all", lambda request, items: False)
    with pytest.raises(ValueError, match="Ask an officer"):
        web._refuse_untying(None, evs, s["items"], run)
    assert s["items"][0]["event"]  # nothing was changed
    monkeypatch.setattr(web, "_owns_all", lambda request, items: True)  # an officer, or the items' owner: asked first
    with pytest.raises(web.Untying, match="off their event dates") as asked:
        web._refuse_untying(None, evs, s["items"], run)
    assert asked.value.ids == s["items"][0]["id"]
    web._refuse_untying(None, evs, s["items"], run, asked.value.ids)  # agreed: goes ahead
    business.add(s, "Raffle", "sec", event=f"{e['id']}@2026-11-17")  # tied since they agreed: asked again
    with pytest.raises(web.Untying):
        web._refuse_untying(None, evs, s["items"], run, asked.value.ids)


def test_a_damaged_file_or_line_cannot_stop_things_loading():
    (business.DATA / "event-items-from").write_text("")
    assert business.event_notes_from() == dt.date.today().isoformat()
    m = Meeting.from_markdown("---\ndate: 2026-12-10\n---\n\n## Upcoming Events\n- Fox <!-- when: 2026-12-15 --> <!-- event: abcdef0123@2026-12-15 --> <!-- items: [oops -->\n")
    assert m.items("Upcoming Events")[0].frozen == []
