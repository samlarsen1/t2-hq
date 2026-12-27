"""``bin/t2-deploy config`` and ``units``, against a scratch remote and stand-in apps."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import write_exec
from private import write_private
from test_deploy_pending import SCRIPT, git

# Checks a configuration unless told to fail; renders one timer per session in schedules.yaml.
PYTHON = """#!/usr/bin/env bash
app="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ "$1" == -P ]]; then cat >/dev/null; [[ ! -f "$app/refuse" ]]; exit; fi
[[ ! -f "$app/no-render" ]] || exit 1
printf '[Service]\\nType=oneshot\\n' > "$2/t2d2@.service"
cd "$app/${T2_CONFIG_DIR:-config}"
for name in $(sed -n 's/^  \\([a-z_]*\\):$/\\1/p' schedules.yaml); do
  echo "[Timer]" > "$2/t2d2-$name.timer"
done
"""
SERVICE = "[Service]\nWorkingDirectory=@APP_DIR@\n"


class Host:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.apps, self.units = root / "apps", root / "units"
        self.live = self.apps / "t2-config"
        self.work = write_private(root / "work")
        git("init", "-q", "-b", "main", cwd=self.work)
        git("init", "-q", "--bare", "-b", "main", str(root / "remote.git"), cwd=root)
        git("remote", "add", "origin", str(root / "remote.git"), cwd=self.work)
        self.first = self.merge()
        git("clone", "-q", str(root / "remote.git"), str(root / "src/t2-config"), cwd=root)
        write_exec(self.apps / "t2-d2/.venv/bin/python", PYTHON)
        (self.apps / "t2-d2/deploy/systemd").mkdir(parents=True)
        (self.apps / "t2-d2/deploy/systemd/render.py").touch()
        (self.apps / "t2-d2/config").mkdir()
        (self.apps / "t2-d2/config/schedules.yaml").write_text("  own_session:\n")
        write_exec(self.apps / "t2-k2/.venv/bin/python", PYTHON)
        hq = self.apps / "t2-hq"
        (hq / ".venv").mkdir(parents=True)
        for app, name, text in (
            ("t2-k2", "t2k2", SERVICE),
            ("t2-hq", "t2-hq", SERVICE + "[Install]\nWantedBy=default.target\n"),
        ):
            (self.apps / app / "deploy/systemd").mkdir(parents=True)
            (self.apps / app / f"deploy/systemd/{name}.service").write_text(text)
        self.units.mkdir()
        for name in ("t2d2@.service", "t2k2.service", "t2-hq.service"):
            (self.units / name).write_text("old")
        write_exec(root / "systemctl", '#!/usr/bin/env bash\necho "$*" >> "$0.log"\n')

    def merge(self, old: str = "", new: str = "", name: str = "schedules.yaml") -> str:
        """Change a file on the remote's main and return the commit."""
        path = self.work / name
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new, 1))
        git("add", ".", cwd=self.work)
        git("commit", "-q", "--allow-empty", "-m", "change", cwd=self.work)
        git("push", "-q", "origin", "main", cwd=self.work)
        return git("rev-parse", "HEAD", cwd=self.work)

    def run(self, *args: str, setting: str = "../t2-config") -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "T2_SRC": str(self.root / "src"),
            "T2_APPS": str(self.apps),
            "T2_UNIT_DIR": str(self.units),
            "T2_SYSTEMCTL": str(self.root / "systemctl"),
            "T2_CONFIG_DIR": setting,
            "XDG_CONFIG_HOME": str(self.root / "no-config"),
        }
        return subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def head(self) -> str:
        return git("rev-parse", "HEAD", cwd=self.live)

    def timers(self) -> set[str]:
        return {path.name for path in self.units.glob("*.timer")}

    def systemctl(self) -> list[str]:
        log = self.root / "systemctl.log"
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def test_a_merged_change_goes_live_with_its_timers(host: Host) -> None:
    result = host.run("config")
    assert result.returncode == 0, result.stderr
    assert host.head() == host.first
    before = host.timers()
    assert "t2d2-uk_midday.timer" in before
    line = 'Environment="T2_CONFIG_DIR=../t2-config"'
    for name in ("t2d2@.service", "t2k2.service", "t2-hq.service"):
        assert (host.units / name).read_text().count(line) == 1
    assert "--user restart t2-hq.service" in host.systemctl()

    # A renamed session: the old timer goes, and the unchanged service isn't restarted.
    for name in ("schedules.yaml", "strategy.yaml"):
        text = (host.work / name).read_text().replace("uk_midday", "uk_noon")
        (host.work / name).write_text(text)
    second = host.merge()
    assert host.run("config").returncode == 0
    assert host.head() == second
    assert host.timers() == before - {"t2d2-uk_midday.timer"} | {"t2d2-uk_noon.timer"}
    calls = host.systemctl()
    assert not [call for call in calls if "restart" in call]
    assert "--user disable --now t2d2-uk_midday.timer" in calls

    assert host.run("config", host.first).returncode == 0  # and back
    assert host.head() == host.first and host.timers() == before


def test_the_services_name_the_deployed_version(host: Host) -> None:
    app = host.apps / "t2-k2"
    git("init", "-q", "-b", "main", cwd=app)
    git("add", "deploy", cwd=app)
    git("commit", "-q", "-m", "first", cwd=app)
    git("tag", "-a", "v0.4.7", "-m", "v0.4.7", cwd=app)
    assert host.run("config").returncode == 0
    assert 'Environment="T2_VERSION=0.4.7"' in (host.units / "t2k2.service").read_text()
    assert "T2_VERSION" not in (host.units / "t2-hq.service").read_text()  # not a release


def test_an_invalid_change_leaves_everything_as_it_was(host: Host) -> None:
    assert host.run("config").returncode == 0
    host.systemctl()
    bad = host.merge("strategy: mild", "strategy: mlid", "stocks.yaml")
    result = host.run("config")
    assert result.returncode == 1
    assert "uses the mode 'mlid'" in result.stderr and "nothing changed" in result.stderr
    assert host.head() == host.first != bad
    assert host.systemctl() == []


@pytest.mark.parametrize("droid", ["t2-d2", "t2-k2"])
def test_a_droid_can_refuse_it(host: Host, droid: str) -> None:
    (host.apps / droid / "refuse").touch()
    result = host.run("config")
    assert result.returncode == 1 and f"{droid} can't use it" in result.stderr
    assert not (host.live / "stocks.yaml").exists()


def test_goes_back_if_the_units_cannot_be_written(host: Host) -> None:
    assert host.run("config").returncode == 0
    host.merge("uk_midday", "uk_midday")
    (host.apps / "t2-d2/no-render").touch()
    result = host.run("config")
    assert result.returncode == 1 and "is back at" in result.stderr
    assert host.head() == host.first


def test_only_merged_commits_and_unedited_checkouts(host: Host) -> None:
    assert host.run("config").returncode == 0
    git("checkout", "-q", "-b", "task/idea", cwd=host.work)
    git("commit", "-q", "--allow-empty", "-m", "idea", cwd=host.work)
    git("push", "-q", "origin", "task/idea", cwd=host.work)
    result = host.run("config", "origin/task/idea")
    assert result.returncode == 1 and "isn't merged" in result.stderr

    (host.live / "stocks.yaml").write_text("mine")
    result = host.run("config")
    assert result.returncode == 1 and "local changes" in result.stderr
    assert (host.live / "stocks.yaml").read_text() == "mine"


def test_without_the_setting_the_droids_keep_their_own_files(host: Host) -> None:
    result = host.run("config", setting="")
    assert result.returncode == 0 and "don't use it yet" in result.stdout
    assert host.timers() == {"t2d2-own_session.timer"}
    assert "T2_CONFIG_DIR" not in "".join(p.read_text() for p in host.units.iterdir())


def test_a_wrong_setting_changes_nothing(host: Host) -> None:
    for setting in ("../nowhere", 'a"b', "~/t2-config"):
        result = host.run("units", setting=setting)
        assert result.returncode == 1 and "T2_CONFIG_DIR" in result.stderr
    assert (host.units / "t2k2.service").read_text() == "old"
    assert host.systemctl() == []


def test_no_env_file_is_opened(host: Host) -> None:
    """Reading one of these pipes would hang, and writing to one would replace it or hang."""
    pipes = [host.apps / name / ".env" for name in ("t2-d2", "t2-k2", "t2-hq")]
    for pipe in pipes:
        os.mkfifo(pipe)
    assert host.run("config").returncode == 0
    assert all(pipe.is_fifo() for pipe in pipes)
