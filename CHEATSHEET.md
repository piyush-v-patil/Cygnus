# Cygnus cheat sheet

Quick commands for the common situations. Run them in PowerShell, in this folder, with the venv on (the **Cygnus** desktop icon does that). `autoapply cheatsheet` prints this page; `autoapply <command> --help` lists every option of a command; the README explains the details.

## Every day

| I want to… | Type |
|---|---|
| Apply: fill N forms, then review them right away | `autoapply run --review --limit 10` |
| The next batch, in the same session | **Fill next** at the top of the review page (no new health check) |
| Keep going batch after batch | leave **Keep going** on: the next batch starts when you have worked through Ready and Needs input (or earlier: Settings → *Start the next batch*) |
| A batch fills fewer than the number asked | its message says why (below the cutoff, removed, …); it already scored up to 3× as many: Settings → *Look further when few pass* |
| Stop after the batch that is filling | switch **Keep going** off, next to Fill next |
| Stop the batch now (open forms finish, no new ones) | **■ Stop**, where Fill next was |
| Fill one application again, now | **↻ Fill again** on its card (right after the batch, if one is filling) |
| Open the app with no command (queue, Fill next, Settings) | the **Cygnus app** desktop icon (`autoapply shortcut --app` makes it) |
| Only look at what's waiting (no new filling) | `autoapply review` |
| Review fast with the keyboard | <kbd>J</kbd>/<kbd>K</kbd> move, <kbd>A</kbd> approve, <kbd>O</kbd> open form, <kbd>R</kbd> reject, <kbd>X</kbd> job removed, <kbd>?</kbd> all keys |
| One card at a time | **Focus mode** above the Queue (or <kbd>F</kbd>); <kbd>S</kbd> skips a card for now |
| Answer every open question once, for all forms | **Questions** in the app |
| Set a daily goal / start the next batch before the queue is empty | Settings → **Review & daily goal** |
| Fill overnight, approve in the morning | Status → **Overnight fill** → Turn on (close the app at night) |
| Try it without sending anything | `autoapply run --review --limit 3 --test` |
| See counts, spend, last run's time and cost | **Status** in the app, or `autoapply status` |
| Update Cygnus (new features) | `git pull`, then `autoapply setup new` |

## Choosing companies

| I want to… | Type |
|---|---|
| Apply only to some companies this run | `autoapply run --review --company "capital one" --company nvidia` |
| Leave some companies out of this run | `autoapply run --review --skip-company "capital one, acme"` |
| Pause or resume a company with a click | **Companies** in the review app |
| Pause a company (its 30-day limit is reached) | `autoapply companies pause "capital one"` (add `--days 14` for another length) |
| End a pause early (also an automatic one) | `autoapply companies resume "capital one"` |
| See paused companies and the exact names to use | `autoapply companies` |
| Max applications per company per run / auto-pause after N in X days | `autoapply setup limits` |

## Settings

| I want to… | Type |
|---|---|
| See and change settings in a page | **Settings** in the review app |
| See every setting and the value in use | `autoapply settings` |
| Change just one part of setup | `autoapply setup <part>`: `work`, `limits`, `speed`, `mail`, `discord`, `schedule`, `fit`, `workday`, `preferences`, `sources`, `resumes`, `simplify` |
| Answer only what a new version added | `autoapply setup new` |
| Relocation / on-site / hybrid / remote / past-employer answers | `autoapply setup work` |
| Faster runs (forms open at once, Claude calls at once) | `autoapply setup speed` |
| Simplify one form at a time again (instead of all at once) | **Settings → Fill all at once** off |
| Change the fit cutoff | `autoapply setup fit` (or `autoapply calibrate` to tune it on ~40 jobs) |
| Redo everything | `autoapply setup` |

## Answers

| I want to… | Type |
|---|---|
| See, change or delete saved answers | **Answers** in the app |
| See saved answers | `autoapply answers list` |
| Edit saved answers in Notepad | `autoapply answers edit` |
| Bring in the answers saved in Simplify (and check its visa answers) | **Answers → Import from Simplify** in the app, or `autoapply answers import-simplify` |

## When something is stuck

| Situation | Type |
|---|---|
| Fill Stuck applications again on the next run | `autoapply requeue --lane stuck` (or `needs_input`, `ready`, `all`) |
| The job posting was taken down | **Job removed** on its card (skips it here and in job-monitor; Give up only hides it here) |
| After a test run: let test-approved jobs be applied for real | `autoapply requeue --lane tested` |
| Check that everything is set up right | **Check again** on the app's Status page, or `autoapply health` |
| Simplify logged out / its profile needs a fix | `autoapply browser` |
| Workday login, or which companies need an account | `autoapply workday` / `autoapply workday login` |
| Open a company's Workday sign-up page yourself | `autoapply workday open <company>` |
| A security code wasn't found in your email | `autoapply mail recent` |
| Set up or test reading codes from Gmail | `autoapply mail login` / `autoapply mail test` |
| Something crashed | look in `C:\Users\<you>\.autoapply\logs\` (the newest `…-crash.log`) |

## Running on a schedule, and the desktop icon

| I want to… | Type |
|---|---|
| Install / remove / check the Windows scheduled run | `autoapply schedule install` / `remove` / `show` |
| (Re)make the desktop icon | `autoapply shortcut` |
| An icon that opens the Cygnus app | `autoapply shortcut --app` |
| An icon that types something else | `autoapply shortcut --name "Cygnus review" --command "autoapply review"` |

## Where things live

- Settings: `C:\Users\<you>\.autoapply\profile.yaml` (`autoapply settings` shows them all)
- Keys and passwords: `C:\Users\<you>\.autoapply\secrets.env` (never shared, never in git)
- Saved answers: `C:\Users\<you>\.autoapply\answers.yaml`
- Logs and crash reports: `C:\Users\<you>\.autoapply\logs\`
