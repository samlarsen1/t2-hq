#!/usr/bin/env bash
# Run one T2 unit now, exactly as its timer would, then show the outcome.
# Usage: run.sh <unit>   e.g. run.sh t2k2.service | run.sh t2d2@eu_morning.service
set -u
unit="${1:?usage: run.sh <unit>}"
[[ $unit == t2* ]] || { echo "refusing: $unit is not a T2 unit"; exit 2; }
[[ $unit == *.service ]] || unit="$unit.service"

if [ "$(systemctl --user is-active "$unit")" = "activating" ] || [ "$(systemctl --user is-active "$unit")" = "active" ]; then
  echo "$unit is already running; not starting it again."
  exit 3
fi

wd=$(systemctl --user show -p WorkingDirectory --value "$unit")
start_epoch=$(date +%s)
start_iso=$(date '+%Y-%m-%d %H:%M:%S')
echo "starting $unit at $start_iso (dir: $wd)"

# For a oneshot unit this blocks until the run finishes.
systemctl --user start "$unit"
rc=$?

echo
echo "===== result ====="
systemctl --user show -p Result -p ExecMainStatus -p ActiveState "$unit" | tr '\n' ' '
echo "(systemctl exit $rc)"

echo
echo "===== run report(s) written by this run ====="
found=0
if [ -n "$wd" ] && [ -d "$wd/var/runs" ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    found=1
    python3 -I -c '
import json, sys
d = json.load(open(sys.argv[1]))
print(sys.argv[1])
for k in ("command", "argv", "dry_run", "status", "exit_code", "duration_seconds", "summary", "errors"):
    print(f"  {k}: {d.get(k)}")
res = d.get("result")
failed = res.get("failed") if isinstance(res, dict) else None
if failed:
    print("  failed:", failed)
' "$f"
  done < <(find "$wd/var/runs" -name '*.json' -newermt "@$start_epoch" 2>/dev/null | sort)
fi
[ $found = 1 ] || echo "none (a long-running service or a crash before the report was written)"

echo
echo "===== journal (this run) ====="
journalctl --user -u "$unit" --since "$start_iso" --no-pager -o cat | tail -60
