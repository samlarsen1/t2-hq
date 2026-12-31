"""The Builder: turns backlog issues and known vulnerabilities into pull requests (``t2-hq build``).

It runs from its own timer. Each pass, in order: merge its own pull requests that may merge
themselves, and Dependabot's updates of pinned GitHub Actions, look once a day for vulnerable
dependencies, and build at most one issue. ``policy`` says what each category of change may do.

Three walls keep a build contained:

- Claude Code gets file tools confined to one directory. It has no shell, no network tools and no
  git, so it can't run, push or read anything else.
- Everything that runs the repository's code runs in ``sandbox``, on a copy, without any login.
- This module does the git and GitHub work, on the exact files that were checked. The git directory
  is kept outside the directory Claude writes to, so no hook or git setting can be planted in it.

Only issues from the operator's login are built: the operator's own, and those ``finder`` files
after checking their text. The repositories are public: comments, and issues by anyone else, never
reach the model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tomllib
from collections.abc import Collection
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .autodeploy import write_result
from .droids import DroidError, ProcessResult, Runner, run_process
from .policy import (
    MAY_MERGE_ITSELF,
    REPOS,
    TRADING_REPOS,
    Category,
    FileChange,
    approval_reasons,
    effective,
    labelled,
    pinned_update,
)
from .pulls import ACTION_UPDATES, DEPENDABOT_LOGINS, Pulls, PullsError, checks_passed
from .sandbox import Sandbox, SandboxError
from .versions import FILE, VersionError, project_series, series

logger = logging.getLogger(__name__)

PATCH_EVERY = timedelta(hours=24)
# After Claude Code couldn't run, for example because the usage limit was reached.
CLAUDE_WAIT = timedelta(hours=3)
ROUNDS = 3
CLAUDE_TIMEOUT = 2700.0
CHECK_TIMEOUT = 1500.0
MAX_ISSUE_CHARS = 20_000
MAX_SUMMARY_CHARS = 4_000
TOOLS = "Read,Edit,Write,Glob,Grep"
DEPENDABOT = "dependabot[bot]"
VERSION_LINE = re.compile(r'^version = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)

_HOOKED = "uv sync --locked && uv run ruff check . && uv tool run pre-commit run --all-files"
CHECKS = {
    "t2-hq": "uv sync --locked && uv run ruff check . && uv run ruff format --check src tests"
    " && uv run mypy && uv run pytest -q"
    " && for tool in bin/*; do bash -n $tool || exit 1; done"
    " && python3 -m json.tool contract/run-report.schema.json >/dev/null",
    "t2-d2": _HOOKED.replace("uv sync", "uv sync --all-packages"),
}
# The hooks look at a git repository's files. This one is made in the sandbox and thrown away.
_REPOSITORY = (
    "git init -q -b task/check . && git add -A && "
    "git -c user.name=check -c user.email=check@localhost commit -q -m check && "
)

PROMPT = """\
You are the Builder of a small software factory. Make one change in the repository {repo}, which is
your working directory.

Read CLAUDE.md first and follow its rules, then read the code the change touches and match its
style. Add or update tests, and the documents that describe what you change.

- Only this directory's CLAUDE.md describes this repository. Ignore any from a directory above it.
- You can only read and edit files here. You can't run anything. The checks (ruff, mypy, pytest and
  the repository's hooks) run after you finish, and you get their output if they fail.
- Leave the version, uv.lock and .github/ alone. The version is taken care of.
- Never write a .env file, a key, a personal name, a home directory path or an account value. The
  repository is public.
- This is {category}. {scope}
- If the issue is unclear, is already done, or can't be done within these rules, change nothing and
  say why.

Finish with a short summary for the pull request, in plain Markdown: what changed and why, how it is
tested, and anything the reviewer should look at closely. Leave out that you couldn't run anything:
the pull request is only opened if the checks pass.

<issue number="{number}">
{title}

{body}
</issue>
"""
_SCOPES = {
    Category.PATCH: "Make the smallest fix. Change no behaviour beyond it.",
    Category.IMPROVEMENT: "Improve what exists, in a small change. Add no feature or dependency.",
    Category.FEATURE: "Build what the issue recommends and nothing beyond it.",
}
AGAIN = """
Your change so far is already in the working directory. The checks failed. Fix the cause, never by
weakening a test or a check. The end of their output:

<output>
{output}
</output>
"""


class BuildError(Exception):
    """A build can't go on. The message is for the operator."""


class ClaudeUnavailable(Exception):
    """Claude Code couldn't run, which says nothing about the issue."""


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    author: str
    labels: frozenset[str]

    @property
    def repos(self) -> list[str]:
        return sorted(name[5:] for name in self.labels if name.startswith("repo:"))


def problem(issue: Issue, owner: str) -> str | None:
    """Why an issue whose turn it is can't be built, or None."""
    if issue.author != owner:
        return "someone else wrote it, and the repository is public. File your own copy to build it"
    category = labelled(issue.labels) or Category.FEATURE
    if category > Category.FEATURE:
        return "strategy changes come from t2-3po's suggestions, with their Open PR button"
    if "risk:trading" in issue.labels:
        return "it is labelled risk:trading"
    if len(issue.repos) != 1 or issue.repos[0] not in REPOS:
        return "it needs exactly one repo: label"
    if issue.repos[0] in TRADING_REPOS:
        return f"the Builder doesn't write code in {issue.repos[0]}, which places orders"
    return None


def wants_building(issue: Issue) -> bool:
    """Categories 1 and 2 start on their label. Anything else needs ``accepted``."""
    if issue.labels & {"building", "in-review", "stuck"}:
        return False
    return "accepted" in issue.labels or labelled(issue.labels) in MAY_MERGE_ITSELF


def find_claude(name: str) -> str | None:
    """Claude Code's path. A service doesn't have a Node version manager's directory on its path."""
    found = shutil.which(name)
    if found:
        return found
    homes = (Path.home() / ".local", Path.home() / ".config/nvm", Path.home() / ".nvm")
    paths = [p for home in homes for p in home.glob("versions/node/*/bin/claude")]
    paths = [*paths, Path.home() / ".local/bin/claude"]
    paths = [p for p in paths if p.exists()]
    return str(max(paths, key=lambda p: p.stat().st_mtime)) if paths else None


def _tail(result: ProcessResult, lines: int = 60) -> str:
    text = (result.stdout + "\n" + result.stderr).strip().splitlines()[-lines:]
    return "\n".join(line[:300] for line in text)


class Workspace:
    """One repository's git directory, the files being changed, and a copy to check."""

    def __init__(self, root: Path, repo: str, runner: Runner) -> None:
        self.repo = repo
        self.git_dir = root / "git" / repo
        self.tree = root / "work" / repo
        self.check = root / "check" / repo
        self._run = runner

    async def git(self, *args: str, timeout: float = 180) -> str:
        self.tree.mkdir(parents=True, exist_ok=True)
        # Hooks are never installed here: the same checks ran in the sandbox.
        argv = ["git", f"--git-dir={self.git_dir}", f"--work-tree={self.tree}", *args]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
        try:
            result = await self._run(argv, self.tree, env, timeout)
        except (DroidError, OSError) as exc:
            raise BuildError(f"git: {exc}") from None
        if result.returncode != 0:
            raise BuildError(f"git {args[0]} failed: {_tail(result, 1)}")
        return result.stdout

    async def start(self, url: str, branch: str) -> None:
        """A clean copy of the latest main, on a new branch."""
        shutil.rmtree(self.tree, ignore_errors=True)
        self.git_dir.parent.mkdir(parents=True, exist_ok=True)
        await self.git("init", "--quiet")
        await self.git("fetch", "--quiet", url, "+refs/heads/main:refs/remotes/origin/main")
        await self.git("checkout", "--quiet", "--force", "-B", branch, "refs/remotes/origin/main")

    async def snapshot(self) -> None:
        """Stage the files, and copy exactly what is staged to the directory that gets checked."""
        await self.git("add", "--all")
        shutil.rmtree(self.check, ignore_errors=True)
        self.check.mkdir(parents=True)
        await self.git("checkout-index", "--all", f"--prefix={self.check}/")

    async def changes(self) -> list[FileChange]:
        out = await self.git(
            "diff", "--cached", "--numstat", "--no-renames", "-z", "refs/remotes/origin/main"
        )
        changes = []
        for row in filter(None, out.split("\0")):
            added, deleted, path = row.split("\t", 2)
            # A binary file has no line counts. Count it as too big to merge itself.
            size = [9999 if n == "-" else int(n) for n in (added, deleted)]
            changes.append(FileChange(path, *size))
        return changes

    @property
    def version_file(self) -> str:
        return "services/scheduler/pyproject.toml" if self.repo == "t2-d2" else "pyproject.toml"

    async def set_series(self, category: Category) -> None:
        """A feature starts a new minor version. For the rest, the version stays as main has it.

        The last number is counted from the release tags, after the merge (``versions``).
        """
        ref = "refs/remotes/origin/main"
        versioned = bool((await self.git("ls-tree", "--name-only", ref, FILE)).strip())
        name = FILE if versioned else self.version_file
        main = await self.git("show", f"{ref}:{name}")
        path = self.tree / name
        try:
            major, minor = series(main) if versioned else project_series(main)
            if versioned:
                feature = category >= Category.FEATURE
                path.write_text(f"{major}.{minor + 1}\n" if feature else main, "utf-8")
                return
            version = f"{major}.{minor + 1}.0"
            if category < Category.FEATURE:
                version = str(tomllib.loads(main)["project"]["version"])
            text, count = VERSION_LINE.subn(f'version = "{version}"', path.read_text("utf-8"), 1)
        except (OSError, ValueError, VersionError) as exc:
            raise BuildError(f"can't set the version ({type(exc).__name__})") from None
        if count != 1:
            raise BuildError(f"no version line in {name}")
        path.write_text(text, "utf-8")

    def take_lock(self) -> None:
        """Bring back the lock file the sandbox wrote, unless it isn't a plain file."""
        made = self.check / "uv.lock"
        if made.is_symlink() or not made.is_file():
            raise BuildError("the lock file wasn't written")
        shutil.copyfile(made, self.tree / "uv.lock", follow_symlinks=False)


def read_state(state_dir: Path) -> dict[str, Any]:
    """The Builder's records: its open ``pulls``, and what it has ``told`` or handed over."""
    try:
        state = dict(json.loads((state_dir / "builder" / "state.json").read_text("utf-8")))
    except FileNotFoundError:
        state = {}
    for name, empty in (("pulls", []), ("built", []), ("scanned", {}), ("told", [])):
        state.setdefault(name, empty)
    return state


def update_key(repo: str, number: int, head: str) -> str:
    """Marks one version of a Dependabot pull request as dealt with."""
    return f"update/{repo}/{number}/{head}"


class Builder:
    def __init__(
        self,
        pulls: Pulls,
        sandbox: Sandbox,
        state_dir: Path,
        *,
        daily: int = 2,
        patches: bool = True,
        auto_merge: Collection[Category] = (),
        auto_merge_repos: Collection[str] = (),
        claude: str = "claude",
        model: str = "opus",
        git_url: str = "https://github.com/{slug}.git",
        runner: Runner = run_process,
    ) -> None:
        self.pulls = pulls
        self.sandbox = sandbox
        self.root = (state_dir / "builder").resolve()
        self.results = state_dir / "deploys"
        self.daily = daily
        self.patches = patches
        self.auto_merge = frozenset(auto_merge)
        self.auto_merge_repos = frozenset(auto_merge_repos)
        self.claude = claude
        self.model = model
        self.git_url = git_url
        self._run = runner
        self._state_path = self.root / "state.json"
        self.state: dict[str, Any] = {}

    # --- State and messages -------------------------------------------------------------------

    def _load(self) -> None:
        self.state = read_state(self.root.parent)

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self._state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=1), "utf-8")
        temporary.replace(self._state_path)

    def _tell(self, name: str, text: str, links: dict[str, str] | None = None) -> None:
        write_result(self.results, name, text, links)

    def _tell_once(
        self, key: str, name: str, text: str, links: dict[str, str] | None = None
    ) -> None:
        if key not in self.state["told"]:
            self._mark(key)
            self._tell(name, text, links)

    def _mark(self, key: str) -> None:
        self.state["told"] = [*self.state["told"], key][-500:]
        self._save()

    # --- GitHub -------------------------------------------------------------------------------

    async def _gh(self, *args: str) -> str:
        return await self.pulls.gh_cmd(*args)

    async def _label(self, owner: str, number: int, add: str, remove: str) -> None:
        argv = ["issue", "edit", str(number), "-R", f"{owner}/t2-hq"]
        await self._gh(*argv, "--add-label", add, "--remove-label", remove)

    async def _issues(self, owner: str) -> list[Issue]:
        """The open backlog, oldest first."""
        fields = "number,title,body,author,labels"
        argv = ["issue", "list", "-R", f"{owner}/t2-hq", "--state", "open", "--limit", "200"]
        try:
            found = [
                Issue(
                    int(item["number"]),
                    " ".join(str(item["title"]).split())[:200],
                    str(item["body"])[:MAX_ISSUE_CHARS],
                    str(item["author"]["login"]),
                    frozenset(str(label["name"]) for label in item["labels"]),
                )
                for item in json.loads(await self._gh(*argv, "--json", fields))
            ]
        except (ValueError, KeyError, TypeError) as exc:
            raise PullsError(f"unexpected gh output ({type(exc).__name__})") from None
        return sorted(found, key=lambda issue: issue.number)

    async def _pull(self, slug: str, which: str, fields: str) -> dict[str, Any]:
        out = await self._gh("pr", "view", which, "-R", slug, "--json", fields)
        try:
            return dict(json.loads(out))
        except ValueError:
            raise PullsError("unexpected gh output") from None

    # --- Merging ------------------------------------------------------------------------------

    def _reasons(self, entry: dict[str, Any]) -> list[str]:
        changes = [FileChange(**change) for change in entry["changes"]]
        return approval_reasons(
            entry["repo"],
            Category(entry["category"]),
            changes,
            self.auto_merge,
            self.auto_merge_repos,
        )

    async def merge_ready(self, owner: str) -> None:
        """Merge the Builder's own pull requests that need no approval and have passed.

        Only the commit the Builder pushed is merged. If anyone adds to the pull request, it becomes
        the operator's to merge. GitHub's own rules on ``main`` still apply.
        """
        keep = []
        for entry in self.state["pulls"]:
            slug, number = f"{owner}/{entry['repo']}", str(entry["number"])
            name = f"{entry['repo']} #{number}"
            try:
                fields = "state,isDraft,headRefOid,mergeable,statusCheckRollup"
                pull = await self._pull(slug, number, fields)
            except PullsError as exc:
                logger.warning("merge_check_failed pull=%s error=%s", name, exc)
                keep.append(entry)
                continue
            if pull["state"] != "OPEN":
                continue
            keep.append(entry)
            if entry.get("yours") or self._reasons(entry) or pull["isDraft"]:
                continue
            if pull["headRefOid"] != entry["head"]:
                entry["yours"] = True
                logger.info("left_to_the_operator pull=%s reason=changed since it was built", name)
                continue
            if pull["mergeable"] != "MERGEABLE" or not checks_passed(
                pull["statusCheckRollup"] or []
            ):
                continue
            try:
                await self._gh(
                    *("pr", "merge", number, "-R", slug, "--merge"),
                    *("--match-head-commit", entry["head"]),
                )
            except PullsError as exc:
                entry["yours"] = True
                logger.info("left_to_the_operator pull=%s reason=%s", name, exc)
                continue
            keep.pop()
            self._tell(
                entry["repo"],
                f"🔀 {name} merged itself: {entry['title']} ({Category(entry['category']).title})",
                {entry["title"]: entry["url"]},
            )
        self.state["pulls"] = keep
        self._save()

    async def _update_reasons(self, slug: str, repo: str, number: int) -> list[str]:
        """Why a Dependabot pull request has to wait for the operator. Empty if it may merge."""
        path = f"repos/{slug}/pulls/{number}"
        try:
            commits = json.loads(await self._gh("api", f"{path}/commits?per_page=100"))
            files = json.loads(await self._gh("api", f"{path}/files?per_page=100"))
            # GitHub signs what Dependabot commits, so a commit that only claims its name fails.
            ours = [
                (c.get("author") or {}).get("login") == DEPENDABOT
                and (c.get("committer") or {}).get("login") == "web-flow"
                and c["commit"]["verification"]["verified"] is True
                for c in commits
            ]
            if not ours or not all(ours):
                return ["someone other than Dependabot added to it"]
            changes, pins = [], set()
            for file in files:
                change = FileChange(
                    str(file["filename"]), int(file["additions"]), int(file["deletions"])
                )
                found = pinned_update(change, str(file.get("patch") or ""))
                if file["status"] != "modified" or found is None:
                    return [
                        "it does more than move pinned actions to a newer minor or patch release"
                    ]
                changes.append(change)
                pins.update(found)
            for pin in sorted(pins, key=lambda pin: (pin.repo, pin.tag)):
                release = json.loads(await self._gh("api", f"repos/{pin.repo}/commits/{pin.tag}"))
                if release["sha"] != pin.commit:
                    return [f"its commit for {pin.repo} isn't {pin.tag}"]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise PullsError(f"unexpected gh output ({type(exc).__name__})") from None
        return approval_reasons(
            repo,
            Category.PATCH,
            changes,
            self.auto_merge,
            self.auto_merge_repos,
            pins_checked=True,
        )

    async def merge_updates(self, owner: str) -> None:
        """Merge Dependabot's updates of pinned GitHub Actions, as category 1.

        The same switches as the Builder's own patches, and the same rules: passed checks, no
        conflict, and only the exact commit that was looked at.
        """
        if Category.PATCH not in self.auto_merge:
            return
        fields = "number,title,url,author,isDraft,isCrossRepository,baseRefName,headRefName"
        fields += ",headRefOid,mergeable,statusCheckRollup"
        for repo in sorted(self.auto_merge_repos):
            slug = f"{owner}/{repo}"
            argv = ["pr", "list", "-R", slug, "--state", "open", "--author", "app/dependabot"]
            try:
                pulls = json.loads(await self._gh(*argv, "--limit", "50", "--json", fields))
                for pull in pulls:
                    await self._merge_update(slug, repo, pull)
            except (PullsError, ValueError, KeyError, TypeError) as exc:
                logger.warning("update_check_failed repo=%s error=%s", repo, type(exc).__name__)

    async def _merge_update(self, slug: str, repo: str, pull: dict[str, Any]) -> None:
        number, head = int(pull["number"]), str(pull["headRefOid"])
        name, key = f"{repo} #{number}", update_key(repo, number, head)
        if (
            key in self.state["told"]
            or pull["author"]["login"] not in DEPENDABOT_LOGINS
            or pull["isCrossRepository"]
            or pull["isDraft"]
            or pull["baseRefName"] != "main"
            or not pull["headRefName"].startswith(ACTION_UPDATES)
            or pull["mergeable"] != "MERGEABLE"
            or not checks_passed(pull["statusCheckRollup"] or [])
        ):
            return
        title = " ".join(str(pull["title"]).split())[:200]
        reasons = await self._update_reasons(slug, repo, number)
        if reasons:
            logger.info("left_to_the_operator pull=%s reason=%s", name, "; ".join(reasons))
            self._mark(key)
            return
        argv = ["pr", "merge", str(number), "-R", slug, "--merge", "--match-head-commit", head]
        try:
            await self._gh(*argv)
        except PullsError as exc:
            logger.info("left_to_the_operator pull=%s reason=%s", name, exc)
            self._mark(key)
            return
        text = f"🔀 {name} merged itself: {title} ({Category.PATCH.title}, from Dependabot)"
        self._tell_once(key, repo, text, {title: pull["url"]})

    # --- Checking and publishing --------------------------------------------------------------

    async def _sandboxed(self, space: Workspace, script: str) -> ProcessResult:
        try:
            return await self.sandbox.run(space.check, script, CHECK_TIMEOUT)
        except (SandboxError, DroidError, OSError) as exc:
            raise BuildError(f"the checks couldn't run: {exc}") from None

    async def _lock(self, space: Workspace, args: str = "") -> None:
        await space.snapshot()
        result = await self._sandboxed(space, f"uv lock --quiet {args}")
        if result.returncode != 0:
            raise BuildError(f"uv lock failed:\n{_tail(result, 6)}")
        space.take_lock()

    async def _check(self, space: Workspace) -> ProcessResult:
        """Run the checks on a copy of what is staged. The staged files are what gets pushed."""
        await space.snapshot()
        return await self._sandboxed(space, _REPOSITORY + CHECKS.get(space.repo, _HOOKED))

    async def _publish(
        self, space: Workspace, owner: str, title: str, body: str, category: Category
    ) -> str:
        """Commit what was checked, push it and open the pull request. Returns its URL."""
        slug = f"{owner}/{space.repo}"
        changes = await space.changes()
        entry: dict[str, Any] = {
            "repo": space.repo,
            "category": int(category),
            "title": title,
            "changes": [asdict(change) for change in changes],
        }
        reasons = self._reasons(entry)
        verdict = (
            "**Needs the operator's approval:** " + "; ".join(reasons) + "."
            if reasons
            else "**Merges itself** once its checks pass."
        )
        await space.git("commit", "--quiet", "-m", f"{title}\n\nBuilt by the T2 factory.")
        head = (await space.git("rev-parse", "HEAD")).strip()
        branch = (await space.git("rev-parse", "--abbrev-ref", "HEAD")).strip()
        await space.git(
            *("-c", "credential.helper=", "-c", f"credential.helper={self.pulls.credentials}"),
            *("push", "--quiet", "--force", self.git_url.format(slug=slug), f"{branch}:{branch}"),
        )
        text = self.root / "body.md"
        text.write_text(
            f"**{category.title}.** {verdict}\n\n{body}\n\n"
            "The repository's checks passed in the Builder's sandbox before this was opened.\n\n"
            "🤖 Built by the T2 factory with [Claude Code](https://claude.com/claude-code)\n",
            "utf-8",
        )
        out = await self._gh(
            *("pr", "create", "-R", slug, "--base", "main", "--head", branch),
            *("--title", title, "--body-file", str(text)),
        )
        url = out.strip().splitlines()[-1]
        entry |= {"number": int(url.rsplit("/", 1)[-1]), "url": url, "head": head}
        entry["itself"] = not reasons
        self.state["pulls"].append(entry)
        self._save()
        return url

    # --- Category 1: vulnerable dependencies --------------------------------------------------

    async def _audit(self, space: Workspace) -> dict[str, dict[str, bool]]:
        """Known vulnerabilities in the lock file: package, then advisory and whether it's fixed.

        t2core is left out because pip-audit rejects its Git link. Its dependencies stay in, and
        t2-core is audited as a repository of its own.
        """
        await space.snapshot()
        every = "--all-packages --no-emit-workspace" if space.repo == "t2-d2" else ""
        result = await self._sandboxed(
            space,
            f"uv export --quiet --frozen {every or '--no-emit-project'} --no-hashes"
            " --no-emit-package t2core --format requirements-txt -o /tmp/requirements.txt"
            " && { uv tool run pip-audit --strict --disable-pip --no-deps"
            " -r /tmp/requirements.txt -f json -o /tmp/audit.json"
            " >/dev/null || true; } && cat /tmp/audit.json",
        )
        try:
            return {
                str(item["name"]): {str(v["id"]): bool(v["fix_versions"]) for v in item["vulns"]}
                for item in json.loads(result.stdout)["dependencies"]
                if item.get("vulns")
            }
        except (ValueError, KeyError, TypeError):
            raise BuildError(f"the audit failed: {_tail(result, 3)}") from None

    async def patch(self, owner: str, repo: str) -> None:
        """Open a pull request that upgrades the repository's vulnerable packages. No model."""
        space = Workspace(self.root, repo, self._run)
        await space.start(self.git_url.format(slug=f"{owner}/{repo}"), "task/patch")
        before = await self._audit(space)
        wanted = [name for name, found in before.items() if any(found.values())]
        after = before
        if wanted:
            if not all(re.fullmatch(r"[A-Za-z0-9._-]+", name) for name in wanted):
                raise BuildError("unexpected package name in the audit")
            await self._lock(space, " ".join(f"--upgrade-package {name}" for name in wanted))
            after = await self._audit(space)
        for name, found in after.items():
            for advisory in found:
                self._tell_once(
                    f"{repo}/{name}/{advisory}",
                    repo,
                    f"⚠️ {repo}: {name} has a known vulnerability ({advisory}) with no fix that "
                    "can be installed yet. New releases are held back for 7 days.",
                )
        fixed = {n: sorted(set(v) - set(after.get(n, {}))) for n, v in before.items()}
        fixed = {name: found for name, found in fixed.items() if found}
        if not fixed:
            return
        digest = hashlib.sha256(json.dumps(fixed, sort_keys=True).encode()).hexdigest()[:8]
        branch = f"task/patch-{digest}"
        slug = f"{owner}/{repo}"
        argv = ["pr", "list", "-R", slug, "--head", branch, "--state", "all", "--json", "number"]
        if json.loads(await self._gh(*argv)):
            return  # already open, or the operator closed it
        await space.git("checkout", "--quiet", "-B", branch)
        await self._lock(space)
        result = await self._check(space)
        if result.returncode != 0:
            names = ", ".join(fixed)
            raise BuildError(f"upgrading {names} fails the checks:\n{_tail(result, 6)}")
        rows = "\n".join(f"- `{name}`: {', '.join(found)}" for name, found in fixed.items())
        category = effective(Category.PATCH, await space.changes())
        title = f"Upgrade {', '.join(fixed)} to fix known vulnerabilities"
        body = f"Fixes:\n\n{rows}\n\nOnly the lock file changes."
        await self._publish(space, owner, title[:200], body, category)

    async def patch_due(self, owner: str) -> bool:
        ok, now = True, datetime.now(UTC)
        for repo in REPOS:
            last = self.state["scanned"].get(repo)
            if last and now - datetime.fromisoformat(last) < PATCH_EVERY:
                continue
            self.state["scanned"][repo] = now.isoformat()
            self._save()
            try:
                await self.patch(owner, repo)
            except (BuildError, PullsError) as exc:
                ok = False
                logger.warning("patch_failed repo=%s error=%s", repo, exc)
                digest = hashlib.sha256(str(exc).encode()).hexdigest()[:8]
                self._tell_once(f"{repo}/patch/{digest}", repo, f"❌ {repo} patching: {exc}")
        return ok

    # --- Issues -------------------------------------------------------------------------------

    async def _claude(self, space: Workspace, prompt: str) -> str:
        path = find_claude(self.claude)
        if path is None:
            raise ClaudeUnavailable("Claude Code isn't installed where the Builder can find it")
        argv = [path, "-p", prompt, "--model", self.model, "--restricted", "--tools", TOOLS]
        argv += ["--permission-mode", "acceptEdits", "--strict-mcp-config"]
        argv += ["--disable-slash-commands", "--no-session-persistence", "--output-format", "json"]
        # Only what Claude Code needs to start: no tokens from this process.
        env = {name: os.environ[name] for name in ("HOME", "USER", "LANG") if name in os.environ}
        env["PATH"] = f"{Path(path).parent}:/usr/local/bin:/usr/bin:/bin"
        try:
            result = await self._run(argv, space.tree, env, CLAUDE_TIMEOUT)
        except DroidError:
            raise BuildError("Claude Code ran out of time") from None
        except OSError as exc:
            raise ClaudeUnavailable(type(exc).__name__) from None
        try:
            answer = dict(json.loads(result.stdout))
        except ValueError:
            raise ClaudeUnavailable(_tail(result, 2) or "no answer") from None
        if result.returncode != 0 or answer.get("is_error"):
            raise ClaudeUnavailable(str(answer.get("result") or answer.get("subtype"))[:300])
        # An @ would notify whoever has that name.
        return str(answer.get("result") or "").replace("@", "@\u200b")[:MAX_SUMMARY_CHARS]

    async def build(self, owner: str, issue: Issue) -> None:
        repo = issue.repos[0]
        claimed = labelled(issue.labels) or Category.FEATURE
        words = re.sub(r"[^a-z0-9]+", "-", issue.title.lower()).strip("-")[:40].strip("-")
        kind = "feature" if claimed is Category.FEATURE else "task"
        branch = f"{kind}/issue-{issue.number}" + (f"-{words}" if words else "")
        space = Workspace(self.root, repo, self._run)
        await space.start(self.git_url.format(slug=f"{owner}/{repo}"), branch)
        prompt = PROMPT.format(
            repo=repo,
            category=claimed.title,
            scope=_SCOPES[claimed],
            number=issue.number,
            title=issue.title,
            body=issue.body,
        )
        summary = await self._claude(space, prompt)
        for attempt in range(1, ROUNDS + 1):
            await space.snapshot()
            changes = await space.changes()
            if not changes:
                raise BuildError(f"nothing was changed. {summary[:1500]}")
            category = effective(claimed, changes)
            if category > Category.FEATURE:
                raise BuildError("the change touches strategy files, which only suggestions may")
            await space.set_series(category)
            await self._lock(space)
            result = await self._check(space)
            if result.returncode == 0:
                break
            if attempt == ROUNDS:
                raise BuildError(f"the checks still fail:\n{_tail(result, 8)}")
            logger.info("build_retry issue=%d round=%d", issue.number, attempt)
            summary = await self._claude(space, prompt + AGAIN.format(output=_tail(result)))
        category = effective(claimed, await space.changes())
        body = f"{summary}\n\nCloses {owner}/t2-hq#{issue.number}"
        await self._publish(space, owner, issue.title, body, category)

    async def build_next(self, owner: str) -> bool:
        now = datetime.now(UTC)
        wait = self.state.get("claude_wait")
        if wait and now < datetime.fromisoformat(wait):
            return True
        today = [at for at in self.state["built"] if at[:10] == now.isoformat()[:10]]
        if len(today) >= self.daily:
            return True
        for issue in await self._issues(owner):
            if not wants_building(issue):
                continue
            why = problem(issue, owner)
            if why:
                key = f"issue/{issue.number}/{why}"
                text = f"⏭️ Issue #{issue.number} isn't being built: {why}.\n{issue.title}"
                self._tell_once(key, "t2-hq", text)
                continue
            break
        else:
            return True
        self.state |= {"built": [*today, now.isoformat()], "building": issue.number}
        self._save()
        await self._label(owner, issue.number, "building", "stuck")
        try:
            await self.build(owner, issue)
        except ClaudeUnavailable as exc:
            # Not the issue's fault, so it keeps its place and doesn't count towards the day.
            self.state |= {"built": today, "claude_wait": (now + CLAUDE_WAIT).isoformat()}
            await self._label(owner, issue.number, "accepted", "building")
            self._tell("t2-hq", f"⏳ Claude Code couldn't run, so building waits 3 hours: {exc}")
            ok = False
        except (BuildError, PullsError) as exc:
            await self._label(owner, issue.number, "stuck", "building")
            self._tell("t2-hq", self._stuck(issue.number, str(exc)))
            ok = False
        else:
            await self._label(owner, issue.number, "in-review", "building")
            ok = True
        self.state["building"] = None
        self._save()
        return ok

    @staticmethod
    def _stuck(number: int, why: str) -> str:
        return (
            f"❌ Issue #{number} is stuck: {why}\n"
            "Edit the issue if it needs it, then remove the stuck label to try again."
        )

    async def recover(self, owner: str) -> None:
        """A build that was cut off, for example by a restart, isn't repeated on its own."""
        number = self.state.get("building")
        if number:
            await self._label(owner, number, "stuck", "building")
            self.state["building"] = None
            self._save()
            self._tell("t2-hq", self._stuck(number, "the build was cut off."))

    async def run_once(self) -> bool:
        """One pass. False if something failed or couldn't be checked."""
        self._load()
        try:
            owner = await self.pulls.owner()
            if await self.pulls.has_open_issue(owner, "t2-hq", "factory:paused"):
                logger.info("builder_paused label=factory:paused")
                return True
            await self.recover(owner)
            await self.merge_ready(owner)
            await self.merge_updates(owner)
            ok = await self.patch_due(owner) if self.patches else True
            return await self.build_next(owner) and ok
        except PullsError as exc:
            logger.warning("builder_failed error=%s", exc)
            return False
