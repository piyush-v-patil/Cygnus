# Cygnus (AutoApply)

Cygnus applies to software jobs for you, and you approve every application before it goes out.

1. It reads postings from your [job-monitor](https://github.com/Piyush-v-patil/job-monitor) tracker, or from a CSV of links.
2. It drops postings with cheap rules first (tier, role, US location, H-1B record, blocker phrases). Claude then scores the rest for fit.
3. For each good fit, it opens the Greenhouse / Ashby / Lever / Workday form in a Chromium window that has **Simplify Copilot** loaded. Simplify autofills the form, the tool swaps in the right resume, and Claude fills what Simplify left blank.
4. Every filled application goes into a local **review queue**. Nothing is submitted until you click *Approve & submit*.
5. Every posting is recorded in a ledger, so nothing is applied to twice. A copy of each submitted application is saved, and the posting is marked `applied` or `skip` back in job-monitor.

Everything runs on your PC. The repository contains no personal data. Your resumes, answers, keys and history live in a private profile folder, `%USERPROFILE%\.autoapply\` by default.

> **Rules the tool follows.** It never makes up a fact. Claude may write prose answers from your resume, but a factual answer (yes/no, numbers, dates, eligibility) must come from Simplify, your saved answers, your work preferences, or a quote from your resume. If none of those has it, the application waits in *Needs input*. Values Simplify fills are never overwritten, except the resume file and a work-authorization or sponsorship answer that contradicts your visa answers: that one is replaced with yours, marked on the review card, and you get one warning per run to fix your Simplify profile. CAPTCHAs and login walls are never bypassed: those applications go to *Stuck*.

---

## The Windows app

Download **CygnusSetup.exe** from the [latest release](https://github.com/piyush-v-patil/Cygnus/releases/latest) and run it. It needs no administrator rights, no Python and no terminal.

- **First start.** Setup screens ask what `autoapply setup` asks: resume, Claude key, what to apply to, work authorization, Simplify, and (optional) email, Workday and Discord. The browser that fills forms (about 170 MB) downloads meanwhile. If you already use Cygnus from a git folder, the app finds your profile in `~/.autoapply` and skips what is done. Change any of it later under **Settings → Accounts and setup**.
- **Near the clock.** Cygnus keeps running when you close its window. Its icon near the clock opens it again or quits it.
- **Updates.** When a new version is out, **Update to …** appears at the top of every page. One click downloads it (usually about 1 MB; more when a library changed), waits for a batch that is filling, and starts Cygnus again. Your applications and settings stay. If a new version does not start, the one before it comes back by itself.
- **Windows warns about the installer** ("Windows protected your PC") because it is not signed with a paid certificate: **More info → Run anyway**. Apart from the uninstaller, the installed app has no unsigned program: its icon starts Python's, which is signed by its makers. (Up to 0.4.0 it had a `Cygnus.exe`, which McAfee blocked.) If your antivirus still blocks something, keep it on and report the name of the threat it shows.
- Terminal commands still work: `%LOCALAPPDATA%\Programs\Cygnus\autoapply.cmd status`. Uninstalling removes the app and its schedule, never your profile folder.

**Publishing a version:** raise `__version__` in `autoapply/__init__.py` and merge to `main`. GitHub builds the app on Windows, installs, updates and uninstalls it as a test, and publishes the release. After changing dependencies in `pyproject.toml`, regenerate `packaging/requirements.txt`: put the dependencies plus `pystray` and `pillow` in a file and run `uv pip compile --python-platform x86_64-pc-windows-msvc --python-version 3.13 --no-annotate --no-header <file> -o packaging/requirements.txt`.

## Setup (Windows)

You need Python 3.11+, Chrome, Brave or Edge with **Simplify Copilot** installed, an Anthropic API key, and (for write-back) a GitHub fine-grained token for your job-monitor fork with *Contents: read and write*.

```powershell
git clone https://github.com/piyush-v-patil/cygnus.git
cd cygnus
py -m venv .venv
.venv\Scripts\activate
pip install -e .
playwright install chromium          # Playwright's own Chromium; branded Chrome cannot side-load extensions
autoapply setup
```

`autoapply setup` walks you through:

- **Resumes.** Pick your PDFs and the role family each one is for (`backend`, `ml-ai`, …). One is the default.
- **Preferences.** Claude drafts your tiers, roles and location from your resume, and you accept or edit each value.
- **Work authorization.** Your visa answers are **never saved until you confirm them**. They decide which postings are skipped, and they are checked against what Simplify fills on every form.
- **Sources.** Your job-monitor fork (with the GitHub token) and/or a CSV.
- **Discord.** A webhook, checked with a test message.
- **Simplify.** The wizard copies the extension from your Chrome, Brave or Edge profile (or downloads it from the Chrome Web Store). It asks once how to answer Simplify's "Before you autofill" data-consent card (Simplify asks again on every browser start, so the tool answers it for you each time from `browser.simplify_consent`). It then opens the tool's browser so you can log in to Simplify **once** and finish your Simplify profile: work authorization, sponsorship, demographics, salary, education and experience. Most form answers come from Simplify.
- **Fit cutoff.** Default 65, with an optional calibration run.
- **Schedule.** Optional; see below.

Keys, tokens and webhook URLs are typed hidden, so they can't end up in a screenshot. If a GitHub token is already saved, setup offers to replace it, for example after a leak. Running setup again keeps a dated copy of the old `profile.yaml` (`profile.yaml.<date>.bak`). It also keeps the settings it did not ask about, such as `review.port`, `workday.*` or `llm.pricing`.

**One part at a time.** You don't need the whole wizard to change one thing:

```
autoapply setup new              # after an update: asks only the parts your profile.yaml doesn't have yet
autoapply setup limits           # asks only that part; nothing else in profile.yaml changes
autoapply setup work mail        # several parts in one go
```

The parts are `work`, `limits`, `mail`, `discord`, `schedule`, `fit`, `workday`, `preferences` (tiers, roles, location, work authorization), `sources`, `resumes` and `simplify`. Your current values are the defaults, so pressing Enter keeps them. A dated backup is kept here too. Any comments you wrote in `profile.yaml` are not carried over, but the backup still has them. `autoapply settings` shows every value in use.

Before the first run:

- **Sync your manual Applied marks.** Marks you made on the job-monitor dashboard stay in your browser until you add a GitHub token in the dashboard's ⚙ settings and they sync to `jobs.json`. Until then, the tool cannot see them and may re-attempt jobs you already applied to by hand.
- Run `autoapply health`.
- Try a dry run: `autoapply run --test --limit 3`. It fills real forms but never clicks Submit.

## Daily use

In the app, **Companies** and **Settings** cover most of these. The commands for the common situations (pausing a company, a stuck application, changing one setting…) are in [CHEATSHEET.md](CHEATSHEET.md) in this folder; `autoapply cheatsheet` prints it.

```
autoapply run [--limit N] [--no-fill] [--test]   # health → sync → filter → score → fill → queue → notify
autoapply run --review [--limit N] [--test]      # same, then review right away with the filled forms still open
autoapply review                                 # open the review queue + the tool's browser
autoapply status                                 # counts per state, spend, last run's numbers
autoapply settings                               # every setting with the value in use; "# default" = not in your profile.yaml
autoapply cheatsheet                             # the commands for common situations
autoapply setup new | <part> [<part>...]         # ask only new parts, or only these (work, limits, mail, ...)
autoapply calibrate [--rescore]                  # label ~40 jobs blind; suggests a cutoff
autoapply answers list|edit|import-simplify      # your answer bank (import: Simplify's saved answers)
autoapply requeue [--lane stuck|needs_input|ready|all]  # fill queued applications again next run
autoapply requeue --lane tested                  # after testing: let test-approved jobs be applied for real
autoapply browser [--url URL]                    # open the tool's browser (Simplify login, profile)
autoapply workday [login | open <company>]       # Workday: the login it uses, companies that need an account
autoapply mail [login | test | recent]           # read-only mailbox for security codes and Workday emails
autoapply companies [pause|resume "<name>"] [--days 30]  # pause a company (30-day limit), see company names
autoapply run --company "capital one" --skip-company acme  # this run: only / not these companies
autoapply schedule install|remove|show           # Windows Task Scheduler
autoapply shortcut [--name N] [--command "..."]  # desktop icon: PowerShell, venv on, run command typed in
autoapply shortcut --app                         # desktop icon that opens the Cygnus app (queue, Fill next, Settings)
autoapply health                                 # the pre-run checks on their own
```

**Desktop shortcut.** Run `autoapply shortcut` once from your Cygnus folder with the virtual environment active (setup also offers it). It puts a **Cygnus** icon on your desktop. Clicking it opens PowerShell in that folder with the virtual environment active and `autoapply run --review --limit ` already typed at the prompt: type a number and press Enter. Nothing runs until you do. The icon opens `start-autoapply.ps1` in your profile folder, which you can edit. `--command "autoapply review"` types something else, and `--name` gives a second icon its own name.

**The Cygnus app.** `autoapply shortcut --app` puts a second icon, **Cygnus app**, on your desktop. Clicking it starts `autoapply review` straight away and opens the app in **its own window**: no tabs or address bar, its own taskbar button with the Cygnus icon (right-click it, *Pin to taskbar*), so you never hunt for it among browser tabs. The window uses your default browser when it is Chrome, Edge, Brave, Vivaldi or Opera, and Edge otherwise (Firefox has no app windows). If neither can start, the app opens in a normal tab. From there you can work in batches and change settings without typing commands (see [Batches: Fill next](#batches-fill-next) and [Settings page](#settings-page)). Its PowerShell window stays open while the app runs; Ctrl+C there, or closing it, ends the session. Updating Cygnus (`git pull`) updates the app too: nothing to reinstall.

Global options: `--profile-dir PATH` (or `AUTOAPPLY_HOME`) and `--verbose`. Each run writes a log file to `logs\`.

### The review queue

`autoapply review` opens `http://127.0.0.1:8765` (localhost only) in the app window, and the tool's browser.

**Queue** shows every application waiting for you in one list, colored by what it needs, Ready first so the quick approvals come first:

| Color | What you do |
|---|---|
| **Green: Ready to send** | Check the fields. Each one is labelled with its source: Simplify, Saved answer, Claude (with the resume evidence or facts it used), or You. **Open form to check** shows the real application in the tool's browser, where you can change anything. Then **Approve & submit** (it sends the form as it stands) or **Reject**. If you click Submit yourself in the form's tab, it is [recorded by itself](#after-submit); **I submitted it** is for one you sent anywhere else. **Approve all Ready** still submits them one at a time. |
| **Yellow: Needs your answer** | Questions about you that Simplify, your saved answers and Claude may not answer (work authorization, salary, start date, consent...). A question worded like one you answered before comes [pre-filled with that answer](#answers-you-give-once), marked where it came from. Answer them on the card and click **Save & open the form to check**, or click **Open form**, answer in the form itself and click **I answered in the form**, or answer them all at once on the [Questions page](#questions-page). Either way the answers are saved to `answers.yaml`, complete any other queued application that asks the same question, and the application turns green. Answering never submits. **I submitted it** records one you sent yourself. **Fill again** queues it to be filled from scratch on the next run with your saved answers, for example when its tab is gone. |
| **Blue: Do it by hand** (Stuck) | A CAPTCHA, login wall, Simplify failure, failed upload, or a form that changed. **Open form** brings the tab up, or reopens it and refills it from the plan. Finish it by hand: once the site confirms, it is recorded by itself. Otherwise click **I submitted it** (a screenshot is recorded) or **Give up** (gone from Cygnus only; the job tracker still lists it). If the job was taken down, click **Job removed** (also on yellow cards): it is skipped for good and marked skipped (`posting_removed`) in job-monitor. A job that is already gone when its form is opened (a 404, a “no longer available” page, Greenhouse's redirect to the job list, Workday's “does not exist” page) is skipped this way automatically and never shows up here. **Fill again** queues it to be filled from scratch on the next run. Temporary trouble (Simplify not ready, a page that did not load, a timeout) is filled again automatically by the next run, at most twice per application. |

- The chips above the list (**Ready to send 12**, **Needs your answer 9**, **Do it by hand 10**) show one color only; **All** shows everything. With only yellow or blue showing, **↻ Fill all N again now** fills all of them again (see [Fill again](#batches-fill-next)). The **Queue** tab shows the three counts in their colors.
- A visa or sponsorship answer that needs your eye puts an amber outline round the card, whatever its color.
- Each card's buttons are always visible: the main action first, then the others, with **Reject** or **Give up** on the far right in red. Click a card's header to open or close its details (the fields, your questions, the screenshot). Cards start folded, except a yellow card with questions for you; **Expand all** opens every card. What you open or close holds until you close the app.
- After an action the page comes back where you were, on the next card.
- **History** lists every submitted application, with its saved copy.

**Keys.** On the Queue: <kbd>J</kbd> / <kbd>K</kbd> next / previous card (the current one has a blue ring), <kbd>A</kbd> approve & submit, <kbd>O</kbd> open the form, <kbd>R</kbd> reject, <kbd>X</kbd> job removed (asks first), <kbd>F</kbd> Focus mode, <kbd>?</kbd> the list of keys. Keys do nothing while you type in a box (<kbd>Esc</kbd> leaves the box).

**Focus mode** (**Focus mode ⏵** above the cards, or <kbd>F</kbd>) shows one card at a time, large, in the same order as the Queue, with *Card 7 of 23* and *Sent today 14 / 30* on top. Approve, reject, answer or skip it and the next one appears: no scrolling, no list. **Skip for now** (<kbd>S</kbd>) leaves a card for later without changing it; when only skipped cards are left you can go through them again. When the queue is empty it says the next batch is filling and chimes when it is ready. <kbd>Esc</kbd> goes back to all cards.

**The window tells you when it needs you.** Its title and icon show how many applications are waiting (Ready + Needs input), e.g. *(5) Cygnus*; installed as an app (the browser's *Install Cygnus* option), the taskbar button shows the number too. Set *Tell me* in Settings → Review & daily goal and you get a desktop notification and a chime once that many are Ready.

**While you were away.** When a run filled applications before you opened the app (an [overnight fill](#overnight-fill), say), the Queue says so on top: how many are ready, need answers or are stuck.

**Jobs you already applied to.** When Simplify's card on a form says *You've already applied to this job* (its tracker knows you applied, on this PC or elsewhere), Cygnus stops before filling anything. The posting is recorded as submitted by you, on the date the card shows. It goes to History with a screenshot of the card, is marked Applied in job-monitor, and is never filled again. The same happens when Workday shows an application as already submitted, and when a refill (Open form, or Approve on a form whose tab was gone) runs into the card. The run summary counts these as *already applied*. Only Simplify's own card counts: a job description that says "if you have already applied..." does not.

**Review the live forms (`autoapply run --review`).** The run keeps each filled form open in the tool's browser (up to `browser.keep_tabs_max`, default 15) and then opens the review queue in the same session; cards with an open form show **open tab**. Approving submits that tab as it stands, so there is no refill and you can switch to the tab and change anything by hand first. What you send is what is on the page, and the saved copy records it. Answers you give in *Needs input* are typed straight into the open tab (and into any other open tab asking the same question). The form is never reloaded because something in it is empty: on Approve, a field that lost its value gets the planned value typed back in place (fields you changed by hand are left alone) and the resume is attached again. A required field nobody has an answer for leaves the form open, and the card says which field to fill there. An answer the form does not take is named in the message, for you to put in by hand; the form stays as it is. Only a tab that is gone, or older than `browser.tab_max_age_min` (default 4 h), is refilled as below. Hand edits made in a tab are not added to the answer bank. Scheduled runs keep the plain `autoapply run`, which closes each form after filling. Clicking **Open form** (or **Save & open the form to check**) brings the tool's browser window to the front of your screen, above the review page, with that form's tab showing, even if the window was minimised. **Approve & submit** does the same before it clicks Submit, and leaves the tab open afterwards, so you see the site's confirmation; close it when you like (**Approve all Ready** raises the window once, then only switches tabs).

**Save & open is quick.** Your answer goes into this form first and the form comes to the front; other open forms that ask the same question get the answer in the background (the message says how many). A form whose tab is gone is reopened by typing in its saved fill plan, including what Simplify filled the first time, without waiting for Simplify: seconds instead of a full autofill. If the page does not match the plan, it is refilled the usual way with Simplify.

Otherwise approval **replays** the form, because filled tabs don't survive hours of waiting. Replay reopens the page, runs Simplify again, and re-applies your saved answers and Claude's answers without new Claude calls. It then checks that every planned value is present before clicking Submit. If anything differs, the application goes to Stuck with the reason.

Each submission is saved under `submissions\<date>_<company>_<title>_<id>\`. The folder holds `form.png`, `after_submit.png`, `fields.json`, the resume and any cover letter, `job.txt` and `meta.json`.

### Batches: Fill next

The top of every page in the app has a number box and **Fill next**. Type how many (1-200) and click it: Cygnus looks at and fills the next postings in the same browser, exactly like `autoapply run --limit N`, and the page tells you when they are done. Review them, then click **Fill next** again for the next batch.

**How many get filled.** The number is how many applications to fill, where the postings allow it. Cygnus fetches and scores that many new postings first. When fewer pass (below your fit cutoff, removed from the board, a blocker such as no visa sponsorship, the per-company limit), it fetches and scores more, until that many can be filled. It stops at three times the number scored in one batch, to bound Claude costs; **Settings → Run & company limits → Look further when few pass** sets that (*No* = look at only the number asked, *Up to 2×*, *3×* or *5×*). `autoapply run --limit N` and the overnight fill work the same way. When a batch still fills fewer, its message says where the rest went: *Batch done: filled 3 of 10 (2 ready, 1 need your answers, 0 stuck). The rest: 6 below your fit cutoff, 2 no visa sponsorship, 1 removed job(s).* Postings below the cutoff are held, not dropped: they are filled later if you lower the cutoff or a better-matching resume raises their score.

- The health check runs once per session, not before each batch. `autoapply run --review` has already run it; in a session started with `autoapply review` (or the Cygnus app icon), it runs before the first batch, without opening a second browser.
- One batch at a time. While one is filling, the buttons that act on applications (Approve, Open form, Reject, …) wait, and the page says so. Saving answers in Needs input still works; they are typed into the open forms as soon as the batch is done.
- The number you typed is remembered for the session; `autoapply run --review --limit N` starts with N.
- **Automatic next batch.** With **Keep going** on (next to Fill next), the next batch starts by itself as soon as Ready and Needs input are empty, with the same number. That works once you have clicked Fill next, and also in a session opened with the Cygnus app icon as soon as you work through the queue (approve, reject, I submitted it, Job removed, Give up). Just opening the app never starts filling. Stuck applications do not hold it up, nor Ready cards of a paused company (Approve all leaves those); a form waiting for the security code from your email does, so the code goes in before the browser gets busy. The batch row always says what the next batch waits for (*Next batch: once the 3 card(s) in Ready / Needs input are done*, or *Automatic batches are off: you clicked Stop*). Switch Keep going off to stop after the batch that is filling. A batch whose new jobs all missed your fit cutoff does not stop it (the next jobs may pass); three such batches in a row do. One form where Simplify's panel does not appear goes to Stuck without stopping the batch; three in a row do stop it. Automatic batches also stop when nothing is left to fill, you click **Stop**, or the budget or the health check stops a batch; **Fill next**, or switching Keep going off and on, starts them again.
- **Stop** replaces Fill next while a batch fills: the forms already open finish, no new one starts and no next batch follows. The others wait for the next Fill next. The row shows how far the batch is (*7 of 10 filled*).
- **Fill again** (a yellow or blue card) fills that application again from the start right away, with your saved answers, without waiting for a batch: the card comes back when it is done. Clicked while a batch fills, it goes right after that batch, before any next one.
- The top of the app is two fixed rows: the pages, then the batch row (Fill next or Stop, Keep going, what the batch is doing, *Sent today* and this month's spend). Long messages are cut short there; hover for the full text.
- **When a batch is done** the page plays a short chime, shows a desktop notification (your browser asks once whether Cygnus may notify you, on your first Fill next) and marks the tab title, so you can work in another window meanwhile.
- **Sent today** next to it counts the applications sent since midnight (in test mode: approved without sending); with a [daily goal](#daily-goal-and-streak) it shows the goal and a progress bar.
- **Start the next batch early.** Settings → Review & daily goal → *Start the next batch*: *When 5 or fewer are left* starts the automatic batch while you still have cards to review, so the queue never runs dry. Approve waits while a batch fills (reviewing, answering and the Questions page keep working), so pick a number that leaves you a few to read meanwhile.

### Daily goal and streak

Set **Daily goal** in Settings → Review & daily goal (5 to 100 a day). The top of the app then shows *Sent today 14 / 30* with a progress bar, and **🔥 N-day streak**: the days in a row that reached the goal (today counts once it is reached). The first time you reach the goal each day the app shows a short cheer and chimes. In test mode it counts applications approved without sending.

### Questions page

**Questions** lists every open question across the yellow cards once, with how many forms ask it and which companies. Answer it once and it goes into every form that asks it, and into your saved answers for future forms; forms with all their questions answered turn green. Leave a question empty to answer it later. A question pre-filled from your work preferences or a similar saved answer says where it came from. Uploads and repeated sections (each job of a work history, say) stay on their card. Answers are typed into the open forms in the background.

### Answers page

**Answers** in the app lists every saved answer, newest first, with a filter box. Change an answer (Yes / No buttons for yes/no questions, a text box for the rest) and click **Save**, or **Delete** it so the question goes to Needs input again. The previous `answers.yaml` is kept as `answers.yaml.bak` on each change. Entries a hand edit made unreadable are reported, and left in the file for you to fix. It does the same as `autoapply answers edit`, without Notepad.

**Import from Simplify** (or `autoapply answers import-simplify`) reads Simplify in the tool's browser:

- **Saved answers** (the answers Simplify remembers from past forms) that Cygnus does not have yet are added, marked "from Simplify", so those questions are filled without asking you.
- Answers you already have are kept as yours.
- Work authorization, visa and self-identification questions are left out: your profile answers those.
- **Visa check:** Simplify's own work authorization and sponsorship answers are compared with yours. If they disagree, you are told to fix them at simplify.jobs > Profile (Cygnus corrects them on each form anyway, but Simplify then stops filling them wrong).
- Simplify must be signed in. The previous `answers.yaml` is kept as `answers.yaml.bak`.

### Status page

**Status** shows what is waiting, applications sent this month, Claude spend against your budget, the last run's numbers (found, filtered, scored, filled, time and cost), postings by state and pending write-backs. **Check again** runs the health check (profile, resumes, Claude key and budget, GitHub, Discord, mail, job sources) and lists each as PASS, NOTE or FAIL; it does not start a second browser. A passed check counts for Fill next, so the next batch does not check again.

### Companies page

**Companies** in the app lists the paused companies (yours and the automatic ones from *Run & company limits*) with a **Resume** button, and the companies with postings waiting, most first, with how many are waiting and how many you have sent. **Pause 30 days** on a row pauses that company; **Pause a company** above it takes any name (pick from the list as you type) and 7 to 90 days. The filter box narrows the list. It does the same as `autoapply companies pause|resume`, and works while a batch is filling (the batch that is running keeps the companies it started with).

### Settings page

**Settings** in the app shows every setting with the value in use, grouped by what it is for, with a line on what each does. A grey *default* tag marks a built-in value that is not in your `profile.yaml` yet.

- You pick rather than type: checkboxes for tiers, roles and job sites, Yes / No / Ask me for work preferences, dropdowns for numbers and models, time pickers for the schedule. Metro areas show only when *Location* is *Only some metro areas*. Timeouts, the review port and model prices are folded under **Advanced** in their section.
- Change values and click **Save changes**. Only what you changed is written to `profile.yaml`; the previous file is kept as a dated backup (`profile.yaml.<date>.bak`), as with `autoapply setup`.
- A value that would not load (a letter where a number goes, a cutoff over 100, a schedule time not in HH:MM) is not saved; the page says which one and why.
- Saved settings are used from the next batch. Discord, the mailbox and the review port take effect the next time you start Cygnus. After changing the schedule, run `autoapply schedule install` once.
- Work authorization, job sources and resumes are shown but changed with `autoapply setup preferences`, `setup sources` and `setup resumes`: setup confirms your visa answers before saving them, checks the GitHub token and reads resume files.
- Settings cannot be saved while a batch is filling.

### Write-back to job-monitor

When `writeback: true`, a submitted application sets `status: applied`, `applied_on` and `applied_via: autoapply` on that job in your fork's `jobs.json`. Skips after scoring, regex/Claude blockers and *Reject* set `status: skip` with `skip_reason` (`low_fit`, `us_person_required`, `no_sponsorship`, `yoe`, `blocker_other`, `user_rejected`) and `skipped_by: autoapply`.

Only these short codes and dates are written, because the repository is public. There is one commit per run or review session, plus a flush every 25 changes. Failed writes are retried next time.

Postings scored below `fit.cutoff` are **held**, not skipped (`fit.low_fit: hold`, the default): job-monitor still shows them as new, and every run re-checks them against the current cutoff from their stored score, for free, so lowering the cutoff (or adding a resume that fits them better) brings them back. `fit.low_fit: skip` drops them for good and writes `skip / low_fit`. Switching back to `hold` releases earlier low-fit skips and undoes the `skip` marks Cygnus wrote for them (never a status you set yourself).

Narrowing `filters:` (for example `roles: [software]`) takes effect on the next run for postings already scored too: they are left where they are, not scored or filled, and come back if you widen the filters again.

Three things are not written back:

- `no_h1b_record` (rule-stage skips are re-checked on every run, and job-monitor's README notes a `null` there can be a data gap).
- Rule-filtered postings.
- Needs input / Stuck / error.

### Notifications (Discord)

- An immediate ping for each Needs-input application, listing the missing questions. After `ping_group_threshold` pings in one run, the rest arrive grouped by company, 10 to a message.
- A summary after every run.
- The submitted count after each review session.
- One alert when a health check fails.

### Other application sites, and "Try this link"

Besides Greenhouse, Ashby, Lever and Workday, Cygnus has one general form filler for the rest. It is new. Reading a job and its form was checked on live Workable and Oracle pages (Oracle up to its email step); the other sites were only tried on stand-in pages, and nothing has been sent through any of them yet. Expect some real sites to need a hand.

| | Sites |
|---|---|
| Company-wide systems | Oracle, iCIMS, SuccessFactors, Taleo, Avature, UKG, ADP, Dayforce, Eightfold (Netflix and others) |
| Mostly one page | SmartRecruiters, Workable, JazzHR, Rippling, Jobvite, Pinpoint, BambooHR, Paylocity, Breezy, Teamtailor, Recruitee, Comeet, Gem |
| A company's own page | Greenhouse forms embedded in a careers site (`?gh_jid=`); these go with the Greenhouse setting |

- **Switching them on.** They start switched off. When jobs that match your filters are waiting on them, the queue page says how many and offers **Turn them on**. **Settings** has them one by one (`filters.ats_allowed`).
- **Try this link.** Paste any job or application link on the queue page and pick a resume. It skips your filters and the fit score, because you chose it, but it still waits for **Approve**. This works on sites that are not in the list too: Cygnus fills what it can and tells you what is left. LinkedIn, Indeed, Glassdoor and ZipRecruiter links are refused.
- **What fills the form.** Simplify where it knows the site. After that your saved answers, and your name, email, phone and address as they stand in forms filled earlier (*Your earlier forms* on the card). Then your visa answers, your work preferences and Claude. A detail no earlier form had is asked for, not guessed.
- **Sign-ins and CAPTCHAs are yours.** Cygnus takes a "continue as guest" button if there is one. Otherwise the card goes to *Stuck* with its tab open: sign in there, and it goes on from the page you left a few seconds after you stop typing (or click **Keep filling**).
- **Your signature is yours.** A name typed under "E-Signature" signs the application, so Cygnus asks you for it each time.
- **Emailed codes.** Oracle confirms your email address with a code before its form opens. With [mail access](#mail-codes-and-workday-emails) Cygnus reads and types it, for one Oracle form at a time, and only when the email fits that form (five wrong codes lock you out of Oracle for 30 minutes). Without, type it on the card or on the site itself.
- **Oracle's address, jobs and education.** The ZIP is picked first, from the line that fits your city and state, and the site fills the rest from it; if your ZIP lies in two counties, you are asked which. The jobs and schools that Oracle reads from your resume come out incomplete ("Fields to fix"): Cygnus opens each one, fills it from your resume (degree, dates, current job, country, responsibilities) and saves it, and adds the ones that are missing. A school is matched to the way Oracle's list writes it ("X University - Y" for "X University at Y"), and a school that is not in the list becomes "Other", as Oracle asks. Only what your resume says goes in. The rest is asked on the card for that one job or school.
- **Nothing is sent early.** Any button that says submit, send, finish or apply inside a form is only clicked after you approve. Some sites (iCIMS, Taleo) call the button on every page *Submit*: after your approval Cygnus fills the page that follows and asks you to approve again.

### Workday

Workday sites (Capital One, NVIDIA, Salesforce and many more) need an account on each company's site. Use the same email and password everywhere. Cygnus signs in with them, and creates an account where you have none: if your login is refused at a company, it creates the account there with your email and password, waits `workday.after_create_wait_s` (5 s), and signs in. Creating an account ticks that company's account agreement box for you. If Workday wants the email address verified first, or the form shows a CAPTCHA, the card says so. Set `workday.create_accounts: false` to create accounts yourself instead.

**A new account that refuses its own password.** Many tenants refuse a new account's password until its email address is confirmed, often with a plain "wrong email or password". An account Workday says *already exists* (made by hand or by Simplify's button) also has a password Cygnus doesn't know. With [mail access](#mail-codes-and-workday-emails), Cygnus does what you would do by hand:

1. It opens Workday's verification email, if one came, and signs in.
2. Otherwise it clicks *Forgot your password?* and opens the reset email.
3. It sets your Workday password, the same one, and signs in.

Without mail access, it sends the reset email for you and the card says so: set your password from that email, then click **Fill again**. Either way, an account Cygnus knows exists is never created again, which used to be the requeue loop.

Each company is tried **once** until you requeue. After a failed sign-in or account creation, the company's other postings wait without opening, because repeated failed sign-ins are how Workday accounts get locked. Saving a new login with `autoapply workday login` lets those companies be tried again. Workday passwords need 8 or more characters with an uppercase letter, a lowercase letter, a number and a special character; `workday login` checks this.

1. `autoapply workday login` saves the email and password to `secrets.env`; they are hidden in logs. `autoapply setup` asks for them too.
2. Add `workday` to `filters.ats_allowed` in `profile.yaml`.
3. Run as usual. A company where the sign-in fails goes to *Stuck* (`workday_sign_in_failed`), and its other postings wait.
4. `autoapply workday` lists the companies with Workday postings waiting, and whether signing in worked.
5. `autoapply workday open <company>` opens that company's Create Account form with your email and password already typed in, without Simplify. Simplify's own *Create Account & Autofill* button would pick a password of its own. You tick the agreement box, click Create Account, and verify your email address if Workday asks.
6. Then run `autoapply requeue --lane stuck` to retry.

If an account was made with Simplify's button anyway, Cygnus also tries the password Simplify saved for it, and remembers which one worked for that company. If neither works, the Stuck card lists the usual causes: no account yet, Simplify's password (use *Forgot your password* and set yours), or an unverified email address.

A Workday application is several pages: My Information, My Experience, Application Questions, Voluntary Disclosures and Review. On each page, Simplify fills what it knows. Cygnus then fills the rest the usual way (your saved answers, your resume, Claude) and clicks *Save and Continue*. It stops on **Review**, and Submit is clicked only after you approve.

- A page with questions only you can answer stops there, as *Needs input*. When you answer, the tab carries on from that page, to Review or to the next questions.
- Repeated entries (Work Experience 1, 2, …; Education; Websites) are asked as "Work Experience 2 › From". Those answers fill this form only; they are never saved to `answers.yaml` or used on other forms.
- Pick-lists with sub-menus, such as *How did you hear about us*, offer their choices as "Job Board > LinkedIn Job Posting". Cygnus opens the sub-menu to pick it.
- Your role's resume goes into Workday's resume upload area. If a company's pages have none, the record says no resume was attached instead of naming one.
- Steps that share a name (two "Application Questions" pages) are told apart by their step number.
- A job page whose Apply button offers no *Apply Manually*, a page the tool doesn't know (named in the card), or an error Workday shows outside a question goes to *Stuck* with what the page said. The walk doesn't wait out the time limit.
- The tab may be gone by approval time. Workday keeps the unfinished application in your account, so Cygnus reopens it and walks to Review again with your answers.
- After Submit, Cygnus waits for Workday's "Application Submitted" confirmation. Without it, the application goes to *Stuck* (`submit_unconfirmed`) instead of being recorded as applied. Check the tab, then click **I submitted it** or **Not sent - Submit it again**.
- A Workday tab older than `browser.tab_max_age_min` is reopened and walked to Review again before it can be sent, because Workday's sign-in may have run out.
- A Workday form can take 5–10 minutes. `browser.workday_form_timeout_s` (900 s by default) is the limit per form.
- **One Workday application at a time.** Simplify fills each new Workday page by itself and pauses while its tab is hidden ("Please stay on this Workday page"). So a Workday application keeps the front of the tool's browser from sign-in to Review, and the next one waits. Greenhouse, Ashby and Lever forms in the same run are filled first.

### After Submit

**Submitting on the site yourself.** While the review app is open, Cygnus checks the application tabs open in its own browser every couple of seconds, also while a batch is filling. When one shows the site's confirmation, the application is recorded: the terminal prints it, its card leaves the open page and it appears in *History*. It counts as working through the queue for **Keep going**. Leave the tab open for a moment after submitting. Cygnus cannot see your everyday browser, so for an application sent there click **I submitted it**.

**Never sent twice.** Cygnus records the moment it clicks Submit, before the click. Once that is recorded, the application is never sent again unless you say so:

- If Cygnus or the PC stops before the site confirms, the next run moves the card to *Stuck* (`submit_interrupted`). Check your email or the site, then click **I submitted it**, or **Not sent - Submit it again**.
- **Fill again**, **Fill all again**, `requeue` and the automatic retries all skip applications whose Submit was clicked.
- If the open tab already shows the site's confirmation (you sent it yourself), it is recorded as submitted by you, never sent again.
- On Workday, if Approve has to walk the application to Review first (its tab was gone, or it stopped on an earlier page), it stops on Review for you to look at. Click Approve again to send it.


Cygnus counts an application as sent only when the board confirms it: a confirmation page, a success message, or a confirmation address. Workday has its own check, described above.

- **Security code:** Greenhouse, and Ashby-style boards, sometimes email a code before accepting an application. With [mail access](#mail-codes-and-workday-emails), Cygnus reads the code after you click **Approve**, types it and finishes; **Approve all** runs through codes unattended. Without mail, or if no email arrives within `mail.wait_s` (180 s), the tab stays open and the card goes to *Stuck* with a box for the code, and Discord gets a ping. Type the code and click **Enter code & submit**, or **Get it from my email** for a late email. A wrong code shows the board's message, and you can try again.
- **No confirmation within 30 seconds:** the card goes to *Stuck* (`submit_unconfirmed`) with the tab open. Check it, and click **I submitted it** if it went through.

### Answers you give once

**Work preferences.** Forms keep asking the same things. Set them once with `autoapply setup work` (or by hand in `profile.yaml`), and Cygnus answers them itself, marked *Your work preferences* on the card:

```yaml
work:
  relocate: true                 # "Are you willing to relocate / move to Austin?"
  anywhere_in_us: true           # "...open to any of our US office locations?"
  onsite: true                   # "...able to work on-site / in office 5 days a week?"
  hybrid: true
  remote: true
  relocation_assistance: false   # "Will you need relocation assistance?" -> No
  only_resume_employers: true    # "Have you ever worked for <company>?" -> No, unless your resume names it
```

- Leave a line out (or `null`) to answer that kind of question yourself, as before.
- Only yes/no questions are answered, and only when they ask what you are willing or able to do. "Do you currently live in Austin?" is a fact, and it stays yours.
- "Have you worked for <company>?" is answered No only when the resume does not name the company. When it does, the question is yours. Questions about relatives, referrals, government work or past applications are never answered this way.
- A saved answer to the exact same question still comes first.

**Near matches in Needs input.** "Are you willing to relocate?" and "Open to relocation?" are the same question. When a Needs-input question has no exact saved answer, the card pre-fills the closest one you saved, with **pre-filled from: your answer to "…"** under it (or **your work preferences: …**). Check it and click **Save answers**: that one click accepts it, and saves the new wording too, so next time it is an exact match. Change it first if it doesn't fit. A near match only ever pre-fills a card; it never fills a form by itself.

Neither ever touches a work-authorization, sponsorship, citizenship, clearance, criminal-history or demographic question. Those come from your visa answers or from you, every time.

### Choosing companies

**For one run:** `--company` and `--skip-company` choose which companies a run works on. Both can be repeated or comma-separated, and they work with `--limit`, `--review` and `--test`:

```
autoapply run --review --company "capital one" --company nvidia --limit 10
autoapply run --review --skip-company "capital one, acme"
```

- Only those postings are fetched, scored and filled. Everything else waits, untouched, for a later run.
- A name matches the company's own name or its first words, and spaces don't matter: "capital one" matches "Capital One Financial" and "CapitalOne".
- `autoapply companies` lists the companies with postings waiting, so you can see the exact names.

**Spreading runs across companies.** Big employers post dozens of openings, and on their own they would take most of a run. Two settings in `profile.yaml` stop that. Set them with `autoapply setup limits`, or by hand:

```yaml
limits:
  per_company_per_run: 1   # at most 1 application per company in a run (null = no limit)
  company_max: 3           # pause a company once 3 applications went to it...
  company_days: 30         # ...within 30 days (company_max null = never)
```

- **One per company per run** (on by default). Each company's slot goes to its best-fit posting, and the newest breaks a tie. Its other postings stay scored and fill on later runs. A `--limit 10` run reaches 10 different companies. The run summary counts the ones waiting.
- **Automatic pause** (off until you set `company_max`). Once that many applications have been sent to a company within `company_days` days, it is paused like a pause of your own, and the card says why: "Capital One paused until Nov 20 (3 applications in 30 days)". It lifts by itself when the oldest of them drops out of the window. A run never fills one that would take a company past its limit, counting the ones already waiting in Ready, Needs input or Stuck. **Approve all** stops sending to a company the moment it reaches its limit. `autoapply companies resume <name>` ends an automatic pause too: sends before that day stop counting.

**Pausing a company** (for example, you've reached its limit of applications per 30 days):

```
autoapply companies pause "capital one"            # 30 days; --days 14 for another length
autoapply companies                                # what is paused, until when
autoapply companies resume "capital one"           # end it early
```

- A paused company's postings are still scored but not filled. They wait in the queue and fill on the first run after the pause ends; nothing needs undoing.
- In review, its cards show "⏸ … paused until …". **Approve all** leaves them out; clicking **Approve** on one still sends it.
- `autoapply status` lists active pauses.

### Mail: codes and Workday emails

Cygnus can read the few emails a site sends right after it acts: security codes, and Workday's verify and password-reset links. It uses read-only IMAP with a Gmail **app password**:

1. Turn on 2-Step Verification for the Google account.
2. Create an app password at https://myaccount.google.com/apppasswords and name it Cygnus.
3. Run `autoapply mail login` (or answer yes in `autoapply setup`). It checks the login, saves the address and app password to `secrets.env` (hidden in logs), and sets `mail.enabled: true`.

What it reads:
- **Code popup.** While the app is open, a popup shows every code a job site emails you: the company, the code with a **Copy code** button, and how long ago it came. On Windows it sits in the top right corner of the screen, in front of every window, and never takes the keyboard: click **Copy code** and paste into the form you are in. It is also on every page of the app. It appears within about 10 seconds of the email and stays until you dismiss it or it is 30 minutes old. It covers codes you asked for yourself, not only those after **Approve**. Turn it off with `mail.show_codes: false` (Settings → Mailbox).
- For the popup, only the sender, subject and date of new mail are read. An email is opened only when those suggest a code, and shown only when it is about a job application, so codes from your bank or a shop are left out. Codes are never logged or saved.
- When it waits for a code or link itself, it only looks at mail that arrived after the Submit or the Workday request it is waiting for.
- It only uses a code next to "code" wording, or a link on that company's own Workday address.
- Nothing is marked read, moved or deleted.
- Codes and links are never logged.

`autoapply mail recent` lists the sender and subject (never the body) of recent Greenhouse, Ashby and Workday emails, which helps when a code or link isn't found. To stop, set `mail.enabled: false`, or delete the app password in your Google account.

### Simplify, every form at once

Simplify has a setting, *Continue and submit automatically*, that would click Continue, or Submit, by itself. Cygnus switches it off every time it starts the browser. If it can't be switched off, the run stops instead of risking an application you did not approve.

Several forms are open at once (`browser.parallel_tabs`), and Simplify fills all of them together (**Fill all at once**, `browser.parallel_fill`, on by default):

- **Background tabs.** Simplify itself pauses a fill while its tab is hidden. When the tool's browser starts, Cygnus switches that pause off in its own copy of Simplify (`extensions/simplify`, one line of `contentScriptMain.js`; your normal Chrome is not touched). No tab is pulled to the front, and Workday applications no longer wait for each other. Turn the setting off to restore Simplify's original file and go back to one form at a time, in front.
- **A new Simplify version** whose code Cygnus does not recognise is left as it is, and forms take turns in front as before. The health check (Status page) says so under "parallel fill".
- **Starting a fill.** Cygnus starts Simplify with the same message as Simplify's own Alt+Shift+F shortcut, so it works whether or not the panel is open or drawn. If the message is not taken, it clicks the Autofill button as before.

Cygnus waits for Simplify's own "finished" status. If Simplify doesn't report one, it falls back to watching the Autofill button and the form.

**While you are filling a form yourself**, Cygnus stays out of the way. When you type, click or scroll in a form that is already filled, a running batch opens no new tab and brings none to the front until you have paused for 15 seconds (`browser.wait_while_you_type_s`; 0 turns this off). The terminal says so once, and the wait does not count against a form's time limit. Forms already open go on in the background.

### Speed

Cygnus overlaps the slow parts of a run. None of this changes what goes into a form:

- **Forms fill while other jobs are still being scored.** A job starts as soon as nothing still being scored can take its place (a better fit at the same company, or a newer job when you asked for a number). In a run with a number, a job found in a later round of looking further doesn't replace one that has already started.
- **Claude answers while Simplify fills.** The open questions are read when the form opens and go to Claude at once. An early answer is used only if Simplify left the field blank and the question and its options are still the same. Otherwise Claude is asked again, which costs a second request for that form. If the form is given up on meanwhile (Simplify's "already applied" card came late, say), that one request was for nothing.

The scoring and filling times in the `Time:` line therefore overlap and can add up to more than the total.

Two settings decide how much happens at once. `autoapply setup speed` asks for both.

- **Scoring and fetching.** Job pages are fetched 6 at a time, and Claude scores `llm.parallel_calls` postings at a time (default 4; 1 = one at a time), starting the next as soon as one is back. The results and decisions are the same as one at a time.
- **Forms open at once** (`browser.parallel_tabs`, 1 to 8, default 5; profiles set up before 0.4.0 usually say 3). More is faster but needs more memory. The tool uses one browser window, and Simplify fills every open form at the same time (see above). With **Fill all at once** off, Simplify fills one form at a time in front while Claude works on the others, and one Workday application runs at a time. Keep the window open; moving it, covering it or minimising it is fine. An old `browser.windows` line in `profile.yaml` is ignored.

Chromium draws a tab that isn't in front only about once a second, which makes each click there take about 2 seconds. Cygnus keeps the tabs it is filling at full speed, and lets them slow down again once they are filled and waiting for you.

### US-person-only employers

With `visa.skip_us_person_roles: true`, postings at employers where nearly every role needs US citizenship, US-person status or a clearance are skipped before anything is fetched or scored. That covers defense, space and national labs, for example Anduril, SpaceX, Lockheed Martin, RTX and Booz Allen. The list is in `autoapply/us_person.py`. Add employers with `visa.us_person_companies_add` and exempt them with `visa.us_person_companies_remove`. A change takes effect on the next run, including for postings already skipped this way. These skips are not written back to job-monitor.

### Overnight fill

**Status → Overnight fill** sets up a fill while you sleep. **Turn on: every day at 06:30, 50 applications** sets *Schedule* to once a day at 06:30 with 50 applications and registers it with Windows Task Scheduler (waking the PC if it is asleep). It fills and queues; nothing is sent. In the morning, open the app: the Queue says how many were filled, ready to approve. Change the time or size in Settings → Schedule, then click **Install / update the schedule in Windows**; **Remove it** takes it out of Windows. Close the Cygnus app at night (Ctrl+C in its PowerShell window, or close that window): while it is open it holds the run lock and the scheduled run is skipped. The PC must be on or asleep, not shut down, and you signed in.

### Scheduling

With `schedule.mode: daily` or `twice_daily`, `autoapply schedule install` registers a Task Scheduler task called **Cygnus AutoApply**:

- It runs `autoapply run --limit <schedule.limit>` at your local `schedule.times`. `schedule.limit` defaults to 50 jobs per run; `null` removes the limit. After changing it, run `autoapply schedule install` again.
- **Wake the computer to run this task** is on.
- It runs only while you are logged on, because the browser window is visible.
- It has a 2-hour limit.

A run missed while the PC was off is not made up. The next run carries on from the ledger. Only one run can happen at a time (`autoapply.lock`). An open `autoapply review` also holds the lock, so a scheduled run that starts while review is open is skipped and sends a Discord note. Close review (Ctrl+C) when you are done with it.

### Budget

Every Claude call's tokens and cost are recorded (`llm.pricing`; empty uses the built-in table). `status` and the review header show this month's spend. Each run ends with how long it took and what it cost. The time line reads like `Time: 18m 32s for 12 applications (1m 33s each; Workday 5m 10s each, other boards 48s) · fetching 1m 02s · scoring 2m 10s · filling 15m 16s · slowest: …`. The cost line reads like `Claude cost this run: $0.42 (form answers $0.27, 12 calls · scoring $0.10, 85 calls · cover letters $0.05, 2 calls)`. `autoapply status` repeats it for the last run, the Discord run summary includes it, and a review session prints what it spent at *Session over*. A model the table does not know, such as a new model id, is counted at the highest known rate, never as free; the health check says so. Set its price in `llm.pricing` to fix the count.

- When this month's spend reaches `monthly_budget_usd`, the run stops before any Claude call and you get an alert.
- If the budget runs out mid-run, the tool stops starting new calls and finishes what is in progress.
- Postings are never scored twice: scores are keyed by posting, resume and prompt version.
- If the backlog doesn't fit in one month's budget, it drains over several months, newest postings first.

---

## How it fits together

```
autoapply/
  cli.py            commands, run lock, logging (secrets redacted)
  config.py         profile.yaml schema (pydantic), secrets.env, answer bank
  questions.py      near-match suggestions and work-preference answers (never legal/visa/EEO)
  ledger.py         SQLite ledger + posting state machine (posting_key is the primary key)
  pipeline.py       sync → prefilter → enrich → blockers → score → fill selection
  sources/          jobmonitor (raw jobs.json + h1b.json + companies.yaml), csv_links
  ats/              detect.py (ATS + posting_key), greenhouse/lever/ashby API clients + form hints,
                    sites.py (every other site: links, addresses, selectors), pages.py (their job pages)
  filters.py        rule prefilter (US-location logic ported from job-monitor)
  h1b.py            three-state H-1B lookup
  blockers.py       citizenship / clearance / sponsorship regexes (confident vs ambiguous)
  llm/              client (JSON output, retries, spend, budget), score, answer, cover_letter, prompts/
  browser/          launch (Chromium + Simplify), simplify.py (ALL Simplify selectors), fields.js/.py,
                    fill (lanes, plan, consistency check, worker pool), replay, submit
  review/           FastAPI review app, actions (answers learning/propagation), templates
  writeback.py      job-monitor status write-back
  notify.py         Discord
  health.py         pre-run checks
  calibrate.py      cutoff calibration
  setup_wizard.py   `autoapply setup`
  scheduler_windows.py
```

Posting states: `discovered → filtered_out | unsupported | enriched → closed | skipped(reason) | scored → filling → ready | needs_input | stuck | error`. From the review lanes: `→ submitted | submitted_manual | would_submit (test) | rejected_by_user | closed`. `error` is retried on the next run, up to 3 times, then becomes `stuck`.

### What was verified while building (2026-10-20)

- **Simplify Copilot 3.1.10.** Loaded unpacked in Playwright's bundled Chromium 141 under a real X display. The panel renders in an open shadow root on `.simplify-jobs-shadow-root`. The autofill button is `#fill-button` (aria-label "Autofill this page"; reads "Autofilling" while running). Logged out shows `#login-button`, and an unfinished profile shows `#onboarding-button`. A first run shows a "Before you autofill" consent card. All of this lives in `autoapply/browser/simplify.py`.
- **ATS endpoints.** Greenhouse `boards-api …/jobs/{id}?questions=true`, Lever `api.lever.co/v0/postings/{co}/{id}` (404 when closed), Ashby `api.ashbyhq.com/posting-api/job-board/{org}`.
- **Application pages.** Greenhouse `job-boards.greenhouse.io/{token}/jobs/{id}`, Lever `…/{id}/apply`, Ashby `…/{id}/application`.
- **Form enumeration and filling** were run on live forms from all three ATSs. They handle Greenhouse react-select comboboxes, Ashby Yes/No buttons, radio and checkbox groups, and Lever cards and selects.

### Still to verify on your PC

- That autofill runs end to end while you are **logged in** to Simplify. This was not possible here without your account. `autoapply run --test --limit 3` is the check. If Simplify changes, the health check notes the version and the next run fills one form as a probe before continuing.
- That headed Chromium works when Task Scheduler wakes the PC with the session locked.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Health: *Simplify is logged out* | `autoapply browser`, log in to Simplify, press Enter. |
| Simplify's "Before you autofill" card keeps coming back | Expected from Simplify itself (it resets on every browser start); the tool answers it from `browser.simplify_consent`. If it still shows, Simplify changed: see `apply_consent` in `autoapply/browser/simplify.py`. |
| Many forms Stuck with `simplify_*` after a Simplify update | Re-run the Simplify step of `autoapply setup` to copy the new version. If the widget changed, update the selectors at the top of `autoapply/browser/simplify.py`. |
| Health: *token rejected (expired?)* | Make a new fine-grained token and put it in `secrets.env` as `GITHUB_TOKEN=`. Pending write-backs are retried automatically. |
| Health: *budget reached* | Wait for next month or raise `llm.monthly_budget_usd`. Nothing is lost; the backlog waits in the ledger. `autoapply review` still opens, with a note, so you can approve what is already filled. A failing GitHub token or Discord webhook doesn't block review either. |
| Run stopped: *Simplify's legal answers disagree with your profile* | Your Simplify profile's sponsorship/authorization answers differ from `visa:` in profile.yaml. Fix whichever is wrong. The affected application is in Stuck. |
| Stuck: `simplify_not_ready` / `simplify_did_not_fill` | Simplify's profile did not load, or its autofill filled nothing (the tool clicks up to 3 times). Check `autoapply browser` shows your Simplify profile, then `autoapply requeue --lane stuck` and run again. |
| Stuck: `timed_out` | One form took longer than `browser.form_timeout_s` (default 7 min; Workday `browser.workday_form_timeout_s`); the reason says which step. Time spent waiting for another form to finish with Simplify does not count. `autoapply requeue --lane stuck` to try again. |
| The run looks frozen | It prints each application and step as it goes (`[2/3] Company - Title`, `Simplify autofill`, `asking Claude ...`); a Claude answer for long essays can take a minute. Nothing asks for confirmation during a run: approve afterwards in `autoapply review`. |
| *Another autoapply run is in progress* | Only one run at a time, and an open `autoapply review` counts as one. Close the review window's command prompt (Ctrl+C) first. Delete `autoapply.lock` in the profile folder only if nothing is running. |
| *Configuration problem: profile.yaml: `x` is written twice* | A setting appears twice in profile.yaml, so it is not clear which one you meant. The message gives both line numbers: delete one. |
| *answers.yaml entry N is skipped* | That saved answer has a typo (for example an unknown `kind:`). The others still work, and the entry is kept in the file until you fix it. |
| *autoapply run stopped on an unexpected error* | The message names a `...-crash.log` in the profile's `logs` folder, and Discord gets an alert. Share that file (secrets are already removed) when asking for help. |
| Stuck: `email_code ... (no code email arrived in 180s)` | The email was slow or went to another folder. Click **Get it from my email** once it is there, or type the code. `autoapply mail recent` shows whether it arrived. |
| Stuck: `workday_reset_sent` | Cygnus has no mail access, so it sent the password reset email for you. Open it, set your Workday password (the same one), then click **Fill again**. Or run `autoapply mail login` once, and Cygnus does this itself. |
| Review: *That did not work (...)* | An action failed. Nothing was submitted by the error, and the log has the details. If you closed the tool's browser window, the next action opens a new one. |
| Review: *... is already submitted; nothing was changed* | You clicked a card from an older page or another tab after that application had moved on. Reload the page. |
| Discord: *the H-1B list (h1b.json) could not be read* | New postings from that source wait for the next run instead of skipping the sponsor check. Postings already in progress continue. Usually a passing network problem. |
| A job you applied to by hand was attempted | Sync your dashboard marks to `jobs.json` (see Setup), or Reject it in review. |

## Development

```
pip install -e ".[dev]"
pytest                       # unit tests + browser tests on local fixture forms (Simplify mocked, Claude recorded)
pytest -m "not browser"      # without Chromium
```

The browser tests use `tests/fixtures/forms/*.html`, local copies of the Greenhouse, Ashby and Lever form structures, and a stand-in for a Workday apply flow (sign-in, pages, widgets, errors, Review, confirmation). LLM calls go through `FakeTransport`, so the tests never touch the network. A test-mode submit asserts that Submit is never clicked.

**Terms of service.** Automating Simplify and ATS sites may conflict with their terms. You accept that risk by using this tool. LinkedIn postings are never attempted, and the tool never bypasses CAPTCHAs. It creates Workday accounts only with your own Workday login, and only while `workday.create_accounts` is on.
