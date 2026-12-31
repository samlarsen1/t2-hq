"""The deploy runner, against scratch remotes and apps, with a stand-in for ``bin/t2-deploy``."""

from __future__ import annotations

import fcntl
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from conftest import write_exec
from t2hq.autodeploy import AutoDeploy, is_running, near_a_run, write_result
from t2hq.config import Settings
from t2hq.droids import DroidError, Droids
from t2hq.pulls import Pulls, PullsError
from t2hq.service import Orchestrator
from t2hq.store import Store
from t2hq.telegram import StyledText
from t2hq.versions import version_key
from test_deploy_pending import commit, estate, git
from test_service import CHAT, FakeBot

__all__ = ["estate"]  # a fixture

# Releases by tagging and deploys by checking out, like the real tool. Fails if told to.
TOOL = """#!/usr/bin/env bash
set -e
here="$(dirname "$0")"
echo "$*" >> "$here/tool.log"
if [[ -f "$here/fail-$1" ]]; then echo "tests failed" >&2; exit 1; fi
if [[ "$1" == release ]]; then
  git -C "$T2_SRC/$2" -c user.name=T -c user.email=t@example.com tag -a "$3" -m "$3"
  git -C "$T2_SRC/$2" push -q origin "refs/tags/$3"
elif [[ "$1" == config ]]; then
  git -C "$T2_APPS/t2-config" checkout -q --detach "$2"
else
  git -C "$T2_APPS/$2" fetch -q --tags origin
  git -C "$T2_APPS/$2" checkout -q --detach "$3"
fi
"""


class FakePulls(Pulls):
    paused = False
    down = False

    async def owner(self) -> str:
        return "owner"

    async def has_open_issue(self, owner: str, repo: str, label: str) -> bool:
        assert (owner, repo, label) == ("owner", "t2-hq", "factory:paused")
        if self.down:
            raise PullsError("gh failed")
        return self.paused


class FakeDroids(Droids):
    rows: list[dict[str, Any]] = []

    async def timers(self) -> list[dict[str, Any]]:
        return self.rows


class Setup:
    def __init__(self, root: Path) -> None:
        self.root = root
        write_exec(root / "bin/t2-deploy", TOOL)
        (root / "locks").mkdir()
        self.droids = FakeDroids(root / "apps", root / "state")
        self.pulls = FakePulls(self.droids)
        self.runner = self.make()

    def make(self, *apps: str) -> AutoDeploy:
        return AutoDeploy(
            self.droids,
            self.pulls,
            self.root / "state",
            apps or ("t2-hq", "t2-3po", "t2-d2"),
            tool=self.root / "bin/t2-deploy",
            lock_dir=self.root / "locks",
        )

    def calls(self) -> list[str]:
        log = self.root / "bin/tool.log"
        return log.read_text().splitlines() if log.exists() else []

    def messages(self) -> list[str]:
        paths = sorted((self.root / "state/deploys").glob("*.json"))
        return [json.loads(path.read_text())["text"] for path in paths]

    def merge(self, name: str, version: str | None, tag: str | None = None) -> None:
        commit(self.root / "work" / name, version, tag)

    def deployed(self, name: str) -> str:
        return git("describe", "--tags", cwd=self.root / "apps" / name)


@pytest.fixture
def setup(estate: Path) -> Setup:
    return Setup(estate)


async def test_a_merged_version_is_released_and_deployed_once(setup: Setup) -> None:
    (setup.root / "work/t2-3po/README.md").write_text("words")
    git("add", ".", cwd=setup.root / "work/t2-3po")
    git("commit", "-q", "-m", "words", cwd=setup.root / "work/t2-3po")
    git("push", "-q", "origin", "main", cwd=setup.root / "work/t2-3po")
    assert await setup.runner.run_once()  # a document alone releases nothing
    assert setup.calls() == [] and setup.messages() == []

    setup.merge("t2-hq", "0.2.0")
    setup.merge("t2-d2", "0.10.0")
    before = git("rev-parse", "HEAD", cwd=setup.root / "src/t2-d2")
    assert await setup.runner.run_once()
    assert await setup.runner.run_once()
    assert setup.calls() == [
        "release t2-d2 v0.10.0",
        "deploy t2-d2 v0.10.0",
        "release t2-hq v0.2.0",  # last: it restarts the orchestrator
        "deploy t2-hq v0.2.0",
    ]
    assert setup.deployed("t2-d2") == "v0.10.0"
    assert setup.messages()[0] == "🚀 t2-d2 v0.10.0 deployed (was v0.1.0)."
    assert git("rev-parse", "HEAD", cwd=setup.root / "src/t2-d2") == before


async def test_merges_are_counted_from_the_tags(setup: Setup) -> None:
    """Two pull requests that start the same series, one that says nothing, and an undone one."""
    for version, expected in (
        ("0.2.0", "v0.2.0"),
        (None, "v0.2.1"),
        ("0.2.0", "v0.2.2"),
        ("0.1.0", "v0.2.3"),
    ):
        (setup.root / "work/t2-3po/code.py").write_text(expected)
        setup.merge("t2-3po", version)
        assert await setup.runner.run_once()
        assert setup.deployed("t2-3po") == expected
    assert len(setup.calls()) == 8


async def test_an_unreadable_version_releases_nothing(setup: Setup) -> None:
    (setup.root / "work/t2-3po/VERSION").write_text("next\n")
    setup.merge("t2-3po", None)
    assert not await setup.runner.run_once()
    assert setup.calls() == []


async def test_a_rollback_by_the_operator_stays(setup: Setup) -> None:
    setup.merge("t2-3po", "0.2.0", "v0.2.0")
    await setup.runner.run_once()
    assert setup.calls() == ["deploy t2-3po v0.2.0"]
    git("checkout", "-q", "--detach", "v0.1.0", cwd=setup.root / "apps/t2-3po")
    await setup.runner.run_once()
    assert setup.deployed("t2-3po") == "v0.1.0"

    setup.merge("t2-3po", "0.2.1")
    await setup.runner.run_once()
    assert setup.deployed("t2-3po") == "v0.2.1"


async def test_a_failed_release_waits_for_main_to_change(setup: Setup) -> None:
    fail = setup.root / "bin/fail-release"
    fail.touch()
    setup.merge("t2-3po", "0.2.0")
    await setup.runner.run_once()
    await setup.runner.run_once()
    assert setup.calls() == ["release t2-3po v0.2.0"]
    [message] = setup.messages()
    assert message.startswith("❌ t2-3po v0.2.0 wasn't released, so v0.1.0 keeps running.")
    assert "tests failed" in message

    fail.unlink()
    setup.merge("t2-3po", None)
    await setup.runner.run_once()
    assert setup.deployed("t2-3po") == "v0.2.0"


async def test_a_failed_deploy_is_reported_once(setup: Setup) -> None:
    (setup.root / "bin/fail-deploy").touch()
    setup.merge("t2-3po", "0.2.0", "v0.2.0")
    await setup.runner.run_once()
    await setup.runner.run_once()
    assert setup.calls() == ["deploy t2-3po v0.2.0"]
    [message] = setup.messages()
    assert "didn't deploy" in message and "bin/t2-deploy deploy t2-3po v0.2.0" in message


def timer(
    unit: str, last: timedelta | None = None, next_: timedelta | None = None
) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "timer": unit,
        "last": (now - last).isoformat() if last else None,
        "next": (now + next_).isoformat() if next_ else None,
    }


async def test_waits_while_a_run_is_near_or_going(setup: Setup) -> None:
    setup.merge("t2-d2", "0.2.0", "v0.2.0")
    minutes = timedelta(minutes=5)
    for row in (
        timer("t2d2-us_morning.timer", next_=minutes),
        timer("t2d2-us_morning.timer", last=minutes),
    ):
        setup.droids.rows = [row]
        await setup.runner.run_once()
        assert setup.calls() == []

    hour = timedelta(hours=1)
    setup.droids.rows = [
        timer("t2d2-us_morning.timer", hour, hour),
        timer("t2k2.timer", next_=minutes),  # another droid's run doesn't matter
    ]
    with (setup.root / "locks/t2-d2.run.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        await setup.runner.run_once()
        assert setup.calls() == []
    await setup.runner.run_once()
    assert setup.calls() == ["deploy t2-d2 v0.2.0"]


async def test_does_nothing_while_paused_or_unsure(setup: Setup) -> None:
    setup.merge("t2-3po", "0.2.0")
    setup.pulls.paused = True
    assert await setup.runner.run_once()
    setup.pulls.paused, setup.pulls.down = False, True
    assert not await setup.runner.run_once()
    assert setup.calls() == []


async def test_only_the_chosen_deployed_apps(setup: Setup) -> None:
    for name in ("t2-d2", "t2-3po", "t2-r2"):
        setup.merge(name, "0.2.0", "v0.2.0")
    (setup.root / "apps/t2-r2").rename(setup.root / "elsewhere")
    await setup.make("t2-3po", "t2-r2").run_once()
    assert setup.calls() == ["deploy t2-3po v0.2.0"]


async def test_one_unreachable_repository_does_not_stop_the_others(setup: Setup) -> None:
    git("remote", "set-url", "origin", str(setup.root / "gone"), cwd=setup.root / "apps/t2-d2")
    setup.merge("t2-3po", "0.2.0", "v0.2.0")
    assert not await setup.runner.run_once()
    assert setup.calls() == ["deploy t2-3po v0.2.0"]


async def test_unknown_timers_mean_no_deploy(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken() -> list[dict[str, Any]]:
        raise DroidError("systemctl failed")

    monkeypatch.setattr(setup.droids, "timers", broken)
    setup.merge("t2-3po", "0.2.0", "v0.2.0")
    assert not await setup.runner.run_once()
    assert setup.calls() == []


async def test_the_orchestrator_passes_results_on_once(setup: Setup, tmp_path: Path) -> None:
    async def ask(question: str, history: list[Any]) -> str:
        return ""

    bot = FakeBot()
    orchestrator = Orchestrator(bot, CHAT, setup.droids, Store(tmp_path / "s.db"), ask)
    setup.merge("t2-3po", "0.2.0", "v0.2.0")
    await setup.runner.run_once()
    expected = setup.messages()
    (setup.root / "state/deploys/00-bad.json").write_text("{")
    await orchestrator.deploys_once()
    await orchestrator.deploys_once()
    assert [text for text, _ in bot.sent] == expected and len(expected) == 1

    # The Builder's messages come the same way, with the title as a link.
    links = {"A thing": "https://github.com/owner/t2-d2/pull/34"}
    write_result(setup.root / "state/deploys", "t2-d2", "t2-d2 #34: A thing", links)
    await orchestrator.deploys_once()
    message = bot.sent[-1][0]
    assert isinstance(message, StyledText) and message.links == links


def test_helpers(tmp_path: Path) -> None:
    assert version_key("v0.10.0") > version_key("v0.9.9")
    assert version_key("v0.1.0-3-gabc") == () == version_key("")
    assert not is_running(tmp_path, "t2-d2")  # never ran
    assert not near_a_run([], "t2d2", datetime.now(UTC))


def test_settings() -> None:
    def apps(value: str) -> list[str]:
        return Settings(auto_deploy=value, _env_file=None).auto_deploy_apps  # type: ignore[call-arg]

    assert apps("") == []
    assert apps("t2-3po, t2-hq") == ["t2-3po", "t2-hq"]
    with pytest.raises(ValidationError, match="t2-x"):
        apps("t2-x")


@pytest.fixture
def private(setup: Setup) -> Path:
    """t2-config, live at its first commit. Returns the checkout to push changes from."""
    root = setup.root
    git("init", "-q", "--bare", "-b", "main", str(root / "remotes/t2-config.git"), cwd=root)
    git("clone", "-q", str(root / "remotes/t2-config.git"), str(root / "work/t2-config"), cwd=root)
    work = root / "work/t2-config"
    git("checkout", "-q", "-B", "main", cwd=work)
    commit(work, None)
    git("clone", "-q", str(root / "remotes/t2-config.git"), str(root / "apps/t2-config"), cwd=root)
    return work


def push(work: Path, text: str, file: str = "notes.txt") -> str:
    (work / file).write_text(text)
    git("add", ".", cwd=work)
    git("commit", "-q", "-m", text, cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    return git("rev-parse", "HEAD", cwd=work)


async def test_a_merged_configuration_goes_live_once(setup: Setup, private: Path) -> None:
    assert await setup.runner.run_once()
    assert setup.calls() == []
    old, new = git("rev-parse", "HEAD", cwd=private), push(private, "two")
    assert await setup.runner.run_once()
    assert setup.calls() == [f"config {new}"]
    [message] = setup.messages()
    assert f"t2-config v1.0.0 is live (was {old[:7]})" in message
    assert git("ls-remote", "--tags", "origin", "v1.0.0", cwd=private)

    git("checkout", "-q", "--detach", old, cwd=setup.root / "apps/t2-config")  # going back holds
    assert await setup.runner.run_once()
    assert len(setup.calls()) == 1


async def test_a_configuration_is_counted_from_its_tags(setup: Setup, private: Path) -> None:
    for text, file, expected in (
        ("one", "notes.txt", "v1.0.0"),
        ("two", "notes.txt", "v1.0.1"),
        ("words", "README.md", "v1.0.1"),  # a document alone isn't a version
        ("1.4\n", "VERSION", "v1.4.0"),
        ("three", "notes.txt", "v1.4.1"),
    ):
        push(private, text, file)
        assert await setup.runner.run_once()
        assert git("describe", "--tags", cwd=setup.root / "apps/t2-config") == expected
    assert "(was v1.4.0)" in setup.messages()[-1]


async def test_a_refused_configuration_is_reported_once(setup: Setup, private: Path) -> None:
    (setup.root / "bin/fail-config").touch()
    push(private, "two")
    assert await setup.runner.run_once()
    assert await setup.runner.run_once()
    assert len(setup.calls()) == 1
    [message] = setup.messages()
    assert "isn't live" in message and "tests failed" in message
    assert not git("tag", cwd=setup.root / "apps/t2-config")  # it doesn't use up a version


@pytest.mark.parametrize("droid", ["t2-d2", "t2-k2", "t2-3po"])
async def test_the_configuration_waits_for_a_droids_run(
    setup: Setup, private: Path, droid: str
) -> None:
    push(private, "two")
    lock = setup.root / f"locks/{droid}.run.lock"
    with lock.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert await setup.runner.run_once()
        assert setup.calls() == []
    soon = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    prefix = {"t2-d2": "t2d2-x", "t2-k2": "t2k2", "t2-3po": "t2-3po"}[droid]
    setup.droids.rows = [{"timer": f"{prefix}.timer", "next": soon, "last": None}]
    assert await setup.runner.run_once()
    assert setup.calls() == []
    setup.droids.rows = []
    assert await setup.runner.run_once()
    assert len(setup.calls()) == 1
