# T2-HQ — headquarters for the T2 droids

The hub repo for a small system of Trading212 automation droids. It holds the system-level
plan and architecture now, and will hold the orchestrator later: a PydanticAI agent, reached
through Telegram, that reports on the droids and passes on strategy advice from `t2-3po`.

## The system

| Repo | Role | Trading212 access | Runs |
|---|---|---|---|
| `t2-d2` | buys dips (DCA) across UK, US and EU stocks | places buy orders | systemd timers, one per trading session |
| `t2-k2` | harvests gains from overbought holdings | places sell orders | weekly timer |
| `t2-bb8` | harvests the Trading212 instrument list | metadata only | weekly timer |
| `t2-3po` | advisory council: reviews theses, strategy and configuration | read-only | daily review, weekly advice, monthly holdings check |
| `t2-r2` | trade ledger: every order and fill, and who placed it | read-only | daily timer |
| `t2-core` | shared library: the price store | none | library, no timer |
| **t2-hq** (this repo) | plan, contract, deploy tool, and the orchestrator: a read-only Telegram assistant | none | long-running service |

All seven repos live under the same GitHub owner. Clone them side by side:

```bash
mkdir -p "$T2_SRC" && cd "$T2_SRC"
for repo in t2-hq t2-d2 t2-k2 t2-bb8 t2-3po t2-r2 t2-core; do git clone "git@github.com:<owner>/$repo.git"; done
```

## Documents

- [ARCHITECTURE.md](ARCHITECTURE.md): diagrams of how the pieces fit together.
- [PLAN.md](PLAN.md): the design, the work to get there in order, and the decisions made so far.
- [CONTRACT.md](CONTRACT.md): what every droid does at the edges: run reports, exit codes, locks.
- [examples](examples/README.md): your own stocks, schedules, strategy and thesis, and how to keep them
  private.
- [docs/decisions](docs/decisions/README.md): decisions between options, one file each.

## Tools

```bash
export T2_APPS=~/apps/t2          # or set it in ~/.config/t2/deploy.conf

bin/t2-deploy release t2-k2          # tag a clean, tested main with its next version
bin/t2-deploy deploy t2-k2           # deploy the newest tag and install its systemd user units
bin/t2-deploy status                 # versions, last runs and timers
bin/t2-deploy pending                # what is merged or released but not deployed yet
bin/t2-deploy undeploy t2-k2         # remove the units; keeps .env and var/
bin/t2-deploy config                 # check your private t2-config's merged main and make it live
bin/t2-deploy units                  # write the units again, after changing T2_CONFIG_DIR in deploy.conf

bin/t2-contract check                # every droid's t2contract.py matches contract/
bin/t2-config check                  # every app's copy of the example configuration matches examples/
uv run t2-hq check-config ../t2-config   # your own stocks, schedules, strategy and thesis are valid
```

Run `bin/t2-deploy` with no arguments for the full usage.

## Backlog

Ideas for any T2 repository are issues in this one, written with the **Idea** issue form. Labels carry
each one from `idea` to `accepted`, `building` and `in-review`; the merged pull request closes it. Only
the operator adds `accepted`. The repository is public, so issues hold no account values.

```bash
bin/t2-labels            # the labels, from .github/labels.json
bin/t2-labels apply      # create or update them on GitHub
```

## The orchestrator

`t2-hq run` is a long-running service, deployed like the droids, that connects them to the operator
through a Telegram bot. It is **read-only**: it holds no Trading212 key, and no tool it has can
place, change or cancel an order.

- **Ask it anything** in the bot's chat: "what did d2 do today?", "show k2's thresholds",
  "dry-run d2's eu_morning session". A PydanticAI agent answers using read-only tools: `status`,
  `last_report`, `recent_runs`, `show_config`, `dry_run` and `suggestions`.
- **Commands:** `/status` (versions, last runs, next timers), `/advice` (open suggestions),
  `/reset` (forget the conversation), `/help`.
- **It tells you** when t2-3po's weekly advice is ready, one message per suggestion; after each
  t2-3po review, each stock's recommendation in at most five lines; the monthly
  check of what you hold, as an overview and then a few holdings to a message; and when any droid run
  fails. It also tells you when a pull request on any T2 repository is ready to review (see below). Each suggestion has three buttons:
  - **📝 Open PR:** t2-hq makes the change in a pull request on the droid's repository, for you
    to review and merge, and records the suggestion as accepted.
  - **✅ Accept:** you've made the change yourself.
  - **❌ Reject:** it isn't suggested again for 90 days.
- **Dry runs can't trade.** Code builds the command (never `--execute` or `--no-dry-run`), turns
  the droid's Telegram messages off, and keeps the dry run's report out of the droid's history.
- **Only one chat is answered:** `TELEGRAM_CHAT_ID`. Everything else is ignored.
- **Model:** Gemini's free tier by default (paced and retried), or Ollama
  (`MODEL_PROVIDER=ollama`), optionally as a fallback (`OLLAMA_FALLBACK=true`). `GEMINI_MODEL` is
  a comma-separated list: a request that fails, or has no answer after 30 seconds, goes to the
  next model. The log line `agent_finished` names the model that answered.

Only one process may poll a Telegram bot. t2-d2 only *sends* with the same bot, which is fine;
don't run a second poller. Dropped connections are normal: polling backs off from 1 second to at
most 60 and logs `telegram_poll_recovered`, and messages are retried, so one may rarely arrive twice.

### Setting it up

1. Create a bot with [@BotFather](https://t.me/BotFather) (or reuse t2-d2's) and find your chat ID.
2. Write `$T2_APPS/t2-hq/.env` from [`.env.example`](.env.example): `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_CHAT_ID` and `GOOGLE_API_KEY`.
3. `bin/t2-deploy deploy t2-hq`. It installs `t2-hq.service` as a user service, which restarts on
   failure and starts at boot (with lingering on).
4. Send `/status` to the bot.

```bash
journalctl --user -u t2-hq.service -f      # its log
systemctl --user restart t2-hq.service     # after editing .env
```

### Pull requests for accepted suggestions

When you press 📝 Open PR, code (not the model) makes the change:

1. It reads the stored suggestion from t2-3po's advice and works in its own clone of the droid's
   repository, or of `t2-config` once `T2_CONFIG_DIR` is set, under `var/repos/`, reset to the latest `main`. Your development checkouts are
   never touched.
2. It edits the YAML in place, changing only the lines involved, so comments and layout stay. It
   then parses the file before and after and refuses unless the only difference is the intended
   change, and unless the current value is still what the suggestion saw.
   For `t2-config` it also runs `check-config`, and sends nothing unless GitHub says the repository is
   private.
3. It commits on `task/3po-<id>`, pushes, and opens the pull request with `gh`. The droid's CI
   runs on it. A second press links to the same pull request.
4. The reply has a **🔀 Review and merge on GitHub** button that links to the pull request, and so
   does the original suggestion.

To have the links open in the GitHub app on a phone, install and sign in to it. If Telegram opens
them in its own browser instead, turn off the in-app browser in Telegram's settings.

After you merge, it goes live by itself. The agent has no tool for this: only the button, or `t2-hq open-pr <id>` on the command line, opens a pull request.

`gh` must be signed in for the service's user (`gh auth status`), or set `GITHUB_TOKEN` in
`.env` to a fine-grained token limited to the `t2-*` repositories, with contents and pull
requests write access.

### Pull requests ready to review

Every 5 minutes (`PULLS_SECONDS`; 0 turns it off) t2-hq lists the open pull requests on all seven
repositories with `gh`. When one isn't a draft, has no conflicts and all its checks have passed, it
sends the title with a **🔀 Review and merge on GitHub** button. You get one message per version, so
new commits are announced again once their checks pass. Pull requests from forks are left out, and
those already ready the first time t2-hq looks aren't announced. It only reads: you review and
merge on GitHub.

### Automatic deploys

Merging is the approval to deploy. Every 10 minutes `t2-hq-deploy.timer` runs `t2-hq auto-deploy`, which
compares each app's `main` with its latest release. If anything that gets deployed has changed, it runs
`bin/t2-deploy release` (the droid's tests, then a tag with the next version) and `bin/t2-deploy deploy`,
and the bot tells you the result and the version it replaced. To go back to that version, run
`bin/t2-deploy deploy <app> <version>`, or `bin/t2-deploy config <version>` for `t2-config`.

- **Versions count themselves.** The `VERSION` file says only the first two numbers, such as `0.4`. The last
  one is counted from the Git tags after the merge, so nobody has to pick a number and two pull requests
  can't collide. Raise `VERSION` in a pull request that adds a feature or breaks something; leave it alone
  otherwise. A repository without the file uses the first two numbers in its `pyproject.toml`.
- **Only a version is deployed.** Merging just documents, tests or repository settings makes none.
- **Never near a run:** a droid isn't deployed within 15 minutes before or 10 minutes after one of its
  timers, or while it is running. It waits for a later pass.
- **One try per version:** if a release or deploy fails, or you go back to an older version, that
  version is left alone. A failed release is tried again when `main` changes.
- **Your checkouts aren't touched:** it works in its own clones under `var/deploy-src/`.
- **An app that was never deployed** is left to you.
- **Your private configuration too:** once you have run `bin/t2-deploy config`, a merge to `t2-config`'s
  `main` is checked and goes live the same way, and is tagged once it is. If a check fails, the previous
  version stays.
- **To pause it,** put the `factory:paused` label on any open t2-hq issue. If GitHub can't be asked, it
  does nothing. To turn it off, set `AUTO_DEPLOY=` (or list only some apps) in `.env`.

Whatever reaches `main` goes live, including on the droids that trade, so protect
`main` in every repository.

```bash
journalctl --user -u t2-hq-deploy.service      # what it did
```

### The Builder

Every 20 minutes `t2-hq-build.timer` runs `t2-hq build`. It turns backlog issues into pull requests
with Claude Code, on your own login. How much it may do alone depends on the kind of change:

| Category (label) | Work starts | Merge |
|---|---|---|
| 1 Vulnerability or patch (`cat:1-patch`) | on its own | itself, if `AUTO_MERGE` includes 1 |
| 2 Small improvement (`cat:2-improvement`) | on its own, once an issue has the label | itself, if `AUTO_MERGE` includes 2 |
| 3 New feature (`cat:3-feature`) | when you add `accepted` | you |
| 4 Stock configuration (`cat:4-config`) | when you press Open PR on a t2-3po suggestion | you |
| 5 Strategy or thesis (`cat:5-thesis`) | when you press Open PR on a t2-3po suggestion | you |

**`AUTO_MERGE` is empty by default, so you merge everything.** Set it to `1`, and later `1,2`, in `.env`.
It can't name 3, 4 or 5. An accepted issue without a category counts as 3.

- **Finding work:** once a day it checks every repository's locked dependencies for known
  vulnerabilities and opens an upgrade. No model is involved. Everything else comes from open t2-hq
  issues that you or the Finder wrote, oldest first, with one `repo:` label. At most `BUILDER_DAILY` a day.
- **Dependabot:** its updates of the GitHub Actions the workflows use count as category 1, with the same
  switches. One merges itself only if every commit is Dependabot's own, all it does is move an action that
  was already there to a newer minor or patch release, GitHub confirms that the pinned commit is that
  release, and the checks pass. For anything else, such as a new major version, the pull request is
  yours. Its other pull requests, for example for Python packages, are always yours.
- **Messages:** the bot tells you when a pull request has merged itself, and when one is ready for you. One
  that is due to merge itself is only announced if it is still open after two hours. The Builder's log says
  why it left something to you.
- **A label is only a claim.** What a pull request really changes can raise its category. Even with
  `AUTO_MERGE` on, it waits for you if it touches guarded files (workflows, deploy units, Trading212
  clients, the factory's own rules), adds a dependency, rewrites existing tests or is over 300 lines.
  The pull request says why.
- **Trading droids:** it never writes code in `t2-d2` or `t2-k2`. It does open dependency patches there,
  which you merge unless you add them to `AUTO_MERGE_REPOS`.
- **If it gives up,** the issue gets the `stuck` label and the bot tells you why. Remove the label to try
  again.
- **To pause it,** put `factory:paused` on any open t2-hq issue. This stops deploys too.

Claude Code can only edit files in one directory: it has no shell. The tests run in a `bwrap` sandbox
without your home directory or logins. The host needs `bwrap`, `uv`, `gh` and a signed-in `claude`, and
builds count towards your Claude usage limits. Run `bin/t2-labels apply` once to create the labels.

```bash
journalctl --user -u t2-hq-build.service       # what it did
```

### The Finder

Every morning `t2-hq-find.timer` runs `t2-hq find`. It looks for bugs in the apps' journals and run
reports, and for unfinished work noted in their code, and files at most three issues a day here
(`FINDER_DAILY`; 0 turns it off). It uses the same model settings as the assistant, but its model has
no tools.

| What it found | Labels | What happens |
|---|---|---|
| A small bug or improvement | `cat:2-improvement` | the Builder picks it up on its own |
| Anything bigger, or in `t2-d2` or `t2-k2` | `idea`, `cat:3-feature` | it waits for you |

- **The issues are public, so code checks the text first.** It must be plain prose: no digits or
  symbols, nothing that looks like a stock, key, path, host or error name, no known stock or company
  name, and no four words in a row that are also in the logs, run reports or advice it read. If an
  issue fails, it isn't posted and the bot tells you instead. Some harmless ones will fail.
- **What the model sees** is masked too: figures, stocks, paths and long identifiers are taken out.
- **No repeats:** a problem with an open issue, or one you closed as not planned, isn't filed again.
  Closing an issue as completed means it was fixed, so it can come back if the problem does.
- **Ignored:** connection failures seen once or twice that recovered, any failure the app logged a recovery
  from, and problems from before an app's current version was deployed, as that version may have fixed
  them. If it hasn't, they are found the next time they happen.
- **To pause it,** put `factory:paused` on any open t2-hq issue.

Issues are filed with your `gh` login, or `GITHUB_TOKEN`, which then also needs issues write access.

```bash
journalctl --user -u t2-hq-find.service        # what it did
```

### Without Telegram

```bash
uv sync
uv run t2-hq status                        # what /status sends
uv run t2-hq digest                        # the latest advice, as it would be sent
uv run t2-hq ask "how did k2's last run go?"
uv run t2-hq open-pr e3a79f4f              # a suggestion's change, as a pull request
```

Set `APPS_DIR` to the deployed apps directory when running from a development checkout.

## How the pieces relate

- **Each droid stands alone.** It runs from its own systemd timer with its own `.env` and
  virtual environment, and keeps working if every other part is down.
- **`t2-d2` and `t2-k2` trade on their own.** They follow the rules in their YAML configuration.
  No LLM and no Telegram approval sits in the order path.
- **`t2-3po` advises.** It reads the other droids' configuration and run reports and suggests
  changes, such as moving a stock from `mild` to `moderate` or adding a holding. The operator
  decides.
- **`t2-hq` connects them to the operator.** It runs droids as subprocesses, reads their reports,
  and talks to the operator through Telegram. It never places an order.

## Layout on disk

Two directories, chosen per installation:

```
$T2_SRC/     development: one git checkout per repo, side by side   (for example ~/src/t2)
$T2_APPS/    deployments: one folder per droid, side by side         (for example ~/apps/t2)
```

Each deployed droid has its own `.env`, written by the operator from that repo's `.env.example`.
No script or agent in this system creates, reads or edits a `.env` file.

## Development

```bash
uv sync
uv run pytest            # tests, including the contract module's
uv run ruff check . && uv run ruff format --check src tests
uv run mypy
```

## Status

Steps 1 to 5 of [PLAN.md](PLAN.md) are done: the repos are linked, every droid follows the
contract, `bin/t2-deploy` deploys them, `t2-3po advise` suggests configuration changes, the
orchestrator connects it all to Telegram, and an accepted suggestion becomes a pull request. Next
is step 6, the shared `t2-core` library.
