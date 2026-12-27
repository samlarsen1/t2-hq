# Your own T2 configuration

The T2 code is public. What you trade, when and why is not: it lives in four files in a private
folder of your own, called `t2-config`. The files here are made-up examples of those four.

> **Being introduced.** The files, their check and this guide are ready. The droids are moving over
> one at a time ([#41](https://github.com/samlarsen1/t2-hq/issues/41)). `bin/t2-config check` lists the
> ones that have; until a droid has, it still reads the configuration in its own repository.

## The four files

```
t2/
  t2-config/           private, yours
    stocks.yaml        what may be bought, and each stock's way of buying
    schedules.yaml     when the buyer runs, and the days it doesn't
    strategy.yaml      when to buy and when to sell
    thesis.md          what you believe, and what would change your mind
  t2-hq/  t2-d2/  t2-k2/  t2-3po/  ...
```

| File | `t2-d2` (buys) | `t2-k2` (sells) | `t2-3po` (advises) | `t2-hq` (hub) |
|---|---|---|---|---|
| `stocks.yaml` | yes | each stock's mode, and Yahoo symbols | yes | yes |
| `schedules.yaml` | yes | | yes | yes |
| `strategy.yaml` | `buy` | `sell` | yes | yes |
| `thesis.md` | | | yes | |

`t2-bb8`, `t2-r2` and `t2-core` read none of them.

**`buy` and `sell` share nothing**, even where names look alike. `t2-d2` and `t2-k2` smooth the RSI
differently, so the same prices give different numbers, and they count an order's age differently.
One shared value would look tidy and mean two things.

**Sell more of some stocks than others** with the optional `sell.by_strategy`. For the stocks on a mode it
names, `t2-k2` uses these amounts instead of the ones in `sell.harvest`:

```yaml
sell:
  by_strategy:
    aggressive:
      gain_fraction: 0.1            # sell this share of the gain
      max_position_sell_pct: 5.0    # never more of a holding than this in one run
```

Stocks on any other mode, and holdings that aren't in `stocks.yaml`, use `sell.harvest`. Moving a stock to
another mode then changes both how it is bought and how much of it is sold.

**Keep the four mode names** (`deep_value`, `mild`, `moderate`, `aggressive`): `t2-3po` knows them by
name. Their numbers are yours to change.

## One setting: `T2_CONFIG_DIR`

Each app that reads the files finds them through one setting:

```bash
T2_CONFIG_DIR=../t2-config
```

| Where | Where to put it |
|---|---|
| Deployed apps | once, in `~/.config/t2/deploy.conf`. `bin/t2-deploy` writes it into each app's systemd units. |
| By hand, in a checkout | in front of the command, or in that app's `.env` |

Deploying never reads or writes a `.env` file. If a deployed app's `.env` has the setting too, the one
in its systemd unit is used.

- **The path starts at the app's own folder,** wherever you run it from. The repositories sit side by
  side both where you develop and where you deploy, so the same line works in both. A full path also
  works.
- **Set, but wrong:** the app stops and names the path it tried. It never uses the examples instead.
- **Not set:** the app uses its examples and says so. `t2-d2` and `t2-k2` then refuse real orders.
- **Not set, with a `t2-config` next door:** the app mentions the folder, but doesn't use it.

## Why keep it private

- The code is useful to anyone; your settings show what you trade, when, and why.
- A repository of its own still gives every change a history, a review and a way back.
- You can share or update the code without publishing your choices or inheriting someone else's.

## Set up your own

1. Create a **private** repository called `t2-config`. Check that it is private before adding anything:
   `gh repo view <you>/t2-config --json isPrivate`.
2. Clone it beside the other T2 repositories.
3. Copy the examples into it, without `.example` in their names. From the folder holding them all:

   ```bash
   for file in stocks.yaml schedules.yaml strategy.yaml thesis.md; do
     cp -n "t2-hq/examples/${file%.*}.example.${file##*.}" "t2-config/$file"
   done
   ```

   Then start its versions, and add the check that every change raises them:

   ```bash
   echo 1.0.0 > t2-config/VERSION
   mkdir -p t2-config/.github/workflows
   cp t2-hq/.github/workflows/version.yml t2-config/.github/workflows/
   ```

4. Replace the made-up stocks, times, numbers and thesis with your own. Add the next year's market
   holidays to `schedules.yaml`.
5. Check the files. From `t2-hq`:

   ```bash
   uv run t2-hq check-config ../t2-config
   ```

   It lists everything to fix, including an example you copied and didn't fill in.
6. Commit and push. Protect `main` if your GitHub plan offers that for private repositories.
7. Deploy it. From `t2-hq`, with the markets closed:

   ```bash
   bin/t2-deploy config      # check the merged main, and put it beside the deployed apps
   ```

8. In each deployed app that trades, do a dry run with the setting in front of the command, and confirm
   that it names your folder, not the examples.
9. Add `T2_CONFIG_DIR=../t2-config` to `~/.config/t2/deploy.conf`, then run `bin/t2-deploy units`. From
   the next scheduled run, every app uses your folder.

## Changing it

Make each change on a branch, raise the number in `VERSION`, run `check-config`, and merge a pull request,
so there is a reason and a way back.

**Only a new version goes live.** Raise the first number if an app has to be updated first, the second if
what is traded, when, or by which rule changes, and the third for anything smaller. A change to
`README.md` alone doesn't need one. If you forget, the pull request's `New version` check fails, and if
you merge it anyway, the version in use stays and the bot tells you. GitHub can only block the merge
itself on a private repository with a paid plan.

An accepted `t2-3po` suggestion arrives as a pull request there too, with its version raised, once
`T2_CONFIG_DIR` is set and only while GitHub says the repository is private. You always do the merging:
nothing in T2 merges a change to `t2-config`.

Once merged, a change goes live by itself within about 10 minutes, or later if a droid is running or
about to. It is checked first, by `t2-hq` and by the code of each droid that trades. If a check fails, the
previous version stays live. The bot tells you either way. A changed schedule changes the timers too.

To go back, run `bin/t2-deploy config <commit>` with an earlier commit, or merge a pull request that undoes
the change and raises the version again: a lower one doesn't go live.
Without the deploy runner, run `bin/t2-deploy config` after each merge, away from the droids' runs.

## Keeping it private

- Keys and passwords never go in `t2-config`. They stay in each app's `.env`.
- Never paste from it into a public issue, pull request, commit, test or log extract.
- If something slips out, deleting the file isn't enough: it stays in Git history, and others may have
  copied it. Treat it as known, and replace anything secret.

## For developers

The originals are here and in `contract/t2config.py`. Each app carries unchanged copies of what it
reads, so that a clone of one repository works alone:

```bash
bin/t2-config sync t2-k2    # copy them into one app's checkout
bin/t2-config check         # exit 1 if any copy differs
```

Tests use the examples or values of their own, never anyone's real configuration.
