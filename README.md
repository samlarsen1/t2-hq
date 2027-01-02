# T2-HQ: headquarters for the T2 droids

<p align="center"><img src="images/t2-logo.jpg" width="320" alt="T2: a worn robot cube with a camera lens, and a screen showing a share chart and the words BUY/SELL"></p>

T2 is a small team of robots that looks after a [Trading212](https://www.trading212.com) share portfolio.
One buys on dips, one takes some profit when a holding has run up, one advises, and the others keep the
records straight. They run on one Linux computer and report to their owner on Telegram.

**You write the rules, the droids follow them, and nothing changes the rules without you.**

This repository is the hub: the design, the deploy tool, the example configuration, and the Telegram
assistant that ties the droids together.

> **This is a personal project, not financial advice.** Two of the droids can place real orders with real
> money. The example settings are made up and aren't recommendations. T2 isn't connected with Trading212.

## Meet the droids

| | App | What it does | Trading212 access | Runs |
|---|---|---|---|---|
| <img src="images/t2-d2.jpg" width="110" alt="t2-d2: a robot cube; its screen shows a rising arrow and the word BID"> | [t2-d2](https://github.com/samlarsen1/t2-d2) | **The buyer.** Buys small amounts of the stocks you chose when their price dips, across the UK, US and Europe | places buy orders | in the trading sessions you set |
| <img src="images/t2-k2.jpg" width="110" alt="t2-k2: a robot cube; its screen shows a rising chart and the word ASK"> | [t2-k2](https://github.com/samlarsen1/t2-k2) | **The seller.** Sells part of a holding when it has made a good gain and looks overbought | places sell orders | weekly |
| <img src="images/t2-3po.jpg" width="110" alt="t2-3po: a robot cube; it has two lenses, and its screen shows a decision tree and the word ADVISE"> | [t2-3po](https://github.com/samlarsen1/t2-3po) | **The adviser.** Checks your stocks against your investment thesis with AI, and suggests changes to the rules | read-only | daily reviews, weekly advice, monthly check of what you hold |
| <img src="images/t2-r2.jpg" width="110" alt="t2-r2: a robot cube; it has a tape recorder on its side, and its screen shows a log"> | [t2-r2](https://github.com/samlarsen1/t2-r2) | **The record keeper.** Logs every order and who placed it, and compares the results with an index fund | read-only | daily |
| <img src="images/t2-bb8.jpg" width="110" alt="t2-bb8: a robot cube; it has a wide lens, and its screen shows a radar and the word SCAN"> | [t2-bb8](https://github.com/samlarsen1/t2-bb8) | **The scout.** Keeps an up-to-date list of everything Trading212 offers | instrument list only | weekly |
| <img src="images/t2-core.jpg" width="110" alt="t2-core: a robot cube; it has rows of sockets on its side, and its screen shows gears and the word CORE"> | [t2-core](https://github.com/samlarsen1/t2-core) | **The shared toolbox.** One store of daily share prices | none | a library, so it never runs alone |
| <img src="images/t2-logo.jpg" width="110" alt="t2-hq: the T2 robot cube"> | **t2-hq** (you are here) | **Headquarters.** Answers questions on Telegram, passes on advice, deploys updates and helps maintain the code | none | always on |

There is one more folder, `t2-config`. It holds your own stocks and rules, it is private, and
[you make it yourself](#your-configuration).

## How it fits together

```mermaid
flowchart LR
    you(["You"])
    config["<b>t2-config</b> (private)<br/>stocks, schedules,<br/>strategy, thesis"]
    d2["<b>t2-d2</b><br/>buys dips"]
    k2["<b>t2-k2</b><br/>takes profit"]
    c3po["<b>t2-3po</b><br/>advises"]
    hq["<b>t2-hq</b><br/>Telegram assistant"]
    t212[("Trading212")]

    you -->|"write the rules"| config
    config --> d2 & k2 & c3po
    d2 -->|"buy orders"| t212
    k2 -->|"sell orders"| t212
    c3po -->|"suggestions"| hq
    hq <-->|"questions, advice, alerts"| you
```

- **Trading is plain rules, with no AI.** `t2-d2` and `t2-k2` do exactly what the configuration says. No
  AI and no chat message can place an order.
- **The AI only advises.** `t2-3po` can suggest moving a stock to another strategy or adding a new one. If
  you agree, one tap opens a pull request, and it takes effect only when you merge it.
- **Each droid stands alone.** Each has its own timer, keys and environment. If the assistant, the AI or
  another droid is down, the rest carry on.
- **Everything leaves a trace.** Every run writes a [report](CONTRACT.md), every order is in the ledger,
  and every rule change is in Git.

A review from `t2-3po` looks like this on Telegram (a made-up company):

> 🔭 **T2-3PO review**
>
> 🟢 **Example Co (EXCO):** opinion BUY, aim for 3% of portfolio (now 1.2%)<br>
> ✅ **Thesis fit:** good, with risks – Clean energy<br>
> 🚀 **Role:** growth · **Strategy:** mild, no change<br>
> 💡 **Why:** Its order book is growing and it has the cash to deliver it.<br>
> ⚠️ **Risk:** A few large customers make up most of its sales.

[ARCHITECTURE.md](ARCHITECTURE.md) has the full diagrams, and who may do what.

## Your configuration

**The code is public. What you trade, when and why is not.** Your choices live in four files, in a private
repository of your own called `t2-config`, beside the apps:

```
t2/
  t2-config/           private, yours
    stocks.yaml        WHAT   the stocks that may be bought, and a strategy for each
    strategy.yaml      HOW    what each strategy counts as a dip, how much to buy, when to sell
    schedules.yaml     WHEN   the trading sessions, and the market holidays to skip
    thesis.md          WHY    what you believe about the world, in your own words
  t2-hq/  t2-d2/  t2-k2/  t2-3po/  ...
```

| File | Used by | Example |
|---|---|---|
| `stocks.yaml` | t2-d2, t2-k2, t2-3po, t2-hq | [stocks.example.yaml](examples/stocks.example.yaml) |
| `strategy.yaml` | t2-d2 (`buy`), t2-k2 (`sell`), t2-3po, t2-hq | [strategy.example.yaml](examples/strategy.example.yaml) |
| `schedules.yaml` | t2-d2, t2-3po, t2-hq | [schedules.example.yaml](examples/schedules.example.yaml) |
| `thesis.md` | t2-3po | [thesis.example.md](examples/thesis.example.md) |

### Following one stock through the files

The files refer to each other by name. This is GSK in the examples, shortened:

```yaml
# stocks.yaml: GSK may be bought, the deep_value way
- symbol: GSK
  t212_ticker: GSKl_EQ
  strategy: deep_value

# strategy.yaml: what deep_value means
deep_value:
  min_quarter_change_pct: -25.0       # one of its triggers: down 25% in a quarter
  max_position_increase_pct: 2.0      # add at most 2% to the holding at a time
  max_portfolio_weight_pct: 4.0       # stop buying at 4% of the portfolio
  trade_sessions: [weekly_check]      # only look in this session

# schedules.yaml: when weekly_check runs
weekly_check:
  schedule: "Tue 15:00 Europe/London"
  action: trade
```

So every Tuesday at 15:00, `t2-d2` checks whether GSK has had a long slide. If it has, and the limits for
the whole account allow it (cash to keep back, trades per run, days between purchases), it buys a little.

Selling is separate. Once a week `t2-k2` looks at everything you hold, listed or not, and uses the `sell`
half of `strategy.yaml` to decide what looks overbought and how much to sell. You can sell less of the
stocks on some strategies than others, or name stocks never to sell.

To treat a stock differently, change its `strategy` in `stocks.yaml`. To change how every stock on a
strategy behaves, edit that strategy. You can add strategies of your own.

### How the apps find it

One setting names the folder:

```bash
T2_CONFIG_DIR=../t2-config      # starts at the app's own folder, so it works wherever the apps sit
```

For deployed apps, set it once in `~/.config/t2/deploy.conf`. For a checkout, put it in front of the
command or in that app's `.env`.

- **Without it,** each app uses the made-up examples and says so, so you can try any of them straight
  after cloning. `t2-d2` and `t2-k2` refuse to place real orders that way.
- **If it is wrong,** the app stops and says where it looked. It never falls back to the examples.
- **Keys and passwords don't go here.** They stay in each app's own `.env`, which no script here touches.

### Changing it

1. Edit the files on a branch, or tap **📝 Open PR** on a suggestion from `t2-3po`.
2. Check them with `uv run t2-hq check-config ../t2-config`, which lists everything to fix.
3. Merge the pull request. Only you can: nothing in T2 merges a change to `t2-config`.
4. If you use the [deploy runner](#automatic-deploys), it checks the files again and makes them live within
   about 10 minutes, away from any trading session, and the bot tells you. If a check fails, the previous
   version stays live.

[**The configuration guide**](examples/README.md) has the step-by-step setup, how to go back, and how to
keep it private.

## Try it

You need Linux with systemd, Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and a Trading212 API
key. Start with a **demo account**, which both trading droids support.

1. Clone the repositories side by side:

   ```bash
   mkdir -p ~/src/t2 && cd ~/src/t2
   for repo in t2-hq t2-d2 t2-k2 t2-bb8 t2-3po t2-r2 t2-core; do
     git clone "https://github.com/samlarsen1/$repo.git"
   done
   ```

2. Follow the README of the droid you want, starting with [t2-d2](https://github.com/samlarsen1/t2-d2).
   You don't need all of them. `t2-d2` and `t2-k2` start in dry-run mode, where they show what they would
   do and order nothing.
3. [Make your own `t2-config`](examples/README.md#set-up-your-own) when you are ready to use your own
   stocks.
4. Deploy with [`bin/t2-deploy`](#tools), and [set up the Telegram bot](#setting-it-up).

## Documents

- [ARCHITECTURE.md](ARCHITECTURE.md): diagrams of how the pieces fit together.
- [examples](examples/README.md): the configuration guide, and an example of each file.
- [CONTRACT.md](CONTRACT.md): what every droid does at the edges: run reports, exit codes, locks.
- [docs/new-machine.md](docs/new-machine.md): set everything up on a new computer, or move it from an old one.
- [PLAN.md](PLAN.md): the design, the work to get there in order, and the decisions made so far.
- [docs/decisions](docs/decisions/README.md): decisions between options, one file each.

The rest of this page is about running T2-HQ itself.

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
  t2-3po review, each stock's recommendation in at most five lines, and
  [a pull request](#pull-requests-for-suggestions) if it suggests another strategy; the monthly
  check of what you hold, as an overview and then a few holdings to a message; and when any droid run
  fails. It also tells you when a pull request on any T2 repository is ready to review (see below). Each suggestion in the weekly advice and the monthly check has three buttons:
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

### Pull requests for suggestions

A change of strategy suggested by a **daily review** needs no button. A minute or so after the review, t2-hq
opens the pull request and sends one line with its link. **Merge** it to accept. **Close** it to turn it down:
t2-hq tells t2-3po, which doesn't suggest the same change again for 90 days. If the same change is suggested
while its pull request is still open, nothing more is sent. This only ever happens on your private `t2-config`,
and nothing merges it but you. If the pull request can't be opened, you get the suggestion with its buttons.

For the others, press 📝 Open PR. Either way, code (not the model) makes the change:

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
sends one line, with the title as a link. You get one message per version, so
new commits are announced again once their checks pass. Pull requests from forks are left out, and
those already ready the first time t2-hq looks aren't announced. It only reads: you review and
merge on GitHub. If GitHub can't be read or takes too long, the log says why and the next look tries
again.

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
| 4 Stock configuration (`cat:4-config`) | when a daily review suggests another strategy, or you press Open PR on a t2-3po suggestion | you |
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

Everything on this page is built and in use. [PLAN.md](PLAN.md) has the history and the next steps, and
ideas are in the [issues](https://github.com/samlarsen1/t2-hq/issues).

## License

[MIT](LICENSE)
