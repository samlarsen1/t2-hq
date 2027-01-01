#!/usr/bin/env bash
# List the runnable T2 units as currently installed: the command each would run, where, and
# when its timer next fires. Reads unit files only; never reads .env files.
set -u
dir="$HOME/.config/systemd/user"

for f in "$dir"/t2*.service; do
  [ -f "$f" ] || continue
  unit=$(basename "$f")
  wd=$(grep -h '^WorkingDirectory=' "$f" | tail -1 | cut -d= -f2-)
  exec=$(grep -h '^ExecStart=' "$f" | tail -1 | cut -d= -f2-)
  env=$(grep -h '^Environment=' "$f" | cut -d= -f2- | tr '\n' ' ')
  type=$(grep -h '^Type=' "$f" | tail -1 | cut -d= -f2-)
  timeout=$(grep -h '^TimeoutStartSec=' "$f" | tail -1 | cut -d= -f2-)
  state=$(systemctl --user is-active "$unit" 2>/dev/null)
  echo "== $unit  (type=${type:-simple}, timeout=${timeout:-default}, now=$state)"
  echo "   dir:  $wd"
  echo "   run:  $exec"
  [ -n "$env" ] && echo "   env:  $env"
  if [[ $unit == *@.service ]]; then
    base=${unit%@.service}
    echo "   instances (from timers):"
    for t in "$dir"/"$base"-*.timer; do
      [ -f "$t" ] || continue
      inst=$(basename "$t" .timer); inst=${inst#"$base"-}
      next=$(systemctl --user show -p NextElapseUSecRealtime --value "$(basename "$t")" 2>/dev/null)
      echo "     $inst  -> $base@$inst.service  (next: ${next:-?})"
    done
  else
    t="$dir/${unit%.service}.timer"
    if [ -f "$t" ]; then
      echo "   next: $(systemctl --user show -p NextElapseUSecRealtime --value "$(basename "$t")" 2>/dev/null)"
    fi
  fi
done
