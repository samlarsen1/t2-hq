"""A change suggested by a daily review: a pull request of its own, and the operator's answer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import ADVICE
from t2hq import service
from t2hq.droids import Droids
from t2hq.prs import PullRequest, PullRequestError
from t2hq.service import Orchestrator
from t2hq.store import Store
from test_service import CHAT, FakeBot, setup

__all__ = ["setup"]  # fixture

URL = "https://github.com/owner/t2-config/pull/31"
Setup = tuple[Orchestrator, FakeBot, list[str]]


class FakePulls:
    """Opens pull requests, remembers which are open, and can fail a number of times."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.opened: list[str] = []
        self.answer = "OPEN"

    async def open(self, suggestion_id: str, daily: bool = False) -> PullRequest:
        assert daily
        if self.failures:
            self.failures -= 1
            raise PullRequestError("gh pr failed")
        created = suggestion_id not in self.opened
        self.opened.append(suggestion_id)
        return PullRequest(URL, created=created, title="Move TSLA from moderate to mild")

    async def state(self, url: str) -> str:
        assert url == URL
        return self.answer


def _review(apps: Path, day: int) -> None:
    run: dict[str, Any] = {**ADVICE, "source": "review", "dropped": [], "no_change": ""}
    path = apps / f"t2-3po/var/suggestions/2026-11-{day}_advice.json"
    path.write_text(json.dumps(run))


def _calls(apps: Path) -> str:
    log = apps / "t2-3po/.venv/bin/calls.log"
    return log.read_text() if log.exists() else ""


@pytest.fixture
def started(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> Setup:
    monkeypatch.setattr(service, "ANSWER_SECONDS", 0)
    setup[0].seed_watch()
    return setup


async def test_a_daily_suggestion_is_one_message_with_a_link(started: Setup, apps: Path) -> None:
    orchestrator, bot, _ = started
    pulls = FakePulls()
    orchestrator.pull_requests = pulls  # type: ignore[assignment]
    _review(apps, 22)
    await orchestrator.watch_once()
    await orchestrator.watch_once()

    [(text, buttons)] = bot.sent
    assert text == "🟢 t2-config #31 is ready to review: Move TSLA from moderate to mild"
    assert buttons is None and text.links == {  # type: ignore[attr-defined]
        "Move TSLA from moderate to mild": URL
    }
    assert "accept" not in _calls(apps)  # opening it isn't the operator's answer

    # Suggested again while it is still open: nothing more to say
    _review(apps, 23)
    await orchestrator.watch_once()
    assert len(bot.sent) == 1


@pytest.mark.parametrize(
    ("state", "recorded"),
    [
        ("MERGED", f"accept e3a79f4f --note merged {URL}"),
        ("CLOSED", f"reject e3a79f4f --note closed {URL}"),
    ],
)
async def test_merging_accepts_and_closing_rejects(
    started: Setup, apps: Path, state: str, recorded: str
) -> None:
    orchestrator, bot, _ = started
    pulls = FakePulls()
    orchestrator.pull_requests = pulls  # type: ignore[assignment]
    _review(apps, 22)
    await orchestrator.watch_once()
    assert "e3a79f4f" not in _calls(apps)

    pulls.answer = state
    await orchestrator.watch_once()
    await orchestrator.watch_once()
    assert _calls(apps).count(recorded) == 1  # once, and with no message
    assert len(bot.sent) == 1


async def test_it_is_tried_again_and_then_falls_back_to_the_buttons(
    started: Setup, apps: Path
) -> None:
    orchestrator, bot, _ = started
    orchestrator.pull_requests = FakePulls(failures=2)  # type: ignore[assignment]
    _review(apps, 22)
    for _ in range(3):
        await orchestrator.watch_once()
    assert [text[:2] for text, _ in bot.sent] == ["🟢 "]

    orchestrator.pull_requests = FakePulls(failures=99)  # type: ignore[assignment]
    _review(apps, 24)
    for _ in range(service.OPEN_TRIES + 2):
        await orchestrator.watch_once()
    text, buttons = bot.sent[-1]
    assert len(bot.sent) == 2
    assert text.startswith("⚠️ Couldn't open a pull request for this: gh pr failed")
    assert "Move TSLA from moderate to mild" in text
    assert buttons is not None and buttons[0] == [("📝 Open PR", "pr:e3a79f4f")]


async def test_what_is_waiting_survives_a_restart(
    started: Setup, apps: Path, droids: Droids, tmp_path: Path
) -> None:
    orchestrator, bot, _ = started
    pulls = FakePulls()
    orchestrator.pull_requests = pulls  # type: ignore[assignment]
    _review(apps, 22)
    await orchestrator.watch_once()

    pulls.answer = "MERGED"
    again = Orchestrator(
        bot,
        CHAT,
        droids,
        Store(tmp_path / "state.db"),
        orchestrator.ask,
        pull_requests=pulls,  # type: ignore[arg-type]
    )
    await again.watch_once()
    assert f"accept e3a79f4f --note merged {URL}" in _calls(apps)
