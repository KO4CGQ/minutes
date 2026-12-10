"""A club moving to a new address: auth.other_names keeps the old hostname working beside rp_id (the public name)."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from test_auth import FIX, _SoftPasskey
from test_calview import signed_in

from club_minutes import auth as auth_mod
from club_minutes import web
from club_minutes.club import Club

NEW, OLD = "minutes.example.org", "old-name.example-tailnet.ts.net"


@pytest.fixture
def two(tmp_path, monkeypatch):
    t, _club, a = signed_in(tmp_path, monkeypatch, "n0aaaa")
    a.rp_id, a.other_names = NEW, [OLD]
    return t, a


def req(host: str, scheme: str = "http") -> Request:
    return Request({"type": "http", "scheme": scheme, "method": "GET", "path": "/", "query_string": b"", "server": (host, 80),
                    "headers": [(b"host", host.encode())]})


def test_both_names_are_ours_and_a_forged_host_still_falls_back(two, monkeypatch):
    _, a = two
    assert a.names == [NEW, OLD]
    assert web.our_name(req(OLD.upper())) == OLD and web.our_name(req("evil.example.com")) is None
    assert web.is_https(req(OLD)) and web.is_https(req(NEW)) and not web.is_https(req("evil.example.com"))
    sent = []
    monkeypatch.setattr(a, "send_link", lambda email, nxt, base_url=None, **kw: sent.append(base_url))
    monkeypatch.setattr(a, "base_url", f"https://{NEW}")
    t = TestClient(web.app)
    for host, want in ((OLD, f"https://{OLD}"), (NEW, f"https://{NEW}"), ("evil.example.com", f"https://{NEW}")):
        t.post("/login/email", data={"email": "amy@example.org"}, headers={"host": host}, follow_redirects=False)
        assert sent[-1] == want
    assert web.link_host(f"https://{OLD}/page") == "on this site"


def test_links_for_others_use_the_public_name_and_ones_for_the_asker_keep_theirs(two, monkeypatch):
    """Minutes submitted on an old name email everyone the public name's link, which outlasts the old one."""
    _, a = two
    monkeypatch.setattr(a, "base_url", f"https://{NEW}")
    assert web.base_url(req(OLD)) == f"https://{NEW}" and web.base_url(req(OLD), to_self=True) == f"https://{OLD}"
    assert web.base_url(req(NEW)) == f"https://{NEW}" == web.base_url(req(NEW), to_self=True)
    a.other_names = []  # not moving: as before
    assert web.base_url(req("192.0.2.5")) == "http://192.0.2.5"


def test_origins_default_to_every_name(tmp_path):
    club = Club(FIX / "test-club.yaml", roster=[])
    club.auth = {"rp_id": NEW, "other_names": [OLD.upper()]}
    assert auth_mod.Auth(club, tmp_path / "a.sqlite").origins == [f"https://{NEW}", f"https://{OLD}"]


def test_passkeys_are_made_and_checked_on_the_requests_own_name(two, monkeypatch):
    _, a = two
    cid, opts = a.registration_options("n0aaaa", OLD)
    assert json.loads(opts)["rp"]["id"] == OLD
    assert json.loads(a.registration_options("n0aaaa", "evil.example.com")[1])["rp"]["id"] == NEW  # not ours: the public name
    seen = {}

    def fake_verify(**kw):
        seen.update(kw)
        return SimpleNamespace(aaguid="", credential_id=b"id1", credential_public_key=b"k", sign_count=0)
    monkeypatch.setattr(auth_mod, "verify_registration_response", fake_verify)
    a.register("n0aaaa", cid, {}, "phone", OLD)
    assert seen["expected_rp_id"] == OLD and seen["expected_origin"] == [f"https://{OLD}"]
    assert a.db.execute("select rp_id from passkeys").fetchone()[0] == OLD
    assert [p["rp_id"] for p in a.passkeys("n0aaaa")] == [OLD]


def test_a_passkey_signs_in_only_on_the_name_it_was_made_on(two):
    _, a = two
    key = _SoftPasskey(a, "n0aaaa")  # an old passkey: its rp_id is NULL
    key.a = SimpleNamespace(rp_id=OLD, origins=[f"https://{OLD}"])
    cid, opts = a.authentication_options(OLD)
    assert a.authenticate(cid, key.assertion(opts, 0x01), rp_id=OLD) == "n0aaaa"
    cid, opts = a.authentication_options(NEW)  # on the new name, the old name's passkey (signed for the old name) is refused
    with pytest.raises(Exception):  # noqa: B017  (the signature is over the old name's hash, so it can't verify)
        a.authenticate(cid, key.assertion(opts, 0x01), rp_id=NEW)


def test_the_moving_notice_shows_only_on_another_name(two):
    t, a = two
    _SoftPasskey(a, "n0aaaa")  # made before names were recorded
    for host, notice in ((OLD, True), (NEW, False)):
        c = TestClient(web.app, base_url=f"https://{host}")
        c.cookies.set(web.COOKIE, t.cookies.get(web.COOKIE))
        text = c.get("/account").text
        assert ("This site is moving to" in text and f'href="https://{NEW}/"' in text) is notice
        assert f'<td class="opt">{OLD}</td>' in text # made before names were recorded: the old name, by name
    a.other_names = []
    assert "This site is moving" not in TestClient(web.app, base_url=f"https://{NEW}").get("/login").text


def test_the_moving_notice_asks_for_a_passkey_only_of_members_who_use_one_here(two):
    t, a = two
    c = TestClient(web.app, base_url=f"https://{OLD}")
    c.cookies.set(web.COOKIE, t.cookies.get(web.COOKIE))
    asks = lambda: "add a passkey" in c.get("/account").text
    assert not asks()  # signs in by email: just the new address
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, created, rp_id) values ('p1','n0aaaa',x'00',0,0,?)", (OLD,))
    assert asks()
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, created, rp_id) values ('p2','n0aaaa',x'00',0,0,?)", (NEW,))
    assert not asks()  # has one there already


def test_admin_confirm_offers_only_passkeys_that_work_on_this_name(two, tmp_path):
    _, a = two
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, created) values ('AAAA','n0aaaa',x'00',0,0)")  # from before 1.4
    assert a.has_passkey_on("n0aaaa", OLD) and not a.has_passkey_on("n0aaaa", NEW)  # unrecorded: the old name's
    assert json.loads(a.step_up_options("n0aaaa", NEW)[1])["allowCredentials"] == []
    assert [c["id"] for c in json.loads(a.step_up_options("n0aaaa", OLD)[1])["allowCredentials"]] == ["AAAA"]
    a.other_names = []  # a club that never moved: its unrecorded passkeys are on rp_id
    assert a.has_passkey_on("n0aaaa", NEW)
    # an origin with a port stays accepted for its host (as before 1.4); another host's never is
    club = Club(FIX / "test-club.yaml", roster=[])
    club.auth = {"rp_id": "Minutes.Example.org", "origins": ["https://minutes.example.org:8443"], "other_names": [OLD]}
    b = auth_mod.Auth(club, tmp_path / "b.sqlite")
    assert b.rp_id == NEW and b._origins(NEW) == ["https://minutes.example.org:8443"] and b._origins(OLD) == [f"https://{OLD}"]
    # one name: the configured list exactly as before 1.4 (a subdomain or an app's origin keeps working)
    club.auth = {"rp_id": "example.org", "origins": ["https://app.example.org", "android:apk-key-hash:abc"]}
    c = auth_mod.Auth(club, tmp_path / "c.sqlite")
    assert c._origins("example.org") == ["https://app.example.org", "android:apk-key-hash:abc"]


def test_a_new_passkey_is_refused_only_for_one_that_works_on_this_name(two):
    """A password manager won't make a passkey whose excluded list holds any of its own, whatever name it's for."""
    _, a = two
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, created) values ('AAAA','n0aaaa',x'00',0,0)")  # from before 1.4
    excluded = lambda name: [c["id"] for c in json.loads(a.registration_options("n0aaaa", name)[1])["excludeCredentials"]]
    assert excluded(NEW) == [] and excluded(OLD) == ["AAAA"]


def test_who_has_moved(two):
    _, a = two
    a.club.members["n0bbbb"].status = "Active"
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, created, rp_id) values ('p1','n0aaaa',x'00',0,0,?)", (NEW,))
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, created, rp_id) values ('p2','n0bbbb',x'00',0,0,?)", (OLD,))
    done, active, waiting = a.moved()
    assert done == 1 and waiting == ["n0bbbb"] and active >= 2


def test_an_emailed_link_offers_a_passkey_only_on_the_new_name(two):
    """A passkey made on the old name breaks when it's dropped, and doesn't count as moved."""
    _, a = two
    for host, offered in ((OLD, False), (NEW, True)):
        c = TestClient(web.app, base_url=f"https://{host}")
        c.get("/login/link?t=" + a.create_link("n0aaaa").split("t=")[1], follow_redirects=False)
        assert (c.cookies.get(web.PK_OFFER) == "1") is offered
        c.cookies.set(web.PK_OFFER, "1")  # a cookie left from the new name: the old name still doesn't offer
        assert ('id="pkoffer"' in c.get("/").text) is offered
