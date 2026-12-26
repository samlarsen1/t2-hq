# 002: Personal configuration lives in one private folder, found by one setting

2026-12-26, [#41](https://github.com/samlarsen1/t2-hq/issues/41)

## Context
Stocks, schedules, strategy and thesis are in the public repositories. A personal choice can't be
changed without publishing it, and nobody else can use the droids without first removing it.

## Options
1. **Leave it.** Simple, but every change is public.
2. **Make the droid repositories private.** Little work, but the code can't be shared.
3. **Git-ignored files in each droid.** Private, but with no history, review or pull requests.
4. **One private repository, `t2-config`,** with examples in the public ones.

## Decision
Option 4: four flat files, `stocks.yaml`, `schedules.yaml`, `strategy.yaml` and `thesis.md`. The format
is in `src/t2hq/tradeconfig.py` and the guide in [`examples/`](../../examples/README.md).

- **One setting, `T2_CONFIG_DIR`,** relative to the app's own folder, so a timer and a shell agree and
  the same line works in development and deployed. If it is set and wrong, the app stops.
- **Deployed, the setting is in `deploy.conf`, not in each `.env`.** One line switches every app together,
  and a deploy never opens a `.env` file.
- **Not set means the examples, and no real orders.** A new clone works, and can't trade by accident.
  A `t2-config` next door is mentioned, never picked up by itself.
- **`strategy.yaml` has `buy` and `sell`, and no shared section.** The settings that look shared aren't:
  `t2-d2` smooths the RSI with a span and `t2-k2` with Wilder's method, and only `t2-k2` allows an hour's
  grace on an order's age. Making them agree would change what is traded.
- **Three unused `t2-d2` settings are left out:** `rsi_period`, `sma_short` and `sma_long`. No code reads
  them, so removing them changes nothing.
- **The checks are strict.** Unknown names, repeated keys, and dates without quotes are refused, because
  YAML or a droid would otherwise accept them and quietly do something else.

## Consequences
There is one more repository to deploy, and each app carries copies that `bin/t2-config check` compares.
This hides later changes only: earlier settings stay in the public Git history.

`t2-3po` has the four mode names in its code, so they can't be renamed yet. Revisit a shared section if
the two droids ever calculate something in the same way.
