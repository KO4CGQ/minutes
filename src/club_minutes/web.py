"""Web UI: archive, minutes view and PDF, search, member history, stats, guests, leader console, login."""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import itertools
import json
import logging
import os
import re
import secrets
import string
import time
from importlib.metadata import metadata, requires, version
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.background import BackgroundTask
from starlette.concurrency import (
    run_in_threadpool,  # async routes hand slow work (the roster sheet, email, S3) to a thread
)
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (
    applications,
    avatars,
    backup,
    branding,
    business,
    calview,
    chow,
    console,
    corrections,
    events,
    limits,
    meetings,
    membership,
    offices,
    papers,
    pictures,
    plugins,
    prefs,
    profile,
    proxies,
    recovery,
    regions,
    richtext,
    signatures,
    snapshot,
    theme,
    treasurer,
    updates,
    upgrade,
    webhooks,
)
from . import auth as authmod
from . import callsign as callsign_mod
from . import pdf as pdfmod
from .auth import Auth, _safe_next
from .backup import KEY_FILE
from .club import (
    CALLSIGN,
    DATA,
    DATES,
    DEFAULT_ACCEPT,
    DEFAULT_CLASSES,
    DEFAULT_HINTS,
    DEFAULT_SPONSOR,
    DETAIL_LABELS,
    FEE_WORDS,
    FIELD_DEFAULTS,
    FIELD_MODES,
    HINT_FIELDS,
    INVITE_WORDS,
    KEEP_MEMBER,
    KEEP_UNITS,
    LISTED_BY,
    MEMBERSHIP_DEFAULTS,
    PDF_HEADINGS,
    PDF_ORDERS,
    PDF_SIZES,
    PERMISSIONS,
    PREVIEW,
    QUESTION_TYPES,
    ROLES,
    STAGE,
    STATEMENT_WORDS,
    VOTE_PASSES,
    WELCOME_WORDS,
    _agenda,
    _membership,
    _server_timezone,
    check_invite,
    check_words,
    clean_lines,
    clean_questions,
    num,
    office_list,
    one_line,
    question_details,
    show_date,
    valid_email,
)
from .roster import COLUMNS, SHAREABLE, SheetError

# Not birthday and share (the member's own choice), nor the role ticks (Admin → Site → Roles, roles.json)
KEEPER_FIELDS = tuple(f for f in COLUMNS if f not in ("birthday", "share", "minutes_editor", "calendar_editor"))
from .meeting import ITEM_MAX, SECTIONS
from .pdf import linkify
from .store import SEARCH_WORDS, Archive, _norm, spellings

HERE = Path(__file__).parent
app = FastAPI(title="Club minutes", docs_url=None, redoc_url=None, openapi_url=None)  # no API map for visitors
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
for _what in upgrade.run():  # before anything reads the data (club-minutes serve has done it already)
    logging.getLogger("club_minutes").warning("Data upgraded: %s", _what)
archive = Archive()
_ = (archive.club.meeting_weekday, archive.club.meeting_time, archive.club.timezone)  # a club.yaml mistake stops the start, saying which
authn = Auth(archive.club)

# Show the app's own log lines (emails sent or withheld, rate limits) alongside uvicorn's.
_log = logging.getLogger("club_minutes")
if not _log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
    _log.propagate = False

_SECRET_IN_PATH = re.compile(r"(/calendar/feed/|/apply/)[^/?.]+|((?:[?&]|%3[Ff]|%26)t(?:=|%3[Dd]))[\w-]+")  # also inside a ?next= the sign-in redirect adds


def _hide_tokens(record: logging.LogRecord) -> bool:
    """The access log keeps no secret tokens: a calendar feed's (long-lived), an application link's, and a sign-in or confirm link's `t=`."""
    a = record.args
    if isinstance(a, tuple) and len(a) == 5 and isinstance(a[2], str):  # uvicorn's (client, method, path, version, status)
        record.args = (*a[:2], _SECRET_IN_PATH.sub(lambda m: (m[1] or m[2]) + "…", a[2]), *a[3:])
    return True


logging.getLogger("uvicorn.access").addFilter(_hide_tokens)

COOKIE = "club_minutes_session"
KNOWN_COOKIE = "club_minutes_known"  # marks a browser a member has signed in with; never signs anyone in, outlives sign-out
CHALLENGE_COOKIE = "club_minutes_pk"
PUBLIC_PATHS = ("/login", "/apply/", "/auth/passkey/login/", "/static/", "/brand/", "/favicon.ico", "/email/confirm",
                "/calendar/public", "/calendar/feed/",  # public calendars (if any are made public); private feeds carry their own secret
                "/privacy",  # the club's privacy page: signed out, the public part only (not linked yet: being built)
                "/api/roster")  # its own token, and only from the server itself

def by_last_name(ids):
    c = archive.club
    return sorted(ids, key=lambda i: (c.members[i].last, c.members[i].first) if i in c.members else (i, ""))


templates.env.globals["minutes_view"] = snapshot.View  # _minutes.html
templates.env.filters["linkify"] = linkify
templates.env.filters["rich"] = richtext.rich_filter  # reports, items, comments (richtext.py)
templates.env.filters["plain"] = richtext.plain
templates.env.filters["firstline"] = richtext.title
templates.env.filters["date"] = show_date  # {{ d|date("weekday") }}: club.show_date
templates.env.filters["longdate"] = lambda d: show_date(d, "document")
templates.env.filters["listdate"] = show_date


def anydate(v):
    """An ISO date (or the date part of "2026-11-05T19:30") in the club's format; anything else, like a value typed
    into the roster, as it is."""
    if isinstance(v, dt.date):
        return show_date(v)
    try:
        return show_date(v[:10]) if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(T[\d:]+)?", v) else (v or "")
    except ValueError:
        return v


templates.env.filters["anydate"] = anydate
templates.env.filters["by_last_name"] = by_last_name
templates.env.filters["clock"] = lambda t: dt.datetime.fromtimestamp(t).strftime("%-I:%M %p")
def monthday(md: str | None) -> str:
    """'07-04' -> 'July 4', '07' (month only) -> 'July'. Anything else (e.g. a full date typed into the sheet) is shown as is."""
    try:
        if md and len(md) == 2:
            return dt.date(2000, int(md), 1).strftime("%B")
        return show_date(dt.date(2000, int(md[:2]), int(md[3:5])), "long") if md and len(md) == 5 else (md or "")
    except ValueError:
        return md


templates.env.filters["monthday"] = monthday
templates.env.filters["tsfull"] = lambda t: dt.datetime.fromtimestamp(t).strftime(DATES["list"] + ", %-I:%M %p") if t else ""  # 7:30 PM, as everywhere
def _initials(mid: str | None) -> str:
    m = archive.club.members.get(mid or "")
    return ((m.first[:1] + m.last[:1]) if m else (mid or "?")[:2]).upper()


templates.env.globals["is_meeting"] = lambda d: d in archive.by_slug  # a date with minutes: a link to them
templates.env.globals.update(avatar_url=avatars.url, avatar_hue=avatars.hue, initials=_initials)
def _md(text: str | None) -> Markup:
    """Markdown to HTML for release notes (from our own CHANGELOG via GitHub). Raw HTML is escaped first."""
    import markdown
    return Markup(markdown.markdown((text or "").replace("&", "&amp;").replace("<", "&lt;")))


templates.env.filters["md"] = _md
templates.env.filters["isodate"] = lambda d: dt.date.fromisoformat(d)
templates.env.filters["ts"] = lambda t: dt.datetime.fromtimestamp(t).strftime(DATES["list"]) if t else "never"
def _assets_stamp() -> str:
    """A fingerprint of the CSS and JS, added to their links (?v=...) so browsers fetch new copies after an update."""
    import hashlib
    h = hashlib.sha1()
    for f in sorted((HERE / "static").glob("*.[cj]s*")):
        h.update(f.read_bytes())
    return h.hexdigest()[:10]


templates.env.globals.update(club=archive.club, VERSION=version("club-minutes"), PREVIEW=PREVIEW, STAGE=STAGE,
                             ASSETS=_assets_stamp(),
                             module=lambda name: archive.club.has(name),  # an optional part turned on (club.yaml modules:)
                             cite=lambda rule: archive.club.cite(rule),
                             email_ready=authmod.email_ready,  # a new server, before its SMTP settings: links go to its log
                             cert=lambda: archive.club.certificate,
                             theme_v=lambda: _theme_stamp(),  # changes with the colours, so browsers fetch them again
                             theme_light=lambda: "; ".join(f"{k}: {v}" for k, v in theme.palette(**branding.colours())[0].items()),  # PDFs  # {name, short, note} if club.yaml has one, else None  # " (bylaws VII.B)", if club.yaml gives one
                             app_name=lambda: branding.name(archive.club),  # Site's name, else "<callsign> Minutes"
                             # the logo: for a page, its address (new after each upload); for a PDF, the file itself
                             brand=lambda kind="logo", pdf=False: branding.path(kind).as_uri() if pdf else
                             f"/brand/{branding.FILES[kind]}?v={branding.stamp()}",
                             logo_class=lambda: f"logo bg-{branding.backing()}",  # what's behind it (Site)
                             sig_fonts=signatures.FONTS, sig_css=lambda: Markup(signatures.page_css()),  # fixed text, nothing typed
                             picture_src=pictures.src, pictures_per_day=lambda: pictures.per_day(archive.club))


_THEME_CODE = (HERE / "theme.py").read_bytes()  # how the colours are made: a change there (an update) is a new file too


def _theme_stamp() -> str:
    """theme.css's ?v=: changes with the club's colours and with the app's way of making them, so after an update no
    browser keeps a day-old copy (one kept recolouring the console's in-person buttons blue)."""
    import hashlib
    return hashlib.sha1(json.dumps(branding.colours(), sort_keys=True).encode() + _THEME_CODE).hexdigest()[:10]


# ---------------- login gate ----------------

def _session_token(request: Request) -> str | None:
    return request.cookies.get(COOKIE)


# Addresses only attack tools ask for: other apps' admin pages, secrets files, scripts this app never has.
PROBE = re.compile(r"^/(\.(env|git|aws|ssh|svn|htaccess|DS_Store)|wp-|wordpress|phpmyadmin|pma/|xmlrpc|cgi-bin|vendor/|"
                   r"actuator|server-status|boaform|HNAP1|owa/|autodiscover|solr/|druid/)|\.(php|aspx?|jsp|cgi|env)$", re.IGNORECASE)


def _security_event(request: Request, kind: str) -> None:
    """Log a hostile or refused request on the Security page: what was tried, from where, by which member if any."""
    who = getattr(request.state, "real_member", None) or authn.member_for(_session_token(request))
    authn.event(kind, client_ip(request), who, f"{request.method} {request.url.path}"[:200],
                agent=request.headers.get("user-agent", ""))


class CountUpload:
    """The same limit on what actually arrives: a hand-made request can leave out its size (chunked) and would
    otherwise be spooled to disk whole before any check. Added before the other middleware, so it sits innermost:
    the route's own reads raise the 413 (raised under a BaseHTTPMiddleware's receive task, it would crash)."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        seen, most = 0, limits.max_upload() + limits.FORM_ROOM

        async def counted():
            nonlocal seen
            msg = await receive()
            seen += len(msg.get("body", b""))
            if seen > most:
                raise HTTPException(413, f"That's too big to upload: {limits.upload_mb()} MB at most.")
            return msg
        await self.app(scope, counted, send)


app.add_middleware(CountUpload)


@app.middleware("http")
async def require_login(request: Request, call_next):
    archive.club.refresh()  # pick up a roster sync without a restart
    token = _session_token(request)
    real = authn.member_for(token)
    request.state.real_member = real
    request.state.admin_until = authn.admin_until(token) if real else None
    # "View as": an admin in admin mode sees the app exactly as another member does, read-only; on a test server
    # (stage, a preview) they may act as them instead: make changes as them, each one in the admin log.
    va, acts = authn.view_as(token) if request.state.admin_until else (None, False)
    request.state.viewing_as = va if va in archive.club.members and va != real else None
    request.state.acting_as = bool(request.state.viewing_as and acts and test_server())
    authmod.ACTING.set(request.state.acting_as)
    plugins.VIEWING_AS.set(bool(request.state.viewing_as))
    request.state.member = request.state.viewing_as or real
    authmod.ACTOR.set(getattr(archive.club.members.get(real or ""), "email", None) or None)  # stage: their email only
    path = request.url.path
    # A ban stops signing in, not members already signed in (an address can be the clubhouse's or a phone carrier's)
    if not real and not path.startswith(("/calendar/public", "/calendar/feed/", "/static/", "/brand/", "/favicon.ico")) \
            and authn.banned(client_ip(request)):
        return HTMLResponse("This address has been blocked after repeated failed sign-ins. "
                            "If that's a mistake, ask a club officer.", status_code=403)
    if not real and PROBE.search(path):  # before the sign-in redirect, which every unknown address gets
        _security_event(request, "probe")
        return HTMLResponse("Not Found", status_code=404)
    plugin = plugins.owner(path)
    if plugin and not archive.club.plugin_on(plugin.name) or plugins.failed(path):  # off or broken: as if not installed, for everyone
        return HTMLResponse("Not Found", status_code=404)
    if request.state.viewing_as:
        request.state.admin_until = None  # their permissions, not the admin's
        # their sign-ins and private calendar feed (prod's, on stage), even when acting
        if path.startswith(("/account", "/profile/email", "/logout", "/auth/", "/login", "/email/confirm",
                            "/calendar/subscribe")):
            return HTMLResponse("Their sign-in, passkeys and email address stay theirs. "
                                "Stop viewing as them (banner at the top) first.", status_code=403)
        if request.method not in ("GET", "HEAD") and not path.startswith("/admin/"):
            if not request.state.acting_as:
                return HTMLResponse("You're viewing the app as another member, which is read-only. "
                                    "Stop viewing as them (banner at the top) to make changes.", status_code=403)
            shown = _SECRET_IN_PATH.sub(lambda m: (m[1] or m[2]) + "…", path)  # an application link's token stays out of the logs
            _admin_log(request, acted_as=request.state.viewing_as, did=f"{request.method} {shown}"[:200])
            _log.info("%s acting as %s: %s %s", one_line(real), one_line(request.state.viewing_as), request.method,
                      one_line(shown))
    if plugin and real and plugins.is_admin_path(plugin, path):  # a plugin's settings: admin mode only
        if not request.state.admin_until:
            if not archive.club.is_admin(real):
                return HTMLResponse("Not Found", status_code=404)
            if request.method == "GET":
                return RedirectResponse("/admin/confirm?next=" + quote(path), status_code=303)
            return refused_page(request, 403, ADMIN_FIRST)
        if request.method not in ("GET", "HEAD"):  # every change on a plugin's settings, as for the app's own
            _admin_log(request, plugin_admin=f"{request.method} {path}"[:200])
    if request.state.member or path.startswith(PUBLIC_PATHS) or plugins.is_public(path):  # every other plugin path needs sign-in
        return await call_next(request)
    if request.method in ("GET", "HEAD") and not path.startswith("/api/"):
        target = path + (f"?{request.url.query}" if request.url.query else "")
        # the home page needs no ?next= (the default): some site-icon fetchers mangle a query in a relative redirect
        return RedirectResponse("/login" if target == "/" else f"/login?next={quote(target)}", status_code=303)
    return JSONResponse({"detail": "Please sign in"}, status_code=401)




@app.middleware("http")
async def upload_limit(request: Request, call_next):
    """Turn away a request bigger than the admin's upload limit before reading it (a huge upload would fill the disk)."""
    size = request.headers.get("content-length", "")
    if (num(size) or 0) > limits.max_upload() + limits.FORM_ROOM:
        _security_event(request, "too_big")
        return HTMLResponse(f"That's too big to upload: {limits.upload_mb()} MB at most. Go back and pick a smaller file.",
                            status_code=413)
    return await call_next(request)


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    """Changes come only from the app's own pages. The SameSite=lax cookie stops other sites but not sibling hosts
    (other names on the same tailnet, e.g. a public Jitsi server), so the browser's Sec-Fetch-Site / Origin decides."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if (request.headers.get("sec-fetch-site") in ("cross-site", "same-site")
                or (origin is not None and urlsplit(origin).netloc != request.headers.get("host", ""))):
            _security_event(request, "cross_site")
            return HTMLResponse("That came from another site, so it was refused. Open the app itself and try again.", status_code=403)
    return await call_next(request)


@app.middleware("http")  # added last, so it runs outermost and covers the login redirects too
async def security_headers(request: Request, call_next):
    import secrets
    request.state.nonce = nonce = secrets.token_urlsafe(16)  # pages mark their own <script> blocks with it (page())
    response = await call_next(request)
    h = response.headers
    # scripts only from the app's own files or a <script> block this page was given the nonce for: injected markup
    # (an <img onerror=...>, a <script> in typed text) doesn't run. Inline style= attributes are still allowed.
    # form-action holds for every redirect after a form, so a plugin may name the origins its own pages' forms end on
    to = "".join(f" {o}" for o in plugins.form_action(request.url.path, archive.club))
    h.setdefault("Content-Security-Policy", f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
                 f"img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'{to}")
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("X-Robots-Tag", "noindex, nofollow")  # members-only; keep the public hostname out of search engines
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if is_https(request):  # browsers then refuse a downgraded (http) connection to this hostname for a year
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


app.add_middleware(proxies.Visitor, trusted=lambda: archive.club.trusted_proxies)  # outermost: everything above sees the visitor's address


def me(request: Request) -> str:
    return request.state.member


def real_me(request: Request) -> str:
    """The signed-in member, even while viewing the app as someone else."""
    return request.state.real_member


def admin_mode(request: Request) -> bool:
    return bool(getattr(request.state, "admin_until", None))


def privileged(request: Request) -> bool:
    """Officers (the "oversee" permission), and admins while admin mode is on: Roster changes and undoing them."""
    return archive.club.may(getattr(request.state, "member", None), "oversee") or admin_mode(request)


def moderates(request: Request) -> bool:
    """The "moderate" permission (officers, as it ships), and admins in admin mode: any business item, motions and
    comments, pictures, the calendar change log."""
    return archive.club.may(getattr(request.state, "member", None), "moderate") or admin_mode(request)


def moderator(request: Request) -> str:
    if not moderates(request):
        raise HTTPException(403, "Only officers can do that.")
    return request.state.member


def leader(request: Request) -> str:
    if not (archive.club.can_lead(request.state.member) or admin_mode(request)):
        raise HTTPException(403, "Only officers and meeting leaders can lead a meeting.")
    return request.state.member


def officer(request: Request) -> str:
    if not privileged(request):
        raise HTTPException(403, "Only officers can do that.")
    return request.state.member


PK_OFFER = "pk_offer"  # set by an emailed-link sign-in; base.html offers a passkey while it's there
PK_HERE = "pk_here"  # the members with a passkey on this browser (one was added or used here): never offered another


def has_passkey_here(request: Request, member: str) -> bool:
    return member in request.cookies.get(PK_HERE, "").split(".")


def passkey_here(request: Request, response: Response, member: str) -> Response:
    """Remember on this browser that `member` has a passkey here (a year, renewed each time it's used)."""
    ids = {i for i in request.cookies.get(PK_HERE, "").split(".") if i.isalnum()} | {member}
    response.set_cookie(PK_HERE, ".".join(sorted(ids)), max_age=365 * 86400, samesite="lax", secure=True)
    return response


ADMIN_FIRST = "Turn on admin mode first."


def refused_page(request: Request, code: int, detail: str) -> Response:
    """The error page for a browser (any method). For "turn on admin mode first" it carries a link to the admin-mode
    page that comes back to where the admin was: the page itself, or for a form's POST the page the form was on
    (the form isn't resent: they press the button again)."""
    if "text/html" not in request.headers.get("accept", ""):
        return JSONResponse({"detail": detail}, status_code=code)
    back = None
    if detail == ADMIN_FIRST:
        ref = urlsplit(request.headers.get("referer", ""))
        back = _safe_next(request.url.path + (f"?{request.url.query}" if request.url.query else "")
                          if request.method == "GET" else (ref.path + (f"?{ref.query}" if ref.query else "")) or "/admin")
    r = page(request, "error.html", code=code, detail=detail, admin_back=back)
    r.status_code = code
    return r


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """A page, not a line of JSON, when a browser opens an address that isn't there (or isn't allowed); the
    app's own scripts ask for JSON and still get it."""
    if exc.status_code == 403 and request.method not in ("GET", "HEAD") and getattr(request.state, "real_member", None):
        _security_event(request, "refused")  # a member trying something their role doesn't allow
    if exc.status_code in (403, 404) and "text/html" in request.headers.get("accept", ""):
        return refused_page(request, exc.status_code, exc.detail if exc.status_code == 403 else "")
    return await http_exception_handler(request, exc)


def new_tabs(html: str, host: str) -> str:
    """Links to other sites open in a new tab: club links, Join online, links typed into events, the guides'.
    One place for every page, so a link typed in by a member is covered too."""
    own = re.escape(host)
    return re.sub(rf'<a (?![^>]*\btarget=)(?=[^>]*\bhref="https?://(?!{own}[/"]))', '<a target="_blank" rel="noopener" ', html)


def page(request: Request, name: str, **ctx) -> HTMLResponse:
    r = _page(request, name, **ctx)
    r.body = new_tabs(r.body.decode(), request.url.netloc).encode()
    r.headers["content-length"] = str(len(r.body))
    return r


def _page(request: Request, name: str, **ctx) -> HTMLResponse:
    mid = getattr(request.state, "member", None)
    return templates.TemplateResponse(request, name, {
        "club": archive.club,
        "me": archive.club.members.get(mid) if mid else None,
        "can_lead": (archive.club.can_lead(mid) or admin_mode(request)) if mid else False,
        "meeting_at": _meeting_at() if mid and (archive.club.can_lead(mid) or admin_mode(request)) else "",
        "is_admin": archive.club.is_admin(mid), "admin_until": getattr(request.state, "admin_until", None),
        "viewing_as": getattr(request.state, "viewing_as", None),
        "acting_as": getattr(request.state, "acting_as", False),
        **_money_nav(request, mid),
        "plugin_nav": plugins.nav(archive.club, mid, admin_mode(request)) if mid else [],
        # tonight's meeting while it's being taken; the top bar links everyone to its live minutes
        "live": next((m for m in archive.meetings if m.status == "draft" and m.date == dt.date.today()), None),
        # an open meeting from another day (say, last week's never submitted): leaders get "Continue minutes"
        "open_draft": next((m for m in archive.meetings if m.status == "draft"), None),
        "update_available": _update_badge(request),
        # the menu's Support link: off when the club supports the app (Site → Features) or the member hid it
        "show_support": bool(mid) and not archive.club.info.get("supports_app") and prefs.settings(mid)["support_link"] == "show",
        "pk_offer": bool(mid and request.cookies.get(PK_OFFER) and our_name(request) == authn.rp_id and not has_passkey_here(request, mid)),
        "rp_id": our_name(request) or authn.rp_id,  # the passkey page's script and links use the name this page came from
        "moving_to": (moving := authn.rp_id if authn.other_names and our_name(request) not in (None, authn.rp_id) else None),
        # the moving notice asks for a passkey only of members who use one here: it won't work on the new name
        "moving_pk": bool(moving and mid and authn.has_passkey_on(mid, our_name(request)) and not authn.has_passkey_on(mid, moving)),
        "csp_nonce": getattr(request.state, "nonce", ""), **ctx})


def _meeting_at() -> str:
    """The coming week's meetings as "weekday time" (JS weekday, 0 = Sunday), for the Start meeting button's pulse."""
    today = dt.date.today()
    return ",".join(f"{(d.weekday() + 1) % 7} {meetings.time_on(archive.club, d)}" for d in meetings.nights(archive.club, today, today + dt.timedelta(days=7)))


def _money_nav(request: Request, mid: str | None) -> dict:
    """Menu links: Treasurer for a fund's keepers too, Spending for whoever may see it."""
    if not mid:
        return {"keeps_fund": False, "show_spending": False}
    s = treasurer.load()
    return {"keeps_fund": bool(treasurer.kept_accounts(archive.club, s, mid)), "show_spending": spending_visible(request, s)}


def _update_badge(request: Request) -> str | None:
    """For admins (in admin mode or not): the newer version, if there is one (cached check, see updates.py)."""
    if PREVIEW or not archive.club.is_admin(getattr(request.state, "real_member", None)):
        return None  # previews have no updater
    try:
        rel = updates.available()
    except Exception:  # noqa: BLE001
        return None
    return rel["version"] if rel else None


def our_name(request: Request) -> str | None:
    """The hostname this request came to, if it is one of the app's own (club.yaml auth: rp_id and other_names)."""
    host = (request.url.hostname or "").lower()
    return host if host in authn.names else None


def is_https(request: Request) -> bool:
    # Behind `tailscale serve` the app itself sees plain HTTP; the app's own names are always HTTPS.
    return request.url.scheme == "https" or our_name(request) is not None


def base_url(request: Request, to_self: bool = False) -> str:
    """Where this member reached us (LAN address or the HTTPS tailnet name), for links in emails.
    Only our own names count: a forged Host header would otherwise put a working sign-in link
    pointing at someone else's server into a member's inbox. On an old name (auth.other_names), links for other
    people use the public name, which outlasts it; `to_self` (a link back to the person asking, or on their page)
    keeps the old name, where their passkey works."""
    host = request.headers.get("host", "")
    ip, port = request.scope.get("server") or ("", 0)  # the address this connection actually reached
    if host.lower() in authn.other_names and not to_self and authn.base_url:
        return authn.base_url.rstrip("/")
    if host.lower() in authn.names or host == f"{ip}:{port}" or (host == ip and port in (80, 443)):
        return f"{'https' if is_https(request) else 'http'}://{host}"
    return (authn.base_url or f"http://{ip}:{port}").rstrip("/")


def client_ip(request: Request) -> str | None:
    """The visitor's address. Through Tailscale Funnel or another trusted proxy it's their real address (X-Forwarded-For,
    proxies.py); on the LAN, their LAN address."""
    return request.client.host if request.client else None


def start_session(request: Request, response: Response, member: str, method: str) -> Response:
    token = authn.new_session(member, request.headers.get("user-agent", ""), client_ip(request), method)
    response.set_cookie(COOKIE, token, max_age=authn.session_days * 86400, httponly=True, samesite="lax",
                        secure=is_https(request))
    response.set_cookie(KNOWN_COOKIE, authn.mark_known(member, request.cookies.get(KNOWN_COOKIE)), max_age=authmod.KNOWN_DAYS * 86400,
                        httponly=True, samesite="lax", secure=is_https(request))
    return response


async def _json(request: Request):
    """The request's JSON body; anything that isn't JSON is a bad request (400), not a server error."""
    try:
        return await request.json()
    except ValueError:
        raise HTTPException(400, "That request wasn't readable.") from None


def get_meeting(slug: str):
    m = archive.by_slug.get(slug)
    if not m:
        raise HTTPException(404, "No minutes for that date")
    return m


# ---------------- login & account ----------------

@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return RedirectResponse("/brand/favicon.png", status_code=302)  # browsers ask for it regardless of <link rel=icon>


@app.get("/brand/theme.css", include_in_schema=False)
def brand_theme():
    """The club's colours (Site), as CSS variables over style.css's. Public: the sign-in page uses them too."""
    c = branding.colours()
    return Response(theme.css(c["main"], c["bar"]), media_type="text/css", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/brand/kept/{kid}.png", include_in_schema=False)
def brand_kept(kid: str):
    """A logo kept with published minutes (branding.keep_logo). Public, like the logo."""
    if not re.fullmatch(r"[0-9a-f]{16}", kid) or not (p := branding.kept_logo(kid)).exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/brand/{name}", include_in_schema=False)
def brand_picture(name: str):
    """The club's logo and icons (uploaded on Site), or the plain ones that come with the app. Public: the sign-in
    page shows the logo."""
    kind = {v: k for k, v in branding.FILES.items()}.get(name)
    if not kind or not branding.path(kind).exists():  # no second picture uploaded
        raise HTTPException(404)
    return FileResponse(branding.path(kind), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", sent: int = 0, error: str = "", note: str = ""):
    if request.state.member:
        return RedirectResponse(_safe_next(next), status_code=303)
    return page(request, "login.html", next=_safe_next(next), sent=sent, error=error, note=LOGIN_NOTES.get(note, ""), project_url=pdfmod.PROJECT_URL)


LOGIN_NOTES = {"email": "Your email has changed, and you're signed out everywhere: sign in again."}  # codes, never text from the link


@app.post("/login/email")
def login_email(request: Request, background: BackgroundTasks, email: str = Form(...), next: str = Form("/")):
    # After the reply: a member's address (an email to send) and anyone else's must answer alike, or the time tells
    background.add_task(authn.send_link, email, next, base_url=base_url(request, to_self=True), ip=client_ip(request),
                        agent=request.headers.get("user-agent", ""), browser=request.cookies.get(KNOWN_COOKIE))
    return RedirectResponse(f"/login?sent=1&next={quote(_safe_next(next))}", status_code=303)


def _bad_link(request: Request, detail: str = "") -> None:
    """Log a made-up link toward a ban, unless another site's page made the browser ask (an <img>, a redirect)."""
    if request.headers.get("sec-fetch-site") != "cross-site":
        authn.event("bad_link", client_ip(request), detail=detail, agent=request.headers.get("user-agent", ""))


@app.get("/login/link")
def login_link(request: Request, t: str = ""):
    used = authn.use_link(t)
    if not used:
        if not authn.link_issued(t):  # an old link isn't an attack; a made-up one counts toward a ban
            _bad_link(request)
        return RedirectResponse("/login?error=link", status_code=303)
    member, next_url = used
    response = start_session(request, RedirectResponse(next_url, status_code=303), member, "email link")
    if our_name(request) == authn.rp_id and not has_passkey_here(request, member):  # the public name only: one made on an old name breaks when it's dropped (base.html offers it, if this device can make one)
        response.set_cookie(PK_OFFER, "1", samesite="lax", secure=True)  # until the browser closes, Not now, or one is added
    return response


@app.post("/logout")
def logout(request: Request):
    authn.end_session(_session_token(request))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response


@app.get("/account", response_class=HTMLResponse)
def account(request: Request, mid: str = Depends(me)):
    return page(request, "account.html", passkeys=authn.passkeys(mid), sessions=authn.sessions(mid),
                passkey_host=our_name(request) is not None, old_names=" or ".join(authn.other_names))  # where an unrecorded passkey works


# ---------------- tracked business items ----------------


def can_lead_now(request: Request) -> bool:
    return archive.club.can_lead(request.state.member) or admin_mode(request)


def business_change(request: Request, fn, meeting: str = "", back: str = "/business"):
    """Run fn(state) under the lock, save, and refresh that meeting's draft minutes. JSON for the console."""
    with business.locked():
        s = console.business_state(archive)
        try:
            fn(s)
        except ValueError as e:
            if request.headers.get("accept", "").startswith("application/json"):
                return JSONResponse({"error": str(e)}, status_code=409)
            path, _, frag = back.partition("#")
            return RedirectResponse(_safe_next(f"{path}{'&' if '?' in path else '?'}error=" + quote(str(e))
                                               + (f"#{frag}" if frag else "")), status_code=303)
        business.save(s)
        if meeting:
            console.sync_business(archive, meeting, s)
    if request.headers.get("accept", "").startswith("application/json"):
        return JSONResponse(console.business_items(archive, meeting, s) if meeting else {"ok": True})
    return RedirectResponse(_safe_next(back), status_code=303)


def _back(back: str, iid: str, default: str) -> str:
    """Where a business change returns to: Home, when it came from Home's item dialog ("/"), the Calendar, or else the Business page."""
    return f"/#i{iid}" if back == "/" else back if back.startswith("/calendar") else default


def owner_id(value: str | None) -> str | None:
    """The owner box takes a name typed or picked from the list (or a member id, or a callsign)."""
    v = " ".join((value or "").split())
    if not v:
        return None
    club = archive.club
    if v.lower() in club.members:
        return v.lower()
    hits = [m.id for m in club.members.values()
            if v.lower() in (m.name.lower(), (m.callsign or "").lower(), club.short(m.id).lower())]
    if len(hits) != 1:
        raise ValueError(f"No member called “{v}”. Pick a name from the list.")
    return hits[0]


def manages_business(request: Request, meeting: str = "") -> bool:
    """Who changes any business item: officers (and admins in admin mode) on the Business page, and whoever
    leads a meeting from its console (`meeting` set). Meeting leaders don't get it on the Business page."""
    return moderates(request) or bool(meeting and can_lead_now(request))


def _owns_all(request: Request, items: list[dict]) -> bool:
    """Officers, or someone who owns every one of these business items (an item with no owner is nobody's)."""
    return moderates(request) or all(x["owner"] == request.state.member for x in items)


def _tied(e: dict, d: str, scope: str, items: list[dict]) -> list[dict]:
    """The business items tied to the dates that deleting date d of event e (this date, following, all) takes away."""
    rep = bool(e.get("repeat")) and bool(d)
    lo = d if rep and scope != "all" and not (scope == "following" and d == e["start"][:10]) else ""
    return [x for x in items if x.get("event") and x["event"]["id"] == e["id"] and x["event"]["date"] >= lo
            and not (rep and scope == "this" and x["event"]["date"] != d)]


def _may_edit_item(request: Request, s: dict, iid: str, meeting: str = "") -> None:
    """Officers (or the meeting's leader) change any item; a member can update the ones they own."""
    if not (manages_business(request, meeting) or business.get(s, iid)["owner"] == request.state.member):
        raise ValueError("Only an officer or the item's owner can change it.")


@app.get("/business", response_class=HTMLResponse)
def business_page(request: Request, tab: str = "open", error: str = "", note: str = "", result: str = "",
                  mid: str = Depends(me)):
    s = console.business_state(archive)
    today = dt.date.today().isoformat()
    items = [business.view(archive.club, x, today) for x in s["items"]]
    open_ = sorted((x for x in items if x["status"] == "open"), key=lambda x: (x["due"] or "9999", x["opened"]))
    done = sorted((x for x in items if x["status"] != "open"), key=lambda x: x["closed"], reverse=True)[:50]
    members = sorted((m for m in archive.club.members.values() if m.status.lower() not in ("inactive", "silent key")),
                     key=lambda m: (m.last, m.first))
    leader_ = manages_business(request)
    my_notes = [n for n in s["notes"] if n["by"] == mid and n["status"] == "pending"]
    all_notes = [n for n in s["notes"] if n["status"] == "pending"] if leader_ else []
    tabs = [("open", f"Open ({len(open_)})"), ("notes", "Notes for the next meeting"), ("done", "Done or dropped"), ("motions", "Motions")]
    if leader_:
        tabs.insert(1, ("add", "Add an item"))
    if tab not in dict(tabs):
        tab = "open"
    return page(request, "business.html", tab=tab, tabs=tabs, open_items=open_, done=done, error=error, note=note, leader=leader_,
                my_notes=my_notes, all_notes=all_notes, next_meetings=upcoming_meetings(),
                by_id={x["id"]: x for x in items}, results=business.RESULTS, result=result,
                motions=[x for x in business.motions(s) if not result or x["motion"]["result"] == result],
                members=members, today=today, fmt=show_date)



@app.post("/business/suggestions/{sid}/dismiss")
def suggestion_dismiss(request: Request, sid: str, mid: str = Depends(moderator)):
    return business_change(request, lambda s: business.dismiss_suggestion(s, sid, mid), back="/business?tab=suggestions")


def _due_choice(f) -> dict:
    """The Due radio of an item tied to an event (_macros.html) as business.add/edit's fields; business.offset checks the
    text. Only the chosen option counts: a date typed in another option is dropped. No radio (an untied item): no change."""
    mode = str(f.get("due_mode") or "")
    if mode == "day":
        return {"due_rel": "the event's day"}
    if mode == "rel":
        return {"due_rel": f"{str(f.get('rel_n') or '').strip()} {f.get('rel_unit')} {f.get('rel_dir')} the event"}
    return {"due_rel": "", "due": f.get("due") or ""} if mode == "date" else {k: f[k] for k in ("due",) if k in f}


@app.post("/business/add")
async def business_add(request: Request, text: str = Form(...), owner: str = Form(""), due: str = Form(""),
                       agenda: str = Form(""), meeting: str = Form(""), event: str = Form(""), due_mode: str = Form(""),
                       rel_n: str = Form(""), rel_unit: str = Form("days"), rel_dir: str = Form("before"), back: str = Form(""),
                       files: Annotated[list[UploadFile] | None, File()] = None, mid: str = Depends(me)):
    if not manages_business(request, meeting):
        raise HTTPException(403, "Only officers, or the meeting's leader in the console, can add business items.")
    refused = back if back.startswith("/calendar") else "/business?tab=add"  # a mistake goes back to the form it came from
    back = back if back.startswith("/calendar") else "/business?note=Added." if not meeting else "/business"  # back: the calendar's own form
    due_fields = _due_choice({"due_mode": due_mode, "rel_n": rel_n, "rel_unit": rel_unit, "rel_dir": rel_dir, "due": due})
    try:
        owner_id(owner)  # a mistake here is refused before any picture is stored
        if not business.tidy(text):
            raise ValueError("The item needs some text.")
        _unrecorded(text)  # before any picture is stored
        pics = await _uploads(mid, files)  # pictures with a new item: checked above, before storing
    except ValueError as e:
        return business_change(request, _refuse(e), meeting, back=refused)

    def run(s):
        x = business.add(s, text, mid, owner_id(owner), due_fields.get("due", due), agenda, opened=meeting or None, event=event,
                         due_rel=due_fields.get("due_rel"))
        if pics:
            business.add_pictures(s, x["id"], pics)
    return business_change(request, run, meeting, back=back)


@app.post("/business/motion")
def business_motion(request: Request, mover: str = Form(""), seconder: str = Form(""), what: str = Form(""),
                    result: str = Form(""), meeting: str = Form(""), date: str = Form(""),
                    pics: Annotated[list[str] | None, Form()] = None, mid: str = Depends(me)):
    """A motion from the console (meeting set; with pictures uploaded there, /api/pictures), or a past one an officer
    records from old minutes (date set)."""
    if not manages_business(request, meeting):
        raise HTTPException(403, "Only officers, or the meeting's leader in the console, can record motions.")

    def run(s):
        _unrecorded(what)
        x = business.add_motion(s, archive.club, mid, owner_id(mover), owner_id(seconder), what, result,
                                opened=meeting or date or None, past=not meeting)
        if pictures.ids(pics):
            business.add_pictures(s, x["id"], pictures.ids(pics))
    return business_change(request, run, meeting, back="/business?tab=motions&note=Recorded." if not meeting else "/business")


@app.post("/business/{iid}/motion")
def business_motion_edit(request: Request, iid: str, mover: str = Form(""), seconder: str = Form(""), what: str = Form(""),
                         result: str = Form(""), mid: str = Depends(moderator)):
    def run(s):
        _unrecorded(what)
        business.set_motion(s, archive.club, iid, mid, owner_id(mover), owner_id(seconder), what, result)
    return business_change(request, run, back=f"/business?tab=motions#i{iid}")


@app.post("/business/{iid}/edit")
async def business_edit(request: Request, iid: str, mid: str = Depends(me)):
    form = await request.form()
    meeting = form.get("meeting", "")
    allowed = ("text", "owner", "agenda", "event") if manages_business(request, meeting) else ("text",)  # owners may change the rest
    fields = {k: form.get(k) for k in allowed if k in form} | _due_choice(form)
    def run(s):
        _may_edit_item(request, s, iid, meeting)
        _unrecorded(str(fields.get("text") or ""))
        if "owner" in fields:
            fields["owner"] = owner_id(fields["owner"])
        business.edit(s, iid, mid, meeting=form.get("meeting") or None, **fields)
    return await run_in_threadpool(business_change, request, run, form.get("meeting", ""),
                                   _back(str(form.get("back", "")), iid, "/business"))


async def _uploads(mid: str, files: list[UploadFile] | None) -> list[str]:
    """Pictures from a form's file box, checked and stored (pictures.py): their ids. ValueError with a message."""
    files = [f for f in files or [] if f.filename]
    if len(files) > pictures.MAX_EACH:
        raise ValueError(f"{pictures.MAX_EACH} pictures at most.")
    pictures.take(mid, len(files), archive.club)
    out = []
    for f in files:
        out.append(await run_in_threadpool(pictures.save, await f.read(limits.max_upload() + 1)))
    return out


def _prune_pictures(pids) -> None:
    """Delete pictures just taken off an item or comment, unless something saved still names them (another item or
    comment, minutes or an earlier version, a console draft): a removed picture stops opening at once."""
    if not pids:
        return
    with business.locked():
        for p in pictures.unused(archive, pids):
            pictures.delete(p)


def _refuse(e: ValueError):
    def fn(_s):
        raise e
    return fn


@app.post("/business/{iid}/comment")
async def business_comment(request: Request, iid: str, text: str = Form(...), back: str = Form(""),
                           files: Annotated[list[UploadFile] | None, File()] = None, mid: str = Depends(me)):
    """Any member can comment on an item: an update, a question, "I can help with this", with pictures if they like."""
    back = _back(back, iid, f"/business#i{iid}")
    try:
        business.get(console.business_state(archive), iid)  # checked before storing anything
        if not text.strip():
            raise ValueError("The comment is empty.")
        pics = await _uploads(mid, files)
    except ValueError as e:
        return business_change(request, _refuse(e), back=back)
    return business_change(request, lambda s: business.comment(s, iid, mid, text, pics), back=back)


@app.post("/business/{iid}/pictures")
async def business_pictures(request: Request, iid: str, back: str = Form(""),
                            files: Annotated[list[UploadFile] | None, File()] = None, mid: str = Depends(me)):
    """Pictures on an item: its owner, or whoever may change any item."""
    back = _back(back, iid, f"/business#i{iid}")

    def add(s, pics):
        _may_edit_item(request, s, iid)
        business.add_pictures(s, iid, pics)
    try:
        _may_edit_item(request, console.business_state(archive), iid)  # before storing anything; again under the lock
        pics = await _uploads(mid, files)
    except ValueError as e:
        return business_change(request, _refuse(e), back=back)
    return business_change(request, lambda s: add(s, pics), back=back)


@app.post("/business/{iid}/pictures/{pid}/remove")
def business_picture_remove(request: Request, iid: str, pid: str, back: str = Form(""), mid: str = Depends(me)):
    done = []

    def rm(s):
        _may_edit_item(request, s, iid)
        business.remove_picture(s, iid, pid)
        done.append(1)
    r = business_change(request, rm, back=_back(back, iid, f"/business#i{iid}"))
    if done and pictures.ID.fullmatch(pid):  # a refused remove changed nothing: nothing to sync or prune
        with business.locked():  # minutes being written show the item's pictures: take it out of them too (published ones: a correction)
            s = console.business_state(archive)
            for m in [m for m in archive.meetings if m.status == "draft"]:
                console.sync_business(archive, m.slug, s)
        _prune_pictures([pid])
    return r


@app.post("/business/{iid}/comments/{cid}/pictures/{pid}/remove")
def business_comment_picture_remove(request: Request, iid: str, cid: str, pid: str, back: str = Form(""),
                                    mid: str = Depends(moderator)):
    done = []

    def rm(s):
        c = next((c for c in business.get(s, iid).get("comments", []) if c["id"] == cid), None)
        if c:
            c["pictures"] = [p for p in c.get("pictures") or [] if p != pid]
            done.append(1)
    r = business_change(request, rm, back=_back(back, iid, f"/business#i{iid}"))
    if done and pictures.ID.fullmatch(pid):
        _prune_pictures([pid])
    return r


@app.get("/pictures/{name}")
def picture(name: str, mid: str = Depends(me)):
    """A picture from a report, item or comment: signed-in members only (the minutes aren't public)."""
    m = re.fullmatch(r"([0-9a-f]{16})(-s)?\.jpg", name)
    if not m or not pictures.exists(m.group(1)):
        raise HTTPException(404)
    return FileResponse(pictures.path(m.group(1), bool(m.group(2))), media_type="image/jpeg",
                        headers={"Cache-Control": "private, no-cache"})  # checked each time: a removed picture stops showing


@app.post("/api/pictures")
async def picture_upload(request: Request, file: Annotated[UploadFile, File()], mid: str = Depends(leader)):
    """The console: a picture for a community report, stored now; it shows once the report is saved with it."""
    try:
        pictures.take(mid, 1, archive.club)
        return {"id": await run_in_threadpool(pictures.save, await file.read(limits.max_upload() + 1))}
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.post("/api/preview")
def preview(text: Annotated[str, Form()] = "", mid: str = Depends(me)):
    """The formatting toolbar's Preview: the text as the page will show it (richtext.py), as an HTML fragment. Pictures
    aren't text, so they aren't shown."""
    if len(text) > 5000:  # the longest any box takes
        return JSONResponse({"error": "That is longer than a box takes (5,000 characters)."}, status_code=400)
    return HTMLResponse(str(richtext.render(text, names=archive.club)))


def _draft_meeting(meeting: str) -> str:
    m = archive.by_slug.get(meeting)
    if not m or m.status != "draft":
        raise HTTPException(403, "Only while that meeting's minutes are being written.")
    return meeting


@app.post("/business/{iid}/said")
def business_said(request: Request, iid: str, meeting: str = Form(...), who: str = Form(""), text: str = Form(""),
                  mid: str = Depends(leader)):
    """At the meeting (the console): what someone said about the item, as their comment and in the minutes. `who` is a
    member (as the owner box takes them) or else a guest's name."""
    meeting = _draft_meeting(meeting)

    def run(s):
        name = " ".join(who.split())[:60]
        try:
            speaker, guest = owner_id(name), None
        except ValueError:  # no member of that name: a guest's (two members of it: say so)
            low = name.lower()
            if any(low in (m.name.lower(), (m.callsign or "").lower(), archive.club.short(m.id).lower()) for m in archive.club.members.values()):
                raise
            speaker, guest = None, re.sub(r"[^\w .'’-]|_", "", name).strip()  # plain words only: no marks or mentions in the minutes
        if not speaker and not guest:
            raise ValueError("Who said it?")
        if guest and archive.club.is_redacted(guest):  # a name the club never records (as guests at the meeting)
            raise ValueError("That name isn't recorded in the minutes: leave it out.")
        _unrecorded(text)
        business.said(s, iid, mid, meeting, text, speaker, guest)
        _fits_minutes(s, iid, meeting)
    return business_change(request, run, meeting)


def _unrecorded(text: str) -> None:
    if archive.club.is_redacted(text):  # never_record: the minutes are emailed to every member
        raise ValueError("That names someone the club never records in the minutes: leave the name out.")


def _fits_minutes(s: dict, iid: str, meeting: str) -> None:
    """The item with its comments must fit one item of the minutes (meeting.ITEM_MAX), never cut there."""
    if len(business.line(archive.club, business.get(s, iid), meeting)) > ITEM_MAX:
        raise ValueError(f"The item and its comments would be longer than the minutes take ({ITEM_MAX:,} characters): shorten it.")


@app.post("/business/{iid}/comments/{cid}/minutes")
def business_comment_minutes(request: Request, iid: str, cid: str, meeting: str = Form(...), on: int = Form(1),
                             mid: str = Depends(leader)):
    """The leader puts a member's written comment into tonight's minutes, or takes it out again."""
    meeting = _draft_meeting(meeting)

    def run(s):
        if on:
            _unrecorded(next((c["text"] for c in business.get(s, iid).get("comments", []) if c["id"] == cid), ""))
        business.pick_comment(s, iid, cid, meeting, bool(on))
        _fits_minutes(s, iid, meeting)
    return business_change(request, run, meeting)


@app.post("/business/{iid}/comments/{cid}/delete")
def business_comment_delete(request: Request, iid: str, cid: str, back: str = Form(""), meeting: str = Form(""),
                            mid: str = Depends(me)):
    gone = []

    def rm(s):
        gone.extend(next((c.get("pictures") or [] for c in business.get(s, iid).get("comments", []) if c["id"] == cid), []))
        business.delete_comment(s, iid, cid, mid, moderates(request))
    meeting = _draft_meeting(meeting) if meeting and can_lead_now(request) else ""  # from the console: its draft's items back
    r = business_change(request, rm, meeting, back=_back(back, iid, f"/business#i{iid}"))
    _prune_pictures(gone)  # only if the comment really went: still named in the saved state otherwise
    return r


def upcoming_meetings(n: int = 4) -> list[dt.date]:
    today = dt.date.today()
    return meetings.nights(archive.club, today, today + dt.timedelta(days=7 * n + 56))[:n]  # +8 weeks: cancelled nights don't shorten the list


@app.post("/business/notes")
async def business_note_add(request: Request, text: str = Form(...), meeting: str = Form(...),
                            files: Annotated[list[UploadFile] | None, File()] = None, mid: str = Depends(me)):
    if meeting not in {d.isoformat() for d in upcoming_meetings()}:
        raise HTTPException(400, "Pick one of the next meetings.")
    try:
        if not text.strip():
            raise ValueError("The note is empty.")  # before any picture is stored
        _unrecorded(text)
        pics = await _uploads(mid, files)  # a note's pictures: they go in the minutes with it
    except ValueError as e:
        return business_change(request, _refuse(e), back="/business?tab=notes")
    def run(s):
        business.add_note(s, mid, text, meeting, pics)
    return business_change(request, run, back="/business?tab=notes")


@app.post("/business/notes/{nid}/{status}")
def business_note_status(request: Request, nid: str, status: str, meeting: str = Form(""), mid: str = Depends(me)):
    if status not in ("read", "dismissed", "withdrawn"):
        raise HTTPException(404)
    gone = []

    def run(s):
        n = business.note_status(s, nid, status, mid, can_lead_now(request))
        if status != "read":  # withdrawn or skipped: its pictures go (a note read out keeps them, in the minutes)
            gone.extend(n.pop("pictures", None) or [])
    r = business_change(request, run, meeting, back="/business?tab=notes")
    _prune_pictures(gone)  # unless something saved still names them
    return r


@app.post("/business/{iid}/done")
def business_done(request: Request, iid: str, done: int = Form(1), how: str = Form("done"), meeting: str = Form(""),
                  back: str = Form(""), mid: str = Depends(me)):
    def run(s):
        _may_edit_item(request, s, iid, meeting)
        business.close(s, iid, mid, meeting or None, how) if done else business.reopen(s, iid, mid)
    home = "/" if back == "/" else None  # from Home: back there (the item has left the list)
    return business_change(request, run, meeting, back=home or ("/business?tab=done" if done else f"/business#i{iid}"))


@app.post("/business/{iid}/delete")
def business_delete(request: Request, iid: str, meeting: str = Form(...), mid: str = Depends(leader)):
    m = archive.by_slug.get(meeting)
    if not m or m.status != "draft":  # deleting leaves no trace, so only while that meeting is still being written
        raise HTTPException(403, "Items can only be deleted at a meeting that's still being written.")
    return business_change(request, lambda s: business.remove(s, iid, meeting), meeting)


# ---------------- chow list ----------------
def _module(name: str):
    """A route dependency: the page doesn't exist (404) unless club.yaml turns that module on."""
    def check():
        if not archive.club.has(name):
            raise StarletteHTTPException(404)
    return Depends(check)


CHOW = _module("chow")
_chow_lock = chow.lock


def can_edit_chow(request: Request) -> bool:
    """Changing the schedule: officers (it's the Secretary's job day to day) and admins in admin mode.
    Meeting leaders see the member view; they record chow on meeting night from the console."""
    return archive.club.may(request.state.member, "chow") or admin_mode(request)


def chow_change(request: Request, fn, back: str = "/chow"):
    """Run fn(state) under the lock and save. ValueError -> shown on the Chow page."""
    with _chow_lock:
        s = chow.load()
        try:
            res = fn(s)
        except ValueError as e:
            if request.headers.get("accept", "").startswith("application/json"):
                return JSONResponse({"error": str(e)}, status_code=409)
            return RedirectResponse(f"{back}{'&' if '?' in back else '?'}error=" + quote(str(e)), status_code=303)
        chow.save(s)
    if request.headers.get("accept", "").startswith("application/json"):
        return JSONResponse({"ok": True, **(res if isinstance(res, dict) else {})})
    return RedirectResponse(back, status_code=303)


def chow_leader(request: Request) -> str:
    if not can_edit_chow(request):
        raise HTTPException(403, "Only leaders can change the chow schedule.")
    return request.state.member


def chow_list_pdf() -> tuple[str, bytes]:
    today = dt.date.today()
    return (f"chow-list-{today:%Y-%m-%d}.pdf", html_to_pdf("chow_list.html", nights=chow.upcoming(chow.load(), today, n=10_000),
                                                           today=today))


@app.get("/chow/list.pdf", dependencies=[CHOW])
def chow_pdf(mid: str = Depends(me)):
    name, data = chow_list_pdf()
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


@app.post("/chow/email", dependencies=[CHOW])
def chow_email(request: Request, mid: str = Depends(chow_leader)):
    """Send the chow list to every member who wants it (Email tab), e.g. after filling or changing the schedule."""
    how = lambda k: sorted({m.email.strip() for m in prefs.emailable(archive.club) if prefs.wants(m.id, "chowlist") == k}, key=str.lower)
    pdf = chow_list_pdf()
    return chow_change(request, lambda s: chow.email_list(archive.club, s, pdf, how("pdf"), mid, base_url(request), how("link")))


@app.get("/chow", response_class=HTMLResponse, dependencies=[CHOW])
@app.get("/chow/{tab}", response_class=HTMLResponse, dependencies=[CHOW])
def chow_page(request: Request, tab: str = "schedule", error: str = "", p: str = Query("1", alias="page"),
              mid: str = Depends(me)):
    s, club = chow.load(), archive.club
    leader = can_edit_chow(request)
    if tab not in ("schedule", "rotation", "history") or (tab != "schedule" and not leader):
        raise HTTPException(404)
    members = sorted((m for m in club.members.values() if m.status.lower() not in ("inactive", "silent key")),
                     key=lambda m: (m.last, m.first))
    today, ahead = dt.date.today(), chow.upcoming(s, n=len(s["nights"]))
    return page(request, "chow.html", s=s, error=error, leader=leader, tab=tab, members=members,
                upcoming=ahead, pg=paginate(ahead, p, "", 16), past=chow.past(s, n=16) if leader else [],
                mine=[d for d, x in ahead if x.get("member") == mid and x.get("status") != "none"],
                asked=[r for r in s["swaps"] if r["status"] == "pending" and mid in (r["with"], r["requester"])],
                next_up=chow.next_up(club, s), today=today.isoformat(),
                default_until=(today + dt.timedelta(days=180)).isoformat(),
                list_changed=chow.list_changed(s), emailed=s.get("emailed"),
                log=chow.history(30) if leader else [], fmt=lambda d: show_date(d, "day"))


def is_treasurer(request: Request) -> bool:
    """Recording money and the settings: whoever holds Treasurer, and admins in admin mode. Other officers only look."""
    return archive.club.may(request.state.member, "money") or admin_mode(request)


def treasurer_only(request: Request) -> str:
    if not is_treasurer(request):
        raise HTTPException(403, "Only the Treasurer can do that.")
    return request.state.member


@app.get("/treasurer", response_class=HTMLResponse)
def treasurer_page(request: Request, tab: str = "standing", error: str = "", everyone: int = 0, show: str = "waiting",
                   mid: str = Depends(me)):
    """Officers see who owes what; the Treasurer records payments, expenses and bills, and runs the settings. A fund's
    keepers (the drinks committee, say) see and record only their fund's account."""
    club, s = archive.club, treasurer.load()
    c, kept, full = treasurer.config(s), treasurer.kept_accounts(club, s, mid), club.may(mid, "treasurer") or admin_mode(request)
    if not (full or kept):
        raise HTTPException(403, "Only officers can do that.")
    tab = tab if full else "money"
    if tab not in ("standing", "money", "bills", "settings"):
        raise HTTPException(404)
    members = sorted((m for m in club.members.values() if m.status.lower() not in ("inactive", "silent key")),
                     key=lambda m: (m.last, m.first))
    edit, running = is_treasurer(request), treasurer.on(s)
    chow_on = club.has("chow")
    rates = {k: v for k, v in treasurer.RATES.items() if (k != "missed_chow" or chow_on) and (k != "certificate" or club.certificate)}
    if club.certificate:
        rates["certificate"] = club.certificate["name"]
    entries = [e for e in s["entries"] if full or e["account"] in kept]
    standings = treasurer.standings(club, s) if full and running else []
    return page(request, "treasurer.html", tab=tab, everyone=everyone, certificate_note=treasurer.certificate_note(club),
                owing=sum(1 for x in standings if x["owed"] > 0 or x["certificate_late"]), error=error, cfg=c, edit=edit, full=full, kept=kept, members=members, running=running,
                standings=standings,
                entries=sorted(entries, key=lambda e: (e["date"], e["at"]), reverse=True),
                bills=treasurer.bills(archive, s, treasurer.bills_from(s)) if full and running else [], bills_from=treasurer.bills_from(s),
                show=show if show in ("waiting", "paid", "dismissed", "all") else "waiting", regular=treasurer.regular_due(s, dt.date.today()),
                regular_all=s["regular"], every=treasurer.EVERY, cats=treasurer.categories(s), guess=lambda t: treasurer.guess(t, s), modes=treasurer.MODES, rates=rates,
                labels=treasurer.labels(club), kinds=[k for k in (treasurer.KINDS if edit else treasurer.NO_MEMBER) if (k != "chow" or chow_on) and (k != "certificate" or club.certificate)], accounts=c["accounts"] if edit else kept,
                rate=treasurer.rate, rate_step=treasurer.step, dues_text=treasurer.dues_text, saved_rates=treasurer.saved_rates(s), admins=' or '.join(sorted(club.name(a) for a in club.all_admins)),
                money=treasurer.money, unused_accounts=treasurer.unused_accounts(s), today=dt.date.today().isoformat(), fmt=lambda d: show_date(d, "day_year"))


def money_change(fn, tab: str):
    with treasurer.locked():
        s = treasurer.load()
        try:
            fn(s)
        except ValueError as e:
            return RedirectResponse(f"/treasurer?tab={tab}&error=" + quote(str(e)), status_code=303)
        treasurer.save(s)
    return RedirectResponse(f"/treasurer?tab={tab}", status_code=303)


@app.post("/treasurer/record")
def treasurer_record(request: Request, kind: str = Form(...), amount: str = Form(...), date: str = Form(...), account: str = Form(...),
                     member: str = Form(""), note: str = Form(""), bill: str = Form(""), regular: str = Form(""),
                     category: str = Form(""), mid: str = Depends(me)):
    def run(s):
        if not is_treasurer(request) and not (kind in treasurer.NO_MEMBER and account in treasurer.kept_accounts(archive.club, s, mid)
                                              and not bill and not regular):
            raise HTTPException(403, "Only the Treasurer can do that.")
        treasurer.record(archive.club, s, mid, kind, amount, date, account, owner_id(member), note, bill or None, regular or None,
                         category or None)
    return money_change(run, "bills" if bill or regular else "money")


@app.post("/treasurer/entries/{eid}/delete")
def treasurer_delete(request: Request, eid: str, mid: str = Depends(me)):
    def run(s):
        e = next((x for x in s["entries"] if x["id"] == eid), None)
        if not (is_treasurer(request) or (e and e["account"] in treasurer.kept_accounts(archive.club, s, mid))):
            raise HTTPException(403, "Only the Treasurer can do that.")
        treasurer.delete(s, eid, mid)
    return money_change(run, "money")


@app.post("/treasurer/entries/{eid}/note")
def treasurer_note(eid: str, note: str = Form(""), mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.set_note(s, eid, note, mid), "money")


@app.post("/treasurer/entries/{eid}/category")
def treasurer_category(eid: str, category: str = Form(...), mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.set_category(s, eid, category, mid), "money")


def spending_visible(request: Request, s: dict) -> bool:
    """The club's spending (never anyone's dues): every member once tracking is on; officers during a preview."""
    return treasurer.members_see(s) or (treasurer.on(s) and (archive.club.may(request.state.member, "treasurer") or admin_mode(request)))


@app.get("/spending", response_class=HTMLResponse)
def spending_page(request: Request, mid: str = Depends(me)):
    s = treasurer.load()
    if not spending_visible(request, s):
        raise HTTPException(404)
    return page(request, "spending.html", sp=treasurer.spending(s, dt.date.today(), club=archive.club), colour=(c := treasurer.colours(s)),
                # in colour order, so the bands that touch in a bar are the neighbours the palette was checked for
                cats=dict(sorted(treasurer.categories(s).items(), key=lambda kv: c[kv[0]])), money=treasurer.money,
                preview=not treasurer.members_see(s), month=lambda k: dt.date.fromisoformat(k + "-01").strftime("%b %Y"))


@app.post("/treasurer/bills/dismiss")
def treasurer_dismiss(key: str = Form(...), undo: int = Form(0), mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.dismiss_bill(s, key, mid, bool(undo)), "bills")


@app.post("/treasurer/bills/from")
def treasurer_bills_from(date: str = Form(""), mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.set_bills_from(s, mid, date or None), "bills")


@app.post("/treasurer/regular")
def treasurer_regular(payee: str = Form(...), amount: str = Form(...), every: str = Form(...), month: int = Form(0),
                      mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.add_regular(s, mid, payee, amount, every, month or None), "bills")


@app.post("/treasurer/regular/{rid}/remove")
def treasurer_regular_remove(rid: str, mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.remove_regular(s, rid, mid), "bills")


@app.post("/treasurer/settings")
def treasurer_settings(mode: str = Form(...), start: str = Form(""), arrears_periods: int = Form(4), certificate_years: int = Form(2),
                       alerts: int = Form(0), mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.set_general(s, mid, mode, start, arrears_periods, certificate_years, bool(alerts)), "settings")


@app.post("/treasurer/settings/rate")
def treasurer_rate(kind: str = Form(...), start: str = Form(...), amount: str = Form(""), remove: int = Form(0),
                   period: str = Form("week"), due_month: int = Form(0), due_day: int = Form(0), mid: str = Depends(treasurer_only)):
    due = f"{due_month:02d}-{due_day:02d}" if due_month and due_day else ""
    return money_change(lambda s: treasurer.remove_rate(s, mid, kind, start) if remove
                        else treasurer.add_rate(s, mid, kind, start, amount, period, due), "settings")


@app.post("/treasurer/settings/account")
def treasurer_account(name: str = Form(...), remove: int = Form(0), mid: str = Depends(treasurer_only)):
    return money_change(lambda s: treasurer.remove_account(s, mid, name) if remove else treasurer.add_account(s, mid, name), "settings")


@app.post("/treasurer/settings/category")
def treasurer_category_settings(key: str = Form(""), label: str = Form(""), remove: int = Form(0), mid: str = Depends(treasurer_only)):
    def run(s):
        if remove:
            treasurer.remove_category(s, mid, key)
        elif key:
            treasurer.rename_category(s, mid, key, label)
        else:
            treasurer.add_category(s, mid, label)
    return money_change(run, "settings")


@app.post("/treasurer/settings/fund")
def treasurer_fund(name: str = Form(...), account: str = Form(""), keepers: str = Form(""), remove: int = Form(0),
                   mid: str = Depends(treasurer_only)):
    def run(s):
        if remove:
            return treasurer.remove_fund(s, mid, name)
        ids = [owner_id(k) for k in keepers.split(",") if k.strip()]
        if None in ids or not ids:
            raise ValueError("List the keepers by name" + (" or callsign" if archive.club.ham else "") + ", separated by commas.")
        treasurer.set_fund(s, mid, name, account, ids)
    return money_change(run, "settings")


def _form_date(v: str) -> None:
    try:
        dt.date.fromisoformat(v)
    except ValueError:
        raise HTTPException(400, "That isn't a date.")


@app.post("/chow/request", dependencies=[CHOW])
def chow_request(request: Request, mine: str = Form(...), theirs: str = Form(...), mid: str = Depends(me)):
    return chow_change(request, lambda s: chow.request_swap(archive.club, s, mid, mine, theirs, base_url(request)))


@app.post("/chow/requests/{rid}/answer", dependencies=[CHOW])
def chow_answer(request: Request, rid: str, approve: int = Form(0), mid: str = Depends(me)):
    return chow_change(request, lambda s: chow.decide_swap(archive.club, s, rid, mid, bool(approve), base_url(request)))


@app.post("/chow/assign", dependencies=[CHOW])
def chow_assign(request: Request, date: str = Form(...), member: str = Form(""), mid: str = Depends(chow_leader)):
    _form_date(date)
    return chow_change(request, lambda s: chow.assign(archive.club, s, date, owner_id(member), mid, base_url(request)))


@app.post("/chow/none", dependencies=[CHOW])
def chow_none(request: Request, date: str = Form(...), note: str = Form(""), mid: str = Depends(chow_leader)):
    _form_date(date)
    return chow_change(request, lambda s: chow.set_none(s, date, note, mid))


@app.post("/chow/swap", dependencies=[CHOW])
def chow_swap(request: Request, a: str = Form(...), b: str = Form(...), mid: str = Depends(chow_leader)):
    return chow_change(request, lambda s: chow.swap(archive.club, s, a, b, mid, base_url(request)))


@app.post("/chow/record", dependencies=[CHOW])
def chow_record(request: Request, date: str = Form(...), status: str = Form(...), covered_by: str = Form(""),
                note: str = Form(""), next: str = Form("/chow/history"), mid: str = Depends(leader)):
    def run(s):
        chow.record(archive.club, s, date, status, mid, owner_id(covered_by), note)
        return {"section": chow.minutes_section(archive.club, s, chow.history(), date)}  # for the console
    return chow_change(request, run, back=_safe_next(next))


@app.post("/chow/generate", dependencies=[CHOW])
def chow_generate(request: Request, until: str = Form(...), next_member: str = Form(""), mid: str = Depends(chow_leader)):
    def run(s):
        if next_member:
            s["next"] = next_member
        if not chow.generate(archive.club, s, dt.date.fromisoformat(until), mid):
            raise ValueError("No open meeting nights to fill before that date.")
    return chow_change(request, run, back="/chow/rotation")


@app.post("/chow/order", dependencies=[CHOW])
def chow_order(request: Request, member: str = Form(...), op: str = Form(...), mid: str = Depends(chow_leader)):
    """Rotation order: move a member up or down, add a waiting member at the bottom, or take one out."""
    def run(s):
        order = list(s["order"])
        if op == "add" and member in archive.club.members and member not in order:
            order.append(member)
        elif op == "remove" and member in order:
            order.remove(member)
            s["pending"].append(member)
        elif op in ("up", "down") and member in order:
            i = order.index(member)
            j = i - 1 if op == "up" else i + 1
            if 0 <= j < len(order):
                order[i], order[j] = order[j], order[i]
        chow.set_order(s, order, mid)
    return chow_change(request, run, back="/chow/rotation")


@app.post("/chow/constraints", dependencies=[CHOW])
async def chow_constraints(request: Request, mid: str = Depends(chow_leader)):
    form = await request.form()
    who = form.get("member", "")
    if who not in archive.club.members:
        raise HTTPException(404)
    weeks = [num(w) for w in form.getlist("not_weeks") if num(w) is not None]
    away = [[form.get("away_from", ""), form.get("away_to", "")]] if form.get("away_from") else []
    skip = num(form.get("skip")) or 0
    return await run_in_threadpool(chow_change, request, lambda s: chow.set_constraints(s, who, weeks, away, form.get("note", ""), mid, skip),
                                   "/chow/rotation")


# ---------------- admin mode ----------------
ADMIN_MINUTES = 60


def _admin_log(request: Request, **entry) -> None:
    entry = {"at": int(dt.datetime.now().timestamp()), "member": request.state.real_member,
             "ip": request.client.host if request.client else None, **entry}
    p = DATA / "admin-log.jsonl"
    from .auth import _log_locked
    with _log_locked(), p.open("a") as f:  # the daily trim holds the lock while it rewrites
        f.write(json.dumps(entry) + "\n")
    p.chmod(0o600)


def _admin(mid: str) -> str:
    if not archive.club.is_admin(mid):
        raise HTTPException(404)  # as for an address that doesn't exist, like every other admin page
    return mid


def _admin_on(request: Request, mid: str, how: str) -> None:
    # a test server (stage, a preview): on until turned off or signed out, so testing isn't cut off every hour
    until = authn.set_admin(_session_token(request), authn.session_days * 1440 if test_server() else ADMIN_MINUTES)
    _admin_log(request, on=True, until=until, confirmed_by=how)
    _log.info("admin mode on for %s (confirmed by %s)", one_line(mid), one_line(how))


@app.post("/admin/mode")
def admin_mode_switch(request: Request, on: int = Form(0), next: str = Form("/"), mid: str = Depends(real_me)):
    """Admins turn admin mode off at once; turning it on first asks them to confirm it's really them."""
    _admin(mid)
    if on:
        return RedirectResponse("/admin/confirm?next=" + quote(_safe_next(next)), status_code=303)
    until = authn.set_admin(_session_token(request), 0)
    _admin_log(request, on=False, until=until)
    _log.info("admin mode off for %s", one_line(mid))
    return RedirectResponse(_safe_next(next), status_code=303)


@app.get("/admin/confirm", response_class=HTMLResponse)
def admin_confirm(request: Request, next: str = "/", sent: int = 0, error: str = "", mid: str = Depends(real_me)):
    """Step-up check before admin mode: a passkey where we can, else a one-time link emailed to the admin."""
    _admin(mid)
    passkey = (name := our_name(request)) is not None and authn.has_passkey_on(mid, name)
    return page(request, "admin_confirm.html", next=_safe_next(next), passkey=passkey, sent=sent, error=error,
                email=archive.club.members[mid].email)


@app.post("/admin/confirm/options")
def admin_confirm_options(request: Request, mid: str = Depends(real_me)):
    _admin(mid)
    cid, options = authn.step_up_options(mid, our_name(request))
    response = Response(options, media_type="application/json")
    response.set_cookie(CHALLENGE_COOKIE, cid, max_age=300, httponly=True, samesite="strict", secure=True)
    return response


@app.post("/admin/confirm/verify")
async def admin_confirm_verify(request: Request, mid: str = Depends(real_me)):
    _admin(mid)
    body = await _json(request)
    try:
        authn.authenticate(request.cookies.get(CHALLENGE_COOKIE), body["credential"], kind="step-up", member=mid, rp_id=our_name(request))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    _admin_on(request, mid, "passkey")
    return {"ok": True, "next": _safe_next(body.get("next", "/"))}


@app.post("/admin/confirm/email")
def admin_confirm_email(request: Request, next: str = Form("/"), mid: str = Depends(real_me)):
    _admin(mid)
    m = archive.club.members[mid]
    if not m.email:
        raise HTTPException(400, "There's no email address for you on the roster.")
    url = f"{base_url(request, to_self=True)}/admin/confirm/link?t={authn.step_up_link(mid)}&next={quote(_safe_next(next))}"
    if PREVIEW:  # no email leaves a preview, and its email log is behind admin mode: go straight through
        return RedirectResponse(url, status_code=303)
    # Only ever to the admin themself, so test mode (email.only_to) doesn't apply.
    authmod.send_email(m.email, "Turn on admin mode", f"Hi {m.first},\n\nSomeone signed in as you asked to turn on admin mode "
               f"in {branding.name(archive.club)}. If that was you, open this link in the same browser within 5 minutes:\n\n{url}\n\n"
               f"If it wasn't you, don't open it, and sign out your other sessions on your profile page.\n\n{archive.club.sign_off}\n{branding.name(archive.club)}")
    _admin_log(request, step_up_email=True)
    return RedirectResponse("/admin/confirm?sent=1&next=" + quote(_safe_next(next)), status_code=303)


@app.get("/admin/confirm/link")
def admin_confirm_link(request: Request, t: str = "", next: str = "/", mid: str = Depends(real_me)):
    _admin(mid)
    if not authn.use_step_up_link(t, mid):
        return RedirectResponse("/admin/confirm?error=" + quote("That link has expired or was already used.")
                                + "&next=" + quote(_safe_next(next)), status_code=303)
    _admin_on(request, mid, "email")
    return RedirectResponse(_safe_next(next), status_code=303)


# ---------------- recover admin access (officers; recovery.py) ----------------

_recover_errors: dict[str, str] = {}  # session token hash -> the app's refusal, shown once after the redirect
_recover_ok: dict[str, float] = {}  # session token hash -> until: confirmed it's them (as for admin mode), for 5 minutes


def _recover_confirmed(request: Request) -> bool:
    return _recover_ok.get(authmod._hash(_session_token(request) or ""), 0) > time.time()


def _recover_mark(request: Request) -> None:
    now = time.time()
    for k in [k for k, until in _recover_ok.items() if until < now]:  # gone once expired
        del _recover_ok[k]
    _recover_ok[authmod._hash(_session_token(request) or "")] = now + 300


@app.get("/recover", response_class=HTMLResponse)
def recover_page(request: Request, note: str = "", mid: str = Depends(real_me)):
    """Where a recovery stands, for every member (they're all told); officers start or approve it, the nominee accepts,
    admins (in admin mode) object."""
    club = archive.club
    recovery.tick(club, base_url(request))
    r = recovery.load()
    return page(request, "recover.html", r=r, st=recovery.state(club, r) if r else None, officers=recovery.officers(club),
                is_officer=mid in recovery.officers(club), error=_recover_errors.pop(authmod._hash(_session_token(request) or ""), ""),
                note="Done. Every member has been told." if note == "done" else "", wait=recovery.WAIT_DAYS,
                wait_objected=recovery.WAIT_DAYS_OBJECTED, lapse=recovery.LAPSE_DAYS, ts=lambda t: dt.datetime.fromtimestamp(t).strftime("%b %-d, %Y %-I:%M %p"),
                members=sorted((m for m in club.members.values() if m.status.lower() == "active"), key=lambda m: (m.last, m.first)))


@app.post("/recover/act")
async def recover_act(request: Request, mid: str = Depends(real_me)):
    """start, approve, accept, cancel (after confirming it's them, at most 5 minutes before), or object (an admin in
    admin mode)."""
    form, club, url = await request.form(), archive.club, base_url(request)
    do = form.get("do")
    if do not in ("start", "approve", "accept", "cancel", "object"):
        raise HTTPException(400)
    if do == "object" and not admin_mode(request):
        return RedirectResponse("/admin/confirm?next=/recover", status_code=303)
    if do != "object" and not _recover_confirmed(request):
        return RedirectResponse("/recover/confirm", status_code=303)
    try:
        if do == "start":
            recovery.start(club, mid, form.get("nominee", ""), form.getlist("suspend"), form.get("motion", ""), url)
        elif do == "object":
            recovery.object_(club, mid, url)
        else:
            {"approve": recovery.approve, "accept": recovery.accept, "cancel": recovery.cancel}[do](club, mid, url)
    except ValueError as e:  # kept here for this session, never carried in a link (someone could send words of their own)
        _recover_errors[authmod._hash(_session_token(request) or "")] = str(e)
        return RedirectResponse("/recover", status_code=303)  # a reload never sends the form again
    _admin_log(request, recovery=do)
    return RedirectResponse("/recover?note=done", status_code=303)


@app.get("/recover/confirm", response_class=HTMLResponse)
def recover_confirm(request: Request, sent: int = 0, error: str = "", mid: str = Depends(real_me)):
    passkey = (name := our_name(request)) is not None and authn.has_passkey_on(mid, name)
    return page(request, "admin_confirm.html", next="/recover", passkey=passkey, sent=sent, error=error, base="/recover/confirm",
                heading="Confirm it's you", why="Starting, approving or accepting a recovery of admin access needs you "
                "to confirm it's really you, as admins do for admin mode. It lasts 5 minutes.", email=archive.club.members[mid].email)


@app.post("/recover/confirm/options")
def recover_confirm_options(request: Request, mid: str = Depends(real_me)):
    cid, options = authn.step_up_options(mid, our_name(request))
    response = Response(options, media_type="application/json")
    response.set_cookie(CHALLENGE_COOKIE, cid, max_age=300, httponly=True, samesite="strict", secure=True)
    return response


@app.post("/recover/confirm/verify")
async def recover_confirm_verify(request: Request, mid: str = Depends(real_me)):
    body = await _json(request)
    try:
        authn.authenticate(request.cookies.get(CHALLENGE_COOKIE), body["credential"], kind="step-up", member=mid, rp_id=our_name(request))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    _recover_mark(request)
    return {"ok": True, "next": "/recover"}


@app.post("/recover/confirm/email")
def recover_confirm_email(request: Request, mid: str = Depends(real_me)):
    m = archive.club.members[mid]
    if not m.email:
        raise HTTPException(400, "There's no email address for you on the roster.")
    url = f"{base_url(request, to_self=True)}/recover/confirm/link?t={authn.step_up_link(mid, 'recover-email')}"
    if PREVIEW:
        return RedirectResponse(url, status_code=303)
    authmod.send_email(m.email, "Confirm it's you", f"Hi {m.first},\n\nSomeone signed in as you asked to confirm it's you, to "
                       f"act on a recovery of admin access in {branding.name(archive.club)}. If that was you, open this link in the "
                       f"same browser within 5 minutes:\n\n{url}\n\nIf it wasn't you, don't open it, and sign out your other "
                       f"sessions on your profile page.\n\n{archive.club.sign_off}\n{branding.name(archive.club)}")
    return RedirectResponse("/recover/confirm?sent=1", status_code=303)


@app.get("/recover/confirm/link")
def recover_confirm_link(request: Request, t: str = "", mid: str = Depends(real_me)):
    if not authn.use_step_up_link(t, mid, "recover-email"):  # an admin-mode link doesn't work here, nor the other way
        return RedirectResponse("/recover/confirm?error=" + quote("That link has expired or was already used."), status_code=303)
    _recover_mark(request)
    return RedirectResponse("/recover", status_code=303)


@app.post("/admin/security/admins/lift")
def admins_lift(request: Request, member: str = Form("")):
    """Lift a suspension from a recovery: another admin, in admin mode (a suspended admin isn't one)."""
    _security_admin(request)
    club = archive.club
    if member not in club.suspended:
        raise HTTPException(400)
    before = club.all_admins
    with recovery.locked():
        club.save_suspended(club.suspended - {member})
    _admin_log(request, admin_unsuspended=member)
    _tell_admins(request, before, f"{club.name(member)}'s admin suspension was lifted",
                 f"{club.name(request.state.real_member)} lifted the suspension of {club.name(member)} as an admin.")
    return RedirectResponse("/admin/security/admins?note=" + quote(f"{club.name(member)} is an admin again."), status_code=303)


# ---------------- updating the app (admins, admin mode) ----------------

@app.get("/admin/updates", response_class=HTMLResponse)
def admin_updates(request: Request, error: str = "", note: str = "", mid: str = Depends(real_me)):
    _admin(mid)
    if not admin_mode(request):
        return RedirectResponse("/admin/confirm?next=/admin/updates", status_code=303)
    return page(request, "updates.html", running=updates.running(), rel=updates.latest(), st=updates.status(),
                newer=updates.available(), error=error, note=note, auto=updates.auto_settings(), source=updates.source(), stage=updates.STAGE,
                backup_ready=len(os.environ.get("CLUB_MINUTES_BACKUP_PASSPHRASE", "")) >= 12)


@app.post("/admin/updates/check")
def admin_updates_check(request: Request, mid: str = Depends(real_me)):
    _admin(mid)
    rel = updates.latest(force=True)
    msg = "Couldn't reach GitHub." if rel is None else (
        ("A newer commit on the next branch is available." if rel["version"] == "next" else f"Version {rel['version']} is available.")
        if updates.available() else "You're up to date.")
    return RedirectResponse("/admin/updates?note=" + quote(msg), status_code=303)


@app.post("/admin/updates/run")
def admin_updates_run(request: Request, target: str = Form(""), notes_done: int = Form(0), backup_first: int = Form(0),
                      mid: str = Depends(real_me)):
    _admin(mid)
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")
    if backup_first:  # a way back if the update goes wrong; a few seconds at our size
        st = backup.run(archive.club, base_url(request))
        if not st["ok"]:
            return RedirectResponse("/admin/updates?error=" + quote(f"The backup before the update failed, so the update "
                                                                   f"didn't start: {st['error']}"), status_code=303)
        _admin_log(request, backup="before the update")
    try:
        updates.request(mid, target, bool(notes_done))
    except ValueError as e:
        return RedirectResponse("/admin/updates?error=" + quote(str(e)), status_code=303)
    _admin_log(request, update_requested=target)
    _log.info("update to %s requested by %s", one_line(target), one_line(mid))
    return RedirectResponse("/admin/updates?note=" + quote("Update started. The app restarts in a minute or two; "
                                                           "this page shows the result when it's done."), status_code=303)


@app.post("/admin/updates/auto")
def admin_updates_auto(request: Request, on: int = Form(0), hour: str = Form(""), mid: str = Depends(real_me)):
    _admin(mid)
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")
    if on and len(os.environ.get("CLUB_MINUTES_BACKUP_PASSPHRASE", "")) < 12:
        return RedirectResponse("/admin/updates?error=" + quote("Set up backups first (a passphrase): every automatic "
                                                               "update starts with one."), status_code=303)
    updates.set_auto(bool(on), num(hour))
    _admin_log(request, auto_update=bool(on))
    st = updates.auto_settings()
    return RedirectResponse("/admin/updates?note=" + quote(f"Automatic updates are on, nightly at {st['hour']}:30." if on
                                                           else "Automatic updates are off."), status_code=303)


@app.post("/admin/updates/from")
def admin_updates_from(request: Request, source: str = Form(""), mid: str = Depends(real_me)):
    _admin(mid)
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")
    try:
        updates.set_source(source)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    updates.latest(force=True)
    _admin_log(request, update_from=source)
    return RedirectResponse("/admin/updates?note=" + quote("Saved."), status_code=303)


@app.post("/admin/updates/cancel")
def admin_updates_cancel(request: Request, mid: str = Depends(real_me)):
    _admin(mid)
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")
    updates.cancel()
    _admin_log(request, update_cancelled=True)
    return RedirectResponse("/admin/updates?note=" + quote("Request withdrawn."), status_code=303)


def test_server() -> bool:
    """Stage or a preview: test copies, where an admin may act as a member (their email only ever reaches the admin)."""
    return bool(STAGE or PREVIEW)


@app.post("/admin/view-as")
def admin_view_as(request: Request, member: str = Form(""), next: str = Form("/"), act: str = Form(""),
                  mid: str = Depends(real_me)):
    """Start (member=id) or stop (member empty) viewing the app as another member, and on a test server act=1 to
    make changes as them. Admin mode only; logged."""
    _admin(mid)
    if not authn.admin_until(_session_token(request)):
        raise HTTPException(403, "Turn on admin mode first.")
    if member and (member not in archive.club.members or member == mid):
        raise HTTPException(404)
    if act and not test_server():
        raise HTTPException(403, "Acting as a member is for a staging server or a preview only.")
    acts = bool(act and member)
    authn.set_view_as(_session_token(request), member or None, acts)
    _admin_log(request, view_as=member or None, **({"acts": True} if acts else {}))
    _log.info("%s %s", one_line(mid), one_line(f"{'acting' if acts else 'viewing'} as {member}" if member
                                               else "stopped viewing as another member"))
    return RedirectResponse(_safe_next(next), status_code=303)


# ---------------- profile (own contact details and sharing) ----------------

def clean_address(text: str) -> str:
    """Keep the member's line breaks (the sheet stores addresses on several lines); tidy spaces and blank lines."""
    lines = [" ".join(line.split()) for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line)[:200]


@app.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, saved: int = 0, email_sent: str = "", error: str = "", photo: int = 0,
                 mid: str = Depends(me)):
    return page(request, "profile.html", m=archive.club.members[mid], shareable=SHAREABLE,
                saved=saved, email_sent=email_sent, error=error, photo=photo, application=_application_of(mid))


@app.get("/profile/email", response_class=HTMLResponse)
def email_prefs_page(request: Request, saved: int = 0, mid: str = Depends(me)):
    kinds = {k: v for k, v in prefs.KINDS.items() if (k != "roster" or mid in archive.club.secretaries)
             and (k != "chowlist" or archive.club.has("chow"))}
    return page(request, "email_prefs.html", p=prefs.get(mid), kinds=kinds,
                help={k: v.format(chow="whether you're bringing chow, " if archive.club.has("chow") else "") for k, v in prefs.HELP.items()}, chow_days=prefs.CHOW_DAYS,
                m=archive.club.members[mid], saved=saved)


@app.post("/profile/email")
async def email_prefs_save(request: Request, mid: str = Depends(me)):
    form = await request.form()
    days = form.getlist("chow_days") if archive.club.has("chow") else prefs.get(mid)["chow_days"]  # kept while chow is off
    prefs.save(mid, {**{k: form.get(k) for k in prefs.KINDS}, "chow_days": days})
    return RedirectResponse("/profile/email?saved=1", status_code=303)


@app.get("/profile/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: int = 0, mid: str = Depends(me)):
    return page(request, "settings.html", s=prefs.settings(mid), options=prefs.SETTINGS, saved=saved)


@app.post("/profile/settings")
async def settings_save(request: Request, mid: str = Depends(me)):
    form = await request.form()
    prefs.save_settings(mid, {k: form.get(k) for k in prefs.SETTINGS})
    return RedirectResponse("/profile/settings?saved=1", status_code=303)


@app.post("/profile/photo")
async def profile_photo(request: Request, mid: str = Depends(me)):
    """Upload (or replace) your own profile picture."""
    form = await request.form()
    f = form.get("photo")
    data = await f.read(limits.max_upload() + 1) if f is not None and hasattr(f, "read") else b""
    try:
        await run_in_threadpool(avatars.save, mid, data)
    except ValueError as e:
        return RedirectResponse("/profile?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/profile?photo=1", status_code=303)


@app.post("/profile/photo/remove")
def profile_photo_remove(mid: str = Depends(me)):
    avatars.remove(mid)
    return RedirectResponse("/profile", status_code=303)


@app.post("/members/{who}/photo/remove")
def member_photo_remove(request: Request, who: str, mid: str = Depends(moderator)):
    """Officers (and admins in admin mode) can take down someone's picture."""
    who = _member_or_404(who)
    if avatars.remove(who):
        _log.info("%s removed the profile picture of %s", one_line(mid), one_line(who))
    return RedirectResponse(archive.club.member_url(who), status_code=303)


@app.get("/avatars/{name}")
def avatar_file(name: str, mid: str = Depends(me)):
    """Pictures are for signed-in members only; the address changes with the picture, so cache it."""
    who = name.rsplit(".", 1)[0]
    f = avatars.path(who) if who in archive.club.members else None
    if not f or not f.exists():
        raise HTTPException(404)
    return FileResponse(f, media_type="image/png" if f.suffix == ".png" else "image/jpeg",
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})


@app.post("/profile")
async def profile_save(request: Request, background: BackgroundTasks, mid: str = Depends(me)):
    form = await request.form()
    m = archive.club.members[mid]
    address = clean_address(form.get("address", ""))
    if address == clean_address(m.address or ""):  # untouched: don't rewrite the sheet over spacing
        address = m.address or ""
    try:
        bm, bd = int(form.get("bmonth") or 0), int(form.get("bday") or 0)
        if bd and not bm:
            raise ValueError
        birthday = f"{bm:02d}-{bd:02d}" if bm and bd and dt.date(2000, bm, bd) else f"{bm:02d}" if bm and dt.date(2000, bm, 1) else ""
    except ValueError:
        return RedirectResponse("/profile?error=" + quote("That birthday isn't a real date. Pick a month, or a month and a day."), status_code=303)
    new = {"phone": form.get("phone", "").strip()[:40], "address": address, "birthday": birthday,
           "share": ", ".join(f for f in SHAREABLE if f in form.getlist("share"))}
    try:
        await run_in_threadpool(profile.change, archive.club, mid, new, by=mid, url=base_url(request))
    except SheetError as e:
        return RedirectResponse("/profile?error=" + quote(str(e)), status_code=303)
    email = form.get("email", "").strip()
    if email and email.lower() != (m.email or "").lower():
        err = await run_in_threadpool(authn.start_email_change, mid, email, base_url(request, to_self=True), later=background.add_task)
        if err:
            return RedirectResponse("/profile?saved=1&error=" + quote(err), status_code=303)
        return RedirectResponse("/profile?saved=1&email_sent=" + quote(email), status_code=303)
    return RedirectResponse("/profile?saved=1", status_code=303)


@app.get("/email/confirm", response_class=HTMLResponse)
def email_confirm_page(request: Request, t: str = ""):
    """A new address's confirmation link (the member's own change, or a roster keeper's). Signed in or not: the link
    proves the address. A button, so a mail scanner opening the link changes nothing."""
    got = authn.email_change(t)
    return page(request, "email_confirm.html", t=t if got else "", email=got[1] if got else "",
                error="" if got else "That confirmation link is invalid or expired.")


@app.post("/email/confirm")
def email_confirm(request: Request, t: str = Form("")):
    got = authn.email_change(t)
    if not got or got[0] not in archive.club.members:
        return page(request, "email_confirm.html", t="", error="That confirmation link is invalid or expired.")
    mid, email, by = got
    other = authn.member_by_email(email)
    err = ("Another member uses that address now." if other and other != mid else
           None if by == mid or archive.club.is_admin(by) else why_not_change(archive.club, by, mid, "emails", "email"))
    if err:  # things changed since it was asked for
        return page(request, "email_confirm.html", t="", error=f"{err} Nothing was changed.")
    try:
        profile.change(archive.club, mid, {"email": email}, by=by, url=base_url(request))
    except (ValueError, SheetError) as e:
        return page(request, "email_confirm.html", t="", error=str(e))
    authn.use_email_change(t)
    authn.end_all_sessions(mid)  # a session from before the change doesn't carry on
    return RedirectResponse("/login?note=email", status_code=303)


def roster_keeper(request: Request) -> str:
    """Adding members: the offices in roster_keepers (Secretary and Treasurer by default), or admin mode."""
    if not (archive.club.keeps_roster(request.state.member) or admin_mode(request)):
        raise HTTPException(403, "Only the Secretary or Treasurer can add members.")
    return request.state.member


@app.get("/roster/add", response_class=HTMLResponse)
def roster_add_form(request: Request, guest: str = "", application: str = "", error: str = "", mid: str = Depends(roster_keeper)):
    ready = membership.ready_guests(archive.guests(), int(archive.club.info.get("invite_after_visits", 3)))
    g = next((x for x in ready if x["name"] == guest), None)
    first, last = membership.split_name(g["name"]) if g else ("", "")
    f = {"first": first, "last": last, "callsign": (g or {}).get("callsign") or ""}
    if a := next((x for x in applications.load()["items"] if x["id"] == application and x["state"] == "candidate" and x["club"].get("voted")), None):
        f = applications.prefill(a) | {"application": a["id"], **({"share": a["form"]["share"]} if "share" in a["form"] else {})}  # what they wrote, so nothing is typed twice
    return page(request, "roster_add.html", ready=ready, guest=g, f=f, error=error, classes=archive.club.license_classes,
                today=dt.date.today().isoformat(), invite_after=archive.club.info.get("invite_after_visits", 3))


@app.post("/roster/add", response_class=HTMLResponse)
async def roster_add(request: Request, mid: str = Depends(roster_keeper)):
    form = dict(await request.form())
    a = next((x for x in applications.load()["items"] if x["id"] == form.get("application") and x["state"] == "candidate" and x["club"].get("voted")), None)
    if not a:
        form.pop("application", None)  # only a candidate the club voted in is added from an application
    chose = {"share": a["form"]["share"]} if a and "share" in a["form"] else {}  # their own choices, never what's posted here
    form.pop("share", None)
    try:
        new = await run_in_threadpool(membership.add_member, archive.club, form, mid, url=base_url(request), admin_ok=admin_mode(request), **chose)
    except (ValueError, SheetError) as e:
        ready = membership.ready_guests(archive.guests(), int(archive.club.info.get("invite_after_visits", 3)))
        return page(request, "roster_add.html", ready=ready, guest=None, f=form | chose, error=str(e),
                    classes=archive.club.license_classes, today=dt.date.today().isoformat(),
                    invite_after=archive.club.info.get("invite_after_visits", 3))
    if form.get("application"):
        applications.became_member(str(form["application"]), new)
    return RedirectResponse(f"{archive.club.member_url(new)}?added=1", status_code=303)


# ---------------- offices: who holds each, who held them when, and changing a holder ----------------

def office_admin(request: Request) -> str:
    """Changing offices: admins, in admin mode."""
    if not admin_mode(request):
        raise HTTPException(403, "Only an admin, in admin mode, can change who holds an office.")
    return request.state.member


@app.get("/offices", response_class=HTMLResponse)
def offices_page(request: Request, error: str = "", note: str = "", mid: str = Depends(me)):
    club = archive.club
    rows = [{**o, "holders": offices.holders(club, o["title"]), "terms": offices.terms(club, o["title"])}
            for o in offices.offices(club)]
    members = sorted((m for m in club.members.values() if m.status.lower() not in ("inactive", "silent key")),
                     key=lambda m: (m.last, m.first))
    return page(request, "offices.html", rows=rows, members=members, error=error, note=note,
                can_change=admin_mode(request), today=dt.date.today().isoformat())


def _office_change(request: Request, fn, note: str):
    try:
        fn()
    except (ValueError, SheetError) as e:
        return RedirectResponse("/offices?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/offices?note=" + quote(note), status_code=303)


@app.post("/offices/change")
def offices_change(request: Request, title: str = Form(...), out: str = Form(""), new: str = Form(""),
                   date: str = Form(""), mid: str = Depends(office_admin)):
    """Hand an office over (after an election), fill a vacancy, or record a resignation."""
    def run():
        offices.change(archive.club, title, out or None, owner_id(new), date, mid, url=base_url(request))
        _admin_log(request, office=title, left=out or None, took=owner_id(new), date=date)
    return _office_change(request, run, f"{title} updated.")


@app.post("/offices/term")
def offices_term(request: Request, title: str = Form(...), member: str = Form(...), start: str = Form(""),
                 end: str = Form(""), mid: str = Depends(office_admin)):
    """A past term, from before the app kept the history."""
    def run():
        offices.record_term(archive.club, title, owner_id(member) or "", start, end, mid)
        _admin_log(request, office=title, past_term=owner_id(member), date=f"{start}..{end}")
    return _office_change(request, run, "Past term recorded.")


@app.get("/roster/changes", response_class=HTMLResponse)
def roster_changes(request: Request, error: str = "", mid: str = Depends(officer)):
    return page(request, "changes.html", changes=profile.history(), labels=profile.LABELS, error=error)


@app.post("/roster/changes/{cid}/undo")
def roster_change_undo(request: Request, cid: str, mid: str = Depends(officer)):
    try:
        profile.undo(archive.club, cid, by=mid, url=base_url(request))
    except (ValueError, SheetError) as e:
        return RedirectResponse("/roster/changes?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/roster/changes", status_code=303)


@app.post("/account/passkeys/{pid}/rename")
def rename_passkey(pid: str, label: str = Form(""), mid: str = Depends(me)):
    authn.rename_passkey(mid, pid, label)
    return RedirectResponse("/account", status_code=303)


@app.post("/account/passkeys/{pid}/remove")
def remove_passkey(pid: str, mid: str = Depends(me)):
    authn.remove_passkey(mid, pid)
    return RedirectResponse("/account", status_code=303)


@app.post("/account/sessions/end-all")
def end_all_sessions(mid: str = Depends(me)):
    authn.end_all_sessions(mid)
    return RedirectResponse("/login", status_code=303)


@app.post("/auth/passkey/register/options")
def passkey_register_options(request: Request, mid: str = Depends(me)):
    cid, options = authn.registration_options(mid, our_name(request))
    response = Response(options, media_type="application/json")
    response.set_cookie(CHALLENGE_COOKIE, cid, max_age=300, httponly=True, samesite="strict", secure=True)
    return response


@app.post("/auth/passkey/register/verify")
async def passkey_register_verify(request: Request, mid: str = Depends(me)):
    body = await _json(request)
    try:
        authn.register(mid, request.cookies.get(CHALLENGE_COOKIE), body["credential"], body.get("label", ""), our_name(request))
    except Exception as e:  # verification errors come from several exception types  # noqa: BLE001
        raise HTTPException(400, f"Couldn't add the passkey: {e}")
    return passkey_here(request, JSONResponse({"ok": True}), mid)


@app.post("/auth/passkey/login/options")
def passkey_login_options(request: Request):
    cid, options = authn.authentication_options(our_name(request))
    response = Response(options, media_type="application/json")
    response.set_cookie(CHALLENGE_COOKIE, cid, max_age=300, httponly=True, samesite="strict", secure=True)
    return response


@app.post("/auth/passkey/login/verify")
async def passkey_login_verify(request: Request):
    body = await _json(request)
    try:
        member = authn.authenticate(request.cookies.get(CHALLENGE_COOKIE), body["credential"], rp_id=our_name(request))
    except Exception as e:  # noqa: BLE001
        authn.event("passkey_expired" if isinstance(e, authmod.ChallengeExpired) else "passkey_failed", client_ip(request),
                    detail=str(e)[:120], agent=request.headers.get("user-agent", ""))
        raise HTTPException(400, str(e))
    if not authn.is_active(member):
        raise HTTPException(403, "Your roster entry isn't active.")
    return passkey_here(request, start_session(request, JSONResponse({"ok": True, "next": _safe_next(body.get("next", "/"))}), member, "passkey"), member)


# ---------------- archive ----------------

PER_OPTIONS = (10, 25, 50, 0)  # list page sizes; 0 = all


def paginate(items: list, p: str, per: str, default: int = 25) -> dict:
    """One page of a long list. p and per come from the query string as text (junk falls back to defaults)."""
    n = num(per) if num(per) in PER_OPTIONS else default
    size = n or max(len(items), 1)
    pages = max(1, -(-len(items) // size))
    p = min(max(num(p) or 1, 1), pages)
    rows = items[(p - 1) * size:p * size]
    return {"rows": rows, "p": p, "pages": pages, "per": n, "options": PER_OPTIONS, "total": len(items),
            "first": (p - 1) * size + 1 if rows else 0, "last": (p - 1) * size + len(rows)}


def years() -> list[int]:
    """Years with minutes, and always this year (the default period, even before its first meeting)."""
    return sorted({m.date.year for m in archive.meetings} | {dt.date.today().year}, reverse=True)


def by_period(period: str) -> tuple[list, str, str]:
    """Meetings for a period choice: this year (default), 6m, 12m, all, or a year. -> (meetings, period, label)."""
    today = dt.date.today()
    if period in ("6m", "12m"):
        cutoff = today - dt.timedelta(days=182 if period == "6m" else 365)
        label = "in the last 6 months" if period == "6m" else "in the last 12 months"
        return [m for m in archive.meetings if m.date > cutoff], period, label
    if period == "all":
        return list(archive.meetings), "all", "on record"
    year = num(period) or today.year
    return [m for m in archive.meetings if m.date.year == year], str(year), f"in {year}"


@app.get("/", response_class=HTMLResponse)
def home(request: Request, error: str = "", mid: str = Depends(me)):
    """What's next for this member: the next meeting, their chow night, their business items, the latest minutes."""
    if request.url.query and set(request.query_params) - {"error"}:  # old bookmarks of the archive (/?period=...)
        return RedirectResponse(f"/minutes?{request.url.query}", status_code=301)
    club, today = archive.club, dt.date.today()
    nights = upcoming_meetings(1)
    s = chow.load() if club.has("chow") else {"swaps": []}
    upcoming = chow.upcoming(s, n=60) if club.has("chow") else []
    latest = next((m for m in archive.meetings if m.status != "draft"), None)  # newest first
    items = [business.view(club, x, today.isoformat()) for x in business.load()["items"]
             if x["status"] == "open" and x.get("owner") == mid]
    # the calendar's next two weeks, without what Home already shows (chow nights; the weekly meeting the app makes up)
    coming, _ = calview.entries(club, archive, mid, today, today + dt.timedelta(days=13))
    coming = [e for e in coming if e.kind != "chow"][:8]
    # Upcoming Events the minutes give without a date (all of them before events had dates) still show, as written
    undated = [richtext.title(i.text) for i in (latest.items("Upcoming Events") if latest else []) if not i.when]
    return page(request, "home.html", dues=treasurer.standing(club, ts, mid) if treasurer.members_see(ts := treasurer.load()) else None, certificate_note=treasurer.certificate_note(club), money=treasurer.money, next_meeting=nights[0] if nights else None, chow_next=next((x for d, x in upcoming if nights and d == nights[0].isoformat()), None),  # that night's chow only
                my_chow=next(((d, x) for d, x in upcoming if x.get("member") == mid and x.get("status") != "none"), None),
                swaps=[r for r in s["swaps"] if r["status"] == "pending" and r["with"] == mid],
                sponsoring=applications.to_answer(applications.load()["items"], mid),
                items=sorted(items, key=lambda x: x["due"] or "9999"), latest=latest, coming=coming, undated=undated,
                today=today, no_nights=can_lead_now(request) and not meetings.has_nights(club), teams=next((ln for ln in club.links if (ln.get("icon") or link_icon(ln.get("url", ""))) == "video"), None),  # Teams, Zoom, Meet…
                fmt=lambda d: show_date(d, "day"), error=error)


@app.get("/minutes", response_class=HTMLResponse)
def index(request: Request, period: str = "", p: str = Query("1", alias="page"), per: str = ""):
    """Meetings newest first, a page at a time, for a period (this year by default)."""
    ms, period, label = by_period(period)
    return page(request, "index.html", pg=paginate(ms, p, per), years=years(), period=period, label=label)


def _version(request: Request, slug: str, v: str):
    """The minutes, or with ?v=1 an earlier version of them (404 for any other v, and for one a correction ticked
    "This removes private details" replaced, unless you may correct these minutes)."""
    m = get_meeting(slug)
    if not v:
        return m
    old = corrections.load_version(archive, slug, num(v) or 0)
    if not old or corrections.hidden_version(m, old.version) and not _may_see_hidden(request, m):
        raise HTTPException(404, "No such version of these minutes")
    return old


@app.post("/meetings/{slug}/send-now")
async def send_now(request: Request, slug: str):
    """Send it now: a minutes or corrected-minutes email that failed or never went (still once each)."""
    m, mid = get_meeting(slug), request.state.member
    if not (mid and archive.club.may(mid, "lead") or corrections.may_correct(archive.club, m, mid, admin_mode(request))):
        raise HTTPException(403, "Only a meeting leader, a Minutes editor or an admin can send the minutes.")
    n = await run_in_threadpool(corrections.retry_pending, archive, render_pdf, slug)  # the button's own rule: failed, or 10 minutes gone
    result = "failed" if console.unsent(archive, slug) else "sent" if n else "waiting"
    return RedirectResponse(f"/meetings/{m.slug}?sent={result}", status_code=303)  # m.slug: the archive's


SENT_NOTES = {"sent": ("ok", "Sent to members."),  # codes, never text from the link
              "failed": ("warn", "Tried again just now, and it didn't go out. An admin can see why on the Email log."),
              "waiting": ("warn", "Nothing was sent: it may still be going out. Try again in a few minutes.")}


def _may_see_hidden(request: Request, m) -> bool:
    return corrections.may_correct(archive.club, m, request.state.member, admin_mode(request))


def _original_hidden(request: Request, m) -> bool:
    """The imported PDF is version 1's source: hidden whenever version 1 is."""
    return corrections.hidden_version(m, 1) and not _may_see_hidden(request, m)


@app.get("/meetings/{slug}", response_class=HTMLResponse)
def view(request: Request, slug: str, v: str = "", sent: str = "", check: str = ""):
    current, m = get_meeting(slug), _version(request, slug, v)
    has_original = (bool(m.source) and (archive.root / slug / "original.pdf").exists()  # only minutes imported from before the app
                    and not _original_hidden(request, current))
    can_correct = corrections.may_correct(archive.club, current, request.state.member, admin_mode(request))
    to_check = business.from_meeting(business.load(), current.slug) if check and can_correct else []
    return page(request, "meeting.html", m=m, current=current, has_original=has_original, to_check=to_check,
                emailed=console.email_status(archive, slug), unsent=console.unsent(archive, slug), sent_note=SENT_NOTES.get(sent),
                notice=console.email_status(archive, slug, f"emailed.v{current.version}.json") if current.version > 1 else None,
                can_correct=can_correct,
                prev_hidden=m.version > 1 and corrections.hidden_version(current, m.version - 1) and not _may_see_hidden(request, current))


def _corrector(request: Request, slug: str):
    m = get_meeting(slug)
    if m.status == "draft":
        raise HTTPException(409, "These minutes are still open in the console.")
    if not corrections.may_correct(archive.club, m, request.state.member, admin_mode(request)):
        raise HTTPException(403, "Only the meeting's leader or recorder, a board member, or an admin can correct these minutes.")
    return m


@app.get("/meetings/{slug}/correct", response_class=HTMLResponse)
def correct_page(request: Request, slug: str, error: str = ""):
    return _correct_page(request, slug, error)


def _correct_page(request: Request, slug: str, error: str = "", posted: dict | None = None):
    m = _corrector(request, slug)
    sections = m.section_order(archive.club.sections())
    extra = {}  # rows added in the browser before a preview: shown again on Back to editing
    if posted:
        extra = {"g": [i for i in corrections._posted(posted, r"g(\d+)-name") if i >= len(m.guests)]}
        extra |= {f"s{n}": [j for j in corrections._posted(posted, rf"s{n}-(\d+)") if j >= len(m.items(sec))]
                  for n, sec in enumerate(sections)}
    return page(request, "correct.html", m=m, error=error, attendance=corrections.attendance_rows(archive, m),
                sections=sections, reason_max=corrections.REASON_MAX, posted=posted, extra=extra)


@app.post("/meetings/{slug}/correct/edit", response_class=HTMLResponse)
async def correct_back(request: Request, slug: str):
    """Back to editing from the preview: the edit page again, filled in from what was sent (no history.back(), which
    some browsers answer by asking to resend the form or by dropping the rows added)."""
    form = await request.form()
    return _correct_page(request, slug, posted={k: v for k, v in form.multi_items() if isinstance(v, str)})


@app.post("/meetings/{slug}/correct/preview", response_class=HTMLResponse)
async def correct_preview(request: Request, slug: str):
    """The changes side by side before saving; Save sends the same fields on to /correct."""
    m = _corrector(request, slug)
    form = await request.form()
    return page(request, "correct_preview.html", m=m, words=corrections.words, rows=corrections.diff(m, corrections.from_form(archive, m, form), archive.club),
                fields=[(k, v) for k, v in form.multi_items() if isinstance(v, str)],
                reason=" ".join(str(form.get("reason") or "").split()), notice=bool(form.get("notice")), private=bool(form.get("private")))


@app.post("/meetings/{slug}/correct")
async def correct_save(request: Request, background: BackgroundTasks, slug: str):
    m = _corrector(request, slug)
    form = await request.form()
    new = corrections.from_form(archive, m, form)
    private = bool(form.get("private"))
    what = corrections.changes(m, new, archive.club, private)
    pics = lambda x: {p for v in x.sections.values() for i in v for p in i.pictures}
    removed = list(pics(m) - pics(new))
    notice = bool(form.get("notice"))
    if notice:  # first: a crash after the save leaves a note, so the daily job sends the notice
        console.mark_pending(archive, slug, f"emailed.v{m.version + 1}.json", f"{base_url(request)}/meetings/{slug}", what)
    try:
        m = await run_in_threadpool(corrections.correct, archive, slug, request.state.member, str(form.get("reason") or ""),
                                    num(str(form.get("version") or "")) or 0, new, notice, private)  # file writes and a reload: off the event loop
    except ValueError as e:
        if notice and archive.by_slug[slug].version == m.version:  # nothing saved: no notice to send
            (archive.root / slug / f"emailed.v{m.version + 1}.json.pending").unlink(missing_ok=True)
        return RedirectResponse(f"/meetings/{m.slug}/correct?error=" + quote(str(e)), status_code=303)  # m.slug: the archive's
    if private:  # the hidden earlier version no longer holds on to the pictures the correction took out
        await run_in_threadpool(_prune_pictures, removed)
    _admin_log(request, corrected=f"{slug} v{m.version}", reason=m.corrected["reason"], notice=notice, private=private)
    background.add_task(keep_pdf, slug)
    if notice:
        background.add_task(corrections.email_notice, archive, slug, what, lambda: render_pdf(archive.by_slug[slug]),
                            f"{base_url(request)}/meetings/{slug}")
    return RedirectResponse(f"/meetings/{m.slug}" + ("?check=business" if private else ""), status_code=303)


@app.post("/meetings/{slug}/reviewed")
def mark_reviewed(request: Request, slug: str):
    m = _corrector(request, slug)
    try:
        corrections.mark_reviewed(archive, slug, request.state.member)
    except ValueError as e:
        raise HTTPException(409, str(e))
    _admin_log(request, reviewed=slug)
    return RedirectResponse(f"/meetings/{m.slug}", status_code=303)


def html_to_pdf(template: str, **ctx) -> bytes:
    try:
        from weasyprint import HTML
    except OSError as e:  # missing system libraries (pango)
        raise HTTPException(503, f"PDF rendering unavailable on this server: {e}")
    html = templates.get_template(template).render(club=archive.club, pdf=True, **ctx)
    return HTML(string=html, base_url=str(HERE)).write_pdf()


def render_pdf(m) -> tuple[str, bytes]:
    """(file name, PDF bytes) for submitted minutes: 15-oct-26-minutes.pdf, or -v2.pdf for a corrected version."""
    try:
        return pdfmod.kept(archive, m, authn.rp_id)
    except OSError as e:  # missing system libraries (pango)
        raise HTTPException(503, f"PDF rendering unavailable on this server: {e}")


@app.get("/meetings/{slug}/minutes.pdf")
def pdf(request: Request, slug: str, v: str = ""):
    m = _version(request, slug, v)
    if m.status == "draft":
        raise HTTPException(409, "This meeting is still in progress; the PDF is available once the minutes are submitted.")
    fname, data = render_pdf(m)
    # octet-stream, not application/pdf: iPhone Safari opened a PDF in the tab even as an attachment
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.get("/meetings/{slug}/original.pdf")
def original(request: Request, slug: str):
    m = get_meeting(slug)  # only a real meeting's folder: no "..", nothing else in the data folder
    p = archive.root / slug / "original.pdf"
    if not p.exists() or _original_hidden(request, m):
        raise HTTPException(404)
    name = f"{m.date.day}-{m.date:%b}-{m.date:%y}-minutes-original.pdf".lower()  # beside corrections.pdf_name's 12-mar-26-minutes.pdf
    return FileResponse(p, media_type="application/octet-stream", filename=name)  # a download, as minutes.pdf: the button says Download


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", kind: str = "all", p: str = Query("1", alias="page"), per: str = ""):
    """One search box; results by kind. All: the first few of each kind; a kind's tab: all of them, a page at a time."""
    minutes = archive.search(q, limit=1000) if q else []
    for r in minutes:
        r["date"] = archive.by_slug[r["slug"]].date
    found = {**_search_lists(q), "calendar": _search_calendar(q), "minutes": minutes,
             "help": [{"guide": g, "label": t, "heading": h, "id": i} for g, t in guides_for(request).items()
                      for h, i, body in guide_sections(g) if q.split() and _has(q, h, body)]}
    kind = kind if kind in SEARCH_KINDS and (kind != "nights" or archive.club.has("chow")) else "all"
    return page(request, "search.html", q=q, kind=kind, found=found, kinds=SEARCH_KINDS,
                pg=paginate(found[kind], p, per) if kind != "all" else None)


SEARCH_KINDS = {"members": "Members", "guests": "Guests", "items": "Business", "nights": "Chow", "calendar": "Calendar", "minutes": "Minutes", "help": "Help"}


def _has(q: str, *texts) -> bool:
    """Every word of q (or another spelling of a member's name, from the roster) is in one of the texts (any case)."""
    text, names = " ".join(t or "" for t in texts).lower(), spellings(archive.club)
    return all(w in text or any(re.search(rf"\b{re.escape(v)}\b", text) for v in names.get(w, set()) - {w})
               for w in q.lower().split()[:SEARCH_WORDS])  # other spellings as whole words: "al" isn't in "also"


def _search_lists(q: str) -> dict:
    """Members (name, callsign), guests not yet members, business items (text, owner) and upcoming chow nights
    (who's bringing it) that match q. Only what the roster, Guests, Business and Chow pages already show every member."""
    if not q.split():
        return {"members": [], "guests": [], "items": [], "nights": []}
    club = archive.club
    gone = ("inactive", "silent key")
    members = sorted((m for m in club.members.values() if _has(q, m.name, m.short, m.callsign if club.ham else "", *m.aliases)),
                     key=lambda m: (m.status.lower() in gone, m.last, m.first))
    guests = [g for g in archive.guests() if not g["member"] and _has(q, g["name"], g["callsign"] if club.ham else "")]
    items = [business.view(club, x, dt.date.today().isoformat()) for x in console.business_state(archive)["items"]]
    items = sorted((x for x in items if _has(q, x["text"], x["owner_name"])), key=lambda x: (x["status"] != "open", x["opened"]))
    nights = [(dt.date.fromisoformat(d), club.name(x["member"])) for d, x in chow.upcoming(chow.load(), n=60)
              if x.get("member") and x.get("status") != "none" and _has(q, club.name(x["member"]))] if club.has("chow") else []
    return {"members": members, "guests": guests, "items": items, "nights": nights}


def _search_calendar(q: str) -> list[dict]:
    """Calendar events whose title, place or notes have every word of q, each with its next date (or its last one)."""
    if not q.split():
        return []
    today, out = dt.date.today(), []
    for e in events.load():
        if _has(q, e["title"], e.get("where"), e.get("notes")):
            ahead = events.dates(e, today, today + dt.timedelta(days=400))
            out.append({"title": e["title"], "where": e.get("where", ""), "cal": events.CALS[e["cal"]],
                        "date": ahead[0] if ahead else dt.date.fromisoformat(e["start"][:10]), "repeat": events.repeat_label(e["start"], e.get("repeat"))})
    return sorted(out, key=lambda r: (r["date"] < today, abs((r["date"] - today).days)))


def _member_or_404(who: str) -> str:
    """The member id for what a /members/ address names: a callsign (current or former) or an id."""
    if (mid := archive.club.resolve(who)) is None:
        raise HTTPException(404)
    return mid


@app.get("/members/{who}", response_class=HTMLResponse)
def member(request: Request, who: str, note: str = "", error: str = ""):
    mid = _member_or_404(who)
    a = _application_of(mid) if _sees_applications(request) or mid == request.state.member else None
    m, viewer, club = archive.club.members[mid], request.state.member, archive.club
    values = {"email": (m.email, f"mailto:{m.email}"), "phone": (m.phone, f"tel:{m.phone}"),
              "address": (m.address, None), "birthday": (monthday(m.birthday), None)}
    # (field, value, link), with the value blank unless this viewer may see it (club.can_see)
    elevated = admin_mode(request)
    contact = [(f, v if v and club.can_see(viewer, mid, f, elevated) else None, href) for f, (v, href) in values.items()]
    return page(request, "member.html", note=note, error=error, application=a, lines=applications.signable(a) if a and mid != viewer and _sees_applications(request) else [], member=m, h=archive.member_history(mid), total=len(archive.meetings),
                contact=contact, is_me=viewer == mid, is_officer=privileged(request), can_moderate=moderates(request),
                can_view_as=elevated and mid != request.state.real_member, can_act_as=test_server(),
                can_edit_roster=archive.club.keeps_roster(viewer) or elevated, member_roles=archive.club.role_names(mid),
                purge_note=prefs.purge_note(mid) if (archive.club.keeps_roster(viewer) or elevated)
                and m.status.lower() in ("inactive", "silent key") else None)  # made Active again: the note goes at once


STATUSES = ("Active", "Suspended", "Inactive", "Silent Key", "Prospect")


@app.get("/members/{who}/edit", response_class=HTMLResponse)
def member_edit_page(request: Request, who: str, error: str = "", saved: int = 0, tab: str = "details", email_sent: str = "",
                     mid: str = Depends(roster_keeper)):
    """Roster keepers (and admins in admin mode) edit what the roster sheet holds about a member."""
    who = _member_or_404(who)
    m = archive.club.members[who]
    club = archive.club
    office_titles = {o["title"] for o in offices.offices(club)}
    held = [t for t in offices.titles(m.role) if t in office_titles]  # shown, changed only on the Offices page
    in_use = {t for x in club.members.values() for t in offices.titles(x.role)} - office_titles
    return page(request, "member_edit.html", member=m, error=error, saved=saved, email_sent=email_sent[:200], classes=archive.club.license_classes,
                pending=authn.pending_email_change(who),
                tab=tab if tab in EDIT_TABS and (club.ham or tab != "callsign") else "details",
                tabs={t: n for t, n in EDIT_TABS.items() if club.ham or t != "callsign"}, held=held, mine=[t for t in offices.titles(m.role) if t not in office_titles], choices=sorted(in_use, key=str.lower),
                statuses=list(STATUSES) + ([m.status] if m.status not in STATUSES else []),
                no_email=may_change(request, who, "emails", "email"), no_status=may_change(request, who, "status", "status"),
                no_callsign=may_change(request, who, "members", "callsign"),
                events=[e for e in membership.EVENTS if club.ham or e != "Callsign Change"], today=dt.date.today().isoformat(), member_roles=club.role_names(who))


@app.post("/members/{who}/edit")
async def member_edit(request: Request, background: BackgroundTasks, who: str, mid: str = Depends(roster_keeper)):
    who = _member_or_404(who)
    m, f = archive.club.members[who], await request.form()
    tab = "titles" if f.get("tab") == "titles" else "details"  # each tab saves its own fields, leaving the others as they are
    back = _edit_url(who, tab)
    if tab == "titles":
        try:
            new = {"role": member_titles(m, f)}  # roles are on Admin → Site → Roles
            await run_in_threadpool(profile.change, archive.club, who, new, by=mid, url=base_url(request), allowed=KEEPER_FIELDS)
        except (ValueError, SheetError) as e:
            return RedirectResponse(_safe_next(back + "error=" + quote(str(e))), status_code=303)
        return RedirectResponse(_safe_next(back + "saved=1"), status_code=303)
    first, last = " ".join(f.get("first", "").split()), " ".join(f.get("last", "").split())
    email, status = f.get("email", m.email or "").strip(), f.get("status") or m.status  # a field they can't change isn't sent
    new_email = email.lower() != (m.email or "").lower()
    try:
        if not first or not last or " " in first:
            raise ValueError("First and last name are both needed; put a middle name with the last name.")
        # a class typed some other way in the roster ("Extra") may stay as it is
        if archive.club.ham and f.get("license_class") not in ("", *archive.club.license_classes, m.license_class) or status not in (*STATUSES, m.status):
            raise ValueError("Pick a license class and status from the lists." if archive.club.ham else "Pick a status from the list.")
        if new_email and not valid_email(email):
            raise ValueError(f"{email} doesn't look like an email address.")
        for a in (x.strip() for x in f.get("aliases", "").split(",")):
            if CALLSIGN.match(a) and archive.club.resolve(a) not in (None, who):
                raise ValueError(f"{a.upper()} is another member's callsign: it can't be one of {m.first}'s other spellings.")
        for changed, perm, what in ((new_email, "emails", "email"), (status != m.status, "status", "status")):
            if changed and (err := may_change(request, who, perm, what)):
                raise ValueError(err)
        if status.lower() != "active" and not archive.club.active_admins - {who} and who in archive.club.active_admins:
            raise ValueError(f"{m.first} is the last active admin: add another admin first, so the club isn't locked out.")
        new = {"name": f"{first} {last}", "status": status,
               "aliases": ", ".join(a.strip() for a in f.get("aliases", "").split(",") if a.strip()),
               "phone": f.get("phone", "").strip()[:40], "address": clean_address(f.get("address", ""))}
        if archive.club.ham:  # not on the form otherwise: the roster keeps what it has
            new["license_class"] = f.get("license_class", "")
        if new["address"] == clean_address(m.address or ""):  # untouched: keep the sheet's own spacing
            new["address"] = m.address or ""
        await run_in_threadpool(profile.change, archive.club, who, new, by=mid, url=base_url(request), allowed=KEEPER_FIELDS)
        if new_email:  # waits for the new address to confirm it; the old one is told now
            if err := await run_in_threadpool(authn.start_email_change, who, email, base_url(request), mid, later=background.add_task):
                raise ValueError(err)
            return RedirectResponse(_safe_next(back + "saved=1&email_sent=" + quote(email)), status_code=303)
    except (ValueError, SheetError) as e:
        return RedirectResponse(_safe_next(back + "error=" + quote(str(e))), status_code=303)
    return RedirectResponse(_safe_next(back + "saved=1"), status_code=303)


def may_change(request: Request, who: str, perm: str, what: str) -> str | None:
    """Changing another member's email or status: the permission, and never someone who can do more than you (an
    admin, or a permission you lack). Admins in admin mode may change anyone. Returns why not, or None."""
    return None if admin_mode(request) else why_not_change(archive.club, request.state.member, who, perm, what)


def why_not_change(club, mid: str, who: str, perm: str, what: str) -> str | None:
    """may_change without admin mode: also asked again when a new email is confirmed."""
    if not club.may(mid, perm):
        return f"Your roles don't allow changing a member's {what}."
    if club.is_admin(who) and who != mid:
        return f"Only an admin, in admin mode, can change an admin's {what}."
    if club.holds_office(who) and who != mid:  # even if an admin trimmed what offices allow
        return f"Locked: {club.members[who].first} holds an office, so an admin changes their {what}."
    if more := club.perms(who) - club.perms(mid):
        return f"Locked: {club.members[who].first} can {PERMISSIONS[min(more)].split(' (')[0]}, which you can't."
    return None


def _edit_url(who: str, tab: str) -> str:
    """A member's Edit page on a tab, ready for "error=..." or "saved=1": built from the member's callsign or id as the roster has
    it, never the address typed, so a redirect only ever leads to a member's own page (and code scanning sees that)."""
    return f"{archive.club.member_url(who)}/edit?tab={tab if tab in EDIT_TABS else 'details'}&"


EDIT_TABS = {"details": "Details", "titles": "Titles", "callsign": "New callsign", "log": "Membership log"}


def member_titles(m, f) -> str:
    """The Titles a roster keeper picked (title, ticked) and added (title_new, comma-separated), with the offices the
    member holds kept as they are: offices change only on the Offices page, which records the history."""
    office_titles = {o["title"].lower(): o["title"] for o in offices.offices(archive.club)}
    held = [t for t in offices.titles(m.role) if t.lower() in office_titles]
    added = [" ".join(t.split())[:60] for t in f.get("title_new", "").split(",") if t.strip()]
    for t in added:
        if t.lower() in office_titles:
            raise ValueError(f"{office_titles[t.lower()]} is an office: change who holds it on the Offices page, which keeps its history.")
    picked = [t for t in f.getlist("title") if t.lower() not in office_titles]
    return ", ".join(dict.fromkeys(held + picked + added))  # in that order, each once


@app.post("/members/{who}/callsign")
def member_callsign(request: Request, who: str, callsign: str = Form(""), date: str = Form(""),
                    mid: str = Depends(roster_keeper)):
    """A new callsign: the roster sheet only; the member's id stays (callsign.py). Like email
    and status, never for someone who holds an office or can do more than you (an admin in admin mode may)."""
    who = _member_or_404(who)
    if not archive.club.ham:
        raise HTTPException(404)
    try:
        if err := may_change(request, who, "members", "callsign"):
            raise ValueError(err)
        callsign_mod.change(archive.club, who, callsign, date, mid, admin_ok=admin_mode(request))
        archive.reload()
    except (ValueError, SheetError) as e:
        return RedirectResponse(_safe_next(_edit_url(who, "callsign") + "error=" + quote(str(e))), status_code=303)
    if admin_mode(request):
        _admin_log(request, callsign_change=f"{who} to {callsign.strip().upper()}")
    return RedirectResponse(_safe_next(_edit_url(who, "callsign") + "saved=1"), status_code=303)


@app.post("/members/{who}/log")
def member_log_event(request: Request, who: str, event: str = Form(""), date: str = Form(""), note: str = Form(""),
                     mid: str = Depends(roster_keeper)):
    who = _member_or_404(who)
    try:
        membership.add_event(archive.club, who, event, date, note, mid)
    except (ValueError, SheetError) as e:
        return RedirectResponse(_safe_next(_edit_url(who, "log") + "error=" + quote(str(e))), status_code=303)
    return RedirectResponse(_safe_next(_edit_url(who, "log") + "saved=1"), status_code=303)


@app.get("/roster", response_class=HTMLResponse)
def roster(request: Request, status: str = "Active", p: str = Query("1", alias="page"), per: str = "", view: str = ""):
    """Everyone on the roster, as a list or as cards (remembered in a cookie); contact details are on member pages."""
    phone = "Mobi" in request.headers.get("user-agent", "")  # iPhone and Android phones say "Mobile"
    view = view if view in ("list", "cards") else request.cookies.get("roster_view", "cards" if phone else "list")
    if view not in ("list", "cards"):
        view = "list"
    def since(m):
        try:
            return dt.date.fromisoformat(m.member_since) if m.member_since else None
        except ValueError:
            return None
    gone = ("inactive", "silent key")
    ms = sorted(archive.club.members.values(), key=lambda m: (m.status.lower() in gone, m.last, m.first))
    statuses = sorted({m.status for m in ms}, key=lambda x: (x != "Active", x))
    shown = [m for m in ms if status == "all" or m.status == status]
    response = page(request, "roster.html", pg=paginate([(m, since(m)) for m in shown], p, per, 50),
                    active=sum(m.status.lower() not in gone for m in ms), statuses=statuses, status=status,
                    is_officer=privileged(request), view=view,
                    can_add=archive.club.keeps_roster(request.state.member) or admin_mode(request))
    response.set_cookie("roster_view", view, max_age=365 * 86400, samesite="lax", httponly=True)
    return response


@app.get("/bylaws", response_class=HTMLResponse)
def bylaws(request: Request):
    """The club's constitution and bylaws, from bylaws.md in the data directory (not in this public repo)."""
    return _bylaws_page(request)


def _bylaws_page(request: Request, public: bool = False) -> HTMLResponse:
    """`public`: shown to an applicant (their link), who isn't told where an admin puts the file."""
    import markdown
    p = DATA / "bylaws.md"
    html = Markup(markdown.markdown(p.read_text())) if p.exists() else None
    return page(request, "bylaws.html", html=html, public=public)


LINK_ICONS = (("teams.", "video"), ("zoom.", "video"), ("meet.", "video"), ("discord.", "chat"), ("mailto:", "mail"),
              ("tel:", "phone"), ("youtube.", "play"), ("youtu.be", "play"), ("github.", "code"), ("maps.", "map"),
              ("/maps", "map"), ("qrz.com", "antenna"), ("repeaterbook.", "antenna"), ("arrl.org", "radio"),
              ("facebook.", "users"), ("groups.io", "users"), ("amazon.", "cart"), ("forms.", "form"),
              ("/bylaws", "document"), ("docs.google.", "document"), (".pdf", "document"), ("calendar", "calendar"))


def link_icon(url: str) -> str:
    """Icon name for a club link, guessed from its address ("Auto" on the Links editor): a known site's icon,
    else a globe for a bare website address, else a chain link. A link can set `icon:` to any name in ICONS."""
    u = url.lower()
    return next((icon for key, icon in LINK_ICONS if key in u), "globe" if u.startswith("http") and u.count("/") <= 3 else "link")


templates.env.filters["link_icon"] = link_icon


def link_host(url: str) -> str:
    host = re.sub(r"^(https?://(www\.)?|mailto:|tel:)", "", url).split("/")[0]
    return "on this site" if url.startswith("/") or host.lower() in authn.names else host


def abs_url(url: str) -> str:
    """A page of this app (/bylaws) as a full address, for the minutes and their PDF, which leave the site. Kept
    relative everywhere else, so the links follow the app if its address changes (auth.rp_id in club.yaml)."""
    return f"https://{authn.rp_id}{url}" if url.startswith("/") and authn.rp_id else url


templates.env.filters["link_host"] = link_host
templates.env.filters["abs_url"] = abs_url


def _license(dist: str) -> str:
    md = metadata(dist)
    lic = md.get("License-Expression") or ""
    if not lic:
        lic = next((c.split(" :: ")[-1] for c in md.get_all("Classifier") or [] if c.startswith("License ::")), "")
    if not lic and len(md.get("License") or "") <= 40:
        lic = md.get("License") or ""
    return lic.replace(" Software License", "").replace(" License", "") or "see project"


def dependencies() -> list[dict]:
    """The app's direct dependencies, as installed: name, version, license and home page."""
    out = []
    for req in requires("club-minutes") or []:
        if "extra ==" in req:
            continue
        name = re.split(r"[\s\[<>=!~;]", req, maxsplit=1)[0]
        md = metadata(name)
        urls = dict(u.split(", ", 1) for u in md.get_all("Project-URL") or [] if ", " in u)
        home = md.get("Home-page") or urls.get("Homepage") or urls.get("Source") or next(iter(urls.values()), None)
        out.append({"name": md["Name"], "version": version(name), "license": _license(name), "url": home})
    return sorted(out, key=lambda d: d["name"].lower())


GUIDES = {"members": "Members", "officers": "Officers", "server-admin": "Server admin"}  # docs/<name>.md; not developers.md
DOCS = Path(__file__).resolve().parents[2] / "docs"
# GitHub's alert syntax ("> [!TIP]" on a blockquote's first line), so a box looks the same here and on GitHub
CALLOUTS = {"NOTE": "ℹ️ Note", "TIP": "💡 Tip", "IMPORTANT": "❗ Important", "WARNING": "⚠️ Warning", "CAUTION": "🛑 Caution"}


def guides_for(request: Request) -> dict:
    """The guides offered to this member: everyone gets the members guide, leaders, officers and admins the
    officers guide (it has admins' setup steps too), admins the server admin guide."""
    mid, admin = request.state.member, archive.club.is_admin(real_me(request))
    show = {"members": True, "officers": admin or archive.club.can_lead(mid) or privileged(request) or moderates(request), "server-admin": admin}
    return {g: t for g, t in GUIDES.items() if show[g]} | plugins.guides(archive.club)


def _guide_text(guide: str) -> str:
    text = (plugins.LOADED[guide[7:]].guide if guide.startswith("plugin-") else DOCS / f"{guide}.md").read_text()
    text = re.sub(r"\]\(([\w-]+)\.md(#[\w-]+)?\)", r"](/help/\1\2)", text)  # links between guides stay in the app
    text = text.replace("](screenshots/", "](/help/screenshots/")
    return text.replace("](../", "](https://github.com/KO4CGQ/minutes/blob/main/")  # anything else in the repo


@functools.cache
def guide_sections(guide: str) -> list[tuple[str, str, str]]:
    """(heading, its id on the page, its text) for each ## and ### section of a guide, for the search."""
    from markdown.extensions.toc import slugify, unique
    text, ids = _guide_text(guide), {slugify(t, "-") for t in re.findall(r"^# +(.+)$", _guide_text(guide), flags=re.MULTILINE)}
    parts = re.split(r"^#{2,3} +(.+)$", text, flags=re.MULTILINE)
    return [(h.strip(), unique(slugify(h.strip(), "-"), ids), body)  # the ids the page gives them, repeats included
            for h, body in zip(parts[1::2], parts[2::2], strict=True)]


@app.get("/help", response_class=HTMLResponse)
@app.get("/help/{guide}", response_class=HTMLResponse)
def help_page(request: Request, guide: str = "members"):
    """A guide from docs/, as of the running version, with its contents at the top. Open to every member (they're
    public on GitHub anyway); the tabs offer each one to whoever it's for."""
    import markdown
    if guide not in GUIDES and guide not in plugins.guides(archive.club):
        raise HTTPException(404)
    md = markdown.Markdown(extensions=["fenced_code", "tables", "toc"], extension_configs={"toc": {"toc_depth": "2-2"}})
    html = re.sub(r"<blockquote>\s*<p>\[!(\w+)\]\s*",
                  lambda m: f'<blockquote class="callout {m[1].lower()}"><p class="calloutlabel">{CALLOUTS.get(m[1], m[1].title())}</p><p>',
                  md.convert(_guide_text(guide)))
    n = itertools.count(1)

    def thumbnail(m):  # a picture as a thumbnail that opens full size in a popover (no script needed)
        i, alt, src = next(n), m[1], m[2]
        return (f'<button type="button" class="shot" popovertarget="shot{i}" aria-label="{alt}: show full size"><img alt="{alt}" src="{src}"></button>'
                f'<div popover id="shot{i}" class="modal shotbig"><button type="button" class="calclose" popovertarget="shot{i}" '
                f'popovertargetaction="hide" aria-label="Close">✕</button><img alt="{alt}" src="{src}"></div>')
    html = re.sub(r'(?:<p>)?<img alt="([^"]*)" src="([^"]*)" />(?:</p>)?', thumbnail, html)  # a popover can't sit in a <p>
    toc = "".join(f'<a href="#{t["id"]}">{t["name"]}</a>' for t in md.toc_tokens)  # names come escaped
    if toc:  # after the title and the line under it
        html = html.replace("</p>", f'</p><nav class="toc" aria-label="On this page">{toc}</nav>', 1)
    guides = guides_for(request)
    return page(request, "help.html", guide=guide, guides=guides | ({guide: GUIDES[guide]} if guide in GUIDES and guide not in guides else {}),
                html=Markup(html))


@app.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    """The privacy page; so far only its Plugins part: what the plugins that are on say they use and share, by whom it's about. Signed out: only
    what's about visitors. A plugin can't be named "plugins": this address is the app's."""
    return page(request, "privacy.html", groups=plugins.disclosure(archive.club, bool(request.state.member)), about=plugins.ABOUT)


@app.get("/help/screenshots/{name}")
def help_picture(name: str):
    stem = name.removesuffix(".png")  # letters, digits, - and _ only (no regex: nothing a long name can slow down)
    if stem == name or not 0 < len(stem) <= 80 or not stem.replace("-", "").replace("_", "").isalnum() or not stem.isascii() \
            or not (DOCS / "screenshots" / name).is_file():
        raise HTTPException(404)
    return FileResponse(DOCS / "screenshots" / name, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


def members_changelog(text: str) -> list[tuple[str, Markup]]:
    """CHANGELOG.md for About's What's new: one (version, notes) per release, newest first, without the file's own title
    and intro. Each release's "### Security" and "### For server admins" are left out: they're for
    admins, who see the whole section on Admin → Updates; a release with nothing else (a security patch) isn't listed."""
    import markdown
    out = []
    for head, _, body in (s.partition("\n") for s in text.split("\n## ")[1:]):
        body = re.sub(r"^### (?:Security|For server admins)[ \t]*\n.*?(?=^### |\Z)", "", body, flags=re.MULTILINE | re.DOTALL | re.IGNORECASE)
        if body.strip():  # an empty Unreleased, or only admin sections: not listed
            out.append((head.strip(), Markup(markdown.markdown(body))))
    return out


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    changes = (Path(__file__).resolve().parents[2] / "CHANGELOG.md")
    changelog = members_changelog(changes.read_text()) if changes.exists() else None
    return page(request, "about.html", deps=dependencies(), changelog=changelog, license=_license("club-minutes"))


@app.get("/admin/email", response_class=HTMLResponse)
def email_log(request: Request, mid: str = Depends(real_me)):
    """Admins: every email the app sent, or held back in test mode, newest first. On a preview, its outbox."""
    if not archive.club.is_admin(mid):
        raise HTTPException(404)
    if not admin_mode(request):  # bodies can hold members' contact details
        return RedirectResponse("/admin/confirm?next=/admin/email", status_code=303)
    p = DATA / ("preview-outbox.jsonl" if PREVIEW else "email-log.jsonl")
    mail = authmod.read_log(p)[::-1][:300]
    return page(request, "outbox.html", mail=mail, test_mode=archive.club.email_only_to() is not None)


# ---------------- security (admins, in admin mode) ----------------

def device(agent: str | None) -> str:
    """'Chrome on Windows' from a browser's user-agent string, for the Security page."""
    a = agent or ""
    os_ = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
                               ("Mac OS", "Mac"), ("CrOS", "Chromebook"), ("Linux", "Linux")) if k in a), "")
    br = next((n for k, n in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in a), "")
    return " on ".join(x for x in (br, os_) if x) or (a[:40] or "unknown")


def lan(ip: str | None) -> bool:
    """A LAN (or this machine's) address: someone in the room. The tailnet and the internet count as away."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    return a.is_private and a not in ipaddress.ip_network("fd7a:115c:a1e0::/48")  # Tailscale's IPv6 range is private too


def where(ip: str | None) -> str:
    """LAN, tailnet or internet, so an admin can tell at a glance."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return ""
    return "this server" if a.is_loopback else "tailnet" if a in ipaddress.ip_network("100.64.0.0/10") else \
        "LAN" if a.is_private else "internet"


templates.env.filters["device"] = device
templates.env.filters["where"] = where
templates.env.filters["ban_key"] = authmod.ban_key


def _security_admin(request: Request) -> str:
    mid = request.state.real_member
    if not archive.club.is_admin(mid or ""):
        raise HTTPException(404)
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")
    return mid


SECURITY_TABS = (("signins", "Sign-ins"), ("members", "Members"), ("devices", "Signed-in devices"), ("failed", "Failed attempts"),
                 ("bans", "Banned addresses"), ("admins", "Admins"), ("admin", "Admin actions"), ("uploads", "Uploads"))
# Backups has its own card on the Admin page and its own page; it keeps this address (emails link to it)
SECURITY_PAGES = dict(SECURITY_TABS) | {"backups": "Backups"}


def admin_action(e: dict) -> str:
    """One line of the admin log in plain words ("Turned on admin mode until 9:22 AM (passkey)")."""
    clock, name = templates.env.filters["clock"], archive.club.name
    if "on" in e:
        return f"Turned on admin mode until {clock(e['until'])} ({e.get('confirmed_by')})" if e["on"] and e.get("until") else "Turned off admin mode"
    if "view_as" in e:
        if not e["view_as"]:
            return "Stopped viewing as another member"
        return f"{'Acted' if e.get('acts') else 'Viewed the site'} as {name(e['view_as'])}"
    if "acted_as" in e:
        return f"As {name(e['acted_as'])}: {e.get('did', '')}"
    if "ban" in e:
        return f"Banned {e['ban']} " + (f"for {e['hours']} hours" if e.get("hours") else "until lifted")
    words = {"step_up_email": lambda v: "Asked for an admin sign-in email", "update_requested": lambda v: f"Started the update to {v}",
             "update_cancelled": lambda v: "Cancelled the update",
             "auto_update": lambda v: f"Turned automatic updates {'on' if v else 'off'}", "unban": lambda v: f"Lifted the ban on {v}",
             "signed_out": lambda v: f"Signed out a device of {name(v) if v else 'someone'}",
             "links": lambda v: f"Saved the club links ({len(v)})", "site_name": lambda v: f"Named the app {v}",
             "site_picture": lambda v: f"Site picture, {v}", "site_backing": lambda v: f"Behind the logo: {v.lower()}",
             "site_club": lambda v: "Club settings back to club.yaml's" if v == "club.yaml" else f"Club settings: {v.replace('_', ' ')}",
             "site_agenda": lambda v: "Agenda back to club.yaml's" if v == "club.yaml" else f"Agenda: {v.replace('_', ' ')}",
             "site_membership": lambda v: "Membership back to club.yaml's" if v == "club.yaml" else f"Membership: {v.replace('_', ' ')}",
             "site_features": lambda v: "Features back to club.yaml's" if v == "club.yaml" else f"Features: {v.replace('_', ' ')}",
             "site_calendar": lambda v: "Calendar settings back to club.yaml's" if v == "club.yaml" else f"Calendar: {v.replace('_', ' ')}",
             "site_offices": lambda v: "Offices back to club.yaml's" if v == "club.yaml" else f"Offices: {v.replace('_', ' ')}",
             "site_roles": lambda v: f"Roles: {v}",
             "treasurer_log_years": lambda v: f"Treasurer's log kept {'forever' if v == 'forever' else f'{v} years'}",
             "site_privacy": lambda v: "Never-recorded names back to club.yaml's" if v == "club.yaml" else "Changed the never-recorded names",
             "site_bylaws": lambda v: "Bylaws settings back to club.yaml's" if v == "club.yaml" else f"Bylaws: {v.replace('_', ' ')}",
             "site_dates": lambda v: "Dates back to club.yaml's" if v == "yaml" else f"Dates: {DATE_PRESETS[v][0] if v in DATE_PRESETS else 'own formats'}",
             "admin_added": lambda v: f"Made {name(v)} an admin", "admin_removed": lambda v: f"Removed {name(v)} as an admin",
             "corrected": lambda v: f"Corrected the minutes of {v.replace(' v', ' (version ')})", "reason": lambda v: f"why: {v}",
             "notice": lambda v: "members told" if v else "no notice sent", "reviewed": lambda v: f"Marked the imported minutes of {v} reviewed"}
    rest = {k: v for k, v in e.items() if k not in ("at", "member", "ip")}
    return "; ".join(words[k](v) if k in words else f"{k.replace('_', ' ')}: {v}" for k, v in rest.items())


templates.env.filters["admin_action"] = admin_action


@app.get("/admin", response_class=HTMLResponse)
@app.get("/admin/", response_class=HTMLResponse)
def admin_home(request: Request, note: str = "", mid: str = Depends(real_me)):
    """The admin tools in one place, each with a line of how things stand (not found for anyone else, like every
    admin page). The name menu links here instead of listing every tool."""
    if not archive.club.is_admin(mid):
        raise HTTPException(404)
    if not admin_mode(request):
        return RedirectResponse("/admin/confirm?next=/admin", status_code=303)
    day = time.time() - 86400
    failed = sum(e["at"] > day for e in authn.events(200))
    p = DATA / ("preview-outbox.jsonl" if PREVIEW else "email-log.jsonl")
    week = time.time() - 7 * 86400
    mail = authmod.read_log(p, 500)
    held = sum(1 for m in mail if m.get("at", 0) >= week and m.get("withheld"))  # someone it wasn't sent to
    sp = DATA / "stage-sync-status.json"
    try:
        upd = None if PREVIEW else updates.available()
    except Exception:  # GitHub not reachable: just don't say  # noqa: BLE001
        upd = None
    return page(request, "admin.html", only_admin=len(archive.club.active_admins) == 1, purge_held=len(prefs.purge_hold()), note=note, failed=failed, bans=len(authn.bans()), held=held, backup_st=backup.status(),
                passphrase_set=len(os.environ.get("CLUB_MINUTES_BACKUP_PASSPHRASE", "")) >= 12, upd=upd,
                stage_last=json.loads(sp.read_text()) if STAGE and sp.exists() else None)


@app.post("/admin/purge-hold/confirm")
def purge_hold_confirm(request: Request):
    """Admin mode: these leavers really left, so their 90-day clocks start now."""
    _security_admin(request)
    n = prefs.confirm_hold()
    _admin_log(request, purge_hold_confirmed=n)
    return RedirectResponse("/admin?note=" + quote(f"Started the 90-day clock for {n} member{'s' if n != 1 else ''}."), status_code=303)


@app.get("/admin/backups", response_class=HTMLResponse)
def backups_page(request: Request, error: str = "", note: str = "", mid: str = Depends(real_me)):
    """Backups: its own page on the Admin page (it used to be a tab under Security, at /admin/security/backups,
    which still forwards here: backup emails sent before link to it)."""
    return security_page(request, "backups", "", error, note, mid)


@app.get("/admin/security", response_class=HTMLResponse)
@app.get("/admin/security/{tab}", response_class=HTMLResponse)
def security_page(request: Request, tab: str = "signins", member: str = "", error: str = "", note: str = "",
                  mid: str = Depends(real_me)):
    """Sign-ins, signed-in devices, failed attempts, banned addresses, admin actions and server health."""
    if not archive.club.is_admin(mid):
        raise HTTPException(404)
    if tab not in SECURITY_PAGES:  # before the redirect, so only a known tab goes into its address
        raise HTTPException(404)
    if tab == "backups" and request.url.path.startswith("/admin/security"):  # its old address
        return RedirectResponse("/admin/backups" + (f"?{request.url.query}" if request.url.query else ""), status_code=301)
    here = "/admin/backups" if tab == "backups" else f"/admin/security/{tab}"
    if not admin_mode(request):
        return RedirectResponse(f"/admin/confirm?next={here}", status_code=303)
    p = DATA / "admin-log.jsonl"
    admin_log = [json.loads(x) for x in p.read_text().splitlines() if x.strip()][::-1][:50] if p.exists() else []
    events = authn.events(100)
    bs = backup.settings()
    bs["s3"] = {k: v for k, v in bs["s3"].items() if k != "secret_enc"} | {"secret": bool(bs["s3"].get("secret_enc"))}  # never sent back
    return page(request, "security.html", tab=tab, tabs=SECURITY_TABS, backup_status=backup.status(), backup_running=backup.running(), bs=bs, error=error, note=note,
                local_backups=[(p.name, p.stat().st_size) for p in backup.local_copies()], env_s3=bool(os.environ.get("CLUB_MINUTES_S3_SECRET")),
                passphrase_set=len(os.environ.get("CLUB_MINUTES_BACKUP_PASSPHRASE", "")) >= 12, drive_key=KEY_FILE.exists(),
                data_size=backup.data_size() if tab == "backups" else 0, rec=backup.RECOMMENDED,
                suggestion=backup.suggest() if tab == "backups" else "",
                failed_today=sum(e["at"] > time.time() - 86400 for e in events), signins=authn.signins(100), events=events, bans=authn.bans(),
                by_member=authn.by_member() if tab == "members" else {},
                moved=authn.moved() if tab == "members" and authn.other_names else None, public_name=authn.rp_id,
                sessions=authn.all_sessions(), who=member, admin_log=admin_log,
                add=request.query_params.get("add", ""), event_names=authmod.EVENT_NAMES,
                my_ip=client_ip(request), session_days=authn.session_days, ban_after=authmod.BAN_AFTER, ban_hours=authmod.BAN_HOURS,
                upload_mb=limits.upload_mb(), upload_range=(limits.MIN_MB, limits.MAX_MB),
                pic_space=pictures.space() if tab == "uploads" else (0, 0))


@app.post("/admin/security/limits")
def security_limits(request: Request, upload_mb: int = Form(...), _mid: str = Depends(_security_admin)):  # checked before the form
    try:
        limits.set_upload_mb(upload_mb)
    except ValueError as e:
        return RedirectResponse("/admin/security/uploads?error=" + quote(str(e)), status_code=303)
    _admin_log(request, upload_mb=upload_mb)
    return RedirectResponse("/admin/security/uploads?note=" + quote(f"Uploads up to {upload_mb} MB."), status_code=303)


FRESH_SECONDS = 300  # making someone an admin needs a passkey or emailed link this recent


def fresh_confirm(request: Request, next: str) -> RedirectResponse | None:
    """None if they confirmed it's them (passkey or emailed link) in the last FRESH_SECONDS; otherwise the redirect
    to confirm, which comes back to `next`."""
    confirmed = (request.state.admin_until or 0) - ADMIN_MINUTES * 60  # when they last confirmed it's them
    if confirmed < time.time() - FRESH_SECONDS:
        return RedirectResponse("/admin/confirm?next=" + quote(_safe_next(next)), status_code=303)
    return None


def _tell_admins(request: Request, before: set[str], subject: str, what: str) -> None:
    """Every admin before or after the change (so the one added or removed too), except whoever made it."""
    club = archive.club
    to = [club.members[a].email for a in sorted(before | club.all_admins)
          if a != request.state.real_member and a in club.members and club.members[a].email]
    if to:
        authmod.send_email(to, subject, f"{what}\n\nEvery admin change is in the admin log: {base_url(request)}/admin/security/admin"
                           f"\n\n{club.sign_off}\n{branding.name(club)}", only_to=club.email_only_to())


@app.post("/admin/security/admins/add")
def admins_add(request: Request, member: str = Form("")):
    mid, club = _security_admin(request), archive.club
    if member not in club.members:
        raise HTTPException(400, "Pick a member from the roster.")
    if member in club.all_admins:
        return RedirectResponse("/admin/security/admins", status_code=303)
    if again := fresh_confirm(request, f"/admin/security/admins?add={member}"):
        return again
    before = club.all_admins
    with recovery.locked():
        club.save_app_admins(club.app_admins | {member})
    _admin_log(request, admin_added=member)
    _tell_admins(request, before, f"{club.name(member)} is now an admin", f"{club.name(mid)} made {club.name(member)} an admin of "
                 f"{branding.name(club)}. If that's a surprise, ask {club.members[mid].first} about it.")
    return RedirectResponse("/admin/security/admins?note=" + quote(f"{club.name(member)} is now an admin."), status_code=303)


@app.post("/admin/security/admins/remove")
def admins_remove(request: Request, member: str = Form("")):
    mid, club = _security_admin(request), archive.club
    if member not in club.app_admins:
        raise HTTPException(400, "Only admins added here can be removed here; those in club.yaml are changed on the server.")
    before = club.all_admins
    if not club.active_admins - {member}:
        raise HTTPException(400, "That's the last active admin: add another first, so the club isn't locked out.")
    with recovery.locked():
        club.save_app_admins(club.app_admins - {member})
    _admin_log(request, admin_removed=member)
    _tell_admins(request, before, f"{club.name(member)} is no longer an admin",
                 f"{club.name(mid)} removed {club.name(member)} as an admin of {branding.name(club)}.")
    return RedirectResponse("/admin/security/admins?note=" + quote(f"{club.name(member)} is no longer an admin."), status_code=303)


@app.post("/admin/security/ban")
def security_ban(request: Request, ip: str = Form(...), hours: int = Form(0), reason: str = Form(""),
                 mid: str = Depends(_security_admin)):
    import ipaddress
    try:
        ip = str(ipaddress.ip_address(ip.strip()))
    except ValueError:
        raise HTTPException(400, "That isn't an IP address.")
    if authmod.ban_key(ip) == authmod.ban_key(client_ip(request) or "") or ipaddress.ip_address(ip).is_loopback:
        raise HTTPException(400, "That's the address you're using (or this server); banning it would lock you out.")
    authn.ban(ip, hours or None, reason or "banned by an admin", mid)
    _admin_log(request, ban=ip, hours=hours or None)
    return RedirectResponse("/admin/security/bans", status_code=303)


@app.post("/admin/backups/settings")
async def security_backup_settings(request: Request):
    _security_admin(request)
    form = dict(await request.form())
    try:
        s = await run_in_threadpool(backup.save_settings, form)
    except backup.BackupError as e:
        return RedirectResponse("/admin/backups?error=" + quote(str(e)), status_code=303)
    _admin_log(request, backup_settings=", ".join(k for k in ("s3", "drive") if s[k]["on"]) or "server only")
    return RedirectResponse("/admin/backups?note=" + quote("Saved. Back up now to try it."), status_code=303)


@app.post("/admin/backups/check")
def security_backup_check(request: Request, passphrase: str = Form("")):
    """Is this the server's passphrase, is it strong, has it leaked? The passphrase itself is never stored or logged."""
    _security_admin(request)
    ok, msg = backup.check(passphrase)
    _admin_log(request, backup="checked a passphrase")
    return RedirectResponse("/admin/backups?" + ("note=" if ok else "error=") + quote(msg), status_code=303)  # the answer shows at the top


@app.post("/admin/backups/download")
def security_backup_download_now(request: Request):
    """A fresh backup straight to the admin's computer: compressed and encrypted, like the others."""
    _security_admin(request)
    try:
        with backup.one_at_a_time():
            name, blob, _ = backup.make()
    except backup.BackupError as e:
        return RedirectResponse("/admin/backups?error=" + quote(str(e)), status_code=303)
    _admin_log(request, backup_downloaded=name)
    return FileResponse(blob, media_type="application/octet-stream", filename=name, background=BackgroundTask(blob.unlink))


@app.post("/admin/backups/now")
def security_backup_now(request: Request, background: BackgroundTasks):
    """Run tonight's backup now (in the background; the page shows the result when it's done)."""
    _security_admin(request)
    if backup.running():  # a second click starts nothing (run itself refuses one that slips past this too)
        return RedirectResponse("/admin/backups?note=" + quote(backup.BUSY), status_code=303)
    _admin_log(request, backup="started")
    background.add_task(backup.run, archive.club, base_url(request))
    return RedirectResponse("/admin/backups", status_code=303)


@app.get("/admin/backups/{name}")
def security_backup_download(request: Request, name: str):
    """A local copy, still encrypted: safe to keep on your own computer."""
    _security_admin(request)
    p = next((p for p in backup.local_copies() if p.name == name), None)
    if not p:
        raise HTTPException(404)
    _admin_log(request, backup_downloaded=name)
    return FileResponse(p, media_type="application/octet-stream", filename=name)


@app.post("/admin/security/unban")
def security_unban(request: Request, ip: str = Form(...), _mid: str = Depends(_security_admin)):
    authn.unban(ip)
    _admin_log(request, unban=ip)
    return RedirectResponse("/admin/security/bans", status_code=303)


@app.post("/admin/security/signout")
def security_signout(request: Request, session: list[int] = Form(...), member: str = Form(""),  # noqa: B008 (FastAPI's form fields)
                     _mid: str = Depends(_security_admin)):
    """Sign out one device, or every ticked one."""
    for sid in session:
        _admin_log(request, signed_out=authn.end_session_id(sid))
    return RedirectResponse("/admin/security/devices" + (f"?member={quote(member)}" if member else ""), status_code=303)


# ---------------- staging server (admins, in admin mode): prod's data, pulled one way (deploy/stage-sync.sh) ----------------

# ---------------- Site (admins, in admin mode): the app's name and the club's logo ----------------

templates.env.globals["site_tabs"] = lambda: [(f"/admin/site/{t}", label) for t, label in SITE_TABS] + plugins.site_tabs(archive.club)
SITE_TABS = (("look", "Look"), ("club", "Club"), ("agenda", "Agenda"), ("roles", "Roles"), ("membership", "Membership"), ("features", "Features"), ("calendar", "Calendar"), ("connections", "Connections"), ("bylaws", "Bylaws"),
             ("dates", "Dates"), ("privacy", "Privacy"))
PUBLIC_CALS = {**events.CALS, "holiday": "Holidays"}  # never chow or birthdays
REFS = {"dues": "Dues, fees and their amounts (Treasurer pages)", "bills": "Regular bills", "arrears": "The arrears email",
        "certificate": "The certificate (bond)", "missed_chow": "The fee for a missed chow night"}
FEATURE_KEYS = (("modules", "chow"), ("club", "supports_app"),
                ("club", "pictures_per_day"))
CALENDAR_KEYS = (("club", "public_calendars"), ("calendar", "holidays"), ("calendar", "extra_holidays"), ("calendar", "elections"))
BYLAWS_KEYS = (("bylaws", "refs"), ("bylaws", "arrears_note"), ("treasurer", "certificate"))
CLUB_KEYS = ("name", "callsign", "timezone", "names", "ham", "license_classes", "address", "phone", "website")
DATE_PRESETS = {"us": ("US: month first", {"list": "%b %-d, %Y", "document": "%B %-d, %Y", "short": "%b %-d", "long": "%B %-d"}),
                "dayfirst": ("Day first", {"list": "%-d %b %Y", "document": "%-d %B %Y", "short": "%-d %b", "long": "%-d %B"})}


@app.get("/admin/site", response_class=HTMLResponse)
@app.get("/admin/site/{tab}", response_class=HTMLResponse)
def site_page(request: Request, tab: str = "look", error: str = "", note: str = "", mid: str = Depends(real_me)):
    if not archive.club.is_admin(mid) or tab not in dict(SITE_TABS):
        raise HTTPException(404)
    if not admin_mode(request):
        return RedirectResponse(f"/admin/confirm?next=/admin/site/{tab}", status_code=303)
    club = archive.club
    fmts = {k: v for k, v in DATES.items() if k in ("list", "document", "short", "long")}
    sample = dt.date.today()  # the examples and the live preview show today
    return page(request, "site.html", tab=tab, error=error, note=note,
                question_types=QUESTION_TYPES, vote_passes=VOTE_PASSES, listed_by=LISTED_BY, field_modes=FIELD_MODES, keep_member=KEEP_MEMBER, keep_units=KEEP_UNITS, pdf_orders=PDF_ORDERS, pdf_sizes=PDF_SIZES, pdf_headings=PDF_HEADINGS, default_accept=DEFAULT_ACCEPT, default_sponsor=DEFAULT_SPONSOR, detail_labels=DETAIL_LABELS,
                q_details=question_details(club.membership["fields"], club.license_classes if club.ham else None), invite_words=INVITE_WORDS, statement_words=STATEMENT_WORDS, welcome_words=WELCOME_WORDS, may_money=is_treasurer(request), word_builtin=treasurer.fee_words(sample.isoformat(), builtin=True), word_values=dict.fromkeys(FEE_WORDS) | applications.club_words(club) | treasurer.fee_words(sample.isoformat()), membership_here=any(k == "club.invite_after_visits" or k.startswith("membership.") for k in [f"{sec}.{k}" for sec, keys in club.site_settings.items() for k in keys]),
                presets=DATE_PRESETS, fmts=fmts, preset=next((k for k, (_, v) in DATE_PRESETS.items() if v == fmts), "custom"),
                dates_here="date_formats" in club.site_settings.get("club", {}), sample=sample,
                # every code's text for the sample date, made by Python itself, for the page's live preview of own formats
                codes={c: sample.strftime(c) for c in ["%%"] + [f"%{d}{x}" for d in ("", "-") for x in string.ascii_letters]},
                ham_count=sum(1 for m in club.members.values() if m.callsign),
                set_here=[k for k in club.site_settings.get("club", {}) if k in CLUB_KEYS] + list(club.site_settings.get("meeting", {})),
                agenda=_agenda_rows(club), builtins=SECTIONS, office_rows=_office_rows(club), role_rows=_role_rows(club), permissions=_shown_perms(club), roles_stamp=_roles_stamp(), regions=regions.choices(), public_cals=PUBLIC_CALS, refs=REFS,
                here_keys=[f"{sec}.{k}" for sec, keys in club.site_settings.items() for k in keys], zones=events.ZONES,
                pictures=SITE_PICTURES, source=branding.source, plugin_rows=plugins.rows(club),
                trusted=[proxies.shown(n) for n in club.trusted_proxies], seen_ip=client_ip(request), seen_where=where(client_ip(request)), peer=request.scope.get(proxies.PEER), forwarded="x-forwarded-for" in request.headers,
                wh_url=webhooks._settings().get("url", ""), wh_kinds=webhooks._settings().get("kinds") or [], wh_kind_names=webhooks.KINDS,
                wh_made=webhooks.secret_made(), wh_made_by=_secret_maker(club) if tab == "connections" else None, wh_sent=webhooks.last_sent(), wh_failure=webhooks.failure(),
                backings=branding.BACKINGS, backing_choice=branding._settings().get("backing", "auto"), backing_auto=branding.auto_backing(),
                default_name=f"{archive.club.label} Minutes", upload_mb=limits.upload_mb(),
                colours=(c := branding.colours()), colours_own=bool(branding._settings().get("theme")),
                palette=theme.palette(**c), swatches=theme.from_logo(branding.path("logo")) if branding.custom() else [],
                vars=lambda p: "; ".join(f"{k}: {v}" for k, v in p.items()))


def _site_admin(request: Request) -> str:
    mid = _admin(getattr(request.state, "real_member", None))
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")  # as the other admin actions answer
    return mid


@app.post("/admin/site/dates")
async def site_dates(request: Request):
    """Dates tab: a preset, the four formats by hand, or back to club.yaml's."""
    _mid, form = _site_admin(request), await request.form()
    choice = form.get("preset", "")
    value = (None if choice == "yaml" else DATE_PRESETS[choice][1] if choice in DATE_PRESETS else
             {k: (form.get(k) or "").strip() for k in ("list", "document", "short", "long")} if choice == "custom" else "?")
    try:
        if value == "?":
            raise ValueError("Pick how dates are written.")
        archive.club.save_site_settings({("club", "date_formats"): value})
    except ValueError as e:
        return RedirectResponse("/admin/site/dates?error=" + quote(str(e)), status_code=303)
    _admin_log(request, site_dates=choice)
    return RedirectResponse("/admin/site/dates?note=" + quote(f"Saved: dates now read like {show_date(dt.date.today(), 'weekday')}."), status_code=303)


OFF = {("modules", "chow"): False, ("club", "public_calendars"): [], ("club", "supports_app"): False, ("calendar", "holidays"): "",
       ("calendar", "extra_holidays"): [], ("calendar", "elections"): "", ("bylaws", "refs"): {}, ("bylaws", "arrears_note"): "", ("treasurer", "certificate"): {},
       ("club", "pictures_per_day"): pictures.PER_DAY}


def _keep_changes(club, values: dict) -> dict:
    """{(section, key): value} with None (back to club.yaml's) where the value is club.yaml's own, so only real changes
    are kept and later edits to club.yaml still count for the rest. "Off" is an empty value ("", {}, [], False), never
    None: it has to win over a club.yaml that turns the thing on."""
    out = {}
    for (sec, key), v in values.items():
        base = (club.yaml.get(sec) or {}).get(key)
        one = lambda x, n=1000: " ".join(str(x or "").split())[:n]  # club.yaml's text as the form sends it back
        if isinstance(base, str):
            base = one(base)
        elif key == "certificate" and base:
            base = {"name": one(base.get("name"), 80), "short": one(base.get("short"), 30) or "certificate", "note": one(base.get("note"), 500)}
        elif key == "extra_holidays" and base:
            base = regions.parse_extra(base)
        elif key == "refs" and base:
            base = {k: one(v, 20) for k, v in base.items() if one(v)}
        out[(sec, key)] = None if v == (OFF[(sec, key)] if base is None else base) else v
    return out


def _own_holidays(form) -> list[dict]:
    """The Calendar tab's rows of the club's own holidays (one ticked Remove, or with no name, is left out).
    Day is "d24" (a date) or "w3:4" (weekday, Monday 0, and which one; -1 the last)."""
    out = []
    for i in range(min(num(form.get("hol_rows")) or 0, 60)):
        name, day = " ".join((form.get(f"hol_name{i}") or "").split()), form.get(f"hol_day{i}") or ""
        if not name or form.get(f"hol_rm{i}"):  # removed (or never named)
            continue
        h = {"name": name, "month": form.get(f"hol_month{i}"), "after": form.get(f"hol_after{i}") or 0}
        m = re.fullmatch(r"d(\d{1,2})|w(\d):(-?\d)", day)
        if not m:
            raise ValueError(f"The club's own holidays: pick the day for {name}.")
        h |= {"day": m.group(1)} if m.group(1) else {"weekday": m.group(2), "nth": m.group(3)}
        out.append(h)
    return out


@app.post("/admin/site/features")
async def site_features(request: Request):
    """Features tab: chow, plugins, pictures a day, supporting the app."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    try:
        if form.get("back"):
            values = dict.fromkeys(FEATURE_KEYS)
        else:
            per_day = num(form.get("pictures_per_day")) if form.get("pictures_per_day") else pictures.per_day(club)
            if per_day is None or not 1 <= per_day <= pictures.MAX_PER_DAY:
                raise ValueError(f"Pictures: a member can add 1 to {pictures.MAX_PER_DAY} a day.")
            values = _keep_changes(club, {("club", "pictures_per_day"): per_day,
                                          ("modules", "chow"): bool(form.get("chow")), ("club", "supports_app"): bool(form.get("supports_app"))})
            names = [n for n in (r["name"] for r in plugins.rows(club)) if re.fullmatch(r"[a-z0-9]+", n)]  # a misnamed one can't be ticked
            values |= {("plugins", n): bool(form.get(f"plugin_{n}")) for n in names}
            values |= {("plugin_hold", n): True if form.get(f"plugin_hold_{n}") else None for n in names}  # unticked: the default
        club.save_site_settings(values)
    except ValueError as e:
        return RedirectResponse("/admin/site/features?error=" + quote(str(e)), status_code=303)
    plugins.turn_on(club)
    _admin_log(request, site_features="club.yaml" if form.get("back") else ", ".join(k for (_, k), v in values.items() if v is not None) or "club.yaml")
    return RedirectResponse("/admin/site/features?note=" + quote("Saved."), status_code=303)


@app.post("/admin/site/calendar")
async def site_calendar(request: Request):
    """Calendar tab: the public calendars, holiday and election regions, the club's own holidays."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    regs = regions.choices()
    try:
        if form.get("back"):
            values = dict.fromkeys(CALENDAR_KEYS)
        else:
            typed, ele = " ".join((form.get("holidays") or "").split()), form.get("elections") or ""
            hol = next((code for code, name in regs["holidays"].items() if typed.lower() in (code, name.lower())), typed.lower())  # a name or a code
            if hol and hol not in regs["holidays"] or ele and ele not in regs["elections"]:
                raise ValueError("Pick a region from the list.")
            values = _keep_changes(club, {("club", "public_calendars"): [k for k in PUBLIC_CALS if form.get(f"public_{k}")],
                                          ("calendar", "holidays"): hol, ("calendar", "elections"): ele,
                                          ("calendar", "extra_holidays"): regions.parse_extra(_own_holidays(form))})
        club.save_site_settings(values)
    except ValueError as e:
        return RedirectResponse("/admin/site/calendar?error=" + quote("The club's own holidays: each needs a name, a month and a day." if "extra_holidays" in str(e) else str(e)), status_code=303)
    _admin_log(request, site_calendar="club.yaml" if form.get("back") else ", ".join(k for (_, k), v in values.items() if v is not None) or "club.yaml")
    return RedirectResponse("/admin/site/calendar?note=" + quote("Saved."), status_code=303)


@app.post("/admin/site/webhooks")
async def site_webhooks(request: Request):
    """Connections tab: where event webhooks go and which kinds are sent."""
    _mid, form = _site_admin(request), await request.form()
    url, kinds = (form.get("webhook_url") or "").strip(), [k for k in webhooks.KINDS if form.get(f"kind_{k}")]
    if url and not webhooks.valid_url(url):
        return RedirectResponse("/admin/site/connections?error=" + quote("Event webhooks: the address must start with https:// (http:// only for localhost)."), status_code=303)
    if url != webhooks._settings().get("url", "") and (again := fresh_confirm(request, "/admin/site/connections")):
        return again  # a new address gets every event: confirm it's really them first, then they save again
    archive.club.save_site_settings({("webhooks", "url"): url, ("webhooks", "kinds"): kinds})
    _admin_log(request, site_webhooks=f"{urlsplit(url).hostname or 'no address'}: {', '.join(kinds) or 'none'}")
    return RedirectResponse("/admin/site/connections?note=" + quote("Saved."), status_code=303)


@app.post("/admin/site/proxies")
async def site_proxies(request: Request):
    """Connections tab: the proxies whose word on a visitor's address is believed. Whoever is trusted can claim any address."""
    _mid, form = _site_admin(request), await request.form()
    try:
        nets = [str(n) for n in proxies.parse(str(form.get("proxies") or "")[:5000].replace(",", " ").split())]
    except ValueError as e:
        return RedirectResponse("/admin/site/connections?error=" + quote(str(e)), status_code=303)
    if nets != [str(n) for n in archive.club.trusted_proxies]:
        if again := fresh_confirm(request, "/admin/site/connections"):
            return again
        archive.club.save_site_settings({("auth", "trusted_proxies"): nets})
        _admin_log(request, trusted_proxies=", ".join(nets) or "none")
    return RedirectResponse("/admin/site/connections?note=" + quote("Saved."), status_code=303)


@app.post("/admin/site/webhook-secret", response_class=HTMLResponse)
def site_webhook_secret(request: Request):
    """Make a new signing secret for event webhooks and show it once. Needs a fresh confirmation, like a changed address:
    whoever holds the secret can sign events the service will believe."""
    _site_admin(request)
    if again := fresh_confirm(request, "/admin/site/connections"):
        return again
    value = webhooks.new_secret()
    _admin_log(request, webhook_secret="made a new one")
    r = page(request, "webhook_secret.html", value=value)
    r.headers["Cache-Control"] = "no-store"  # shown once: never kept by the browser
    return r


@app.post("/admin/site/webhook-secret/remove")
def site_webhook_secret_remove(request: Request):
    _site_admin(request)
    webhooks.remove_secret()
    _admin_log(request, webhook_secret="removed")
    return RedirectResponse("/admin/site/connections?note=" + quote("Webhook secret removed: no events are sent."), status_code=303)


def _secret_maker(club) -> str | None:
    """Who made the webhook secret, from the admin log (shortcut: gone once the log drops it after 90 days; then not shown)."""
    p = DATA / "admin-log.jsonl"
    lines = p.read_text().splitlines() if p.exists() else []
    e = next((json.loads(x) for x in reversed(lines) if '"webhook_secret": "made a new one"' in x), None)
    return club.name(e["member"]) if e and e.get("member") in club.members else None


@app.post("/admin/site/webhook-test")
def site_webhook_test(request: Request):
    _site_admin(request)
    err = webhooks.send_test()
    _admin_log(request, webhook_test=err or "sent")
    return RedirectResponse("/admin/site/connections?" + ("error=" + quote(f"The test event failed: {err}") if err else "note=" + quote("Test event sent.")), status_code=303)


@app.post("/admin/site/bylaws")
async def site_bylaws(request: Request):
    """Bylaws tab: the references the app cites, the arrears note, and the certificate (bond) members buy, if any."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    line = lambda k, n: " ".join((form.get(k) or "").split())[:n]
    try:
        if form.get("back"):
            values = dict.fromkeys(BYLAWS_KEYS)
        else:
            cert = {}
            if form.get("cert_on"):
                if not line("cert_name", 80):
                    raise ValueError("Give the certificate's name, or untick it.")
                cert = {"name": line("cert_name", 80), "short": line("cert_short", 30) or "certificate", "note": line("cert_note", 500)}
            values = _keep_changes(club, {("bylaws", "refs"): {k: line(f"ref_{k}", 20) for k in REFS if line(f"ref_{k}", 20)},
                                          ("bylaws", "arrears_note"): line("arrears_note", 1000),
                                          ("treasurer", "certificate"): cert})
        club.save_site_settings(values)
    except ValueError as e:
        return RedirectResponse("/admin/site/bylaws?error=" + quote(str(e)), status_code=303)
    _admin_log(request, site_bylaws="club.yaml" if form.get("back") else ", ".join(k for (_, k), v in values.items() if v is not None) or "club.yaml")
    return RedirectResponse("/admin/site/bylaws?note=" + quote("Saved."), status_code=303)


def _default_agenda() -> list[dict]:
    """The built-ins the app uses when no agenda is set (Club.sections)."""
    return [{"name": n, "hint": ""} for n in SECTIONS if n not in ("Winners", "Upcoming Chow")]


def _agenda_now(club) -> list[dict]:
    """The agenda as it stands: club.yaml's or the page's list, else the default."""
    return club._sections or _default_agenda()


def _agenda_rows(club) -> list[dict]:
    """Agenda tab rows: the sections in use (in order), then the unused built-ins, then two empty rows to add one."""
    now = _agenda_now(club)
    used = {x["name"] for x in now}
    return ([{**x, "use": True, "builtin": x["name"] in SECTIONS} for x in now]
            + [{"name": n, "hint": "", "use": False, "builtin": True} for n in SECTIONS if n not in used]
            + [{"name": "", "hint": "", "use": False, "builtin": False}] * 2)


@app.post("/admin/site/agenda")
async def site_agenda(request: Request):
    """Agenda tab: the sections in order (tick to use, a number for the place) with their console hints, the reminder
    and the quorum. Only what differs from club.yaml is kept."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    keys = (("meeting", "sections"), ("club", "remind_days_before"), ("meeting", "quorum"))
    try:
        if form.get("back"):
            values = dict.fromkeys(keys)
        else:
            rows = []
            for i in range(min(num(form.get("rows")) or 0, 60)):
                name, hint = " ".join((form.get(f"name{i}") or "").split()), " ".join((form.get(f"hint{i}") or "").split())[:200]
                if name and (form.get(f"use{i}") or not form.get(f"was{i}")):  # a new row is used once it has a name
                    try:
                        place = float(form.get(f"pos{i}") or 999)
                    except ValueError:
                        raise ValueError(f"The place for {name} isn't a number.") from None
                    rows.append((place, i, {"name": name, "hint": hint}))
            if not rows:
                raise ValueError("Keep at least one section.")
            sections = [x for *_, x in sorted(rows)]
            numbers = {}
            for k, lo, hi in (("remind_days_before", 0, 60),):
                v = num(form.get(k))
                if v is None or not lo <= v <= hi:
                    raise ValueError(f"Remind owners: a whole number from {lo} to {hi}.")
                numbers[k] = v
            quorum = {}
            for k, hi in (("percent", 100), ("officers", 50)):
                raw = (form.get("quorum_" + k) or "").strip()
                if raw and not (raw.isascii() and raw.isdigit() and 1 <= int(raw) <= hi):
                    raise ValueError(f"Quorum, {'percent of the members' if k == 'percent' else 'officers present'}: a whole number from 1 to {hi}, or empty.")
                if raw:
                    quorum[k] = int(raw)
            yc, ym = club.yaml.get("club") or {}, club.yaml.get("meeting") or {}
            yaml_sections = _agenda(ym.get("sections")) or _default_agenda()
            values = {("meeting", "sections"): None if sections == yaml_sections else sections,
                      **{("club", k): None if v == int(yc.get(k) or 3) else v
                         for k, v in numbers.items()},
                      ("meeting", "quorum"): None if quorum == {k: v for k, v in (ym.get("quorum") or {}).items() if v} else quorum}
        club.save_site_settings(values)
    except ValueError as e:
        msg = str(e).replace("club.yaml meeting: sections: ", "Section ")
        return RedirectResponse("/admin/site/agenda?error=" + quote(msg), status_code=303)
    _admin_log(request, site_agenda="club.yaml" if form.get("back") else ", ".join(k for (_, k), v in values.items() if v is not None) or "club.yaml")
    return RedirectResponse("/admin/site/agenda?note=" + quote("Saved."), status_code=303)


def _lines(form, key: str) -> list[str]:
    """A list editor's items (one box each; a box may hold pasted lines), cleaned, the empty ones dropped."""
    return [" ".join(x.split()) for x in "\n".join(str(v) for v in form.getlist(key)).splitlines() if x.strip()]


def _membership_form(form, club) -> dict:
    """The Membership tab's settings as typed (ValueError says what's wrong): for Save, and for Preview the form."""
    v = {}
    for k, label, lo, hi in (("invite_after_visits", "Visits before a guest may apply", 1, 50), ("link_days", "Days the application link works", 1, 365),
                             ("listed_days", "How long a candidate is listed", 0, 365), ("reapply_months", "Months before applying again", 0, 120),
                             ("keep_days", "Days an unfinished application is kept", 1, 3650), ("keep_member_n", "How long a new member's application is kept", 1, 1200),
                             ("keep_turned_n", "How long one turned down is kept", 1, 1200), ("keep_withdrawn_n", "How long a withdrawn one is kept", 1, 1200)):
        n = num(form.get(k, str(MEMBERSHIP_DEFAULTS[k]) if k.startswith("keep_") and k.endswith("_n") else None))
        if n is None or not lo <= n <= hi:
            raise ValueError(f"{label}: a whole number from {lo} to {hi}.")
        v[k] = n
    v["keep_member"] = form.get("keep_member") or "member"
    for w in ("member", "turned", "withdrawn"):
        v[f"keep_{w}_unit"] = form.get(f"keep_{w}_unit") or MEMBERSHIP_DEFAULTS[f"keep_{w}_unit"]
    if v["keep_member"] not in KEEP_MEMBER or any(v[f"keep_{w}_unit"] not in KEEP_UNITS for w in ("member", "turned", "withdrawn")):
        raise ValueError("How long applications are kept: pick from the lists.")
    v["listed_by"] = form.get("listed_by") or ""
    if v["listed_by"] not in LISTED_BY:
        raise ValueError("How long a candidate is listed: days or meetings.")
    v["vote"] = bool(form.get("vote"))
    v["vote_passes"] = form.get("vote_passes") or ""
    if v["vote_passes"] not in VOTE_PASSES:
        raise ValueError("What passes: pick one from the list.")
    v["statement"] = "\n".join(x.rstrip() for x in str(form.get("statement") or "").splitlines()).strip()
    if len(v["statement"]) > 5000:
        raise ValueError("The statement is too long (5000 characters at most).")
    v["welcome"] = "\n".join(x.rstrip() for x in str(form.get("welcome") or "").splitlines()).strip()
    if len(v["welcome"]) > 5000:
        raise ValueError("The welcome text is too long (5000 characters at most).")
    v["invite"] = "\n".join(x.rstrip() for x in str(form.get("invite") or "").splitlines()).strip()
    check_invite(v["invite"])
    check_words(v["statement"], STATEMENT_WORDS, "The statement")
    check_words(v["welcome"], WELCOME_WORDS, "The welcome text")
    if missing := [w for w in FEE_WORDS if "{" + w + "}" in v["statement"] + v["invite"] + v["welcome"] and w not in treasurer.fee_words(dt.date.today().isoformat())]:
        raise ValueError(f"{{{missing[0]}}} needs its amount: save it on the Treasurer pages (Settings) first.")
    v["fields"] = {k: form.get("field_" + k) or club.membership["fields"][k] for k in FIELD_DEFAULTS}  # a non-ham club's page has no ham selects
    if set(v["fields"].values()) - set(FIELD_MODES):
        raise ValueError("Application fields: pick one from each list.")
    v["hints"] = {k: " ".join(str(form.get("hint_" + k, club.membership["hints"][k])).split()) for k in HINT_FIELDS}
    if any(len(x) > 300 for x in v["hints"].values()):
        raise ValueError("A hint is too long (300 characters at most).")
    v["accept"] = " ".join(str(form.get("accept") or "").split()) or DEFAULT_ACCEPT
    if len(v["accept"]) > 300:
        raise ValueError("The accept box's words are too long (300 characters at most).")
    qs = []
    for i in range(min(num(form.get("rows")) or 0, 60)):
        label = " ".join((form.get(f"label{i}") or "").split())
        if label and not form.get(f"remove{i}"):  # a question with no words is removed
            try:
                place = float(form.get(f"place{i}") or 999)
            except ValueError:
                raise ValueError(f"The place for {label} isn't a number.") from None
            ifs = [dict(zip(("q", "is"), x.partition(":")[::2], strict=True)) for x in form.getlist(f"if{i}") if ":" in x]  # "Show only when": each "id:answer" ticked
            qs.append((place, i, {"id": form.get(f"qid{i}"), "show_if": ifs,
                                  "label": label, "type": form.get(f"type{i}"), "options": _lines(form, f"options{i}"),
                                  "rows": _lines(form, f"qrows{i}"), "cols": _lines(form, f"qcols{i}"),
                                  "required": bool(form.get(f"required{i}")), "half": bool(form.get(f"half{i}"))}))
    v["questions"] = clean_questions([q for *_, q in sorted(qs, key=lambda t: t[:2])], question_details(v["fields"], club.license_classes if club.ham else None))
    v["club_lines"] = clean_lines(_lines(form, "club_lines"), "Lines for the club", 10, 80)
    v["sponsor_confirms"] = "\n".join(x.rstrip() for x in str(form.get("sponsor_confirms") or "").splitlines()).strip() or DEFAULT_SPONSOR
    if len(v["sponsor_confirms"]) > 3000:
        raise ValueError("What the sponsor confirms is too long (3000 characters at most).")
    check_words(v["sponsor_confirms"], STATEMENT_WORDS, "What the sponsor confirms")
    v["requirements"] = "\n".join(x.rstrip() for x in str(form.get("requirements") or "").splitlines()).strip()
    if len(v["requirements"]) > 1000:
        raise ValueError("Who may apply is too long (1000 characters at most).")
    check_words(v["requirements"], STATEMENT_WORDS, "Who may apply")
    v["directory"] = bool(form.get("directory"))
    v["requirements_pdf"] = bool(form.get("requirements_pdf"))
    v["pdf_order"], v["pdf_size"] = form.get("pdf_order") or "before", form.get("pdf_size") or "normal"
    if v["pdf_order"] not in PDF_ORDERS or v["pdf_size"] not in PDF_SIZES:
        raise ValueError("The PDF: pick the questions' place and the text size from the lists.")
    v["pdf_headings"] = {k: " ".join(str(form.get("heading_" + k) or "").split()) for k in PDF_HEADINGS}
    if any(len(x) > 60 for x in v["pdf_headings"].values()):
        raise ValueError("A heading is too long (60 characters at most).")
    if missing := [w for w in FEE_WORDS if "{" + w + "}" in v["sponsor_confirms"] + v["requirements"] and w not in treasurer.fee_words(dt.date.today().isoformat())]:
        raise ValueError(f"{{{missing[0]}}} needs its amount: save it on the Treasurer pages (Settings) first.")
    return v


@app.post("/admin/site/membership")
async def site_membership(request: Request):
    """Membership tab: when a guest may apply, how an application is handled and kept, the club's statement and its own
    questions (a number for the place, like the Agenda's sections). Only what differs from club.yaml's is kept."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    keys = [("club", "invite_after_visits"), *(("membership", k) for k in MEMBERSHIP_DEFAULTS)]
    pic = form.get("second")  # the PDF's second picture, if one was chosen
    data = await pic.read(limits.max_upload() + 1) if hasattr(pic, "read") else b""
    try:
        if data:
            await run_in_threadpool(branding.check, data)  # before anything is saved
        if form.get("back"):
            values = dict.fromkeys(keys)
        else:
            v = _membership_form(form, club)
            base, yc = _membership(club.yaml.get("membership"), club.license_classes if club.ham else None), club.yaml.get("club") or {}
            inv = v.pop("invite_after_visits")
            values = {("club", "invite_after_visits"): None if inv == int(yc.get("invite_after_visits") or 3) else inv,
                      **{("membership", k): None if x == base[k] else x for k, x in v.items()}}
        club.save_site_settings(values)
        if data:
            await run_in_threadpool(branding.save, "second", data)
        elif form.get("second_remove"):
            branding.reset("second")
        if data or form.get("second_remove"):
            _admin_log(request, site_picture="Second picture on the membership application: " + ("uploaded" if data else "removed"))
    except ValueError as e:
        return RedirectResponse("/admin/site/membership?error=" + quote(str(e).removeprefix("club.yaml membership: ")), status_code=303)
    _admin_log(request, site_membership="club.yaml" if form.get("back") else ", ".join(k for (_, k), x in values.items() if x is not None) or "club.yaml")
    return RedirectResponse("/admin/site/membership?note=" + quote("Saved."), status_code=303)


@app.api_route("/admin/site/membership/pdf", methods=["GET", "POST"])
async def site_membership_pdf(request: Request):
    """Preview the PDF: a made-up applicant's filled application with the settings as typed on the tab; nothing saved.
    Opened as an address (a reload, a bookmark): the saved settings."""
    _site_admin(request)
    try:
        v = _membership_form(await request.form(), archive.club) if request.method == "POST" else archive.club.membership
    except ValueError as e:
        return page(request, "apply.html", a=None, preview=True, error=str(e).removeprefix("club.yaml membership: "), form={})
    pdf = await run_in_threadpool(pdfmod.application, archive.club, applications.sample(archive.club, v), authn.rp_id, True)
    return Response(pdf, media_type="application/pdf", headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="application-preview.pdf"'})


@app.post("/admin/site/membership/preview/pdf")
async def site_membership_preview_pdf(request: Request):
    """Preview the form's Preview the PDF: the application as typed on the preview, checked as a guest's is, with the
    tab's settings as typed (carried as s.<name>; none: the saved ones). Nothing saved or sent."""
    _site_admin(request)
    form = await request.form()
    kept = FormData([(k[2:], x) for k, x in form.multi_items() if k.startswith("s.")])
    try:
        v = _membership_form(kept, archive.club) if kept else archive.club.membership
        rec = applications.from_preview(archive.club, form, v)
    except ValueError as e:
        return page(request, "apply.html", a=None, preview=True, error=str(e).removeprefix("club.yaml membership: "), form={})
    pdf = await run_in_threadpool(pdfmod.application, archive.club, rec, authn.rp_id, True)
    return Response(pdf, media_type="application/pdf", headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="application-preview.pdf"'})


@app.api_route("/admin/site/membership/preview", methods=["GET", "POST"], response_class=HTMLResponse)
async def site_membership_preview(request: Request):
    """Preview the form: the application form as a guest sees it, with the settings as typed on the tab; nothing saved or sendable.
    Opened as an address (a reload, a bookmark): the saved settings."""
    _site_admin(request)
    sent = await request.form() if request.method == "POST" else FormData()
    try:
        v = _membership_form(sent, archive.club) if request.method == "POST" else archive.club.membership
    except ValueError as e:
        return page(request, "apply.html", a=None, preview=True, error=str(e).removeprefix("club.yaml membership: "), form={})
    # filled in with Preview the PDF's made-up applicant; the settings as typed go along to its own Preview the PDF
    return page(request, "apply.html", a={"guest": ""}, preview=True, form=FormData(applications.sample_form(archive.club, v)), settings=[(k, x) for k, x in sent.multi_items() if isinstance(x, str)], error="", token="", classes=[*archive.club.license_classes, applications.NO_LICENSE],
                qh="", statement=richtext.render(applications.statement(archive.club, v["statement"])), welcome=richtext.render(applications.statement(archive.club, v["welcome"], guest="Jane Doe")), requirements=richtext.render(applications.statement(archive.club, v["requirements"])), has_bylaws=(DATA / "bylaws.md").exists(),
                fields=v["fields"], share=applications.shareable(v["fields"]) if v["directory"] else [], hints=_form_hints(v), accept=v["accept"], questions=v["questions"], conds=applications.conditions(v["questions"], question_details(v["fields"], archive.club.license_classes if archive.club.ham else None)), today=dt.date.today())


def _roles_stamp() -> str:
    """roles.json as the page saw it, so a save from an out-of-date page can't drop what another admin added."""
    p = DATA / "roles.json"
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else "none"


def _shown_perms(club) -> dict[str, str]:
    """The permissions Site → Roles shows: a plugin's (name.key) only while it's on."""
    return {p: label for p, label in PERMISSIONS.items() if "." not in p or club.plugin_on(p.split(".")[0])}


def _role_rows(club) -> list[dict]:
    """Roles tab: each role, what it allows, the offices that give it, the members picked for it, and who has it."""
    by_name, table = sorted(club.members.values(), key=lambda m: m.name.lower()), club.role_table()
    has = {m.id: club.roles(m.id, table) for m in by_name}
    return [{**r, "key": k, "who": [m.id for m in by_name if k in has[m.id]],
             "choices": [m.id for m in by_name if m.status.lower() not in ("inactive", "silent key") or m.id in r["members"]]}
            for k, r in table.items()]


def _office_rows(club) -> list[dict]:
    """Offices tab rows: the club's offices (who holds each), then an empty one (+ Add an office adds more)."""
    return ([{**o, "held": bool(offices.holders(club, o["title"]))} for o in offices.offices(club)]
            + [{"title": "", "officer": False, "seats": 1, "held": False}])


@app.post("/admin/site/offices")
async def site_offices(request: Request):
    """Offices tab: the club's offices (an officer's office or a board seat, how many seats). An office someone holds
    can't be removed or renamed here: hand it over first. (Which offices add members is the Roster keeper role's.)"""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    keys = (("", "offices"), ("", "roster_keepers"))
    had = {o["title"].lower() for o in offices.offices(club)}
    try:
        if form.get("back"):
            values = dict.fromkeys(keys)
        else:
            rows, seen = [], set()
            for i in range(min(num(form.get("rows")) or 0, 60)):
                title = " ".join((form.get(f"title{i}") or "").split())[:60]
                if not title:
                    continue
                if title.lower() in seen:
                    raise ValueError(f"{title} is listed twice.")
                seen.add(title.lower())
                seats = num(form.get(f"seats{i}"))
                if seats is None or not 1 <= seats <= 20:
                    raise ValueError(f"Seats for {title}: a whole number from 1 to 20.")
                rows.append({"title": title, "officer": bool(form.get(f"officer{i}")), "seats": seats})
            if not rows:
                raise ValueError("Keep at least one office.")
            gone = [o["title"] for o in offices.offices(club) if o["title"].lower() not in seen and offices.holders(club, o["title"])]
            if gone:
                raise ValueError(f"{', '.join(gone)} {'is' if len(gone) == 1 else 'are'} held: hand {'it' if len(gone) == 1 else 'them'} "
                                 "over on the Offices page (Roster → Offices) before removing or renaming it here.")
            new_offices = [r["title"] if r["officer"] and r["seats"] == 1 else {"title": r["title"], "officer": r["officer"], "seats": r["seats"]}
                           for r in rows]
            values = {("", "offices"): None if office_list(club.yaml.get("offices") or []) == office_list(new_offices) else new_offices}
        club.save_site_settings(values)
    except ValueError as e:
        return RedirectResponse("/admin/site/roles?error=" + quote(str(e)), status_code=303)
    _admin_log(request, site_offices="club.yaml" if form.get("back") or values[("", "offices")] is None else "offices")
    new = {o["title"].lower(): o["title"] for o in offices.offices(club) if o["title"].lower() not in had}
    held = sorted({(new[t.lower()], club.name(m.id)) for m in club.members.values() for t in offices.titles(m.role) if t.lower() in new})
    note = "Saved." + "".join(f" {who} already had “{title}” as a title, so now holds that office (and its roles)." for title, who in held)
    return RedirectResponse("/admin/site/roles?note=" + quote(note), status_code=303)


@app.post("/admin/site/roles")
async def site_roles(request: Request):
    """Roles tab: each role's name, what it allows, the offices that give it and the members picked for it; add a role
    of the club's own, remove one (not a built-in), or put a built-in back as it ships. Admin stays outside: no role
    gives it. Refused if a permission would be left with no role."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    before = club.role_table()
    if form.get("stamp") is not None and form.get("stamp") != _roles_stamp():
        return RedirectResponse("/admin/site/roles?error=" + quote("Someone changed the roles while you had this page open: "
                                "here they are now. Make your change again.") + "#roles", status_code=303)
    if (back := form.get("back")) in ROLES:  # Back to the built-in (its own form): name, permissions, offices; picks stay
        table = {**before, back: {"name": ROLES[back][0], "perms": list(ROLES[back][1]),
                                  "offices": club._default_offices(back), "members": before[back]["members"]}}
    else:
        keys = [k for k in form.getlist("key") if k in before][:60]
        hidden = [p for p in PERMISSIONS if p not in _shown_perms(club)]  # not on the page: kept as they were
        table = {k: {"name": form.get(f"name.{k}") or before[k]["name"], "perms": form.getlist(f"perms.{k}") + [p for p in before[k]["perms"] if p in hidden],
                     "offices": form.getlist(f"offices.{k}"), "members": form.getlist(f"members.{k}")}
                 for k in keys if not (form.get(f"remove.{k}") and k not in ROLES)}
        for k in ROLES:
            table.setdefault(k, before[k])  # a hand-made request can't drop a built-in
    if new := " ".join((form.get("new") or "").split())[:40]:
        table["c" + secrets.token_hex(4)] = {"name": new, "perms": [], "offices": [], "members": []}
    try:
        club.save_roles(table)
    except ValueError as e:
        return RedirectResponse("/admin/site/roles?error=" + quote(str(e)) + "#roles", status_code=303)
    after, changes = club.role_table(), []
    for k in dict.fromkeys([*before, *after]):
        a, b = before.get(k), after.get(k)
        if not b or not a:
            changes.append(f"{'added' if b else 'removed'} {(b or a)['name']}")
            continue
        for f in ("name", "perms", "offices", "members"):
            if a[f] != b[f]:
                show = (lambda v: club.name(v)) if f == "members" else str
                changes.append(f"{b['name']} {f}: " + (f"{a[f]} → {b[f]}" if f == "name" else ", ".join(
                    [f"+{show(x)}" for x in b[f] if x not in a[f]] + [f"-{show(x)}" for x in a[f] if x not in b[f]])))
    _admin_log(request, site_roles="; ".join(changes) or "no change")
    return RedirectResponse("/admin/site/roles?note=" + quote("Saved." if changes else "Nothing changed.") + "#roles", status_code=303)


@app.post("/admin/site/privacy")
async def site_privacy(request: Request):
    """Privacy tab: names never shown in the minutes or the archive, a list editor."""
    _mid, form, club = _site_admin(request), await request.form(), archive.club
    if form.get("back"):
        values = {("privacy", "never_record"): None}
    else:
        names = list(dict.fromkeys(x[:80] for x in _lines(form, "names")))[:200]
        yaml_names = [" ".join(str(x).split()) for x in (club.yaml.get("privacy") or {}).get("never_record") or [] if str(x).strip()]
        values = {("privacy", "never_record"): None if names == yaml_names else names}
        if "treasurer_log_years" in form:  # the page's field; a request without it leaves the setting be
            values[("privacy", "treasurer_log_years")] = "forever" if form.get("forever") else num(form["treasurer_log_years"])
    try:
        if values.get(("privacy", "treasurer_log_years"), 7) is None:  # blank or not a number (None would mean "back to club.yaml's")
            raise ValueError("Give the years to keep the Treasurer's log, or tick Keep it forever.")
        club.save_site_settings(values)
    except ValueError as e:
        return RedirectResponse("/admin/site/privacy?error=" + quote(str(e)), status_code=303)
    _admin_log(request, site_privacy="club.yaml" if form.get("back") else "names",
               **({"treasurer_log_years": values[("privacy", "treasurer_log_years")]} if ("privacy", "treasurer_log_years") in values else {}))
    return RedirectResponse("/admin/site/privacy?note=" + quote("Saved."), status_code=303)


@app.post("/admin/site/club")
async def site_club(request: Request):
    """Club tab: name, callsign, time zone, short or full names; all saved together, or back to club.yaml's.
    Only what differs from club.yaml is kept, so later changes there still count for the rest."""
    mid, form, club = _site_admin(request), await request.form(), archive.club
    if form.get("back"):
        values = dict.fromkeys(CLUB_KEYS)
    else:
        name, call = " ".join((form.get("name") or "").split())[:80], (form.get("callsign", club.info.get("callsign")) or "").strip().upper()  # no field (the box was off): the saved one is kept
        try:
            if not name:
                raise ValueError("Give the club's name.")
            if call and not re.fullmatch(r"[A-Z0-9/]{3,12}", call):
                raise ValueError("The callsign is letters and digits, like N0CALL.")
        except ValueError as e:
            return RedirectResponse("/admin/site/club?error=" + quote(str(e)), status_code=303)
        names = form.get("names") or "short"
        if names not in ("short", "full"):
            return RedirectResponse("/admin/site/club?error=" + quote("Names: short or full."), status_code=303)
        try:
            classes = clean_lines(_lines(form, "license_classes"), "License classes", 20, 30, 1) if "license_classes" in form else club.license_classes  # no boxes: not a ham club
        except ValueError as e:
            return RedirectResponse("/admin/site/club?error=" + quote(str(e)), status_code=303)
        typed = {"name": name, "callsign": call, "names": names, "timezone": (form.get("timezone") or "").strip(),
                 **{k: " ".join((form.get(k) or "").split())[:n] for k, n in (("address", 150), ("phone", 40), ("website", 100))}}  # shown on papers such as the application
        yc = club.yaml.get("club") or {}
        base = {k: str(yc.get(k) or "").strip() for k in CLUB_KEYS} | {"timezone": str(yc.get("timezone") or "").strip() or _server_timezone(),
                                                                    "names": str(yc.get("names") or "short")}
        values = {k: None if v.lower() == base[k].lower() else v for k, v in typed.items()}  # only what differs is kept
        ham, yaml_ham = form.get("ham") == "1", yc.get("ham")
        values["ham"] = None if ham == (bool(yaml_ham) if yaml_ham is not None else bool(call)) else ham  # the default follows the callsign saved now
        values["license_classes"] = None if classes == clean_lines(yc.get("license_classes", DEFAULT_CLASSES), "License classes", 20, 30, 1) else classes
    try:
        club.save_site_settings({("club", k): v for k, v in values.items()})
    except ValueError as e:  # the start-up checks' words, for this page
        msg = str(e).replace("club.yaml club: ", "").replace(" (24-hour, in quotes)", "")
        msg = msg.replace("timezone: ", "Time zone: ")
        return RedirectResponse("/admin/site/club?error=" + quote(msg), status_code=303)
    _admin_log(request, site_club="club.yaml" if form.get("back") else ", ".join(k for k, v in values.items() if v is not None) or "club.yaml")
    app_name = " ".join((form.get("app_name") or "").split())[:60]
    if not form.get("back") and app_name != (branding._settings().get("name") or ""):  # its own setting (branding.json), not club.yaml's
        branding.set_name(app_name, mid)
        _admin_log(request, site_name=branding.name(club))
    note = "Saved."
    return RedirectResponse("/admin/site/club?note=" + quote(note), status_code=303)


SITE_PICTURES = {"logo": "Logo", "favicon": "Browser tab icon", "icon": "Phone home-screen icon"}


@app.post("/admin/site/picture/{kind}")
async def site_picture(request: Request, kind: str):
    """Upload one of the pictures (the logo also makes the icons that weren't uploaded on their own)."""
    _site_admin(request)
    if kind not in SITE_PICTURES:
        raise HTTPException(404)
    form = await request.form()
    f = form.get("file")
    data = await f.read(limits.max_upload() + 1) if f is not None and hasattr(f, "read") else b""
    try:
        await run_in_threadpool(branding.save, kind, data)
    except ValueError as e:
        return RedirectResponse("/admin/site?error=" + quote(str(e)), status_code=303)
    _admin_log(request, site_picture=f"{SITE_PICTURES[kind]}: uploaded")
    return RedirectResponse("/admin/site?note=" + quote(f"{SITE_PICTURES[kind]} saved."), status_code=303)


@app.get("/admin/site/colours/preview")
def site_colours_preview(request: Request, main: str = "", bar: str = ""):
    """The palette for colours being tried on Site (not saved): the preview shows it before Save."""
    _site_admin(request)
    light, dark, notes = theme.palette(main, bar or None)
    return {"light": light, "dark": dark, "notes": notes}


@app.post("/admin/site/colours")
def site_colours(request: Request, main: str = Form(""), own_bar: str = Form(""), bar: str = Form("")):
    mid = _site_admin(request)
    try:
        branding.set_colours(main, bar if own_bar else None, mid)
    except ValueError as e:
        return RedirectResponse("/admin/site?error=" + quote(str(e)) + "#colours", status_code=303)
    _admin_log(request, site_colours=f"{theme.valid(main)}" + (f", top bar {theme.valid(bar)}" if own_bar else ""))
    return RedirectResponse("/admin/site?note=" + quote("Colours saved.") + "#colours", status_code=303)


@app.post("/admin/site/colours/reset")
def site_colours_reset(request: Request):
    _site_admin(request)
    branding.reset_colours()
    _admin_log(request, site_colours="back to the default")
    return RedirectResponse("/admin/site?note=" + quote("Colours: back to the app's own blue.") + "#colours", status_code=303)


@app.post("/admin/site/backing")
def site_backing(request: Request, backing: str = Form("auto")):
    _site_admin(request)
    branding.set_backing(backing)
    _admin_log(request, site_backing=branding.BACKINGS.get(backing, "Automatic"))
    return RedirectResponse("/admin/site?note=" + quote("Saved: behind the logo, " + branding.BACKINGS.get(backing, "Automatic").lower() + "."), status_code=303)


@app.post("/admin/site/picture/{kind}/reset")
def site_picture_reset(request: Request, kind: str):
    _site_admin(request)
    if kind not in SITE_PICTURES:
        raise HTTPException(404)
    branding.reset(kind)
    _admin_log(request, site_picture=f"{SITE_PICTURES[kind]}: reset")
    return RedirectResponse("/admin/site?note=" + quote(f"{SITE_PICTURES[kind]}: back to the default."), status_code=303)


@app.get("/admin/stage", response_class=HTMLResponse)
def stage_page(request: Request, mid: str = Depends(real_me)):
    if not (STAGE and archive.club.is_admin(mid)):
        raise HTTPException(404)
    if not admin_mode(request):
        return RedirectResponse("/admin/confirm?next=/admin/stage", status_code=303)
    p = DATA / "stage-sync-status.json"
    return page(request, "stage.html", last=json.loads(p.read_text()) if p.exists() else None,
                paused=(DATA / "stage-sync-paused").exists(), waiting=(DATA / "stage-sync-request").exists())


@app.post("/admin/stage")
def stage_action(request: Request, action: str = Form(""), mid: str = Depends(real_me)):
    if not STAGE:
        raise HTTPException(404)
    _admin(mid)
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode first.")
    if action == "sync":
        (DATA / "stage-sync-request").write_text(mid)  # club-stage-sync.path starts the sync
    elif action in ("pause", "resume"):
        f = DATA / "stage-sync-paused"
        f.write_text(mid) if action == "pause" else f.unlink(missing_ok=True)
    _admin_log(request, stage=action)
    return RedirectResponse("/admin/stage", status_code=303)


@app.get("/preview/outbox")
def preview_outbox():
    return RedirectResponse("/admin/email", status_code=303)


ICONS = ("link", "globe", "video", "chat", "mail", "phone", "document", "form", "book", "news", "calendar", "map",
         "users", "radio", "antenna", "play", "code", "cart", "money", "info", "star")  # all drawn in _icons.html
@functools.cache
def brands() -> dict[str, list[str]]:
    """Simple Icons brand logos (slug -> [title, svg path]), stored in the package (deploy/update-simple-icons.py)."""
    return json.loads((Path(__file__).parent / "simple_icons.json").read_text())


def brand_path(name: str) -> str:
    """The svg path of a brand icon ("si:homeassistant"), or "" if there's no such logo."""
    return brands().get(name[3:], ["", ""])[1] if name.startswith("si:") else ""


templates.env.globals["brand_path"] = brand_path
templates.env.globals["icon_label"] = lambda name: brands().get(name[3:], [name])[0] if name.startswith("si:") else name


def valid_icon(icon: str) -> bool:
    return icon in ICONS or bool(brand_path(icon))


@app.get("/links/icons")
def link_icons_search(request: Request, q: str = "", mid: str = Depends(me)):
    """Brand logos matching q (name or slug), best first, for the Links editor's icon search."""
    if not admin_mode(request):
        raise HTTPException(403)
    q = " ".join(q.lower().split())
    key = re.sub(r"[^a-z0-9]", "", q)
    if len(key) < 2:
        return []
    hits = [(slug, t, p) for slug, (t, p) in brands().items() if key in slug or q in t.lower()]
    hits.sort(key=lambda h: (h[1].lower() != q and h[0] != key, not h[0].startswith(key), len(h[0]), h[0]))
    return [{"name": f"si:{slug}", "title": t, "path": p} for slug, t, p in hits[:40]]


SHOW = {"both": (True, True), "page": (True, False), "minutes": (False, True), "hidden": (False, False)}


# ---------------- calendar ----------------

@app.get("/calendar", response_class=HTMLResponse)
def calendar_page(request: Request, view: str = "agenda", start: str = "", month: str = "", weeks: str = "8", error: str = "",
                  mid: str = Depends(me)):
    """Agenda (from a day, 8 weeks or more) or month grid: club calendars, chow nights and birthdays."""
    return _calendar(request, view, start, month, mid, weeks, error)


@app.get("/calendar/public", response_class=HTMLResponse)
def calendar_public(request: Request, view: str = "agenda", start: str = "", month: str = "", weeks: str = "8"):
    """The calendars an admin made public, for anyone (no chow, no birthdays)."""
    if not calview.public_kinds(archive.club):
        raise HTTPException(404)
    return _calendar(request, view, start, month, None, weeks)


CALENDAR_NOTES = {"chow-busy": "Chow was already set for the new date, so the old date's chow stays where it was. Fix it on the Chow page."}  # codes, never text from the link
AGENDA_WEEKS = {8: "8 weeks", 13: "3 months", 26: "6 months", 52: "a year"}


def _calendar(request: Request, view: str, start: str, month: str, mid: str | None, weeks: str = "8", error: str = "") -> HTMLResponse:
    weeks = num(weeks) if num(weeks) in AGENDA_WEEKS else 8
    today = dt.date.today()
    try:
        first = dt.date.fromisoformat(month + "-01") if month else today.replace(day=1)
        start_day = dt.date.fromisoformat(start) if start else today
    except ValueError:
        raise HTTPException(404)
    if not (1900 <= first.year <= 2200 and 1900 <= start_day.year <= 2200):  # past the ends of what dates can hold
        raise HTTPException(404)
    ws = 0 if prefs.settings(mid)["week_start"] == "monday" else 6  # the weekday a week starts on (Monday is 0)
    if view == "month":
        lo = first - dt.timedelta(days=(first.weekday() - ws) % 7)
        last = (first + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
        hi = last + dt.timedelta(days=(ws + 6 - last.weekday()) % 7)
    else:
        view, lo, hi = "agenda", start_day, start_day + dt.timedelta(days=7 * weeks - 1)
    public = mid is None
    items, _ = calview.entries(archive.club, archive, mid, lo, hi, public=public)
    by_day: dict[dt.date, list] = {}
    for e in items:
        for d in e.days(lo, hi):
            by_day.setdefault(d, []).append(e)
    kinds = {k: v for k, v in calview.kinds(archive.club).items() if not public or k in calview.public_kinds(archive.club)}
    series = {e["id"]: e for e in events.load() if e.get("repeat")}
    repeats = {k: events.repeat_label(e["start"], e["repeat"]) for k, e in series.items()}
    for x in items:  # the window's Previous and Next occurrence
        if x.key and x.id in series:
            e = series[x.id]
            x.near = tuple((y.isoformat(), events.occurrence(e, y)["start"][:10]) if y else None for y in events.nearby(e, dt.date.fromisoformat(x.key)))
    return page(request, "calendar.html", view=view, lo=lo, hi=hi, first=first, today=today, by_day=by_day, note=CALENDAR_NOTES.get(request.query_params.get("note", ""), ""), public=public,
                items=items, chat_cancel=webhooks.active("meeting_cancelled"), chat_move=webhooks.active("meeting_moved"), repeats=repeats, weekdays=[dt.date(2024, 1, 1 + (ws + i) % 7).strftime("%a") for i in range(7)],
                kinds=kinds, base="/calendar/public" if public else "/calendar", scopes=events.SCOPES,
                can_edit=not public and can_edit_calendar_now(request), can_moderate=not public and moderates(request),
                can_attach=(attach := not public and manages_business(request)),
                open_items=_open_unattached() if attach else [], member_names=_member_names() if attach else [],
                prev_month=(first - dt.timedelta(days=1)).strftime("%Y-%m"), next_month=(first + dt.timedelta(days=32)).strftime("%Y-%m"),
                timedelta=dt.timedelta, weeks=weeks, agenda_weeks=AGENDA_WEEKS, error=error)


def _open_unattached() -> list[tuple[str, str]]:
    """Open business items not yet on an event, for the calendar's Attach box: (id, first line)."""
    return [(x["id"], richtext.title(x["text"])[:80]) for x in business.load()["items"] if x["status"] == "open" and not x.get("event")]


def _member_names() -> list[str]:
    return sorted(m.name for m in archive.club.members.values() if m.status.lower() not in ("inactive", "silent key"))


@app.post("/business/attach")
def business_attach(request: Request, item: str = Form(...), event: str = Form(...), back: str = Form(""), mid: str = Depends(me)):
    """The calendar's Attach box: an open business item onto one date of an event."""
    if not manages_business(request):
        raise HTTPException(403, "Only officers can attach business items to an event.")
    return business_change(request, lambda s: business.edit(s, item, mid, event=event), back=back if back.startswith("/calendar") else "/business")


def _feed_url(request: Request, path: str) -> str:
    """The feed's address on the app's HTTPS name, which calendar services (Google, Outlook) can reach."""
    return f"https://{authn.rp_id}{path}" if authn.rp_id and not PREVIEW else str(request.base_url).rstrip("/") + path


@app.get("/calendar/changes", response_class=HTMLResponse)
def calendar_changes(request: Request, p: str = Query("1", alias="page"), per: str = "", mid: str = Depends(moderator)):
    """Who changed what on the club calendars (calendar-log.jsonl), newest first."""
    return page(request, "calendar_changes.html", pg=paginate(events.history(5000), p, per, 50), cals=events.CALS)


@app.get("/calendar/subscribe", response_class=HTMLResponse)
def calendar_subscribe(request: Request, mid: str = Depends(me)):
    kinds = calview.kinds(archive.club)
    return page(request, "calendar_subscribe.html", private=_feed_url(request, f"/calendar/feed/{calview.feed_token(mid)}.ics"), kinds=kinds,
                public=_feed_url(request, "/calendar/public.ics") if calview.public_kinds(archive.club) else None,
                public_page=_feed_url(request, "/calendar/public") if calview.public_kinds(archive.club) else None)


@app.post("/calendar/subscribe/reset")
def calendar_subscribe_reset(mid: str = Depends(me)):
    calview.feed_token(mid, reset=True)
    return RedirectResponse("/calendar/subscribe", status_code=303)


def _ics(items: list, name: str, members: bool = False) -> Response:
    return Response(calview.ics(items, name, archive.club.timezone, members),
                    media_type="text/calendar; charset=utf-8", headers={"Cache-Control": "private, max-age=900"})


@app.get("/calendar/feed/{token}.ics")
def calendar_feed(token: str, show: str = ""):
    """A member's private feed: the club calendars, chow nights and shared birthdays, a month back and a year ahead.
    show=events,chow (any of calview.KINDS) narrows it; empty means everything."""
    mid = calview.member_for_feed(token)
    if not mid or not authn.is_active(mid):
        raise HTTPException(404)
    today = dt.date.today()
    items, _ = calview.entries(archive.club, archive, mid, today - dt.timedelta(days=31), today + dt.timedelta(days=365))
    if kinds := [k for k in show.split(",") if k in calview.KINDS]:
        items = [e for e in items if e.kind in kinds]
    name = " & ".join(calview.KINDS[k] for k in kinds) if 0 < len(kinds) < 3 else "calendar"
    return _ics(items, f"{archive.club.label} {name}", members=True)


@app.get("/calendar/public.ics")
def calendar_public_feed():
    if not calview.public_kinds(archive.club):
        raise HTTPException(404)
    today = dt.date.today()
    items, _ = calview.entries(archive.club, archive, None, today - dt.timedelta(days=31), today + dt.timedelta(days=365), public=True)
    return _ics(items, f"{archive.club.label} events")


def _club_tz() -> str:
    return archive.club.timezone


def can_edit_calendar_now(request: Request) -> bool:
    return archive.club.can_edit_calendar(request.state.member) or admin_mode(request)


def _calendar_editor(request: Request) -> None:
    if not can_edit_calendar_now(request):
        raise HTTPException(403, "Only members whose role allows it can change the club calendars.")


def _delete_notes(request: Request, id: str, d: str) -> tuple | None:
    """What Delete does to the business items tied to this event, for the form, once: (each item with its date; None, or
    the scopes refused to this member ("": all of them); whether one meeting night's items stay tied: deleting it is a cancel)."""
    try:
        e = events.get(events.load(), id)
    except KeyError:
        return None
    rep, items = bool(e.get("repeat")) and bool(d), business.load()["items"]
    scopes = list(events.SCOPES.items()) if rep else [("all", "")]
    seen, bad, stays = {}, [], False
    for scope, label in scopes:
        tied = _tied(e, d, scope, items)
        seen.update({x["id"]: x for x in tied})
        if scope == "this" and rep and e.get("meeting"):
            stays = bool(tied)
        elif tied and not _owns_all(request, tied):
            bad.append(label)
    if not seen:
        return None
    rows = [f"{richtext.title(x['text'])[:80]} — {show_date(x['event']['date'], 'day')}" for x in sorted(seen.values(), key=lambda x: x["event"]["date"])]
    return rows, None if not bad else "" if len(bad) == len(scopes) else " for " + " or ".join(bad), stays


def _event_form(request: Request, f: dict, id: str = "", d: str = "", error: str = "", repeats: bool = False, status: int = 200, untie: str = ""):
    try:
        day = dt.date.fromisoformat((f.get("date") or "")[:10])
    except ValueError:  # none, or a refused one that isn't a date
        day = dt.date.today()
    r = page(request, "calendar_edit.html", f=f, id=id, d=d, del_items=_delete_notes(request, id, d) if id else [], cals=events.CALS, error=error, untie=untie, repeats=repeats, scopes=events.SCOPES,
             repeat_choices=_repeat_choices(day.isoformat()), wd=str(day.weekday()), zones=events.ZONES, club_tz=_club_tz(),
             plugin_links=[(label, base_url(request, to_self=True) + url if url.startswith("/") else url) for label, url in plugins.calendar_links(archive.club)])
    r.status_code = status
    return r


def _repeat_choices(day: str) -> list[tuple[str, str, str, str]]:
    """The Repeat row's last menu (value, unit, words, the weekdays it's for: "" for any), worded for the start day:
    "every [month] [on the 2nd Tuesday]", "every [week] [on Tuesday & Thursday]" (offered only for a Tuesday or Thursday)."""
    d = dt.date.fromisoformat(day[:10])
    th = lambda x: f"{x}{'th' if 10 <= x % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(x % 10, 'th')}"
    nth = events.ORDINAL.get((d.day - 1) // 7 + 1, "last")
    sets = [(k, "week", "on weekdays" if k == "weekdays" else "on " + events._and([events.DAYNAMES[x] for x in v]), ",".join(map(str, v)))
            for k, v in events.WEEKSETS.items()]
    return [("daily", "day", "every day", ""), ("weekly", "week", f"on {d:%A}", ""), *sets, ("weekly_days", "week", "on (select days)", ""),
            ("monthly", "month", f"on the {th(d.day)}", ""), ("monthly_weekday", "month", f"on the {nth} {d:%A}", ""), ("monthly_last", "month", f"on the last {d:%A}", ""),
            ("monthly_weeks", "month", f"on some {d:%A}s (pick the weeks)", ""), ("yearly", "year", f"on {d:%B} {d.day}", ""),
            ("yearly_weekday", "year", f"on the {nth} {d:%A} of {d:%B}", "")]


@app.get("/calendar/edit", response_class=HTMLResponse)
def calendar_edit(request: Request, id: str = "", d: str = "", date: str = "", cal: str = "events", scope: str = "", mid: str = Depends(me)):
    """Add an event (no id), or change one (on date d, for a repeating event: scope is which dates, picked on the
    Calendar's Edit; not given, the form asks on Save)."""
    _calendar_editor(request)
    if not id:
        try:
            day = dt.date.fromisoformat(date).isoformat()
        except ValueError:  # none given (or not a date): today
            day = dt.date.today().isoformat()
        return _event_form(request, {"cal": cal if cal in events.CALS else "events", "date": day})
    try:
        e = events.get(events.load(), id)
    except KeyError:
        raise HTTPException(404, "That event isn't on the calendar any more.")
    try:
        f = events.form_values(e, d or None) | {"scope": scope if scope in events.SCOPES and d and e.get("repeat") else ""}
        return _event_form(request, f, id, d, repeats=bool(e.get("repeat")))
    except ValueError:  # d isn't a date
        raise HTTPException(404)


ASK_OFFICER = "Ask an officer to delete this date: it has business items tied to it."
class Untying(ValueError):
    """A calendar change the member may make, but that takes business items off their event dates: asked first. `ids`: those items."""
    def __init__(self, msg: str, ids: str):
        super().__init__(msg)
        self.ids = ids


def _refuse_untying(request: Request, evs: list[dict], items: list[dict], run, ok: str = "") -> None:
    """Run a calendar change (`run(evs, items)`) on copies, and refuse it (ValueError, listing them) when it would take the
    event date away from business items that aren't all the member's own: only an officer may, as with Delete. Anyone who
    may is asked first (Untying), unless `ok` (the form's untie_ok) already names every one of those items."""
    import copy
    evs2, items2 = copy.deepcopy(evs), copy.deepcopy(items)
    run(evs2, items2)
    gone = [x for x, y in zip(items, items2) if x.get("event") and "event" not in y]
    if not gone:
        return
    rows = "; ".join(f"{richtext.title(x['text'])[:80]} ({show_date(x['event']['date'], 'day')})" for x in gone)
    if not _owns_all(request, gone):
        raise ValueError(f"Ask an officer to make this change: it would take business items off their event dates: {rows}.")
    ids = ",".join(x["id"] for x in gone)
    if not set(ids.split(",")) <= set(ok.split(",")):  # an item tied since they agreed asks again
        raise Untying(f"This takes business items off their event dates: {rows}. They stay on the Business page, no longer tied to an event.", ids)


MEETING_LEADERS = "Meeting nights are cancelled or moved with Cancel or Move, by a meeting leader; only a leader can change a meeting series."


@app.post("/calendar/save")
async def calendar_save(request: Request, mid: str = Depends(me)):
    _calendar_editor(request)
    f = dict((await request.form()).items())
    if f.get("allday"):  # the form's All day: its time boxes are only hidden, so their values are dropped here
        f["time"] = f["end_time"] = ""
    eid, d, cal, scope = f.get("id", ""), f.get("d", ""), f.get("cal", ""), f.get("scope") or "all"
    if cal not in events.CALS or scope not in events.SCOPES:
        raise HTTPException(404)
    try:
        v = events.from_form(f, _club_tz())
        if eid and d and scope == "this":  # one date: the form leaves out the Repeat row; the series' stays
            v["repeat"] = events.get(events.load(), eid).get("repeat")
        meeting = bool(f.get("meeting")) and cal == "events" and bool(v["repeat"])  # a repeating Club events entry
        if meeting or eid:
            v["meeting"] = meeting
        if meeting and archive.club.has("chow"):
            v["chow"] = bool(f.get("chow"))
        with events.locked(), business.locked():  # items attached to the event's dates follow it
            evs, s = events.load(), console.business_state(archive)
            if not can_lead_now(request) and (f.get("meeting") or (eid and events.get(evs, eid).get("meeting"))):
                raise ValueError(MEETING_LEADERS)
            if eid:
                _refuse_untying(request, evs, s["items"], lambda e2, i2: events.change(e2, eid, d or None, cal, v, scope, i2), f.get("untie_ok", ""))
                events.change(evs, eid, d or None, cal, v, scope, s["items"])
                action = "changed" if not d else {"this": "changed one date of", "following": "changed this and following dates of",
                                                  "all": "changed every date of"}[scope]
            else:
                events.add(evs, cal, v, mid)
                action = "added"
            events.save(evs)
            business.save(s)
    except ValueError as x:
        return _event_form(request, f, eid, d, str(x), repeats=bool(f.get("was_repeating")), status=400, untie=getattr(x, "ids", ""))
    except KeyError:
        raise HTTPException(404, "That event isn't on the calendar any more.")
    events.log(mid, action, {"cal": cal, **v})
    return RedirectResponse(f"/calendar?start={v['start'][:10]}", status_code=303)


@app.post("/calendar/delete")
def calendar_delete(request: Request, id: str = Form(...), d: str = Form(""), scope: str = Form("all"), mid: str = Depends(me)):
    _calendar_editor(request)
    if scope not in events.SCOPES:
        raise HTTPException(404)
    try:
        series = events.get(events.load(), id)
    except KeyError:
        raise HTTPException(404, "That event isn't on the calendar any more.")
    if series.get("meeting"):
        if not can_lead_now(request):
            return RedirectResponse(f"/calendar?error={quote(MEETING_LEADERS)}", status_code=303)
        if d and scope == "this":  # one night of a meeting series is a Cancel: members, hooks and chow hear of it
            try:
                meetings.cancel(archive.club, id, d, "", mid, base_url(request))
            except ValueError as x:
                return RedirectResponse(f"/calendar?error={quote(str(x))}", status_code=303)
            return RedirectResponse(f"/calendar?start={dt.date.fromisoformat(d)}", status_code=303)  # d is a real date: cancel checked it
    with events.locked(), business.locked():  # items attached to a deleted date become ordinary business items
        evs, s = events.load(), console.business_state(archive)
        if not _owns_all(request, _tied(series, d, scope, s["items"])):
            return RedirectResponse(f"/calendar?error={quote(ASK_OFFICER)}", status_code=303)
        try:
            e = events.delete(evs, id, d or None, scope, s["items"])
        except KeyError:
            raise HTTPException(404, "That event isn't on the calendar any more.")
        events.save(evs)
        business.save(s)
    events.log(mid, "deleted" if not d else {"this": "deleted one date of", "following": "deleted this and following dates of",
                                             "all": "deleted every date of"}[scope], e)
    return RedirectResponse("/calendar", status_code=303)


@app.post("/calendar/meeting/{what}")
def calendar_meeting(request: Request, what: str, id: str = Form(...), d: str = Form(...), reason: str = Form(""),
                     date: str = Form(""), time: str = Form(""), tie: Annotated[list[str] | None, Form()] = None, mid: str = Depends(me)):
    """Cancel a meeting date, move it to another day and time, or put it back (what: cancel, move, restore)."""
    _calendar_editor(request)
    if not can_lead_now(request):  # calendar editors edit events; calling off a meeting night is the leaders' call
        raise HTTPException(403, "Only officers and meeting leaders can cancel or move a meeting.")
    if what not in ("cancel", "move", "restore"):
        raise HTTPException(404)
    club, url, notes = archive.club, base_url(request), []
    try:
        if what == "cancel":
            # only an officer, or whoever owns every tied item, may untie or drop them (the form hides the choice from anyone else;
            # checked inside the lock, on the items as they are then); each item's choice is "untie:ID" or "drop:ID" (kept tied if there is none)
            pick = lambda how: [t[len(how) + 1:] for t in tie or [] if t.startswith(how + ":")]
            meetings.cancel(club, id, d, reason, mid, url, pick("untie"), pick("drop"), may=lambda tied: _owns_all(request, tied))
        elif what == "move":
            meetings.move(club, id, d, date, time, reason, mid, url, notes)
        else:
            meetings.restore(club, id, d, mid, url, notes)
    except KeyError:
        raise HTTPException(404, "That event isn't on the calendar any more.")
    except ValueError as x:
        return RedirectResponse(f"/calendar?error={quote(str(x))}", status_code=303)
    note = f"&note={notes[0]}" if notes else ""  # a code from CALENDAR_NOTES
    return RedirectResponse(f"/calendar?start={dt.date.fromisoformat(d)}{note}", status_code=303)  # d is a real date: checked above


@app.get("/calendar/import", response_class=HTMLResponse)
def calendar_import_form(request: Request, mid: str = Depends(me)):
    _calendar_editor(request)
    return page(request, "calendar_import.html", cals=events.CALS, report=None,
                since=(dt.date.today() - dt.timedelta(days=365)).isoformat())


@app.post("/calendar/import", response_class=HTMLResponse)
async def calendar_import(request: Request, mid: str = Depends(me)):
    """Add the events of an .ics file (exported from Google, Outlook, Apple...) to one of the club calendars."""
    _calendar_editor(request)
    form = await request.form()
    cal, f, kept = form.get("cal", ""), form.get("file"), form.get("ics")  # kept: the file's text, sent back by Import anyway
    picked = f is not None and hasattr(f, "read") and bool(f.filename)
    if cal not in events.CALS or not (picked or isinstance(kept, str)):
        raise HTTPException(400, "Pick a calendar and an .ics file.")
    name = f.filename if picked else str(form.get("filename", ""))[:200]
    raw = await f.read(limits.max_upload() + 1) if picked else kept.encode()
    try:
        if len(raw) > limits.max_upload():
            raise ValueError(f"That file is over {limits.upload_mb()} MB.")
        text = raw.decode("utf-8-sig")
        if "BEGIN:VCALENDAR" not in text[:2000].upper():
            raise ValueError("That isn't an .ics calendar file.")
        since = dt.date.fromisoformat(form.get("since") or "1900-01-01")
    except (UnicodeDecodeError, ValueError) as x:
        return page(request, "calendar_import.html", cals=events.CALS, report=None, error=str(x) if isinstance(x, ValueError) else
                    "That file isn't text; is it an .ics file?", since=form.get("since", ""))
    others_ok, untie_ok = bool(form.get("others_ok")), form.get("untie_ok", "")  # answers to the questions below, carried along as asked
    again = {"cals": events.CALS, "report": None, "cal": cal, "since": form.get("since", ""), "ics": text, "filename": name, "others": others_ok,
             "untie": untie_ok}
    try:
        with events.locked(), business.locked():  # a re-import can take an item's date away
            evs, s = events.load(), console.business_state(archive)
            run = lambda e2, i2: events.import_ics(e2, text, cal, mid, archive.club.timezone, since, i2, others_ok=others_ok)
            _refuse_untying(request, evs, s["items"], run, untie_ok)
            report = run(evs, s["items"])
            if report["elsewhere"]:  # asked first: nothing is saved
                from collections import Counter
                n = Counter(events.CALS[c] for _t, c in report["elsewhere"])
                where = " and ".join(c if len(n) == 1 else f"{c} ({k})" for c, k in n.items())
                k = len(report["elsewhere"])
                return page(request, "calendar_import.html", **{**again, "others": True}, ask=f"To add them to {events.CALS[cal]} as well, press Import anyway.",
                            error=f"{k} of the file's events {'is' if k == 1 else 'are'} already on {where}, with the same title on the same day. "
                                  "Nothing was imported.")
            events.save(evs)
            business.save(s)
    except ValueError as x:
        ids = getattr(x, "ids", "")
        return page(request, "calendar_import.html", **{**again, "untie": ids or untie_ok}, error=str(x), ask="To go ahead, press Import anyway." if ids else "")
    events.log(mid, f"imported {len(report['added'])} new and {len(report['updated'])} updated events into", {"cal": cal, "title": name})
    return page(request, "calendar_import.html", cals=events.CALS, report=report, cal=cal, since=form.get("since", ""))


@app.get("/links", response_class=HTMLResponse)
def links(request: Request, edit: int = 0, error: str = ""):
    return page(request, "links.html", edit=bool(edit and admin_mode(request)), error=error, icons=ICONS, guesses=LINK_ICONS)


@app.post("/links")
async def links_save(request: Request, mid: str = Depends(me)):
    """Admins (in admin mode) choose the links, their icons, their order, and where each shows."""
    if not admin_mode(request):
        raise HTTPException(403, "Turn on admin mode to edit the club links.")
    form = await request.form()
    if "label" not in form:  # the page always sends its rows (blank ones clear the links): this one wasn't from it
        raise HTTPException(400, "No links were sent, so nothing was changed.")
    rows = zip(form.getlist("label"), form.getlist("url"), form.getlist("icon"), form.getlist("show"))
    out = []
    own = tuple(f"https://{n}/" for n in authn.names)
    for label, url, icon, show in rows:
        label, url = label.strip(), url.strip()
        if not label and not url:
            continue
        if url.lower().startswith(own):  # a page of this app (on any of its names): kept as /page, so it follows the app if it moves
            url = url[url.index("/", 8):]
        page_link = url.startswith("/") and _safe_next(url) == url and not re.search(r"\s", url)  # never //host or /\host
        if not label or not (page_link or re.match(r"^(https?://\S+|mailto:\S+@\S+|tel:[+\d][\d ()-]*)$", url)):
            return RedirectResponse("/links?edit=1&error=" + quote(f"Each link needs a name and an address starting with https://, mailto:, tel: or / for a page of this app ({label or url})."), status_code=303)
        page_, minutes_ = SHOW.get(show, (True, True))
        out.append({"label": label[:80], "url": url[:500], **({"icon": icon} if valid_icon(icon) else {}), "page": page_, "minutes": minutes_})
    archive.club.save_links(out[:40])
    _admin_log(request, links=[x["label"] for x in out])
    return RedirectResponse("/links", status_code=303)


@app.get("/stats", response_class=HTMLResponse)
def stats(request: Request, period: str = "", p: str = Query("1", alias="page"), per: str = ""):
    """Attendance for a period: this year (default), the last 6 or 12 months, all time, or one year."""
    ms, period, label = by_period(period)
    st = archive.stats(ms)
    return page(request, "stats.html", s=st, pg=paginate(st["rows"], p, per, 10),
                period=period, label=label, years=years())


def _application_of(mid: str) -> dict | None:
    """A member's own application, while it's kept."""
    return next((a for a in applications.load()["items"] if a["state"] == "member" and a.get("member") == mid and a.get("form")), None)


def _sees_applications(request: Request) -> bool:
    return archive.club.may(request.state.member, "applications") or admin_mode(request)


def _sends_applications(request: Request) -> bool:
    return _sees_applications(request) or archive.club.keeps_roster(request.state.member)


@app.get("/guests", response_class=HTMLResponse)
def guests(request: Request, note: str = "", error: str = ""):
    gs, sends = archive.guests(), _sends_applications(request)
    ready = {g["name"] for g in membership.ready_guests(gs, int(archive.club.info.get("invite_after_visits", 3)))} if sends else set()
    items = applications.load()["items"] if sends else []
    return page(request, "guests.html", today=dt.datetime.now(ZoneInfo(archive.club.timezone)).date().isoformat(), guests=gs, note=note, error=error, sends=sends, sees=_sees_applications(request), prints=_prints_applications(request), ready=ready,
                adds=archive.club.keeps_roster(request.state.member) or admin_mode(request),
                apps=(apps := {g["name"]: a for g in gs if (a := applications.for_guest(items, g["name"]))}), app_step=applications.state_label,
                earlier={g["name"]: [(x["id"], applications.state_label(x), dt.datetime.fromtimestamp(x.get("ended") or x.get("updated") or x["sent"], ZoneInfo(archive.club.timezone)).date().isoformat())
                                     for x in sorted(items, key=lambda x: x["sent"], reverse=True) if x is not apps.get(g["name"]) and x.get("form") and applications._same(x["guest"], g["name"])]
                         for g in gs},  # a guest's earlier rounds, newest first, while they're kept
                signable=applications.signable, invited=applications.invited, now=time.time(),
                likely={a["id"]: applications.likely_sponsors(archive.club, a["sponsor"]["typed"], a["sponsor"].get("not_me", ""))
                        for a in apps.values() if a["state"] == "submitted" and not a["sponsor"]["id"] and a["sponsor"]["typed"]},
                actives=sorted(((m.id, m.name) for m in archive.club.members.values() if m.status.lower() == "active"), key=lambda c: c[1].lower()))


@app.post("/applications/{aid}/ask")
async def application_ask(request: Request, aid: str):
    """Pick the member to ask when the sponsor the applicant typed matched no one (or none was named)."""
    if not _sends_applications(request):
        raise HTTPException(403)
    try:
        await run_in_threadpool(applications.ask_sponsor, archive.club, aid, str((await request.form()).get("member") or ""), base_url(request))
    except ValueError as e:
        return RedirectResponse("/guests?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/guests?note=" + quote("They have been asked."), status_code=303)


@app.post("/applications/{aid}/paper-sponsor")
async def application_paper_sponsor(request: Request, aid: str):
    """A paper application's sponsor, once they have signed the paper form: a candidate at once."""
    if not _sees_applications(request):
        raise HTTPException(403)
    form = await request.form()
    try:
        await run_in_threadpool(applications.sponsor_at_meeting, archive.club, aid, str(form.get("member") or ""), False,
                                str(form.get("signed_on") or ""), request.state.member, handles=True)
    except ValueError as e:
        return RedirectResponse("/guests?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/guests?note=" + quote("The sponsor is recorded: a candidate."), status_code=303)


@app.post("/applications/paper")
async def application_paper(request: Request):
    """Paper application received: a regular guest's paper form, recorded so it follows the online path."""
    if not _sees_applications(request):
        raise HTTPException(403, "Only those who receive applications can record one.")
    form = await request.form()
    guest = str(form.get("guest") or "")
    try:
        if guest not in {g["name"] for g in membership.ready_guests(archive.guests(), int(archive.club.info.get("invite_after_visits", 3)))}:
            raise ValueError("That guest hasn't visited enough yet.")
        a = await run_in_threadpool(applications.record_paper, archive.club, guest, str(form.get("sponsor") or ""), str(form.get("signed_on") or ""),
                                     base_url(request), request.state.member, received=str(form.get("received") or ""))
        await run_in_threadpool(_make_paper, a["id"])
    except ValueError as e:
        return RedirectResponse("/guests?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/guests?note=" + quote(f"{guest}'s paper application is recorded: "
                            + ("a candidate." if a["state"] == "candidate" else f"{archive.club.name(a['sponsor']['id'])} has been asked to confirm."
                               if a["sponsor"]["id"] else "no sponsor yet. When they have one, pick them under Their sponsor.")), status_code=303)


@app.post("/applications/{aid}/withdraw")
def application_withdraw(request: Request, aid: str):
    if not _sees_applications(request):
        raise HTTPException(403)
    a = next((x for x in applications.load()["items"] if x["id"] == aid), None)
    if not a or a["state"] not in ("sent", "submitted", "declined", "candidate"):
        return RedirectResponse("/guests?error=" + quote("That application can't be withdrawn."), status_code=303)
    applications.withdraw(aid, club=archive.club, by=request.state.member)
    return RedirectResponse("/guests?note=" + quote("Withdrawn."), status_code=303)


@app.post("/guests/apply")
async def guests_apply(request: Request):
    """Send a guest who has visited enough their application link, to the address typed."""
    if not _sends_applications(request):
        raise HTTPException(403, "Only those who keep the roster or receive applications can send one.")
    form, club = await request.form(), archive.club
    guest = str(form.get("guest") or "")
    gs = archive.guests()
    ready = {g["name"] for g in membership.ready_guests(gs, int(club.info.get("invite_after_visits", 3)))}
    try:
        if guest not in ready:
            raise ValueError("That guest hasn't visited enough yet.")
        visits = next(len(g["visits"]) for g in gs if g["name"] == guest)
        await run_in_threadpool(applications.send, club, guest, str(form.get("email") or ""), base_url(request), visits=visits)
    except ValueError as e:
        return RedirectResponse("/guests?error=" + quote(str(e)), status_code=303)
    except Exception:  # noqa: BLE001
        _log.exception("couldn't email an application link")
        return RedirectResponse("/guests?error=" + quote("The email couldn't be sent. Try again."), status_code=303)
    return RedirectResponse("/guests?note=" + quote("Sent. The link works for "
                            f"{club.membership['link_days']} days and replaces any earlier one."), status_code=303)


def _prints_applications(request: Request) -> bool:
    return _sends_applications(request) or archive.club.can_lead(request.state.member)


@app.get("/applications/blank")
def application_blank(request: Request):
    """The blank application to print, for a guest who'd rather fill in paper: it holds nobody's details."""
    if not _prints_applications(request):
        raise HTTPException(403, "Only those who lead meetings, keep the roster or receive applications can print one.")
    return Response(pdfmod.application_blank(archive.club, authn.rp_id), media_type="application/pdf",
                    headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="membership-application.pdf"'})


@app.get("/applications/{aid}/pdf")
def application_pdf(request: Request, aid: str):
    """The kept application: for those who receive them, and the member it's about."""
    a = next((x for x in applications.load()["items"] if x["id"] == aid and x.get("form")), None)
    if not a or not (_sees_applications(request) or a["state"] == "member" and a.get("member") == request.state.member):
        raise HTTPException(404)
    return Response(papers.read(archive.club, a["id"], authn.rp_id), media_type="application/pdf",
                    headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="membership-application-{a["id"]}.pdf"'})


@app.post("/applications/{aid}/sign")
async def application_sign(request: Request, aid: str):
    """An officer signs one of the club's own lines on an application (or prints it and signs in pen instead)."""
    if not _sees_applications(request):
        raise HTTPException(403)
    line = num((await request.form()).get("line"))
    try:
        a = await run_in_threadpool(applications.sign_line, archive.club, aid, request.state.member, -1 if line is None else line)
    except ValueError as e:
        a = next((x for x in applications.load()["items"] if x["id"] == aid), None)
        back = "/guests" if not a or a["state"] != "member" or a["member"] not in archive.club.members else archive.club.member_url(a["member"])
        return RedirectResponse(f"{back}?error=" + quote(str(e)), status_code=303)
    back = archive.club.member_url(a["member"]) if a["state"] == "member" and a["member"] in archive.club.members else "/guests"
    return RedirectResponse(f"{back}?note=" + quote("Signed."), status_code=303)


def _mine_to_sponsor(request: Request, aid: str) -> dict:
    a = next((x for x in applications.load()["items"] if x["id"] == aid), None)
    me = request.state.member
    if not a or not a.get("sponsor") or me not in (a["sponsor"]["id"], a["sponsor"].get("likely"), a["sponsor"].get("not_me"), *a["sponsor"].get("declined", [])):
        raise HTTPException(404)  # only the sponsor named sees it (or the one member it may be, asked to claim it)
    return a


@app.get("/applications/{aid}/sponsor", response_class=HTMLResponse)
def sponsor_page(request: Request, aid: str):
    a = _mine_to_sponsor(request, aid)  # the words on the form as it was signed
    r = page(request, "sponsor.html", a=a, sigfont=prefs.settings(request.state.member)["signature"], confirms=richtext.render((a.get("doc") or {}).get("confirms") or ""))
    r.headers["Cache-Control"] = "no-store"
    return r


@app.post("/applications/{aid}/sponsor")
async def sponsor_answer(request: Request, aid: str, background: BackgroundTasks):
    back = f"/applications/{_mine_to_sponsor(request, aid)['id']}/sponsor"  # the stored id, not the one in the address
    yes = (await request.form()).get("answer") == "yes"
    try:
        a = applications.sponsor_answer(archive.club, aid, request.state.member, yes)
    except ValueError:
        return RedirectResponse(back, status_code=303)
    background.add_task(applications.notify_sponsor_answered, archive.club, a, base_url(request))
    return RedirectResponse(back, status_code=303)


def _form_hints(m: dict) -> dict:
    """The hints the form shows: a built-in "leave it empty" one under a callsign or sponsor the club requires would contradict it."""
    return {**m["hints"], **{k: "" for k in ("callsign", "sponsor") if m["fields"][k] == "required" and m["hints"][k] == DEFAULT_HINTS[k]}}


def _apply_page(request: Request, token: str, a: dict | None, form=None, error: str = "", status: int = 200) -> HTMLResponse:
    r = page(request, "apply.html", a=a, form=form or {}, error=error, token=token, code=applications.code_wanted(a, str((form or {}).get("email") or "")), classes=[*archive.club.license_classes, applications.NO_LICENSE],
             qh=applications.qhash(archive.club), sigfont=signatures.pick(), statement=richtext.render(applications.statement(archive.club, archive.club.membership["statement"])),  # no names: a public page
             welcome=richtext.render(applications.statement(archive.club, archive.club.membership["welcome"], guest=(a or {}).get("guest", ""))), requirements=richtext.render(applications.statement(archive.club, archive.club.membership["requirements"])), has_bylaws=(DATA / "bylaws.md").exists(), fields=archive.club.membership["fields"],
             share=applications.shareable(archive.club.membership["fields"]) if archive.club.membership["directory"] else [], hints=_form_hints(archive.club.membership), accept=archive.club.membership["accept"], questions=archive.club.membership["questions"], conds=applications.conditions(archive.club.membership["questions"], question_details(archive.club.membership["fields"], archive.club.license_classes if archive.club.ham else None)), today=dt.date.today())
    r.status_code = status
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/apply/{token}", response_class=HTMLResponse)
def apply_form(request: Request, token: str):
    a = applications.find(token)
    if not a:  # a link the app never sent
        _bad_link(request, "application link")
    ok = a if applications.usable(a) else None
    return _apply_page(request, token, ok, {"name": ok["guest"], "email": ok["email"]} if ok else None, status=200 if ok else 404)


@app.get("/apply/{token}/bylaws", response_class=HTMLResponse)
def apply_bylaws(request: Request, token: str):
    """The bylaws for an applicant, while their link works (members-only otherwise); a bad link is a bad link."""
    a = applications.find(token)
    if not a:
        _bad_link(request, "application link")
    if not applications.usable(a):
        return _apply_page(request, token, None, status=404)
    r = _bylaws_page(request, public=True)
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/apply/{token}/pdf")
def apply_pdf(request: Request, token: str):
    """The applicant's own copy, from the thank-you page: for an hour after they sent it (the link is theirs alone)."""
    a = applications.find(token)
    if not a:
        _bad_link(request, "application link")
    if not a or not a.get("form") or time.time() - (a.get("signed") or {}).get("at", 0) > applications.OWN_COPY_SECONDS:
        return _apply_page(request, token, None, status=404)
    return Response(papers.read(archive.club, a["id"], authn.rp_id), media_type="application/pdf",
                    headers={"Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="membership-application.pdf"'})


def _make_paper(aid: str) -> None:
    """The application's PDF made as it's signed; if that fails, the daily job makes it (the application itself is saved)."""
    try:
        papers.read(archive.club, aid, authn.rp_id)
    except Exception:  # noqa: BLE001
        _log.exception("couldn't make the PDF of application %s", one_line(aid))


@app.post("/apply/{token}", response_class=HTMLResponse)
async def apply_submit(request: Request, token: str, background: BackgroundTasks):
    a = applications.find(token)
    if not applications.usable(a):  # checked before anything is read from the request
        if not a:
            _bad_link(request, "application link")
        return _apply_page(request, token, None, status=404)
    if not request.headers.get("content-length", "").isdigit() or int(request.headers["content-length"]) > 65536:
        raise HTTPException(413, "That's too big for an application.")
    form = await request.form()
    try:
        a = await run_in_threadpool(applications.submit, archive.club, token, form)
    except ValueError as e:
        ok = applications.find(token)
        ok = ok if applications.usable(ok) else None
        return _apply_page(request, token, ok, form, str(e), 400 if ok else 404)
    await run_in_threadpool(_make_paper, a["id"])
    background.add_task(applications.notify_submitted, archive.club, a, base_url(request))
    r = page(request, "apply_done.html", a=a, token=token)
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/api/roster")
def roster_api(request: Request):
    """Active members' callsign, name, email, officer tick and former callsigns, for the club's other tools (a chat bot, say, on
    another machine or container nearby). Only from this server itself or the addresses in
    CLUB_MINUTES_ROSTER_API_ALLOW (comma-separated), never through the web proxy, with the token in CLUB_MINUTES_ROSTER_API_TOKEN
    (both in /etc/club-minutes/env). Off (404) without that token. Calls from an allowed address are logged in api-log.jsonl (kept 90 days)."""
    import hmac
    import os
    want = os.environ.get("CLUB_MINUTES_ROSTER_API_TOKEN", "")
    host = request.client.host if request.client else ""
    allowed = {"127.0.0.1", "::1"} | {a.strip() for a in os.environ.get("CLUB_MINUTES_ROSTER_API_ALLOW", "").split(",") if a.strip()}
    local = host in allowed and not any(h in request.headers for h in ("x-forwarded-for", "x-forwarded-proto"))
    got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    ok = bool(want) and local and hmac.compare_digest(got.encode(), want.encode())
    former: dict[str, list[str]] = {}  # earlier callsigns (kept as aliases), so the bot can follow a callsign change
    for old, mid in archive.club.former_ids.items():
        former.setdefault(mid, []).append(old.upper())
    rows = [{"callsign": m.callsign, "name": m.name, "email": m.email, "officer": "officer" in archive.club.roles(m.id), "former": sorted(former.get(m.id, []))}
            for m in sorted(archive.club.members.values(), key=lambda m: (m.last, m.first)) if m.status.lower() == "active"] if ok else []
    if want and local:  # only the bot's own calls, right or wrong token: anyone on the internet can reach this path
        p = DATA / "api-log.jsonl"
        from .auth import _log_locked
        with _log_locked(), p.open("a") as f:
            f.write(json.dumps({"at": int(time.time()), "path": "/api/roster", "ip": host, "local": local, "ok": ok,
                                "agent": request.headers.get("user-agent", "")[:120], "members": len(rows)}) + "\n")
        p.chmod(0o600)
    if not want:
        raise HTTPException(404)
    if not ok:
        raise HTTPException(403, "Not allowed.")
    return rows


@app.get("/api/meetings/{slug}/live", response_class=HTMLResponse)
def live_fragment(request: Request, slug: str):
    """The rendered minutes, for members following along (polled)."""
    return templates.get_template("_minutes.html").render(m=get_meeting(slug), pdf=False, club=archive.club)


# ---------------- leader console (officers + meeting leaders) ----------------

@app.get("/console", response_class=HTMLResponse)
def console_home(request: Request, error: str = "", mid: str = Depends(leader)):
    drafts = [m for m in archive.meetings if m.status == "draft"]
    leaders = sorted(archive.club.leaders, key=archive.club.name)
    return page(request, "console_start.html", drafts=drafts, leaders=leaders, today=dt.date.today(), error=error)


@app.post("/console/start")
def console_start(request: Request, date: str = Form(...), leader_id: str = Form("", alias="leader"), mid: str = Depends(leader)):
    try:
        day = dt.date.fromisoformat(date)
    except ValueError:
        return RedirectResponse("/console?error=" + quote("Pick the meeting's date."), status_code=303)
    try:
        with console._starting:  # two clicks: only the one that makes the minutes fires the webhook
            new = day.isoformat() not in archive.by_slug  # not reopening a draft
            m = console.start(archive, day, leader_id or mid, recorder=mid, online=not lan(client_ip(request)))
        if new:
            webhooks.meeting_started(archive.club, day, base_url(request))
    except ValueError as e:  # another meeting is still open (only one at a time)
        return RedirectResponse("/console?error=" + quote(str(e)), status_code=303)
    return RedirectResponse(f"/console/{m.slug}", status_code=303)


@app.get("/console/{slug}", response_class=HTMLResponse)
def console_page(request: Request, slug: str, mid: str = Depends(leader)):
    m = get_meeting(slug)
    if m.status != "draft":  # submitted or imported: corrected on its page, never in the console
        return RedirectResponse(f"/meetings/{slug}", status_code=303)
    ctx = console.context(archive, m)
    return page(request, "console.html", m=m, data=json.dumps(ctx).replace("<", "\\u003c"),  # "</script>" in any text can't end the script
                leaders=sorted(archive.club.leaders, key=archive.club.name))


def _held_by_other(slug: str, tab: str | None, mid: str) -> None:
    """Refuse a change while someone else's console is taking these minutes (it would undo their work)."""
    h = console.holder(slug, tab)
    if h and (tab or h["member"] != mid):
        raise HTTPException(409, f"{archive.club.name(h['member'])} is taking these minutes. Take over in the console, "
                                 "or wait until they close it.")


@app.post("/api/meetings/{slug}/hold")
async def console_hold(request: Request, slug: str, mid: str = Depends(leader)):
    """The console checks in every 5 s: keeps this tab's hold on the minutes, or says who has them.
    {"take": true} takes over; {"peek": true} only asks (a read-only console waiting for them to be free); {"attendance": true}
    also returns the attendance as it is now (plugins may have marked someone online since the console last saved)."""
    d = await _json(request)
    if not isinstance(d, dict):
        raise HTTPException(400, "That request wasn't readable.")
    m = archive.by_slug.get(slug)
    if not m or m.status != "draft":  # discarded or submitted from another console: it says so and stops
        by = console.closed_by.get(slug)  # not known after a restart: the console then says "Someone"
        return JSONResponse({"closed": "submitted" if m else "discarded", "by": archive.club.name(by) if by else None}, 409)
    tab = str(d.get("tab") or "")[:40]
    if not tab:
        raise HTTPException(400, "No console given.")
    prev = str(d.get("prev") or "")[:40] or None
    h = console.holder(slug, tab) if d.get("peek") else console.hold(archive, slug, mid, tab, bool(d.get("take")), prev)
    if h:
        return JSONResponse({"holder": archive.club.name(h["member"]), "you": h["member"] == mid, "since": int(h["since"])}, 409)
    return {"held": not d.get("peek")} | ({"attendance": await run_in_threadpool(console.attendance, archive, slug)} if d.get("attendance") and not d.get("peek") else {})


@app.post("/api/meetings/{slug}/vote")
async def console_vote(request: Request, slug: str, mid: str = Depends(leader)):
    """A candidate's vote from the paper ballot ({id, yes, no}), or {id} alone when officers accept instead; replaces
    one recorded earlier at this meeting. Answers with what the console shows."""
    get_meeting(slug)
    _held_by_other(slug, None, mid)
    d = await _json(request)
    if not isinstance(d, dict):
        raise HTTPException(400, "That request wasn't readable.")
    try:
        console.vote(archive, slug, str(d.get("id")), d.get("yes"), d.get("no"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 422)
    return console.applicants(archive, slug)


@app.post("/api/meetings/{slug}/sponsor")
async def console_sponsor(request: Request, slug: str, mid: str = Depends(leader)):
    """The sponsor of a waiting application, recorded at the meeting ({id, member, how: "meeting" or "paper"}): it's a
    candidate at once. Answers with what the console shows."""
    get_meeting(slug)
    _held_by_other(slug, None, mid)
    d = await _json(request)
    if not isinstance(d, dict):
        raise HTTPException(400, "That request wasn't readable.")
    try:
        console.sponsor(archive, slug, str(d.get("id")), str(d.get("member")), d.get("at_meeting") is True, str(d.get("signed_on") or ""), mid,
                        _sees_applications(request))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 422)
    return console.applicants(archive, slug)


@app.post("/api/meetings/{slug}/invite")
async def console_invite(request: Request, slug: str, mid: str = Depends(leader)):
    """Review's "Send the application": {guest, email} for a guest at this meeting whose visits, tonight's
    included, reach invite_after_visits. Any leader may send it (the Guests page's rule is for past guests)."""
    m = get_meeting(slug)
    d = await _json(request)
    if m.status != "draft" or not isinstance(d, dict):
        raise HTTPException(400, "That request wasn't readable.")
    club, name = archive.club, str(d.get("guest") or "")
    here = next((g for g in m.guests if g["name"] == name), None)
    if not here:
        return JSONResponse({"error": "That guest isn't in tonight's attendance."}, 422)
    call, key = here.get("callsign") or "", _norm(name)
    grp = next((g for g in archive.guests() if (call and g["callsign"] == call) or key in map(_norm, g["names"])), None)
    if grp and grp.get("member"):
        return JSONResponse({"error": f"{name} is a member already."}, 422)
    visits = len({v[0] for v in (grp or {"visits": []})["visits"] if v[0] != m.date}) + 1  # tonight counts once, saved or not
    if visits < int(club.info.get("invite_after_visits", 3)):
        return JSONResponse({"error": "That guest hasn't visited enough yet."}, 422)
    try:
        await run_in_threadpool(applications.send, club, grp["name"] if grp else name, str(d.get("email") or ""), base_url(request), visits=visits)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 422)
    except Exception:  # noqa: BLE001
        _log.exception("couldn't email an application link")
        return JSONResponse({"error": "The email couldn't be sent. Try again."}, 502)
    return {"note": f"Sent. The link works for {club.membership['link_days']} days."}


@app.post("/api/meetings/{slug}/release")
async def console_release(request: Request, slug: str, mid: str = Depends(leader)):
    """The console closing (sent as the page goes away), so someone else can carry on at once."""
    d = await _json(request)
    console.release(slug, str(d.get("tab") or "") if isinstance(d, dict) else "")
    return {"ok": True}


CONSOLE_SAVE_MAX = 256 * 1024  # a long meeting's minutes and console state are a few KB


@app.put("/api/meetings/{slug}")
async def console_save(request: Request, slug: str, mid: str = Depends(leader)):
    get_meeting(slug)
    if len(await request.body()) > CONSOLE_SAVE_MAX:
        raise HTTPException(413, "That's too much to save at once. Reload the console and try again.")
    data = await _json(request)
    if not isinstance(data, dict) or not isinstance(data.get("meeting"), dict):
        raise HTTPException(400, "That request wasn't readable.")
    tab = str(data.get("tab") or "")[:40]
    if tab:  # a save is a check-in too: checking and claiming in one step, so two consoles can't both pass
        if h := console.hold(archive, slug, mid, tab):
            raise HTTPException(409, f"{archive.club.name(h['member'])} is taking these minutes. Take over in the console, "
                                     "or wait until they close it.")
    else:
        _held_by_other(slug, None, mid)  # a console from before this version (no tab): only someone else's hold stops it
    try:
        console.apply(archive, slug, data)
    except console.Unreadable:
        raise HTTPException(400, "That request wasn't readable.") from None
    except console.Unrecorded as e:  # not 409: the console reads that as someone else taking over
        raise HTTPException(422, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


def keep_pdf(slug: str) -> None:
    """Make and keep the current version's PDF now, so it stays as it was (pdf.kept); first of a submit's or a
    correction's background tasks, and one that fails (no Pango) mustn't stop the email after it."""
    try:
        render_pdf(archive.by_slug[slug])
    except Exception:
        logging.getLogger("club_minutes").exception("couldn't keep the PDF of %s", slug)


def email_minutes(slug: str, url: str) -> None:
    console.email_minutes(archive, slug, lambda: render_pdf(archive.by_slug[slug]), url)


@app.post("/console/{slug}/submit")
def console_submit(request: Request, background: BackgroundTasks, slug: str, mid: str = Depends(leader)):
    get_meeting(slug)
    _held_by_other(slug, None, mid)
    fresh = archive.by_slug[slug].status == "draft"  # a note for minutes already in the archive is a real one: leave it
    if fresh:  # first: a crash after the submit leaves a note, so the daily job sends the email
        console.mark_pending(archive, slug, "emailed.json", f"{base_url(request)}/meetings/{slug}")
    try:
        console.submit(archive, slug, by=mid)
    except BaseException as e:  # not submitted: no note to email unsubmitted minutes
        if fresh:
            (archive.root / slug / "emailed.json.pending").unlink(missing_ok=True)
        if isinstance(e, ValueError):  # already in the archive: never rebuilt or emailed again
            raise HTTPException(409, str(e))
        raise
    if fresh:
        webhooks.minutes_published(archive.club, dt.date.fromisoformat(slug), base_url(request))
    background.add_task(keep_pdf, slug)
    background.add_task(email_minutes, slug, f"{base_url(request)}/meetings/{slug}")
    return RedirectResponse(f"/meetings/{slug}", status_code=303)


@app.post("/console/{slug}/discard")
def console_discard(slug: str, mid: str = Depends(leader)):
    get_meeting(slug)
    try:
        _held_by_other(slug, None, mid)
    except HTTPException as e:
        return RedirectResponse("/console?error=" + quote(e.detail), status_code=303)
    try:
        console.discard(archive, slug, by=mid)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return RedirectResponse("/console", status_code=303)


# Last, so each plugin's address is checked against every route above (plugins.py)
plugins.load(app, templates.env, lambda: archive.club, lambda request: getattr(request.state, "member", None), admin_mode, page)
