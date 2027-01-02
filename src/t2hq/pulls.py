"""Pull requests that are ready for the operator to review, read from GitHub with ``gh``.

The checks here only read. ``gh_cmd`` is for ``builder``, which opens pull requests and merges the
ones ``policy`` lets it, and for ``finder``, which files issues.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .droids import DroidError, Droids, Runner, run_process
from .prs import PullRequestError, repo_slug
from .telegram import StyledText

FIELDS = "number,title,url,isDraft,isCrossRepository,mergeable,headRefOid,statusCheckRollup"
FIELDS += ",author,headRefName"
# The ``gh`` name and the API name of the same account.
DEPENDABOT_LOGINS = frozenset({"app/dependabot", "dependabot[bot]"})
# Updates of the GitHub Actions the workflows use, the only ones that may merge themselves.
ACTION_UPDATES = "dependabot/github_actions/"
_PASSED = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
MAX_TITLE_CHARS = 200


class PullsError(Exception):
    """GitHub couldn't be read."""


@dataclass(frozen=True)
class ReadyPull:
    repo: str
    number: int
    title: str
    url: str
    head: str
    action_update: bool = False  # Dependabot's, of a GitHub Action

    @property
    def key(self) -> str:
        """Identifies this version of the pull request: new commits make a new key."""
        return f"{self.repo}#{self.number}@{self.head}"


def checks_passed(rollup: list[dict[str, Any]]) -> bool:
    """Whether there are checks and every one has finished without failing.

    A check run has a ``conclusion``, empty while it runs; a commit status has a ``state``.
    """
    return bool(rollup) and all(
        (check.get("conclusion") or check.get("state")) in _PASSED for check in rollup
    )


def is_ready(pull: Mapping[str, Any]) -> bool:
    """Whether to tell the operator. The repositories may be public, so pull requests from forks,
    whose titles anyone can write, are left out."""
    return (
        not pull["isDraft"]
        and not pull["isCrossRepository"]
        and pull["mergeable"] != "CONFLICTING"
        and checks_passed(pull["statusCheckRollup"] or [])
    )


def ready_message(pull: ReadyPull) -> StyledText:
    """One line, with the title as the link."""
    text = f"🟢 {pull.repo} #{pull.number} is ready to review: {pull.title}"
    return StyledText(text, {pull.title: pull.url})


def error_line(stderr: str) -> str:
    """The line that says what went wrong: the first, as ``gh`` can list fields or usage after it.

    Warnings come before the error, so they are only used if there is nothing else.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    errors = [line for line in lines if not line.lower().startswith("warning:")]
    return next(iter(errors or lines), "")


class Pulls:
    def __init__(
        self,
        droids: Droids,
        github_token: str | None = None,
        gh: str = "gh",
        runner: Runner = run_process,
    ) -> None:
        self.droids = droids
        self.github_token = github_token
        self.gh = gh
        self._run = runner

    async def _cmd(self, argv: list[str], timeout: float) -> str:
        env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
        if self.github_token:
            env["GH_TOKEN"] = self.github_token
        try:
            result = await self._run(argv, Path.cwd(), env, timeout)
        except DroidError as exc:
            # A timeout. Its message says so, which the Finder needs to see a connection problem.
            raise PullsError(str(exc)) from None
        except OSError as exc:
            raise PullsError(f"{argv[0]}: {type(exc).__name__}") from None
        if result.returncode != 0:
            raise PullsError(f"{argv[0]} failed: {error_line(result.stderr)[:300]}")
        return result.stdout

    async def gh_cmd(self, *args: str, timeout: float = 120) -> str:
        """Run ``gh`` for the Builder and the Finder, the callers that also write."""
        return await self._cmd([self.gh, *args], timeout)

    @property
    def credentials(self) -> str:
        """A git credential helper that uses the same login, for one push."""
        return f"!{self.gh} auth git-credential"

    async def owner(self) -> str:
        """The GitHub owner of all the repositories, from the deployed t2-d2's remote."""
        app = str(self.droids.app("t2-d2"))
        remote = await self._cmd(["git", "-C", app, "remote", "get-url", "origin"], 30)
        try:
            return repo_slug(remote).split("/")[0]
        except PullRequestError as exc:
            raise PullsError(str(exc)) from None

    async def has_open_issue(self, owner: str, repo: str, label: str) -> bool:
        argv = [self.gh, "issue", "list", "-R", f"{owner}/{repo}", "--state", "open"]
        out = await self._cmd([*argv, "--label", label, "--limit", "1", "--json", "number"], 60)
        try:
            return bool(json.loads(out))
        except ValueError:
            raise PullsError("unexpected gh output") from None

    async def ready(self, owner: str, repo: str) -> list[ReadyPull]:
        """The repository's open pull requests that are ready to review, oldest first."""
        argv = [self.gh, "pr", "list", "-R", f"{owner}/{repo}", "--state", "open"]
        out = await self._cmd([*argv, "--limit", "50", "--json", FIELDS], 60)
        try:
            pulls = [
                ReadyPull(
                    repo,
                    int(pull["number"]),
                    " ".join(str(pull["title"]).split())[:MAX_TITLE_CHARS],
                    str(pull["url"]),
                    str(pull["headRefOid"]),
                    pull["author"]["login"] in DEPENDABOT_LOGINS
                    and str(pull["headRefName"]).startswith(ACTION_UPDATES),
                )
                for pull in json.loads(out)
                if is_ready(pull)
            ]
        except (ValueError, KeyError, TypeError) as exc:
            raise PullsError(f"unexpected gh output ({type(exc).__name__})") from None
        return sorted(pulls, key=lambda pull: pull.number)
