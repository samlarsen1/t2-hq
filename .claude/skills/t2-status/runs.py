"""Summarise each deployed droid's run reports (var/runs/*.json, t2.run-report/1)."""

import collections
import datetime as dt
import json
import pathlib
import sys

apps, days = pathlib.Path(sys.argv[1]), int(sys.argv[2])
cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)  # noqa: UP017 - any python3


def load(f: pathlib.Path) -> dict:
    try:
        d = json.loads(f.read_text())
        d["_start"] = dt.datetime.fromisoformat(d["started_at"])
        return d
    except Exception as e:  # noqa: BLE001
        return {"_start": None, "_err": str(e), "_file": f.name}


def show(d: dict) -> None:
    if d.get("_start") is None:
        print(f"  {d['_file']}: unreadable ({d['_err']})")
        return
    res = d.get("result") if isinstance(d.get("result"), dict) else {}
    print(
        f"  {d['_start']:%Y-%m-%d %H:%M}Z {' '.join(d.get('argv', []))} -> {d.get('status')} "
        f"(exit {d.get('exit_code')}, {d.get('duration_seconds')}s): {d.get('summary')}"
    )
    if res.get("failed"):
        print(f"      failed: {res['failed']}")
    if d.get("errors"):
        print(f"      errors: {d['errors'][:5]}")


for droid in sorted(p for p in apps.iterdir() if p.is_dir() and not p.name.startswith(".")):
    runs = [load(f) for f in sorted((droid / "var" / "runs").glob("*.json"), reverse=True)]
    recent = [d for d in runs if d["_start"] and d["_start"] >= cutoff]
    counts = collections.Counter(d.get("status") for d in recent)
    print(f"\n-- {droid.name}: {len(runs)} reports total; in window: {dict(counts) or 'none'}")
    if not runs:
        continue
    latest: dict = {}
    for d in runs:
        latest.setdefault(d.get("command"), d)
    print(" latest per command:")
    for d in latest.values():
        show(d)
    bad = [d for d in recent if d.get("status") not in ("ok", "skipped")]
    if bad:
        print(" not ok in window:")
        for d in bad:
            show(d)
    traded = [
        d for d in recent
        if "trades placed" in str(d.get("summary"))
        and " 0 trades placed" not in str(d.get("summary"))
    ]
    if traded:
        print(" runs that traded in window:")
        for d in traded:
            show(d)
