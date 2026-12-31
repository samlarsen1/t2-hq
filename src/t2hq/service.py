"""The long-running orchestrator: answers the operator on Telegram and watches the droids."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from pydantic_ai.messages import ModelMessage

from .builder import read_state, update_key
from .digest import (
    ACCEPT,
    OPEN_PR,
    advice_messages,
    failure_alert,
    holdings_messages,
    parse_callback,
    review_messages,
)
from .droids import DROIDS, SUGGESTION_ID, DroidError, Droids
from .policy import REPOS
from .prs import PullRequestError, PullRequests
from .pulls import Pulls, PullsError, ReadyPull, ready_message
from .store import Store
from .telegram import Buttons, StyledText, TelegramError, Update

logger = logging.getLogger(__name__)

# The longest wait between failed polls, in seconds. It starts at 1 and doubles.
MAX_POLL_BACKOFF = 60.0
PULL_REQUEST_URL = re.compile(r"^https://github\.com/[\w.-]+/([\w.-]+)/pull/(\d+)$")
FAILED = frozenset({"failed", "config_error"})
HELP = """\
T2-HQ watches the droids and answers questions about them. It can read and dry-run, never trade.

/status  versions, last runs and next timers
/advice  open t2-3po suggestions
/reset   forget this conversation
Anything else is a question, for example "what did d2 do today?" or "dry-run k2"."""

# The Builder looks every 20 minutes, but not while it is building something.
MERGE_WAIT = timedelta(hours=2)
# How often a daily suggestion's pull request is tried, a minute apart, before the operator gets the
# buttons instead.
OPEN_TRIES = 5
# How often to ask GitHub whether the operator has merged or closed those pull requests, in seconds.
ANSWER_SECONDS = 300

Ask = Callable[[str, list[ModelMessage]], Awaitable[str]]


class Bot(Protocol):
    async def updates(self, offset: int | None, timeout: int) -> list[Update]: ...
    async def send(self, chat_id: int, text: str, buttons: Buttons | None = None) -> int: ...
    async def answer_callback(self, callback_id: str, text: str = "") -> None: ...
    async def set_buttons(self, chat_id: int, message_id: int, buttons: Buttons | None) -> None: ...
    async def typing(self, chat_id: int) -> None: ...


def merge_buttons(url: str) -> Buttons:
    """The button on a pull request opened from a suggestion. The github.com link is one the GitHub
    mobile app can open; merging happens there, never here."""
    if not PULL_REQUEST_URL.match(url):
        raise ValueError("not a GitHub pull request link")
    return [[("🔀 Review and merge on GitHub", url)]]


def format_status(status: dict[str, Any]) -> str:
    lines = []
    for name, info in status["droids"].items():
        if not info["deployed"]:
            lines.append(f"{name}: not deployed")
            continue
        last = info["last_run"]
        run = (
            "no runs yet"
            if last is None
            else f"{str(last['finished_at'])[:16]} {last['command']}: {last['status']}, "
            f"{last['summary']}"
        )
        lines.append(f"{name} {info['version']}: {run}")
    timers = status["timers"]
    if isinstance(timers, str):
        lines.append(f"\nTimers {timers}")
    else:
        upcoming = sorted((t for t in timers if t["next"]), key=lambda t: t["next"])[:6]
        lines.append("\nNext runs (UTC):")
        lines += [f"{t['next'][:16]} {t['runs']}" for t in upcoming]
    return "\n".join(lines)


class Orchestrator:
    def __init__(
        self,
        bot: Bot,
        chat_id: int,
        droids: Droids,
        store: Store,
        ask: Ask,
        poll_seconds: int = 25,
        watch_seconds: int = 60,
        pull_requests: PullRequests | None = None,
        pulls: Pulls | None = None,
        pulls_seconds: int = 300,
        patch_repos: Collection[str] = (),
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.droids = droids
        self.store = store
        self.ask = ask
        self.poll_seconds = poll_seconds
        self.watch_seconds = watch_seconds
        self.pull_requests = pull_requests
        self.pulls = pulls
        self.pulls_seconds = pulls_seconds
        # Where Dependabot's updates merge themselves.
        self.patch_repos = frozenset(patch_repos)
        self._tasks: set[asyncio.Task[None]] = set()
        self._answers_due = 0.0

    async def run_forever(self) -> None:
        self.seed_watch()
        await asyncio.gather(self.poll_loop(), self.watch_loop(), self.pulls_loop())

    # --- Telegram ---------------------------------------------------------------------------

    async def poll_loop(self) -> None:
        offset_text = self.store.get("telegram_offset")
        offset = int(offset_text) if offset_text else None
        failures = 0
        while True:
            try:
                updates = await self.bot.updates(offset, self.poll_seconds)
            except TelegramError as exc:
                wait = min(exc.retry_after or 2.0 ** min(failures, 10), MAX_POLL_BACKOFF)
                failures += 1
                logger.warning(
                    "telegram_poll_failed error=%s failures=%d retry_in=%.0fs", exc, failures, wait
                )
                await asyncio.sleep(wait)
                continue
            if failures:
                logger.info("telegram_poll_recovered failures=%d", failures)
                failures = 0
            for update in updates:
                offset = update.update_id + 1
                self.store.set("telegram_offset", str(offset))
                self.dispatch(update)

    def dispatch(self, update: Update) -> None:
        """Handle an update in the background, so polling continues during long answers."""
        task = asyncio.create_task(self.handle(update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def handle(self, update: Update) -> None:
        if update.chat_id != self.chat_id:
            logger.warning("ignored_update chat_id=%s", update.chat_id)
            return
        try:
            if update.callback_id is not None:
                await self.handle_callback(update)
            elif update.text:
                await self.handle_text(update.text.strip())
        except Exception as exc:
            logger.exception("update_failed")
            await self._safe_send(f"Sorry, that failed ({type(exc).__name__}).")

    async def handle_text(self, text: str) -> None:
        command = text.split()[0].split("@")[0].lower() if text.startswith("/") else None
        if command in ("/start", "/help"):
            await self.bot.send(self.chat_id, HELP)
        elif command == "/status":
            await self.bot.send(self.chat_id, format_status(await self.droids.status()))
        elif command == "/advice":
            result = await self.droids.t2_3po("suggestions")
            await self.bot.send(self.chat_id, result.stdout.strip() or "No open suggestions.")
        elif command == "/reset":
            self.store.clear_history(self.chat_id)
            await self.bot.send(self.chat_id, "Conversation cleared.")
        else:
            try:
                await self.bot.typing(self.chat_id)
            except TelegramError as exc:
                logger.warning("telegram_typing_failed error=%s", exc)
            answer = await self.ask(text, self.store.history(self.chat_id))
            self.store.add_exchange(self.chat_id, text, answer)
            await self.bot.send(self.chat_id, answer)

    async def handle_callback(self, update: Update) -> None:
        parsed = parse_callback(update.callback_data)
        assert update.callback_id is not None
        if parsed is None:
            await self._acknowledge(update.callback_id, "Unknown button")
            return
        action, suggestion_id = parsed
        if action == OPEN_PR:
            await self.open_pull_request(update, suggestion_id)
            return
        accept = action == ACCEPT
        try:
            result = await self.droids.decide(suggestion_id, accept, "via Telegram")
        except DroidError as exc:
            await self._acknowledge(update.callback_id, str(exc)[:190])
            return
        if result.returncode != 0:
            message = (result.stderr.strip() or result.stdout.strip())[:190]
            await self._acknowledge(update.callback_id, message or "That failed")
            return
        word = "Accepted" if accept else "Rejected"
        await self._acknowledge(update.callback_id, f"{word} {suggestion_id}")
        if update.message_id is not None:
            await self.bot.set_buttons(self.chat_id, update.message_id, [[(f"{word} ✓", "noop")]])

    async def open_pull_request(self, update: Update, suggestion_id: str) -> None:
        """Make the suggested change in a pull request, then record the suggestion as accepted."""
        assert update.callback_id is not None
        if self.pull_requests is None:
            await self._acknowledge(update.callback_id, "Pull requests aren't set up")
            return
        if not SUGGESTION_ID.match(suggestion_id):
            await self._acknowledge(update.callback_id, "Not a suggestion id")
            return
        await self._acknowledge(update.callback_id, "Opening a pull request...")
        try:
            pr = await self.pull_requests.open(suggestion_id)
        except PullRequestError as exc:
            await self.bot.send(
                self.chat_id, f"Couldn't open a pull request for {suggestion_id}: {exc}"
            )
            return
        note = f"pull request {pr.url}"
        result = await self.droids.decide(suggestion_id, True, note)
        recorded = "" if result.returncode == 0 else " (couldn't record it in t2-3po)"
        verb = "Opened" if pr.created else "Already open:"
        await self.bot.send(
            self.chat_id,
            f"{verb} {pr.url}\nReview and merge it, then redeploy. "
            f"Suggestion {suggestion_id} is marked accepted{recorded}.",
            merge_buttons(pr.url),
        )
        if update.message_id is not None:
            await self.bot.set_buttons(self.chat_id, update.message_id, merge_buttons(pr.url))

    async def _acknowledge(self, callback_id: str, text: str) -> None:
        """Answer a button press. If it's too old to answer, send the text instead."""
        try:
            await self.bot.answer_callback(callback_id, text)
        except TelegramError as exc:
            logger.warning("telegram_acknowledge_failed error=%s", exc)
            await self._safe_send(text)

    async def _safe_send(self, text: str, buttons: Buttons | None = None) -> None:
        try:
            await self.bot.send(self.chat_id, text, buttons)
        except TelegramError as exc:
            logger.error("telegram_send_failed error=%s", exc)

    # --- Watching ---------------------------------------------------------------------------

    def seed_watch(self) -> None:
        """On the first start, treat everything already there as seen, so nothing floods in."""
        if self.store.get("watch_seeded"):
            return
        for path in self.droids.advice_files():
            self.store.mark_seen("advice", path.name)
        for name in DROIDS:
            for path in self.droids.report_paths(name):
                self.store.mark_seen("report", f"{name}/{path.name}")
        self.store.set("watch_seeded", "1")

    async def deploys_once(self) -> None:
        """Pass on what the deploy runner did (``autodeploy``)."""
        for path in sorted((self.droids.state_dir / "deploys").glob("*.json")):
            if self.store.is_seen("deploy", path.name):
                continue
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                text, links = str(result["text"]), dict(result.get("links") or {})
            except (OSError, ValueError, KeyError, TypeError) as exc:
                logger.warning("deploy_result_unreadable name=%s error=%s", path.name, exc)
                self.store.mark_seen("deploy", path.name)
            else:
                message = StyledText(text, links) if links else text
                await self._notify("deploy", path.name, [(message, None)])

    async def _notify(
        self, kind: str, key: str, messages: list[tuple[str, Buttons | None]]
    ) -> None:
        """Send a group of messages, then mark it seen.

        A temporary failure is raised, and the next pass continues after the last message that
        was handled. A message Telegram refuses for good is replaced by a short note. If the note
        fails too, nothing can be delivered at all (a blocked bot, say), so the message is kept.
        """
        progress = f"notified:{kind}:{key}"
        done = int(self.store.get(progress) or 0)
        for number, (text, buttons) in enumerate(messages[done:], start=done + 1):
            try:
                await self.bot.send(self.chat_id, text, buttons)
            except TelegramError as exc:
                if exc.temporary:
                    raise
                note = f"⚠️ One {kind} message couldn't be delivered: Telegram refused it."
                await self.bot.send(self.chat_id, note)
                logger.error(
                    "telegram_message_refused kind=%s key=%s number=%d error=%s",
                    kind,
                    key,
                    number,
                    exc,
                )
            self.store.set(progress, str(number))
        self.store.mark_seen(kind, key)

    async def watch_once(self) -> None:
        await self.deploys_once()
        daily: list[tuple[str, dict[str, Any]]] = []
        for path in self.droids.advice_files():
            if self.store.is_seen("advice", path.name):
                continue
            run = self.droids.read_advice(path)
            if run is None:
                continue  # still being written; try again next time
            if run.get("source") == "review":
                daily.append((path.name, run))  # after the review itself, below
                continue
            await self._notify("advice", path.name, advice_messages(run))
        for name in DROIDS:
            for path in self.droids.report_paths(name):
                key = f"{name}/{path.name}"
                if self.store.is_seen("report", key):
                    continue
                try:
                    report = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                messages: list[tuple[str, Buttons | None]] = [
                    (text, None) for text in [*review_messages(report), *holdings_messages(report)]
                ]
                if report.get("status") in FAILED:
                    messages.append((failure_alert(report), None))
                await self._notify("report", key, messages)
        for key, run in daily:
            await self.open_daily_pulls(key, run)
        await self.answers_once()

    async def open_daily_pulls(self, key: str, run: dict[str, Any]) -> None:
        """Open a pull request for each change a daily review suggests, and say it is ready."""
        waiting = False
        for suggestion in run.get("suggestions") or []:
            part = f"{key}#{suggestion.get('id')}"
            if self.store.is_seen("daily", part):
                continue
            if await self._open_daily_pull(part, suggestion):
                self.store.mark_seen("daily", part)
            else:
                waiting = True
        if not waiting:
            self.store.mark_seen("advice", key)

    async def _open_daily_pull(self, part: str, suggestion: dict[str, Any]) -> bool:
        """True once the operator has been told; False to try again on the next pass.

        One that is still open from an earlier review isn't announced again. If it can't be opened,
        the operator gets the suggestion with its buttons.
        """
        suggestion_id = str(suggestion.get("id"))
        try:
            if self.pull_requests is None:
                raise PullRequestError("pull requests aren't set up")
            pr = await self.pull_requests.open(suggestion_id, daily=True)
        except (PullRequestError, DroidError) as exc:
            tries = int(self.store.get(f"tries:{part}") or 0) + 1
            self.store.set(f"tries:{part}", str(tries))
            logger.warning("daily_pull_failed id=%s tries=%d error=%s", suggestion_id, tries, exc)
            if self.pull_requests is not None and tries < OPEN_TRIES:
                return False
            text, buttons = advice_messages({"suggestions": [suggestion]})[1]
            await self.bot.send(
                self.chat_id,
                StyledText(f"⚠️ Couldn't open a pull request for this: {exc}\n\n{text}"),
                buttons,
            )
            return True
        self._save_daily_pulls({**self._daily_pulls(), suggestion_id: pr.url})
        if not self.store.is_seen("daily_pull", pr.url):
            match = PULL_REQUEST_URL.match(pr.url)
            if match is None:
                raise ValueError("not a GitHub pull request link")
            pull = ReadyPull(match.group(1), int(match.group(2)), pr.title, pr.url, head="")
            await self.bot.send(self.chat_id, ready_message(pull))
            self.store.mark_seen("daily_pull", pr.url)
        return True

    def _daily_pulls(self) -> dict[str, str]:
        """The daily suggestions waiting for an answer: suggestion id to pull request."""
        return dict(json.loads(self.store.get("daily_pulls") or "{}"))

    def _save_daily_pulls(self, pulls: dict[str, str]) -> None:
        self.store.set("daily_pulls", json.dumps(pulls))

    async def answers_once(self) -> None:
        """Record in t2-3po what the operator did with each daily suggestion's pull request:
        merged is accepted, and closed is rejected, so that it isn't suggested again for a while."""
        waiting = self._daily_pulls()
        if not waiting or self.pull_requests is None or time.monotonic() < self._answers_due:
            return
        self._answers_due = time.monotonic() + ANSWER_SECONDS
        for suggestion_id, url in list(waiting.items()):
            try:
                state = await self.pull_requests.state(url)
                if state not in ("MERGED", "CLOSED"):
                    continue
                result = await self.droids.decide(
                    suggestion_id, state == "MERGED", f"{state.lower()} {url}"
                )
            except (PullRequestError, DroidError) as exc:
                logger.warning("daily_answer_failed id=%s error=%s", suggestion_id, exc)
                continue
            if result.returncode != 0:
                logger.warning("daily_answer_not_recorded id=%s", suggestion_id)
                continue
            del waiting[suggestion_id]
            self._save_daily_pulls(waiting)

    async def watch_loop(self) -> None:
        while True:
            try:
                await self.watch_once()
            except (TelegramError, OSError) as exc:
                logger.warning("watch_failed error=%s", exc)
            await asyncio.sleep(self.watch_seconds)

    async def pulls_once(self) -> None:
        """Announce each pull request that has become ready, once per version of it.

        A repository's first listing only records what is already there, so nothing floods in. A
        repository that can't be read doesn't hold up the others. One that is about to merge itself
        isn't announced, unless it is still open after ``MERGE_WAIT``.
        """
        if self.pulls is None:
            return
        builder = read_state(self.droids.state_dir)
        owner = await self.pulls.owner()
        for repo in REPOS:
            try:
                ready = await self.pulls.ready(owner, repo)
            except PullsError as exc:
                logger.warning("pulls_failed repo=%s error=%s", repo, exc)
                continue
            seeded = self.store.get(f"pulls_seeded:{repo}") is not None
            for pull in ready:
                if self.store.is_seen("pull", pull.key):
                    continue
                if seeded:
                    if self._merges_itself(pull, builder) and not self._waited(pull):
                        continue
                    await self.bot.send(self.chat_id, ready_message(pull))
                self.store.mark_seen("pull", pull.key)
            if not seeded:
                self.store.set(f"pulls_seeded:{repo}", "1")

    def _merges_itself(self, pull: ReadyPull, builder: dict[str, Any]) -> bool:
        """Whether the Builder is going to merge this version, going by its own records."""
        if pull.action_update:
            handed_over = update_key(pull.repo, pull.number, pull.head) in builder["told"]
            return pull.repo in self.patch_repos and not handed_over
        return any(
            (entry["repo"], entry["number"], entry["head"]) == (pull.repo, pull.number, pull.head)
            and entry.get("itself", False)
            and not entry.get("yours", False)
            for entry in builder["pulls"]
        )

    def _waited(self, pull: ReadyPull) -> bool:
        """Whether this version has been held back for ``MERGE_WAIT``, in case nothing merges it."""
        key, now = f"held:{pull.key}", datetime.now(UTC)
        since = self.store.get(key)
        if since is None:
            self.store.set(key, now.isoformat())
            return False
        return now - datetime.fromisoformat(since) >= MERGE_WAIT

    async def pulls_loop(self) -> None:
        if self.pulls is None:
            return
        while True:
            try:
                await self.pulls_once()
            except (PullsError, TelegramError) as exc:
                logger.warning("pulls_failed error=%s", exc)
            except Exception:
                # Never let this take the Telegram bot and the droid watcher down with it.
                logger.exception("pulls_failed")
            await asyncio.sleep(self.pulls_seconds)
