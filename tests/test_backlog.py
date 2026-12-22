"""The backlog's labels and issue form agree with each other and with the repositories."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import yaml

from conftest import write_exec

ROOT = Path(__file__).parent.parent
REPOS = {"t2-hq", "t2-d2", "t2-k2", "t2-bb8", "t2-3po", "t2-r2", "t2-core"}


def test_labels_and_form() -> None:
    labels = json.loads((ROOT / ".github/labels.json").read_text())
    names = [label["name"] for label in labels]
    assert len(names) == len(set(names))
    assert {name[5:] for name in names if name.startswith("repo:")} == REPOS
    for label in labels:
        assert re.fullmatch(r"[0-9a-f]{6}", label["color"])
        assert 0 < len(label["description"]) <= 100  # GitHub's limit

    form = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/idea.yml").read_text())
    assert set(form["labels"]) <= set(names)
    fields = {item["id"]: item["attributes"] for item in form["body"] if "id" in item}
    assert set(fields["repos"]["options"]) == REPOS


def test_labels_are_only_set_with_apply(tmp_path: Path) -> None:
    log = tmp_path / "gh.log"
    gh = tmp_path / "gh"
    write_exec(gh, f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> '{log}'\n")
    env = {**os.environ, "GH_PATH": str(gh)}
    script = str(ROOT / "bin/t2-labels")

    shown = subprocess.run([script], env=env, check=True, capture_output=True, text=True).stdout
    assert "risk:trading: Touches order code" in shown and not log.exists()

    subprocess.run([script, "apply"], env=env, check=True, capture_output=True)
    calls = log.read_text().splitlines()
    assert len(calls) == len(json.loads((ROOT / ".github/labels.json").read_text()))
    assert calls[0].startswith("label create idea --color c5def5 --description Proposed")

    assert subprocess.run([script, "delete"], env=env, capture_output=True).returncode == 2
