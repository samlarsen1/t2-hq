"""Turn an accepted t2-3po suggestion into a pull request on the private ``t2-config``.

Until ``T2_CONFIG_DIR`` is set, it goes to the droid's own repository, whose files are then in use.
Once it is, nothing is sent unless GitHub says that the repository is private.

Code, not the model, writes the change (``configedit``). The work happens in this app's own
clones under ``var/repos``, never in a development checkout. The operator starts it by pressing a
button, or a change suggested by t2-3po's daily review starts it (``daily``), on the private
repository only. The agent has no tool for it, and only the operator merges.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .configedit import Change, EditError, apply_change
from .droids import DroidError, Droids, Runner, run_process
from .policy import config_category
from .t2config import FILES, STOCKS, STRATEGY, USUAL_NAME, ConfigFolder
from .tradeconfig import APP_DIR, check_folder

_SLUG = re.compile(r"github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
_DROIDS_WITH_CONFIG = frozenset({"t2-d2", "t2-k2"})


class PullRequestError(Exception):
    """The pull request couldn't be opened. The message is safe to show the operator."""


@dataclass(frozen=True)
class PullRequest:
    url: str
    created: bool
    title: str = ""


def repo_slug(remote_url: str) -> str:
    """``owner/repo`` from a GitHub remote URL (SSH or HTTPS)."""
    match = _SLUG.search(remote_url.strip())
    if match is None:
        raise PullRequestError(f"not a GitHub remote: {remote_url}")
    return match.group(1)


def in_t2_config(droid: str, change: Change) -> Change:
    """The change as t2-config has it: no ``config/`` folder, and a section for each droid."""
    file, target = change.file.removeprefix("config/"), change.target
    if file not in (STOCKS, STRATEGY):
        raise PullRequestError(f"{change.file} isn't a file that a suggestion may change")
    if file == STRATEGY and target.split(".")[0] not in ("buy", "sell"):
        target = ("buy." if droid == "t2-d2" else "sell.") + target
    return replace(change, file=file, target=target)


def _title(change: Change) -> str:
    d = change.details
    if change.kind == "change_mode":
        return f"Move {change.target} from {change.current} to {change.proposed}"
    if change.kind == "add_holding":
        return f"Add {d.get('symbol', change.target)} as {change.proposed}"
    if change.kind == "remove_holding":
        return f"Move {change.target} to the watchlist"
    return f"Change {change.target} from {change.current} to {change.proposed}"


def _body(suggestion: dict[str, Any], change: Change, private: bool, daily: bool) -> str:
    evidence = "\n".join(f"- {item}" for item in suggestion.get("evidence") or [])
    category = config_category(change.file)
    return (
        (f"**{category.title}.** Needs the operator's approval.\n\n" if category else "")
        + f"Suggested by t2-3po (`{suggestion.get('id')}`, confidence "
        f"{suggestion.get('confidence')}) "
        + ("in a daily review. " if daily else "and accepted by the operator in Telegram. ")
        + "t2-hq applied the change to the file; the model wrote none of it.\n\n"
        f"**Change:** `{change.file}`: `{change.target}` "
        f"{change.current or '(new)'} → {change.proposed}\n\n"
        f"**Why:** {suggestion.get('rationale')}\n\n"
        + (f"**Evidence:**\n{evidence}\n\n" if evidence else "")
        + f"**Expected effect:** {suggestion.get('expected_effect')}\n\n"
        f"**Risk:** {suggestion.get('risk')}\n\n"
        f"**Reviewer:** {suggestion.get('reviewer_note')}\n\n"
        + (
            (
                "**Merge** to accept it. **Close** to turn it down: it isn't suggested again for "
                "90 days.\n\n"
                if daily
                else ""
            )
            + "After merging, it is checked and goes live by itself, away from the droids' runs.\n"
            if private
            else "The change takes effect after merging and redeploying: "
            "`bin/t2-deploy release` and `bin/t2-deploy deploy` in t2-hq.\n"
        )
    )


class PullRequests:
    def __init__(
        self,
        droids: Droids,
        repos_dir: Path,
        github_token: str | None = None,
        gh: str = "gh",
        git_url: str = "https://github.com/{slug}.git",
        runner: Runner = run_process,
    ) -> None:
        self.droids = droids
        # Absolute, because git and gh run in other directories than this process.
        self.repos_dir = repos_dir.resolve()
        self.github_token = github_token
        self.gh = gh
        self.git_url = git_url
        self._run = runner
        self._lock = asyncio.Lock()

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update({"GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"})
        if self.github_token:
            env["GH_TOKEN"] = self.github_token
        return env

    async def _cmd(
        self, argv: list[str], cwd: Path, timeout: float = 120, named: str | None = None
    ) -> str:
        result = await self._run(argv, cwd, self._env(), timeout)
        if result.returncode != 0:
            detail = (result.stderr.strip() or result.stdout.strip()).splitlines()[-1:]
            raise PullRequestError(f"{argv[0]} {named or argv[1]} failed: {' '.join(detail)[:300]}")
        return result.stdout.strip()

    def _login(self) -> list[str]:
        """Git options that use gh's login, which reading a private repository needs too."""
        helper = f"credential.helper=!{self.gh} auth git-credential"
        return ["-c", "credential.helper=", "-c", helper]

    async def _git(self, repo: Path, *args: str, timeout: float = 120) -> str:
        argv = ["git", "-C", str(repo), *self._login(), *args]
        return await self._cmd(argv, repo.parent, timeout, named=args[0])

    def find_suggestion(self, suggestion_id: str) -> dict[str, Any]:
        """The newest version of a suggestion, from t2-3po's advice runs."""
        for path in reversed(self.droids.advice_files()):
            run = self.droids.read_advice(path) or {}
            for suggestion in run.get("suggestions") or []:
                if suggestion.get("id") == suggestion_id:
                    return dict(suggestion)
        raise PullRequestError(f"no suggestion {suggestion_id} in t2-3po's advice")

    async def _prepare(self, droid: str, slug: str) -> Path:
        """This app's clone of the droid's repository, reset to the latest main."""
        repo = self.repos_dir / droid
        self.repos_dir.mkdir(parents=True, exist_ok=True)
        url = self.git_url.format(slug=slug)
        if not (repo / ".git").is_dir():
            argv = ["git", *self._login(), "clone", "--quiet", url, str(repo)]
            await self._cmd(argv, self.repos_dir, 300, named="clone")
        await self._git(repo, "remote", "set-url", "origin", url)
        await self._git(repo, "fetch", "--quiet", "--prune", "origin")
        await self._git(repo, "checkout", "--quiet", "--force", "-B", "main", "origin/main")
        await self._git(repo, "reset", "--quiet", "--hard", "origin/main")
        await self._git(repo, "clean", "-fdq")
        return repo

    async def _check_private(self, slug: str) -> None:
        argv = [self.gh, "repo", "view", slug, "--json", "isPrivate", "--jq", ".isPrivate"]
        if await self._cmd(argv, self.repos_dir) != "true":
            raise PullRequestError(f"GitHub doesn't say that {slug} is private; nothing was sent")

    async def _existing(self, slug: str, branch: str) -> str | None:
        out = await self._cmd(
            [
                self.gh,
                "pr",
                "list",
                "-R",
                slug,
                "--head",
                branch,
                "--state",
                "open",
                "--json",
                "url",
                "--jq",
                ".[0].url // empty",
            ],
            self.repos_dir,
        )
        return out or None

    async def state(self, url: str) -> str:
        """``OPEN``, ``MERGED`` or ``CLOSED``, from GitHub."""
        self.repos_dir.mkdir(parents=True, exist_ok=True)
        argv = [self.gh, "pr", "view", url, "--json", "state", "--jq", ".state"]
        return await self._cmd(argv, self.repos_dir)

    async def open(self, suggestion_id: str, daily: bool = False) -> PullRequest:
        """Apply the suggestion on a ``task/3po-<id>`` branch and open a pull request.

        ``daily`` is for one that no operator asked for, which only goes to the private repository.
        """
        async with self._lock:
            suggestion = self.find_suggestion(suggestion_id)
            droid = str(suggestion.get("droid"))
            if droid not in _DROIDS_WITH_CONFIG:
                raise PullRequestError(f"{droid} has no configuration to change")
            try:
                change = Change.from_suggestion(suggestion)
                folder = self.droids.config_folder()
                source = self.droids.app(droid) if folder is None else folder.path
                remote = await self._git(source, "remote", "get-url", "origin")
            except (EditError, DroidError) as exc:
                raise PullRequestError(str(exc)) from None
            slug = repo_slug(remote)
            branch = f"task/3po-{suggestion_id}"
            self.repos_dir.mkdir(parents=True, exist_ok=True)
            if folder is None and daily:
                raise PullRequestError("there is no private t2-config to change")
            if folder is not None:
                change = in_t2_config(droid, change)
                await self._check_private(slug)
            elif change.file in FILES:
                raise PullRequestError(
                    "the suggestion is for t2-config, but T2_CONFIG_DIR isn't set"
                )
            title = _title(change)
            existing = await self._existing(slug, branch)
            if existing:
                return PullRequest(existing, created=False, title=title)

            repo = await self._prepare(droid if folder is None else USUAL_NAME, slug)
            path = repo / change.file
            try:
                edited = apply_change(change, path.read_text(encoding="utf-8"))
            except EditError as exc:
                raise PullRequestError(str(exc)) from None
            except OSError as exc:
                raise PullRequestError(f"can't read {change.file} ({type(exc).__name__})") from None

            await self._git(repo, "checkout", "--quiet", "-B", branch)
            path.write_text(edited, encoding="utf-8")
            if folder is not None:
                problems = check_folder(ConfigFolder(repo, is_example=False), APP_DIR / "examples")
                if problems:
                    raise PullRequestError(f"it would make t2-config invalid: {problems[0]}")
            await self._git(repo, "add", change.file)
            how = "opened by t2-hq for review" if daily else "accepted via t2-hq"
            message = f"{title}\n\nSuggested by t2-3po ({suggestion_id}); {how}."
            await self._git(repo, "commit", "--quiet", "-m", message)
            await self._git(
                repo,
                "push",
                "--quiet",
                "--force-with-lease",
                "origin",
                f"{branch}:{branch}",
                timeout=180,
            )
            url = await self._cmd(
                [
                    self.gh,
                    "pr",
                    "create",
                    "-R",
                    slug,
                    "--base",
                    "main",
                    "--head",
                    branch,
                    "--title",
                    title,
                    "--body",
                    _body(suggestion, change, private=folder is not None, daily=daily),
                ],
                repo,
            )
            await self._git(repo, "checkout", "--quiet", "main")
            return PullRequest(url.splitlines()[-1].strip(), created=True, title=title)
