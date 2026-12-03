"""Membership applications: the emailed link, the form, the sponsor, who may send, see and download, the purge, the settings."""
import datetime as dt
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import urlencode

import pypdf
import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from club_minutes import applications, web
from club_minutes import club as clubmod
from club_minutes import pdf as pdfmod
from club_minutes.auth import Auth
from club_minutes.club import Club

FIX = Path(__file__).parent / "fixtures"
PEOPLE = [{"id": "n0aaaa", "first": "Jane", "last": "Doe", "role": "Secretary", "officer": True, "email": "jane@example.org", "status": "Active"},
          {"id": "n0bbbb", "first": "Tom", "last": "Tester", "role": "Treasurer", "officer": True, "email": "tom@example.org", "status": "Active"},
          {"id": "n0cccc", "first": "Bob", "last": "Member", "callsign": "N0CCCC", "email": "bob@example.org", "status": "Active"},
          {"id": "n0dddd", "first": "Sam", "last": "Gone", "status": "Inactive"}]
GUESTS = [{"name": "Pat Visitor", "names": ["Pat Visitor"], "callsign": None, "visits": [("2026-10-01", ""), ("2026-10-08", ""), ("2026-10-15", "")], "member": None},
          {"name": "New Face", "names": ["New Face"], "callsign": None, "visits": [("2026-10-15", "")], "member": None}]
QUESTIONS = [{"label": "Been to a meeting before?", "type": "yesno"},
             {"label": "Which modes?", "type": "several", "options": ["Voice", "Digital"]},
             {"label": "Why join?", "type": "short"},
             {"label": "Tell us more", "type": "long"},
             {"label": "Bands", "type": "grid", "rows": ["20 m", "2 m"], "cols": ["Fixed", "Portable"]},
             {"label": "Best time?", "type": "one", "options": ["Mornings", "Evenings"]}]


@pytest.fixture(autouse=True)
def _keep_pillow_strict(monkeypatch):
    """Making a PDF imports weasyprint, which turns on Pillow's reading of cut-off pictures for the rest of the run."""
    from PIL import ImageFile
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", ImageFile.LOAD_TRUNCATED_IMAGES)


@pytest.fixture
def env(tmp_path, monkeypatch):
    club = Club(FIX / "test-club.yaml", roster=PEOPLE)
    authn = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", authn)
    monkeypatch.setattr(web.archive, "club", club)
    monkeypatch.setattr(web.archive, "guests", lambda: GUESTS)
    for mod in (applications, clubmod, web):
        monkeypatch.setattr(mod, "DATA", tmp_path)
    sent = []
    monkeypatch.setattr(applications.auth, "send_email", lambda to, subject, body, **kw: sent.append(
        {"to": to, "subject": subject, "body": body, "files": [a[0] for a in kw.get("attachments", ())]}))
    club.save_site_settings({("membership", "questions"): QUESTIONS})

    def as_(who):
        c = TestClient(web.app, client=("203.0.113.6", 5000))
        if who:
            c.cookies.set(web.COOKIE, authn.new_session(who))
        return c
    return club, as_, sent, tmp_path


def send_link(as_, sent, who="n0aaaa", email="pat@example.org"):
    r = as_(who).post("/guests/apply", data={"guest": "Pat Visitor", "email": email}, follow_redirects=False)
    found = re.search(r"/apply/([\w-]+)", sent[-1]["body"]) if sent else None
    return r, found and found.group(1)


def good(club, token, **over):
    data = {"name": "Pat Visitor", "callsign": "n0call", "first_licensed": "1998", "license_class": "General", "expires": "2030-01-31",
            "street": "123 Main St", "city": "Anytown", "state": "OH", "zip": "45000", "phone": "555-0100", "email": "pat@example.org",
            "occupation": "Nurse", "q0": "Yes", "q1": ["Digital"], "q2": "Friends", "q3": "Line one\nLine two", "q4": ["0.0", "1.1"], "q5": "Evenings",
            "accept": "1", "signature": "pat  VISITOR", "sponsor": " bob  MEMBER ", "qh": applications.qhash(club)}
    return data | over


def test_the_link_is_stored_hashed_expires_and_works_once(env):
    club, as_, sent, tmp = env
    r, token = send_link(as_, sent)
    assert r.status_code == 303 and "note=" in r.headers["location"] and sent[-1]["to"] == "pat@example.org"
    raw = (tmp / "applications.json").read_text()
    assert token not in raw and applications._hash(token) in raw and (tmp / "applications.json").stat().st_mode & 0o777 == 0o600
    anon = as_(None)
    assert 'name="signature"' in anon.get(f"/apply/{token}").text and anon.get("/apply/not-a-link").status_code == 404
    _, again = send_link(as_, sent)  # sending again replaces the old link
    assert again != token and anon.get(f"/apply/{token}").status_code == 404 and anon.get(f"/apply/{again}").status_code == 200
    assert len(json.loads(raw)["items"]) == 1
    late = applications.find(again)["expires"] + 1
    assert not applications.usable(applications.find(again), late) and applications.usable(applications.find(again))
    assert anon.post(f"/apply/{again}", data=good(club, again)).status_code == 200  # used...
    assert anon.post(f"/apply/{again}", data=good(club, again)).status_code == 404  # ...once
    done = anon.post(f"/apply/{token}/pdf")  # (GET only)
    mine = anon.get(f"/apply/{again}/pdf")  # the applicant's own copy, from the thank-you page
    assert mine.status_code == 200 and mine.content.startswith(b"%PDF") and mine.headers["cache-control"] == "no-store"
    assert anon.get(f"/apply/{token}/pdf").status_code == 404 and done.status_code == 405  # the replaced link has no form
    with applications.edit() as items:
        items[0]["signed"]["at"] -= applications.OWN_COPY_SECONDS + 1
    assert anon.get(f"/apply/{again}/pdf").status_code == 404  # an hour later: gone


def test_on_paper_every_question_has_a_number_and_says_when_to_answer_it():
    def q(qid, type_="yesno", *when, **more):
        return {"id": qid, "label": qid, "type": type_, **({"show_if": [{"q": a, "is": b} for a, b in when]} if when else {}), **more}
    got = applications.on_paper([q("a"), q("b", "several", ("a", "Yes"), options=["Solar", "Wind"]), q("c", "short", ("b", "Solar"), ("b", "Wind")), q("d", "short", ("a", "No")),
                                 q("e", "yesno", ("license_class", "General"), ("license_class", "Amateur Extra")), q("f", "short", ("e", "No")), q("g", "short", ("a", "Yes"), ("e", "No")), q("h")])
    assert [(x["n"], x["cond"], x["sub"]) for x in got] == [
        ("1", "", False), ("1a", "If Yes to 1", True), ("1a-1", "If Solar or Wind in 1a", True), ("1b", "If No to 1", True),
        ("2", "Only if your license class is General or Amateur Extra", False), ("2a", "If No to 2", True), ("3", "If Yes to 1, or if No to 2", False), ("4", "", False)]


def test_the_blank_application_prints_every_question_for_leaders_and_those_who_handle_applications(env):
    club, as_, _, tmp = env
    club.save_site_settings({("membership", "questions"): [*QUESTIONS, {"id": "askif1", "label": "Which antenna?", "type": "short", "show_if": [{"q": "license_class", "is": "General"}]}],
                             ("membership", "directory"): True, ("membership", "fields"): {**club.membership["fields"], "occupation": "hidden"}})
    assert '/applications/blank' in as_("n0bbbb").get("/guests").text and "/applications/blank" not in as_("n0cccc").get("/guests").text
    assert as_("n0cccc").get("/applications/blank").status_code == 403 and as_(None).get("/applications/blank", follow_redirects=False).status_code != 200
    r = as_("n0aaaa").get("/applications/blank")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and not (tmp / "applications.json").exists()
    text = " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(r.content)).pages).split())
    for words in (*(x["label"] for x in QUESTIONS), "Which antenna?", "Only if your license class is General", "Voice", "20 m", "None yet", "Signature of the applicant", "Signature of the sponsor", "Printed name and callsign", "Prefer to apply online? Ask a club officer for a link.",
                  "Date voted on", club.membership["accept"]):
        assert words in text, words
    assert "occupation" not in text.lower() and "members may see" in text.lower() and "(no answer)" not in text
    for order in ("before", "after"):
        club.save_site_settings({("membership", "pdf_order"): order})
        text = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application_blank(club))).pages)
        assert (text.index("Why join?") < text.index("Signature of the sponsor")) == (order == "before")


def emailed_code(sent):
    return re.search(r"Your code is (\d{6})", sent[-1]["body"]).group(1)


def test_a_changed_email_is_confirmed_with_a_code_before_anything_is_kept(env):
    club, as_, sent, tmp = env
    _, token = send_link(as_, sent)
    anon, new = as_(None), {"email": "Pat.New@example.org"}
    assert 'name="code"' not in anon.get(f"/apply/{token}").text
    r = anon.post(f"/apply/{token}", data=good(club, token, **new))
    assert r.status_code == 400 and 'name="code"' in r.text and 'value="123 Main St"' in r.text and sent[-1]["to"] == "Pat.New@example.org"
    code, raw = emailed_code(sent), (tmp / "applications.json").read_text()
    assert code not in raw and "Pat.New" not in raw and "123 Main St" not in raw and applications.usable(applications.find(token))
    n = len(sent)
    assert "Type the code" in anon.post(f"/apply/{token}", data=good(club, token, **new)).text and len(sent) == n  # no second email
    wrong = "000000" if code != "000000" else "111111"
    assert "isn&#39;t the code" in anon.post(f"/apply/{token}", data=good(club, token, **new, code=wrong)).text
    other = anon.post(f"/apply/{token}", data=good(club, token, email="else@example.org", code=code))  # the code is for its own address
    assert other.status_code == 400 and sent[-1]["to"] == "else@example.org"
    anon.post(f"/apply/{token}", data=good(club, token, **new))
    code = emailed_code(sent)
    sent.clear()
    assert anon.post(f"/apply/{token}", data=good(club, token, email="pat.new@example.org", code=f" {code[:3]} {code[3:]}")).status_code == 200
    a = applications.find(token)
    assert (a["state"], a["email"], a["invited"]) == ("submitted", "pat.new@example.org", "pat@example.org") and "code" not in a
    officers = next(s for s in sent if s["subject"].startswith("Membership application"))
    assert "Invited as Pat Visitor, pat@example.org" in officers["body"]
    notice = [s for s in sent if s["to"] == "pat@example.org"]
    assert len(notice) == 1 and "pat.new" not in notice[0]["body"] and [s for s in sent if s["to"] == "pat.new@example.org"]
    page = as_("n0aaaa").get("/guests").text
    assert "Invited as Pat Visitor, pat@example.org. The application says Pat Visitor, pat.new@example.org." in page
    assert "pat@example.org" not in as_("n0bbbb").get("/guests").text  # a roster keeper: not who receives applications
    text = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages)
    assert "pat.new@example.org" in text and "pat@example.org" not in text  # the PDF: only what they signed
    applications.turn_down(a["id"])
    for email in ("pat@example.org", "PAT.NEW@example.org"):
        assert applications.turned_down_recently(club, "Someone Else", email)


def test_a_code_expires_and_wrong_tries_and_codes_run_out(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)

    def go(now=None, **over):
        with pytest.raises(ValueError) as e:
            applications.submit(club, token, FormData(list(good(club, token, email="new@example.org", q1="Digital", q4="0.0", **over).items())), now)
        return str(e.value)
    go()
    code = emailed_code(sent)
    assert "emailed a code" in go(time.time() + applications.CODE_SECONDS + 1, code=code)  # too late: a new one is sent
    for _ in range(applications.CODE_TRIES):
        assert "isn't the code" in go(code="1")
    assert "emailed a code" in go(code=emailed_code(sent))  # even the right one, after that many wrong
    for _ in range(applications.CODES - 3):
        assert "emailed a code" in go(newcode="1")
    n = len(sent)
    assert "No more codes" in go(newcode="1")
    assert len(sent) == n
    send_link(as_, sent)  # a new link starts again
    assert "codes" not in applications.load()["items"][0] and "code" not in applications.load()["items"][0]


def test_a_code_whose_email_fails_says_so(env, monkeypatch):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)

    def down(*a, **k):
        raise OSError("no mail")
    monkeypatch.setattr(applications.auth, "send_email", down)
    r = as_(None).post(f"/apply/{token}", data=good(club, token, email="new@example.org"))
    assert r.status_code == 400 and "couldn&#39;t be sent" in r.text and 'name="newcode"' in r.text


def test_the_form_is_checked_and_each_kind_of_question_is_stored(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    anon = as_(None)
    for over, why in (({"signature": "Someone Else"}, "Type your full name"), ({"accept": ""}, "Tick that you accept"),
                      ({"email": "nope"}, "email address"), ({"email": "pat@example.org,else"}, "email address"), ({"zip": ""}, "ZIP code is needed"), ({"first_licensed": "1800"}, "a year"),
                      ({"expires": "soon"}, "isn&#39;t a date"), ({"license_class": "Wizard"}, "license class"), ({"q0": ""}, "Please answer"),
                      ({"q1": ["Smoke signals"]}, "isn&#39;t one of the choices"), ({"q4": ["9.9"]}, "isn&#39;t in the grid"),
                      ({"q5": ""}, "Please answer: Best time?"), ({"q5": "Noon"}, "Please answer: Best time?"),
                      ({"qh": "stale"}, "changed its questions"), ({"name": "x" * 101}, "too long"),
                      ({"name": "Jane https://evil.example", "signature": "Jane https://evil.example"}, "web address")):
        r = anon.post(f"/apply/{token}", data=good(club, token, **over))
        assert r.status_code == 400 and why in r.text, why
        assert 'value="123 Main St"' in r.text  # what was typed is kept
    assert applications.usable(applications.find(token))
    sent.clear()
    assert anon.post(f"/apply/{token}", data=good(club, token)).status_code == 200
    a = applications.find(token)
    assert a["state"] == "submitted" and a["form"]["callsign"] == "N0CALL" and (a["signed"]["name"], a["signed"]["at"]) == ("pat VISITOR", a["used"])
    assert a["answers"] == [{"label": "Been to a meeting before?", "type": "yesno", "value": "Yes"},
                            {"label": "Which modes?", "type": "several", "value": ["Digital"]},
                            {"label": "Why join?", "type": "short", "value": "Friends"},
                            {"label": "Tell us more", "type": "long", "value": "Line one\nLine two"},
                            {"label": "Bands", "type": "grid", "value": {"cols": ["Fixed", "Portable"], "rows": {"20 m": ["Fixed"], "2 m": ["Portable"]}}},
                            {"label": "Best time?", "type": "one", "value": "Evenings"}]
    assert a["sponsor"] == {"typed": "bob MEMBER", "id": "n0cccc", "asked": a["used"], "answer": None, "at": None} and a["statement"] == club.membership["statement"]
    by = {m["to"] if isinstance(m["to"], str) else m["to"][0]: m for m in sent}  # the sponsor, the Secretary and the applicant
    assert set(by) == {"bob@example.org", "jane@example.org", "pat@example.org"}
    assert not any(m["files"] for m in sent) and "/guests" in by["jane@example.org"]["body"]  # no PDF by email: it stays in the app
    from club_minutes import pdf
    assert pdf.application(club, a).startswith(b"%PDF")
    said = a["accepted"]  # the sentence as worded that day: a later rewording leaves it, and the PDF shows it
    assert said == clubmod.DEFAULT_ACCEPT
    club.membership["accept"] = "I agree to something else."
    assert applications.find(token)["accepted"] == said
    text = " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf.application(club, a))).pages).split())
    assert "Agreed to: " + said in text and "something else" not in text


def test_fields_hidden_are_ignored_required_are_enforced_and_bad_settings_refused(env):
    club, _, _, _ = env
    club.membership["fields"] = {**clubmod.FIELD_DEFAULTS, "callsign": "required", "phone": "hidden", "street": "hidden"}
    from starlette.datastructures import FormData

    def form(**over):  # a list value is several fields of the same name, as a browser sends
        return FormData([(k, x) for k, v in good(club, "t", **over).items() for x in (v if isinstance(v, list) else [v])])
    with pytest.raises(ValueError, match="Callsign is needed"):
        applications.check(club, form(callsign=""))
    f, _, _ = applications.check(club, form())
    assert f["phone"] == "" and f["street"] == "" and f["callsign"] == "N0CALL" and f["city"] == "Anytown"
    assert applications.check(club, form(license_class=applications.NO_LICENSE))[0]["license_class"] == applications.NO_LICENSE  # optional: allowed
    club.membership["fields"]["license_class"] = "required"
    with pytest.raises(ValueError, match="asks for a license"):
        applications.check(club, form(license_class=applications.NO_LICENSE))
    club.membership["fields"]["sponsor"] = "required"
    with pytest.raises(ValueError, match="Your sponsor is needed"):
        applications.check(club, form(sponsor=""))
    club.membership["fields"]["sponsor"] = "hidden"
    assert applications.check(club, form(sponsor="Jane Doe"))[2] == ""  # not asked: never read; officers pick one
    for bad in ({"phone": "maybe"}, {"fax": "hidden"}):
        with pytest.raises(ValueError, match="fields maps"):
            clubmod._membership({"fields": bad})


def test_only_the_right_people_send_see_and_download(env):
    club, as_, sent, _ = env
    assert as_("n0cccc").post("/guests/apply", data={"guest": "Pat Visitor", "email": "p@example.org"}).status_code == 403
    assert "Send the application" not in as_("n0cccc").get("/guests").text
    assert "Send the application" in as_("n0bbbb").get("/guests").text  # the Treasurer keeps the roster
    r, token = send_link(as_, sent, "n0bbbb")
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert "Application sent" in as_("n0bbbb").get("/guests").text and "Application sent" not in as_("n0cccc").get("/guests").text
    assert "visited%20enough" in as_("n0aaaa").post("/guests/apply", data={"guest": "New Face", "email": "n@example.org"}, follow_redirects=False).headers["location"]
    as_(None).post(f"/apply/{token}", data=good(club, token))
    aid = applications.find(token)["id"]
    assert as_("n0aaaa").get(f"/applications/{aid}/pdf").content.startswith(b"%PDF")  # the Secretary receives them
    for who in ("n0bbbb", "n0cccc"):
        assert as_(who).get(f"/applications/{aid}/pdf").status_code == 404
    assert f"/applications/{aid}/pdf" in as_("n0aaaa").get("/guests").text and f"/applications/{aid}/pdf" not in as_("n0bbbb").get("/guests").text
    assert as_(None).get(f"/applications/{aid}/pdf", follow_redirects=False).status_code == 303


def test_the_sponsor_confirms_or_declines(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    aid = applications.find(token)["id"]
    assert as_("n0aaaa").get(f"/applications/{aid}/sponsor").status_code == 404  # only the sponsor
    assert as_("n0aaaa").post(f"/applications/{aid}/sponsor", data={"answer": "yes"}).status_code == 404
    page = as_("n0cccc").get(f"/applications/{aid}/sponsor").text
    assert "Sign as sponsor of Pat Visitor" in page and "on the application as your signature" in page and "I can't sponsor them" in page and "What happens next" not in page
    home = as_("n0cccc").get("/").text  # the request waits on the sponsor's Home too, and nobody else's
    assert "has asked you to sponsor" in home and f"/applications/{aid}/sponsor" in home and f"/applications/{aid}/sponsor" not in as_("n0aaaa").get("/").text
    sent.clear()
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "no"})
    a = applications.find(token)
    assert a["state"] == "declined" and a["sponsor"]["answer"] == "no" and [m["to"] for m in sent] == [["jane@example.org"], "pat@example.org"] and not sent[0]["files"] and "couldn't confirm" in sent[1]["body"]
    _, new = send_link(as_, sent)  # a new link: pick another sponsor
    assert new != token and applications.find(new)["state"] == "sent" and applications.find(new)["id"] == aid
    as_(None).post(f"/apply/{new}", data=good(club, new))
    sent.clear()
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "yes"})
    a = applications.find(new)
    assert f"/applications/{aid}/sponsor" not in as_("n0cccc").get("/").text  # answered: gone from Home
    assert "What happens next" in as_("n0cccc").get(f"/applications/{aid}/sponsor").text
    assert a["state"] == "candidate" and a["sponsor"]["answer"] == "yes" and a["sponsor"]["at"] and not sent[0]["files"] and "/guests" in sent[0]["body"]  # a link, not the PDF again
    assert send_link(as_, sent)[0].headers["location"].startswith("/guests?error=")  # applied already


def test_turned_down_waits_and_the_purge_deletes_after_the_days(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    now = time.time()
    day = 86400
    assert applications.purge(club, now + 119 * day) == 0 and applications.purge(club, now + 125 * day) == 1  # 30 days of link + 90 kept
    assert applications.load()["items"] == []
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    aid = applications.find(token)["id"]
    applications.turn_down(aid, now)
    assert applications.turned_down_recently(club, "pat visitor", "other@example.org", now + day)  # by name
    assert applications.turned_down_recently(club, "Someone Else", "PAT@example.org", now + day)  # by email
    r, _ = send_link(as_, sent)
    assert "turned%20them%20down" in r.headers["location"]
    assert applications.purge(club, now + 89 * day) == 0
    assert applications.purge(club, now + 91 * day) == 1  # answers gone, name and email kept for the 24 months
    stub = applications.load()["items"][0]
    assert "form" not in stub and "answers" not in stub and stub["state"] == "turned_down" and stub["email"] == "pat@example.org"
    assert applications.turned_down_recently(club, "Pat Visitor", "x@example.org", now + 700 * day)
    assert not applications.turned_down_recently(club, "Pat Visitor", "x@example.org", now + 800 * day)
    assert applications.purge(club, now + 800 * day) == 1 and applications.load()["items"] == []
    send_link(as_, sent)  # allowed again; a withdrawn one is deleted whole
    applications.withdraw(applications.load()["items"][0]["id"], now + 800 * day)
    assert applications.purge(club, now + 891 * day) == 1 and applications.load()["items"] == []


def test_membership_settings_defaults_save_and_back_to_club_yaml(env, monkeypatch):
    club, as_, _, _ = env
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    admin = as_("n0bbbb")
    club.save_site_settings({("membership", "questions"): None})
    assert club.membership == clubmod.MEMBERSHIP_DEFAULTS and club.membership["link_days"] == 30 and club.info.get("invite_after_visits") is None
    page = admin.get("/admin/site/membership").text
    assert 'name="link_days" min="1" max="365" value="30"' in page and 'name="invite_after_visits" min="1" max="50" value="3"' in page
    assert "Changed here" not in page and "Back to club.yaml" not in page and "By signing, you confirm" in page
    assert as_("n0cccc").get("/admin/site/membership").status_code == 404
    form = {"rows": "2", "invite_after_visits": "3", "link_days": "30", "listed_days": "0", "listed_by": "days", "vote": "1", "vote_passes": "unanimous",
            "reapply_months": "24", "keep_days": "90", "statement": club.membership["statement"], "invite": club.membership["invite"],
            "label0": "Bands", "type0": "grid", "qrows0": "20 m\n2 m", "qcols0": "Fixed\nMobile", "place0": "2",
            "label1": "Licensed?", "type1": "yesno", "place1": "1", "required1": "1"}  # yes or no starts ticked
    assert "Saved" in admin.post("/admin/site/membership", data=form).text and list(club.site_settings["membership"]) == ["questions"]
    assert [{k: v for k, v in q.items() if k != "id"} for q in club.site_settings["membership"]["questions"]] == [
        {"label": "Licensed?", "type": "yesno"}, {"label": "Bands", "type": "grid", "rows": ["20 m", "2 m"], "cols": ["Fixed", "Mobile"]}]
    assert "invite_after_visits" not in club.site_settings.get("club", {})  # unchanged values aren't kept
    assert "Saved" in admin.post("/admin/site/membership", data=form | {"invite_after_visits": "5", "link_days": "7", "vote": "", "vote_passes": "two_thirds", "listed_by": "meetings",
                                                                         "statement": "", "remove1": "1"}).text
    assert club.info["invite_after_visits"] == 5 and club.membership["link_days"] == 7 and not club.membership["vote"]
    assert club.membership["vote_passes"] == "two_thirds" and club.membership["statement"] == "" and club.membership["listed_by"] == "meetings" and [q["label"] for q in club.membership["questions"]] == ["Bands"]
    before = club.site_settings
    for bad, why in ((form | {"link_days": "0"}, "from 1 to 365"), (form | {"vote_passes": "coin"}, "pick one"), (form | {"listed_by": "weeks"}, "days or meetings"),
                     (form | {"type0": "grid", "qcols0": ""}, "give cols"), (form | {"type1": "one"}, "give options"),
                     (form | {"invite": ""}, "needs {link}"), (form | {"keep_days": ""}, "from 1 to 3650"), (form | {"keep_turned_n": ""}, "from 1 to 1200"),
                     (form | {"invite": "Hello {guest}"}, "needs {link}"), (form | {"invite": "{link} {name}"}, "not {name}")):
        assert why in admin.post("/admin/site/membership", data=bad).text and club.site_settings == before, why
    preview = admin.post("/admin/site/membership/preview", data=form | {"label2": "Favorite band?", "type2": "one", "options2": "20 m\n40 m", "required2": "1", "rows": "3", "welcome": "**Hi** there"})
    assert 'type="radio" name="q2" value="20 m" data-o="0" required checked' in preview.text and 'type="radio" name="q2" value="40 m" data-o="1">' in preview.text  # Pick one: round buttons
    assert "Favorite band?" in preview.text and "<strong>Hi</strong>" in preview.text and "Preview:" in preview.text and " disabled>Send my application" in preview.text
    assert club.site_settings == before  # nothing saved
    assert "from 1 to 365" in admin.post("/admin/site/membership/preview", data=form | {"link_days": "0"}).text
    assert as_("n0cccc").post("/admin/site/membership/preview", data=form).status_code == 404
    pdf = admin.post("/admin/site/membership/pdf", data=form | {"label2": "Favorite band?", "type2": "short", "rows": "3", "field_phone": "hidden"})
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF") and club.site_settings == before
    text = "".join(pg.extract_text() for pg in pypdf.PdfReader(io.BytesIO(pdf.content)).pages)
    assert "Jane Doe" in text and "Favorite band?" in text and "555-0100" not in text  # phone not asked
    assert "NOT A REAL APPLICATION" in " ".join(text.split())  # the watermark
    assert as_("n0cccc").post("/admin/site/membership/pdf", data=form).status_code == 404
    saved = admin.get("/admin/site/membership/preview")  # a reload or bookmark: the saved settings, not an error
    assert '<a href="/admin/site/membership">‹ Membership</a>' in saved.text and '‹ Admin</a>' not in saved.text  # back to the tab it came from
    assert saved.status_code == 200 and "Preview:" in saved.text and 'name="q0"' in saved.text
    got = admin.get("/admin/site/membership/pdf")
    assert got.headers["content-type"] == "application/pdf" and as_("n0cccc").get("/admin/site/membership/pdf").status_code == 404
    assert "Back to club.yaml" in admin.get("/admin/site/membership").text
    admin.post("/admin/site/membership", data={"back": "1"})
    assert club.site_settings == {} and club.membership == clubmod.MEMBERSHIP_DEFAULTS
    with pytest.raises(ValueError, match="link_days"):
        club._configure({"membership": {"link_days": 0}})  # club.yaml's too
    assert club.may("n0aaaa", "applications") and not club.may("n0bbbb", "applications")  # the Secretary's role has it


def test_the_form_preview_opens_filled_in_and_makes_its_pdf_from_what_is_typed(env, monkeypatch):
    """Jim, 2026-11-29: Preview the form opens filled in with Preview the PDF's made-up applicant, and its own Preview
    the PDF makes the PDF from what's typed there, checked as a guest's form is, with the tab's settings as typed
    (carried as s.<name>). Preview PDFs are watermarked; a real application's isn't."""
    club, as_, _, _ = env
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    admin = as_("n0bbbb")
    settings = {"rows": "3", "invite_after_visits": "3", "link_days": "30", "listed_days": "0", "listed_by": "days", "vote": "1", "vote_passes": "unanimous",
                "reapply_months": "24", "keep_days": "90", "statement": club.membership["statement"], "invite": club.membership["invite"],
                "label0": "Bands", "type0": "grid", "qrows0": "20 m\n2 m", "qcols0": "Fixed\nMobile", "place0": "1",
                "label1": "Licensed?", "type1": "yesno", "place1": "2", "required1": "1",
                "label2": "Modes", "type2": "several", "options2": "SSB\nCW\nFT8", "place2": "3"}
    page = admin.post("/admin/site/membership/preview", data=settings).text
    assert 'name="name" value="Jane Doe"' in page and 'name="signature" value="Jane Doe"' in page and 'value="Yes" data-o="0" required checked' in page
    assert '<input type="hidden" name="s.label0" value="Bands">' in page and "Preview the PDF</button>" in page and 'class="watermark"' in page
    m = web._membership_form(FormData(list(settings.items())), club)
    typed = applications.sample_form(club, m)
    f, answers, _ = applications.check(club, FormData(typed), m)  # the filled form passes a guest's checks, as sample() answers it
    assert answers == applications.sample(club, m)["answers"] and f["name"] == "Jane Doe"
    sent = [(k, "Pat Example" if k in ("name", "signature") else v) for k, v in typed] + [("s." + k, v) for k, v in settings.items()]
    post = lambda pairs: admin.post("/admin/site/membership/preview/pdf", content=urlencode(pairs), headers={"content-type": "application/x-www-form-urlencoded"})  # repeated names
    pdf = post(sent)
    assert pdf.headers["content-type"] == "application/pdf", re.findall(r'class="msg err"[^>]*>([^<]*)', pdf.text)
    text = "".join(pg.extract_text() for pg in pypdf.PdfReader(io.BytesIO(pdf.content)).pages)
    assert "Pat Example" in text and "Modes" in text and "Named by the applicant: John Doe" in " ".join(text.split()) and "NOT A REAL APPLICATION" in " ".join(text.split())
    refused = post([x for x in sent if x[0] != "signature"])
    assert "text/html" in refused.headers["content-type"] and "Your signature is needed" in refused.text  # as a guest's: asked first
    assert as_("n0cccc").post("/admin/site/membership/preview/pdf", content=urlencode(sent), headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 404
    real = pdfmod.application(club, applications.sample(club, m))
    assert "PREVIEW" not in "".join(pg.extract_text() for pg in pypdf.PdfReader(io.BytesIO(real)).pages)


def test_a_club_with_its_own_secretary_role_still_gets_the_new_permission(tmp_path, monkeypatch):
    """roles.json saved before the permission existed: no role has it, so the built-in that ships with it gets it."""
    monkeypatch.setattr(clubmod, "DATA", tmp_path)
    (tmp_path / "roles.json").write_text(json.dumps({"table": {"secretary": {"name": "Secretary", "perms": ["roster_emails"]}}}))
    c = Club(FIX / "test-club.yaml", roster=PEOPLE)
    assert "applications" in c.role_table()["secretary"]["perms"]
    c.save_roles(c.role_table())  # and Roles saves again


def test_the_arrived_email_mentions_the_sponsor_only_when_one_is_known(env):
    club, as_, sent, _ = env
    for typed, asked in (("N0CCCC", True), ("Zed", False)):
        _, token = send_link(as_, sent)
        sent.clear()
        as_(None).post(f"/apply/{token}", data=good(club, token, sponsor=typed))
        body = next(m["body"] for m in sent if m["to"] == "pat@example.org")
        assert ("Your sponsor will be asked to confirm, and the club will be in touch." if asked else "The club will be in touch.") in body
        assert ("sponsor" in body) is asked
        with applications.edit() as items:
            items.clear()


def test_the_sponsor_is_typed_and_unmatched_or_empty_waits_for_someone_to_pick(env):
    club, as_, sent, _ = env
    assert applications.sponsor_match(club, "N0CCCC") == "n0cccc" and applications.sponsor_match(club, "sam gone") is None  # callsign; not Active
    for typed, why in (("Zed", "x"), ("", "empty")):
        _, token = send_link(as_, sent)
        sent.clear()
        assert as_(None).post(f"/apply/{token}", data=good(club, token, sponsor=typed)).status_code == 200
        a = applications.find(token)
        assert a["state"] == "submitted" and a["sponsor"] == {"typed": typed, "id": None, "asked": None, "answer": None, "at": None}
        assert "bob@example.org" not in [m["to"] for m in sent]  # no sponsor asked yet
        page = as_("n0aaaa").get("/guests").text
        assert ("Sponsor typed: Zed" if typed else "No sponsor named") in page and "Ask this sponsor" in page and "Ask this sponsor" not in as_("n0cccc").get("/guests").text
        assert as_("n0cccc").post(f"/applications/{a['id']}/ask", data={"member": "n0cccc"}).status_code == 403
        sent.clear()
        as_("n0aaaa").post(f"/applications/{a['id']}/ask", data={"member": "n0dddd"})  # not Active: refused
        assert applications.find(token)["sponsor"]["id"] is None
        as_("n0aaaa").post(f"/applications/{a['id']}/ask", data={"member": "n0cccc"})
        assert applications.find(token)["sponsor"]["id"] == "n0cccc" and [m["to"] for m in sent] == ["bob@example.org"]
        assert as_("n0bbbb").post(f"/applications/{a['id']}/withdraw").status_code == 403  # roster keepers can't
        as_("n0aaaa").post(f"/applications/{a['id']}/withdraw")
        assert applications.find(token)["state"] == "withdrawn"
        with applications.edit() as items:
            items.clear()  # (a new application in the same second would tie with the old one)


def test_text_is_cleaned_the_link_checked_first_and_big_bodies_refused(env):
    club, as_, sent, tmp = env
    _, token = send_link(as_, sent)
    anon = as_(None)
    assert anon.post("/apply/not-a-link", data={"x": "y" * 70000}).status_code == 404  # the token first
    assert anon.post(f"/apply/{token}", content=b"x" * 70000, headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 413
    r = anon.get(f"/apply/{token}")
    assert r.headers["cache-control"] == "no-store" and "Only what you're happy" in r.text
    assert anon.post(f"/apply/{token}", data=good(club, token, name="Jane\u202e Doe\x07", signature="Jane Doe", q2="a\u200bb")).headers["cache-control"] == "no-store"
    a = applications.find(token)
    assert a["form"]["name"] == "Jane Doe" and a["answers"][2]["value"] == "ab"
    assert (tmp / "applications.lock").stat().st_mode & 0o777 == 0o600


def test_a_name_never_becomes_markup_in_the_minutes():
    from club_minutes import richtext
    for name in ("Jane (JD) O'Neil_Smith", "[x](https://evil.example/)", "**bold**", "# Head", "@[Jane Doe](n0aaaa)", "- item", "1. item", "> quote", "`code`"):
        html = str(richtext.render(richtext.escape(name) + " has applied.")).replace("&#x27;", "'").replace("&#39;", "'")
        assert "<a " not in html and "<strong" not in html and "<h" not in html and "<li" not in html and "<blockquote" not in html and "<code" not in html, name
        assert name.lstrip(">").replace("`", "'").strip() in html.replace("&gt;", ">"), name


def test_a_cross_site_request_for_a_made_up_link_isnt_counted_toward_a_ban(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from club_minutes import web
    seen = []
    monkeypatch.setattr(web.authn, "event", lambda *a, **k: seen.append(a[0]))
    anon = TestClient(web.app)
    for path in ("/apply/not-a-link", "/login/link?t=x"):
        assert anon.get(path, headers={"Sec-Fetch-Site": "cross-site"}, follow_redirects=False).status_code in (303, 404)
    assert seen == []
    anon.get("/apply/not-a-link")
    assert seen == ["bad_link"]


def test_a_near_sponsor_is_suggested_and_the_one_likely_member_may_claim_it(env):
    club, as_, sent, _ = env
    assert applications.likely_sponsors(club, "B Member") == ["n0cccc"] and applications.likely_sponsors(club, "Robert M") == []  # no fit better than a letter
    assert applications.likely_sponsors(club, "Bob") == ["n0cccc"] and applications.likely_sponsors(club, "N0CCCD") == ["n0cccc"]  # a callsign one letter off
    assert applications.likely_sponsors(club, "T") == ["n0bbbb"] and applications.likely_sponsors(club, "Bob", skip="n0cccc") == []
    assert set(applications.likely_sponsors(club, "J")) == {"n0aaaa"}  # Sam Gone isn't Active
    _, token = send_link(as_, sent)
    sent.clear()
    as_(None).post(f"/apply/{token}", data=good(club, token, sponsor="Bobby M."))
    a = applications.find(token)
    assert a["sponsor"]["id"] is None and a["sponsor"]["likely"] == "n0cccc"
    ask = next(m for m in sent if m["to"] == "bob@example.org")
    assert "typed \"Bobby M.\"" in ask["body"] and f"/applications/{a['id']}/sponsor" in ask["body"]
    assert "may be Bob Member" in next(m for m in sent if m["to"] == ["jane@example.org"])["body"]
    assert "Likely" in as_("n0aaaa").get("/guests").text and "asked Bob Member" in as_("n0aaaa").get("/guests").text
    assert as_("n0bbbb").get(f"/applications/{a['id']}/sponsor").status_code == 404
    assert "which may be you" in as_("n0cccc").get(f"/applications/{a['id']}/sponsor").text
    assert "which may be you" in as_("n0cccc").get("/").text  # on the likely member's Home too
    sent.clear()
    as_("n0cccc").post(f"/applications/{a['id']}/sponsor", data={"answer": "no"})  # not them
    a = applications.find(token)
    assert a["state"] == "submitted" and a["sponsor"]["id"] is None and a["sponsor"]["not_me"] == "n0cccc" and "likely" not in a["sponsor"]
    assert [m["to"] for m in sent] == [["jane@example.org"]] and "Pick a member" in sent[0]["body"]  # the applicant isn't told
    assert "isn't you" in as_("n0cccc").get(f"/applications/{a['id']}/sponsor").text
    assert "Likely" not in as_("n0aaaa").get("/guests").text  # Bob said no: not offered first again
    with applications.edit() as items:  # the same, but this time it is them
        next(x for x in items if x["id"] == a["id"])["sponsor"] = {"typed": "Bobby M.", "id": None, "asked": None, "answer": None, "at": None, "likely": "n0cccc"}
    sent.clear()
    as_("n0cccc").post(f"/applications/{a['id']}/sponsor", data={"answer": "yes"})
    a = applications.find(token)
    assert a["state"] == "candidate" and a["sponsor"]["id"] == "n0cccc" and a["sponsor"]["answer"] == "yes" and "is sponsored" in sent[0]["subject"]


def test_two_likely_members_ask_no_one(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    sent.clear()
    import dataclasses
    club.members["n0eeee"] = dataclasses.replace(club.members["n0cccc"], id="n0eeee", first="Bill", callsign="N0EEEE", email="bill@example.org")
    assert applications.likely_sponsors(club, "B Member") == ["n0eeee", "n0cccc"]  # Bill and Bob Member: both fit
    as_(None).post(f"/apply/{token}", data=good(club, token, sponsor="B Member"))
    assert "likely" not in applications.find(token)["sponsor"] and not {"bob@example.org", "bill@example.org"} & {m["to"] for m in sent if isinstance(m["to"], str)}
    assert "Likely" in as_("n0aaaa").get("/guests").text  # both offered first


def test_the_invitation_email_uses_the_clubs_words(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    assert sent[-1]["body"].startswith("Hello Pat Visitor,") and "works for 30 days" in sent[-1]["body"]  # the default
    club.save_site_settings({("membership", "invite"): "Hi {guest}! Join {club} here: {link} ({days}). {link}"})
    _, token = send_link(as_, sent)
    body = sent[-1]["body"]
    assert body.startswith(f"Hi Pat Visitor! Join {applications.club_name(club)} here: ") and body.count(f"/apply/{token}") == 2
    assert "(30 days)" in body and club.sign_off in body


def test_more_words_in_the_email_and_the_bylaws_for_an_applicant(env):
    club, as_, sent, tmp = env
    club.save_site_settings({("membership", "invite"): "{first_name}|{short}|{visits}|{until}|{bylaws}|{next_meeting}|{link}"})
    _, token = send_link(as_, sent)
    first, short, visits, until, bylaws, nxt, link = sent[-1]["body"].split("\n")[0].split("|")
    assert (first, short, visits) == ("Pat", club.label, "3") and bylaws == link + "/bylaws" and until[-4:].isdigit()
    assert nxt == "" or " at " in nxt
    anon = as_(None)
    assert "hasn't put its bylaws here" in anon.get(f"/apply/{token}/bylaws").text
    assert "Read the club" not in anon.get(f"/apply/{token}").text
    (tmp / "bylaws.md").write_text("# Bylaws\n\nArticle one.")
    r = anon.get(f"/apply/{token}/bylaws")
    assert r.status_code == 200 and "Article one." in r.text and r.headers["cache-control"] == "no-store"
    assert f"/apply/{token}/bylaws" in anon.get(f"/apply/{token}").text
    assert anon.get("/apply/not-a-link/bylaws").status_code == 404
    club.save_site_settings({("membership", "welcome"): "<script>alert(1)</script> **hi**"})
    page = anon.get(f"/apply/{token}").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page and "<strong>hi</strong>" in page
    assert anon.post(f"/apply/{token}", data=good(club, token)).status_code == 200
    assert anon.get(f"/apply/{token}/bylaws").status_code == 404  # used


def test_hints_and_the_accept_box_are_the_clubs_own(env, monkeypatch):
    club, as_, sent, _ = env
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    admin = as_("n0bbbb")
    _, token = send_link(as_, sent)
    form = as_(None).get(f"/apply/{token}").text
    assert "Leave empty if you aren" in form and "the club will find you a sponsor" in form and clubmod.DEFAULT_ACCEPT.replace("'", "&#39;") in form
    assert "(optional)" not in form and 'Street address<span class="req" aria-hidden="true">*</span>' in form and 'Phone<span class="req"' not in form
    page = admin.get("/admin/site/membership").text
    assert 'name="hint_sponsor" value="Type the name' in page and 'name="hint_phone" value=""' in page and 'id="m-accept" name="accept"' in page
    base = {"rows": "0", "invite_after_visits": "3", "link_days": "30", "listed_days": "0", "listed_by": "days", "vote": "1", "vote_passes": "unanimous",
            "reapply_months": "24", "keep_days": "90", "statement": club.membership["statement"], "invite": club.membership["invite"]}
    data = base | {"hint_phone": "  Mobile   is best <b>", "hint_sponsor": "", "accept": "I agree.", "field_callsign": "required"}
    assert "Saved" in admin.post("/admin/site/membership", data=data).text
    assert club.membership["hints"]["phone"] == "Mobile is best <b>" and club.membership["hints"]["sponsor"] == "" and club.membership["accept"] == "I agree."
    form = as_(None).get(f"/apply/{token}").text
    assert "Mobile is best &lt;b&gt;" in form and "find you a sponsor" not in form and "I agree." in form
    assert "Leave empty if you aren" not in form and 'Callsign<span class="req"' in form  # the built-in hint would contradict a required callsign
    assert "None yet</option>" in form
    assert "Saved" in admin.post("/admin/site/membership", data=data | {"field_license_class": "required"}).text
    assert "None yet</option>" not in as_(None).get(f"/apply/{token}").text  # a club that asks for a license doesn't offer it
    assert "Saved" in admin.post("/admin/site/membership", data=data | {"field_sponsor": "hidden"}).text
    assert 'name="sponsor"' not in as_(None).get(f"/apply/{token}").text and 'id="m-f-sponsor" name="field_sponsor"' in admin.get("/admin/site/membership").text
    before = club.site_settings
    for bad in ({"hint_phone": "x" * 301}, {"accept": "x" * 301}):
        assert "too long" in admin.post("/admin/site/membership", data=data | bad).text and club.site_settings == before
    assert "Saved" in admin.post("/admin/site/membership", data=data | {"accept": " "}).text and club.membership["accept"] == clubmod.DEFAULT_ACCEPT


def test_must_be_answered_per_question(env):
    club, as_, sent, _ = env
    assert [{k: v for k, v in q.items() if k != "id"} for q in clubmod.clean_questions([
        {"label": "A", "type": "yesno", "required": True}, {"label": "B", "type": "short", "required": False},
        {"label": "C", "type": "yesno", "required": False}, {"label": "D", "type": "grid", "rows": ["r"], "cols": ["c"], "required": True}])] == [
        {"label": "A", "type": "yesno"}, {"label": "B", "type": "short"},  # the type's default isn't stored
        {"label": "C", "type": "yesno", "required": False}, {"label": "D", "type": "grid", "rows": ["r"], "cols": ["c"], "required": True}]
    qs = [dict(q) for q in QUESTIONS]
    qs[0]["required"] = False  # yes or no, optional
    for q in qs[1:5]:
        q["required"] = True  # several, short, long, grid
    club.save_site_settings({("membership", "questions"): qs})
    _, token = send_link(as_, sent)
    anon = as_(None)
    form = as_("n0aaaa").get(f"/apply/{token}").text
    assert 'value="Yes" data-o="0" required' not in form and "(tick at least one)" in form and "(optional)" not in form
    assert f'{qs[0]["label"]}</legend>' in form and f'{qs[1]["label"]}<span class="req" aria-hidden="true">*</span>' in form  # * on required only
    for over, label in (({"q1": []}, "Which modes?"), ({"q2": ""}, "Why join?"), ({"q3": " "}, "Tell us more"), ({"q4": []}, "Bands")):
        r = anon.post(f"/apply/{token}", data=good(club, token, **over))
        assert r.status_code == 400 and f"Please answer: {label}" in r.text, label
    assert anon.post(f"/apply/{token}", data=good(club, token, q0="")).status_code == 200  # the optional yes or no left empty
    assert applications.find(token)["answers"][0]["value"] == ""


YESTERDAY, TWO_DAYS_AGO = ((dt.date.today() - dt.timedelta(days=n)).isoformat() for n in (1, 2))


def test_paper_dates_are_checked_and_shown(env):
    club, as_, _sent, _ = env
    soon, old = (dt.date.today() + dt.timedelta(days=2)).isoformat(), (dt.date.today() - dt.timedelta(days=400)).isoformat()
    for field, day, why in ("received", soon, "future"), ("received", old, "year%20ago"), ("signed_on", soon, "future"), ("signed_on", old, "year%20ago"), ("received", "nope", "Pick%20the%20date"):
        r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc", field: day}, follow_redirects=False)
        assert why in r.headers["location"] and not applications.load()["items"]
    as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc", "signed_on": YESTERDAY, "received": TWO_DAYS_AGO})
    a = applications.load()["items"][0]
    assert a["received"] == TWO_DAYS_AGO and a["sponsor"]["signed_on"] == YESTERDAY
    assert a["ink"][0]["text"] == f"Bob Member signed the paper form on {dt.date.fromisoformat(YESTERDAY).strftime(a['doc']['dates'])} (as recorded by Jane Doe)"  # the PDF's own date style
    text = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages)
    assert f"Handed in on paper on {dt.date.fromisoformat(TWO_DAYS_AGO).strftime(a['doc']['dates'])}; recorded by Jane Doe" in " ".join(text.split())
    assert "Signature of the sponsor" not in text and "✗" not in text and "Bob Member signed the paper form on" in text  # a plain record: the signatures are on the paper
    view = applications.console_view(club, [a], dt.date.today().isoformat(), [])
    assert applications.received_text(club, a).startswith(f"Handed in on paper on {clubmod.show_date(TWO_DAYS_AGO, 'day')} (recorded ") and applications.received_text(club, a).endswith(" by Jane Doe)")
    assert applications.received_text(club, a | {"paper": False}).startswith("Applied online on ") and view["waiting"] == []


def test_a_paper_application_follows_the_online_path(env):
    club, as_, sent, _ = env
    page = as_("n0aaaa").get("/guests").text
    assert "Send or record application" in page and "Send or record" not in as_("n0bbbb").get("/guests").text
    assert "They handed in a paper application" in page and "They handed in" not in as_("n0bbbb").get("/guests").text  # receives them; the Treasurer doesn't
    assert as_("n0bbbb").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc"}).status_code == 403
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "New Face", "sponsor": "n0cccc"}, follow_redirects=False)
    assert "visited%20enough" in r.headers["location"]
    assert "Active%20member" in as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0dddd"}, follow_redirects=False).headers["location"]
    n = len(sent)
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc"}, follow_redirects=False)
    assert "Give%20the%20day" in r.headers["location"] and not applications.load()["items"] and len(sent) == n  # nobody asked in the app: the details are on the paper
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc", "signed_on": YESTERDAY, "received": TWO_DAYS_AGO}, follow_redirects=False)
    assert "a%20candidate" in r.headers["location"] and len(sent) == n
    a = applications.for_guest(applications.load()["items"], "Pat Visitor")
    assert a["paper"] and a["paper_by"] == "n0aaaa" and a["form"]["name"] == "Pat Visitor" and a["form"]["email"] == "" and a["answers"] == []
    assert a["state"] == "candidate" and a["sponsor"]["answer"] == "yes" and "On paper" in as_("n0aaaa").get("/guests").text
    assert "already" in as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc", "signed_on": YESTERDAY}, follow_redirects=False).headers["location"]
    assert applications.signable(a | {"club": {"voted": "2026-12-01"}}) == []  # officers sign the paper form, not the app
    from club_minutes import pdf
    text = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf.application(club, a))).pages)
    assert "Handed in on paper on" in text and "recorded by Jane Doe" in text and "signed the paper form on" in text and "Signed electronically" not in text and "Agreed to" not in text
    assert applications.prefill(a)["address"] == "" and applications.prefill(a)["first"] == "Pat"  # typed in from the paper at Add a member
    send_link(as_, sent)  # a candidate: no new link
    assert "applied%20already" in as_("n0aaaa").post("/guests/apply", data={"guest": "Pat Visitor", "email": "p@example.org"}, follow_redirects=False).headers["location"]


def test_who_receives_applications_can_record_their_own_signature_as_the_sponsor(env):
    _club, as_, _sent, _ = env
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0aaaa", "signed_on": YESTERDAY}, follow_redirects=False)
    a = applications.load()["items"][0]
    assert "a%20candidate" in r.headers["location"] and a["state"] == "candidate" and a["ink"][0]["text"].startswith("Jane Doe signed the paper form on ")


def test_a_paper_application_can_wait_for_a_sponsor(env):
    club, as_, sent, _ = env
    form = as_("n0aaaa").get("/guests").text  # the paper form asks for both dates, each in its own box
    assert 'name="received"' in form and 'name="signed_on"' in form and "<legend>The application</legend>" in form and "<legend>Their sponsor</legend>" in form
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "", "signed_on": YESTERDAY}, follow_redirects=False)
    assert "clear%20the%20date" in r.headers["location"] and not applications.load()["items"]  # signed, but by whom?
    n = len(sent)
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": ""}, follow_redirects=False)
    assert "no%20sponsor%20yet" in r.headers["location"] and len(sent) == n  # nobody to ask yet: no email
    a = applications.load()["items"][0]
    assert a["state"] == "submitted" and a["paper"] and a["sponsor"]["id"] is None
    page = as_("n0aaaa").get("/guests").text
    assert "Record the sponsor" in page and "Ask this sponsor" not in page and "Application received, no sponsor yet" in page  # worded as the console words it
    with pytest.raises(ValueError, match="paper application"):  # nobody is asked in the app
        applications.ask_sponsor(club, a["id"], "n0cccc", "http://testserver")
    signed = {"member": "n0cccc", "signed_on": YESTERDAY}
    assert as_("n0bbbb").post(f"/applications/{a['id']}/paper-sponsor", data=signed).status_code == 403  # the Treasurer doesn't receive them
    r = as_("n0aaaa").post(f"/applications/{a['id']}/paper-sponsor", data=signed, follow_redirects=False)
    a = applications.load()["items"][0]
    assert "a%20candidate" in r.headers["location"] and a["state"] == "candidate" and a["sponsor"]["signed_on"] == YESTERDAY and len(sent) == n


def test_a_withdrawn_application_says_so_on_its_pdf_and_stays_listed_after_a_new_round(env):
    club, as_ = env[0], env[1]
    as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": ""})
    first = applications.load()["items"][0]
    as_("n0aaaa").post(f"/applications/{first['id']}/withdraw")
    assert "Withdrawn&nbsp;›" in as_("n0aaaa").get("/guests").text  # its step, not an empty badge
    a = applications.load()["items"][0]
    text = " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages).split())
    assert a["ink"][-1]["slot"] == "status" and "Withdrawn on " in text and "(by Jane Doe)" in text
    as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0cccc", "signed_on": YESTERDAY})  # a second round
    page = as_("n0aaaa").get("/guests").text
    assert "Earlier applications" in page and f"/applications/{first['id']}/pdf" in page and "Earlier applications" not in as_("n0bbbb").get("/guests").text


def test_paper_keeps_a_declined_online_application(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    online = applications.find(token)
    applications.sponsor_answer(club, online["id"], "n0cccc", False)  # declined
    r = as_("n0aaaa").post("/applications/paper", data={"guest": "Pat Visitor", "sponsor": "n0bbbb", "signed_on": YESTERDAY}, follow_redirects=False)
    assert "a%20candidate" in r.headers["location"]
    items = applications.load()["items"]
    kept = next(x for x in items if x["id"] == online["id"])
    assert kept["form"]["street"] == "123 Main St" and kept["state"] == "declined" and len(items) == 2  # the online one untouched


def test_leader_sends_from_the_console_counting_tonight(env, monkeypatch):
    from types import SimpleNamespace
    _, as_, sent, _ = env
    draft = SimpleNamespace(status="draft", date="2026-10-15", guests=[{"name": "Pat Visitor"}, {"name": "New Face"}])
    monkeypatch.setitem(web.archive.by_slug, "2026-10-15", draft)
    url = "/api/meetings/2026-10-15/invite"
    assert as_("n0cccc").post(url, json={"guest": "Pat Visitor", "email": "p@example.org"}).status_code == 403  # not a leader
    assert "visited enough" in as_("n0aaaa").post(url, json={"guest": "New Face", "email": "n@example.org"}).json()["error"]  # 2nd visit
    assert "isn't in tonight" in as_("n0aaaa").post(url, json={"guest": "Someone Else", "email": "s@example.org"}).json()["error"]
    r = as_("n0aaaa").post(url, json={"guest": "Pat Visitor", "email": "pat@example.org"})
    assert r.status_code == 200 and sent[-1]["to"] == "pat@example.org"
    assert applications.for_guest(applications.load()["items"], "Pat Visitor")["state"] == "sent"


def test_license_classes_sponsor_words_and_the_clubs_lines_are_the_clubs_own(env):
    from club_minutes import pdf as pdfmod
    club, as_, sent, _ = env
    club.save_site_settings({("club", "license_classes"): ["Foundation", "Intermediate", "Full"], ("membership", "club_lines"): ["Secretary signature"],
                             ("membership", "sponsor_confirms"): "They will be **mentored**."})
    with pytest.raises(ValueError, match="License classes"):
        clubmod.clean_lines([" ", ""], "License classes", 20, 30, 1)
    _, token = send_link(as_, sent)
    form = as_(None).get(f"/apply/{token}").text
    assert "Full</option>" in form and "General</option>" not in form and "None yet</option>" in form
    r = as_(None).post(f"/apply/{token}", data=good(club, token))  # General isn't this club's
    assert r.status_code == 400 and "Pick a license class from the list." in r.text
    as_(None).post(f"/apply/{token}", data=good(club, token, license_class="Full"))
    aid = applications.find(token)["id"]
    assert "<strong>mentored</strong>" in as_("n0cccc").get(f"/applications/{aid}/sponsor").text
    as_("n0cccc").post(f"/applications/{aid}/sponsor", data={"answer": "yes"})
    a = applications.find(token)
    assert a["sponsor"]["confirmed"] == "They will be **mentored**." and a["form"]["license_class"] == "Full"
    text = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages)
    assert "mentored" in text and "Secretary signature" in text and "Indebtedness) paid" in text  # this club.yaml names a certificate


def test_license_classes_are_set_on_the_club_tab(env, monkeypatch):
    club, as_, _, _ = env
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    admin = as_("n0bbbb")
    page = admin.get("/admin/site/club").text
    assert 'name="license_classes" value="General"' in page
    same = {"name": club.info["name"], "callsign": club.info.get("callsign", ""), "timezone": club.timezone, "names": "short", "ham": "1"}
    admin.post("/admin/site/club", data=same | {"license_classes": ["Full", "", "Intermediate\nFoundation"]})
    assert club.license_classes == ["Full", "Intermediate", "Foundation"] and club.site_settings["club"]["license_classes"] == club.license_classes
    assert "License classes: 1 to 20" in admin.post("/admin/site/club", data=same | {"license_classes": [""]}).text and club.license_classes[0] == "Full"
    admin.post("/admin/site/club", data=same | {"license_classes": ["Technician", "General", "Amateur Extra"]})
    assert "license_classes" not in club.site_settings.get("club", {})  # the default again: nothing kept
    admin.post("/admin/site/club", data={k: v for k, v in same.items() if k != "ham"})  # not a ham club: no boxes, the list kept
    assert club.license_classes == ["Technician", "General", "Amateur Extra"]


def test_a_question_shown_only_when_an_earlier_one_has_an_answer(env, monkeypatch):
    club, as_, sent, _ = env
    qs = clubmod.clean_questions([{"id": "heard0", "label": "How did you hear?", "type": "several", "options": ["Friend", "Other"]},
                                  {"label": "If other, how?", "type": "short", "required": True, "show_if": {"q": "heard0", "is": "Other"}},
                                  {"label": "Anything else?", "type": "short"}])
    assert qs[0]["id"] == "heard0" and qs[1]["show_if"] == [{"q": "heard0", "is": "Other"}] and qs == clubmod.clean_questions(qs)  # ids kept
    for bad in ([qs[1], qs[0]], [qs[0], {**qs[1], "show_if": {"q": "heard0", "is": "Nope"}}]):  # after its question, with one of its answers
        with pytest.raises(ValueError, match="Show only when"):
            clubmod.clean_questions(bad)
    club.save_site_settings({("membership", "questions"): qs})
    _, token = send_link(as_, sent)
    form = as_(None).get(f"/apply/{token}").text
    assert 'class="qif" data-c="0.1"' in form and ':has(input[name="q0"][data-o="1"]:checked) [data-q="' in form
    assert 'name="q1" value="" maxlength="200" required' not in form  # a hidden box can't block sending; the server checks it
    base = {k: v for k, v in good(club, token).items() if not k.startswith("q") or k == "qh"}
    r = as_(None).post(f"/apply/{token}", data=base | {"q0": ["Other"], "q1": ""})
    assert r.status_code == 400 and "Please answer: If other, how?" in r.text  # shown, so required
    as_(None).post(f"/apply/{token}", data=base | {"q0": ["Friend"], "q1": "typed, then hidden", "q2": "No"})
    a = applications.find(token)
    assert [x["label"] for x in a["answers"]] == ["How did you hear?", "Anything else?"]  # not asked: left out, its answer dropped
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    page = as_("n0bbbb").get("/admin/site/membership").text
    assert 'value="heard0:Other" data-label="How did you hear?: Other" checked' in page and "only when “How did you hear?” is Other" in page
    assert "<h2>Built-in fields" in page and 'value="license_class:General"' in page  # License class can be picked too


def test_a_signature_keeps_the_font_it_was_signed_in(env, monkeypatch, tmp_path):
    from club_minutes import prefs, signatures
    monkeypatch.setattr(prefs, "DATA", tmp_path)
    club, as_, sent, _ = env
    for k, (_name, f, _size) in signatures.FONTS.items():
        assert not f or ((signatures.HERE / "static" / "fonts" / f).exists() and (signatures.HERE / "static" / "fonts" / f.replace(".ttf", "-OFL.txt")).exists()), k
    assert signatures.assigned("n0cccc") == signatures.assigned("n0cccc") == prefs.settings("n0cccc")["signature"] != signatures.PLAIN  # random, but theirs
    _, token = send_link(as_, sent)
    page = as_(None).get(f"/apply/{token}").text
    assert "<summary>Change signature style</summary>" in page and page.count('name="sigfont"') == len(signatures.FONTS) and len(re.findall(r'name="sigfont" value="\w+" checked', page)) == 1
    assert "<script>" not in as_(None).post(f"/apply/{token}", data=good(club, token) | {"sigfont": "<script>", "accept": ""}).text
    as_(None).post(f"/apply/{token}", data=good(club, token) | {"sigfont": "dafoe"})
    a = applications.find(token)
    prefs.save_settings("n0cccc", {"signature": "whisper"})
    assert 'class="sf-whisper"' in as_("n0cccc").get(f"/applications/{a['id']}/sponsor").text
    as_("n0cccc").post(f"/applications/{a['id']}/sponsor", data={"answer": "yes"})
    prefs.save_settings("n0cccc", {"signature": "reenie"})  # changed after signing
    a = applications.find(token)
    assert a["signed"]["font"] == "dafoe" and a["ink"][0]["font"] == "whisper"
    fonts = {str(f["/BaseFont"]) for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages for f in (x.get_object() for x in p["/Resources"]["/Font"].values())}
    assert {f.partition("+")[2] for f in fonts if "sf-" in f} == {"sf-dafoe", "sf-whisper"}
    assert applications._font(FormData({"sigfont": "nope"})) in signatures.FONTS
    with applications.edit() as items:
        items[0]["club"]["voted"] = "2026-11-12"
    applications.became_member(a["id"], "mnew001")
    assert prefs.settings("mnew001")["signature"] == "dafoe"  # theirs from here on


def test_the_sponsors_signature_is_on_the_pdf_below_what_they_confirm(env):
    club, as_, sent, _ = env

    def read(a):
        return " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages).split())
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    a = applications.find(token)
    assert "Signature of the sponsor" in read(a) and "Bob Member" not in read(a) and read(a).count("signed electronically") == 1  # the applicant's only
    as_("n0cccc").post(f"/applications/{a['id']}/sponsor", data={"answer": "yes"})
    a = applications.find(token)
    text = read(a)
    assert "Bob Member N0CCCC" in text and "Signed electronically on" in text
    club.members["n0cccc"].callsign = "N0NEWC"  # a later change: the signed one stays
    assert "Bob Member N0CCCC" in read(a)


def test_a_page_break_never_splits_the_statement_from_its_signature(env):
    club, *_ = env
    a = applications.sample(club, club.membership)
    words = "\n\n".join(f"Start{i} " + "and more words here " * 12 + f"End{i}." for i in range(4))

    def pages(statement, lines):
        a["statement"], a["answers"] = statement, [{"label": f"Q{i}?", "type": "short", "value": "Yes"} for i in range(lines)]
        return [" ".join(p.extract_text().split()) for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages]
    for n in range(6, 24):  # the questions push it down the page, across the break
        got = pages(words, n)
        assert len({i for i, t in enumerate(got) for w in ("Start0", "End3.", "Signature of the applicant") if w in t}) == 1, n
    long = "\n\n".join(f"Start{i} " + "and more words here " * 12 + f"End{i}." for i in range(16))  # too long to keep whole
    for n in range(6, 24, 4):
        got = pages(long, n)
        assert all([f"Start{i} " in t for t in got] == [f"End{i}." in t for t in got] for i in range(16)), n  # between paragraphs
        assert ["End15." in t for t in got] == ["Signature of the applicant" in t for t in got], n  # the last one with the signature


def test_a_grid_is_half_width_only_when_it_fits():
    def half(rows, cols, **more):
        return clubmod.clean_questions([{"label": "Grid", "type": "grid", "rows": rows, "cols": cols, "half": True, **more}])[0].get("half")
    assert half(["160M", "Microwave"], ["Fixed/Base", "Portable", "Mobile"]) and not half(["160M"], ["Portable"], half=False)
    assert not half(["160M"], ["Fixed or base station", "Portable", "Mobile", "At work"]) and not half(["A row with a long label"], ["Portable", "Mobile", "Fixed"])
    g = {"label": "G", "type": "grid", "half": True}
    q = {"label": "Q", "type": "short", "half": True}
    assert [[len(col) for col in r] for r in pdfmod._rows([g, q, q, q, q, q])] == [[1, 3], [1, 1]]  # three beside a grid, then as usual
    assert [[len(col) for col in r] for r in pdfmod._rows([q, g, {"label": "L", "type": "long"}, q])] == [[1, 1], [1], [1]]


def test_a_required_license_expiry_cant_be_past(env):
    club, as_, sent, _ = env
    _, token = send_link(as_, sent)
    past = {"expires": "2020-01-01"}
    assert 'min="' not in as_(None).get(f"/apply/{token}").text  # optional: any date
    club.save_site_settings({("membership", "fields"): {**club.membership["fields"], "expires": "required"}})
    assert f'min="{dt.date.today()}"' in as_(None).get(f"/apply/{token}").text
    r = as_(None).post(f"/apply/{token}", data=good(club, token) | past)
    assert r.status_code == 400 and "has expired" in r.text
    assert as_(None).post(f"/apply/{token}", data=good(club, token) | {"expires": dt.date.today().isoformat()}).status_code == 200  # good through its last day


def test_the_pdfs_look_is_the_clubs_own_and_a_signed_one_keeps_it(env, monkeypatch, tmp_path):
    from PIL import Image

    from club_minutes import branding
    from club_minutes import pdf as pdfmod
    club, as_, sent, _ = env
    monkeypatch.setattr(branding, "DATA", tmp_path)
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    admin = as_("n0bbbb")

    def read(a):
        return " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages).split())
    text = read(applications.sample(club, club.membership))  # as it ships
    assert text.index("Questions") < text.index("Signature of the applicant") and "21 or older" not in text
    form = {"invite_after_visits": "3", "link_days": "30", "listed_days": "0", "listed_by": "days", "reapply_months": "24", "keep_days": "90",
            "vote": "1", "vote_passes": "unanimous", "statement": "We agree.", "invite": "Hi {link}", "rows": "3", "requirements": "Be **21 or older**.",
            "requirements_pdf": "1", "pdf_order": "after", "pdf_size": "small", "heading_questions": " Background  information ",
            "label0": "One?", "type0": "yesno", "half0": "1", "label1": "Two?", "type1": "short", "half1": "1", "label2": "Tell us", "type2": "long", "half2": "1"}
    assert "pick the questions" in admin.post("/admin/site/membership", data=form | {"pdf_order": "sideways"}).text
    assert "heading is too long" in admin.post("/admin/site/membership", data=form | {"heading_club": "x" * 61}).text
    assert "can use only" in admin.post("/admin/site/membership", data=form | {"requirements": "{guest}"}).text
    admin.post("/admin/site/membership", data=form)
    m = club.membership
    assert m["pdf_headings"]["questions"] == "Background information" and [bool(q.get("half")) for q in m["questions"]] == [True, True, False]  # never a long one
    page = admin.get("/admin/site/membership").text
    assert 'name="half0" value="1" checked' in page and 'value="Background information"' in page
    _, token = send_link(as_, sent)
    page = as_(None).get(f"/apply/{token}").text
    assert "<strong>21 or older</strong>" in page and page.count('class="half"') == 2  # side by side on a wide screen too
    b = io.BytesIO()
    Image.new("RGB", (40, 40)).save(b, "PNG")
    branding.save("second", b.getvalue())
    answers = {k: v for k, v in good(club, token).items() if not k.startswith("q") or k == "qh"} | {"q0": "Yes", "q1": "Two here", "q2": "Long"}
    as_(None).post(f"/apply/{token}", data=answers)
    a = applications.find(token)
    assert [len(r) for r in pdfmod._rows(a["answers"])] == [2, 1] and a["doc"]["second"]
    text = read(a)
    assert "21 or older" in text.split("Applicant")[0] and "Questions" not in text
    assert text.index("Signature of the applicant") < text.index("Sponsor") < text.index("Background information") < text.index("For the club")
    branding.reset("second")  # later changes leave the signed one as it was
    admin.post("/admin/site/membership", data={"back": "1"})
    assert read(a) == text and pdfmod._kept_second(a["doc"]["second"]) and pdfmod._kept_second("") is None and pdfmod._kept_second(None) is None
    for bad in ({"pdf_size": "huge"}, {"pdf_headings": {"nope": "x"}}, {"requirements_pdf": "yes"}, {"requirements": "x" * 1001}):
        with pytest.raises(ValueError):
            clubmod._membership(bad)


def test_the_pdf_is_compact_with_the_clubs_details_and_the_amounts_in_its_box(env, monkeypatch):
    import os

    from club_minutes import pdf as pdfmod
    from club_minutes import treasurer
    club, *_ = env
    club.save_site_settings({("club", "address"): "123 Main St, Anytown", ("club", "website"): "example.org",
                             ("membership", "club_lines"): ["Secretary signature", "Date"]})
    pdf = pdfmod.application(club, applications.sample(club, club.membership))
    text = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf)).pages)
    assert "123 Main St, Anytown · example.org" in text and "Initiation fee paid" in text and "($" not in text  # no amounts: none saved
    assert len(pypdf.PdfReader(io.BytesIO(pdf)).pages) <= 2
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": [], "settings": {"rates": {  # saved, though the pages are off
        "initiation": [{"from": "2000-01-01", "cents": 2500}], "certificate": [{"from": "2000-01-01", "cents": 10000}]}}})
    pdf = pdfmod.application(club, applications.sample(club, club.membership))
    text = " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf)).pages).split())
    assert "Initiation fee ($25.00) paid" in text and "($100.00) paid" in text and "Secretary signature" in text
    if out := os.environ.get("APPLICATION_PDF"):  # to look at it
        Path(out).write_bytes(pdf)


def test_a_page_break_never_splits_a_question_from_its_answer(env):
    from club_minutes import pdf as pdfmod
    club, *_ = env
    a = applications.sample(club, club.membership)
    a["answers"] = [{"label": f"Question {i}?", "type": "long", "value": "\n".join(["more"] * (i * 5 % 13 + 3) + [f"Done {i}."])} for i in range(20)]
    pages = [" ".join(p.extract_text().split()) for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages]
    assert len(pages) > 2  # long enough to break somewhere
    for i in range(20):
        assert [f"Question {i}?" in t for t in pages] == [f"Done {i}." in t for t in pages], i  # its last line too
    assert [t for t in pages if "Jane Doe Signature of the applicant" in t]  # the signature with its label
    a["answers"] = [{"label": "Long one?", "type": "long", "value": "\n".join(f"Line {n}." for n in range(130))}]  # over a page: it flows on
    pages = [" ".join(p.extract_text().split()) for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, a))).pages]
    assert "Questions Long one? Line 0." in pages[0] and all(f"Line {n}." in " ".join(pages) for n in range(130))
    assert [t for t in pages if "Sponsor What the sponsor confirms:" in t and "John Doe W0DEMO" in t and "Signature of the sponsor" in t]

def test_a_question_shown_for_any_of_several_answers_or_a_license_class(env):
    club, as_, sent, _ = env
    club.save_site_settings({("membership", "fields"): {**club.membership["fields"], "license_class": "optional"}, ("membership", "questions"): [
        {"id": "radio0", "label": "Have a radio?", "type": "yesno"},
        {"label": "Willing to be a VE?", "type": "yesno", "show_if": [{"q": "license_class", "is": "General"}, {"q": "license_class", "is": "Amateur Extra"}]},
        {"label": "Which radio?", "type": "short", "show_if": [{"q": "radio0", "is": "Yes"}]}]})
    with pytest.raises(ValueError, match="Show only when"):  # a class the club doesn't list
        clubmod.clean_questions([{"label": "X", "type": "short", "show_if": [{"q": "license_class", "is": "Novice"}]}], {"license_class": ["General"]})
    _, token = send_link(as_, sent)
    form = as_(None).get(f"/apply/{token}").text
    assert 'data-c="license_class.1|license_class.2"' in form and ':has(select[name="license_class"] option[data-o="2"]:checked) [data-q="' in form
    base = {k: v for k, v in good(club, token).items() if not k.startswith("q") or k == "qh"}
    as_(None).post(f"/apply/{token}", data=base | {"license_class": "Technician", "q0": "No", "q1": "Yes", "q2": "A rig"})
    assert [x["label"] for x in applications.find(token)["answers"]] == ["Have a radio?"]  # neither condition met: both left out


def test_the_statement_and_the_email_fill_in_the_amounts_once_saved(env, monkeypatch):
    from club_minutes import treasurer
    club, as_, sent, _ = env
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    club.save_app_admins({"n0bbbb"})
    admin = as_("n0bbbb")
    base = {"rows": "0", "invite_after_visits": "3", "link_days": "30", "listed_days": "0", "listed_by": "days", "vote": "1", "vote_passes": "unanimous",
            "reapply_months": "24", "keep_days": "90", "invite": club.membership["invite"] + " Bring {initiation_fee} to the next meeting.",
            "statement": "The fee is **{initiation_fee}**; the {certificate_fee} certificate within two years; dues are {dues}. Welcome to {club}."}
    assert "needs its amount" in admin.post("/admin/site/membership", data=base).text and club.membership["statement"] == clubmod.DEFAULT_STATEMENT
    assert "not {fee}" in admin.post("/admin/site/membership", data=base | {"statement": "{fee}"}).text
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": [], "settings": {"rates": {
        "initiation": [{"from": "2000-01-01", "cents": 2500}], "certificate": [{"from": "2000-01-01", "cents": 10000}]}}})
    assert "{dues} needs its amount" in admin.post("/admin/site/membership", data=base).text  # dues not saved yet
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": [], "settings": {"rates": {
        "initiation": [{"from": "2000-01-01", "cents": 2500}], "certificate": [{"from": "2000-01-01", "cents": 10000}],
        "dues": [{"from": "2000-01-01", "cents": 350, "period": "week"}, {"from": "2026-01-01", "cents": 15000, "period": "year", "due": "07-01"}]}}})
    club.save_site_settings({("club", "address"): "123 Main St, Anytown", ("club", "phone"): "555-0100"})
    assert "not {email}" in admin.post("/admin/site/membership", data=base | {"welcome": "{email}"}).text
    assert "not {link}" in admin.post("/admin/site/membership", data=base | {"welcome": "{link}"}).text  # the email's own
    base["welcome"] = "{first_name}, welcome to **{club}** ({short}),\n{address} · {phone}{website}. Fee {initiation_fee}."
    base["invite"] += " We meet at {address}."
    shown = ", welcome to <strong>Test Club</strong> (W0TEST),<br>\n123 Main St, Anytown · 555-0100. Fee $25.00."
    assert "Jane" + shown in admin.post("/admin/site/membership/preview", data=base).text  # the preview's made-up guest
    assert "not {guest}" in admin.post("/admin/site/membership", data=base | {"sponsor_confirms": "{guest} is fine"}).text
    base["sponsor_confirms"] = "They know {club} asks {initiation_fee}."
    assert "Saved" in admin.post("/admin/site/membership", data=base).text
    assert applications.sample(club, club.membership)["doc"]["confirms"] == "They know Test Club asks $25.00."
    legend = admin.get("/admin/site/membership").text
    assert "Placeholders you can use" in legend and 'href="/admin/site/club" target="_blank"' in legend and "<strong>W0TEST</strong>" in legend and "<strong>$25.00</strong>" in legend and "set for each guest" in legend
    sent.clear()
    _, token = send_link(as_, sent)
    assert "Bring $25.00 to the next meeting. We meet at 123 Main St, Anytown." in sent[-1]["body"]
    form = as_(None).get(f"/apply/{token}").text
    assert "Pat" + shown in form
    assert "The fee is <strong>$25.00</strong>; the $100.00 certificate within two years; dues are $150.00 a year, due July 1. Welcome to Test Club." in form
    as_(None).post(f"/apply/{token}", data=good(club, token))
    assert applications.find(token)["statement"].startswith("The fee is **$25.00**")  # kept filled in, as on that day
    club.save_site_settings({("club", "ham"): False})
    assert applications.club_words(club)["short"] == "Test Club"  # not amateur radio: the name, not the callsign


def test_the_pdfs_credit_shows_until_the_club_supports_the_app(env):
    import os

    from club_minutes import pdf as pdfmod
    club, *_ = env
    reader = pypdf.PdfReader(io.BytesIO(pdf := pdfmod.application(club, applications.sample(club, club.membership))))
    links = [a.get_object()["/A"]["/URI"] for p in reader.pages for a in p.get("/Annots", []) if "/A" in a.get_object()]
    assert all("Made with Club Minutes\nby KO4CGQ" in p.extract_text() for p in reader.pages) and links.count(pdfmod.PROJECT_URL) >= len(reader.pages)
    if out := os.environ.get("APPLICATION_PDF"):  # to look at it
        Path(out).write_bytes(pdf)
    club.save_site_settings({("club", "supports_app"): True})
    reader = pypdf.PdfReader(io.BytesIO(pdfmod.application(club, applications.sample(club, club.membership))))
    assert not any("Made with Club Minutes" in p.extract_text() for p in reader.pages)


def test_a_signed_application_keeps_the_club_as_it_was(env, monkeypatch):
    from club_minutes import branding, treasurer
    from club_minutes import pdf as pdfmod
    club, as_, sent, tmp = env
    monkeypatch.setattr(branding, "DATA", tmp)
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": [], "settings": {"rates": {"initiation": [{"from": "2000-01-01", "cents": 2500}]}}})
    club.save_site_settings({("club", "address"): "123 Main St, Anytown", ("membership", "club_lines"): ["Secretary signature"]})
    _, token = send_link(as_, sent)
    as_(None).post(f"/apply/{token}", data=good(club, token))
    as_("n0cccc").post(f"/applications/{applications.find(token)['id']}/sponsor", data={"answer": "yes"})
    a = applications.find(token)
    assert a["sponsor"]["name"] == club.name("n0cccc") and a["doc"]["ham"] and a["doc"]["credit"]
    assert a["doc"]["sheet"] == applications.sheet_colour()  # the headings' colour, kept like the logo

    def text():
        return " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdfmod.application(club, applications.find(token)))).pages).split())
    before = text()
    assert "123 Main St, Anytown" in before and "Secretary signature" in before and "($25.00)" in before and "N0CALL" in before
    club.save_site_settings({("club", "name"): "Renamed Club", ("club", "address"): "", ("club", "ham"): False, ("club", "supports_app"): True,
                             ("membership", "club_lines"): ["Something new"]})
    monkeypatch.setattr(treasurer, "load", lambda: {"entries": [], "settings": {"rates": {"initiation": [{"from": "2000-01-01", "cents": 9900}]}}})
    assert text() == before  # name, address, callsign, the club's lines, the amount and the credit as signed


def test_a_guest_name_over_100_characters_matches_its_application():
    long = "Jane " + "Doe" * 40
    items = [{"guest": " ".join(long.split())[:100], "sent": 1}]  # as send() and record_paper() store it
    assert applications.for_guest(items, long) is items[0]
