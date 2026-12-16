"""Member login: passkeys (WebAuthn), with an emailed one-time link as the fallback.

Everything lives in a small SQLite file next to the archive data. Only hashes of
session and link tokens are stored, so a copy of the database can't be used to log in.
"""
from __future__ import annotations

import contextlib
import contextvars
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from . import branding
from .club import DATA, PREVIEW, STAGE, Club, one_line, valid_email

ACTOR = contextvars.ContextVar("actor", default=None)  # the signed-in person's email, for stage mode (set per request)
ACTING = contextvars.ContextVar("acting", default=False)  # an admin acting as a member: no email to anyone else

log = logging.getLogger("club_minutes.auth")

# Passkey providers, by the AAGUID their authenticator reports (from the community-maintained
# passkey-authenticator-aaguids list). Used to name a new passkey; members can rename it.
PROVIDERS = {
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "iCloud Keychain",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Password Manager",
    "adce0002-35bc-c60a-648b-0b25f1f05503": "Chrome on Mac",
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": "Windows Hello",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
    "50726f74-6f6e-5061-7373-50726f746f6e": "Proton Pass",
    "fdb141b2-5d84-443e-8a35-4698c205a502": "KeePassXC",
    "53414d53-554e-4700-0000-000000000000": "Samsung Pass",
}

LINK_MINUTES = 15
SET_BY_OFFICER_DAYS = 7       # an email an officer sets for a member waits this long for the member's click
CHALLENGE_SECONDS = 300
EMAILS_PER_HOUR = 5            # sign-in links a member gets from one address in an hour...
LINKS_PER_HOUR_ALL = 15        # ...and from all addresses together
IP_LINKS_PER_HOUR = 20         # links one internet address gets sent, to all members together, in an hour (limit hits never ban, so this stops mailing the roster)
KNOWN_PER_HOUR = 3             # links an hour for a member from browsers they've signed in with (the all-addresses cap doesn't apply to these)
KNOWN_DAYS = 400               # how long a known-browser mark lasts (the longest a browser keeps a cookie)
REPEAT_SECONDS = 120           # the same request again this soon sends nothing and counts toward nothing

SCHEMA = """
create table if not exists sessions (token_hash text primary key, member text not null,
  created integer not null, expires integer not null, agent text);
create table if not exists links (token_hash text primary key, member text not null,
  expires integer not null, next text, used integer default 0, created integer not null, ip text, source text);
create table if not exists known_browsers (token_hash text primary key, member text not null, expires integer not null);
create table if not exists passkeys (id text primary key, member text not null, public_key blob not null,
  sign_count integer not null, transports text, label text, created integer not null, last_used integer,
  aaguid text);
create table if not exists email_changes (token_hash text primary key, member text not null,
  email text not null, expires integer not null, created integer not null);
create table if not exists challenges (id text primary key, challenge blob not null, member text,
  kind text not null, expires integer not null);
create table if not exists signins (at integer not null, member text not null, method text, ip text, agent text);
create table if not exists events (at integer not null, ip text, kind text not null, member text, detail text, agent text);
create table if not exists bans (ip text primary key, at integer not null, until integer, reason text, by text);
"""
BAN_AFTER = 10          # failed sign-in attempts from one internet address in an hour...
BAN_HOURS = 24          # ...ban it for this long (admins can lift it on the Security page)
EVENT_NAMES = {"unknown_email": "Sign-in link asked for an address not on the roster",
               "link_limit": "Sign-in link limit reached", "bad_link": "A sign-in link the app never sent",
               "passkey_failed": "Passkey sign-in failed", "probe": "Scanner probe (an address only attack tools ask for)",
               "cross_site": "Refused: sent from another site's page", "refused": "Refused: not allowed for this member",
               "too_big": "Refused: upload over the size limit",
               "passkey_expired": "Passkey sign-in expired before it was checked"}


class ChallengeExpired(ValueError):
    """No live challenge for this passkey answer: nothing was checked."""


UNKNOWN_LOGGED = 20  # requests of each NOT_COUNTED kind recorded per address an hour (the reply is the same either way)
NOT_COUNTED = ("cross_site", "refused", "too_big", "unknown_email", "link_limit", "passkey_expired")  # logged, never toward a ban: an expired challenge checks no passkey (a second tab or the sign-in page's quiet passkey request renewing); a cross-site request carries the victim's address; an unknown address and a member's at its link cap must count the same (nothing), or a ban tells them apart


def _add_column(db: sqlite3.Connection, table: str, column: str) -> None:
    """alter table … add column; a second process starting at the same instant may have just added it."""
    try:
        db.execute(f"alter table {table} add column {column}")
    except sqlite3.OperationalError as e:
        if "duplicate column" not in str(e):
            raise


def _public(ip: str) -> bool:
    """An internet address (not the LAN, the tailnet or this machine): only these are banned automatically."""
    import ipaddress
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def ban_key(ip: str) -> str:
    """What a ban covers: an IPv4 address, or an IPv6 address's /64 (a home gets billions of addresses)."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip  # already a block (2001:db8:1:2::/64), or not an address
    return str(ipaddress.ip_network(f"{a}/64", strict=False)) if a.version == 6 else str(a)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, club: Club, path: Path | None = None):
        self.club = club
        cfg = club.auth
        self.rp_id: str | None = str(cfg.get("rp_id") or "").strip().lower() or None  # hostnames: any case
        self._rp_name: str | None = cfg.get("rp_name")  # club.yaml's, else the app's name (Site)
        self.other_names: list[str] = [str(n).strip().lower() for n in cfg.get("other_names") or [] if str(n).strip()]  # a club moving to a new address keeps its old one(s) working
        self.origins: list[str] = [*(cfg.get("origins") or ([f"https://{self.rp_id}"] if self.rp_id else [])),
                                   *(f"https://{n}" for n in self.other_names)]
        self.session_days: int = int(cfg.get("session_days", 180))
        self.base_url: str | None = cfg.get("base_url") or (self.origins[0] if self.origins else None)
        path = path or DATA / "auth.sqlite"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("pragma table_info(passkeys)")}
        if "rp_id" not in cols:  # 1.4: the name a passkey was made on (NULL: before, on whatever the name was then)
            _add_column(self.db, "passkeys", "rp_id text")
        if "aaguid" not in cols:  # added after the first release
            _add_column(self.db, "passkeys", "aaguid text")
        session_cols = {r["name"] for r in self.db.execute("pragma table_info(sessions)")}
        if "admin_until" not in session_cols:
            _add_column(self.db, "sessions", "admin_until integer")
        if "view_as" not in session_cols:
            _add_column(self.db, "sessions", "view_as text")
        if "view_as_acts" not in session_cols:  # 1.1: acting as the member (test servers only)
            _add_column(self.db, "sessions", "view_as_acts integer")
        for col in ("ip", "method"):
            if col not in session_cols:
                _add_column(self.db, "sessions", f"{col} text")
        if "agent" not in {r["name"] for r in self.db.execute("pragma table_info(events)")}:  # added in 1.0.0
            _add_column(self.db, "events", "agent text")
        if "ip" not in {r["name"] for r in self.db.execute("pragma table_info(links)")}:  # added in 1.1.0
            _add_column(self.db, "links", "ip text")
        if "source" not in {r["name"] for r in self.db.execute("pragma table_info(links)")}:  # 1.2: web / known / cli
            _add_column(self.db, "links", "source text")
        if "by" not in {r["name"] for r in self.db.execute("pragma table_info(email_changes)")}:  # added in 1.1.0
            _add_column(self.db, "email_changes", "by text")
        os.chmod(path, 0o600)

    @property
    def names(self) -> list[str]:
        """Every hostname the app answers to: rp_id (the public name), then other_names."""
        return list(dict.fromkeys([self.rp_id.lower(), *self.other_names])) if self.rp_id else []

    def _rp(self, name: str | None) -> str | None:
        """The name a passkey is made or used on: the request's own listed name, else the public one."""
        return name if name in self.names else self.rp_id

    def _origins(self, rp: str | None) -> list[str]:
        """The origins a passkey on name rp is accepted from. One name: the configured list, as before 1.4. Several: the
        list minus the other names' origins (a port, a subdomain or an app origin kept), else https://rp."""
        if not self.other_names:
            return self.origins
        return [o for o in self.origins if (h := urlsplit(o).hostname) == rp or h not in self.names] or [f"https://{rp}"]

    def _works_on(self, rp: str | None) -> tuple[str, tuple]:
        """SQL for a member's passkeys that work on name rp: made there, or unrecorded (from before names were recorded),
        which were made on the old name(s), or on rp_id when there are none."""
        unrecorded_here = rp in self.other_names if self.other_names else rp == self.rp_id
        return "(rp_id=? or (rp_id is null and ?))", (rp, int(unrecorded_here))

    def has_passkey_on(self, member: str, name: str | None) -> bool:
        """A passkey of this member's that works on this name (admin mode's confirm offers one only then)."""
        cond, args = self._works_on(self._rp(name))
        return bool(self.db.execute(f"select 1 from passkeys where member=? and {cond}", (member, *args)).fetchone())

    # ---------------- sessions ----------------
    def new_session(self, member: str, agent: str = "", ip: str | None = None, method: str | None = None) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        self.db.execute("insert into sessions (token_hash, member, created, expires, agent, ip, method) values (?,?,?,?,?,?,?)",
                        (_hash(token), member, now, now + self.session_days * 86400, agent[:200], ip, method))
        if method:  # a real sign-in (tests and tools make sessions without one)
            self.db.execute("insert into signins (at, member, method, ip, agent) values (?,?,?,?,?)", (now, member, method, ip, agent[:200]))
        return token

    # ---------------- security log and bans (the admin Security page) ----------------
    def event(self, kind: str, ip: str | None, member: str | None = None, detail: str = "", agent: str = "") -> None:
        """Record a failed sign-in attempt or hostile request (and the browser's user agent); ban an internet address
        after BAN_AFTER in an hour, NOT_COUNTED kinds aside."""
        now = int(time.time())
        if kind in NOT_COUNTED and self.db.execute("select count(*) from events where kind=? and ip is ? and at>?",
                                                   (kind, ip, now - 3600)).fetchone()[0] >= UNKNOWN_LOGGED:
            return  # a script mustn't fill the table
        self.db.execute("insert into events (at, ip, kind, member, detail, agent) values (?,?,?,?,?,?)",
                        (now, ip, kind, member, detail[:200], (agent or "")[:300]))
        if ip and _public(ip) and kind not in NOT_COUNTED and not self.banned(ip):
            key = ban_key(ip)
            n = sum(ban_key(r[0]) == key for r in self.db.execute(
                f"select ip from events where at>? and ip is not null and kind not in ({','.join('?' * len(NOT_COUNTED))})",
                (now - 3600, *NOT_COUNTED)))
            if n >= BAN_AFTER:
                self.ban(ip, BAN_HOURS, f"{n} failed sign-ins or scanner probes in an hour", "automatic")
                log.warning("banned %s after %d failed sign-ins or scanner probes", ip, n)

    def banned(self, ip: str | None) -> bool:
        if not ip:
            return False
        return bool(self.db.execute("select 1 from bans where ip in (?,?) and (until is null or until>?)",  # a 1.0 ban: the address
                                    (ban_key(ip), ip, time.time())).fetchone())

    def ban(self, ip: str, hours: int | None, reason: str, by: str) -> None:
        now = int(time.time())
        self.db.execute("insert or replace into bans (ip, at, until, reason, by) values (?,?,?,?,?)",
                        (ban_key(ip), now, now + hours * 3600 if hours else None, reason[:200], by))

    def unban(self, ip: str) -> None:
        self.db.execute("delete from bans where ip in (?,?)", (ip, ban_key(ip)))

    def bans(self) -> list[sqlite3.Row]:
        return self.db.execute("select * from bans where until is null or until>? order by at desc", (time.time(),)).fetchall()

    def signins(self, limit: int = 100) -> list[sqlite3.Row]:
        return self.db.execute("select * from signins order by at desc limit ?", (limit,)).fetchall()

    def events(self, limit: int = 100) -> list[sqlite3.Row]:
        return self.db.execute("select * from events order by at desc limit ?", (limit,)).fetchall()

    def by_member(self) -> dict[str, dict]:
        """Per member: last sign-in, passkeys (how many, last used) and devices signed in now, for the Security page."""
        out: dict[str, dict] = {}
        for sql, cols in (("select member, max(at) from signins group by member", ("last",)),
                          ("select member, count(*), max(last_used) from passkeys group by member", ("passkeys", "pk_used")),
                          ("select member, count(*) from sessions where expires>? group by member", ("devices",))):
            for r in self.db.execute(sql, (time.time(),) if "?" in sql else ()):
                out.setdefault(r[0], {}).update(zip(cols, tuple(r)[1:]))
        return out

    def all_sessions(self) -> list[sqlite3.Row]:
        return self.db.execute("select rowid, member, created, expires, agent, ip, method from sessions where expires>? "
                               "order by member, created desc", (time.time(),)).fetchall()

    def end_session_id(self, rowid: int) -> str | None:
        row = self.db.execute("select member from sessions where rowid=?", (rowid,)).fetchone()
        self.db.execute("delete from sessions where rowid=?", (rowid,))
        return row["member"] if row else None

    def member_for(self, token: str | None) -> str | None:
        if not token:
            return None
        row = self.db.execute("select member, expires from sessions where token_hash=?", (_hash(token),)).fetchone()
        if not row or row["expires"] < time.time():
            return None
        member = self.club.canonical(row["member"])
        return member if self.is_active(member) else None  # off the roster: access ends at the next sync

    def is_active(self, member: str) -> bool:
        m = self.club.members.get(self.club.canonical(member))
        return bool(m and m.status.lower() not in ("inactive", "silent key"))

    # ---------------- admin mode (per sign-in, time-limited) ----------------
    def admin_until(self, token: str | None) -> int | None:
        """When this sign-in's admin mode ends, or None if it's off."""
        if not token:
            return None
        row = self.db.execute("select member, admin_until from sessions where token_hash=?", (_hash(token),)).fetchone()
        if not row or not row["admin_until"] or row["admin_until"] < time.time() or not self.club.is_admin(row["member"]):
            return None
        return row["admin_until"]

    def set_admin(self, token: str, minutes: int) -> int | None:
        """Turn admin mode on for `minutes` (0 turns it off). Only for members listed as admins."""
        row = self.db.execute("select member from sessions where token_hash=?", (_hash(token),)).fetchone()
        if not row or not self.club.is_admin(row["member"]):
            return None
        until = int(time.time()) + minutes * 60 if minutes else None
        self.db.execute("update sessions set admin_until=?, view_as=null, view_as_acts=null where token_hash=?",
                        (until, _hash(token)))
        return until

    def view_as(self, token: str | None) -> tuple[str | None, bool]:
        """The member an admin is viewing the app as, only while admin mode is on, and whether they act as them
        (make changes; the web app allows that on a test server only)."""
        if not self.admin_until(token):
            return None, False
        row = self.db.execute("select view_as, view_as_acts from sessions where token_hash=?", (_hash(token),)).fetchone()
        return (row["view_as"], bool(row["view_as_acts"])) if row else (None, False)

    def set_view_as(self, token: str, member: str | None, acts: bool = False) -> None:
        self.db.execute("update sessions set view_as=?, view_as_acts=? where token_hash=?",
                        (member, int(acts and bool(member)), _hash(token)))

    def end_session(self, token: str | None) -> None:
        if token:
            self.db.execute("delete from sessions where token_hash=?", (_hash(token),))

    def sessions(self, member: str) -> list[sqlite3.Row]:
        return self.db.execute("select created, expires, agent from sessions where member=? and expires>? "
                               "order by created desc", (member, time.time())).fetchall()

    def end_all_sessions(self, member: str) -> None:
        self.db.execute("delete from sessions where member=?", (member,))
        self.db.execute("delete from known_browsers where member=?", (member,))  # a lost device stops lifting the cap too

    # ---------------- known browsers ----------------
    def is_known(self, member: str, token: str | None) -> bool:
        """A cookie this app gave this member's browser at a sign-in. It never signs anyone in; it only lifts a cap."""
        return bool(token) and bool(self.db.execute("select 1 from known_browsers where token_hash=? and member=? and expires>?",
                                                    (_hash(token), member, time.time())).fetchone())

    def mark_known(self, member: str, old: str | None) -> str:
        """A new cookie value for this browser at each sign-in (its old one, if any, is dropped). Returns the value."""
        if old:
            self.db.execute("delete from known_browsers where token_hash=?", (_hash(old),))
        token = secrets.token_urlsafe(32)
        self.db.execute("insert into known_browsers (token_hash, member, expires) values (?,?,?)",
                        (_hash(token), member, int(time.time()) + KNOWN_DAYS * 86400))
        return token

    # ---------------- email links ----------------
    def member_by_email(self, email: str) -> str | None:
        e = email.strip().lower()
        for m in self.club.members.values():
            if m.email and m.email.strip().lower() == e and self.is_active(m.id):
                return m.id
        return None

    def send_link(self, email: str, next_url: str = "/", base_url: str | None = None, ip: str | None = None, agent: str = "",
                  browser: str | None = None) -> None:
        """Email a one-time login link. Silent if the address isn't on the roster (no account probing)."""
        member = self.member_by_email(email)
        if not member:
            log.info("login link requested for an address not on the roster")
            self.event("unknown_email", ip, agent=agent)  # the address itself isn't kept
            return
        now = int(time.time())

        known = self.is_known(member, browser)

        def count(since: int, same_ip: bool = False, source: str | None = None) -> int:  # CLI links count toward nothing
            return self.db.execute("select count(*) from links where member=? and created>? and coalesce(source,'web')" + ("=?" if source else "!='cli'")
                                   + (" and ip is ?" if same_ip else ""),
                                   (member, now - since, *((source,) if source else ()), *((ip,) if same_ip else ()))).fetchone()[0]
        if count(REPEAT_SECONDS, True):  # a second click while the email is on its way
            return
        # strangers get 5 an hour per address and share 15; a known browser has its own 3 (not the address's, which a
        # stranger on the same network could use up), so a stranger can't use up a member's
        if (count(3600, source="known") >= KNOWN_PER_HOUR if known
                else count(3600, True, "web") >= EMAILS_PER_HOUR or count(3600, source="web") >= LINKS_PER_HOUR_ALL
                # no address (a trusted proxy sent one it couldn't read): one shared bucket, never no cap
                or self.db.execute("select count(*) from links where ip is ? and created>? and source='web'",
                                          (ip, now - 3600)).fetchone()[0] >= IP_LINKS_PER_HOUR):
            log.warning("login link rate limit hit for %s", member)
            self.event("link_limit", ip, member, agent=agent)
            return
        url = self.create_link(member, next_url, base_url, ip, source="known" if known else "web")
        send_email(self.club.members[member].email, f"Your {branding.name(self.club)} sign-in link", only_to=self.club.email_only_to(), to_self=True,
                   body=f"Hi {self.club.members[member].first},\n\n"
                   f"Use this link to sign in to {branding.name(self.club)}. It works once, for {LINK_MINUTES} minutes:\n\n"
                   f"{url}\n\nIf you didn't ask for this, you can ignore this email.\n\n{self.club.sign_off}\n{branding.name(self.club)}")

    def create_link(self, member: str, next_url: str = "/", base_url: str | None = None, ip: str | None = None, source: str = "cli") -> str:
        """source: 'cli' (the login-link command: counts toward no cap), or what send_link says: 'web' or 'known'."""
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        self.db.execute("insert into links (token_hash, member, expires, next, used, created, ip, source) values (?,?,?,?,0,?,?,?)",
                        (_hash(token), member, now + LINK_MINUTES * 60, _safe_next(next_url), now, ip, source))
        return f"{(base_url or self.base_url or '').rstrip('/')}/login/link?t={token}"

    def use_link(self, token: str) -> tuple[str, str] | None:
        """Returns (member, next_url) and burns the link, or None if invalid/expired/used."""
        row = self.db.execute("select member, expires, next, used from links where token_hash=?",
                              (_hash(token),)).fetchone()
        if not row or row["used"] or row["expires"] < time.time():
            return None
        self.db.execute("update links set used=1 where token_hash=?", (_hash(token),))
        return row["member"], row["next"] or "/"

    def link_issued(self, token: str) -> bool:
        """An old or used link (members click those all the time), not a made-up one. `links` is never pruned; if it
        ever is, keep 90 days."""
        return bool(self.db.execute("select 1 from links where token_hash=?", (_hash(token),)).fetchone())

    # ---------------- email changes ----------------
    def start_email_change(self, member: str, email: str, base_url: str | None = None, by: str | None = None,
                           later=None) -> str | None:
        """Email a confirmation link to the new address; nothing changes until it's opened. `by`: a roster keeper
        changing someone else's, whose old address is told at once. Returns an error message, or None if sent.
        `later` (BackgroundTasks.add_task): the emails go after the reply, so an address in use (no email) and a new one
        take the same time."""
        email, by = email.strip(), by or member
        if not valid_email(email):
            return "That doesn't look like an email address."
        now = int(time.time())
        if self.db.execute("select count(*) from email_changes where member=? and created>?",
                           (member, now - 3600)).fetchone()[0] >= EMAILS_PER_HOUR:
            return "Too many tries; please wait an hour."
        token, own = secrets.token_urlsafe(32), by == member
        # one statement, so a double-clicked Save can't slip a second row (and email) past the check
        if not self.db.execute("insert into email_changes (token_hash, member, email, expires, created, by) select ?,?,?,?,?,? "
                               "where not exists (select 1 from email_changes where member=? and lower(email)=lower(?) and expires>?)",
                               (_hash(token), member, email, now + (LINK_MINUTES * 60 if own else SET_BY_OFFICER_DAYS * 86400),
                                now, by, member, email, now)).rowcount:
            return None  # a link for this address is still waiting: nothing new is sent (pending_email_change shows it)
        # only the newest address can be confirmed (a typo fixed); expired, not deleted, so they still count toward the hour
        self.db.execute("update email_changes set expires=? where member=? and token_hash<>? and expires>?",
                        (now - 1, member, _hash(token), now))
        base, app, m = (base_url or self.base_url or "").rstrip("/"), branding.name(self.club), self.club.members[member]
        who = self.club.name(by)
        other = self.member_by_email(email)
        later = later or (lambda f, *a, **k: f(*a, **k))
        if not (other and other != member):  # in use: everything as usual but this mail, so nobody can test an address
            link = f"{base}/email/confirm?t={token}"
            body = (f"Someone asked to use this address for a {app} account. If that's you, open this link within "  # no names: may be a stranger's (a typo)
                    f"{LINK_MINUTES} minutes:" if own else  # an officer's: named, so the member knows it's real
                    f"{who} added this address to your {app} account. To start using it, open this link within "
                    f"{SET_BY_OFFICER_DAYS} days:")
            later(send_email, email, f"Confirm your new {app} email", only_to=self.club.email_only_to(), to_self=own,
                  body=f"Hello,\n\n{body}\n\n{link}\n\n"
                  f"If you don't know what this is, ignore this email and nothing changes.\n\n{self.club.sign_off}\n{app}")
        if own:
            return None
        if m.email:
            later(send_email, m.email, f"Your {app} email is being changed", only_to=self.club.email_only_to(),
                       body=f"Hi {m.first},\n\n{who} asked to change your email on the club roster from this address to "
                       f"{email}. It changes only when that address confirms it, and then you're signed out everywhere.\n\n"
                       f"If that's wrong, tell an officer or reply to this email.\n\n{self.club.sign_off}\n{app}")
        return None

    def email_change(self, token: str) -> tuple[str, str, str] | None:
        """(member, new email, who asked) for a valid link, not used up: use_email_change once the change is saved, so a
        check that fails (or a roster that can't be written) doesn't spend it."""
        row = self.db.execute("select member, email, expires, by from email_changes where token_hash=?",
                              (_hash(token),)).fetchone()
        if not row or row["expires"] < time.time():
            return None
        return row["member"], row["email"], row["by"] or row["member"]

    def pending_email_change(self, member: str) -> sqlite3.Row | None:
        """The latest change still waiting for its link (email, created, expires), for the edit page."""
        return self.db.execute("select email, created, expires from email_changes where member=? and expires>? "
                               "order by created desc limit 1", (member, int(time.time()))).fetchone()

    def use_email_change(self, token: str) -> None:
        self.db.execute("delete from email_changes where token_hash=?", (_hash(token),))

    def confirm_email_change(self, token: str) -> tuple[str, str, str] | None:
        """email_change, used up at once."""
        got = self.email_change(token)
        self.use_email_change(token)
        return got

    # ---------------- passkeys ----------------
    def _challenge(self, kind: str, challenge: bytes, member: str | None = None) -> str:
        cid = secrets.token_urlsafe(16)
        self.db.execute("delete from challenges where expires<?", (time.time(),))
        self.db.execute("insert into challenges (id, challenge, member, kind, expires) values (?,?,?,?,?)",
                        (cid, challenge, member, kind, int(time.time()) + CHALLENGE_SECONDS))
        return cid

    def _take_challenge(self, cid: str | None, kind: str) -> sqlite3.Row | None:
        if not cid:
            return None
        row = self.db.execute("select * from challenges where id=? and kind=? and expires>?",
                              (cid, kind, time.time())).fetchone()
        self.db.execute("delete from challenges where id=?", (cid,))
        return row

    def registration_options(self, member: str, rp_id: str | None = None) -> tuple[str, str]:
        m, rp = self.club.members[member], self._rp(rp_id)
        cond, args = self._works_on(rp)  # only this name's: a password manager refuses a new one if any is listed
        existing = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"]))
                    for r in self.db.execute(f"select id from passkeys where member=? and {cond}", (member, *args))]
        opts = generate_registration_options(
            rp_id=rp, rp_name=self._rp_name or branding.name(self.club),
            user_id=member.encode(), user_name=(m.callsign if self.club.ham else None) or m.email or m.name, user_display_name=m.name,
            exclude_credentials=existing,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,  # so sign-in needs no username
                user_verification=UserVerificationRequirement.PREFERRED))
        return self._challenge("register", opts.challenge, member), options_to_json(opts)

    def register(self, member: str, cid: str | None, credential: dict, label: str = "", rp_id: str | None = None) -> None:
        ch = self._take_challenge(cid, "register")
        if not ch or ch["member"] != member:
            raise ValueError("Passkey setup expired; please try again.")
        rp = self._rp(rp_id)
        v = verify_registration_response(credential=credential, expected_challenge=ch["challenge"],
                                         expected_rp_id=rp, expected_origin=self._origins(rp))
        transports = json.dumps((credential.get("response") or {}).get("transports") or [])
        name = (label.strip() or PROVIDERS.get(v.aaguid) or "Passkey")[:60]
        self.db.execute("insert into passkeys (id, member, public_key, sign_count, transports, label, created, aaguid, rp_id) "
                        "values (?,?,?,?,?,?,?,?,?)",
                        (bytes_to_base64url(v.credential_id), member, v.credential_public_key, v.sign_count,
                         transports, name, int(time.time()), v.aaguid, rp))

    def authentication_options(self, rp_id: str | None = None) -> tuple[str, str]:
        opts = generate_authentication_options(rp_id=self._rp(rp_id),
                                               user_verification=UserVerificationRequirement.PREFERRED)
        return self._challenge("login", opts.challenge), options_to_json(opts)

    def step_up_options(self, member: str, rp_id: str | None = None) -> tuple[str, str]:
        """Ask the signed-in member to confirm with one of their own passkeys (before admin mode)."""
        rp = self._rp(rp_id)
        cond, args = self._works_on(rp)  # only those that work on this name: the browser can't use the others here
        allow = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"]))
                 for r in self.db.execute(f"select id from passkeys where member=? and {cond}", (member, *args))]
        opts = generate_authentication_options(rp_id=rp, allow_credentials=allow,
                                               user_verification=UserVerificationRequirement.REQUIRED)
        return self._challenge("step-up", opts.challenge, member), options_to_json(opts)

    def step_up_link(self, member: str, kind: str = "step-up-email") -> str:
        """For a member without a passkey here: a one-time code, emailed, that only works for them, and only for what it
        was sent for (admin mode, or "recover-email" for a recovery step)."""
        return self._challenge(kind, b"", member)

    def use_step_up_link(self, cid: str, member: str, kind: str = "step-up-email") -> bool:
        ch = self._take_challenge(cid, kind)
        return bool(ch and ch["member"] == member)

    def prune(self, days: int = 90) -> int:
        """The daily job: sign-in links, failed attempts, stale challenges and sign-ins older than `days` go (they hold
        addresses and devices), but each member's latest sign-in stays (Security's "last signed in"). Expired sessions,
        address changes and bans go too (they were already refused)."""
        now = time.time()
        old = now - days * 86400
        gone = sum(self.db.execute(f"delete from {t} where {c}<?", (now,)).rowcount
                   for t, c in (("sessions", "expires"), ("known_browsers", "expires"), ("email_changes", "expires"), ("bans", "until")))  # a ban with no end stays
        gone += sum(self.db.execute(f"delete from {t} where {c}<?", (old,)).rowcount
                    for t, c in (("links", "created"), ("events", "at"), ("challenges", "expires")))
        return gone + self.db.execute(
            "delete from signins where at<? and (member, at) not in (select member, max(at) from signins group by member)",
            (old,)).rowcount

    def known_ids(self) -> set[str]:
        """Every member forget_removed looks at (anyone with sign-in data)."""
        return {r[0] for t in ("passkeys", "sessions", "known_browsers", "links", "challenges", "email_changes", "signins")
                for r in self.db.execute(f"select distinct member from {t} where member is not null")}

    def forget_removed(self, keep: set[str]) -> set[str]:
        """A member not in `keep` (Inactive, a Silent Key, or off the roster): their passkeys, sessions, sign-in links, address changes and sign-in records go
        (the daily job, inside prefs.locked() so a callsign change isn't taken for leaving). Security events stay their 90 days."""
        gone: set[str] = set()
        for t in ("passkeys", "sessions", "known_browsers", "links", "challenges", "email_changes", "signins"):
            ids = {r[0] for r in self.db.execute(f"select distinct member from {t} where member is not null")} - keep
            for mid in ids:
                self.db.execute(f"delete from {t} where member=?", (mid,))
            gone |= ids
        return gone

    def authenticate(self, cid: str | None, credential: dict, kind: str = "login", member: str | None = None,
                     rp_id: str | None = None) -> str:
        rp = self._rp(rp_id)
        ch = self._take_challenge(cid, kind)
        if not ch or (member and ch["member"] != member):
            raise ChallengeExpired("Sign-in expired; please try again.")
        row = self.db.execute("select * from passkeys where id=?", (credential.get("id"),)).fetchone()
        if member and row and row["member"] != member:
            raise ValueError("That passkey belongs to someone else.")
        if not row:
            raise ValueError("That passkey isn't registered here. Sign in by email, then add it on your account page.")
        if row["rp_id"] and row["rp_id"] != rp:  # the browser's own check refuses it too; this says why
            raise ValueError(f"That passkey works at {row['rp_id']}, not here. Sign in by email, then add one here.")
        v = verify_authentication_response(credential=credential, expected_challenge=ch["challenge"],
                                           expected_rp_id=rp, expected_origin=self._origins(rp),
                                           credential_public_key=row["public_key"],
                                           credential_current_sign_count=row["sign_count"],
                                           require_user_verification=kind == "step-up")  # admin mode: a PIN or biometric, not just a tap
        self.db.execute("update passkeys set sign_count=?, last_used=? where id=?",
                        (v.new_sign_count, int(time.time()), row["id"]))
        return row["member"]

    def passkeys(self, member: str) -> list[sqlite3.Row]:
        return self.db.execute("select id, label, created, last_used, rp_id from passkeys where member=? "
                               "order by created", (member,)).fetchall()

    def moved(self) -> tuple[int, int, list[str]]:
        """Active members with a passkey on the public name, how many members are active, and the ids of those whose
        passkeys are all on another name or unrecorded (made before other names existed): who isn't moved yet."""
        here = {r[0] for r in self.db.execute("select member from passkeys where rp_id=?", (self.rp_id,))}
        some = {r[0] for r in self.db.execute("select member from passkeys")}
        active = [m for m in self.club.members if self.is_active(m)]
        return sum(m in here for m in active), len(active), [m for m in active if m in some and m not in here]

    def rename_passkey(self, member: str, pid: str, label: str) -> None:
        self.db.execute("update passkeys set label=? where id=? and member=?", (label.strip()[:60] or "Passkey", pid, member))

    def remove_passkey(self, member: str, pid: str) -> None:
        self.db.execute("delete from passkeys where id=? and member=?", (pid, member))


def _safe_next(url: str) -> str:
    """Only allow local paths as a post-login redirect. Browsers read "/\\x" (and "/<tab>/x": they drop tabs and newlines)
    as "//x", another site, so a backslash or any control character sends you home instead."""
    ok = url.startswith("/") and not url.startswith("//") and "\\" not in url and not any(ord(c) < 32 or ord(c) == 127 for c in url)
    return url if ok else "/"


def _preview_outbox(recipients, subject, body, attachments, only_to, reply_to) -> int:
    """Preview mode: record the email (and who test mode would withhold it from) instead of sending."""
    allowed = [r for r in recipients if only_to is None or r.strip().lower() in only_to]
    entry = {"at": int(time.time()), "to": allowed, "withheld": [r for r in recipients if r not in allowed],
             "subject": subject, "body": body, "reply_to": reply_to, "attachments": [a[0] for a in attachments]}
    p = DATA / "preview-outbox.jsonl"
    with p.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    log.info("preview: email %r recorded in the outbox, not sent", one_line(subject))
    return len(allowed)


EMAIL_LOG_KEEP = 1000  # entries kept in email-log.jsonl
EMAIL_LOG_DAYS = 90  # and none older
LOG_DAYS = 90  # admin-log.jsonl and api-log.jsonl
AUDIT_LOG_DAYS = 730  # chow-log, calendar-log and profile-changes: 2 years (the treasurer-log's is a Site setting)
LOG_MAX_LINES = 20000  # about 2 MB at ~100 bytes a line: a busy add-on can't fill the disk inside the 90 days


def hide_tokens(text: str) -> str:
    """A sign-in, email-confirm, admin-mode or application link with its one-time token blanked (`t=[hidden]`), for the copies an
    admin or the server's log can read: the email itself still carries the working link."""
    text = re.sub(r"(Your code is )\d+", r"\1[hidden]", text)  # an application's, for a changed email
    return re.sub(r"(/apply/)[\w-]+", r"\1[hidden]", re.sub(r"([?&]t=)[\w-]+", r"\1[hidden]", text))


def read_log(p: Path, last: int | None = None) -> list[dict]:
    """The entries of a .jsonl log, oldest first; a line torn by a crash is skipped."""
    out = []
    for line in (p.read_text().splitlines()[-last:] if last else p.read_text().splitlines()) if p.exists() else []:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _logged_at(line: str) -> float:
    try:
        at = json.loads(line).get("at", 0)
    except (ValueError, AttributeError):
        return 0  # a torn line: dropped at the next prune
    return at if isinstance(at, int | float) else 0  # a date that isn't a number: dropped too, not a crash in the comparison


@contextlib.contextmanager
def _log_locked():
    """Held around every change to email-log.jsonl (an append, a prune, a member's lines removed), by the web app and
    the daily job alike: they're separate processes, and a line appended during a rewrite would be lost."""
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "email-log.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _email_log(entry: dict) -> None:
    """Live site: every email the app sends or holds back (test mode), for admins' Email log page. Links' tokens are
    hidden: an admin opening the log within 15 minutes could otherwise sign in as the member."""
    p = DATA / "email-log.jsonl"
    entry = {**entry, "body": hide_tokens(entry.get("body") or "")}
    try:
        with _log_locked():
            with p.open("a") as f:
                f.write(json.dumps({"at": int(time.time()), **entry}) + "\n")
            p.chmod(0o600)
        prune_email_log()
    except (OSError, ValueError):  # ValueError: a damaged log (not text); an email must still go
        log.exception("couldn't write the email log")


def _rewrite_email_log(p: Path, lines: list[str]) -> None:
    tmp = p.with_name(f"{p.stem}.{os.getpid()}.tmp")
    tmp.write_text("".join(line + "\n" for line in lines))
    tmp.chmod(0o600)
    tmp.replace(p)


def prune_email_log() -> None:
    """The Email log's last EMAIL_LOG_KEEP entries, none older than EMAIL_LOG_DAYS: after each email, and daily (a quiet
    site sends none)."""
    p = DATA / "email-log.jsonl"
    with _log_locked():
        if not p.exists():
            return
        lines, cutoff = p.read_text().splitlines(), time.time() - EMAIL_LOG_DAYS * 86400
        if lines and (len(lines) > EMAIL_LOG_KEEP * 1.5 or _logged_at(lines[0]) < cutoff):
            _rewrite_email_log(p, [line for line in lines[-EMAIL_LOG_KEEP:] if _logged_at(line) >= cutoff])


def prune_old_lines(name: str, days: int | None = None, max_lines: int | None = None, keep_unreadable: bool = False) -> None:
    """Drop lines older than `days` (default LOG_DAYS), and all but the newest `max_lines` (default LOG_MAX_LINES; 0: no cap), from a log that only grows, in the
    daily job: admin-log.jsonl, api-log.jsonl, plugin-calls.jsonl, and the audit logs (`keep_unreadable`: a line with no
    readable time is kept, never lost). Under the log lock, which every append to these logs also takes."""
    p = DATA / name
    with _log_locked():
        if not p.exists():
            return
        lines, cutoff = p.read_text().splitlines(), time.time() - (days or LOG_DAYS) * 86400
        cap = LOG_MAX_LINES if max_lines is None else max_lines

        def old(line: str) -> bool:
            at = _logged_at(line)
            return at < cutoff and not (keep_unreadable and at == 0)
        if (cap and len(lines) > cap) or any(old(line) for line in lines):
            kept = [line for line in lines if not old(line)]
            _rewrite_email_log(p, kept[-cap:] if cap else kept)


def forget_email_log(addresses: set[str]) -> None:
    """A member who left: their address out of the Email log. An email to them alone goes whole; one to many (the
    minutes) stays, less their address."""
    p = DATA / "email-log.jsonl"
    with _log_locked():
        if not addresses or not p.exists():
            return
        out = []
        for line in p.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue  # torn: dropped, as the prune does
            if not isinstance(e, dict):
                continue
            rest = {k: [a for a in e.get(k) or [] if a.strip().lower() not in addresses] for k in ("to", "withheld")}
            if (e.get("to") or e.get("withheld")) and not (rest["to"] or rest["withheld"]):
                continue
            if e.get("reply_to"):  # one address, or a list (the minutes: recorder and leader)
                e["reply_to"] = ", ".join(x.strip() for x in e["reply_to"].split(",") if x.strip().lower() not in addresses) or None
            out.append(json.dumps({**e, **rest}))
        _rewrite_email_log(p, out)


def email_ready() -> bool:
    """Whether this server can send email (SMTP settings in the env file), or records it instead (a preview)."""
    return bool(PREVIEW or (os.environ.get("CLUB_MINUTES_SMTP_USER") and os.environ.get("CLUB_MINUTES_SMTP_PASSWORD")))


def send_email(to: str | list[str], subject: str, body: str, attachments: list[tuple[str, bytes, str]] = (),
               only_to: set[str] | None = None, reply_to: str | None = None, to_self: bool = False) -> int:
    """Send through SMTP (Gmail by default) using CLUB_MINUTES_SMTP_* environment variables.

    `to` is one address or a list; each recipient gets their own copy. `only_to` is the
    test-mode allowlist (club.yaml email.only_to): anyone else is withheld. Without SMTP
    credentials, messages are logged instead. Returns how many messages were sent.
    `to_self`: the email goes to the person asking for it (a sign-in link, confirming a new address).
    On stage, an email reaches only the person clicking: one copy to them, or to `to` if `to_self`;
    with nobody signed in (reminders, timers), it's held, and either way listed in the Email log.
    """
    recipients = [to] if isinstance(to, str) else list(to)
    if PREVIEW:
        return _preview_outbox(recipients, subject, body, attachments, only_to, reply_to)
    withheld = []
    if STAGE:
        allowed = recipients if to_self and not ACTING.get() else [ACTOR.get()] if ACTOR.get() else []
        withheld = [r for r in recipients if r not in allowed]
        recipients, subject = allowed, "[STAGE] " + subject
        body = "(From the STAGING server: a test copy of the app, not the live one.)\n\n" + body
    if only_to is not None:
        allowed = [r for r in recipients if r.strip().lower() in only_to]
        withheld += [r for r in recipients if r not in allowed]
        if withheld:
            log.warning("email test mode: withheld %r from %d recipient(s) not in email.only_to",
                        one_line(subject), len(withheld))
        recipients = allowed
    entry = {"to": recipients, "withheld": withheld, "subject": subject, "body": body, "reply_to": reply_to,
             "attachments": [a[0] for a in attachments]}
    if not recipients:
        _email_log({**entry, "status": "held back (stage: only the person clicking gets email)" if STAGE else "held back (test mode)"})
        return 0
    user = os.environ.get("CLUB_MINUTES_SMTP_USER")
    password = (os.environ.get("CLUB_MINUTES_SMTP_PASSWORD") or "").replace(" ", "")  # Google shows app passwords in groups
    if not (user and password):
        log.warning("SMTP not configured; email to %s not sent: %s", one_line(", ".join(recipients)), one_line(subject))
        _email_log({**entry, "status": "not sent (no SMTP settings)"})
        return 0
    try:
        sent = _smtp_send(recipients, subject, body, attachments, reply_to, user, password)
    except Exception as e:
        _email_log({**entry, "status": f"failed: {e}"[:200]})
        raise
    _email_log({**entry, "status": "sent"})
    return sent


def _smtp_send(recipients, subject, body, attachments, reply_to, user, password) -> int:
    reply_to = reply_to or os.environ.get("CLUB_MINUTES_SMTP_REPLY_TO")
    host, port = os.environ.get("CLUB_MINUTES_SMTP_HOST", "smtp.gmail.com"), int(os.environ.get("CLUB_MINUTES_SMTP_PORT", "587"))
    sender = Club().label  # the From name, unless CLUB_MINUTES_SMTP_FROM sets it all
    with smtplib.SMTP(host, port, timeout=30) as s:
        s.starttls()
        s.login(user, password)
        for r in recipients:
            msg = EmailMessage()
            msg["From"] = os.environ.get("CLUB_MINUTES_SMTP_FROM", f"{sender} <{user}>")
            msg["To"] = r
            msg["Subject"] = subject
            if reply_to:
                msg["Reply-To"] = reply_to
            msg.set_content(body)
            for name, data, mime in attachments:
                maintype, subtype = mime.split("/", 1)
                msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
            s.send_message(msg)
    log.info("email %r sent to %d recipient(s)", one_line(subject), len(recipients))
    return len(recipients)
