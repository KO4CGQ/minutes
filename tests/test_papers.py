"""A signed application as an unchanging document: the PDF kept, the ink added once, who may open it, how long it's kept."""
import io
import time

import pypdf
import pytest
import test_applications as ta
from PIL import Image

from club_minutes import applications, branding, papers, prefs, treasurer, web
from club_minutes import club as clubmod
from club_minutes import pdf as pdfmod

env = ta.env
keep_pillow = ta._keep_pillow_strict
good, send_link = ta.good, ta.send_link


def text(data: bytes) -> str:
    return " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages).split())


@pytest.fixture
def signed(env, monkeypatch, tmp_path):
    """An application just signed, with two lines for the club."""
    club, as_, sent, _ = env
    monkeypatch.setattr(prefs, "DATA", tmp_path)
    monkeypatch.setattr(branding, "DATA", tmp_path)
    club.save_site_settings({("membership", "club_lines"): ["Secretary signature", "Date", "Treasurer signature"]})
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    return club, as_, token, applications.find(token)["id"]


def item():
    return applications.load()["items"][0]


def make_member(aid, mid="n0cccc"):
    with applications.edit() as items:
        items[0]["state"], items[0]["club"]["voted"] = "candidate", "2026-11-12"
    applications.became_member(aid, mid)


def test_the_paper_is_made_when_signed_and_never_drawn_again(signed, monkeypatch):
    club, as_, _, aid = signed
    p = papers.path(aid)
    first = p.read_bytes()
    assert p.stat().st_mode & 0o777 == 0o600 and item()["slots"]["sponsor"] and "Pat Visitor" in text(first)
    # an app update that draws it otherwise, a rebrand, a new name, new words: none of it reaches the paper
    monkeypatch.setattr(pdfmod, "application_base", lambda *a, **k: pytest.fail("drawn again"))
    b = io.BytesIO()
    Image.new("RGB", (40, 40)).save(b, "PNG")
    branding.save("logo", b.getvalue())
    club.save_site_settings({("club", "name"): "Renamed Club", ("membership", "sponsor_confirms"): "Other words.", ("membership", "pdf_order"): "after"})
    assert papers.read(club, aid) == first
    page = as_("n0cccc").get(f"/applications/{aid}/sponsor").text
    assert "Other words." not in page and "good character" in page  # the sponsor confirms the words on the paper
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "yes"})
    second = papers.read(club, aid)
    assert "Bob Member N0CCCC" in text(second) and "Renamed" not in text(second) and item()["sponsor"]["confirmed"] == item()["doc"]["confirms"]
    assert [x for x in text(first).split() if x not in text(second).split()] == []  # all that was there still is
    assert papers.read(club, aid) == second == papers.path(aid).read_bytes()  # added once
    club.members["n0cccc"].first = "Robert"
    assert papers.read(club, aid) == second


def test_each_place_is_written_on_once_and_a_lost_file_is_made_again(signed, caplog):
    club, _, _, aid = signed
    with applications.edit() as items:
        applications.ink(items[0], "voted", "Nov 12, 2026")
        applications.ink(items[0], "voted", "Jan 1, 2041")  # already written on
        applications.ink(items[0], "nowhere", "Lost")  # no such place: left out
        applications.ink(items[0], "fee", "")  # nothing to write
    assert "Nov 12, 2026" in text(papers.read(club, aid)) and "2041" not in text(papers.read(club, aid))
    assert all(i["done"] for i in item()["ink"]) and len(item()["ink"]) == 2
    papers.path(aid).unlink()
    assert "Nov 12, 2026" in text(papers.read(club, aid)) and "missing" in caplog.text  # with its ink


def test_a_crash_or_an_older_record_never_adds_ink_twice_and_a_failure_leaves_the_paper(signed, monkeypatch, caplog):
    club, *_, aid = signed
    with applications.edit() as items:
        applications.ink(items[0], "voted", "Nov 12, 2026")
    once = papers.read(club, aid)
    with applications.edit() as items:
        items[0]["ink"][0].pop("done")  # the record lost that it was added
    assert papers.read(club, aid) == once and text(once).count("Nov 12, 2026") == 1
    with applications.edit() as items:
        applications.ink(items[0], "initiated", "Nov 13, 2026")
    real = pdfmod.stamp
    monkeypatch.setattr(pdfmod, "stamp", lambda *a: 1 / 0)
    assert papers.read(club, aid) == once and "couldn't add" in caplog.text  # still there to open
    monkeypatch.setattr(pdfmod, "stamp", real)
    assert "Nov 13, 2026" in text(papers.read(club, aid))  # and added once it works again


def test_the_clean_up_deletes_nothing_when_the_record_is_missing_or_damaged(signed):
    club, *_, aid = signed
    with applications.edit() as items:
        items.insert(0, "damaged")
    left = papers.path(aid).with_name(f".{aid}.pdf.abc.tmp")  # a write a crash stopped
    left.write_bytes(b"x")
    papers.daily(club)
    assert papers.path(aid).exists() and not left.exists() and papers.read(club, aid)
    applications._path().unlink()
    papers.daily(club)
    assert papers.path(aid).exists()


def test_typed_text_is_never_markup_on_the_paper(signed):
    club, *_, aid = signed
    with applications.edit() as items:
        applications.ink(items[0], "voted", "<b>x</b>&<img src=file:///etc/passwd>")
    assert "<b>x</b>&<img src=file:///etc/passwd>" in text(papers.read(club, aid))


def test_the_fees_are_added_overnight_then_fixed(signed, monkeypatch):
    club, *_, aid = signed
    make_member(aid)
    paid = [{"member": "n0cccc", "kind": "initiation", "date": "2026-11-20"}]
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": paid})
    assert "Nov 20, 2026" not in text(papers.read(club, aid))  # not until the night's job
    paid[0]["date"] = "2026-11-21"  # a same-day slip put right first
    papers.daily(club)
    assert "Nov 21, 2026" in text(papers.read(club, aid))
    paid[0]["date"] = "2027-03-03"  # corrected afterwards: the paper stays
    paid.append({"member": "n0cccc", "kind": "certificate", "date": "2028-05-05"})
    papers.daily(club)
    got = text(papers.read(club, aid))
    assert "Nov 21, 2026" in got and "Mar 3, 2027" not in got and "May 5, 2028" in got


def test_an_officer_signs_a_line_in_the_app_once(signed):
    club, as_, _, aid = signed
    prefs.save_settings("n0aaaa", {"signature": "reenie"})
    sign = lambda who, n: as_(who).post(f"/applications/{aid}/sign", data={"line": n}, follow_redirects=False)
    assert applications.signable(item()) == []  # not before the vote
    assert "can%27t%20be%20signed" in sign("n0aaaa", "0").headers["location"]
    make_member(aid)
    assert [x for _, x in applications.signable(item())] == ["Secretary signature", "Treasurer signature"]
    assert sign("n0cccc", "0").status_code == 403  # a member can't, least of all on their own
    assert "Sign: Secretary signature" in as_("n0aaaa").get("/members/n0cccc").text
    for n in ("1", "7", "x", "-1"):  # the Date line, none, not a number
        assert "error=" in sign("n0aaaa", n).headers["location"]
    assert "note=Signed" in sign("n0aaaa", "0").headers["location"] and "error=" in sign("n0aaaa", "0").headers["location"]  # once
    got = text(papers.read(club, aid))
    assert item()["ink"][-2]["by"] == "n0aaaa" and item()["ink"][-2]["at"]  # who, and when
    assert "Jane Doe" in got and item()["ink"][-2]["font"] == "reenie" and item()["ink"][-1]["slot"] == "line-1"  # and the date beside it
    with applications.edit() as items:
        items[0]["member"] = "n0aaaa"
    with pytest.raises(ValueError, match="Someone else"):
        applications.sign_line(club, aid, "n0aaaa", 2)


def test_a_member_opens_their_own_application_and_no_one_elses(signed):
    _, as_, _, aid = signed
    make_member(aid)
    url = f"/applications/{aid}/pdf"
    assert as_("n0cccc").get(url).content[:4] == b"%PDF" and as_("n0aaaa").get(url).status_code == 200
    assert as_("n0bbbb").get(url).status_code == 404  # another member
    for who in ("n0dddd", None):  # someone who left, no one signed in: the sign-in page
        assert as_(who).get(url, follow_redirects=False).status_code == 303
    assert "Your membership application" in as_("n0cccc").get("/profile").text and url in as_("n0cccc").get("/members/n0cccc").text
    assert "Your membership application" not in as_("n0bbbb").get("/profile").text
    with applications.edit() as items:
        items[0]["state"] = "candidate"  # not a member yet: not theirs to open
    assert as_("n0cccc").get(url).status_code == 404


def test_each_outcome_is_kept_as_long_as_the_club_says(signed):
    club, *_, aid = signed
    day, now = 86400, time.time()
    club.save_site_settings({("membership", "keep_turned_n"): 2, ("membership", "keep_turned_unit"): "years", ("membership", "reapply_months"): 24,
                             ("membership", "keep_withdrawn_n"): 10})
    applications.turn_down(aid, now)
    assert applications.purge(club, now + 700 * day) == 0 and "form" in item()  # 2 years, answers and all
    with applications.edit() as items:
        items[0]["state"] = "withdrawn"
    assert applications.purge(club, now + 9 * day) == 0 and applications.purge(club, now + 11 * day) == 1
    papers.daily(club)
    assert not papers.path(aid).exists()  # the PDF goes with it


def test_a_turned_down_one_loses_its_answers_and_paper_first(signed):
    club, *_, aid = signed
    now = time.time()
    applications.turn_down(aid, now)
    assert applications.purge(club, now + 91 * 86400) == 1
    assert item()["email"] and not set(item()) & {"form", "answers", "ink", "slots", "doc"}
    papers.daily(club)
    assert not papers.path(aid).exists() and papers.read(club, aid) is None


def test_a_members_application_while_a_member_after_leaving_or_from_signing(signed):
    club, *_, aid = signed
    day, now = 86400, time.time()
    make_member(aid)
    assert applications.purge(club, now + 3650 * day) == 0  # still a member
    club.members["n0cccc"].status = "Inactive"
    applications.purge(club, now)
    assert item()["left"]
    club.members["n0cccc"].status = "Active"  # back: the clock starts over
    applications.purge(club, now + 80 * day)
    assert "left" not in item()
    club.members["n0cccc"].status = "Silent Key"
    applications.purge(club, now + 100 * day)
    (prefs.DATA / "purge-hold.json").write_text('{"n0cccc": {"date": "2026-12-01"}}')  # a big night an admin hasn't confirmed
    assert applications.purge(club, now + 900 * day) == 0
    (prefs.DATA / "purge-hold.json").unlink()
    people = dict(club.members)
    club.members.clear()  # a roster that didn't load isn't everyone leaving
    assert applications.purge(club, now + 900 * day) == 0
    club.members.update(people)
    club.save_site_settings({("membership", "keep_member"): "left", ("membership", "keep_member_n"): 7})
    club.members.update(people)
    assert applications.purge(club, now + (100 + 6 * 365) * day) == 0  # seven years after they left
    club.save_site_settings({("membership", "keep_member"): "signed", ("membership", "keep_member_n"): 1})
    assert applications.purge(club, now + 360 * day) == 0 and applications.purge(club, now + 370 * day) == 1


def test_the_kept_settings_are_checked(signed, monkeypatch):
    club, as_, *_ = signed
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    form = {"invite_after_visits": "3", "link_days": "30", "listed_days": "0", "listed_by": "days", "reapply_months": "24", "keep_days": "90", "vote_passes": "unanimous",
            "invite": "Hi {link}", "keep_member": "left", "keep_member_n": "7", "keep_member_unit": "years", "keep_turned_n": "2", "keep_turned_unit": "years"}
    admin = as_("n0bbbb")
    assert "from 1 to 1200" in admin.post("/admin/site/membership", data=form | {"keep_turned_n": "0"}).text
    assert "pick from the lists" in admin.post("/admin/site/membership", data=form | {"keep_member_unit": "centuries"}).text
    admin.post("/admin/site/membership", data=form)
    assert club.membership["keep_member"] == "left" and applications.kept_for(club.membership, "turned") == 24 * applications.MONTH
    assert "How long applications are kept" in admin.get("/admin/site/membership").text
    for bad in ({"keep_member": "ever"}, {"keep_turned_n": 0}, {"keep_withdrawn_unit": "x"}):
        with pytest.raises(ValueError):
            clubmod._membership(bad)


def test_a_sponsors_no_stays_off_the_paper_and_an_officer_asks_another(signed):
    club, as_, _, aid = signed
    first = papers.read(club, aid)
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "no"})
    assert papers.read(club, aid) == first and item()["ink"] == [] and item()["state"] == "declined"
    page = as_("n0aaaa").get("/guests").text
    assert "Bob Member can't" in page.replace("&#39;", "'") and "Ask this sponsor" in page
    ask = lambda who, m: as_(who).post(f"/applications/{aid}/ask", data={"member": m}, follow_redirects=False)
    assert "pick%20someone%20else" in ask("n0aaaa", "n0cccc").headers["location"]  # not the one who said no
    assert ask("n0cccc", "n0bbbb").status_code == 403  # nor by just any member
    ask("n0aaaa", "n0bbbb")
    assert item()["state"] == "submitted" and item()["sponsor"]["answer"] is None and item()["sponsor"]["declined"] == ["n0cccc"]
    assert "doesn't need your answer" in as_("n0cccc").get(f"/applications/{aid}/sponsor").text.replace("&#39;", "'")
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "yes"})  # too late: it isn't theirs now
    assert item()["state"] == "submitted"
    as_("n0bbbb").post(f"/applications/{aid}/sponsor", data={"answer": "yes"})
    got = text(papers.read(club, aid))
    assert item()["state"] == "candidate" and "Tom Tester" in got and "Signed electronically" in got and "declined" not in got


def test_applying_again_makes_a_new_paper(signed):
    club, as_, _, aid = signed
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "no"})
    with applications.edit() as items:
        applications.ink(items[0], "voted", "Nov 12, 2026")
    first = papers.read(club, aid)
    with applications.edit() as items:
        items[0].update(state="sent", used=None, token_hash=applications._hash("t"), expires=int(time.time()) + 9999)
    as_(None).post("/apply/t", data=good(club, "t"))
    again = papers.read(club, aid)
    assert again != first and "Nov 12, 2026" not in text(again) and item()["ink"] == []
