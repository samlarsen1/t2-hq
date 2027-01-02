"""Telling the operator about pull requests that are ready to review."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from t2hq.builder import update_key
from t2hq.droids import DroidError, Droids, ProcessResult
from t2hq.finder import Private, log_problems
from t2hq.policy import REPOS
from t2hq.pulls import Pulls, PullsError, checks_passed, is_ready
from t2hq.service import Orchestrator
from t2hq.store import Store
from t2hq.telegram import StyledText, TelegramError
from test_service import CHAT, FakeBot

PASSED = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}
RUNNING = {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""}


def pull(number: int = 34, **changes: Any) -> dict[str, Any]:
    return {
        "number": number,
        "title": "Add a thing",
        "url": f"https://github.com/owner/t2-d2/pull/{number}",
        "isDraft": False,
        "isCrossRepository": False,
        "mergeable": "MERGEABLE",
        "headRefOid": "aaa",
        "headRefName": "feature/a-thing",
        "author": {"login": "owner"},
        "statusCheckRollup": [PASSED],
        **changes,
    }


class GitHub:
    """Stands in for git and gh: ``pulls`` by repository, and ``down`` repositories fail."""

    def __init__(self) -> None:
        self.pulls: dict[str, list[dict[str, Any]]] = {}
        self.down: set[str] = set()
        self.calls: list[list[str]] = []
        self.tokens: set[str | None] = set()

    async def run(
        self, argv: Sequence[str], cwd: Path, env: dict[str, str], timeout: float
    ) -> ProcessResult:
        self.calls.append(list(argv))
        if argv[0] == "git":
            return ProcessResult(0, "git@github.com:owner/t2-d2.git\n", "")
        self.tokens.add(env.get("GH_TOKEN"))
        owner, repo = argv[argv.index("-R") + 1].split("/")
        assert owner == "owner"
        if repo in self.down:
            return ProcessResult(1, "", "HTTP 502")
        return ProcessResult(0, json.dumps(self.pulls.get(repo, [])), "")


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def watcher(droids: Droids, tmp_path: Path, github: GitHub) -> tuple[Orchestrator, FakeBot]:
    async def ask(question: str, history: list[Any]) -> str:
        return ""

    bot = FakeBot()
    pulls = Pulls(droids, "token", runner=github.run)
    store = Store(tmp_path / "state.db")
    return Orchestrator(bot, CHAT, droids, store, ask, pulls=pulls), bot


def test_checks_passed() -> None:
    skipped = {"conclusion": "SKIPPED"}
    assert checks_passed([PASSED, skipped, {"conclusion": "NEUTRAL"}, {"state": "SUCCESS"}])
    assert not checks_passed([])  # CI hasn't started
    for bad in (RUNNING, {"conclusion": "FAILURE"}, {"state": "PENDING"}, {}):
        assert not checks_passed([PASSED, bad])


def test_drafts_forks_and_conflicts_are_not_ready() -> None:
    assert is_ready(pull())
    assert not is_ready(pull(isDraft=True))
    assert not is_ready(pull(isCrossRepository=True))
    assert not is_ready(pull(mergeable="CONFLICTING"))
    assert not is_ready(pull(statusCheckRollup=None))


async def test_announces_each_version_once(
    watcher: tuple[Orchestrator, FakeBot], github: GitHub
) -> None:
    orchestrator, bot = watcher
    github.pulls["t2-d2"] = [pull(30)]
    await orchestrator.pulls_once()
    assert bot.sent == []  # already there on the first look

    github.pulls["t2-d2"] = [pull(34, statusCheckRollup=[RUNNING]), pull(30)]
    await orchestrator.pulls_once()
    assert bot.sent == []

    github.pulls["t2-d2"] = [pull(34, title="Add\na thing"), pull(30)]
    await orchestrator.pulls_once()
    await orchestrator.pulls_once()
    [(text, buttons)] = bot.sent
    url = "https://github.com/owner/t2-d2/pull/34"
    assert text == "🟢 t2-d2 #34 is ready to review: Add a thing"
    assert isinstance(text, StyledText) and text.links == {"Add a thing": url}
    assert buttons is None  # the title is the link

    github.pulls["t2-d2"] = [pull(34, headRefOid="bbb")]
    await orchestrator.pulls_once()
    assert len(bot.sent) == 2
    assert github.tokens == {"token"}


async def test_one_that_merges_itself_is_only_announced_if_it_does_not(
    watcher: tuple[Orchestrator, FakeBot], github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    orchestrator, bot = watcher
    orchestrator.patch_repos = frozenset({"t2-r2"})
    path = orchestrator.droids.state_dir / "builder/state.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    def builder(told: list[str], **entry: Any) -> None:
        own = {"repo": "t2-r2", "number": 5, "head": "aaa", "itself": True, **entry}
        path.write_text(json.dumps({"pulls": [own], "told": told}))

    builder([])
    await orchestrator.pulls_once()
    update = {
        "headRefName": "dependabot/github_actions/some/action-1.3.0",
        "author": {"login": "app/dependabot"},
    }
    github.pulls["t2-r2"] = [pull(5), pull(6, **update)]
    github.pulls["t2-d2"] = [pull(7, **update)]  # never merges itself
    await orchestrator.pulls_once()
    assert [text[:12] for text, _ in bot.sent] == ["🟢 t2-d2 #7 i"]

    # Handed over by the Builder: the operator's straight away.
    builder([update_key("t2-r2", 6, "aaa")], yours=True)
    await orchestrator.pulls_once()
    assert [text[:12] for text, _ in bot.sent[1:]] == ["🟢 t2-r2 #5 i", "🟢 t2-r2 #6 i"]

    # Held back, and then nothing merged it.
    builder([], number=8)
    github.pulls["t2-r2"] = [pull(8)]
    await orchestrator.pulls_once()
    await orchestrator.pulls_once()
    assert len(bot.sent) == 3
    monkeypatch.setattr("t2hq.service.MERGE_WAIT", timedelta(0))
    await orchestrator.pulls_once()
    await orchestrator.pulls_once()
    assert len(bot.sent) == 4


async def test_only_lists_pull_requests(
    watcher: tuple[Orchestrator, FakeBot], github: GitHub
) -> None:
    await watcher[0].pulls_once()
    assert all(argv[1:3] == ["pr", "list"] for argv in github.calls if argv[0] == "gh")
    assert len(github.calls) == 1 + len(REPOS)


async def test_a_failing_repository_does_not_stop_the_others(
    watcher: tuple[Orchestrator, FakeBot], github: GitHub
) -> None:
    orchestrator, bot = watcher
    github.down = {"t2-hq"}
    await orchestrator.pulls_once()
    github.pulls["t2-d2"] = [pull()]
    github.pulls["t2-hq"] = [pull(17)]
    github.down = set()
    await orchestrator.pulls_once()  # t2-hq's first successful look, so #17 isn't announced
    assert [text.split(" is")[0] for text, _ in bot.sent] == ["🟢 t2-d2 #34"]


async def test_an_unsent_message_is_tried_again(
    watcher: tuple[Orchestrator, FakeBot], github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    orchestrator, bot = watcher
    await orchestrator.pulls_once()
    github.pulls["t2-d2"] = [pull()]

    async def broken(*_: Any) -> int:
        raise TelegramError("sendMessage: ConnectError")

    with monkeypatch.context() as patch:
        patch.setattr(bot, "send", broken)
        with pytest.raises(TelegramError):
            await orchestrator.pulls_once()
    await orchestrator.pulls_once()
    assert len(bot.sent) == 1


async def test_errors_from_gh(droids: Droids) -> None:
    async def missing(*_: Any) -> ProcessResult:
        raise FileNotFoundError("gh")

    async def slow(*_: Any) -> ProcessResult:
        raise DroidError("gh timed out")

    async def garbled(*_: Any) -> ProcessResult:
        return ProcessResult(0, "[{}]", "")

    for runner in (missing, slow, garbled):
        with pytest.raises(PullsError):
            await Pulls(droids, runner=runner).ready("owner", "t2-d2")


async def test_a_timeout_is_reported_as_one(droids: Droids) -> None:
    async def slow(*_: Any) -> ProcessResult:
        raise DroidError("gh timed out after 60s")

    with pytest.raises(PullsError) as caught:
        await Pulls(droids, runner=slow).ready("owner", "t2-d2")
    assert str(caught.value) == "gh timed out after 60s"

    # So the Finder leaves out a one-off, and still sees one that keeps happening.
    line = f"WARNING t2hq.service pulls_failed repo=t2-d2 error={caught.value}"
    assert log_problems([line] * 2, "t2-hq", Private([])) == []
    assert [item.count for item in log_problems([line] * 3, "t2-hq", Private([]))] == [3]


@pytest.mark.parametrize(
    ("stderr", "reason"),
    [
        (
            'Unknown JSON field: "stateReason"\nAvailable fields:\n  assignees\n  url\n',
            'Unknown JSON field: "stateReason"',
        ),
        ("Warning: 1 uncommitted change\n\ncreate failed\n", "create failed"),
        ("Warning: something odd\n", "Warning: something odd"),
        ("gh: Not Found (HTTP 404)\n", "gh: Not Found (HTTP 404)"),
        ("", ""),
    ],
)
async def test_a_gh_error_gives_the_line_that_says_why(
    droids: Droids, stderr: str, reason: str
) -> None:
    async def failing(*_: Any) -> ProcessResult:
        return ProcessResult(1, "", stderr)

    with pytest.raises(PullsError) as caught:
        await Pulls(droids, runner=failing).gh_cmd("issue", "list")
    assert str(caught.value) == f"gh failed: {reason}"
