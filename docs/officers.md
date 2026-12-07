# Officers guide

For officers, meeting leaders, minutes editors, roster keepers, calendar editors and the Treasurer: running the club from the app. What every member sees is in the [members guide](members.md).

## 🔑 Who can do what
What a member may do comes from their **roles**. A role is given by the offices a member holds (the whole office title: "Assistant Treasurer" isn't the Treasurer's office, and a title that isn't an office gives no role) and by members picked by hand. Admins set what each role allows, which offices give it and who is picked, and add the club's own roles, on **Admin → Site → Roles**. A member's roles show on their page. As each role ships:

- 🏛️ **Officers** (holders of an officer's office) see every member's contact details and Roster changes, and can undo profile changes; they moderate (any business item, motions, comments, pictures, the calendar change log), lead meetings and edit the calendar too.
- ✏️ **Minutes editors** (holders of any office) correct minutes already in the archive. A meeting's own leader and recorder may correct its minutes for as long as they can still lead meetings.
- 🎙️ **Meeting leaders** (picked on Site → Roles) run the meeting console and edit the minutes and the calendar.
- 📅 **Calendar editors** (picked on Site → Roles, say the net manager) edit the calendar.
- 📋 **Roster keepers** (holders of the offices that add members: the Secretary and Treasurer, unless the club picks others) edit the roster.
- 📨 **The Secretary** gets the roster emails (new members, roster changes, the chow list) and, as it ships, the membership applications (the "receives membership applications" permission; admins give it to anyone on Site → Roles).
- 💰 **The Treasurer** records money, and sees the Treasurer pages.

> [!TIP]
> Admins can do all of the above while admin mode is on.

## 👥 The roster
**Roster** in the menu. Members keep their own email, phone, address, birthday and sharing choices up to date on their profile.

- **Officers see everything**; other members see only what each member chose to share.
- **Every profile change** is emailed to the Secretary and listed under **Roster → Recent changes**, where any officer can undo it. Changes are kept for 2 years.
- **Editing a member** (roster keepers): **Edit roster details** on their page, in four tabs, each saved on its own. **Details:** name, license class (amateur radio clubs), status, contact details and other spellings of their name. **Titles:** their offices (shown; they change on the Offices page, which keeps their history) and other titles (ticked from those the club uses, or added). Roles aren't set here: they follow the offices, or an admin gives them on Site → Roles. **New callsign** and **Membership log** (joined, left, suspended…). Not their birthday or sharing choices: those are theirs.
- **Another member's email or status** are permissions of their own (Roster keeper has both, as it ships). A member's email, status and callsign are changed by an admin in admin mode, not a roster keeper, when the member holds an office, is an admin, or can do something the roster keeper can't; their phone, address, titles and other spellings stay everyday roster edits. A new email waits for its owner: a link goes to the new address, naming you, and the old one is told at once; the change happens when the link is opened (within 7 days), and signs the member out everywhere. Until then the member's edit page says it's waiting, with when the link was sent and until when it works; saving the same address again sends nothing new, and a different one (a typo fixed) replaces it, so the first link stops working.
- **Callsigns are optional.** In an amateur radio club (Admin → Site → Club), a member's callsign and license class may be left blank when adding them; they're shown by name, and the **New callsign** tab adds one later. A club that isn't an amateur radio club doesn't see callsigns or license classes anywhere, and the **New callsign** tab is gone.
- **A new callsign** (vanity call or upgrade): **New callsign** on the same page. The app records the new call and the date on the Membership log and keeps the old call as one of their other spellings. Nothing else moves, and old links and sign-ins keep working. Their page address now uses the new call.
- **When a member leaves** (status Inactive or Silent Key, or taken off the roster): the next night their sign-ins, email choices and settings are deleted (failed sign-in attempts, which are only a time and an address, age out after 90 days). **90 days after that** (only for a member with something to delete: a leaver with no email, phone, address, birthday, photo or calendar feed, such as a Silent Key with no contact details, gets no countdown and isn't listed), their roster row's email, phone, address, birthday and sharing choices, their profile photo, their calendar feed link, their lines in Recent changes and (unless the club keeps them longer) their membership application are deleted too, and the page of a member waiting for this says on what date (roster keepers only). Setting them Active (or Prospect) again within the 90 days cancels it; after it, their old details are gone and are entered afresh. What stays: name, callsign, license class, status, titles, other spellings, the Membership log (their years of membership), offices with their dates, and their name in minutes and business. Backups made before the deletion still hold the details until they age out. **A big night:** if more than a quarter of the roster becomes Inactive or leaves in one night (a bad bulk edit or import), no countdown starts for them; an admin sees a notice on the Admin page and confirms (the countdown then starts that day), and if the roster is fixed first, nothing happens to them. **Every Monday** the roster keepers get an email naming the members waiting and the date their details go (nothing when nobody is waiting); it's under *Roster updates* in Email settings.
- **Birthdays and anniversaries** a member shares show at the meeting's Attendance step.
- **Recover admin access** (a link at the foot of the Offices page, `/recover`): for when the club can't reach its admins, or one is working against it. An officer names a member to become admin (any active member; they accept it themselves) and, if needed, admins to suspend, with the board's motion if there was one. A majority of the officers (at least 2) approve, each confirming it's them with a passkey or emailed link; once the member has accepted, it completes after 7 days. If an admin objects, it needs two-thirds of the officers and 14 days: an objection can delay it, not stop it. Every member is emailed at each step. The officer who started it can call it off, or a majority of the officers by each asking; and if it isn't approved and accepted within 30 days, it ends by itself. A suspended admin's rights stop counting (club.yaml's too) until another admin lifts it on Admin → Security → Admins. It can't protect against someone with the server itself.
- **Offices** (Roster → Offices): who holds each office now and who held it before. An admin changes a holder in one step; the app updates both members' titles, logs it and emails the officers. **Add a past term** adds history only.

![Editing a member's roster details](screenshots/roster-edit.png)

![The Offices page, in dark mode](screenshots/offices.png)

## 📝 Guests and membership applications
**Guests** in the menu lists everyone who has visited. A guest who has come as often as the club asks (an admin sets it on Site → Membership) shows **Send or record application** to those who receive applications, and **Send the application** to roster keepers (other members see "Regular"). It opens a small window for that guest with everything that can be done for their application (send it, pick a sponsor, record a paper one, withdraw, add as a member); once there is an application, its step (say "Waiting for the sponsor") is the button, and the window also has the application's PDF. At the meeting, the leader can send it too: the console's **Review** step lists each guest at the visits the club asks (tonight's counted) with an email box and **Send the application**, so the guest can give their email before they leave.

1. **Type the guest's email** and press **Send the application**. They get an email with a link only they can use (an admin can change the email's words on Site → Membership, and the guest can read the club's bylaws without signing in while their link works). It works for the number of days the club set, and until they send the form in. Sending again to the same guest replaces the old link; a guest whose sponsor declined can fill it in again that way, though picking another sponsor yourself is simpler (3, below). If the club turned them down not long ago (the months are set on Site → Membership), the app says so and sends nothing.
   **A blank copy to print:** **Blank application to print (PDF)** at the top of Guests, for those who lead meetings, keep the roster or receive applications (and admins). It has the club's own order, headings, questions and statement as Site → Membership has them now, with lines and boxes to fill in by hand. Every question prints: the ones the online form only asks after a certain answer are numbered under their question (6a) and say when to answer them ("If Yes to 6").
   **On paper instead:** if a guest hands in a paper application at a meeting, press **Send or record application** beside the guest on the Guests page and use **They handed in a paper application** there (those who receive applications, and admins), set **Handed in on** if it wasn't today (not in the future, nor over a year ago), pick their sponsor and fill **The sponsor signed it on** with the day they signed the paper form, and press **Record it** (you can be the sponsor yourself). Nobody signs a paper application in the app: its details are on the paper, so the sponsor and the officers sign the paper form. If the sponsor hasn't signed yet, leave the sponsor at **no sponsor yet**: it waits on the Guests page, not listed in the minutes, until you record the sponsor under **Their sponsor** once they've signed, or the leader records them in the console when they confirm in person at a meeting. The app keeps who recorded it and the day it was handed in, and the PDF says both. Once sponsored, the candidate is listed in the minutes, voted on in the console and added with **Add as a member**, where you type in their details from the paper. Keep the paper: the app's PDF for it says the details are on the paper form, and records the sponsor as plain text (no signature line).
2. **The guest fills in the form** without signing in: their details (the club chooses on Site → Membership which are required, optional or not asked (License class set to required leaves out "None yet", for a club that asks for a license; the sponsor too: not asked, those who receive applications pick one on the Guests page), the small hint under each, and a welcome text for the top of the form; the form marks each required one with *), the club's own questions, the club's statement, a tick that they accept it (its sentence is the club's to word, on the same tab), and their full name typed to sign (it must be the name they wrote at the top). The form opens with the guest's name and email as the club has them, and they can correct either. A **changed email** has to be confirmed before the form can be sent in: the app emails a six-digit code there, to type on the form (it works for 15 minutes; a few can be sent for each link). Your email about the application and the guest's window on the Guests page then say **Invited as …**, the name and email you had, whenever either differs; the address the link went to gets a short notice; the PDF shows only what they signed. They pick a **sponsor** from the Active members (names only).
3. **The sponsor** is typed by the applicant (name or callsign; optional). When it matches exactly one Active member, that member is asked at once. Otherwise (a misspelling, two matches, or none named) the application waits and the guest's window on the Guests page (tap their step) shows "Sponsor typed: …" (or "No sponsor named") with a member list and **Ask this sponsor**, for those who receive applications and roster keepers. The sponsor gets an email with a link to a page in the app (they sign in first; it also waits on their Home page, with **Answer**, until they answer): **Sign as sponsor**, which puts their name on the PDF as their signature, or **I can't sponsor them**. The application then becomes a **candidate**, or waits. Members whose name or callsign comes close to what was typed ("J Doe" for Jane Doe) are listed first, under **Likely**. When exactly one member comes close, the app also emails them: the guest typed "…" as their sponsor, which may be them. They can claim it (**Sign as sponsor**) or answer **Not me, or I can't**, and you get an email to pick someone else; meanwhile you can still pick a member yourself. **After a sponsor says no,** pick another in the same window: the applicant fills in nothing again, the window says who can't, and nothing about it goes on the application.
4. **What the Secretary gets** (anyone with the "receives membership applications" permission): an email when it's sent in and when the sponsor confirms (or a note that the sponsor declined; the applicant is told too), each pointing to the Guests page. No PDF goes by email: it stays in the app. The applicant gets an email saying it arrived, and can download their own copy as a PDF from the thank-you page for an hour after sending it. Someone who'd rather not apply online can fill in the club's paper form at a meeting, as before. Those who receive applications can also **Withdraw** an application on the Guests page (sent, waiting, declined or candidate). The Guests page shows each guest's step (sent, waiting for the sponsor, sponsor declined, candidate), and those who receive applications can download the PDF there. The PDF ends with a "For the club" block for the date voted on, the initiation date and what has been paid, to fill in. A signed application keeps the club as it was that day: later changes to the club's name, logo, address, phone, website, the statement, the sentence beside the box they ticked (shown on the PDF above the signature as "Agreed to"; a paper application has none), the questions, the amounts or these lines don't change it, and the sponsor's name is kept as it was when they confirmed. Only the "For the club" dates fill in as the club records them.
5. **The candidate in the minutes.** From the next meeting after the sponsor confirms, the minutes list the candidate under **Membership Applications**: "Jane Doe has applied for membership, sponsored by John Doe." Only the name (and callsign) and the sponsor; nothing from the form. They stay listed until the vote. If an admin set **listed days** on Site → Membership, the vote can't be recorded until that many days after the first meeting that listed them; the console says when. With 0 days, a candidate sponsored at a meeting (see **Record the sponsor at the meeting**, below) is voted on at that same meeting.
6. **Record the sponsor at the meeting.** An application still waiting for a sponsor (none named, or asked and not answered, or declined) is listed at the top of the console's **Membership Applications** step, which shows up for it even with no candidate yet. Pick the Active member and how they confirmed: tick **They confirmed it here, at the meeting**, give the day under **They signed the paper form on** (not in the future, nor over a year ago), or both, and press **Record the sponsor**. It becomes a candidate at once, and the PDF says who recorded it. Each application's card says how and when it was received ("Applied online on Tue Dec 1", or "Handed in on paper on Thu Nov 26 (recorded Dec 2 by Jane Doe)"), and a candidate's, when the sponsor signed the paper. You can record yourself as the sponsor if you receive applications, or if the application already names you (the sponsor the applicant typed, or the one asked); otherwise someone else records it. A member who already declined can't be picked.
   **The vote** is recorded in the console, in the same step, by whoever is taking the minutes. With voting on, count the paper ballot and type the **Yes** and **No** votes (the members present are shown to compare); the app says whether it passed under the club's rule (unanimous, two thirds or a majority) and the minutes say "voted on: passed (12–0)" or "not passed", with the counts only, never who voted how. That result line, counts included, stays in the published minutes. Typing a new count replaces the old one while the minutes are open. With voting off, press **Accept them** instead. When the minutes are submitted, a passed or accepted application gets its date voted on; one that didn't pass is turned down, and they can't be sent a new link for the months set on Site → Membership.
7. **Add as a member.** In the window of a candidate who passed (tap "Candidate"), the Guests page shows **Add as a member** to the Secretary and Treasurer (and admins). It opens Add a member filled in from the application, so nothing is typed twice; check it and press Add to the roster. If the application asked which details members may see, their choices are applied to their profile (they can change them there); otherwise sharing starts off. The application then shows as a member, with today as the initiation date. Their guest visits stay with them, under the name they were listed as a guest too: a name corrected on the application joins later visits under it to the same guest, while the app keeps the application. The PDF's "For the club" block gets the initiation fee and certificate dates from the Treasurer's records, the night after they're recorded; what's written on it then stays, so correct a slip the same day. The club's own lines (a signature, say) are signed in the app by those who receive applications, with **Sign: …** in the guest's window or on the member's page (it can't be undone), or in pen on a printed copy.

> [!NOTE]
> An application is personal. The app deletes it, answers and PDF, when the time the club set is up (Site → Membership → How long applications are kept): an unfinished one (for a candidate never added as a member, counted from the vote that passed, or from becoming a candidate if none did), a withdrawn one, one the club turned down (only the names and emails stay, as invited and as they wrote them, until the months before they may apply again are up), and a new member's (by default when their other details go, 90 days after they leave). The form's accept tick tells the applicant their name is listed in the minutes.

## 📅 Calendars
**Calendar** in the menu. The app keeps three calendars: **Club events** (meetings, nets, VE testing, fox hunts), **Planning** (officers' dates, like the annual meeting) and **Community** (what's on nearby). It adds chow nights, shared birthdays (never private ones), business items' due dates (on Planning), and holidays and election days if an admin turned them on. Tap an event for its details. The bar at its top has **Close** and **•••**: a calendar editor's **Edit** and **Delete**, and for a repeating event **Go to previous occurrence** and **Go to next occurrence**. Edit opens the event's form in the same window, and **+ Add an event** opens one too; its bar has **Cancel** (it reads **Discard** once you've changed something, and goes back to the details) and **Save**. An **ⓘ** explains a box in a sentence, and the settings few events need (time zone, leaving it out of Upcoming Events, Club meeting, chow) are under **More options**, open by themselves when one is set. **All day** hides the times. To repeat an event, turn on **Repeat** and pick how often: every, every other or every so many days, weeks, months or years, on which day (for weeks, its own day, a pair such as Tuesday & Thursday, weekdays, or the days you tick under "on (select days)"; for months, the date or the weekday, such as the 2nd Tuesday; "on some Tuesdays" lets you tick the weeks), and whether it repeats forever, until a date, or a number of times. For a repeating event, **Edit** and **Delete** first ask which dates: this date only, this and following dates, or every date. This date only leaves out the Repeat row: one date can't change how the series repeats.

![The calendar's month view, in dark mode](screenshots/calendar.png)

**Dropped business items.** An item the club no longer needs (a plan it gave up, or something a cancelled event made moot) can be closed as **Dropped** instead of Done: **Drop it** in the item's **•••** menu, in its window on the Business page and Home or beside it in the leader console. The minutes that night say "Dropped." where a done item says "Done.", then it leaves Old Business like a done one. The Business page lists it under **Done or dropped**, with who dropped it and when in its history, and **Reopen** brings it back, as for a done item. Minutes already submitted aren't changed. Only the item's owner or an officer can drop it.

**Business items for an event.** When a member says what they'll do for an upcoming event ("I'm making a special hat for the Fox Hunt"), make it a business item tied to that event's date instead of a plain dated one. On the Calendar, tap the event and use **Add a new item**, or **Attach an item from the Business page** (opening one closes the other); each tied item shows as a card with a **Detach** button, which asks first and unties it (it stays an ordinary business item; a due date set from the event is cleared, one set by hand is kept). After adding, attaching or detaching, the event's window opens again, so you can carry on. Attaching leaves an item's due date as it was. In the leader console, a business item's **event** box does the same, from the calendar's upcoming events. It has the usual owner and a **Due** choice of three (a new item starts on the first): **on the event's day**, **a number of days or weeks before or after the event** (up to 52 weeks or 365 days), or **on a date** you pick. The first two move with the event if its date changes; a set date stays put; it's listed under the event (a finished one marked ✓ Done, or "Done:" in the email and calendar apps) on the Calendar, Home, the week's email and members' calendar apps, and gets no separate "Due" line. It follows the event: a changed date or a split series keeps it, a series moved to other days moves it with them, and if its date is deleted (or an .ics re-import drops it) it becomes an ordinary business item (a due date set from the event goes with it). An **ⓘ** beside Due and Untie explains each in a sentence. **Deleting** a date (or its series) turns its items into ordinary business items; an officer, or someone who owns all of them, can do it, and anyone else is asked to get an officer (the form lists the items first). **Cancelling** a meeting night keeps its items tied by default (their due dates show on the Planning calendar while it's cancelled, and they're back under the meeting if you put it back); an officer, or whoever owns all of them, can pick **Untie it** or **Drop it** (closed as dropped) for any, instead of leaving it tied, and for everyone else the items stay tied until an officer unties them.

**Adding and changing events** (leaders and calendar editors):

- Start, optional end, where, notes, an **Online link** (shown as a **Join online** button), and a time zone if it isn't the club's (Field Day in UTC, say).
- **Repeats**: daily, weekly, every 2 weeks, monthly (2nd Tuesday, last Tuesday, 1st and 3rd Tuesday, or a date), yearly.
- Change or delete a repeating event for **this date only**, **this and following dates**, or **every date**.
- Look-alike events on the same day are marked **possible duplicate**; delete one if they're the same.
- **Club meeting** and **Chow at this meeting** (Meeting nights come from the calendar, below).
- **Leave out of the leader console's Upcoming Events**: tick it for things not worth reading out (the weekly meeting is ticked already).
- **Who changed what** (officers) lists every change.

**Meeting nights come from the calendar.** On a repeating Club events entry, tick **Club meeting**: its dates are then the club's meeting nights, for Home's next meeting, the business notes' meeting list, the meeting-day email, the leader console and the Start meeting button. Any schedule the repeat menu can say works (every 2 weeks, the 1st and 3rd Tuesday); a club that meets twice a week adds a second entry. With the chow module on, **Chow at this meeting** says whether the chow schedule has a night for each of its dates (ticked for the club's usual meeting, unticked for a second entry until you tick it).

> [!TIP]
> To call off a meeting (officers and meeting leaders only; calendar editors can edit events but not cancel or move a meeting night), tap it on the calendar and choose **Cancel this meeting** (with a reason, if you like), or **Reschedule** to hold it on another day or time. The calendar then shows "No meeting (reason)" on that date (a public calendar just says "No meeting"), or the meeting on its new date, and every member who gets club email is emailed once. **Put the meeting back as planned** undoes either (members aren't emailed again). With chow on, a cancelled night becomes a no-chow night noted "No meeting", the member who had it is emailed and is first in line for the next night (**Fill** the schedule again to give it); a rescheduled night moves to the new date with its member, who is emailed (not onto a night someone already has: move that one by hand).

**The weekly meeting** is a repeating Club events entry ticked **Club meeting** (a new install gets one from club.yaml's `meeting_day` and `meeting_time`). To change its day, time, place or online link, open it on the calendar and save with **this and following dates**; earlier meetings stay as they were. Weekly dues fall on the weekday of the club's first meeting entry. With no Club meeting entry that has a date ahead, Home warns leaders to add one.

📥 **Import .ics** (Calendar → Import .ics): events from Google Calendar, Outlook or Apple. In Google Calendar: Settings → Import & export → Export. Importing the same file again updates rather than doubles. Anything it can't bring in is listed, to add by hand.

📲 **Subscribing:** every member gets a private link under **Subscribe in your calendar app**, for their phone or calendar app. **Make a new link** if it's been shared by mistake. An admin can also make some calendars public (Admin → Site → Calendar); chow, birthdays and due dates are never public.

## 🎙️ At the meeting
Whoever starts the meeting in the console is marked present: in person when they're on the meeting place's network, online otherwise. Tap their name in Attendance to change it.
With the video meetings plugin on, members who are in the meeting's video room (the weekly meeting's Online link) for a few minutes while the console is open are marked online by themselves; untick one and they stay unticked. Guests in the video are listed in Attendance with **+ Add as guest**.

If the club has a quorum rule (an admin sets it on Site → Agenda), the console's Attendance step shows whether there is a quorum as you mark people present. Only Active members count, never guests. Without a quorum, New Business's Motions card starts folded, marked ⚠️, and warns you not to bring motions up yet (you still can: open the card); once enough members are present, it shows how many votes a motion needs to pass (a majority of the members present). The minutes and their PDF record the result under Attendance; minutes from before the rule, or from a club without one, show nothing. A correction to the attendance updates that line to match.

Each step of the leader console has a box ready to type in. **New Business** has two cards, **Items** and **Motions** (tap a card's title to fold it away): a motion records who moved it, what, who seconded it and the result, with pictures if wanted (the Picture button above "moved to"). A business item's formatting and pictures go in the minutes with it.

In the console, each business item's **•••** menu, above its text, has **Mark done** and **Drop it** (and in New Business **Delete**, for one added by mistake); **▾** beside it folds the item to its first line, and tapping that line opens it again. In New Business, type an item (**+ Owner**, **+ Due date** and **+ Event** add those, as on an item with none yet) and tap **Add item** (it stays off until there's text): it's added, and the boxes are empty again for the next one. A business item with comments members wrote since the last meeting shows **Comments (N)**, with how many are in the minutes beside it; it opens them in a window. There, **Add to the minutes** puts one in tonight's minutes, under the item (tap again to take it out); nothing goes in unless you pick it. **Record what's said** adds what someone says about the item at the meeting: pick who said it (a member, or type a guest's name) and type it. It becomes their comment on the item, marked as said at the meeting and recorded by you, and goes in the minutes under the item. ✖ deletes one recorded by mistake.

An event added from the calendar list below **Upcoming Events** keeps its link: when the minutes are submitted, the business items tied to it are listed under it as they stand that night, and in Old and New Business such an item says which event it's for ("for Fox Hunt, Sun Dec 13"). Minutes of meetings before this was added don't change.

The leader console's **Upcoming Events** step lists what's on until the next meeting, to read out. A repeating event (a weekly net) shows once, at its next date; untick **Show a repeating event once (its next date)** to see them all. **+ Add** puts one in the minutes. **Use the calendar's** swaps a typed entry for the calendar's own, so it shows once. Events you add in the minutes go on the calendar you pick beside them (Club events unless you change it). A report's box has a toolbar when you type in it: bold, italic, lists, a link (with words and a QR code if you like: printed with a numbered code in the PDF, so a paper copy still works) and pictures (up to four; they go in the minutes and their PDF).

✏️ **Correct these minutes**, on a meeting's page, fixes minutes already in the archive (the console only works on a meeting in progress). The meeting's leader and recorder can while they can still lead meetings, and so can any board member and an admin in admin mode. Open a part (attendance, guests, any section) to change it; **+ Add** adds a guest or an item left out, **Remove** takes one out (click again to keep it; a row you just added goes at once). Say why in a line ("Corrected a misspelled name"), then **Preview the changes**: the version now and the new one side by side, removed lines in red, added ones in green, and in a changed line the words that changed. Saving makes a new version: the old one stays readable, linked from the footer, which shows who corrected it and why. **Send the corrected minutes to members** (ticked) emails them what changed: a changed line's new text and the few words it replaced, and only how many lines were removed, never their words. Untick it for something no one needs telling about, and the footer says "no notice sent". **This removes private details**: tick it when taking out something that shouldn't have been recorded (a health matter, a phone number); the email then shows no old words at all, and every earlier version (an imported meeting's original PDF too) is visible only to those who can correct minutes. After saving, the minutes page lists the business items added at that meeting, since they may hold the same details: check them and edit what's needed. A report's pictures can be removed here (tick **Remove picture**), not added. Old Business and Upcoming Chow are the text read that night: correcting them doesn't change the business items or the chow schedule.

Imported minutes (from before the app) say "not yet reviewed" until someone reads them against the original: **Mark as reviewed** if nothing needs fixing, or correct them, which reviews them too.

## 🍲 Chow
Only if the club has the chow module (an admin turns it on under Admin → Site → Features). **Chow** in the menu.

- Members ask each other to swap; leaders change the list directly.
- On meeting night the console records who provided, missed or was covered.
- **The printable list** (PDF): officers email it to members from the Chow page, which shows whether it has changed since it was last sent.

![The chow schedule](screenshots/chow.png)

## 💰 Treasurer
**Treasurer** in the menu: officers see it; the Treasurer (and admins in admin mode) record money and change settings.

⚙️ **Getting started (Settings tab):**

- **Tracking:** Off, **Preview** (officers see everything, members nothing, no emails: for checking the figures first) or **On** (members see their own figures on Home).
- **Start date:** nothing is owed before it. Older balances go in as adjustments on that date.
- **Amounts:** dues, initiation fee, the bond, a missed chow night. Each change has a date it takes effect, so earlier charges keep the old amount. Dues come **a week, a month or a year** at a time: pick the period with the amount and its date (for a year, also the month and day it falls due, e.g. July 1; not February 29). The period fields are for dues only and ignored for the other amounts. Until the club saves an amount, the list shows the app's built-in one, marked **built-in, not saved**; **Save it as is** keeps it. The membership application's placeholders (`{dues}` and the fees) use only saved amounts, so a club's texts never quote the app's own numbers. A club that changes from weekly to yearly dues on a date is charged weekly before it and yearly after.
- **Arrears:** how many periods behind counts (4 by default; weeks, months or years, whichever the dues are now), and whether the Treasurer and Board get an email when someone gets there.
- **Accounts, funds** and **spending categories** (up to 8, each keeps its chart colour).

![Treasurer → Settings](screenshots/treasurer-settings.png)

🧾 **Who owes what** is worked out, never typed: dues for each due date (weekly dues fall due on every meeting night, holidays too: 52 × $3.50 is $182 a year; monthly dues on the 1st of each month; yearly dues on the day you picked), counted from the first due date on or after tracking started or the member joined (someone who joins mid-month starts with the next 1st), initiation, missed chow nights and adjustments, less payments. Members may pay weekly, monthly or yearly; paying ahead shows as "paid through" the day before the first due date the payment doesn't cover. Members in arrears show in red.

> [!NOTE]
> **An example:** dues are $3.50 a meeting night and tracking started 26 weeks ago, so a long-time member owes $91.00 so far. Pat has paid $66.50: Pat owes **$24.50**, about 7 weeks, in red (4 weeks or more). Max joined 8 weeks ago: the $25.00 initiation fee plus 8 nights ($28.00), less what he's paid.

![Who owes what](screenshots/treasurer.png)

**The bond** (only if the club has one): who still owes it and by when. A bond bought before the app: **Record a bond bought before…** at the top of Who owes what. It's kept on file, not counted as money now.

> [!IMPORTANT]
> **Arrears and suspension:** the app never suspends anyone. When the club does, a roster keeper sets the member's status to **Suspended** and adds a Membership Log row. Dues keep counting.

**Recording money:** each expense gets a category guessed from its words ("pizza" → Food), which you can change. Payments, other income (drink sales, donations), adjustments (a charge, or a negative one as a credit) and expenses, each with a date and an account. **Delete** fixes a mistake; the log keeps it (for 7 years unless an admin sets another time under Admin → Site → Privacy).

📄 **Bills:**

- **Regular bills** (Bills tab): what the club pays every month or year. The tab shows which haven't been paid yet.
- **Bills read at meetings:** each amount under Bills and Communications in the minutes gets its own card ("Gas Bill $81"). Mark each **Paid** (an expense), **Not a bill**, or match it to a regular bill so it isn't counted twice. Nothing counts until it's marked. **Look in older minutes** finds bills from before the start date.
- At the meeting, the console's Bills step lists what was paid since the last one; **Add to tonight's bills** puts it in the minutes.

![Treasurer → Bills: the regular bills, each paid this month or year](screenshots/treasurer-bills.png)

🥤 **Funds** run by a committee (the drinks fund, say): their keepers see only their fund's account and record its money.

📊 **Spending** (in the menu): the last 12 months by category, and the cost per member each month next to what dues bring in. Every member sees it once tracking is On. It never shows anyone's dues.

![Spending: a year of the club's bills by category](screenshots/spending.png)

> [!NOTE]
> Not a bookkeeping system: no account balances or transfers yet.

## 🛡️ Choosing an admin
Admins can see and change everything in the app while admin mode is on: every member's contact details, the roles,
the backups, the updates and the Security page. A **server admin** also signs in to the server itself, so can read
every file there. Choose them the way the club would choose who holds its bank card.

**How many.** At least two, so the club isn't locked out if one is unavailable (the Admin page warns while there's
only one). They needn't be officers. If the club ever can't reach its admins, the officers can make a new one:
**Recover admin access** (above, under The roster).

**Who.** A member the club trusts with every member's personal details, who will be around for a while, and who is:

- **Careful with accounts:** a password manager, a different password for everything, a passkey or two-step sign-in on
  their own email (their email is a way into admin mode), a screen lock on their phone, and never sharing a sign-in.
- **Security-minded:** suspicious of unexpected links and requests (an "officer" emailing to ask for someone's
  details, say), and quick to tell the club when something looks wrong.
- **Comfortable with the app** (an app admin), or **also with a command line** (a server admin): signing in to the
  server over SSH, pasting the commands the [server admin guide](server-admin.md) gives, and reading a log. Updates and
  backups run from the Admin page, so day to day a server admin rarely needs the command line; it's for when
  something goes wrong.

**Before they start** (a checklist for the officers and the new admin):

1. They read the [server admin guide](server-admin.md) (a server admin) or its Admin mode and Security parts (an app admin).
2. On a test copy, if the club has one (a staging server): turn on admin mode, change a role and put it back, view
   the app as a member, and (a server admin) restore a backup into an empty folder and run an update.
3. They know the club's rules for its IT: who else holds each password (two people for each), where the backup
   passphrase is kept, and who they answer to.
4. They sign the club's admin agreement (below), kept with the club's records.
5. An existing admin adds them on Admin → Security → Admins; they confirm they can turn on admin mode.

**When an admin steps down:** add the successor first (the last active admin can't be removed), hand over or
change the passwords they held, and remove them on Admin → Security → Admins.

### An admin agreement (a template)
Adapt it to the club's bylaws and records; it isn't legal advice.

> **[Club name] — Club Minutes administrator agreement**
>
> I, **[name, callsign]**, agree to serve as an administrator of the club's Club Minutes app
> (☐ app admin ☐ server admin) from **[date]**, and that:
>
> 1. I'll use admin access only for club business, and only what the job needs.
> 2. Members' personal details (contact details, birthdays, dues, attendance) are confidential: I won't copy, share or
>    keep them outside the app, except the club's own backups.
> 3. I'll keep my accounts secure: a unique password in a password manager, a passkey or two-step sign-in on the email
>    I use for the club, and I won't share my sign-in.
> 4. I'll tell **[the President / the Board]** within **[24 hours]** of anything that may have exposed club data or
>    my access (a lost phone, a suspicious sign-in, a mistake).
> 5. When I step down, or if the Board asks, I'll hand over what I hold (passwords, keys, the backup passphrase) and
>    help add a successor. I understand the officers can recover admin access without me if they need to.
>
> Signed: ____________________ Date: __________
>
> For the club (President): ____________________ Date: __________
>
> Witness (Secretary): ____________________ Date: __________
