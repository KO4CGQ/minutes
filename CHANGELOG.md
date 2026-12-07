# Changelog

What changed in each version of Club Minutes. Ideas and requests: the repository's [Issues](https://github.com/KO4CGQ/minutes/issues). Security fixes are summed up here; their details are in the repository's [security advisories](https://github.com/KO4CGQ/minutes/security/advisories), once the fix is out.

The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/). Versions follow [semantic versioning](https://semver.org): the first number goes up for a change to settings, folders or command names that a club has to act on (a 2.0), the middle for new features, the last for fixes. Each version is a git tag (`v1.0.0`), and the app's footer shows the version that's running.

## Unreleased

### Added
- **Business items for an event:** a business item can be tied to one date of a calendar event ("I'm making a special hat for the Fox Hunt"), from the Calendar or the leader console. It's listed under that event on the Calendar, Home, the week's email and in members' calendar apps, instead of as its own due date, and follows the event if its date moves; its due date can be the event's day or a number of days or weeks before or after it, and moves with it. Taken off the event, it's an ordinary business item again, without a due date that came from the event. Cancelling a meeting asks whether to keep each of its items or untie it. Minutes list an event's items under Upcoming Events as they stood that night.
- **Moving the app to a new address:** the app can answer on its new address and its old one at once. Links, PDFs and calendar feeds use the new address, pages on the old one point members to the new one, and passkeys made on the old address keep working there while members add one on the new address. Admins can see who has moved. Steps in the server admin guide.
- **Dropped business items:** an item that's no longer needed can be closed as **Dropped** instead of Done, on the Business page, Home or the leader console, or when cancelling a meeting it's tied to. That night's minutes say "Dropped.", and it leaves Old Business as a done item does.

### Changed
- On the calendar, an event's **Edit** opens its form in the same window as its details instead of a separate page, and **+ Add an event** opens in a window too. The window has a bar along the top, as calendar apps do: Close and a ••• menu (Edit, Delete, and the previous or next date of a repeating event), and on the form Cancel (Discard once something's changed) and Save. If a save can't go through, the reason shows right there, with what was typed kept. The form is laid out like a calendar app's: a row per part with its icon, an All day switch, a Repeat row that can repeat every so many days, weeks, months or years (every 3 months, say), on several days of the week (Tuesday & Thursday, weekdays, or the days you tick), forever, until a date or a number of times, help behind ⓘ, and the settings few events need under More options. For a repeating event, Edit and Delete first ask which dates in a small window.
- Business items are tidier on a phone: in an item's window and in the leader console, Edit, Mark done, Drop it and Delete are in a ••• menu, as on the calendar (in the console, above the item, so its text keeps the full width); in the console, an Old or New Business item folds to its first line with ▾, every other item is lightly shaded, and New Business's boxes for a new item or motion sit in a card of their own (**Add item** leaves them empty for the next one); Add buttons (an item, a motion, a comment, pictures, a note, an account and others) stay disabled until there's something to add, and screen readers say so; and an item's window, like an event's, fills the phone's screen but for a thin edge. The formatting buttons over a text box wrap onto a second line on a phone instead of running off the side.
- Windows that open over a page (a business item's, an event's) hold the page behind them still instead of letting it scroll, and the large ones (an item's, an event's, the console's comments, a guest's application) share one size and shape. In the console, a new business item can have an owner, a due date and an event before it's added, each behind a **+** button, as on an item with none yet. While there's no quorum, the console's Motions card starts folded and is marked ⚠️ (a motion can still be added).
- A business item's due date on the calendar reads "Order the banner (due)" instead of "Due: Order the banner", so Home's Coming up no longer shows two colons in a row.

### Fixed
- Sorting a table by a column puts every row in order: numbers as numbers, dates by date, empty cells last either way. A column heading can also be sorted from the keyboard.
- On the calendar, business items' due dates and election days no longer show an Edit button that led to "Page not found".

## 1.3.2 (2026-12-05)

### Fixed
- **Backups to S3 or Backblaze B2** now upload to a bucket with Object Lock turned on, which refused every one before.
- The email about a failed backup says when that backup ran, instead of always "Tonight's", and gives the storage service's reason in one plain line.

## 1.3.1 (2026-12-05)

### Fixed
- **An officer adding a member's email** sends one confirmation email, not one for each click of Save, and it now says which officer added the address. The link works for 7 days instead of 15 minutes, a corrected address replaces the one still waiting, and the member's edit page shows that it's waiting for their click.
- **Backups to S3 or Backblaze B2:** an endpoint pasted with a space in it, or without `https://`, now saves correctly instead of failing every backup. With a B2 endpoint, the region is filled in for you.
- **Back up now and Download a backup now** start nothing while a backup is already being made, and the Backups page says one is running.

## 1.3.0 (2026-12-03)

### Added
- **Guests apply to join:** a regular guest can be sent a private link to the club's membership application, or hand in a paper one. The club writes its own questions, statement and emails, which can include the dues and fees. The sponsor confirms in the app (or on the paper form), the candidate is listed in the minutes, the vote is recorded at the meeting, and the new member's details come from the application. Each application has a PDF, kept as the club was when it was signed. Applications are handled by the Secretary role from the update; an admin can give them to another office.
- **Meetings on any schedule, cancelled or moved with a click:** every other week, the first Tuesday of the month, twice a week. When a meeting is cancelled or moved, members get an email (unless they've turned it off) and the chow night follows.
- **Clubs that aren't amateur radio clubs:** callsigns and license classes can be left out everywhere, and emails end "Thanks," instead of "73,". Members no longer need a callsign to join the roster.
- **Dues by the week, the month or the year**, with "behind" counted in that period. Meetings, cancellations and schedule changes never change what anyone owes.
- **Event webhooks:** the app can tell another service (a chat bot, say) when a meeting starts, is cancelled, moved or back on, and when minutes are published.
- **Plugins (experimental):** add-ons, each off until an admin turns it on, with what member data each uses and what it shares with outside services.
- **A web proxy on another machine** can be trusted for visitors' addresses, so sign-in records and bans are about the visitor, not the proxy.
- Admins can see how much space pictures take and how much the disk has free, with a warning when it's nearly full.
- A staging server keeps its own colours through its sync from the live app, and its tab titles start with 🧪, so the two can't be mistaken for each other.
- After a correction that removes private details from minutes, the business items from that meeting are listed, to check for the same details.

### Changed
- **When a member leaves**, their email, phone, address, birthday, photo and calendar feed link are deleted 90 days after they're made Inactive or a Silent Key. Their name, callsign, years of membership and offices are kept, and nothing is lost if they're made Active again in time.
- **The PDFs** say "Page X of Y" when longer than a page, and a page break no longer splits an item of the minutes or an application's question from its answer.
- In minutes made from now on, a faint line separates the items in every section, as it did in Community Reports. Minutes already published look as they did.
- **The leader console:** starting a meeting marks you present (in person or online), the minutes can only be submitted once they're on screen, members' comments on a business item open in a window from its **Comments** button, and the other reports stay folded away until needed.
- A member who changes callsign keeps everything: links to their page use the new callsign, and old links still work.
- A meeting's leader and recorder can correct its minutes while they still lead meetings, not for good.
- **The app's change logs no longer grow forever:** changes to the roster, the calendars and the chow list are kept 2 years, and the Treasurer's log 7 years unless an admin sets another time (at least 3, or for good). Older lines go the night after the update.

### Fixed
- Emoji show in the PDFs.
- A correction to a meeting's attendance now updates the quorum line in its minutes, and the leader console checks the quorum again when a motion is added.
- On iPhones, downloading a PDF opened it in place of the minutes (or, in Firefox, did nothing) instead of saving it.
- Minutes from before 1.2 no longer show a line between community reports: they look as they did when they were made.
- A page that needs admin mode now says so on a normal page, with a button to turn it on, instead of a line of code.
- Turning automatic updates off can no longer be undone by an update check at the same moment.
- A cancelled change to the club's colours could come back in the preview a moment later.

### Security
- Fixes the server's log keeping members' calendar feed addresses and sign-in link tokens.
- Someone signed out can no longer tell which video rooms are for members only.
- Someone who knows a member's email address can no longer stop them signing in with an emailed link for an hour.
- A callsign under `admins:` in club.yaml no longer makes an admin of a member who lists it as a former callsign.
- An automatic ban no longer shows whether an email address is a member's.
- Fixes a way a roster keeper could gain an admin's access; update soon.
- Another website can no longer get a visitor's internet address banned.
- A link to the calendar can no longer show a made-up message on it.

### For server admins
- Each update now installs the system packages a version needs; a server updating from 1.2 gets the PDFs' emoji font at its next update. `meeting_day` and `meeting_time` in club.yaml are now optional. Plugins are built as the app's own user, never as root, so a plugin's dependencies must come as wheels. The server admin guide has the details.

## 1.2.0 (2026-11-22)

### Added
- **Pictures** on community reports, business items, motions, comments and notes for the next meeting, up to four each. Members only, never public, and saved without the hidden details a phone adds (such as where it was taken).
- **Formatting** in reports, business items, comments and the leader console: bold, italic, lists, quotes, code and links (with words to show and a numbered QR code, if you like), from a toolbar above the box. **Preview** shows how it will look.
- **@ mentions:** a member mentioned shows as their name tag, linked to their page.
- **Business comments in the minutes:** the leader can add members' comments on a business item, and what's said about it at the meeting, under the item.
- **Quorum check** (optional): the leader console shows whether there's a quorum and the votes a motion needs, and the minutes record it.

### Changed
- **Published minutes stay as they were** when the roster, names, agenda or club details change later.
- A community report's name shows once, as the tag leading the report, in the PDF too. A club can show full names instead of short ones, and short names now tell apart members who share a first name and last initial.
- Business items, comments and notes can run to 5,000 characters, with a count; longer text is refused instead of cut off.
- **Download PDF** saves the file and keeps the minutes page open.
- In the formatting toolbar, **Preview** is an eye icon, and while the preview shows it turns into a pencil to go back to editing.

### Fixed
- On iPhones, an empty Due or Hold date box on the Business page shrank to almost nothing.
- On a phone, the top bar ran off the screen while a meeting's minutes were open.
- Keyboard focus was hard to see.
- A name the club never records could reach the minutes through a business item, a note or a motion.

### Security
- Hardening of uploads and of how the server updates itself. Update soon.

### For server admins
- This release upgrades the data (going back to 1.1 means restoring a backup made before updating) and makes root the owner of the app's code. The server admin guide has the details.

## 1.1.0 (2026-11-19)
- **Custom roles:** a club decides what each role may do and who has it (by office, or member by member), and can add roles of its own. Leading meetings (Meeting leader) and fixing published minutes (Minutes editor) are now separate roles, and a Secretary role gets the roster emails.
- **Correct these minutes:** the meeting's leader or recorder, a Minutes editor or an admin can correct minutes in the archive, with a reason and a side-by-side preview. Earlier versions are kept (for editors only, if a correction takes out private details), and members can be emailed what changed. Imported minutes can be marked as reviewed.
- **Video meetings (optional):** members join the club's own Jitsi Meet server already signed in; officers and meeting leaders host, and guests wait in the lobby. Each room has its own rules for who comes straight in and what guests may do, members can open rooms of their own, and a calendar event can name a room. Setting up the server: the video meetings guide, in Help for admins.
- **Recover admin access:** if the club can't reach its admins, the officers can make a member an admin and suspend the others, with approvals, a waiting period and every member told at each step. The last active admin can't be removed. The officers guide covers it, and choosing an admin, with a template admin agreement.
- **Email changes:** a new address takes effect once its owner confirms it, and the change signs them out everywhere. Only an admin can change another office holder's or an admin's email, status or callsign.
- **Support the app:** a **Support Club Minutes** link (Ko-fi) at the foot of the menu, and both ways to give (GitHub Sponsors or Ko-fi) on the About page.
- **Smaller changes:**
    - Replies to the minutes email go to whoever took them and whoever led the meeting, each only if they share their email with members; otherwise to the club's address.
    - **Join online**, on the calendar and Home, opens the meeting in a new tab.
    - The chow schedule shows every upcoming night, 16 to a page.
- **Fixed:** a member changing their own email never got the new one; a license class the roster spells its own way ("Extra") showed as none when editing that member, and saving their details cleared it; a picture in Help opened full size sits in the middle of the screen, with its ✕ at its corner.
- **Security:** fixes from a security review, including ways a member could see or change more than their role allows, and a hardening of the updater. Update soon.
- **Removed:** restoring backups made before 1.0.0 (a 0.x install restores them).
- **For server admins:** 1.1.0 upgrades the data, so going back to 1.0.x means restoring a backup made before updating (a failed update goes back by itself, data included). `club-minutes rename-id` finishes a callsign change that stopped partway (server admin guide). A member made Inactive or a Silent Key loses their saved choices, passkeys and sign-in records that night (the first night after updating, those already so); old sign-in records, the Email log, the admin log and the roster API's log keep 90 days.

## 1.0.1 (2026-11-15)
- **Security:** fixes a way a roster keeper could gain another member's access, an admin's included. Update soon.

## 1.0.0 (2026-11-13)
**Initial release.** Club Minutes has been redesigned so any amateur radio club can set it up and shape it to its own needs (its agenda, offices, dues, calendars and look) from the app. Earlier test versions (0.x) aren't listed here. From 1.0.0 on, settings, folders, services and command names stay the same from one version to the next; a change a club would have to act on waits for 2.0 (the developer guide's Compatibility section lists what that covers).

- **Meeting night:** the leader console takes the minutes live, step by step through the club's agenda (its own sections, order and hints), with attendance in person and online, guests, reports, Old and New Business, motions (mover, seconder, result) and upcoming events from the calendar. Members follow along live. One console holds the meeting at a time (others see it read-only, with Take over). Submit publishes the minutes and emails them to every member.
- **The minutes:** every meeting as a page and a PDF with the club's logo and colours, attendance stats, per-member history and guest tracking; one search box for minutes, members (nicknames too, and members' other spellings), guests, business, chow nights and events. Older minutes can be imported from PDFs with a plain parser (no AI), marked "imported, unreviewed".
- **Home:** what's next for each member: the next meeting (with Join online), their chow night and swap requests, their business items and dues, the latest minutes and what's coming up.
- **Business items:** Old and New Business carried from week to week, with owners, due dates, reminders, comments and history, and notes for the next meeting.
- **Calendar:** the club's events, planning and community calendars kept by the app, with chow nights, shared birthdays, business due dates and holidays for any country, state or region (plus the club's own); a place and an online meeting link per event; .ics import, private subscription links for phones and calendar apps, and calendars the club chooses to make public. The weekly meeting is set from Site → Club, from a Starting date on.
- **Members:** sign-in with a passkey or an emailed one-time link (no passwords); the roster kept in the app, with profiles, pictures, offices and their holders over time, and who changed what; each member chooses which emails they get, including a meeting-day email.
- **Chow** (an optional module): the rotation, swaps between members, reminders before your night, and who provided, missed or covered each night.
- **Treasurer:** who owes what (dues, fees, an optional certificate each member buys once), payments and expenses, regular bills and bills read at meetings, and committee funds; each member sees their own figures on Home.
- **Site** (admins): the club's name, callsign, logo, colours (light and dark), meeting night, place and online link, agenda, the club's offices and roles (what each allows and who has it), optional features, holidays and election days, bylaws references, date formats and names never recorded, set in the app over the server's club.yaml.
- **Admin and security:** admin mode for an hour at a time, confirmed with a passkey or an emailed link; admins managed in the app; viewing the app as another member (read-only); the guides in the app, with pictures and in the search (Help for members and officers, the server admin guide under Admin); a Security page with sign-ins, devices (sign one out), failed attempts with details, and bans (automatic after repeated failures from an internet address); changes accepted only from the app's own pages; a strict Content Security Policy.
- **Running a server:** one script installs it on Debian (`setup.sh`), with a hardening guide (fail2ban, keys-only SSH, automatic updates, the app's port closed to the LAN), and `club-minutes first-member` starts an empty roster; updates from the app (Update now, or nightly), rolled back if the new version doesn't start; a new version that stores data differently reshapes it by itself (after a copy, put back if it doesn't start), so updates within 1.x need no steps by hand; encrypted backups on a schedule, kept on the server and optionally sent to Backblaze B2 or Google Drive; an optional staging server with a one-way copy of the live data, whose email goes only to whoever's testing.
- **Every page works on a phone,** in light and dark mode. Every change is checked by the tests in Chromium, Firefox and WebKit (phone width, dark-mode contrast, the security policy), lint (ruff, shellcheck, zizmor), guards that what a club relies on is still there, that the screenshots match their pages and the docs' links work, and that no real-looking contact details get in, CodeQL, pip-audit and gitleaks. Vulnerabilities can be reported privately (SECURITY.md).
- **Deploy notes:** a server installed before 1.0.0 moves to the new names once, by hand, with the maintainer's move script (Update now can't do it, and this note keeps the nightly update from trying). A new install needs nothing more: `setup.sh`, then the server admin guide's Getting started.
