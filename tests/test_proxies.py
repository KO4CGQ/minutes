"""Trusted proxies (proxies.py): whose word on a visitor's address counts, the setting, and what it shows."""
import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from club_minutes import club as clubmod
from club_minutes import proxies, web
from club_minutes.auth import Auth
from club_minutes.club import Club

FIX = Path(__file__).parent / "fixtures"
ROSTER = [{"id": "pres", "first": "Jane", "last": "Doe", "role": "President"}, {"id": "n0call", "first": "John", "last": "Doe"}]


def seen(peer, xff=None, trusted=(), proto=None, scheme="http", type_="http"):
    """(the address, the scheme) the app gets for a connection from `peer`."""
    got = {}

    async def app(scope, receive, send):
        got.update(scope)
    heads = [(b"x-forwarded-for", x.encode()) for x in ([xff] if isinstance(xff, str) else xff or [])]
    heads += [(b"x-forwarded-proto", proto.encode())] if proto else []
    scope = {"type": type_, "client": (peer, 5000), "scheme": scheme, "headers": heads}
    asyncio.run(proxies.Visitor(app, lambda: proxies.parse(list(trusted)))(scope, None, None))
    assert got[proxies.PEER] == peer
    return got["client"] and got["client"][0], got["scheme"]


def test_a_header_counts_only_from_a_trusted_proxy():
    assert seen("192.0.2.10", "198.51.100.7", proto="https") == ("192.0.2.10", "http")  # nobody listed: forged
    assert seen("192.0.2.10", "198.51.100.7", ["192.0.2.10"], "https") == ("198.51.100.7", "https")
    assert seen("192.0.2.11", "198.51.100.7", ["192.0.2.10"], "https") == ("192.0.2.11", "http")  # its neighbour isn't
    assert seen("192.0.2.11", "198.51.100.7", ["192.0.2.0/28"]) == ("198.51.100.7", "http")
    for local in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):  # this server's own proxy: always, whatever is listed
        assert seen(local, "198.51.100.7", ["192.0.2.10"], "https") == ("198.51.100.7", "https")
    assert seen("::ffff:192.0.2.10", "198.51.100.7", ["192.0.2.10"])[0] == "198.51.100.7"  # a dual-stack socket's spelling
    assert seen("2001:db8::10", "2001:db8:ffff::7", ["2001:db8::10"])[0] == "2001:db8:ffff::7"
    assert seen("192.0.2.10", None, ["192.0.2.10"])[0] == "192.0.2.10"


def test_what_the_visitor_wrote_themselves_is_never_believed():
    one = ["192.0.2.10"]
    assert seen("192.0.2.10", "127.0.0.1, 198.51.100.7", one)[0] == "198.51.100.7"  # they sent the first; the proxy added the last
    assert seen("192.0.2.10", ["203.0.113.1", "198.51.100.7"], one)[0] == "198.51.100.7"  # in two headers
    assert seen("192.0.2.10", "203.0.113.1, 198.51.100.7, 192.0.2.10", one)[0] == "198.51.100.7"  # through two of ours
    assert seen("192.0.2.10", "127.0.0.1, 192.0.2.11", ["192.0.2.0/28"])[0] == "192.0.2.11"  # a visitor within a listed range can't say they're this server
    assert seen("127.0.0.1", "127.0.0.1")[0] == "127.0.0.1"
    assert seen("192.0.2.10", "203.0.113.1, unknown", one)[0] is None and seen("127.0.0.1", "x" * 5000)[0] is None  # unreadable: nobody's, never the proxy's own
    assert seen("192.0.2.10", "203.0.113.1, unknown, 192.0.2.10", one)[0] == "192.0.2.10"  # nothing before it counts
    assert seen("192.0.2.10", "", one)[0] == "192.0.2.10"  # none sent: the proxy itself asks
    assert seen("192.0.2.10", "fe80::1%eth0", one)[0] == "fe80::1" and seen("192.0.2.10", "::1%<b>", one)[0] == "::1"
    assert seen("192.0.2.10", "198.51.100.7", one, "http, https")[1] == "https" and seen("192.0.2.10", "198.51.100.7", one, "wss")[1] == "http"
    assert seen("192.0.2.10", "198.51.100.7:4711", one)[0] == "198.51.100.7" and seen("192.0.2.10", "[2001:db8::7]:4711", one)[0] == "2001:db8::7"
    assert seen("192.0.2.10", "198.51.100.7", one, "gopher") == ("198.51.100.7", "http")
    assert seen("192.0.2.10", "198.51.100.7", one, "https", "ws", "websocket") == ("198.51.100.7", "wss")


def test_wide_or_wrong_entries_are_refused():
    for bad in ("0.0.0.0/0", "::/0", "10.0.0.0/8", "100.64.0.0/10", "fd7a:115c:a1e0::/48", "proxy.example.org", "", "*", "192.0.2.300", "0.0.0.0", "224.0.0.1", "::ffff:192.0.2.1", "192.0.2.1 192.0.2.2"):
        with pytest.raises(ValueError, match="Trusted proxies"):
            proxies.parse([bad])
    with pytest.raises(ValueError, match="up to 20"):
        proxies.parse([f"192.0.2.{i}" for i in range(21)])
    with pytest.raises(ValueError, match="a list"):
        proxies.parse("192.0.2.1")
    assert [proxies.shown(n) for n in proxies.parse(["192.0.2.10", "192.0.2.10/32", "198.51.100.9/28", "2001:db8::1"])] == ["192.0.2.10", "198.51.100.0/28", "2001:db8::1"]


def test_the_setting_is_an_admins_after_a_fresh_confirmation_and_works_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(clubmod, "DATA", tmp_path)
    monkeypatch.setattr(web, "DATA", tmp_path)
    c = Club(FIX / "test-club.yaml", roster=ROSTER)
    a = Auth(c, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", c)
    c.save_app_admins({"pres"})

    def as_(who, peer="203.0.113.6"):
        t = TestClient(web.app, client=(peer, 5000), follow_redirects=False)
        t.cookies.set(web.COOKIE, a.new_session(who))
        return t

    def save(text, who="pres"):
        return as_(who).post("/admin/site/proxies", data={"proxies": text})
    assert save("192.0.2.10").status_code == 403  # not in admin mode
    monkeypatch.setattr(web, "admin_mode", lambda request: True)
    assert save("192.0.2.10", "n0call").status_code == 404
    assert save("192.0.2.10").headers["location"].startswith("/admin/confirm?next=") and c.trusted_proxies == ()
    monkeypatch.setattr(web, "fresh_confirm", lambda request, next: None)
    for bad in ("0.0.0.0/0", "nonsense"):
        assert "error=" in save(bad).headers["location"] and c.trusted_proxies == ()
    assert "note=" in save("192.0.2.10, 198.51.100.0/28\n").headers["location"]
    assert [str(n) for n in c.trusted_proxies] == ["192.0.2.10/32", "198.51.100.0/28"] and [str(n) for n in Club(FIX / "test-club.yaml", roster=ROSTER).trusted_proxies] == ["192.0.2.10/32", "198.51.100.0/28"]
    log = [json.loads(x) for x in (tmp_path / "admin-log.jsonl").read_text().splitlines()]
    assert log[-1]["trusted_proxies"] == "192.0.2.10/32, 198.51.100.0/28"
    n = len(log)
    save("192.0.2.10/32 198.51.100.0/28")  # the same: nothing to do
    assert len((tmp_path / "admin-log.jsonl").read_text().splitlines()) == n
    page = as_("pres", "192.0.2.10").get("/admin/site/connections", headers={"x-forwarded-for": "203.0.113.99"}).text
    assert "203.0.113.99 (LAN), through the proxy at 192.0.2.10." in page  # (LAN: Python counts the example addresses as private)
    page = as_("pres", "192.0.2.99").get("/admin/site/connections", headers={"x-forwarded-for": "203.0.113.99"}).text
    assert "isn't trusted: 192.0.2.99" in page and "203.0.113.99" not in page
    monkeypatch.setenv("CLUB_MINUTES_ROSTER_API_TOKEN", "s3cret")  # the roster API: never through a proxy, trusted or not
    monkeypatch.setenv("CLUB_MINUTES_ROSTER_API_ALLOW", "203.0.113.99")
    h = {"authorization": "Bearer s3cret"}
    assert as_("pres", "203.0.113.99").get("/api/roster", headers=h).status_code == 200
    for xff in ("203.0.113.99", "127.0.0.1"):
        assert as_("pres", "192.0.2.10").get("/api/roster", headers=h | {"x-forwarded-for": xff}).status_code != 200
    assert "note=" in save("").headers["location"] and c.trusted_proxies == ()
