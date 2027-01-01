---
name: t2-status
description: Overall health report for the T2 Trading212 droids (t2-d2, t2-k2, t2-bb8, t2-3po, t2-r2, t2-hq) - last runs, failures and their causes, missed timer runs, machine downtime, and what runs next. Use when the user asks about the status/health of their bots or droids, why they haven't run, or what failed. Read-only.
argument-hint: "[days, default 7]"
allowed-tools: Bash(~/.claude/skills/t2-status/collect.sh*), Bash(journalctl --user*), Bash(systemctl --user status*), Bash(systemctl --user list-timers*), Bash(systemctl --user cat*)
---

# T2 status report

Read-only. Never start, restart, enable or edit units, never run a droid, and never read `.env` files.

## 1. Collect

Run the collector once (the argument is the look-back window in days, default 7):

```bash
~/.claude/skills/t2-status/collect.sh $ARGUMENTS
```

It prints, in sections: now, recent boots, `t2-deploy status`, timers (NEXT/LAST), each timer's
`Persistent=` and `OnCalendar=`, failed units, `t2-hq.service` state, per-droid run report
summaries (latest per command, every non-ok run in the window, runs that traded), and the
deduplicated journal errors and warnings in the window.

Dig further with `journalctl --user -u <unit> --since ... --until ...` only when a failure's
cause isn't clear from that output.

## 2. Work out

- **Downtime:** compare the boot list. A gap between one boot's last entry and the next boot's
  first entry means the machine was off. Timers can't fire then.
- **Missed runs:** for each timer, compare its `OnCalendar=` with its last run. If a scheduled
  time fell inside a downtime gap and the timer has `Persistent=false`, that run was skipped and
  won't catch up. If the timer has `Persistent=true`, it catches up shortly after boot, so say
  when. For t2-d2's trading sessions, skipping missed runs is intended. For weekly jobs such as
  t2-k2, two or more missed runs in a row are worth flagging.
- **Failures:** for each non-ok run report, give the cause in plain words, taken from the
  journal. Common causes:
  - Gemini `429 RESOURCE_EXHAUSTED`: the free-tier quota (20 requests/model/day).
  - Gemini `503 UNAVAILABLE`: Google is overloaded. This is transient and not our bug.
  - `ReadTimeout` / `ConnectError`: network trouble.
  - `All models from FallbackModel failed`: every model in the chain failed. The fix to suggest
    is the Ollama fallback (`OLLAMA_FALLBACK=true`).
  - Exit code 2 (`config_error`): configuration or usage problem. Retrying won't help.
  - Exit code 3 (`skipped`): not a failure.
- **Noise vs signal:** t2-hq `telegram_poll_failed` warnings are network blips while the service
  keeps running. Mention them in one line, and only escalate if t2-hq is not active.
- **Not deployed / no runs yet:** state it, don't treat it as a failure.

## 3. Report

Keep it short and scannable, in this order:

1. **One line on the headline:** for example "Machine was off Nov 24 19:56 → Nov 26 19:24; that's
   the gap", or "All healthy".
2. **Table:** droid | version | last run (date, command) | state (✅ ok / ⚠️ attention /
   ❌ failed / — not deployed) with a short note. Include the next scheduled run where useful,
   and any trades placed in the window (t2-d2 amounts, t2-k2 sells).
3. **Failures:** one short paragraph per distinct cause, not per stock or per run. Say whether
   it's our bug or external, and whether it has recovered since.
4. **Smaller notes:** one bullet each.
5. **One question at most**, offering the most useful next action (for example: catch up a
   missed run, or switch a timer to `Persistent=true`). Don't do it without a yes.

Use absolute dates and times (GMT, as the journal shows them), not "2 days ago" alone.
