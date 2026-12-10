"""Mobile first: every page fits a phone's width (no sideways scrolling), checked in a real browser at 375px.
The same visit fails on anything the Content Security Policy blocks, or a script error.

New GET pages are picked up automatically from the app's routes. Pages are served to the browser straight from
the test client, so no server runs. Run in Chromium, Firefox and WebKit; an engine that isn't installed is skipped
(`uv run playwright install chromium firefox webkit`, then `sudo .venv/bin/playwright install-deps` once).
"""
import datetime as dt
import re
from pathlib import Path

import pytest
import test_applications as ta

from club_minutes import auth as authmod
from club_minutes.auth import Auth
from club_minutes.club import Club
from club_minutes.web import SITE_TABS

phone_env = ta.env  # the applications tests' club, sign-ins and data folder
FIX = Path(__file__).parent / "fixtures"
SKIP = {"/logout", "/login/link", "/healthz"}  # not pages
EXTRA = ["/links?edit=1", "/calendar?view=month", "/members/n0admn/edit", "/treasurer?tab=money", "/treasurer?tab=bills", "/treasurer?tab=settings"] + [f"/admin/security/{t}" for t in ("signins", "devices", "failed", "bans", "admin", "backups", "uploads")] + ["/help/officers", "/help/server-admin"]
EXTRA += [f"/admin/site/{t[0]}" for t in SITE_TABS if t[0] != "look"]  # every Site tab
IPV6 = "2001:db8:85a3:1234:5678:8a2e:370:7334"  # real addresses can be this long
ENGINES = ["chromium", "firefox", "webkit"]  # Chrome/Edge, Firefox, and Safari's engine (close to Safari, not the same)
# Text whose contrast with what's behind it is under 3:1 (WCAG's floor for large text; body text wants 4.5):
# a colour left at its light-mode value shows up here in dark mode. Site's colour previews are meant to differ.
LOW_CONTRAST = """() => {
  const rgb = (s) => { const n = s.match(/[\\d.]+/g).map(Number);
    return s.startsWith("color(") ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1]; };
  const lum = ([r, g, b]) => [r, g, b].map((v) => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
  const behind = (el) => { for (; el; el = el.parentElement) { const c = rgb(getComputedStyle(el).backgroundColor); if (c[3] > 0.5) return c; }
    return rgb(getComputedStyle(document.documentElement).backgroundColor); };
  const out = [];
  for (const el of document.body.querySelectorAll("*")) {
    if (el.closest(".tp, svg, [hidden]") || !el.getClientRects().length) continue;
    const text = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim();
    const st = getComputedStyle(el);
    if (!text || st.visibility === "hidden" || +st.opacity === 0) continue;
    const [a, b] = [lum(rgb(st.color)), lum(behind(el))];
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    if (ratio < 3) out.push(`${el.tagName.toLowerCase()}.${el.className} "${text.slice(0, 30)}" ${ratio.toFixed(1)}:1`);
  }
  return out;
}"""
# What a person using a screen reader, a thumb or old eyes would trip on, per page (returns problem lists):
#  - a field with no label of its own (a wrapping label, for=, aria-label or aria-labelledby; hidden fields excepted)
#  - a checkbox or radio under 24px (WCAG 2.2, 2.5.8). Its label counts when it is the input's label: a tap on a label
#    switches the box, so a label of 24px or more is a big enough target, as WCAG's "same function" rule has it
#  - two buttons, or two links to different places, of one name in different rows, list items or cards ("Remove", "Edit": which one?)
#  - a .fmtgrid (Site's form grids, three columns; hidden fields take no cell) whose cells don't fill whole rows: one missing cell shifts the rest
AUDIT = """() => {
  const shown = (el) => el.getClientRects().length > 0 && !el.closest("[hidden]");
  const nm = (el) => { if (el.nodeType === 3) return el.textContent; if (el.nodeType !== 1 || el.getAttribute("aria-hidden") === "true") return "";
    const l = el.getAttribute("aria-label"); if (l) return l; if (el.tagName === "IMG") return el.alt;
    return [...el.childNodes].map(nm).join(""); };
  const name = (el) => (el.getAttribute("aria-label") || (el.getAttribute("aria-labelledby") || "").split(/\\s+/).map((i) => document.getElementById(i)?.textContent || "").join(" ")
    || [...el.childNodes].map(nm).join("") || el.title || "").replace(/\\s+/g, " ").trim().toLowerCase();
  const out = { unlabelled: [], small: [], repeated: [], grid: [], touching: [] };
  const desc = (el) => `${el.tagName.toLowerCase()}[${el.name || el.id || el.type || ""}]`;
  for (const el of document.querySelectorAll("input, select, textarea")) {
    if (["hidden", "submit", "button", "reset", "image"].includes(el.type)) continue;
    const ids = (el.getAttribute("aria-labelledby") || "").split(/\\s+/).filter((i) => document.getElementById(i));
    if (!el.getAttribute("aria-label") && !ids.length && !el.labels.length) out.unlabelled.push(desc(el));
    if (["checkbox", "radio"].includes(el.type) && shown(el) && getComputedStyle(el).opacity !== "0") {
      const big = (r) => r.width >= 24 && r.height >= 24;
      if (!big(el.getBoundingClientRect()) && ![...el.labels].some((l) => shown(l) && big(l.getBoundingClientRect()))) {
        const r = el.getBoundingClientRect(); out.small.push(`${desc(el)} ${Math.round(r.width)}x${Math.round(r.height)}`); }
    }
  }
  const byName = {};
  for (const el of document.querySelectorAll("button, a[href], input[type=submit]")) {
    const row = el.closest("tr, li, .card"), n = el.matches("input") ? el.value.toLowerCase() : name(el);
    if (row && n && shown(el) && !el.closest("[aria-hidden=true]")) (byName[n] ??= new Map()).set(row, el.matches("a") ? el.getAttribute("href") : el);
  }
  for (const [n, rows] of Object.entries(byName)) if (new Set(rows.values()).size > 1) out.repeated.push(`"${n}" x${rows.size}`);
  for (const el of document.querySelectorAll(".card + .card")) {  // two cards one under another need a gap
    const a = el.previousElementSibling.getBoundingClientRect(), b = el.getBoundingClientRect();
    if (a.height && b.height && b.top >= a.bottom - 1 && b.top - a.bottom < 4) out.touching.push(el.textContent.trim().slice(0, 30));
    // a grid's or flex row's own gap spaces its cards: a margin too would set a row's cards at different heights
    if (/grid|flex/.test(getComputedStyle(el.parentElement).display) && getComputedStyle(el).marginTop !== "0px") out.touching.push("margin in a grid: " + el.textContent.trim().slice(0, 30)); }
  for (const g of document.querySelectorAll(".fmtgrid")) if ([...g.children].filter((c) => c.type !== "hidden").length % 3) out.grid.push(`${g.children.length} cells: ${g.textContent.trim().slice(0, 30)}`);
  return out;
}"""
# Identical names that are fine, with the reason (matched on the lower-case name)
SAME_NAME_OK = {}
LONG_AGENT = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"


def pages(app) -> list[str]:
    return [r.path for r in app.routes if "GET" in getattr(r, "methods", ()) and "{" not in r.path
            and not r.path.startswith(("/static", "/api", "/docs", "/redoc", "/openapi")) and r.path not in SKIP] + EXTRA


@pytest.mark.parametrize("engine", ENGINES)
def test_every_page_fits_a_phone(tmp_path, monkeypatch, engine):
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Amy", "last": "Appleseed", "email": "amy@example.org", "role": "President", "officer": True},
                                               {"id": "n0nomn", "first": "Jane", "last": "Doe", "email": "jane@example.org"}])
    club.admins = {"n0admn"}
    from club_minutes import branding, theme, treasurer
    monkeypatch.setattr(branding, "DATA", tmp_path)  # the colours saved below stay in this test
    monkeypatch.setattr(treasurer, "DATA", tmp_path)  # each engine starts with the same books
    ts = treasurer.load()
    treasurer.set_general(ts, "n0admn", "preview", "2026-01-01", 4, 2, True)  # so Who owes what has rows
    treasurer.set_fund(ts, "n0admn", "Drinks fund", "Cash", ["n0admn"])
    import datetime as _dt
    for cents_, note in (("81", "Gas bill"), ("2884", "Paid insurance"), ("10", "Pizza for the fox hunt")):  # so Spending has a chart
        treasurer.record(club, ts, "n0admn", "expense", cents_, _dt.date.today().isoformat(), "Checking", note=note)
    treasurer.save(ts)
    club._yaml_links = [{"label": "Constitution and Bylaws of the club, the long version", "url": "https://example.org/a/very/long/address/bylaws.pdf"}]
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    tok = a.new_session("n0admn", LONG_AGENT, IPV6, "passkey")
    a.set_admin(tok, 60)
    a.db.execute("insert into passkeys (id, member, public_key, sign_count, transports, label, created) values (?,?,?,?,?,?,?)",
                 ("pk1", "n0admn", b"", 0, "[]", "Google Password Manager", 1794143748))
    a.ban(IPV6, 24, "too many failed sign-ins from this address", "automatic")
    a.event("passkey_failed", IPV6, "n0admn", detail="The signature didn't match the passkey on file", agent=LONG_AGENT)
    a.event("bad_link", "203.0.113.7", agent=LONG_AGENT)  # not banned: the row keeps its Ban button
    web._admin_log(type("R", (), {"state": type("S", (), {"real_member": "n0admn"}), "client": type("C", (), {"host": IPV6})})(),
                   on=True, until=1794143748, confirmed_by="passkey")
    # pages that need something behind their address: minutes to correct, an emailed confirmation link, a recovery under way
    import datetime as _d

    from club_minutes import recovery
    from club_minutes.meeting import Item, Meeting
    monkeypatch.setattr(recovery, "DATA", tmp_path)
    sent = []
    monkeypatch.setattr(authmod, "send_email", lambda to, subject, body, **kw: sent.append(body))
    m = Meeting(date=_d.date(2026, 10, 15), status="published", leader="n0admn", in_person=["n0admn"],
                sections={"Old Business": [Item("Ordered patches")]})
    open_ = Meeting(date=_d.date(2026, 10, 1), status="draft", leader="n0admn")  # its "Continue minutes" button in every top bar
    monkeypatch.setattr(web.archive, "meetings", [m, open_])
    monkeypatch.setattr(web.archive, "by_slug", {m.slug: m, open_.slug: open_})
    assert a.start_email_change("n0admn", "new@example.org", base_url="http://testserver") is None
    token = sent[-1].split("/email/confirm?t=")[1].split()[0]
    extra_pages = [f"/meetings/{m.slug}/correct", f"/email/confirm?t={token}"]
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, tok)

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), follow_redirects=route.request.method == "POST",  # Chromium won't take a redirect handed back here
                      content=route.request.post_data_buffer, headers={"content-type": route.request.headers.get("content-type", "")})
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        too_wide, blocked, path, seen, audit = {}, [], "", [], {}
        # the security policy runs no inline handlers or unmarked scripts: anything it blocks, or any script error, fails
        page.on("console", lambda m: m.type == "error" and ("Content Security Policy" in m.text or "Pattern attribute" in m.text) and blocked.append((path, m.text[:200])))
        page.on("pageerror", lambda e: blocked.append((path, str(e)[:200])))

        def inspect(label):  # the checks every page gets, once it is showing
            if (w := page.evaluate("document.documentElement.scrollWidth")) > 375:
                too_wide[label] = w
            page.evaluate("document.querySelectorAll('details').forEach((d) => d.open = true)")  # closed parts count too
            found = page.evaluate(AUDIT)
            found["repeated"] = [n for n in found["repeated"] if n.rsplit(" x", 1)[0].strip('"') not in SAME_NAME_OK]
            if bad := {k: v[:6] for k, v in found.items() if v}:
                audit[label] = bad

        for path in pages(web.app) + extra_pages:
            r = c.get(path, follow_redirects=False)
            if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
                continue
            page.goto("http://testserver" + path)
            seen.append(path)
            inspect(path)
        # the console's New Business: its Items and Motions cards
        page.goto(f"http://testserver/console/{open_.slug}")
        page.get_by_role("button", name="New Business").click()
        inspect("the console's New Business")
        # a recovery under way (the page above showed no recovery), and the correction's preview, which only a POST shows
        recovery.start(club, "n0admn", "n0nomn", [], "Motion to restore admin access", "http://testserver")
        page.goto("http://testserver/recover")
        seen.append("/recover")
        inspect("/recover (under way)")
        page.goto(f"http://testserver/meetings/{m.slug}/correct")
        # a guest row just added: its Remove takes it away at once, focus back on + Add; a saved item's is still Keep it
        page.locator("summary:has-text('Guests')").click()
        page.get_by_role("button", name="+ Add a guest").click()
        added = page.locator("fieldset.guest").count()
        page.get_by_role("button", name="Remove A guest left out").click()
        dropped = (added, page.locator("fieldset.guest").count(), page.evaluate("document.activeElement.textContent"))
        page.locator("summary:has-text('Old Business')").click()
        dropped += (page.locator(".item label.rm input[type=checkbox]").count(),)
        page.locator("textarea").first.fill("Ordered the patches")
        page.locator("input[name=reason]").fill("A typing mistake")
        path = "the correction preview"
        page.get_by_role("button", name="Preview the changes").click()
        page.wait_for_selector("table.diff")
        inspect(path)
        # each of Moved by / Seconded by leaves out whoever is in the other
        page.goto("http://testserver/business?tab=motions")
        lists = []
        for picked, other in (("mover", "seconder"), ("seconder", "mover")):
            page.fill(f"input[name={picked}] >> nth=-1", "Amy Appleseed")
            page.focus(f"input[name={other}] >> nth=-1")
            lists.append(page.locator(f"input[name={other}] >> nth=-1 >> xpath=.. >> li").all_inner_texts())
            page.fill(f"input[name={picked}] >> nth=-1", "")
        # Site → Colours: a colour shows in the two previews only; Cancel puts back what was saved; Save keeps it,
        # and the whole site then uses the palette the preview showed
        page.goto("http://testserver/admin/site#colours")
        form, light = page.locator("form[data-colours]"), page.locator(".tp[data-mode=light]")
        was = light.get_attribute("style")
        form.locator("input[name=main]").fill("#4f6f2a")
        form.locator(".unsaved").wait_for(state="visible")
        tried = light.get_attribute("style")
        form.locator("[data-cancel]").click()
        cancelled = (form.locator(".unsaved").is_hidden(), light.get_attribute("style") == was, form.locator("input[name=main]").input_value())
        # the hex box: a typed code (short, no #) sets the picker and the preview; a wrong one is marked, the picker kept
        form.locator("[data-hex=main]").fill("4F6")
        form.locator(".unsaved").wait_for(state="visible")
        hexed = [form.locator("input[name=main]").input_value()]
        form.locator("[data-hex=main]").fill("#zz")
        hexed += [form.locator("[data-hex=main]").get_attribute("aria-invalid"), form.locator("input[name=main]").input_value()]
        form.locator("[data-cancel]").click()
        hexed += [form.locator("[data-hex=main]").input_value() == form.locator("input[name=main]").input_value()]
        # Cancel while a preview is about to be asked for, then while its answer is on the way: neither comes back after it;
        # and a preview that never arrives (the page left, no network) is no script error (a failure goes in `blocked`)
        form.locator("input[name=main]").fill("#2a4f6f")
        form.locator("[data-cancel]").click()
        page.wait_for_timeout(600)
        late = [form.locator(".unsaved").is_hidden()]
        held = []
        page.route("**/admin/site/colours/preview?*", lambda route: held.append(route))
        with page.expect_request("**/admin/site/colours/preview?*"):
            form.locator("input[name=main]").fill("#2a4f6f")
        form.locator("[data-cancel]").click()
        page.wait_for_timeout(100)
        serve(held.pop())
        page.wait_for_timeout(600)
        late += [form.locator(".unsaved").is_hidden(), light.get_attribute("style") == was]
        page.unroute("**/admin/site/colours/preview?*")
        page.route("**/admin/site/colours/preview?*", lambda route: route.abort())
        path = "a colours preview that never arrives"
        with page.expect_event("requestfailed"):
            form.locator("input[name=main]").fill("#2a4f6f")
        page.wait_for_timeout(300)
        page.unroute("**/admin/site/colours/preview?*")
        path = "Site → Colours"
        form.locator("input[name=main]").fill("#4f6f2a")
        form.locator(".unsaved").wait_for(state="visible")
        with page.expect_navigation():
            form.locator("button.btn:not([type=button])").click()
        nav_bg = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--nav-bg').trim()")
        colours = (branding.colours()["main"], "Colours saved." in page.content(), f"--nav-bg: {nav_bg}" in tried)
        branding.reset_colours()
        # Security → Failed attempts: Details opens over the page with the browser's user agent; Esc closes it
        page.goto("http://testserver/admin/security/failed")
        page.locator("button[popovertarget=ev1]").first.click()
        details = (page.locator("#ev1").evaluate("p => p.matches(':popover-open')"), "iPhone" in page.locator("#ev1").inner_text(),
                   page.evaluate("document.documentElement.scrollWidth") <= 375)
        page.keyboard.press("Escape")
        details += (not page.locator("#ev1").evaluate("p => p.matches(':popover-open')"),)
        # dark mode, as a phone set to dark: every page again, any text too faint against its background
        dark = browser.new_page(viewport={"width": 375, "height": 800}, color_scheme="dark")
        dark.route("http://testserver/**", serve)
        dim = {}
        for path in seen:
            dark.goto("http://testserver" + path)
            dark.add_style_tag(content="*, *::before, *::after { transition: none !important; }")  # the colours as they settle, not mid-fade (a button's .15s background)
            if low := dark.evaluate(LOW_CONTRAST):
                dim[path] = low[:4]
            if dark.evaluate("getComputedStyle(document.body).backgroundColor.match(/[\\d.]+/g).slice(0, 3).some((v) => +v > 80)"):
                dim[path] = ["the page isn't dark"]
        browser.close()
    assert tried != was and cancelled == (True, True, theme.DEFAULT) and colours == ("#4f6f2a", True, True), (cancelled, colours)
    assert not dim, f"dark mode: text too faint for its background: {dim}"
    assert details == (True, True, True, True), details
    assert hexed == ["#44ff66", "true", "#44ff66", True], hexed  # the box follows Cancel too
    assert late == [True, True, True], late
    assert dropped == (1, 0, "+ Add a guest", 1), dropped  # added, removed at once, focus on + Add; the saved item keeps Keep it
    assert lists == [["(nobody)", "Jane Doe"]] * 2, lists  # Amy is left out of the other box, whichever she is in
    assert not audit, f"labels, touch targets, repeated button names, form grids, touching cards: {audit}"
    assert not too_wide, f"pages wider than a 375px phone: {too_wide}"
    assert not blocked, f"blocked by the security policy, or a script error: {blocked}"


@pytest.mark.parametrize("engine", ENGINES)
def test_view_as_shows_a_dialog_instead_of_sending_changes(tmp_path, monkeypatch, engine):
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Amy", "last": "Appleseed", "email": "amy@example.org", "role": "President", "officer": True},
                                               {"id": "n0bbbb", "first": "Bob", "last": "Bloggs", "email": "bob@example.org"}])
    club.admins = {"n0admn"}
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    tok = a.new_session("n0admn")
    a.set_admin(tok, 60)
    a.set_view_as(tok, "n0bbbb")
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, tok)
    posts = []

    def serve(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        page.route("http://testserver/**", serve)
        page.goto("http://testserver/business?tab=notes")
        page.fill("textarea[name=text]", "Away this week")
        page.click("text=Send note")
        assert page.is_visible("#readonly") and "Bob Bloggs" in page.inner_text("#readonly") and not posts
        page.click("#readonly >> text=OK")
        assert not page.is_visible("#readonly")
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_a_business_card_opens_its_dialog_and_comes_back_after_a_comment(tmp_path, monkeypatch, engine):
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import business, web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Amy", "last": "Appleseed", "email": "amy@example.org", "role": "President", "officer": True}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    s = business.load()
    x = business.add(s, "Fix the tower light", "n0admn", owner="n0admn")
    business.save(s)
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://testserver/business")
        d = f"#d{x['id']}"
        assert not page.is_visible(d)
        page.click(f"#i{x['id']}")  # the card
        assert page.is_visible(d) and page.is_hidden(f"{d} >> text=Mark done") and page.is_hidden(f"#e{x['id']}")  # in its ••• menu
        assert page.locator(d).bounding_box()["width"] >= 375 - 10  # a phone: all but a few pixels of the screen
        assert page.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"  # the page behind holds still
        assert page.locator(f"{d} form.needsome button").last.is_disabled()  # Add comment: nothing typed (really disabled)
        page.locator(f"{d} textarea[name=text]").last.fill("Hello")
        assert page.locator(f"{d} form.needsome button").last.is_enabled()
        page.locator(f"{d} textarea[name=text]").last.fill("")
        page.click(f"{d} >> summary[aria-label='More for this item']")
        assert page.is_visible(f"{d} >> text=Mark done") and page.is_visible(f"{d} >> text=Drop it")
        page.click(f"{d} >> text=Edit")
        assert page.is_visible(f"#e{x['id']}") and page.is_hidden(f"{d} >> text=Mark done")  # the menu shut behind its choice
        # after a comment the app sends you back to /business#i<id> (Playwright can't follow a faked redirect, so go there)
        r = c.post(f"/business/{x['id']}/comment", data={"text": "On it this weekend"}, follow_redirects=False)
        assert r.headers["location"] == f"/business#i{x['id']}"
        page.goto("about:blank")  # a real reload, as after the redirect (same address + #i… alone wouldn't reload)
        page.goto("http://testserver" + r.headers["location"])
        assert page.is_visible(d) and page.is_visible(f"{d} >> text=On it this weekend")  # back, still open
        page.keyboard.press("Escape")
        sync_api.expect(page).not_to_have_url(re.compile("#"))  # closing it takes #i… off the address (no string eval: the CSP forbids it)
        assert not page.is_visible(d)
        assert not errors
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_edit_and_add_open_the_event_form_in_the_calendars_window(tmp_path, monkeypatch, engine):
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import events, web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Amy", "last": "Appleseed", "email": "amy@example.org", "role": "President", "officer": True}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    assert c.post("/calendar/save", data={"cal": "events", "title": "Antenna party", "date": day}, follow_redirects=False).status_code == 303
    assert c.post("/calendar/save", data={"cal": "events", "title": "Net night", "date": day, "time": "20:00", "repeat": "weekly"},
                  follow_redirects=False).status_code == 303
    assert c.post("/calendar/save", data={"cal": "events", "title": "Hamfest", "date": day, "time": "09:00", "end_time": "10:00", "allday": "1"},
                  follow_redirects=False).status_code == 303
    assert len(next(e for e in events.load() if e["title"] == "Hamfest")["start"]) == 10  # All day: the hidden times dropped

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), follow_redirects=False,
                      content=route.request.post_data_buffer, headers=route.request.headers)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://testserver/calendar?view=agenda")
        m = page.locator("#calmodal")
        page.click("button.calopen >> text=Antenna party")
        assert m.get_by_role("button", name="Close").bounding_box()["y"] < 60  # the top bar: Close, and •••
        m.get_by_label("More for this event").click()
        assert m.locator("a.evnav").count() == 0 and m.locator("details.evmenu button.danger").is_visible()  # one date: no other occurrences; Delete in red
        m.get_by_role("link", name="Edit").click()
        sync_api.expect(m.locator("h2")).to_have_text("Change an event")  # in the window, not a new page
        assert page.url.endswith("/calendar?view=agenda") and m.locator("h1, nav.crumb").count() == 0
        save = m.get_by_role("button", name="Save").bounding_box()
        assert save["y"] < 60 and save["x"] > 250  # Save at the top right, as calendar apps have it
        assert m.locator(".evcancel").inner_text() == "Cancel" and m.get_by_role("button", name="Delete").is_hidden()  # Delete is in •••
        assert not m.locator("details.moreopts").evaluate("d => d.open") and m.locator("input[name=repeat_until]").is_hidden()  # shut; Until only when repeating
        assert m.locator("select[name=unit]").is_hidden()  # Repeat off: nothing more
        m.locator("input[name=repeat_on]").check()  # Fastmail's row: every [week] [on ...], Repeats forever
        wd = dt.date.fromisoformat(day)
        opts = m.locator("select[name=repeat] option").all_inner_texts()
        assert opts[0] == f"on {wd:%A}" and opts[-1] == "on (select days)" and ("on weekdays" in opts) == (wd.weekday() < 5)  # what fits the day
        assert m.locator("input[name=repeat_until]").is_hidden() and m.locator(".evcancel").inner_text() == "Discard"  # a change made
        m.locator("select[name=repeat]").select_option("weekly_days")  # the day boxes, its own day ticked
        assert m.locator("#days").is_visible() and m.locator(f"input[name=day{wd.weekday()}]").is_checked()
        m.locator("select[name=ends]").select_option("count")
        assert m.locator("input[name=count]").is_visible() and m.locator("input[name=repeat_until]").is_hidden()
        m.locator("select[name=unit]").select_option("month")  # the form's own script runs in the window: the month's choices
        assert len(m.locator("select[name=repeat] option").all()) == 4 and m.locator("#days").is_hidden()
        m.locator("select[name=repeat]").select_option("monthly_weeks")
        assert m.locator("#weeks").is_visible()
        m.locator("select[name=every]").select_option("n")
        assert m.locator("input[name=interval]").is_visible()
        m.locator("select[name=ends]").select_option("until")
        assert m.locator("input[name=repeat_until]").is_visible()
        m.locator("input[name=repeat_on]").uncheck()
        assert m.locator("input[name=allday]").is_checked()  # an all-day event: All day ticked, times hidden
        m.locator("input[name=allday]").uncheck()
        m.locator("input[name=time]").fill("19:00")
        m.locator("input[name=end_time]").fill("18:00")
        m.get_by_role("button", name="Save").click()  # refused: the reason shows in the window, what was typed kept
        sync_api.expect(m.locator(".msg.err")).to_have_text("The end is before the start.")
        assert m.locator("input[name=end_time]").input_value() == "18:00" and page.url.endswith("/calendar?view=agenda")
        m.locator(".evcancel").click()  # Cancel: back to the event's details
        sync_api.expect(m.locator("h2")).to_have_text("Antenna party")
        page.keyboard.press("Escape")
        page.get_by_role("link", name="+ Add an event").click()
        sync_api.expect(m.locator("h2")).to_have_text("Add an event")
        m.locator(".evcancel").click()  # a new event's Cancel just closes the window
        sync_api.expect(m).to_be_hidden()
        page.click("button.calopen >> text=Net night")  # a repeating event: Edit and Delete ask which dates first
        when = m.locator("p.calwhen").inner_text()
        m.get_by_label("More for this event").click()
        assert m.get_by_role("link", name="Go to previous occurrence").count() == 0  # the first date
        m.get_by_role("link", name="Go to next occurrence").click()  # a week on: on this page, so in the window at once
        sync_api.expect(m.locator("h2")).to_have_text("Net night")
        assert m.locator("p.calwhen").inner_text() != when and page.url.endswith("/calendar?view=agenda")
        m.get_by_label("More for this event").click()
        m.get_by_role("button", name="Delete").click()
        pick = page.locator("dialog.scopepick[open]")
        sync_api.expect(pick.locator("h2")).to_have_text("Delete a repeating event")  # instead of the Are you sure? box
        pick.get_by_role("button", name="Cancel").click()
        sync_api.expect(pick).to_have_count(0)
        m.get_by_label("More for this event").click()
        m.get_by_role("link", name="Edit").click()
        sync_api.expect(pick.locator("h2")).to_have_text("Change a repeating event")
        assert pick.get_by_role("button", name="This and following dates").is_visible()
        pick.get_by_role("button", name="This date only").click()
        sync_api.expect(m.locator("h2").first).to_have_text("Change an event")
        assert m.locator("input[name=scope]").input_value() == "this" and m.locator("input[name=repeat_on]").count() == 0  # one date: no Repeat row
        assert m.locator("input[name=scope][type=radio]").count() == 0  # the no-JavaScript radios aren't shown
        m.locator("input[name=allday]").check()
        assert m.locator("input[name=time]").is_hidden()  # All day hides the times
        m.locator("input[name=allday]").uncheck()
        m.locator(".evcancel").click()  # Discard: back to the event
        sync_api.expect(m.locator("h2")).to_have_text("Net night")
        scroll = lambda: page.evaluate("getComputedStyle(document.documentElement).overflow")
        assert scroll() == "hidden"  # the page behind the window doesn't scroll
        m.get_by_role("button", name="Close").click()
        sync_api.expect(m).to_be_hidden()
        assert scroll() != "hidden"
        eid = next(e["id"] for e in events.load() if e["title"] == "Antenna party")  # back from adding, attaching or detaching an item: the window again
        page.goto(f"http://testserver/calendar?start={day}#e-{eid}@{day}")
        sync_api.expect(m.locator("h2")).to_have_text("Antenna party")
        asked = []
        page.on("dialog", lambda d: (asked.append(d.message), d.dismiss()))
        m.get_by_text("Add a new item").click()
        item = m.locator("details.evadd[open] textarea[name=text]")
        item.fill("Bring a tarp")
        page.keyboard.press("Escape")  # typed and not added: asked first, and No keeps the window and the text
        assert asked == ["Discard changes?"] and m.is_visible() and item.input_value() == "Bring a tarp"
        m.get_by_role("button", name="Close").click()  # ✕ asks too
        assert len(asked) == 2 and m.is_visible()
        item.fill("")  # nothing left typed (the due choice and the lists as they came): closes without asking
        page.keyboard.press("Escape")
        sync_api.expect(page).not_to_have_url(re.compile("#"))  # closed: a reload won't reopen it
        assert len(asked) == 2
        assert not errors
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_a_name_after_a_minutes_line_never_splits(engine):
    """The member's name pill after a line ("Rich S") stays whole at any width; a long web address still wraps.
    Firefox broke it inside the word ("Ric" / "h S") while links in the minutes had word-break: break-all."""
    sync_api = pytest.importorskip("playwright.sync_api")
    css = (Path(__file__).parents[1] / "src/club_minutes/static/minutes.css").read_text()
    line = ("Took his new antenna down since it got into the neighbor's TV, then put an 80m Hamstick on his jeep "
            '<a class="who" href="/members/n0rich">Rich S</a>')
    url = "https://example.org/a/very/long/address/without/any/spaces/at/all/to/break/at/minutes.pdf"
    html = f'<style>{css}</style><article class="minutes"><ul class="items lined"><li>{line}</li><li>See <a href="{url}">{url}</a></li></ul></article>'
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        split, wide = [], []
        for w in range(300, 901, 3):
            page.set_viewport_size({"width": w, "height": 600})
            page.set_content(html)
            if page.evaluate("document.querySelector('a.who').getClientRects().length") > 1:
                split.append(w)
            if page.evaluate("document.documentElement.scrollWidth") > w:
                wide.append(w)
        browser.close()
    assert not split, f"the name split at widths {split[:10]}"
    assert not wide, f"the long address made the page too wide at {wide[:10]}"


@pytest.mark.parametrize("engine", ENGINES)
def test_console_comments_open_in_a_window_that_stays_open(tmp_path, monkeypatch, engine):
    """console.js Old Business: an item's comments sit behind "Comments (N)" (shown under it they crowded
    the step); putting one in the minutes keeps its window open, and closing it returns to the button."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import business, console, web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Jane", "last": "Doe", "email": "jane@example.org", "role": "President", "officer": True}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    s = business.load()
    x = business.add(s, "Fix the tower light", "n0admn", opened="2026-11-05")
    business.comment(s, x["id"], "n0admn", "The bulb is ordered.\n\nIt comes Friday.")
    business.add(s, "Paint the shack", "n0admn", opened="2026-11-05")
    business.save(s)
    m = console.start(web.archive, dt.date(2026, 11, 12), "n0admn", recorder="n0admn")
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), data=route.request.post_data_buffer,
                      headers={k: v for k, v in route.request.headers.items() if k.lower() in ("content-type", "accept")}, follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        alerts = []
        page.on("dialog", lambda d: (alerts.append(d.message), d.dismiss()))
        page.goto(f"http://testserver/console/{m.slug}")
        page.get_by_role("button", name=re.compile("Old Business")).click()
        sync_api.expect(page.get_by_text("The bulb is ordered.")).to_be_hidden()  # not under the item any more
        page.get_by_role("button", name="Comments (1)").click()
        win = page.get_by_role("dialog", name=re.compile("Fix the tower light"))
        sync_api.expect(win.get_by_text("It comes Friday.")).to_be_visible()  # the whole comment
        win.get_by_role("button", name="Add to the minutes").click()
        sync_api.expect(page.get_by_role("dialog").get_by_role("button", name=re.compile("In the minutes"))).to_be_visible()  # redrawn, still open
        assert page.evaluate("document.documentElement.scrollWidth") <= 375
        page.keyboard.press("Escape")
        sync_api.expect(page.get_by_role("dialog")).to_have_count(0)
        sync_api.expect(page.get_by_text("1 in the minutes")).to_be_visible()
        focused = page.evaluate("document.activeElement.textContent")
        # an item's only comment deleted from its window: the next one said doesn't open the window by itself
        page.evaluate("window.confirm = () => true")
        item = page.locator(".bizitem").nth(1)
        for text in ("Said by mistake", "Said again"):
            item.get_by_text("Record what's said").click()
            item.get_by_label("Who said it").fill("Jane Doe")
            item.get_by_label("What they said").fill(text)
            item.get_by_role("button", name="Add to the item and the minutes").click()
            sync_api.expect(item.get_by_role("button", name="Comments (1)")).to_be_visible()
            sync_api.expect(page.get_by_role("dialog")).to_have_count(0)
            if text == "Said by mistake":
                item.get_by_role("button", name="Comments (1)").click()
                page.get_by_role("dialog").get_by_title("Delete (recorded by mistake)").click()
                sync_api.expect(item.get_by_role("button", name="Comments (1)")).to_have_count(0)
        browser.close()
    assert "Comments (1)" in focused and not alerts, (focused, alerts)


def test_console_review_warns_of_missing_reports_and_come_back_to(tmp_path, monkeypatch):
    """console.js review (a warning, never a block): who has no report, and who's still on Come
    back to, each in the warning box; submitting stays possible."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import console, web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Jane", "last": "Doe", "email": "jane@example.org", "role": "President", "officer": True},
                                                {"id": "n0john", "first": "John", "last": "Doe", "status": "Active"},
                                                {"id": "n0mary", "first": "Mary", "last": "Major", "status": "Active"}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    m = console.start(web.archive, dt.date(2026, 11, 12), "n0admn", recorder="n0admn")  # the date the other console tests use: one open meeting at a time
    m.in_person = ["n0john", "n0mary"]
    m.save(web.archive.root)
    # John is on chow tonight and nobody has marked it
    monkeypatch.setattr(console, "chow_tonight", lambda archive, mt: {"date": mt.slug, "member": "n0john", "name": "John Doe", "status": "scheduled",
                                                                   "covered_by": None, "note": "", "next": None, "section": [], "missed_note": ""})
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), data=route.request.post_data_buffer,
                      headers={k: v for k, v in route.request.headers.items() if k.lower() in ("content-type", "accept")}, follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        page.goto(f"http://testserver/console/{m.slug}")
        page.get_by_role("button", name=re.compile("Community Reports")).first.click()
        page.locator("li", has_text="Mary Major").get_by_role("button", name="Call on").click()
        page.get_by_role("button", name="Come back later").click()
        page.get_by_role("button", name=re.compile("Review")).first.click()
        boxes = page.locator(".missingbox")  # one box per warning (first names, as the console says them)
        sync_api.expect(boxes).to_have_count(3)
        sync_api.expect(boxes.nth(0)).to_contain_text("No report recorded for: John.")
        sync_api.expect(boxes.nth(1)).to_contain_text("Still on Come back to: Mary.")
        sync_api.expect(boxes.nth(2)).to_contain_text("Chow: nothing recorded for John Doe.")
        sync_api.expect(page.get_by_role("button", name="Submit minutes").first).to_be_enabled()  # a warning, not a block
        assert page.evaluate("document.documentElement.scrollWidth") <= 375
        browser.close()
    console.discard(web.archive, m.slug)  # the archive is shared: the next test starts a meeting of its own


@pytest.mark.parametrize("engine", ENGINES)
def test_console_business_items_keep_done_drop_and_delete_in_a_menu(tmp_path, monkeypatch, engine):
    """console.js business: Done, Drop it and Delete sit in each item's ••• menu, and New Business
    shows its boxes from the start: Add item (off until there's text) adds one and leaves them empty for the next. An item
    folds to its first line, and stays folded across redraws and steps."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import business, console, web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Jane", "last": "Doe", "email": "jane@example.org", "role": "President", "officer": True},
                                                {"id": "n0john", "first": "John", "last": "Doe", "status": "Active"}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    s = business.load()
    business.add(s, "Fix the tower light", "n0admn", opened="2026-11-05")
    business.save(s)
    m = console.start(web.archive, dt.date(2026, 11, 12), "n0admn", recorder="n0admn")
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), data=route.request.post_data_buffer,
                      headers={k: v for k, v in route.request.headers.items() if k.lower() in ("content-type", "accept")}, follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        page.on("dialog", lambda d: d.accept())
        page.goto(f"http://testserver/console/{m.slug}")
        page.get_by_role("button", name=re.compile("Bills and Communications")).click()  # a plain list tab: in a card
        more = page.locator(".card").get_by_role("button", name="+ Add item")
        sync_api.expect(more).to_be_disabled()  # its one box is empty: nothing to add a second for
        card = page.locator(".card .addcard")  # the newest line and + Add item share New Business's dashed card
        sync_api.expect(card.locator("textarea")).to_have_count(1)
        sync_api.expect(card.get_by_role("button", name="+ Add item")).to_have_count(1)
        assert page.evaluate("getComputedStyle(document.querySelector('.card .addcard')).borderTopStyle") == "dashed"
        page.locator(".card textarea").first.fill("A letter from the city")
        page.locator(".card textarea").first.focus()  # its formatting bar shows: the line's ✖ is top right, above it
        line = page.locator(".card .itemline").first
        line, x, bar = line.bounding_box(), line.locator("> .calclose").bounding_box(), line.locator(".fmtbar").bounding_box()
        assert abs(x["y"] - line["y"]) < 1 and abs((x["x"] + x["width"]) - (line["x"] + line["width"])) < 1, (line, x)
        assert x["y"] + x["height"] <= bar["y"] + 1, (bar, x)
        sync_api.expect(more).to_be_enabled()
        more.click()
        sync_api.expect(page.locator(".card textarea")).to_have_count(2)
        sync_api.expect(card.locator("textarea")).to_have_count(1)  # the filled line moved up out of the card
        sync_api.expect(card.locator("textarea")).to_have_value("")
        sync_api.expect(more).to_be_disabled()
        page.locator(".card").get_by_title("Remove").first.click()  # gone again: the next browser's run starts empty
        sync_api.expect(page.locator(".card textarea")).to_have_count(1)
        page.get_by_role("button", name=re.compile("Old Business")).click()
        item = page.locator(".bizitem").first
        sync_api.expect(item.get_by_role("button", name=re.compile("Mark done"))).to_be_hidden()  # in the menu
        item.locator("textarea").first.focus()  # its toolbar shows: the ••• is above it, the text box keeps the full width
        sync_api.expect(page.locator(".fmtbar")).to_be_visible()
        # all three in one frame: measured one by one, a scroll still settling after the focus moved them in between (Firefox)
        dots, bar, box = page.evaluate("""() => ['.bizitem .itemtop summary', '.fmtbar', '.bizitem textarea'].map((s) => {
            const r = document.querySelector(s).getBoundingClientRect(); return {y: r.y, height: r.height, width: r.width}; })""")
        assert dots["y"] + dots["height"] <= bar["y"] + 1 and bar["y"] + bar["height"] <= box["y"] + 1
        assert box["width"] >= item.bounding_box()["width"] - 40
        item.get_by_label("More for this item").click()
        item.get_by_role("button", name=re.compile("Mark done")).click()
        sync_api.expect(page.locator(".bizitem .badge", has_text="Done")).to_be_visible()  # redrawn: done
        page.locator(".bizitem").first.get_by_label("More for this item").click()
        page.get_by_role("button", name="Not done after all").click()
        sync_api.expect(page.locator(".bizitem .badge")).to_have_count(0)
        page.get_by_label("Collapse this item").click()  # folded: its first line only
        sync_api.expect(page.locator(".bizitem textarea").first).to_be_hidden()
        sync_api.expect(page.get_by_label("Expand: Fix the tower light")).to_be_visible()
        page.get_by_role("button", name=re.compile("New Business")).click()
        sync_api.expect(page.get_by_label("New item")).to_be_visible()  # the boxes are there from the start
        add = page.locator("form.addcard")
        sync_api.expect(add.get_by_label("Owner", exact=True)).to_be_hidden()  # Owner, Due date and Event behind their buttons
        sync_api.expect(add.locator("input.eventbox")).to_be_hidden()
        add.get_by_role("button", name="+ Event").click()
        sync_api.expect(add.locator("input.eventbox")).to_be_focused()
        page.keyboard.press("Escape")  # its list shut
        add.get_by_role("button", name="+ Owner").click()
        sync_api.expect(add.get_by_label("Owner", exact=True)).to_be_focused()
        page.keyboard.press("Escape")  # its list shut
        add.get_by_role("button", name="+ Due date").click()
        add.get_by_label("Due date", exact=True).fill("2026-12-24")
        page.keyboard.press("Escape")  # the date picker it opened, shut (Chromium's would take the next keys)
        sync_api.expect(page.get_by_role("button", name="Add item", exact=True)).to_be_disabled()  # nothing typed yet
        motion = page.get_by_role("button", name="Add motion")  # off until who moved it, what, and the result are in
        sync_api.expect(motion).to_be_disabled()
        page.get_by_label("Moved by").fill("Jane Doe"); page.get_by_label("Moved to").fill("buy a mast")
        sync_api.expect(motion).to_be_disabled()
        page.get_by_label("Result").select_option("Passed")
        sync_api.expect(motion).to_be_enabled()
        page.get_by_label("Moved to").fill("")
        sync_api.expect(motion).to_be_disabled()
        page.get_by_label("New item").fill("Order a new mast")
        page.get_by_role("button", name="Add item", exact=True).click()
        new = page.locator(".bizitem:not(.motion)").first
        sync_api.expect(new.locator("textarea").first).to_have_value("Order a new mast")
        sync_api.expect(page.get_by_label("New item")).to_have_value("")  # empty, ready for the next
        sync_api.expect(new.get_by_label("Due date", exact=True)).to_have_value("2026-12-24")  # its due date went with it
        sync_api.expect(new.get_by_role("button", name="+ Owner")).to_be_visible()  # no owner: the button, as on the form
        sync_api.expect(add.get_by_role("button", name="+ Owner")).to_be_visible()  # the form's back to its buttons
        sync_api.expect(add.get_by_role("button", name="+ Event")).to_be_visible()
        sync_api.expect(new.get_by_role("button", name="+ Event")).to_be_visible()  # no event: the button
        sync_api.expect(page.get_by_role("button", name="Add item", exact=True)).to_be_disabled()
        page.get_by_label("New item").fill("Paint the shack")
        page.get_by_role("button", name="Add item", exact=True).click()
        sync_api.expect(page.locator(".bizitem:not(.motion)")).to_have_count(2)
        bg = [page.locator(".bizitem:not(.motion)").nth(i).evaluate("e => getComputedStyle(e).backgroundColor") for i in (0, 1)]
        assert bg[0] != bg[1]  # every other item a shade apart
        new.get_by_label("More for this item").click()
        new.get_by_role("button", name="Delete (added by mistake)").click()
        sync_api.expect(page.locator(".bizitem:not(.motion)")).to_have_count(1)
        new.get_by_label("More for this item").click()
        new.get_by_role("button", name="Delete (added by mistake)").click()  # the confirm is accepted
        sync_api.expect(page.locator(".bizitem:not(.motion)")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth") <= 375
        page.get_by_role("button", name=re.compile("Old Business")).click()  # back: still folded
        page.get_by_label("Expand: Fix the tower light").click()
        sync_api.expect(page.locator(".bizitem textarea").first).to_be_visible()
        club._configure({**club.yaml, "meeting": {"quorum": {"percent": 100}}})  # the recorder alone, of two: no quorum
        page.reload()
        page.get_by_role("button", name=re.compile("New Business")).click()
        sync_api.expect(page.get_by_label("Moved by")).to_be_hidden()  # Motions starts folded, marked
        h3, warn = (page.locator(s).bounding_box() for s in ("summary h3:has([role=img])", "summary h3 [role=img]"))
        assert abs((h3["y"] + h3["height"] / 2) - (warn["y"] + warn["height"] / 2)) <= 1.5  # the ⚠️ on the heading's line
        page.locator("summary", has=page.get_by_role("img", name="No quorum yet")).click()  # ⚠️, its name for screen readers and on hover
        sync_api.expect(page.get_by_label("Moved by")).to_be_visible()
        page.get_by_label("New item").fill("Order a new mast")
        page.get_by_role("button", name="Add item", exact=True).click()
        sync_api.expect(page.locator(".bizitem:not(.motion)")).to_have_count(1)  # saved and redrawn: Motions stays open
        sync_api.expect(page.get_by_label("Moved by")).to_be_visible()
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_hovering_a_member_link_leaves_the_initials_alone(engine):
    """A link with a member's initials circle (the Roster, Business, Home...) underlines its text on hover, never the
    letters in the circle: the circle looks the same hovered or not."""
    sync_api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).parents[1] / "src/club_minutes"
    css = (root / "static/style.css").read_text()
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(root / "templates"), autoescape=True)
    env.globals.update(avatar_url=lambda mid: None, avatar_hue=lambda mid: 200, initials=lambda mid: "JD")
    circle = env.from_string('{% from "_avatar.html" import avatar %}{{ avatar("n0jane", "sm") }}').render()
    # a plain link (a table row would shade itself on hover, behind the circle's corners)
    html = f'<style>{css}</style><p><a href="#" class="withavatar">{circle}Jane Doe</a></p>'
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(device_scale_factor=2)
        page.set_content(html)
        before = page.locator(".avatar").screenshot()
        page.hover("a")
        page.wait_for_timeout(100)
        hovered = page.locator(".avatar").screenshot()
        underlined = page.evaluate("getComputedStyle(document.querySelector('a')).textDecorationColor")
        browser.close()
    assert underlined and before == hovered, "the link's hover underline shows inside the initials circle"


@pytest.mark.parametrize("engine", ENGINES)
def test_optional_date_and_time_boxes_can_be_cleared(engine):
    """fields.js: an optional date or time box gets a Clear button (an iPhone fills a box in when tapped and its picker
    can't empty it), shown only while there's a value; a required one gets none; boxes added later get one too."""
    sync_api = pytest.importorskip("playwright.sync_api")
    js = (Path(__file__).parents[1] / "src/club_minutes/static/fields.js").read_text()
    css = (Path(__file__).parents[1] / "src/club_minutes/static/style.css").read_text()
    html = (f'<style>{css}</style><form><label>Starts <input type="date" name="start" required value="2026-11-13"></label>'
            '<label>Due <input type="date" name="due" value="2026-11-20"></label>'
            '<input type="time" name="t" aria-label="Start time"></form><div id="later"></div>')
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        page.set_content(html)
        page.add_script_tag(content=js)
        page.evaluate("window.changed = []; document.addEventListener('change', (e) => changed.push(e.target.name))")
        assert page.locator("input[name=start] + .clearbox").count() == 0  # required: nothing to clear
        assert page.get_by_role("button", name="Clear Due").is_visible()
        size = page.get_by_role("button", name="Clear Due").bounding_box()
        assert size["width"] >= 36 and size["height"] >= 30, size  # a thumb can hit it (the circle drawn inside is small)
        assert not page.locator("input[name=t] + .clearbox").is_visible()  # empty: hidden until there's a time
        page.get_by_role("button", name="Clear Due").click()  # the ✕ inside the box
        assert page.input_value("input[name=due]") == "" and page.evaluate("changed") == ["due"]
        assert not page.locator("input[name=due] + .clearbox").is_visible()
        page.fill("input[name=t]", "19:30")
        assert page.get_by_role("button", name="Clear Start time").is_visible()
        page.evaluate("document.getElementById('later').innerHTML = '<input type=date name=added value=2026-12-01>'")
        page.wait_for_timeout(50)
        assert page.locator("input[name=added] + .clearbox").is_visible()  # built after the page loaded (the console)
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_sorting_a_column_with_numbers_words_and_blanks(engine):
    """sort.js: a column mixing numbers with words and blanks (passkeys "2" and "none", devices "1" and "") used to
    come out scrambled. Numbers sort as numbers, text by name, blanks last both ways; the header says its direction."""
    sync_api = pytest.importorskip("playwright.sync_api")
    js = (Path(__file__).parents[1] / "src/club_minutes/static/sort.js").read_text()
    rows = [("Doe", "10"), ("able", ""), ("Zed", "2"), ("Moe", "none"), ("Bo", ""), ("Al", "1,000"), ("cy", "x")]
    body = "".join(f'<tr><td>{n}</td><td{" data-sort=\"\"" if v == "none" else ""}>{v}</td></tr>' for n, v in rows)
    html = f'<table class="list"><thead><tr><th>Name</th><th>Count</th><th></th></tr></thead><tbody>{body}</tbody></table>'
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        page.set_content(html)
        page.add_script_tag(content=js)
        col = lambda i: page.eval_on_selector_all("tbody tr", f"rs => rs.map(r => r.cells[{i}].textContent)")
        count = page.locator("th", has_text="Count")
        count.click()
        assert col(1)[:4] == ["2", "10", "1,000", "x"] and sorted(col(1)[4:]) == ["", "", "none"]
        assert count.get_attribute("aria-sort") == "ascending"
        count.press("Enter")  # the keyboard works too
        assert col(1)[:4] == ["x", "1,000", "10", "2"] and sorted(col(1)[4:]) == ["", "", "none"]  # blanks still last
        assert count.get_attribute("aria-sort") == "descending"
        page.locator("th", has_text="Name").click()
        assert col(0) == ["able", "Al", "Bo", "cy", "Doe", "Moe", "Zed"]  # case doesn't matter
        assert count.get_attribute("aria-sort") is None
        assert page.locator("th").nth(2).get_attribute("tabindex") is None  # an empty header isn't a sort button
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_the_formatting_toolbar_on_a_phone(engine):
    """format.js: a web address typed without https:// works (it failed silently); a list starts on its own line with
    no placeholder word; Enter continues a list and Enter on an empty item ends it; the buttons are finger-sized."""
    sync_api = pytest.importorskip("playwright.sync_api")
    js = (Path(__file__).parents[1] / "src/club_minutes/static/format.js").read_text()
    css = (Path(__file__).parents[1] / "src/club_minutes/static/style.css").read_text()
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_context(viewport={"width": 390, "height": 600}, has_touch=True, is_mobile=engine != "firefox").new_page()
        page.set_content(f'<style>{css}</style><textarea data-format aria-label="Report"></textarea>')
        page.add_script_tag(content=js)
        box = page.get_by_label("Report")
        box.click()
        btn = page.get_by_role("button", name="Bulleted list").bounding_box()
        assert btn["width"] >= 44 and btn["height"] >= 44, btn
        dlg, link = page.locator("dialog.fmtlink"), page.get_by_role("button", name="Link", exact=False)
        box.type("See")
        link.click()  # one form: the address, its words and a QR code
        dlg.get_by_label("Web address").fill("not an address")
        dlg.get_by_role("button", name="Add").click()  # refused, with a message: the form stays, nothing changes
        assert dlg.get_by_role("alert").inner_text().startswith('"not an address" doesn') and box.input_value() == "See"
        dlg.get_by_label("Web address").fill("example.org")
        dlg.get_by_role("button", name="Add").click()
        box.type(" ok")  # straight away: the box has its caret back
        assert not dlg.is_visible() and box.input_value() == "See https://example.org ok"
        box.press("Backspace"); box.press("Backspace"); box.press("Backspace")
        page.get_by_role("button", name="Numbered list").click()
        box.type("mast")
        box.press("Enter")
        box.type("coax")
        box.press("Enter")
        box.press("Enter")  # an empty item: the list ends
        box.type("Done")
        assert box.input_value() == "See https://example.org\n1. mast\n2. coax\nDone"
        box.fill("")
        link.click()
        dlg.get_by_label("Web address").fill("example.org/fd")
        dlg.get_by_label("Words to show").fill(" Field [Day] ")
        dlg.get_by_label("Add a QR code").check()
        dlg.get_by_role("button", name="Add").click()  # its words without brackets; the QR mark after it
        assert box.input_value() == "[Field Day](https://example.org/fd) [QR]"
        box.press("End"); box.type(" ok")
        box.evaluate("t => t.setSelectionRange(3, 3)")  # the caret on the link: the form opens with it, to change
        link.click()
        assert dlg.get_by_label("Web address").input_value() == "https://example.org/fd" and dlg.get_by_label("Add a QR code").is_checked()
        assert dlg.get_by_role("button", name="Save").is_visible()
        dlg.get_by_label("Add a QR code").uncheck()
        dlg.get_by_role("button", name="Save").click()
        assert box.input_value() == "[Field Day](https://example.org/fd) ok"
        link.click(); dlg.get_by_role("button", name="Cancel").click()  # Cancel changes nothing
        assert box.input_value() == "[Field Day](https://example.org/fd) ok"
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_quote_and_code_buttons(engine):
    """format.js: Quote marks the caret's lines (and takes it off again); Enter continues a quote, Enter on an empty quote
    line ends it; Code wraps a word in backticks, and on an empty line starts a block with the caret inside it; a box with
    data-count shows its length."""
    sync_api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).parents[1] / "src/club_minutes/static"
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_context(viewport={"width": 390, "height": 600}).new_page()
        page.set_content(f'<style>{(root / "style.css").read_text()}</style><textarea data-format aria-label="Report" maxlength="5000" data-count></textarea>')
        page.add_script_tag(content=(root / "format.js").read_text())
        assert page.locator(".fmtcount").inner_text() == "0 / 5,000 characters"
        box, quote = page.get_by_label("Report"), page.get_by_role("button", name="Quote")
        box.click()
        page.get_by_role("button", name="Bold").click()  # nothing selected: the caret between the marks, no placeholder word
        box.type("2 m")
        assert box.input_value() == "**2 m**"
        box.fill("")
        box.click()
        quote.click()  # an empty box: "> ", ready to type
        box.type("Dear park,")
        box.press("Enter")
        box.type("Thanks")
        box.press("Enter")
        box.press("Enter")  # an empty quote line: the quote ends
        box.type("Run ls")
        assert box.input_value() == "> Dear park,\n> Thanks\nRun ls"
        box.press("Shift+ArrowLeft")
        box.press("Shift+ArrowLeft")
        page.get_by_role("button", name="Code (on lines of its own: a code block)").click()
        box.press("End")
        box.press("Enter")
        page.get_by_role("button", name="Code (on lines of its own: a code block)").click()
        box.type("uv sync")
        assert box.input_value() == "> Dear park,\n> Thanks\nRun `ls`\n```\nuv sync\n```"
        box.press("Control+Home")
        quote.click()  # all its lines quoted: Quote takes it off
        assert box.input_value().startswith("Dear park,\n> Thanks")
        assert page.locator(".fmtcount").inner_text() == f"{len(box.input_value())} / 5,000 characters"  # it follows the toolbar too
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_a_toolbar_button_works_once_in_a_labelled_box(engine):
    """format.js: the Business page's boxes sit in a <label>; with the toolbar inside it too, one tap on B ran twice
    ("****tower****", found on stage 2026-11-20). The toolbar goes before the label, and before a console row (not beside its box)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).parents[1] / "src/club_minutes/static"
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_context(viewport={"width": 390, "height": 600}).new_page()
        page.set_content(f'<style>{(root / "style.css").read_text()}</style><form><label>Item<textarea data-format name="text"></textarea></label></form>'
                         '<div class="row"><textarea data-format aria-label="Bills"></textarea><button>Remove</button></div>')
        page.add_script_tag(content=(root / "format.js").read_text())
        box = page.get_by_label("Item")
        box.click()
        page.get_by_role("button", name="Bold").click()
        box.type("tower")
        assert box.input_value() == "**tower**"
        page.get_by_label("Bills").click()  # in a row with its buttons (the console): the toolbar goes above the row, full width
        assert page.evaluate("document.querySelector('.fmtbar').nextElementSibling.className") == "row"
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_a_quote_goes_on_over_several_lines(engine):
    """format.js: Quote, then Enter or Shift+Enter, carries the quote to the next line; Enter on an empty quote line ends it.
    A phone keyboard's Enter (no named key, so no usable keydown) is a bare beforeinput, which must do the same."""
    sync_api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).parents[1] / "src/club_minutes/static"
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        page.set_content('<textarea data-format aria-label="Box" rows="1"></textarea>')
        page.add_script_tag(content=(root / "format.js").read_text())
        box = page.get_by_label("Box")
        box.click()
        page.get_by_role("button", name="Quote").click()
        box.type("one")
        page.keyboard.press("Enter")
        box.type("two")
        page.keyboard.press("Shift+Enter")
        box.type("three")
        box.evaluate("t => t.dispatchEvent(new InputEvent('beforeinput', { inputType: 'insertLineBreak', cancelable: true, bubbles: true }))")
        assert box.input_value() == "> one\n> two\n> three\n> "
        page.keyboard.press("Enter")
        assert box.input_value() == "> one\n> two\n> three\n"
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_preview_shows_the_text_as_the_server_renders_it_and_goes_back(engine):
    """format.js: Preview (an eye) swaps the box for the server's rendering (stubbed here with the same renderer), focus on it;
    Back to editing (the same button, a pencil) brings the box back with its text, focus in it."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from club_minutes import richtext
    root = Path(__file__).parents[1] / "src/club_minutes/static"
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        from urllib.parse import parse_qs
        page.route("http://testserver/**", lambda route: route.fulfill(
            body=str(richtext.render(parse_qs(route.request.post_data)["text"][0])) if route.request.method == "POST"
            else '<form><label>Item<textarea data-format></textarea></label></form>', content_type="text/html"))
        page.goto("http://testserver/")
        page.add_script_tag(content=(root / "format.js").read_text())
        box = page.get_by_label("Item")
        box.fill("> quoted")
        page.get_by_role("button", name="Preview").click()
        region = page.get_by_role("region", name="Preview")
        region.locator("blockquote.rquote").wait_for()
        assert not box.is_visible() and page.get_by_role("button", name="Bold").is_disabled()
        assert page.evaluate("document.activeElement.className") == "fmtpreview"
        icon = lambda: page.evaluate("document.querySelector('.fmt-prev svg path').getAttribute('d')")
        assert page.locator(".fmt-prev").inner_text() == ""  # an icon, not words (the eye, then the pencil)
        pencil = icon()
        page.get_by_role("button", name="Back to editing").click()
        assert box.is_visible() and box.input_value() == "> quoted" and region.count() == 0
        assert icon() != pencil and page.get_by_role("button", name="Preview").is_visible()
        assert page.evaluate("document.activeElement.tagName") == "TEXTAREA"
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_the_toolbar_scrolls_instead_of_widening_the_console(engine):
    """The console's columns (.cols2) grew to the one-row toolbar's width on a phone, so the whole page scrolled
    sideways (found on stage 2026-11-21): the toolbar scrolls on its own row instead."""
    sync_api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).parents[1] / "src/club_minutes/static"
    css = (root / "style.css").read_text() + (root / "console.css").read_text()
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_context(viewport={"width": 360, "height": 700}, has_touch=True, is_mobile=engine == "chromium").new_page()
        page.set_content(f'<meta name="viewport" content="width=device-width"><style>{css}</style><div class="cols2"><div class="queue">People</div>'
                         '<div class="card"><textarea data-format aria-label="Report"></textarea></div></div>')
        page.add_script_tag(content=(root / "format.js").read_text())
        page.get_by_label("Report").click()
        assert page.locator(".fmtbar").is_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= 360
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_typing_an_at_sign_picks_a_member(engine):
    """format.js: "@ja" lists matching Active members; Enter writes the mention and a space; Escape closes the list."""
    sync_api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).parents[1] / "src/club_minutes/static"
    js, css = (root / "format.js").read_text(), (root / "style.css").read_text()
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_context(viewport={"width": 390, "height": 600}).new_page()
        page.set_content(f'<style>{css}</style><textarea data-format aria-label="Report"></textarea><script type="application/json" id="mentions">'
                         '[{"id":"n0call","name":"Jane Doe","short":"Jane D","callsign":"N0CALL"},{"id":"w0demo","name":"John Roe","short":"John R","callsign":"W0DEMO"}]</script>')
        page.add_script_tag(content=js)
        box = page.get_by_label("Report")
        box.click()
        box.type("Thanks @ja")
        assert page.get_by_role("option").count() == 1
        assert page.get_by_role("option").inner_text() == "Jane Doe · N0CALL"  # the full name and callsign, no short name
        box.press("Enter")
        assert box.input_value() == "Thanks @[Jane D](n0call) "
        assert page.get_by_role("listbox").is_hidden()
        box.type("@")
        assert page.get_by_role("option").count() == 2
        page.get_by_role("option", name="John R").click()  # a tap
        assert box.input_value() == "Thanks @[Jane D](n0call) @[John R](w0demo) "
        box.type("@zz")
        assert page.get_by_role("listbox").is_hidden()  # no match: closed
        # in a modal dialog (a business item's comments): the list shows inside it and a tap reaches it (it opened
        # behind the dialog, under its backdrop, where nothing can be tapped: found on stage 2026-11-20)
        page.evaluate("""document.body.insertAdjacentHTML("beforeend", '<dialog class="modal"><textarea data-format aria-label="Comment"></textarea></dialog>');
                         document.querySelector("dialog").showModal()""")
        comment = page.get_by_label("Comment")
        comment.click()
        comment.type("Ask @jo")
        page.get_by_role("option", name="John R").click(timeout=3000)  # fails if covered or inert
        assert comment.input_value() == "Ask @[John R](w0demo) "
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_a_tap_on_a_home_items_box_opens_the_item(engine):
    """Home's business items: the box drawn beside each is part of its link (a tap on the box on an iPhone did
    nothing, and the stuck "hover" left the faint tick showing as if it were done)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    css = (Path(__file__).parents[1] / "src/club_minutes/static/style.css").read_text()
    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 390, "height": 400})
        page.set_content(f'<style>{css}</style><ul class="checklist open"><li><a href="#x" id="it">Order QSL cards</a></li></ul>')
        box = page.evaluate("(() => { const r = document.querySelector('li').getBoundingClientRect(); return [r.left + 8, r.top + 14]; })()")
        hit = page.evaluate(f"document.elementFromPoint({box[0]}, {box[1]}).closest('a')?.id")
        browser.close()
    assert hit == "it"


@pytest.mark.parametrize("engine", ENGINES)
def test_site_enter_saves_and_leaving_unsaved_asks(tmp_path, monkeypatch, engine):
    """Site → Club: Enter in the name saves; a change is marked and brings up Discard; Discard throws it away; leaving
    a Site tab with unsaved changes asks first."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import branding, limits, web
    from club_minutes import club as clubmod
    monkeypatch.setattr(clubmod, "DATA", tmp_path)
    monkeypatch.setattr(branding, "DATA", tmp_path)
    monkeypatch.setattr(limits, "DATA", tmp_path, raising=False)
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Amy", "last": "Appleseed", "email": "amy@example.org", "role": "President", "officer": True}])
    club.save_app_admins({"n0admn"})
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    tok = a.new_session("n0admn")
    a.set_admin(tok, 60)
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, tok)

    def serve(route):
        q = route.request
        r = c.request(q.method, q.url.replace("http://testserver", ""), content=q.post_data_buffer,
                      headers={"content-type": q.headers.get("content-type", "")}, follow_redirects=q.method == "POST")
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        page.route("http://testserver/**", serve)
        asked = []
        page.on("dialog", lambda d: (asked.append(d.type), d.accept() if d.type == "confirm" else d.dismiss()))
        page.goto("http://testserver/admin/site/club")
        page.fill("input[name=name]", "Club night")
        with page.expect_navigation():
            page.press("input[name=name]", "Enter")
        assert club.info["name"] == "Club night" and not asked
        assert page.is_hidden("[data-discard]")
        page.fill("input[name=name]", "Not saved")
        assert "changed" in page.get_attribute("input[name=name]", "class") and page.is_visible("[data-discard]")
        page.fill("input[name=name]", "Club night")  # back as it was: nothing to save
        assert "changed" not in page.get_attribute("input[name=name]", "class") and page.is_hidden("[data-discard]")
        page.fill("input[name=name]", "Thrown away")
        with page.expect_navigation():
            page.click("text=Discard changes")
        assert page.input_value("input[name=name]") == "Club night" and not asked
        page.fill("input[name=name]", "Unsaved")
        try:
            page.goto("http://testserver/", timeout=3000)
        except Exception:  # noqa: BLE001, S110  # the dismissed "Leave site?" stops the navigation
            pass
        assert asked == ["beforeunload"]
        # Membership's second picture: chosen, it shows; saved with the tab
        page = browser.new_page()
        page.route("http://testserver/**", serve)
        asked.clear()
        page.on("dialog", lambda d: (asked.append(d.type), d.dismiss()))
        page.goto("http://testserver/admin/site/membership")
        pic = {"name": "x.png", "mimeType": "image/png", "buffer": (Path(branding.HERE) / "static" / "favicon.png").read_bytes()}
        page.locator("details:has(#m-order) > summary").click()
        page.set_input_files("#m-second", pic)
        page.wait_for_selector("#second img[src^='data:image/png']")
        if engine != "webkit":  # Playwright's WebKit leaves the file out of an intercepted upload
            with page.expect_navigation():
                page.click("form.sitemembership > p.row button:text-is('Save')")
            assert page.locator("[name=second_remove]").count() == 1 and branding.path("second").exists() and not asked
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_site_membership_adds_a_question_and_the_application_form_opens(tmp_path, monkeypatch, engine):
    """Site → Membership: + Add a question builds a row, Save keeps it; the guest's public form then shows it, with no script errors."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import applications, web
    from club_minutes import club as clubmod
    monkeypatch.setattr(clubmod, "DATA", tmp_path)
    monkeypatch.setattr(applications, "DATA", tmp_path)
    monkeypatch.setattr(applications.auth, "send_email", lambda *a, **k: 0)
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Amy", "last": "Appleseed", "email": "amy@example.org", "role": "President", "officer": True, "status": "Active"}])
    club.save_app_admins({"n0admn"})
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    tok = a.new_session("n0admn")
    a.set_admin(tok, 60)
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, tok)

    def serve(route):
        q = route.request
        r = c.request(q.method, q.url.replace("http://testserver", ""), content=q.post_data_buffer,
                      headers={"content-type": q.headers.get("content-type", "")}, follow_redirects=q.method == "POST")
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page()
        page.context.route("http://testserver/**", serve)  # the preview opens in a new tab
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if "Content Security Policy" in m.text else None)
        page.goto("http://testserver/admin/site/membership")
        # the page's sections fold (it was very long); only the first starts open
        folds = page.eval_on_selector_all("form.sitemembership > details.sitesec", "ds => ds.map(d => d.open)")
        assert len(folds) > 5 and folds[0] and not any(folds[1:]), folds
        # a wrong box in a folded section isn't `required` (the browser would block Save with nothing shown): the server says what's wrong
        page.eval_on_selector("#m-invite", "t => { t.value = ''; }")  # emptied while folded away
        page.click("main form.sitemembership button.btn >> text=Save")
        page.wait_for_selector("p.msg.err")
        assert "needs {link}" in page.inner_text("p.msg.err")
        page.goto("http://testserver/admin/site/membership")
        # PDF lines: + Add a line keeps the card in its column, its box as wide as the card (1280px: two columns)
        page.click("summary:has-text(\"The PDF's lines\")")
        card = page.locator("details.sitesec:has(#m-lines)")
        was = card.bounding_box()["width"]
        page.click("text=+ Add a line")
        box = page.locator(".lines[aria-labelledby=m-lines]").bounding_box()  # the line, its ▲ ▼ ✕ and + Add a line
        assert card.bounding_box()["width"] == was and box["width"] > was - 60, (was, card.bounding_box(), box)
        page.goto("http://testserver/admin/site/membership")
        page.click("summary:has-text(\"The club's statement\")")
        page.click("summary:has-text(\"The club's own questions\")")
        words = page.locator("#w-statement")
        page.click(".wordsbtn[popovertarget=w-statement]")  # Placeholders you can use: a dialog, closed by Esc
        assert words.is_visible() and words.locator("code", has_text="{short}").is_visible()
        page.keyboard.press("Escape")
        assert not words.is_visible()
        page.click("text=+ Add a question")
        page.fill("input[name=label0]", "Bands")
        opts, grid = page.locator("#qlist [data-for='one several']"), page.locator("#qlist [data-for=grid]")
        assert not opts.is_visible() and not grid.is_visible()  # short text: neither
        page.select_option("select[name=type0]", "several")
        assert opts.is_visible() and not grid.is_visible()
        page.select_option("select[name=type0]", "one")
        assert opts.is_visible() and not grid.is_visible()  # pick one: choices too
        page.select_option("select[name=type0]", "grid")
        assert not opts.is_visible() and grid.is_visible()
        page.click("[aria-labelledby=qr0] >> text=+ Add a row")  # the list editor: + Add, then Enter for the next box
        page.keyboard.type("20 m"); page.keyboard.press("Enter"); page.keyboard.type("2 m")
        page.click("[aria-labelledby=qc0] >> text=+ Add a column")
        if engine == "chromium":  # Firefox won't let a page fake a paste's data
            page.evaluate("""() => { const d = new DataTransfer(); d.setData("text/plain", "Fixed\\nMobile\\n");  // pasted lines: a box each
                                    document.activeElement.dispatchEvent(new ClipboardEvent("paste", {clipboardData: d, bubbles: true, cancelable: true})); }""")
            assert page.locator("input[name=qcols0]").count() == 2 and page.input_value("input[name=qcols0] >> nth=1") == "Mobile"
        else:
            page.keyboard.type("Fixed"); page.keyboard.press("Enter"); page.keyboard.type("Mobile")
        with page.expect_navigation():
            page.click("main form.sitemembership button.btn >> text=Save")
        assert [{k: v for k, v in q.items() if k != "id"} for q in club.membership["questions"]] == [
            {"label": "Bands", "type": "grid", "rows": ["20 m", "2 m"], "cols": ["Fixed", "Mobile"]}]
        with page.expect_popup() as pop:
            page.click("text=Preview the form")
        pop.value.wait_for_load_state()
        assert pop.value.is_visible("text=20 m") and pop.value.is_disabled("button:has-text('Send my application')")
        pop.value.close()
        page.click("text=+ Add a question")  # its section is still open after the Save
        page.fill("input[name=label1]", "Licensed?"); page.select_option("select[name=type1]", "yesno")
        page.click("[aria-label='Move the new question up']")  # ▲: before Bands
        with page.expect_navigation():
            page.click("main form.sitemembership button.btn >> text=Save")
        assert [q["label"] for q in club.membership["questions"]] == ["Licensed?", "Bands"]
        page.click("[aria-label='Remove Licensed?']")  # ✕: gone from the page, and on Save
        assert page.locator("#qlist .qrow").count() == 1
        with page.expect_navigation():
            page.click("main form.sitemembership button.btn >> text=Save")
        assert [q["label"] for q in club.membership["questions"]] == ["Bands"]
        kept = club.membership["questions"]
        club.save_site_settings({("membership", "questions"): [{"id": "heard0", "label": "Heard?", "type": "one", "options": ["Friend", "Other"]},
                                                            {"label": "How?", "type": "short", "required": True, "show_if": {"q": "heard0", "is": "Other"}}]})
        page.goto("http://testserver/admin/site/membership/preview")  # a dependent question: hidden until its answer is ticked
        assert not page.is_visible("input[name=q1]")
        page.check("input[name=q0][value=Other]")
        assert page.is_visible("input[name=q1]")
        page.check("input[name=q0][value=Friend]")
        assert not page.is_visible("input[name=q1]")
        page.goto("http://testserver/admin/site/membership")
        page.click("summary:has-text(\"The club's own questions\")")
        assert page.is_visible("text=only when “Heard?” is Other")
        club.save_site_settings({("membership", "questions"): kept})
        page.goto("http://testserver/admin/site/agenda")
        first = page.locator(".agrow").first.locator("[data-move='1']")
        name = page.locator(".agrow").first.locator("[name^=name]").input_value()
        first.click()  # ▼: the first section one place down
        with page.expect_navigation():
            page.click("main form.siteagenda button.btn >> text=Save")
        assert club.sections()[1] == name, (name, club.sections())  # it was first
        c.cookies.clear()  # the guest is nobody
        applications.send(club, "Pat Visitor", "pat@example.org", "http://testserver")
        with applications.edit() as items:
            items[0]["token_hash"] = applications._hash("t" * 20)
        page.goto("http://testserver/apply/" + "t" * 20)
        assert page.locator("input[name=q0]").count() == 4 and page.is_visible("input[name=signature]")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_submit_shows_only_once_the_minutes_are_on_screen(tmp_path, monkeypatch, engine):
    """console.js Review: no Submit while the preview loads, nor if it fails (never submitted sight unseen)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import console, web
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Jane", "last": "Doe", "email": "jane@example.org", "role": "President", "officer": True}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    m = console.start(web.archive, dt.date(2026, 11, 12), "n0admn", recorder="n0admn")
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))
    live = {"fail": False}

    def serve(route):
        if "/live" in route.request.url and live["fail"]:
            return route.fulfill(status=500, body="no")
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), data=route.request.post_data_buffer,
                      headers={k: v for k, v in route.request.headers.items() if k.lower() == "content-type"}, follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        page.on("dialog", lambda d: d.dismiss())
        page.goto(f"http://testserver/console/{m.slug}")
        live["fail"] = True
        page.get_by_role("button", name=re.compile("Review")).click()
        sync_api.expect(page.get_by_text("The preview didn't load")).to_be_visible()
        assert page.get_by_role("button", name="Submit minutes").count() == 0  # hidden ones aren't in the role tree
        live["fail"] = False
        page.get_by_role("button", name=re.compile("Back")).click()
        page.get_by_role("button", name=re.compile("Review")).click()
        sync_api.expect(page.get_by_role("button", name="Submit minutes")).to_have_count(2)
        browser.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_the_console_records_a_candidates_vote(tmp_path, monkeypatch, engine):
    """console.js Membership Applications: the candidate is listed, the paper ballot's count is recorded and its result shown."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import applications, console, web
    monkeypatch.setattr(applications, "DATA", tmp_path)
    club = Club(FIX / "test-club.yaml", roster=[{"id": "n0admn", "first": "Jane", "last": "Doe", "email": "jane@example.org", "role": "President", "officer": True, "status": "Active"}])
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    with applications.edit() as items:
        items.append({"id": "a1", "guest": "Pat Visitor", "state": "candidate", "form": {"name": "Pat Visitor"}, "sponsor": {"id": "n0admn", "at": 1}, "club": {}})
    m = console.start(web.archive, dt.date(2026, 11, 12), "n0admn", recorder="n0admn")
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), data=route.request.post_data_buffer,
                      headers={k: v for k, v in route.request.headers.items() if k.lower() == "content-type"}, follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        page.goto(f"http://testserver/console/{m.slug}")
        page.get_by_role("button", name=re.compile("Membership Applications")).click()
        sync_api.expect(page.get_by_role("heading", name="Pat Visitor")).to_be_visible()
        page.get_by_label("Yes").fill("1")  # No left empty: counts as 0, as a leader would expect
        page.get_by_role("button", name="Record the vote").click()
        sync_api.expect(page.get_by_text("1–0: passed")).to_be_visible()
        browser.close()
    assert [i.text for i in web.archive.by_slug[m.slug].items("Membership Applications")] == ["Pat Visitor's application was voted on: passed (1–0)."]


@pytest.mark.parametrize("engine", ENGINES)
def test_the_console_records_the_sponsor_of_a_waiting_application(tmp_path, monkeypatch, engine):
    """console.js Membership Applications: an application with no sponsor is listed, and picking one makes a candidate at once."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from fastapi.testclient import TestClient

    from club_minutes import applications, console, web
    monkeypatch.setattr(applications, "DATA", tmp_path)
    people = [{"id": "n0admn", "first": "Jane", "last": "Doe", "email": "jane@example.org", "role": "President", "officer": True, "status": "Active"},
              {"id": "n0bobb", "first": "Bob", "last": "Member", "email": "bob@example.org", "status": "Active"}]
    club = Club(FIX / "test-club.yaml", roster=people)
    a = Auth(club, tmp_path / "auth.sqlite")
    monkeypatch.setattr(web, "authn", a)
    monkeypatch.setattr(web.archive, "club", club)
    with applications.edit() as items:
        items.append({"id": "a1", "guest": "Pat Visitor", "state": "submitted", "form": {"name": "Pat Visitor"}, "sponsor": {"id": None, "typed": "Nobody"}, "club": {}, "doc": {"dates": "%B %-d, %Y"}})
    for old in [x for x in web.archive.meetings if x.status == "draft"]:  # another test's open meeting
        console.discard(web.archive, old.slug)
    m = console.start(web.archive, dt.date.today(), "n0admn", recorder="n0admn")
    c = TestClient(web.app)
    c.cookies.set(web.COOKIE, a.new_session("n0admn"))

    def serve(route):
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), data=route.request.post_data_buffer,
                      headers={k: v for k, v in route.request.headers.items() if k.lower() == "content-type"}, follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 375, "height": 800})
        page.route("http://testserver/**", serve)
        page.goto(f"http://testserver/console/{m.slug}")
        page.get_by_role("button", name=re.compile("Membership Applications")).click()
        sync_api.expect(page.get_by_text("No sponsor yet.")).to_be_visible()
        page.once("dialog", lambda d: d.accept())  # "Pick the sponsor first."
        page.get_by_role("button", name="Record the sponsor").click()
        page.locator("#sp0").select_option("n0bobb")
        page.once("dialog", lambda d: d.accept())  # "Tick how they confirmed"
        page.get_by_role("button", name="Record the sponsor").click()
        page.get_by_label("They confirmed it here, at the meeting").check()
        from zoneinfo import ZoneInfo
        club_today = dt.datetime.now(ZoneInfo(club.timezone)).date()  # not the runner's: in UTC it can be tomorrow, which the form refuses
        page.get_by_label("They signed the paper form on").fill(club_today.isoformat())
        page.get_by_role("button", name="Record the sponsor").click()
        sync_api.expect(page.get_by_text("Sponsored by Bob Member (signed")).to_be_visible()
        browser.close()
    assert applications.load()["items"][0]["state"] == "candidate"


@pytest.mark.parametrize("engine", ENGINES)
def test_the_application_pages_fit_a_phone_and_read_left_aligned(phone_env, engine):
    """The public form, its thank-you page, the sponsor's page and Guests (with application forms in its rows) at 390px."""
    sync_api = pytest.importorskip("playwright.sync_api")

    from club_minutes import applications
    club, as_, sent, _ = phone_env
    _, token = ta.send_link(as_, sent)
    form = ta.good(club, token) | {"sponsor": "Nobody Known"}
    done = as_(None).post(f"/apply/{token}", data=form)
    aid = applications.find(token)["id"]
    with applications.edit() as items:  # a second guest with a link out, so Guests shows both kinds of form
        items.append({"id": "a2", "guest": "New Face", "email": "new@example.org", "state": "sent", "sent": 1, "used": None,
                      "token_hash": applications._hash("tok2"), "expires": 4102444800, "club": {}})
    c = as_("n0aaaa")
    c.get("/guests")  # warm up

    def serve(route):
        if route.request.url.endswith("/thanks"):  # the thank-you page is the POST's own answer
            return route.fulfill(status=200, content_type="text/html", body=done.text)
        r = c.request(route.request.method, route.request.url.replace("http://testserver", ""), follow_redirects=False)
        route.fulfill(status=r.status_code, headers=dict(r.headers), body=r.content)

    with sync_api.sync_playwright() as p:
        try:
            browser = getattr(p, engine).launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {engine} for Playwright: {e}")
        page = browser.new_page(viewport={"width": 390, "height": 800})
        page.route("http://testserver/**", serve)
        wide = {}
        for path in ("/guests", f"/applications/{aid}/sponsor", "/apply/tok2"):
            page.goto("http://testserver" + path)
            wide[path] = page.evaluate("document.documentElement.scrollWidth")
        page.goto("http://testserver/guests")  # each guest's application forms are in a dialog, opened by its button
        assert not page.locator("#ap-1").is_visible()
        page.get_by_role("button", name="Application received, no sponsor yet: Pat Visitor's application").click()
        assert page.locator("#sp-1").is_visible() and page.evaluate("document.documentElement.scrollWidth") <= 390
        box = page.locator("#ga1").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390, box
        page.keyboard.press("Escape")
        assert not page.locator("#sp-1").is_visible()
        page.goto("http://testserver/thanks")
        wide["thanks"] = page.evaluate("document.documentElement.scrollWidth")
        assert "Thank you" in page.content()
        page.goto("http://testserver/apply/tok2")
        aligned = page.evaluate("[...document.querySelectorAll('.login.apply form label, .login.apply .muted p')].map(e => getComputedStyle(e).textAlign)")
        assert set(aligned) <= {"left", "start"} and aligned, aligned
        assert all(w <= 390 for w in wide.values()), wide
        browser.close()
