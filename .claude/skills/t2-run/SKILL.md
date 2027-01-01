---
name: t2-run
description: Run one deployed T2 droid now, in its app folder, exactly as its systemd timer would (the unit's current command, environment and .env). Usage /t2-run <droid> [session|advise], e.g. /t2-run k2, /t2-run d2 eu_morning, /t2-run 3po advise.
argument-hint: "<droid> [session|advise]"
disable-model-invocation: true
allowed-tools: Bash(~/.claude/skills/t2-run/units.sh*), Bash(~/.claude/skills/t2-run/run.sh*), Bash(journalctl --user*), Bash(systemctl --user status*), Bash(systemctl --user cat*)
---

# Run a T2 droid now

Arguments: `$ARGUMENTS`

The run goes through the droid's own systemd unit (`systemctl --user start <unit>`), so it uses
whatever is installed at the time: the deployed version in `$T2_APPS/<droid>`, the unit's
`WorkingDirectory`, `ExecStart` and `Environment=`, and the droid's own `.env`. Never pass
extra flags, edit units or override settings. Never read, print or edit `.env` files.

## 1. Resolve the unit

Run `~/.claude/skills/t2-run/units.sh`. It lists every installed T2 unit with its directory,
command, environment, current state and next timer run. Match the argument to one unit:

| Argument | Unit |
|---|---|
| `d2 <session>` / `t2-d2 <session>` | `t2d2@<session>.service`. The session must be one of the listed instances; if missing or unknown, ask which, listing them |
| `k2` | `t2k2.service` |
| `bb8` | `t2bb8.service` |
| `3po` / `3po review` | `t2-3po.service` |
| `3po advise` | `t2-3po-advise.service` |
| `r2` | `t2r2.service` (or whichever `t2r2*` unit is listed), if deployed |
| `hq` | `t2-hq.service`, which is long-running: see below |

If the droid isn't deployed (no unit), say so and stop. If the unit shows `now=active` or
`activating`, it's already running: say so and stop. `run.sh` refuses this too.

## 2. Check whether it can trade, and confirm

Tell the user, in two or three lines, the exact command, directory and environment from
`units.sh`. Then:

- **t2-d2:** places **real buy orders** unless `DRY_RUN=true` in its `.env`. Don't read `.env`.
  Instead, report the `dry_run` field of its newest run report in
  `$T2_APPS/t2-d2/var/runs/` as the likely mode ("last run: dry_run=False → live").
  **Ask for explicit confirmation before running**, naming the session and the live/dry mode.
- **t2-k2:** places **real sell orders** only if the unit's `T2K2_ARGS` contains `--execute`.
  If it does, ask for explicit confirmation. If not, it's a dry run: say so and go ahead.
- **t2-bb8, t2-3po, t2-r2:** read-only on Trading212, so go ahead. Mention that a t2-3po run
  spends Gemini free-tier quota (20 requests/model/day), which is shared with the next scheduled
  run.
- **t2-hq:** a long-running service. "Running" it means `systemctl --user restart t2-hq.service`.
  Ask first, and use that instead of `run.sh`.

A request to run a trading droid counts as confirmation only if it already names the session and
says live is fine. Otherwise ask with AskUserQuestion, with "Run it" and "Cancel" options.

## 3. Run

```bash
~/.claude/skills/t2-run/run.sh <unit>
```

It blocks until a oneshot unit finishes. Unit timeouts go up to 45 minutes (t2-3po), so run it
with `run_in_background: true` for t2-3po. Run other droids in the foreground with a 10-minute
timeout.

## 4. Report

From `run.sh`'s output, give:
- the outcome: status and exit code (0 ok, 1 failed, 2 config error, 3 skipped), and duration
- the run report's summary line, and `dry_run`
- for t2-d2 and t2-k2, the orders placed or simulated
- on failure, the cause in one or two lines from the journal (for example Gemini 429/503,
  a network timeout or a config error), and whether retrying makes sense

Keep it short. Don't re-run on failure without asking.
