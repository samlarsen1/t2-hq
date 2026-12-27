"""Release and deploy merged version bumps, on a timer of its own (``t2-hq auto-deploy``).

The operator's merge is the approval. No model is involved. The work is done by ``bin/t2-deploy``
in this app's own clones under ``var/deploy-src``, never in a development checkout. Each result is
written to ``var/deploys``, and the orchestrator sends it to the operator.

A version is tried once. If its release or deploy fails, or the operator goes back to an older
version afterwards, it is left alone until ``main`` changes. A change merged without a new
version is never deployed; the operator is told instead.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import tomllib
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .droids import DROIDS, DroidError, Droids, ProcessResult, Runner, run_process
from .policy import gets_deployed
from .pulls import Pulls, PullsError

logger = logging.getLogger(__name__)

# t2-hq last: deploying it restarts the orchestrator.
APPS = (*DROIDS, "t2-hq")
# The private configuration, and the droids whose runs a change to it must keep clear of.
CONFIG = "t2-config"
CONFIG_READERS = ("t2-d2", "t2-k2", "t2-3po")
# A droid isn't deployed this close to one of its scheduled runs.
BEFORE_RUN = timedelta(minutes=15)
AFTER_RUN = timedelta(minutes=10)
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
RELEASE_TIMEOUT = 1200.0
DEPLOY_TIMEOUT = 600.0


class DeployError(Exception):
    """A step failed. The message is for the operator."""


def version_key(tag: str) -> tuple[int, ...]:
    """``v1.10.0`` as numbers that compare. Empty, so lowest, if it isn't a release tag."""
    match = TAG.match(tag)
    return tuple(int(part) for part in match.groups()) if match else ()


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

    async def _left_behind(self, repo: Path, live: str, merged: str) -> bool:
        """Whether files that matter to the apps differ between two commits."""
        paths = await self._git(repo, "diff", "--name-only", "--no-renames", "-z", live, merged)
        return any(gets_deployed(path) for path in paths.split("\0") if path)

    async def _config_version(self, app: Path, commit: str) -> str:
        """``v1.2.3`` from the VERSION file, or nothing if there is no usable one."""
        if not await self._git(app, "ls-tree", "--name-only", commit, "VERSION"):
            return ""
        version = f"v{await self._git(app, 'show', f'{commit}:VERSION')}"
        return version if version_key(version) else ""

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
        """Release and deploy the app if ``main`` has a newer version than the one deployed."""
        app = self.droids.apps_dir.resolve() / name
        if not (app / ".git").exists():
            return  # the first deploy is the operator's
        repo = await self._sync(name, app)
        commit = await self._git(repo, "rev-parse", "HEAD")
        where = "services/scheduler/pyproject.toml" if name == "t2-d2" else "pyproject.toml"
        try:
            project = tomllib.loads((repo / where).read_text(encoding="utf-8"))
            merged = f"v{project['project']['version']}"
        except (OSError, ValueError, KeyError) as exc:
            raise DeployError(f"can't read the version in {where} ({type(exc).__name__})") from None
        tags = (await self._git(repo, "tag", "--list", "v*")).splitlines()
        released = max((tag for tag in tags if version_key(tag)), key=version_key, default="")
        deployed = await self._git(app, "describe", "--tags", "--always")
        now, state = version_key(deployed), self._state().get(name, {})
        if not now:
            logger.warning("auto_deploy_skipped app=%s reason=%s isn't a release", name, deployed)
            return

        if version_key(merged) > version_key(released):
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
        elif state.get("unversioned") != commit:
            self._remember(name, unversioned=commit)
            if await self._left_behind(repo, released, commit):
                self._report(
                    name,
                    f"⚠️ {name} has merged changes without a new version, so they aren't deployed.\n"
                    f"Merge a pull request that raises the version above {released}.",
                )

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
        """Make t2-config's merged ``main`` live, once, if the operator has deployed it before.

        Like the apps, only with a higher version, here in its ``VERSION`` file.
        """
        app = self.droids.apps_dir.resolve() / CONFIG
        if not (app / ".git").exists():
            return
        await self._git(app, "fetch", "--quiet", "origin")
        merged = await self._git(app, "rev-parse", "origin/main")
        live = await self._git(app, "rev-parse", "HEAD")
        if merged == live:
            self._remember(CONFIG, tried=merged)
            return
        if self._state().get(CONFIG, {}).get("tried") == merged:
            return
        new, old = [await self._config_version(app, commit) for commit in (merged, live)]
        if version_key(new) <= version_key(old):
            self._remember(CONFIG, tried=merged)
            if await self._left_behind(app, live, merged):
                self._report(
                    CONFIG,
                    f"⚠️ {CONFIG} has merged changes without a new version, so {old or live[:7]} is "
                    "still used.\nMerge a pull request that raises the number in VERSION"
                    f"{f' above {old[1:]}' if old else ', for example to 1.0.0'}.",
                )
            return
        for name in CONFIG_READERS:
            if await self._busy(name):
                logger.info(
                    "auto_deploy_waiting app=%s commit=%s droid=%s", CONFIG, merged[:7], name
                )
                return
        self._remember(CONFIG, tried=merged)
        try:
            await self._tool("config", merged, timeout=DEPLOY_TIMEOUT)
        except DeployError as exc:
            self._report(
                CONFIG,
                f"❌ {CONFIG} {new} isn't live, so {old or live[:7]} is still used.\n{exc}\n"
                "It is tried again when its main changes.",
            )
            return
        self._report(
            CONFIG,
            f"🚀 {CONFIG} {new} is live (was {old or live[:7]}).\n"
            f"To go back: bin/t2-deploy config {live[:7]}, or merge a pull request that undoes the "
            "change and raises the version again.",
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
