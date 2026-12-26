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
| `stocks.yaml` | yes | Yahoo symbols only | yes | yes |
| `schedules.yaml` | yes | | yes | yes |
| `strategy.yaml` | `buy` | `sell` | yes | yes |
| `thesis.md` | | | yes | |

`t2-bb8`, `t2-r2` and `t2-core` read none of them.

**`buy` and `sell` share nothing**, even where names look alike. `t2-d2` and `t2-k2` smooth the RSI
differently, so the same prices give different numbers, and they count an order's age differently.
One shared value would look tidy and mean two things.

**Keep the four mode names** (`deep_value`, `mild`, `moderate`, `aggressive`): `t2-3po` knows them by
name. Their numbers are yours to change.

## One setting: `T2_CONFIG_DIR`

Each app that reads the files finds them through one line in its own `.env`:

```bash
T2_CONFIG_DIR=../t2-config
```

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
   `gh repo view <you>/t2-config --json visibility`.
2. Clone it beside the other T2 repositories.
3. Copy the examples into it, without `.example` in their names. From the folder holding them all:

   ```bash
   for file in stocks.yaml schedules.yaml strategy.yaml thesis.md; do
     cp -n "t2-hq/examples/${file%.*}.example.${file##*.}" "t2-config/$file"
   done
   ```

4. Replace the made-up stocks, times, numbers and thesis with your own. Add the next year's market
   holidays to `schedules.yaml`.
5. Check the files. From `t2-hq`:

   ```bash
   uv run t2-hq check-config ../t2-config
   ```

   It lists everything to fix, including an example you copied and didn't fill in.
6. Commit and push. Protect `main` if your GitHub plan offers that for private repositories.
7. Add `T2_CONFIG_DIR=../t2-config` to the `.env` of `t2-d2`, `t2-k2`, `t2-3po` and `t2-hq`.
8. Do a dry run of `t2-d2` and `t2-k2`, and confirm that each names your folder, not the examples.
9. Only then allow real orders.

## Changing it

Make each change on a branch, run `check-config`, and merge a pull request, so there is a reason and a
way back. An accepted `t2-3po` suggestion will arrive as a pull request there too. You always do the
merging: nothing in T2 merges a change to `t2-config`.

To go back, revert the merge and check the files again.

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
