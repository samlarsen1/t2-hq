#!/usr/bin/env bash
# Gather everything needed for a T2 droid status report, read-only, in one pass.
# Usage: collect.sh [days]   (default window: 7 days). Never reads .env files.
set -u

conf="$HOME/.config/t2/deploy.conf"
[ -f "$conf" ] && . "$conf"
[ -n "${T2_APPS:-}" ] || { echo "set T2_APPS in $conf (see docs/new-machine.md)" >&2; exit 2; }
# This skill lives in the t2-hq checkout, usually reached through a link in ~/.claude/skills.
here="$(dirname "$(readlink -f "$0")")"
deploy="$(readlink -f "$here/../../../bin/t2-deploy")"
DAYS="${1:-7}"
since="$(date -d "-$DAYS days" '+%Y-%m-%d %H:%M')"

section() { printf '\n===== %s =====\n' "$1"; }

section "now"
date '+%Y-%m-%d %H:%M %Z (%a)'
echo "T2_APPS=$T2_APPS  window=last $DAYS days (since $since)"

section "boots (gap between one boot's last entry and the next boot's first = machine off)"
journalctl --user --list-boots --no-pager 2>/dev/null | tail -5

section "t2-deploy status"
if [ -x "$deploy" ]; then
  T2_APPS="$T2_APPS" "$deploy" status 2>&1
else
  echo "t2-deploy not found: link this skill from a t2-hq checkout"
fi

section "timers"
systemctl --user list-timers --all --no-pager 2>/dev/null | grep -E 'NEXT|t2'

section "timer Persistent= and schedule"
for f in "$HOME"/.config/systemd/user/*t2*.timer; do
  [ -f "$f" ] || continue
  p=$(grep -h '^Persistent=' "$f" | tail -1)
  c=$(grep -h '^OnCalendar=' "$f" | tr '\n' ' ')
  printf '%-34s %-18s %s\n' "$(basename "$f")" "${p:-Persistent=(unset)}" "$c"
done

section "failed units"
systemctl --user --failed --no-pager --plain 2>/dev/null | grep -i t2 || echo "none"

section "long-running services"
for s in t2-hq.service; do
  printf '%s: %s since %s\n' "$s" "$(systemctl --user is-active "$s" 2>/dev/null)" \
    "$(systemctl --user show -p ActiveEnterTimestamp --value "$s" 2>/dev/null)"
done

section "run reports"
python3 -I "$here/runs.py" "$T2_APPS" "$DAYS"

section "journal errors/warnings in window (deduplicated: count, first .. last, message)"
journalctl --user --since "$since" --no-pager -o short-iso \
  -u 't2*' -u 't2d2*' -u 't2k2*' -u 't2bb8*' 2>/dev/null \
  | grep -E 'ERROR|WARNING|FAILURE|Failed|Traceback|429|503|RESOURCE_EXHAUSTED|UNAVAILABLE' \
  | sed -E 's/^([0-9T:-]+)[^ ]* [^ ]+ ([^[]+)\[[0-9]+\]: /\1 \2: /' \
  | sed -E 's/(stock|symbol)=[^ ]+/\1=*/; s/(status_code: [0-9]+, model_name: [^,]+).*/\1/; s/(raised [A-Za-z]+: [0-9]+ [A-Z_]+).*/\1/; s/in [0-9.]+ seconds/in N seconds/' \
  | cut -c1-200 \
  | awk '{key=$0; sub(/^[^ ]+ /,"",key); if (!(key in seen)) {seen[key]=1; order[++n]=key; first[key]=$1} count[key]++; last[key]=$1}
         END {for (i=1;i<=n;i++){k=order[i]; printf "%4dx  %s .. %s  %s\n", count[k], substr(first[k],1,16), substr(last[k],1,16), k}}' \
  | tail -40
