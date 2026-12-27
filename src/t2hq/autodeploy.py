"""Release and deploy what is merged, on a timer of its own (``t2-hq auto-deploy``).

The operator's merge is the approval. No model is involved. The work is done by ``bin/t2-deploy``
in this app's own clones under ``var/deploy-src``, never in a development checkout. Each result is
written to ``var/deploys``, and the orchestrator sends it to the operator.

Each merge that changes what gets deployed becomes a new version, counted from the release tags
(``versions``). Only a version is ever deployed. Documents and tests alone make none.

A version is tried once. If its release or deploy fails, or the operator goes back to an older
version afterwards, it is left alone until ``main`` changes.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .droids import DROIDS, DroidError, Droids, ProcessResult, Runner, run_process
from .pulls import Pulls, PullsError
from .versions import (
    FILE,
    PROJECTS,
    VersionError,
    following,
    gets_deployed,
    latest,
    project_series,
    series,
    version_key,
)

logger = logging.getLogger(__name__)

# t2-hq last: deploying it restarts the orchestrator.
APPS = (*DROIDS, "t2-hq")
# The private configuration, and the droids whose runs a change to it must keep clear of.
CONFIG = "t2-config"
CONFIG_READERS = ("t2-d2", "t2-k2", "t2-3po")
# A droid isn't deployed this close to one of its scheduled runs.
BEFORE_RUN = timedelta(minutes=15)
AFTER_RUN = timedelta(minutes=10)
RELEASE_TIMEOUT = 1200.0
DEPLOY_TIMEOUT = 600.0


class DeployError(Exception):
    """A step failed. The message is for the operator."""


def write_result(results: Path, name: str, text: str) -> None:
    """Leave a message for the orchestrator to send to the operator."""
    results.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = results / f"{stamp}-{name}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"text": text}), encoding="utf-8")
    temporary.replace(path)


def default_lock_dir() -> Path:
    """Where the droids keep their run locks (``contract/t2contract.py``, ``lock_dir``)."""
    return Path(os.environ.get("T2_LOCK_DIR") or f"/run/user/{os.getuid()}/t2")


def is_running(lock_dir: Path, droid: str) -> bool:
    """Whether the droid's run lock is held. Only looks: the lock is let go at once."""
    try:
        with (lock_dir / f"{droid}.run.lock").open("r", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def near_a_run(timers: list[dict[str, Any]], prefix: str, now: datetime) -> bool:
    """Whether one of the droid's timers is about to fire, or has just fired."""
    for timer in timers:
        if not str(timer["timer"]).startswith(prefix):
            continue
        if timer["next"] and datetime.fromisoformat(timer["next"]) - now < BEFORE_RUN:
            return True
        if timer["last"] and now - datetime.fromisoformat(timer["last"]) < AFTER_RUN:
            return True
    return False


class AutoDeploy:
    def __init__(
        self,
        droids: Droids,
        pulls: Pulls,
        state_dir: Path,
        apps: Sequence[str] = APPS,
        tool: Path = Path("bin/t2-deploy"),
        lock_dir: Path | None = None,
        runner: Runner = run_process,
    ) -> None:
        self.droids = droids
        self.pulls = pulls
        self.apps = [name for name in APPS if name in apps]
        self.tool = tool.resolve()
        self.lock_dir = lock_dir or default_lock_dir()
        self.sources = (state_dir / "deploy-src").resolve()
        self.results = state_dir / "deploys"
        self._state_path = state_dir / "autodeploy.json"
        self._run = runner

    # --- State ------------------------------------------------------------------------------

    def _state(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return dict(data)

    def _remember(self, name: str, **values: str) -> None:
        """Written before a step starts, so one that is killed isn't repeated for ever."""
        state = self._state()
        state.setdefault(name, {}).update(values)
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=1), encoding="utf-8")
        temporary.replace(self._state_path)

    def _report(self, name: str, text: str) -> None:
        logger.info("auto_deploy app=%s result=%s", name, text.splitlines()[0])
        write_result(self.results, name, text)

    # --- Steps ------------------------------------------------------------------------------

    async def _cmd(self, argv: list[str], timeout: float = 180) -> ProcessResult:
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "T2_SRC": str(self.sources),
            "T2_APPS": str(self.droids.apps_dir.resolve()),
        }
        env.pop("VIRTUAL_ENV", None)
        # The deploy tool's own settings file decides this, not what this service was started with.
        env.pop("T2_CONFIG_DIR", None)
        self.sources.mkdir(parents=True, exist_ok=True)
        try:
            return await self._run(argv, self.sources, env, timeout)
        except (DroidError, OSError) as exc:
            raise DeployError(f"{Path(argv[0]).name}: {exc}") from None

    async def _git(self, repo: Path, *args: str) -> str:
        result = await self._cmd(["git", "-C", str(repo), *args])
        if result.returncode != 0:
            detail = " ".join(result.stderr.strip().splitlines()[-1:])
            raise DeployError(f"git {args[0]} failed: {detail[:200]}")
        return result.stdout.strip()

    async def _tool(self, *args: str, timeout: float) -> None:
        result = await self._cmd([str(self.tool), *args], timeout)
        if result.returncode != 0:
            lines = (result.stdout + "\n" + result.stderr).strip().splitlines()[-6:]
            raise DeployError("\n".join(line[:200] for line in lines))

    async def _sync(self, name: str, app: Path) -> Path:
        """This app's own clone, at the latest main."""
        repo = self.sources / name
        url = await self._git(app, "remote", "get-url", "origin")
        if not (repo / ".git").is_dir():
            await self._git(self.sources, "clone", "--quiet", url, str(repo))
        await self._git(repo, "remote", "set-url", "origin", url)
        await self._git(repo, "fetch", "--quiet", "--tags", "origin")
        await self._git(repo, "checkout", "--quiet", "--force", "-B", "main", "origin/main")
        return repo

    async def _changed(self, repo: Path, old: str, new: str) -> bool:
        """Whether files that matter to a deployed app differ between two commits."""
        paths = await self._git(repo, "diff", "--name-only", "--no-renames", "-z", old, new)
        return any(gets_deployed(path) for path in paths.split("\0") if path)

    @staticmethod
    def _series(repo: Path) -> tuple[int, int]:
        try:
            if (repo / FILE).is_file():
                return series((repo / FILE).read_text(encoding="utf-8"))
            project = next((repo / path for path in PROJECTS if (repo / path).is_file()), None)
            if project is None:
                raise VersionError(f"no {FILE} file")
            return project_series(project.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DeployError(f"can't read the version ({type(exc).__name__})") from None
        except VersionError as exc:
            raise DeployError(str(exc)) from None

    async def _config_series(self, app: Path, commit: str, released: str) -> tuple[int, int]:
        """What ``VERSION`` says. Without one, the series goes on, or starts at 1.0."""
        if not await self._git(app, "ls-tree", "--name-only", commit, FILE):
            last = version_key(released) or (1, 0)
            return last[0], last[1]
        try:
            return series(await self._git(app, "show", f"{commit}:{FILE}"))
        except VersionError as exc:
            raise DeployError(str(exc)) from None

    async def _busy(self, name: str) -> bool:
        if name not in DROIDS:
            return False
        # The timers first: looking at the lock holds it for an instant, which must never make a
        # scheduled run that is just starting skip itself.
        timers = await self.droids.timers()
        if near_a_run(timers, DROIDS[name].unit_prefix, datetime.now(UTC)):
            return True
        return is_running(self.lock_dir, name)

    async def paused(self) -> bool:
        """Whether an open issue in t2-hq has the ``factory:paused`` label."""
        return await self.pulls.has_open_issue(await self.pulls.owner(), "t2-hq", "factory:paused")

    async def update(self, name: str) -> None:
        """Release what ``main`` has beyond the latest version, and deploy the latest version."""
        app = self.droids.apps_dir.resolve() / name
        if not (app / ".git").exists():
            return  # the first deploy is the operator's
        repo = await self._sync(name, app)
        commit = await self._git(repo, "rev-parse", "HEAD")
        released = latest((await self._git(repo, "tag", "--list", "v*")).split())
        deployed = await self._git(app, "describe", "--tags", "--always")
        now, state = version_key(deployed), self._state().get(name, {})
        if not now:
            logger.warning("auto_deploy_skipped app=%s reason=%s isn't a release", name, deployed)
            return

        if await self._changed(repo, released, commit):
            merged = following(self._series(repo), released)
            if state.get("release_commit") == commit:
                return
            self._remember(name, release_commit=commit)
            try:
                await self._tool("release", name, merged, timeout=RELEASE_TIMEOUT)
            except DeployError as exc:
                self._report(
                    name,
                    f"❌ {name} {merged} wasn't released, so {deployed} keeps running.\n{exc}\n"
                    "It is tried again when main changes.",
                )
                return
            released = merged

        if version_key(released) <= now:
            self._remember(name, tried=released)
            return
        if state.get("tried") == released:
            return
        if await self._busy(name):
            logger.info("auto_deploy_waiting app=%s version=%s", name, released)
            return
        self._remember(name, tried=released)
        try:
            await self._tool("deploy", name, released, timeout=DEPLOY_TIMEOUT)
        except DeployError as exc:
            self._report(
                name,
                f"❌ {name} {released} didn't deploy (it was {deployed}). Check it before its next "
                f"run.\n{exc}\nIt isn't tried again. To retry: "
                f"bin/t2-deploy deploy {name} {released}",
            )
            return
        self._report(
            name,
            f"🚀 {name} {released} deployed (was {deployed}).\n"
            f"To go back: bin/t2-deploy deploy {name} {deployed}",
        )

    async def update_config(self) -> None:
        """Make t2-config's merged ``main`` live, once, if the operator has deployed it before."""
        app = self.droids.apps_dir.resolve() / CONFIG
        if not (app / ".git").exists():
            return
        await self._git(app, "fetch", "--quiet", "--tags", "origin")
        merged = await self._git(app, "rev-parse", "origin/main")
        live = await self._git(app, "rev-parse", "HEAD")
        if merged == live:
            self._remember(CONFIG, tried=merged)
            return
        if self._state().get(CONFIG, {}).get("tried") == merged:
            return
        released = latest((await self._git(app, "tag", "--list", "v*")).split())
        if not await self._changed(app, released or live, merged):
            self._remember(CONFIG, tried=merged)
            return
        for name in CONFIG_READERS:
            if await self._busy(name):
                logger.info(
                    "auto_deploy_waiting app=%s commit=%s droid=%s", CONFIG, merged[:7], name
                )
                return
        self._remember(CONFIG, tried=merged)
        old = await self._git(app, "describe", "--tags", "--always")
        try:
            version = following(await self._config_series(app, merged, released), released)
            await self._tool("config", merged, timeout=DEPLOY_TIMEOUT)
        except DeployError as exc:
            self._report(
                CONFIG,
                f"❌ {CONFIG} {merged[:7]} isn't live, so {old} is still used.\n{exc}\n"
                "It is tried again when its main changes.",
            )
            return
        text = f"🚀 {CONFIG} {version} is live (was {old})."
        try:
            # Only what passed its checks and went live becomes a version.
            await self._git(app, "tag", "-a", version, "-m", f"{CONFIG} {version}", merged)
            await self._git(app, "push", "--quiet", "origin", f"refs/tags/{version}")
        except DeployError as exc:
            text += f"\nIts tag couldn't be pushed: {exc}"
        back = old if version_key(old) else live[:7]
        self._report(
            CONFIG, f"{text}\nTo go back: bin/t2-deploy config {back}, or revert the pull request."
        )

    async def run_once(self) -> bool:
        """One pass over the apps. False if something couldn't be checked."""
        try:
            if await self.paused():
                logger.info("auto_deploy_paused label=factory:paused")
                return True
        except PullsError as exc:
            # Without knowing whether the factory is paused, do nothing.
            logger.warning("auto_deploy_skipped reason=%s", exc)
            return False
        ok = True
        for name in self.apps:
            try:
                await self.update(name)
            except (DeployError, DroidError) as exc:
                logger.warning("auto_deploy_failed app=%s error=%s", name, exc)
                ok = False
        try:
            await self.update_config()
        except (DeployError, DroidError) as exc:
            logger.warning("auto_deploy_failed app=%s error=%s", CONFIG, exc)
            ok = False
        return ok
