"""The Builder, against scratch remotes, with stand-ins for GitHub, Claude Code and the sandbox."""

from __future__ import annotations

import json
import os
import pwd
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from t2hq.builder import Builder, Issue, find_claude, problem, update_key, wants_building
from t2hq.droids import DroidError, Droids, ProcessResult, run_process
from t2hq.policy import REPOS, TRADING_REPOS, Category
from t2hq.pulls import Pulls, PullsError
from t2hq.sandbox import Sandbox
from test_deploy_pending import git

GREEN = [{"conclusion": "SUCCESS"}]


class FakePulls(Pulls):
    """GitHub, in memory."""

    def __init__(self, droids: Droids) -> None:
        super().__init__(droids)
        self.paused = False
        self.issues: list[dict[str, Any]] = []
        self.pulls: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, ...]] = []
        self.bodies: list[str] = []
        self.closed_branches: set[str] = set()
        self.refuse_merge = False
        self.updates: dict[str, dict[str, Any]] = {}  # Dependabot's, by repository
        self.api: dict[str, Any] = {}

    async def owner(self) -> str:
        return "owner"

    async def has_open_issue(self, owner: str, repo: str, label: str) -> bool:
        assert (owner, repo, label) == ("owner", "t2-hq", "factory:paused")
        return self.paused

    def issue(self, *labels: str, author: str = "owner", title: str = "Do a thing") -> int:
        number = len(self.issues) + 1
        names = [{"name": name} for name in labels]
        self.issues.append(
            {"number": number, "title": title, "body": "Why", "author": {"login": author}}
            | {"labels": names}
        )
        return number

    def labels(self, number: int) -> set[str]:
        return {label["name"] for label in self.issues[number - 1]["labels"]}

    async def gh_cmd(self, *args: str, timeout: float = 120) -> str:
        self.calls.append(args)
        option = dict(zip(args, args[1:], strict=False))
        match args[:2]:
            case ("issue", "list"):
                return json.dumps(self.issues)
            case ("issue", "edit"):
                names = self.labels(int(args[2])) | {option["--add-label"]}
                names -= {option["--remove-label"]}
                self.issues[int(args[2]) - 1]["labels"] = [{"name": n} for n in sorted(names)]
            case ("api", _):
                return json.dumps(self.api[args[1]])
            case ("pr", "list") if "--author" in option:
                assert option["--author"] == "app/dependabot"
                update = self.updates.get(option["-R"].split("/")[1])
                return json.dumps([update] if update and update["state"] == "OPEN" else [])
            case ("pr", "merge") if args[2] == "17":
                update = self.updates[option["-R"].split("/")[1]]
                if self.refuse_merge:
                    raise PullsError("not allowed")
                assert option["--match-head-commit"] == update["headRefOid"]
                update["state"] = "MERGED"
            case ("pr", "list"):
                return json.dumps([1] if option["--head"] in self.closed_branches else [])
            case ("pr", "create"):
                self.bodies.append(Path(option["--body-file"]).read_text())
                number = str(len(self.pulls) + 1)
                self.pulls[number] = {
                    **{"state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE"},
                    **{"statusCheckRollup": GREEN, "branch": option["--head"]},
                    **{"headRefOid": "", "title": option["--title"]},
                }
                return f"https://github.com/{option['-R']}/pull/{number}\n"
            case ("pr", "view"):
                return json.dumps(self.pulls[args[2]])
            case ("pr", "merge"):
                if self.refuse_merge:
                    raise PullsError("not allowed")
                assert option["--match-head-commit"] == self.pulls[args[2]]["headRefOid"]
                self.pulls[args[2]]["state"] = "MERGED"
        return ""

    def merges(self) -> int:
        return sum(call[:2] == ("pr", "merge") for call in self.calls)


class FakeSandbox(Sandbox):
    """Runs nothing. ``failures`` checks fail first; ``audits`` are what pip-audit finds in turn."""

    failures = 0
    audits: list[dict[str, dict[str, list[str]]]] = []

    def __init__(self, cache: Path) -> None:
        super().__init__(cache)
        self.scripts: list[str] = []

    async def run(self, work: Path, script: str, timeout: float) -> ProcessResult:
        self.scripts.append(script)
        assert not (work / ".git").exists()
        if script.startswith("uv lock"):
            (work / "uv.lock").write_text("changed\n")
        elif "pip-audit --strict" in script:
            found = self.audits.pop(0) if self.audits else {}
            rows = [
                {"name": n, "version": "1", "vulns": [{"id": i, "fix_versions": f} for i, f in v]}
                for n, v in ((n, v.items()) for n, v in found.items())
            ]
            return ProcessResult(0, json.dumps({"dependencies": rows}), "")
        elif self.failures:
            self.failures -= 1
            return ProcessResult(1, "FAILED test_x", "")
        return ProcessResult(0, "", "")


class Setup:
    def __init__(self, root: Path) -> None:
        self.root = root
        for name in REPOS:
            remote = root / f"remotes/owner/{name}.git"
            git("init", "-q", "--bare", "-b", "main", str(remote), cwd=root)
            work = root / "seed" / name
            files = {
                "pyproject.toml": '[project]\nname = "x"\nversion = "1.2.3"\n',
                "services/scheduler/pyproject.toml": '[project]\nname = "x"\nversion = "4.5.6"\n',
                "uv.lock": "lock\n",
                "src/a.py": "one\n",
                "config/stocks.yaml": "a: 1\n",
                ".gitignore": ".env\n",
            }
            for path, text in files.items():
                (work / path).parent.mkdir(parents=True, exist_ok=True)
                (work / path).write_text(text)
            git("init", "-q", "-b", "main", cwd=work)
            git("add", ".", cwd=work)
            git("commit", "-q", "-m", "first", cwd=work)
            git("push", "-q", str(remote), "main", cwd=work)
        self.pulls = FakePulls(Droids(root / "apps", root / "state"))
        self.sandbox = FakeSandbox(root / "cache")
        self.claude = root / "claude"
        self.claude.write_text("")
        self.claude.chmod(0o755)
        self.prompts: list[str] = []
        self.argv: list[str] = []
        self.env: dict[str, str] = {}
        self.write: Callable[[Path], object] = lambda tree: (tree / "src/a.py").write_text(
            f"two {len(self.prompts)}\n"
        )
        self.answer: dict[str, Any] = {"result": "Did it. Thanks @someone"}
        self.timeout = False
        self.builder = self.make()

    def make(self, *categories: Category, **options: Any) -> Builder:
        self.builder = Builder(
            self.pulls,
            self.sandbox,
            self.root / "state",
            auto_merge=categories,
            auto_merge_repos=set(REPOS) - TRADING_REPOS,
            claude=str(self.claude),
            git_url=f"{self.root}/remotes/{{slug}}.git",
            runner=self.run,
            **({"patches": False} | options),
        )
        return self.builder

    async def run(
        self, argv: Sequence[str], cwd: Path, env: dict[str, str], timeout: float
    ) -> ProcessResult:
        if argv[0] != str(self.claude):
            return await run_process(argv, cwd, env, timeout)
        if self.timeout:
            raise DroidError("timed out")
        self.argv, self.env = list(argv), env
        self.prompts.append(argv[2])
        assert not (cwd / ".git").exists()
        self.write(cwd)
        return ProcessResult(0, json.dumps(self.answer), "")

    def messages(self) -> list[str]:
        paths = sorted((self.root / "state/deploys").glob("*.json"))
        return [json.loads(path.read_text())["text"] for path in paths]

    def show(self, repo: str, branch: str, path: str) -> str:
        return git("show", f"{branch}:{path}", cwd=self.root / f"remotes/owner/{repo}.git")

    def pushed(self) -> None:
        """Tell the fake GitHub which commit the newest pull request is at."""
        number, pull = list(self.pulls.pulls.items())[-1]
        entry = next(e for e in self.builder.state["pulls"] if str(e["number"]) == number)
        remote = self.root / f"remotes/owner/{entry['repo']}.git"
        pull["headRefOid"] = git("rev-parse", pull["branch"], cwd=remote)


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "Test")
        monkeypatch.setenv(f"{name}_EMAIL", "test@example.com")
    monkeypatch.setenv("GH_TOKEN", "secret")
    return Setup(tmp_path)


async def test_an_improvement_is_built_checked_and_merged(setup: Setup) -> None:
    number = setup.pulls.issue("cat:2-improvement", "repo:t2-r2", title="Tidy: the `ledger`!")
    builder = setup.make(Category.IMPROVEMENT)
    setup.sandbox.failures = 1
    assert await builder.run_once()

    branch = f"task/issue-{number}-tidy-the-ledger"
    assert setup.show("t2-r2", branch, "src/a.py") == "two 2"  # the second round's
    assert 'version = "1.2.3"' in setup.show("t2-r2", branch, "pyproject.toml")
    assert "changed" in setup.show("t2-r2", branch, "uv.lock")
    assert "FAILED test_x" in setup.prompts[1] and "FAILED" not in setup.prompts[0]
    assert setup.pulls.labels(number) >= {"in-review"}
    assert "building" not in setup.pulls.labels(number)
    body = setup.pulls.bodies[0]
    assert "Merges itself" in body and f"Closes owner/t2-hq#{number}" in body
    assert "@someone" not in body  # nobody is notified
    # Claude Code gets no shell and none of this process's tokens.
    assert setup.argv[setup.argv.index("--tools") + 1] == "Read,Edit,Write,Glob,Grep"
    assert "--restricted" in setup.argv and "GH_TOKEN" not in setup.env

    setup.pushed()
    pull = setup.pulls.pulls["1"]
    pull["statusCheckRollup"] = [{"conclusion": ""}]
    assert await builder.run_once() and setup.pulls.merges() == 0  # still running
    pull["statusCheckRollup"] = GREEN
    assert await builder.run_once() and setup.pulls.merges() == 1
    assert "merged itself" in setup.messages()[-1]
    assert await builder.run_once() and setup.pulls.merges() == 1


async def test_nothing_merges_itself_by_default(setup: Setup) -> None:
    setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    assert await setup.builder.run_once()
    setup.pushed()
    assert await setup.builder.run_once()
    assert setup.pulls.merges() == 0
    assert "automatic merging is off for category 2" in setup.pulls.bodies[0]


async def test_a_feature_waits_for_acceptance_and_then_for_approval(setup: Setup) -> None:
    number = setup.pulls.issue("cat:3-feature", "repo:t2-r2", "idea")
    builder = setup.make(Category.PATCH, Category.IMPROVEMENT)
    assert await builder.run_once() and not setup.prompts
    setup.pulls.issues[0]["labels"].append({"name": "accepted"})
    assert await builder.run_once()
    branch = f"feature/issue-{number}-do-a-thing"
    assert 'version = "1.3.0"' in setup.show("t2-r2", branch, "pyproject.toml")
    setup.pushed()
    assert await builder.run_once() and setup.pulls.merges() == 0


async def test_a_pull_request_someone_changed_is_the_operators(setup: Setup) -> None:
    setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    builder = setup.make(Category.IMPROVEMENT)
    await builder.run_once()
    setup.pulls.pulls["1"]["headRefOid"] = "another commit"
    await builder.run_once()
    setup.pushed()
    await builder.run_once()
    assert setup.pulls.merges() == 0
    assert builder.state["pulls"][0]["yours"] and setup.messages() == []


async def test_a_refused_merge_is_not_repeated(setup: Setup) -> None:
    setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    builder = setup.make(Category.IMPROVEMENT)
    await builder.run_once()
    setup.pushed()
    setup.pulls.refuse_merge = True
    await builder.run_once()
    await builder.run_once()
    assert setup.pulls.merges() == 1 and setup.messages() == []
    assert builder.state["pulls"][0]["itself"] and builder.state["pulls"][0]["yours"]


async def test_strategy_files_stop_a_build(setup: Setup) -> None:
    number = setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    setup.write = lambda tree: (tree / "config/stocks.yaml").write_text("a: 2\n")
    assert not await setup.builder.run_once()
    assert "stuck" in setup.pulls.labels(number) and not setup.pulls.pulls
    assert "strategy files" in setup.messages()[-1]
    assert await setup.builder.run_once() and len(setup.prompts) == 1  # not again


async def test_failures_leave_the_issue_stuck(setup: Setup) -> None:
    first = setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    setup.sandbox.failures = 99
    assert not await setup.builder.run_once()
    assert len(setup.prompts) == 3 and "stuck" in setup.pulls.labels(first)

    second = setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    setup.write = lambda tree: None
    assert not await setup.builder.run_once()
    assert "nothing was changed" in setup.messages()[-1]
    assert "stuck" in setup.pulls.labels(second) and not setup.pulls.pulls


async def test_the_daily_limit(setup: Setup) -> None:
    for _ in range(3):
        setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    for _ in range(3):
        await setup.builder.run_once()
    assert len(setup.pulls.pulls) == 2


async def test_claude_being_unavailable_costs_the_issue_nothing(setup: Setup) -> None:
    number = setup.pulls.issue("accepted", "cat:3-feature", "repo:t2-r2")
    setup.answer = {"is_error": True, "result": "usage limit reached"}
    assert not await setup.builder.run_once()
    assert setup.pulls.labels(number) == {"accepted", "cat:3-feature", "repo:t2-r2"}
    assert setup.builder.state["built"] == [] and "usage limit" in setup.messages()[-1]
    assert await setup.builder.run_once() and len(setup.prompts) == 1  # waits

    setup.builder.state["claude_wait"] = None
    setup.builder._save()
    setup.timeout = True
    assert not await setup.builder.run_once()
    assert "stuck" in setup.pulls.labels(number)


async def test_a_build_that_was_cut_off_is_not_repeated(setup: Setup) -> None:
    number = setup.pulls.issue("building", "accepted", "repo:t2-r2")
    setup.builder._load()
    setup.builder.state["building"] = number
    setup.builder._save()
    assert await setup.builder.run_once()
    assert "stuck" in setup.pulls.labels(number) and not setup.prompts


async def test_paused(setup: Setup) -> None:
    setup.pulls.issue("cat:2-improvement", "repo:t2-r2")
    setup.pulls.paused = True
    assert await setup.make(patches=True).run_once()
    assert setup.pulls.calls == [] and setup.sandbox.scripts == []


async def test_vulnerable_packages_are_upgraded(setup: Setup) -> None:
    builder = setup.make(Category.PATCH, patches=True, daily=0)
    bad = {"lib": {"CVE-1": ["2.0"], "CVE-2": []}}
    left: dict[str, dict[str, list[str]]] = {"lib": {"CVE-2": []}}
    setup.sandbox.audits = [bad, left]  # t2-hq comes first; the rest have none
    assert await builder.run_once()
    assert "uv lock --quiet --upgrade-package lib" in setup.sandbox.scripts
    pull = setup.pulls.pulls["1"]
    assert pull["title"] == "Upgrade lib to fix known vulnerabilities"
    assert 'version = "1.2.3"' in setup.show("t2-hq", pull["branch"], "pyproject.toml")
    assert "CVE-1" in setup.pulls.bodies[0] and "CVE-2" not in setup.pulls.bodies[0]
    assert "CVE-2" in setup.messages()[0] and not setup.prompts
    scans = len(setup.sandbox.scripts)
    assert await builder.run_once() and len(setup.sandbox.scripts) == scans  # once a day


async def test_audits_leave_out_the_git_linked_t2core(setup: Setup) -> None:
    assert await setup.make(patches=True, daily=0).run_once()
    audits = [script for script in setup.sandbox.scripts if "pip-audit --strict" in script]
    assert len(audits) == len(REPOS)
    assert all("--no-emit-package t2core " in script for script in audits)


async def test_a_patch_the_operator_closed_stays_closed(setup: Setup) -> None:
    builder = setup.make(patches=True, daily=0)
    setup.sandbox.audits = [{"lib": {"CVE-1": ["2.0"]}}, {}]
    await builder.run_once()
    setup.pulls.closed_branches = {setup.pulls.pulls["1"]["branch"]}
    builder.state["scanned"] = {}
    builder._save()
    setup.sandbox.audits = [{"lib": {"CVE-1": ["2.0"]}}, {}]
    assert await builder.run_once() and len(setup.pulls.pulls) == 1


def issue(*labels: str, author: str = "owner") -> Issue:
    return Issue(1, "t", "b", author, frozenset(labels))


def test_which_issues_are_built() -> None:
    assert problem(issue("accepted", "repo:t2-r2"), "owner") is None
    for bad, why in [
        (issue("accepted", "repo:t2-r2", author="stranger"), "someone else"),
        (issue("accepted", "repo:t2-r2", "cat:4-config"), "suggestions"),
        (issue("accepted", "repo:t2-r2", "cat:5-thesis"), "suggestions"),
        (issue("accepted", "repo:t2-r2", "risk:trading"), "risk:trading"),
        (issue("accepted"), "exactly one"),
        (issue("accepted", "repo:t2-r2", "repo:t2-hq"), "exactly one"),
        (issue("accepted", "repo:t2-d2"), "places orders"),
    ]:
        assert why in str(problem(bad, "owner"))
    assert wants_building(issue("cat:1-patch"))
    assert not wants_building(issue("cat:4-config"))
    assert not wants_building(issue("repo:t2-r2"))
    assert not wants_building(issue("cat:2-improvement", "stuck"))


async def test_a_strangers_issue_never_reaches_claude(setup: Setup) -> None:
    setup.pulls.issue("accepted", "cat:2-improvement", "repo:t2-r2", author="stranger")
    assert await setup.builder.run_once() and await setup.builder.run_once()
    assert not setup.prompts and len(setup.messages()) == 1


@pytest.mark.parametrize(
    ("label", "version"), [("cat:2-improvement", "1.9"), ("cat:3-feature", "1.10")]
)
async def test_only_a_feature_raises_a_version_file(setup: Setup, label: str, version: str) -> None:
    work = setup.root / "seed/t2-r2"
    (work / "VERSION").write_text("1.9\n")
    git("add", ".", cwd=work)
    git("commit", "-q", "-m", "version", cwd=work)
    git("push", "-q", str(setup.root / "remotes/owner/t2-r2.git"), "main", cwd=work)

    def write(tree: Path) -> None:
        (tree / "src/a.py").write_text("two\n")
        (tree / "VERSION").write_text("7.0\n")  # what the model says doesn't matter

    setup.write = write
    setup.pulls.issue(label, "accepted", "repo:t2-r2")
    assert await setup.make().run_once()
    branch = setup.pulls.pulls["1"]["branch"]
    assert setup.show("t2-r2", branch, "VERSION") == version
    assert 'version = "1.2.3"' in setup.show("t2-r2", branch, "pyproject.toml")


def test_finds_claude_under_a_version_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    assert find_claude("claude-code-test") is None
    path = tmp_path / ".config/nvm/versions/node/v1/bin/claude"
    path.parent.mkdir(parents=True)
    path.touch()
    assert find_claude("claude-code-test") == str(path)


def test_the_sandbox_hides_the_home_directory(tmp_path: Path) -> None:
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap isn't installed")
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "cache").mkdir()
    # Not $HOME: the Builder runs these tests in a sandbox where that is /tmp, which always exists.
    home = pwd.getpwuid(os.getuid()).pw_dir
    script = f"touch made; ls {home} {tmp_path} /run/user; env; ls -A /run"
    argv = Sandbox(tmp_path / "cache").argv(work, script)
    env = {**os.environ, "GH_TOKEN": "secret"}
    result = subprocess.run(argv, env=env, capture_output=True, text=True)
    if "Operation not permitted" in result.stderr or "setting up uid map" in result.stderr:
        pytest.skip("user namespaces are off here")
    assert (work / "made").exists()
    assert result.stderr.count("No such file or directory") == 3
    assert "secret" not in result.stdout and "HOME=/tmp" in result.stdout
    assert "UV_PYTHON=3.12" in result.stdout and "UV_CONCURRENT_BUILDS=1" in result.stdout


def dependabot(pulls: FakePulls, repo: str = "t2-3po") -> tuple[dict[str, Any], dict[str, Any]]:
    """An open update of one pinned action. Returns the pull request and its changed file."""
    old, new = "a" * 40, "b" * 40
    pull = {
        **{"state": "OPEN", "number": 17, "title": "Bump some/action", "url": "https://x/17"},
        **{"author": {"login": "app/dependabot"}, "isDraft": False, "isCrossRepository": False},
        **{"baseRefName": "main", "headRefName": "dependabot/github_actions/some/action-1.3.0"},
        **{"headRefOid": "c" * 40, "mergeable": "MERGEABLE", "statusCheckRollup": GREEN},
    }
    file = {
        **{"filename": ".github/workflows/ci.yml", "status": "modified"},
        **{"additions": 1, "deletions": 1},
        "patch": f"@@ -1 +1 @@\n-  uses: some/action@{old} # v1.2.3\n"
        f"+  uses: some/action@{new} # v1.3.0",
    }
    commit = {
        **{"author": {"login": "dependabot[bot]"}, "committer": {"login": "web-flow"}},
        "commit": {"verification": {"verified": True}},
    }
    path = f"repos/owner/{repo}/pulls/17"
    pulls.updates[repo] = pull
    pulls.api[f"{path}/commits?per_page=100"] = [commit]
    pulls.api[f"{path}/files?per_page=100"] = [file]
    pulls.api["repos/some/action/commits/v1.3.0"] = {"sha": new}
    return pull, file


async def test_a_dependabot_update_merges_itself_once_its_checks_pass(setup: Setup) -> None:
    pull, _ = dependabot(setup.pulls)
    pull["statusCheckRollup"] = [{"conclusion": ""}]
    builder = setup.make(Category.PATCH)
    assert await builder.run_once() and setup.pulls.merges() == 0  # still running
    pull["statusCheckRollup"] = GREEN
    assert await builder.run_once() and await builder.run_once()
    assert setup.pulls.merges() == 1
    [message] = setup.messages()
    assert "t2-3po #17 merged itself: " in message
    assert message.endswith("(Category 1: patch, from Dependabot)")


async def test_a_dependabot_update_follows_the_same_switches(setup: Setup) -> None:
    dependabot(setup.pulls)
    dependabot(setup.pulls, "t2-d2")
    await setup.make().run_once()
    await setup.make(Category.IMPROVEMENT).run_once()
    assert setup.pulls.merges() == 0
    await setup.make(Category.PATCH).run_once()
    assert setup.pulls.updates["t2-3po"]["state"] == "MERGED"
    assert setup.pulls.updates["t2-d2"]["state"] == "OPEN"  # it places orders


@pytest.mark.parametrize("case", ["person", "unsigned", "code", "major", "wrong commit"])
async def test_an_unusual_dependabot_update_is_the_operators(setup: Setup, case: str) -> None:
    _, file = dependabot(setup.pulls)
    [commit] = setup.pulls.api["repos/owner/t2-3po/pulls/17/commits?per_page=100"]
    if case == "person":
        commit["author"] = {"login": "someone"}
    elif case == "unsigned":
        commit["commit"]["verification"]["verified"] = False
    elif case == "code":
        file["filename"] = "src/a.py"
    elif case == "major":
        file["patch"] = file["patch"].replace("v1.3.0", "v2.0.0")
    else:
        setup.pulls.api["repos/some/action/commits/v1.3.0"] = {"sha": "d" * 40}
    builder = setup.make(Category.PATCH)
    assert await builder.run_once() and await builder.run_once()
    assert setup.pulls.merges() == 0
    assert setup.messages() == []
    assert builder.state["told"] == [update_key("t2-3po", 17, "c" * 40)]  # the watcher reads this


async def test_a_refused_dependabot_merge_is_not_repeated(setup: Setup) -> None:
    dependabot(setup.pulls)
    setup.pulls.refuse_merge = True
    builder = setup.make(Category.PATCH)
    assert await builder.run_once() and await builder.run_once()
    assert setup.pulls.merges() == 1
    assert setup.messages() == []
    assert builder.state["told"] == [update_key("t2-3po", 17, "c" * 40)]
