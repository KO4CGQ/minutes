# Server admin guide

For whoever runs the server: install, configure, back up and secure the app. It's in the app too, for the version that's running: Admin → Server admin guide.

## 🚀 Getting started (a new club)
Install on a Debian container, as root:

```sh
curl -fsSL https://raw.githubusercontent.com/KO4CGQ/minutes/main/deploy/setup.sh | bash
```

To set the server's time zone too: `… | TZ_NAME=America/Chicago bash` (otherwise it keeps the server's own; the app uses that unless club.yaml names one). Then:

1. **club.yaml:** copy `club.minimal.yaml` to `/etc/club-minutes/club.yaml` and fill in its three things:
    - `meeting_day` and `meeting_time` (optional: the first weekly meeting on the calendar; after that, meeting nights are set there, and Home tells leaders if there are none)
    - `auth: rp_id`: the HTTPS address members will use (passkeys only work there)
    - your own callsign under `admins:`

    Everything else is set in the app (step 3) or has a default; `club.example.yaml` lists every setting, for what's only in club.yaml (sign-in, email test mode).

    Then `systemctl restart club-minutes`.

2. **You, the first member:** `club-minutes first-member YOURCALL --first First --last Last --email you@example.org --class General` (the call and class are optional: leave them out for a club that isn't amateur radio; then `admins:` takes your member id, which it prints) starts the roster with you and prints a sign-in link. It runs once: with a roster in place it refuses, so it can't overwrite one.
3. **Sign in** with that link and add a passkey when offered. Turn on admin mode (name menu → Admin), add the other members on the Roster page, put the officers in their offices on the **Offices** page (Roster → Offices; that makes them officers), and set the club's name, callsign, logo and colours on **Site**.
4. **Email** (sign-in links, the minutes): the SMTP settings in `/etc/club-minutes/env` (Sign-in and email, below). Until then, links are written to the server's log (`journalctl -u club-minutes`), and the pages say so.
5. **Backups** (Admin → Backups), before anything is entered for real.

> [!TIP]
> **Existing servers:** root owns `/opt/club-minutes` from this version on (the app's user can read and run the code but not change it). The first update to this version only installs it; the next update, by hand or from the app, makes root the owner and rebuilds the app's Python environment (one line in its output says so). To do it at once, run `sudo /opt/club-minutes/deploy/update.sh` again right after updating, with the same `TAG=` if you gave one (safe to run twice).

> To update by hand: `/opt/club-minutes/deploy/update.sh` installs the latest main (`TAG=v1.0.0` before it for a release). Each update also installs any Debian package the new version needs (its `deploy/system-packages`, such as the PDF fonts) before starting it, and goes back to the version it had if one can't be installed. (Updating from 1.2, whose updater doesn't do this, the PDFs' emoji font arrives with the next update after it, or at once with `sudo apt-get install fonts-noto-color-emoji`.) Admin → **Updates** installs new releases from the app, or nightly. A high or critical security fix in one of the app's packages comes out as a patch release by itself, two days after the fix is published, so with automatic updates on a server gets it that night.

Good to know: the app runs as the `minutes` user on port 8000, with its settings in `/etc/club-minutes/` and its data in `/var/lib/club-minutes/`. `google-service-account.json` goes in `/etc/club-minutes/` too, only for backups to Google Drive.

## 🧭 The Admin page
In admin mode, the name menu's **Admin** lists the admin tools, each with a line of how things stand.

![The Admin page: Security, Backups, Updates, Site, Email log and this guide](screenshots/admin.png)

- 🛡️ **Security:** failed sign-ins today, bans. Its **Members** tab lists every member's last sign-in, passkeys and signed-in devices, so you can see who hasn't signed in or still uses emailed links. Sign-in records, failed attempts and emailed links are kept 90 days (each member's latest sign-in stays).
- 💾 **Backups:** the last one.
- ⬆️ **Updates:** what's running and what's available.
- 🎨 **Site:** the club's settings.
- ✉️ **Email log:** anything held back this week; every email is kept 90 days (at most the last 1,000). When a member becomes Inactive or a Silent Key, or leaves the roster, the daily job also takes their address out of it. 90 days after it first sees a member gone (noted in `removed.json`; no note, and no entry on the roster keepers' Monday list, for a leaver with no email, phone, address, birthday, photo, feed link or change-log lines, such as a Silent Key with no contact details), it also blanks their roster row's email, phone, address, birthday and sharing, and deletes their photo, calendar feed link and `profile-changes.jsonl` lines; backups made before then keep them until they age out. If more than a quarter of the roster is newly gone in one night, the job starts no clocks (`purge-hold.json`): the Admin page shows a notice with a **Confirm** button (admin mode; written to the admin log), which starts them that day. Members back on the roster are dropped from the hold. On Mondays the job emails the roster keepers the list of members waiting (once a week; respects `email.only_to`). On the first night after updating, every member already Inactive counts as newly gone.
- 🧪 **Stage sync**, on a staging server only.

## 🎨 Site settings
Admin → **Site** changes most of the club's settings in the app, checked as you save (a wrong value is refused, saying why) and used at once, without a restart.

![Site → Look: the logo, icons and colours](screenshots/site-look.png)

| Tab | What's there |
| --- | --- |
| **Look** | The logo (pages, minutes, PDFs), the browser tab icon and the phone home-screen icon, each with **Upload…** and **Reset** (the icons are made from the logo until one has its own). **Behind it**, so a dark logo on a see-through background still shows in dark mode. **Colours:** one main colour sets buttons, links, the top bar and the minutes' headings (pick it, or type or paste its code, like `#4f6f2a`, in the box beside it); the app makes light and dark palettes from it, checks every text colour is readable, and previews both before Save. |
| **Club** | The app's name, the club's name, whether it's an **amateur radio club** (members' callsigns and license classes shown and asked for, and emails signed "73"; unticked, they're hidden everywhere and kept in the roster, ticked again they come back; ticked by default when the club has a callsign, which is optional), the club's callsign (its field shows only while the box is ticked and saved; unticked, the callsign is kept), its **address, phone and website** (each optional, printed under the club's name at the top of the membership application's PDF), its **license classes** (Technician, General and Amateur Extra by default; the choices on the application and the roster; a member keeps one taken off the list; shown only while the box is ticked), time zone, short or full names ("Jane D" or "Jane Doe", wherever the app shows a member's name in brief; published minutes keep the names they had). Meeting nights aren't set here: they come from the calendar's entries ticked **Club meeting** (officers guide → Calendars). |
| **Agenda** | The meeting's sections in order (built-in and the club's own; ▲ and ▼ move one), for minutes made from then on (published minutes keep theirs), how many days before a reminder goes out, and the quorum rule (a percent of the members and/or a number of officers; empty, the default, turns the quorum check off). |
| **Roles** | The club's offices from its bylaws: each an officer's office or a board seat (like a trustee), with how many seats. Who holds each office is on Roster → Offices. Then the roles, one card each: what it allows, the offices that give it (whole titles only), the members picked for it, and who has it now. Rename any role, add the club's own (**Add a role**), remove one of the club's own, or put a built-in **Back to the built-in**. A save that would leave a permission with no role is refused; recording money always comes with the Treasurer pages. Admin isn't a role and no role edit can give it. |
| **Membership** | Guests applying to join. Visits before a guest may apply (3 by default, and the console reminds the leader at that many); days the emailed application link works (30); how long a candidate is listed in the minutes before the vote, in days or in meetings (0 days: the vote can be at the meeting where they are sponsored; in meetings, from the next one); whether members vote and what passes (unanimous, two thirds or a majority; unticked, the officers accept the application); months before someone the club turned down may apply again (24). **How long applications are kept**, each outcome its own: a new member's (while they're a member, until 90 days after they leave; or a time after it was signed, or after they leave), one the club turned down (90 days; the name and email stay until they may apply again), a withdrawn one (90 days), and an unfinished one (90 days). Then **the invitation email** (plain text, followed by the club's sign-off; `{guest}`, `{first_name}`, the club's details (below), `{link}`, `{days}`, `{until}`, `{next_meeting}`, `{visits}`, `{bylaws}`, `{dues}` (with how often, "$3.50 a week"), `{initiation_fee}` and `{certificate_fee}` are filled in, and `{link}` must be there; `{bylaws}` is a link to the club's bylaws that works for the guest while their application link does), **the form's welcome text** (under its heading, with bold, lists and links like a report, and line breaks as typed; empty shows a short thank-you; `{guest}`, `{first_name}` and the statement's placeholders below are filled in), **who may apply** (what the club asks of an applicant, under the welcome text, with the statement's placeholders; a tick prints it on the PDF too, under the title), **the details the form asks for** (each of callsign, license, address, phone and occupation required, optional or not asked; name, email and the signature are always required; a required license expiry can't be in the past; a tick asks which of email, phone and address members may see in the roster, all off until the applicant ticks them, shown on the PDF and applied to their profile when they're added from the application, where they can change them) and **the club's statement** (above the signature, formatted the same, with a link to the bylaws beside it when the club has added them; a generic one is there until changed, and it may be empty; the club's details from Site → Club (`{club}` its name, `{short}` its callsign, or its name for a club without one, `{address}`, `{phone}`, `{website}`), `{dues}` (with how often, "$3.50 a week"), `{initiation_fee}` and `{certificate_fee}` are filled in, the amounts as saved on the Treasurer pages' Settings (even with those pages off) on the day the application is sent; a statement or email that uses an amount can't be saved until it's set there). Under each of these texts, and what the sponsor confirms (which takes the statement's placeholders too), **Placeholders you can use** opens a list of its placeholders with what each fills in today and, for the club's details and the amounts, a link that opens where it's changed in a new tab (so the text being typed stays). Then **the club's own questions**: each is yes or no, pick one (round buttons) or pick several (tick boxes), with its choices, short text, long text, or a grid of ticks (its rows and columns). Each has a **Must be answered** tick (for pick several and the grid: at least one ticked); the others are marked optional on the form, and yes or no and pick one start ticked. A question's **Show only when** (a list to filter and tick) asks it only after an earlier yes or no, pick one or pick several question, or the License class, is answered a certain way: any one of the answers ticked ("If other, how did you hear about us?" after "Other"; a Volunteer Examiner question for General or Amateur Extra); on the form it appears when that answer is ticked, it's required only then, and one that wasn't asked is left out of the application and its PDF. Questions are asked in the order shown (▲ and ▼ move one); the pencil opens one to change it, the trash can drops it (or clear its words). Lists (choices, rows, columns, and the other lists on Site) have a box per item: ▲ ▼ move one, ✕ removes it, **+ Add** (or Enter in a box) adds one, and pasting several lines into a box makes a box each. **How the PDF looks**: whether the questions come before or after the statement, signature and sponsor (on the form, the signature is always last), the text size (normal or small) and the club's own words for its headings; **Half width**, ticked in two questions in a row, puts them side by side, on the PDF and on the form on a wide screen (not a long text; a grid only when its rows and columns are narrow enough, and up to three questions stack beside it). **Second picture**: printed opposite the club's logo (none until one is chosen; **Remove it** takes it off; saved with the tab). The applicant picks the style of their signature on the form, and members theirs under Your profile → Settings (random until they choose); what's signed keeps the style it was signed in. A page break keeps a question with its answer and the statement with its signature. A signed application never changes: its PDF is made when the applicant signs and kept, and later things are only added to it, once each, like ink on paper (the sponsor's signature, the dates voted, initiated and paid, an officer's signature). An app update, a rebrand or a name change leaves it as it was. The vote settings are used by the part of the app that lists candidates and counts votes. **Preview the form** opens the form in a new tab as a guest sees it, with the settings as typed, before saving (nothing is saved or sent), filled in for a made-up applicant (Jane Doe) with a sample answer to each question; change any of it and press its own **Preview the PDF** to see the PDF from what's typed (required answers first, as for a guest). **Preview the PDF** on the tab opens the PDF the club gets, filled in for the same made-up applicant. Both previews are marked "Preview" across the page; a real application's PDF never is. Each setting also reads from `club.yaml` (`membership:`, and `club: invite_after_visits`). |
| **Features** | The chow module, public calendars, holidays (any country or state, plus the club's own), election days, plugins (video meetings, once installed), how many pictures a member can add a day (20 by default), and **The club supports Club Minutes**. Ticked, it takes away the menu's Support link for everyone, has the About page thank the club, and drops the small "Made with Club Minutes by KO4CGQ" credit, a link to the project: from the sign-in page's corner, and (with a QR code) from the foot of each page of the minutes and application PDFs (minutes of meetings before the update that brought the credit never get it, nor that update's page-break rules: the app notes that day, in `pdf-credit-from` in the data folder). |
| **Calendar** | Public calendars, holidays (any country or state, plus the club's own) and election days. |
| **Connections** | **Trusted proxies**: web proxies on other machines, believed about visitors' addresses (below). **Event webhooks**: the address of a service that receives the app's events, which events it gets, and the secret that signs them (below). |
| **Bylaws** | The bylaws sections the app cites, the arrears rule, and a certificate members buy (a bond), if the club has one. |
| **Dates** | How dates are written (US order unless changed). |
| **Privacy** | Names never recorded: a guest with one is left out of the minutes, a line with one out of imported minutes. And how long the Treasurer's log is kept: 7 years unless you change it, to any number of years from 3 to 100 or forever (US guidance for nonprofits is to keep financial records 3 to 7 years). Only an admin in admin mode can change it, not the Treasurer, whose own changes the log records. |

![Site → Roles: what each role allows and who has it](screenshots/site-roles.png)

**Applications.** Who receives them is the permission **Receives membership applications** on Site → Roles (the Secretary role has it as it ships; if you changed that role, tick it for someone, or a save of Roles is refused until a role has it). Roster keepers send the link from Guests; only those who receive applications, and admins in admin mode, download the PDF. A member may download their own from their profile. A blank copy to print, with nobody's details, is on Guests for them and those who lead meetings. They live in `applications.json` in the data folder and their PDFs in `applications/` (readable by the app only, and in the backups), with the guest's link kept only as a hash. The daily job deletes an application, answers and PDF, as **How long applications are kept** on Site → Membership says: a new member's, one turned down (keeping only the names and emails, as invited and as they wrote them, until the months before they may apply again are up), a withdrawn one, and an unfinished one (the days after its link ran out unused, after the sponsor said no or never answered, or after the vote passed for a candidate never added, or after becoming a candidate if no vote passed). A club that keeps a former member's application longer than their roster details keeps their address and answers with it: say so to your members. No sign-in address is kept with the signature. Deleted data can remain in backups until they rotate, and in the Email log for up to 90 days. Nothing from an application (names, emails, answers) is written to the server's log, except that when the server can't send email, the app logs each email's subject, which names the applicant; and the application link is hidden in the Email log.

> [!NOTE]
> What's saved on Site wins over club.yaml until an admin picks **Back to club.yaml**. Sign-in (`auth:`) and email test mode can only be set in club.yaml; admins beyond the first are added under Security → Admins.

## 🔑 Sign-in and email
Members sign in with a passkey, or with a one-time link emailed to their roster address.

- **Passkeys** only work at the HTTPS address in club.yaml (`auth.rp_id`), or at an old one still listed in `auth.other_names` (below).
- **Moving to a new address.** A passkey only works on the name it was made on, so a club changing its address keeps the old one working until everyone has a new passkey:
    1. Point the new name (say `minutes.example.org`) at the app, with HTTPS, as the old one is. A web proxy in front of the app passes the new name too, and stays in **Admin → Site → Connections** (trusted proxies), or every member seems to come from the proxy's address.
    2. In club.yaml set `rp_id` to the new name and list the old one: `other_names: [minutes.example.net]`. Then `systemctl restart club-minutes`. The app answers on both. Minutes, PDFs, calendar feeds, the daily emails and every email to other people (the minutes when a leader submits them, chow and calendar notices, applications) use the new name, even when sent from a page on the old one; links back to the person asking (their sign-in link, admin mode's and recovery's confirm links, confirming a new email address) go to the name they asked on, where their passkey works; pages on the old name say the site is moving.
    3. Members sign in by emailed link on the new name and add a passkey there (the app offers one). Passkeys made on the old name keep working on it.
    4. **Admin → Security → Members** shows how many active members have a passkey on the new name, and who has one only on another name. When everyone has, remove `other_names` and restart. Don't keep a name listed after you stop controlling it: the app trusts every listed name for sign-in links and passkeys, so whoever took over a lapsed name could use it.
- **Email** needs `CLUB_MINUTES_SMTP_USER` and `CLUB_MINUTES_SMTP_PASSWORD` (a Gmail app password) in `/etc/club-minutes/env`. Without them, links go to the server log instead.
- **Locked out?** On the server: `club-minutes login-link N0CALL` (a callsign, member id or email) prints a one-time link for any member. These links count toward no limit.
- **Link limits:** a member gets at most 5 emailed sign-in links an hour per internet address, and 15 an hour from all addresses together, so a stranger who knows someone's email can't flood them. One internet address gets at most 20 links sent an hour, to all members together, so nobody can mail the whole roster (a clubhouse's members on their own browsers aren't held up: see below). Requests from a browser that member has signed in with before (a long-lived cookie, set at any sign-in and kept after signing out; it never signs anyone in; the cookie is `club_minutes_known`, kept 400 days) don't count toward either: they have their own 3 an hour, so a stranger can't lock the member out of email sign-in. **Sign out everywhere** and an email change make every browser a stranger again until it signs in. A passkey always works. The sign-in page answers the same for every address.

**Emailing the minutes:** when a leader submits them, every member with an email address (except Inactive and Silent Key) gets their own copy: the PDF, or a link, as each chose on their profile (or nothing, if they turned it off). Replies go to whoever took the minutes and whoever led the meeting, each only if they share their email with members, otherwise to the club's address. Each meeting is emailed once, and leaders see the outcome on the minutes page. If it doesn't go out (an email server problem, or a restart while sending), the minutes page shows **Send it now**, and the daily job tries again overnight (and drops the note of an email still unsent after 90 days); corrected minutes work the same way.

> [!TIP]
> **Testing email?** While club.yaml has `email.only_to`, only those callsigns or addresses get mail; everyone else's is held and logged. The submit dialog says which mode is on.

**Removing a test meeting:** `club-minutes delete-meeting 2026-12-31`, then `systemctl restart club-minutes`. The same goes for `import` and `import-correction`: the website keeps minutes in memory, so each of these three commands ends by telling you to restart it.

**A rename that stopped partway** (only from before 1.2, when a callsign change renamed the member everywhere; the app's log says so): the roster already has the new callsign. Stop the service, run `club-minutes rename-id OLD NEW` (the ids the log names; safe to run again), then start it.

## 🛡️ Admin mode
Admins get **Turn on admin mode** in the name menu. For an hour (or until turned off) they can see and do what officers can, with a red banner showing. Each switch is logged. Turning it on asks you to confirm it's you: with a passkey that checks your PIN, fingerprint or face (a security key that only takes a tap isn't enough here, though it still signs you in), or with a link emailed to you.

- **Who's an admin:** callsigns (or member ids) under `admins:` in club.yaml, and members made admins in the app (Admin → Security → **Admins**). Making someone an admin asks for a passkey or emailed link unless you confirmed in the last 5 minutes; each change is emailed to the other admins. There's always an active admin: the last one can't be removed, or set Inactive or Silent Key (an Inactive admin can't sign in, so doesn't count), and the Admin page warns while there's only one. A callsign or id on any admin list (including a former admin's) can't be given to a new member or as a member's new callsign until an admin removes it there. To step down, add a successor first. Only an admin in admin mode changes an admin's email or status. If the admins can't be reached, the officers can make a new one, and suspend admins, on **Recover admin access** (officers guide); suspensions are kept in `admins-suspended.json` and lifted on the Admins tab.
- Admins in club.yaml can only be removed there, so whoever has the server can always get back in.
- **View the app as …** (on a member's page): the app as that member sees it, read-only, until **Stop** or admin mode ends. Also logged.

## 💾 Backups
The app backs up its whole data folder into one compressed file, encrypts it with a passphrase only the admins hold, and opens it again to check it. It keeps the newest on the server and sends each to **S3-compatible storage** (Backblaze B2), a **Google Drive** folder, or both. If anything fails, the admins get an email.

![The Backups page before a passphrase is set](screenshots/backups.png)

Admin → **Backups** has the rest: **Back up now**, **Download a backup now**, the server's copies, the schedule (daily, weekly or by hand, at a chosen hour), how many to keep, and the S3 and Drive settings. Recommended: daily, 7 on the server, 30 on Drive, 90 days on S3.

> [!NOTE]
> Until the passphrase is set, scheduled backups don't run. With only the passphrase (no S3 or Drive), backups stay on the server: enough to undo a mistake, not to survive losing the server. The S3 secret isn't in the backups: re-enter it after a restore. Nor is the queue of outgoing webhook events (`webhook-queue.json`, `webhook-failure.json`): a restore must never send again events that already went out.

**Setup:**

1. **The passphrase:** `CLUB_MINUTES_BACKUP_PASSPHRASE=...` in `/etc/club-minutes/env`, then restart. The Backups page can **suggest** one (24 letters and digits in groups of four, easy to type from paper) and **check** yours (matches the server's, strength, and not among leaked passwords). Neither stores it.
2. **S3 / Backblaze B2:** a private bucket with a lifecycle rule (B2: Lifecycle Settings → custom rule for `minutes/`: hide files 90 days after upload, delete 1 day after hiding), and an application key limited to that bucket, read and write. Enter them on the Backups page. The app never deletes anything there.
3. **Google Drive:** a folder in a **Shared Drive** (Google Workspace); a folder in someone's My Drive fails, as service accounts have no storage of their own. Add the service account (its email is in `google-service-account.json`) as **Content manager**, and paste the folder's link on the Backups page.
4. **Back up now**, and check the page says where it went.

> [!WARNING]
> Keep a copy of the passphrase off the server: a password manager the admins share, and a printed copy somewhere safe. **Without it no backup can be opened.** It can't be set from the app on purpose: a stolen admin sign-in could otherwise set one it knows.

**Restore** (onto this server, or a fresh one set up with `setup.sh`):
```sh
sudo -u minutes /opt/club-minutes/.venv/bin/club-minutes restore BACKUP.tar.gz.enc /tmp/restored   # asks for the passphrase
systemctl stop club-minutes
rsync -a /tmp/restored/ /var/lib/club-minutes/ && chown -R minutes:minutes /var/lib/club-minutes
systemctl start club-minutes
```
`restore` only unpacks into an empty folder, never over live data. Members stay signed in, and passkeys keep working as long as the address is the same. Backing up and restoring stream through temporary files (in `backups/`, and in the restore folder), so memory stays small but the disk needs room for the data about twice over.

**The backups hold the data folder only, not `/etc/club-minutes/`:** `club.yaml`, the `env` file (with the backup passphrase), the list of installed plugins and `plugin-keys/` aren't in them. Keep a copy of that folder somewhere safe, off the server. After restoring onto a new server, put those files back and run `plugin.sh install`, which installs each plugin on the list again (see Plugins below). A plugin's own data is in the backups, but its code is not: a rebuilt server gets it from the plugin's repository, so it needs access to it.

**What an update promises: recovery, not rollback.** Any 1.x server updates straight to the newest 1.x, with no versions in between. Every update keeps a copy of the data first, and a failed update puts it back by itself and stays on the version before. Once an update has worked, older code isn't promised to read the new data: to go back, restore a backup made before the update, as below.

**After updating from 1.2, video meetings stay off until you install the meet plugin** (`sudo /opt/club-minutes/deploy/plugin.sh add meet URL`, with the address the kit's README gives: see Plugins below). The update moves the settings across, but the plugin itself isn't part of the app. Until it's installed, Updates and the update email say that `meet` is turned on but not installed.

**A version held back by "Wait for … before updating the app":** the app goes back to the version it had, and **nothing retries it by itself**: the automatic update doesn't try a failed version again (it emails you once, and the Updates page shows which plugin held it). When the plugin has a release that works with the new version, update again by hand (Updates page, or `update.sh`): each update first moves every plugin to its newest release, then checks. The same hold applies to a plugin that is ticked on but isn't installed (its install failed): the update goes back until it is.

**If an update stops part way** (a failed install, a plugin that won't install, the updater killed because it ran too long), it puts everything back: the code, the app's Python environment, the plugin list and plugins, the settings and the data, and starts the timers again. Only one update or plugin change runs at a time (a second says so and stops). Updates stop the app's timers while they run, retry the downloads three times, and need free disk space twice the size of the data folder (the backups aren't counted); if there isn't, nothing is changed and the update says so.

**Going back a version** (say, from 1.2 to 1.1): a version can't read data a newer one has upgraded, so put back a backup made before the update (Back up first on the Updates page, and automatic updates, make one in `backups/`), then install the older release. Anything changed since that backup is lost; the newer data stays beside it until you remove it.
```sh
sudo -u minutes /opt/club-minutes/.venv/bin/club-minutes restore /var/lib/club-minutes/backups/BACKUP.tar.gz.enc /tmp/restored
systemctl stop club-minutes
mv /var/lib/club-minutes /var/lib/club-minutes.newer && install -d -o minutes -g minutes -m 750 /var/lib/club-minutes
rsync -a /tmp/restored/ /var/lib/club-minutes/ && chown -R minutes:minutes /var/lib/club-minutes && rm -rf /tmp/restored
TAG=v1.1.0 /opt/club-minutes/deploy/update.sh
```

## 🔒 Security
The app blocks web visitors itself after repeated failed sign-ins (Admin → Security): 10 in an hour from one internet address bans it from signing in for 24 hours (LAN and tailnet addresses never are). Members already signed in from it keep working, and the public calendar stays open, since a clubhouse or a phone carrier puts many people behind one address. An old or used sign-in link doesn't count, only one the app never sent. An IPv6 ban covers the address's whole /64 block (shown as, say, `2001:db8:1:2::/64`), since a home gets billions of addresses. The same tab lists other hostile requests: **scanner probes** (addresses only attack tools ask for, like `.env` or `wp-login.php` files), which count toward a ban; and, listed but never counted, requests sent from another site's page (the address is the victim's, so they have no Ban button), actions a member's role doesn't allow, uploads over the size limit, and sign-in links asked for past the limit (an address not on the roster isn't counted either, so a ban can't show which addresses are members'). On **Failed attempts**, **Details** shows each attempt's device and browser, and a banned address links to its ban.

**Upload limit:** Security → **Uploads** → **Largest upload** (1–100 MB, 10 by default), for profile pictures, calendar imports and pictures on reports, business items and comments (each shrunk to 1600 px when saved). A proxy in front of the app (Caddy, nginx, Traefik) has its own limit, which must be at least as big. The tab also shows how much space the pictures take and how much free space the disk has; under 2 GB free it warns that pictures may stop saving (nothing is refused).

**Unused pictures:** a picture uploaded in the console but never saved with a report is deleted by the daily job once it is a day old (along with leftover `.tmp` files in `pictures/`), unless a report, item, comment or draft names it; the job prints how many it deleted.

**Hardening the server** (recommended). First, fail2ban for SSH: `apt install fail2ban python3-systemd`, then create `/etc/fail2ban/jail.d/sshd.local` (list your own LAN and tailnet under `ignoreip`, so you can't lock yourself out):

```ini
[sshd]
enabled = true
backend = systemd
ignoreip = 127.0.0.1/8 ::1 192.168.1.0/24 100.64.0.0/10
```

Then `systemctl restart fail2ban` and check it with `fail2ban-client status sshd`. To lift a ban: `fail2ban-client set sshd unbanip ADDRESS`. Also:

1. SSH with keys only: `PasswordAuthentication no` in `/etc/ssh/sshd_config`.
2. Automatic security updates, with restarts: `apt install unattended-upgrades needrestart`, then `dpkg-reconfigure -plow unattended-upgrades`. In `/etc/needrestart/conf.d/50-auto.conf` put `$nrconf{restart} = 'a';` (and, in a container, `$nrconf{kernelhints} = 0;`), or needrestart only lists what needs restarting.
3. **Close the app's port to everyone but the server** (below).
4. A firewall that otherwise allows only SSH (and, without Tailscale, the proxy's 80 and 443).

**A proxy on another machine.** The app believes what a proxy on its own server says about a visitor's address and `https` (the `X-Forwarded-For` and `X-Forwarded-Proto` headers); from anywhere else it ignores them, so behind a proxy on another machine every visitor looks like that proxy: a LAN or tailnet address, never banned, in every sign-in record. List the proxy on Site → Connections → **Trusted proxies** (admin mode, and a passkey or emailed link in the last few minutes), one address or range on each line. It works at once, and the card shows your own address as the app sees it and the proxy it came through, to check it.

- List only machines you run, by their own address where you can: one that's trusted can claim any visitor's address, to dodge a ban or get someone else banned. Anyone who can reach the app's port from a listed range can too, so ranges wider than a /16 (a /64 in IPv6) are refused.
- The proxy must add the visitor's address to the end of `X-Forwarded-For` (or replace the header), and set `X-Forwarded-Proto`. Caddy, nginx (`$proxy_add_x_forwarded_for`) and Traefik do, once told to. If it's itself behind another proxy, list both.
- Let that proxy, and nobody else, reach the app's port (below).
- The roster API still refuses anything that came through a proxy.

**Closing the app's port.** The app listens on port 8000 on every network, in plain HTTP: anyone on your LAN could use it there, around the HTTPS proxy, and a stolen sign-in would work over it. Only the proxy (Tailscale serve or Caddy on the same server, or a trusted one on another machine) and the roster API's callers (a tool's container, such as a chat bot's) need it. With nftables (`apt install nftables`), save this as `/etc/club-minutes-firewall.nft` (one `accept` line per caller, or none):

```
table inet club_minutes
delete table inet club_minutes
table inet club_minutes {
  chain input {
    type filter hook input priority filter; policy accept;
    tcp dport 8000 iif "lo" accept
    tcp dport 8000 ip saddr 192.168.1.50 accept
    tcp dport 8000 counter drop
  }
}
```

Load it at boot with a small unit, `/etc/systemd/system/club-minutes-firewall.service`:

```ini
[Unit]
Description=Close the minutes app's port
Before=club-minutes.service

[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=/usr/sbin/nft -f /etc/club-minutes-firewall.nft
ExecStop=/usr/sbin/nft delete table inet club_minutes

[Install]
WantedBy=multi-user.target
```

Then `systemctl daemon-reload && systemctl enable --now club-minutes-firewall`. Check from another machine on the LAN: `curl -m 5 http://SERVER:8000/login` should time out, while the app's https address still works. Don't use Debian's own `/etc/nftables.conf` for this: it starts with `flush ruleset`, which also removes Tailscale's rules. A Proxmox firewall rule on the container does the same job from outside.

## 🧪 Staging server (optional)
A second container that runs the app on a copy of the live data, to try a change before it's released. It pulls the live data **one way** (nightly at 03:00 server time, and **Sync now**); nothing on it can change the live server.

- Every page has a **STAGING** banner.
- Email goes only to the person whose click caused it, with "[STAGE]" in the subject; email nobody clicked for (reminders) is held. All of it is on the Email log.
- Roles are the same as live; passkeys are per address, so each person adds one on stage too (or uses emailed links).

**Setting it up:**

1. Set up the container as above (`setup.sh`; club.yaml with stage's own address under `auth:`; the SMTP settings), and `apt install rsync` on **both** servers.
2. On stage, as root: `ssh-keygen -t ed25519 -N "" -f /etc/club-minutes/stage-sync-key`.
3. On the **live** server, add its `.pub` line to `/root/.ssh/authorized_keys`, limited to reading the data folder:
    `command="rrsync -ro /var/lib/club-minutes/",restrict ssh-ed25519 AAAA... stage-sync`
4. On stage, add to `/etc/club-minutes/env`: `CLUB_MINUTES_STAGE=1` and `STAGE_SYNC_FROM=root@<live server>:./`. Leave out `CLUB_MINUTES_BACKUP_PASSPHRASE` (stage makes no backups).
5. On stage, install the sync's timer (`update.sh` doesn't, so the live server never gets it):

```sh
install -m 644 /opt/club-minutes/deploy/club-stage-sync.* /etc/systemd/system/ && systemctl daemon-reload
systemctl enable --now club-stage-sync.timer club-stage-sync.path && systemctl start club-stage-sync && systemctl restart club-minutes
```

Admin → **Stage sync** shows the last sync, **Sync now**, and **Pause nightly sync** (to keep test changes overnight). A sync replaces everything except stage's own sign-ins and passkeys, email log, backups, update settings and colours: give stage its own on Site → Look, so it can't be mistaken for the live app (its pages' titles in the browser's tabs start with 🧪 too). Stage updates like any server, from what its Updates page's Update from says (releases, release candidates or the `next` branch); a developer can also install a branch on it (developer guide).

> [!TIP]
> **Another time for the nightly sync?** `systemctl edit club-stage-sync.timer`, and put in:
>
>     [Timer]
>     OnCalendar=
>     OnCalendar=*-*-* 05:30
>
> (the bare `OnCalendar=` clears the 03:00), then `systemctl daemon-reload && systemctl restart club-stage-sync.timer`. Updates keep it.

## 🎥 Video meetings (Jitsi plugin)
Members can join the club's own [Jitsi Meet](https://jitsi.org/jitsi-meet/) server signed in from the app: it hands Jitsi a token saying who they are and whether they host, so Jitsi needs no passwords of its own and passkeys reach it. Video meetings are **a plugin** (named `meet`), the Jitsi plugin, available to supporters of Club Minutes together with the kit that sets up the Jitsi server. Install it as any plugin (Plugins, below), with the address and deploy key the kit's README gives, then tick **Video meetings** on Admin → Site → Features and open its **Settings** (the Jitsi server's address, the app ID, the rooms, and the shared secret). Its own guide, with the setup steps and every setting, is under Help once the plugin is on.

- **Updating from 1.2:** the first start of 1.3 moves what the app had (the `jitsi:` settings from club.yaml and Site, members' own rooms, the secret an admin made in the app, and the permission to host) into the plugin's data and ticks the plugin on, and a plugin that isn't installed yet then does nothing: install it, and video meetings are as they were. The update is undone with the rest if the new version fails to start. **Afterwards, remove the `jitsi:` block and `modules: jitsi` from club.yaml** (the app no longer reads them; club.yaml is yours, the app can't change it). A secret set as `CLUB_MINUTES_JITSI_SECRET` in `/etc/club-minutes/env` keeps working as it was.
- **Who hosts:** the plugin's "host video meetings" permission on Site → Roles (shown while the plugin is on), and admins in admin mode. Other signed-in members join without the lobby; anyone not signed in is a guest who waits for a host.
- **`/meet/<room>`:** signed-in members only (others sign in, then come back); the token works for that room only and expires in 5 minutes.
- **What the Jitsi server sees:** each member's name, callsign, app member id and whether they host the room, in the token, which is in the address the browser opens (so in the Jitsi server's web logs and the member's browser history; the app's redirect sends no referrer). Keep the server the club's own, and its logs as short as the club wants.

## 🧩 Plugins (experimental)
A plugin is an add-on someone wrote, a Python package installed in a folder of its own beside the app (`/opt/club-minutes-plugins/NAME`, with the packages it adds). Install one from its Git repository, as root on the server:
```
sudo /opt/club-minutes/deploy/plugin.sh add NAME git+ssh://git@git.example.org/OWNER/REPO.git#subdirectory=FOLDER [KEY]
```
NAME is the plugin's own name (its author says it); leave out `#subdirectory=…` if the plugin is the whole repository; KEY, for a private repository, is a read-only deploy key its author let in (the private key file: it's copied to `/etc/club-minutes/plugin-keys/`, readable only by root). It installs the plugin's newest release (a `vX.Y.Z` tag) and restarts the app. `plugin.sh list` shows what's installed and at which release; `plugin.sh remove NAME` uninstalls one (its data stays: the plugin's own file, `plugins/NAME.json` in the data folder, isn't removed with a leaver's details either; delete it by hand if the plugin is gone for good). **Trust the plugin's authors as you trust the app's:** each release of a plugin is built into a wheel by the app's own unprivileged user (`minutes`), never by root, and root installs only that wheel, with building switched off (so a plugin dependency that ships only source fails the install instead of being built as root: it must come as a wheel). It goes in the plugin's own folder, never in the app's Python environment, which root's update tools start: Python runs nothing from that folder by itself (no `.pth` or `sitecustomize` file), the app's own packages stay at the versions it was tested with (a plugin that needs other versions of them isn't installed), and a command a plugin brings stays in its folder, on no one's path: so no plugin code runs as root. The build, like the plugin once installed, runs as the app's user and can reach what the app can (its settings and data), so add only plugins whose repository you trust. Each app update, by hand or automatic, also moves every plugin to its newest release. If its repository can't be reached (it's down, or its author no longer lets your key in), the plugin stays at the release it has: the wheel built for it is kept in `/var/lib/club-minutes-plugins` (only root can read or change it), so an update, or going back from one, installs it without the repository. The release before is kept too, until the next update. The packages the plugin depends on come from PyPI, as the app's do. Before each install (an add, and every update), the server asks OSV (osv.dev, the open vulnerability database; it's sent only the names and versions of those PyPI packages, nothing about your club) about each one the plugin adds: one listed as malicious is refused (the plugin isn't installed, and at an update it stops running until its author fixes it), and known vulnerabilities are listed in the output (Admin → Updates shows it) without stopping anything. If OSV can't be reached, the install goes on and says so. This catches only what's already known about public packages; it can't judge the plugin's own code, so whose repository you trust stays the real check. If a plugin that's on won't run in the new version (it was written for another plugin API and has no release for this one yet), the update turns it off and says so on Admin → Updates (and in the update email); tick **Wait for … before updating the app** under it on Site → Features to have the update wait for it instead (the app goes back to the version it had, and Updates says which plugin held it). None of its code runs in the app until you tick it on **Admin → Site → Features → Plugins** (its build at install does run, as above), where each installed one is listed with what it does, **the member data it says it uses, why, about whom, and who it shares it with** (read this before ticking it on: it's read from the plugin's source, and the plugin is refused if it declares anything else once it runs), and, if it isn't running, why (it failed to start, or was written for another version of the plugin API). A plugin that's off has no pages, menu links, permissions or guide (one you turn off keeps its code in memory until the app restarts, unused). Its permissions appear on Site → Roles once it's on, and its settings page, if it has one, is its own tab on Admin → Site (and linked from its tick). A plugin's data is one file in the data folder (`plugins/`), so it's in the backups. If a plugin you turned on fails to start, the app runs on without it and the admins get one email per start. Plugins are experimental: the API may change before it is settled, and only install ones you trust, as a plugin runs inside the app: what it declares makes its use visible and the app refuses calls for data it didn't declare, but it can't stop a plugin written to misbehave. A plugin's requests to outside services made through the app are logged in `plugin-calls.jsonl` in the data folder (time, plugin, method, host, status; no path or contents), kept 90 days and at most 20,000 lines.

## 🔌 Roster API
For the club's other tools on the same server, for example a chat bot (Discord, Slack, Matrix) that gives members their roles, a mailing list kept in step with the roster, or a net logger that knows members' callsigns: `GET /api/roster` returns active members' `callsign`, `name`, `email`, `officer` and `former` (earlier callsigns, so a tool can follow a callsign change), as JSON. It holds every active member's email, shared with members or not, so give its token only to a tool the club trusts with them.

- Off until `CLUB_MINUTES_ROSTER_API_TOKEN=...` (a long random string) is in `/etc/club-minutes/env`.
- Then it answers only `Authorization: Bearer <token>` requests from the server itself or an address in `CLUB_MINUTES_ROSTER_API_ALLOW` (comma-separated; the tool's container), never through the web proxy. E.g. from the tool's container: `curl -H "Authorization: Bearer $TOKEN" http://<this server's LAN IP>:8000/api/roster`.
- Give the tool's container a fixed IP, and close port 8000 to everyone else (Security → Closing the app's port). Every call, allowed or not, is logged.

## 📣 Event webhooks
The app can tell another service on the club's side (a chat bot, say) when something happens to a meeting. Set up on Admin → Site → Connections, **Event webhooks** (admins, in admin mode):

- **The service's address:** https only (plain http only for `localhost`, `127.0.0.1` or `::1`, a receiver on the same machine). Changing the address asks you to confirm it's you first (a passkey or emailed link in the last few minutes); then save again.
- **Send when:** meeting started, meeting cancelled, meeting moved, meeting back on, minutes published. Nothing is sent without an address, a secret and at least one kind ticked.
- **The secret:** **Make a webhook secret** shows a signing secret once and keeps it in the data folder (`webhook-secret`, the app's only; in the backups). Making one asks you to confirm it's you first, like changing the address. A new one replaces it: the service must be given it. Never send it by email or chat. The card shows when the secret was made and by whom, and the last event the service took (a test event counts), so you can see it's in use. **Remove the secret** stops the events (until a new one is made) and drops any still waiting to be sent.
- **Send a test event** sends a `test` event with no data at once and says whether the service took it. The card shows the last failure (when, the kind, the error), until the next event is sent. No email is sent about failures. Every change to these settings is in the admin log (never the secret).

**How it sends:** each event is added to `webhook-queue.json` in the data folder and sent at once in the background. A 2xx answer is a success; anything else (or no answer in 10 seconds) is tried again after 1 minute, 5 minutes, 30 minutes, 2 hours and 6 hours, then the event is dropped (logged). The `club-minutes-webhooks.timer` (installed by `update.sh`, every minute) runs `club-minutes webhooks` to send what is due; with webhooks not set up it does nothing. Redirects are not followed. Each attempt is logged (time, kind, the service's host, the result; never the event or the secret).

**The request a service receives:** `POST` with a JSON body and these headers:

- `Content-Type: application/json`
- `X-Club-Minutes-Event: <kind>`
- `X-Club-Minutes-Signature: t=<unix seconds>,v1=<hex>`, where `hex` is the HMAC-SHA256, keyed with the secret, of `<t>.<the raw body>` (the digits of `t`, a dot, then the body's exact bytes). It is made fresh at each attempt, so check it against the raw body before parsing, compare in constant time, and refuse a `t` more than 5 minutes from your clock.

```json
{"id": "9f2c1d0e5b7a4c3e8d6f0a1b2c3d4e5f", "kind": "meeting_cancelled", "sent": "2026-11-24T19:02:11-05:00",
 "data": {"date": "2026-12-01", "title": "Example Radio Club meeting", "reason": "Holiday", "url": "https://minutes.example.org/calendar?start=2026-12-01"}}
```

`id` is 32 hex characters, the same on every retry of an event: remember the ones you handled and ignore a repeat. `sent` is when the event happened, with its offset. Dates are `YYYY-MM-DD`, links absolute. The app adds no member's name, email or other personal data, and nothing from the minutes' text (a title or reason is sent as a leader typed it). `data` by kind:

| `kind` | `data` |
|---|---|
| `meeting_started` | `date`, `title` (the calendar series' title), `url` (the meeting's page), `online_url` (that night's video link, or `null`) |
| `meeting_cancelled` | `date`, `title`, `reason` (as typed, may be `""`), `url` (the calendar) |
| `meeting_moved` | `date` (the original), `to` (`YYYY-MM-DDTHH:MM`, or `YYYY-MM-DD` for an all-day series), `title`, `reason`, `url` |
| `meeting_restored` | `date`, `title`, `url` |
| `minutes_published` | `date`, `title`, `url` (the minutes) |
| `test` | `{}` |

To check by hand: `printf '%s' "$t.$body" | openssl dgst -sha256 -hmac "$secret"`.

## 📜 Bylaws
The Bylaws page shows the club's constitution and bylaws from `bylaws.md` in the data folder (`/var/lib/club-minutes/bylaws.md`). It's kept out of the public repo.

## 🍲 Importing a chow spreadsheet
Once, for a club moving its chow list into the app: `club-minutes chow-import FILE.xlsx --order "Surname,Surname,..." --next Surname` prints what it found, including anything to check; add `--write` to save it (it won't overwrite an existing schedule).

## ⚙️ club.yaml
`/etc/club-minutes/club.yaml` (copied from `club.example.yaml`, which explains each setting). Most of it can be changed on Site instead; these only here:

- **Sign-in:** `auth:` (the HTTPS address passkeys use, how long a sign-in lasts).
- **Admins:** `admins:`, the callsigns (or member ids, for a member without a callsign) who can always get in. A member's former callsign doesn't count: after a new callsign, list the new one (or the member's id). An entry that names no current member is logged when the app starts.
- **Email test mode:** `email: only_to:`.
- **Privacy:** the private never-record list.
- **Offices:** `offices:`, the club's offices (a title with one seat, or `{title: Trustee, officer: false, seats: 3}` for a board seat).
- **Roster keepers:** `roster_keepers:`, the offices the Roster keeper role starts with (`[Secretary, Treasurer]` by default; admins in admin mode always can). Once an admin changes that role on Site → Roles, the page wins.
- **Starting links** for the Links page.

People, their titles and who may lead come from the roster the app keeps, edited on the Roster pages.

## 🗂️ Where things are kept
All in the data folder (`/var/lib/club-minutes`), and all in the backups:

- **State:** the roster (`roster-sheet.json`, rebuilt into `roster.json` daily at 04:00), `events.json` (calendars), `chow.json`, `business.json`, `treasurer.json`, `applications.json` and `applications/` (membership applications and their kept PDFs: personal, deleted by the daily job as Site → Membership says), `email-prefs.json`, `settings.json` (each member's display choices), `site-settings.json` (Site), `webhook-secret`, `webhook-queue.json` (events waiting to be sent), `webhook-failure.json` and `webhook-sent.json` (the last failure and the last event sent), `branding/` and `branding.json` (Look), `admins.json`, `limits.json`, `backup-settings.json` (not in the backups: it holds the S3 secret).
- **Logs**, each change with who made it: `profile-changes.jsonl` (roster), `calendar-log.jsonl`, `chow-log.jsonl`, `treasurer-log.jsonl`, `admin-log.jsonl`, `api-log.jsonl`, `email-log.jsonl`, `plugin-calls.jsonl` (each add-on's call to an outside service: time, add-on, method, host and status, never the path or contents). The admin, API and add-on call logs keep 90 days, and at most 20,000 lines (the daily job trims them); the roster, calendar and chow logs keep 2 years, and the Treasurer's log 7 years unless you set it on Site → Privacy; the API log holds only calls from allowed addresses. The server's own log (`journalctl -u club-minutes`) lists each request without its secret: a calendar feed's address, an application link's and a sign-in or confirm link's token show as `…`.
- **The minutes:** a folder per meeting, with `emailed.json` beside each saying who it was sent to.
- **`data-version`:** which shape the files are in. A new version that stores something differently reshapes the files itself at start, after copying the folder to `before-upgrade/` (not in the backups); if it then doesn't start, the update puts that copy back and returns to the version before. A week after a good update, the daily job deletes that copy (it holds details the app has since deleted, such as leavers' and old applications'). An older version won't start on data a newer one has reshaped: restore a backup made before the update instead.
