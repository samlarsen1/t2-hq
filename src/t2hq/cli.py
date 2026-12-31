"""Command line entry point: ``t2-hq run|status|ask|digest``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from pydantic_ai.exceptions import AgentRunError, FallbackExceptionGroup
from pydantic_ai.messages import ModelMessage

from .agent import Deps, build_agent
from .autodeploy import AutoDeploy
from .builder import Builder
from .config import Settings
from .digest import advice_messages
from .droids import Droids
from .finder import Finder
from .llm import build_model, describe_error
from .policy import Category
from .prs import PullRequestError, PullRequests
from .pulls import Pulls
from .sandbox import Sandbox
from .service import Ask, Orchestrator, format_status
from .store import Store
from .t2config import FILES, ConfigFolderError, find_config
from .telegram import Telegram
from .tradeconfig import APP_DIR, check_folder

logger = logging.getLogger("t2hq")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2


def _droids(settings: Settings) -> Droids:
    return Droids(
        settings.apps_dir.resolve(),
        settings.state_dir,
        dry_run_timeout=settings.dry_run_timeout_seconds,
        config_dir=settings.t2_config_dir,
    )


def _asker(settings: Settings, droids: Droids) -> Ask:
    agent = build_agent(build_model(settings))

    async def ask(question: str, history: list[ModelMessage]) -> str:
        try:
            result = await agent.run(question, deps=Deps(droids), message_history=history)
        except FallbackExceptionGroup as exc:
            logger.error("agent_failed error=%s", describe_error(exc))
            return "I couldn't answer that: every model failed. Try again in a few minutes."
        except AgentRunError as exc:
            logger.error("agent_failed error=%s", describe_error(exc))
            return f"I couldn't answer that: the model failed ({type(exc).__name__})."
        logger.info("agent_finished model=%s", result.response.model_name)
        return result.output

    return ask


def _token(settings: Settings) -> str | None:
    return settings.github_token.get_secret_value() if settings.github_token else None


def _pull_requests(settings: Settings, droids: Droids) -> PullRequests:
    return PullRequests(
        droids, settings.state_dir / "repos", github_token=_token(settings), gh=settings.gh_path
    )


async def _open_pr(settings: Settings, suggestion_id: str) -> int:
    droids = _droids(settings)
    try:
        pr = await _pull_requests(settings, droids).open(suggestion_id)
    except PullRequestError as exc:
        print(f"Couldn't open a pull request: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(pr.url if pr.created else f"Already open: {pr.url}")
    return EXIT_OK


async def _serve(settings: Settings) -> int:
    if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
        print("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set", file=sys.stderr)
        return EXIT_CONFIG
    droids = _droids(settings)
    try:
        ask = _asker(settings, droids)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    telegram = Telegram(settings.telegram_bot_token.get_secret_value())
    store = Store(settings.state_dir / "t2-hq.db")
    orchestrator = Orchestrator(
        telegram,
        settings.telegram_chat_id,
        droids,
        store,
        ask,
        poll_seconds=settings.telegram_poll_seconds,
        watch_seconds=settings.watch_seconds,
        pull_requests=_pull_requests(settings, droids),
        pulls=Pulls(droids, _token(settings), settings.gh_path) if settings.pulls_seconds else None,
        pulls_seconds=settings.pulls_seconds,
        patch_repos=(
            settings.auto_merge_repo_names
            if Category.PATCH in settings.auto_merge_categories
            else ()
        ),
    )
    logger.info("t2hq_started apps_dir=%s", settings.apps_dir.resolve())
    try:
        await orchestrator.run_forever()
    finally:
        await telegram.aclose()
        store.close()
    return EXIT_OK


async def _auto_deploy(settings: Settings) -> int:
    if not settings.auto_deploy_apps:
        logger.info("auto_deploy_off")
        return EXIT_OK
    droids = _droids(settings)
    pulls = Pulls(droids, _token(settings), settings.gh_path)
    runner = AutoDeploy(droids, pulls, settings.state_dir, settings.auto_deploy_apps)
    return EXIT_OK if await runner.run_once() else EXIT_FAILED


async def _build(settings: Settings) -> int:
    pulls = Pulls(_droids(settings), _token(settings), settings.gh_path)
    builder = Builder(
        pulls,
        Sandbox(settings.state_dir / "builder" / "cache"),
        settings.state_dir,
        daily=settings.builder_daily,
        patches=settings.builder_patches,
        auto_merge=settings.auto_merge_categories,
        auto_merge_repos=settings.auto_merge_repo_names,
        claude=settings.claude_path,
        model=settings.claude_model,
    )
    return EXIT_OK if await builder.run_once() else EXIT_FAILED


async def _find(settings: Settings) -> int:
    if not settings.finder_daily:
        logger.info("finder_off")
        return EXIT_OK
    droids = _droids(settings)
    try:
        model = build_model(settings)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    pulls = Pulls(droids, _token(settings), settings.gh_path)
    finder = Finder(droids, pulls, model, settings.state_dir, daily=settings.finder_daily)
    return EXIT_OK if await finder.run_once() else EXIT_FAILED


async def _status(settings: Settings) -> int:
    print(format_status(await _droids(settings).status()))
    return EXIT_OK


async def _ask(settings: Settings, question: str) -> int:
    droids = _droids(settings)
    try:
        ask = _asker(settings, droids)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    print(await ask(question, []))
    return EXIT_OK


def _check_config(setting: str | None, directory: str | None) -> int:
    """Check the folder named on the command line, or else the one T2_CONFIG_DIR names."""
    try:
        if directory is None:
            folder = find_config(APP_DIR, setting)
        else:
            folder = find_config(APP_DIR, str(Path(directory).absolute()))
    except ConfigFolderError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"Checking {folder.path}")
    if folder.is_example:
        print("T2_CONFIG_DIR isn't set, so these are the made-up examples.")
    if folder.unused:
        print(f"{folder.unused} exists but isn't used. Set T2_CONFIG_DIR to use it.")
    problems = check_folder(folder, APP_DIR / "examples")
    for problem in problems:
        print(f"  {problem}", file=sys.stderr)
    if problems:
        print(f"{len(problems)} to fix.", file=sys.stderr)
        return EXIT_CONFIG
    print(f"All {len(FILES)} files are valid.")
    return EXIT_OK


def _digest(settings: Settings) -> int:
    droids = _droids(settings)
    files = droids.advice_files()
    if not files:
        print("No advice yet.", file=sys.stderr)
        return EXIT_FAILED
    run = droids.read_advice(files[-1])
    if run is None:
        print(f"Can't read {files[-1]}", file=sys.stderr)
        return EXIT_FAILED
    for text, buttons in advice_messages(run):
        print(text)
        if buttons:
            print("   [" + "] [".join(label for row in buttons for label, _ in row) + "]")
        print()
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="t2-hq", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Run the orchestrator: Telegram bot and watcher")
    commands.add_parser("status", help="Print each droid's version, last run and next timers")
    ask = commands.add_parser("ask", help="Ask the assistant one question and print the answer")
    ask.add_argument("question")
    commands.add_parser("digest", help="Print the latest advice digest as it would be sent")
    commands.add_parser(
        "auto-deploy", help="Release and deploy merged version bumps once (run by a timer)"
    )
    commands.add_parser(
        "build", help="Patch dependencies and build the next backlog issue once (run by a timer)"
    )
    commands.add_parser(
        "find", help="Look for bugs in the apps and file issues once (run by a timer)"
    )
    check = commands.add_parser(
        "check-config", help="Check the stocks, schedules, strategy and thesis files"
    )
    check.add_argument("directory", nargs="?", help="The folder (default: T2_CONFIG_DIR)")
    open_pr = commands.add_parser(
        "open-pr", help="Make a t2-3po suggestion's change in a pull request on the droid's repo"
    )
    open_pr.add_argument("suggestion_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    args = _parser().parse_args(argv)
    settings = Settings()
    logging.basicConfig(level=settings.log_level, format="%(levelname)s %(name)s %(message)s")
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    if args.command == "run":
        return asyncio.run(_serve(settings))
    if args.command == "status":
        return asyncio.run(_status(settings))
    if args.command == "auto-deploy":
        return asyncio.run(_auto_deploy(settings))
    if args.command == "build":
        return asyncio.run(_build(settings))
    if args.command == "find":
        return asyncio.run(_find(settings))
    if args.command == "ask":
        return asyncio.run(_ask(settings, args.question))
    if args.command == "check-config":
        return _check_config(settings.t2_config_dir, args.directory)
    if args.command == "open-pr":
        return asyncio.run(_open_pr(settings, args.suggestion_id))
    return _digest(settings)


if __name__ == "__main__":
    sys.exit(main())
