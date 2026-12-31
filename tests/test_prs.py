"""Opening a pull request for a suggestion, against a local bare repo standing in for GitHub."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import ADVICE, write_exec
from private import write_private
from t2hq.droids import Droids
from t2hq.prs import PullRequestError, PullRequests, repo_slug
from test_configedit import STOCKS, STRATEGY

# Records its arguments; "pr create" prints a URL and remembers the branch, "pr list" finds it.
FAKE_GH = """#!/usr/bin/env bash
dir="$(dirname "$0")"
printf '%s\\n' "$*" >> "$dir/gh.log"
case "$1 $2" in
  "auth git-credential") exit 0 ;;
  "repo view") cat "$dir/private" ;;
  "pr list") head="$(printf '%s\\n' "$@" | grep -A1 -- --head | tail -1)"
             [[ -f "$dir/pr-$(basename "$head")" ]] && cat "$dir/pr-$(basename "$head")"; exit 0 ;;
  "pr view") cat "$dir/state" ;;
  "pr create") head="$(printf '%s\\n' "$@" | grep -A1 -- --head | tail -1)"
               echo "https://github.com/owner/t2-d2/pull/31" | tee "$dir/pr-$(basename "$head")" ;;
esac
"""


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "Test")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "test@example.com")


@pytest.fixture
def github(tmp_path: Path, apps: Path) -> Path:
    """owner/t2-d2 and owner/t2-k2 as bare repos, and deployed apps pointing at them."""
    hub = tmp_path / "github/owner"
    for droid, files in {
        "t2-d2": {"config/stocks.yaml": STOCKS, "config/strategy.yaml": STRATEGY},
        "t2-k2": {"config/strategy.yaml": STRATEGY},
    }.items():
        work = tmp_path / "seed" / droid
        (work / "config").mkdir(parents=True)
        for name, text in files.items():
            (work / name).write_text(text)
        git("init", "-q", "-b", "main", cwd=work)
        git("add", ".", cwd=work)
        git("commit", "-q", "-m", "seed", cwd=work)
        git("clone", "-q", "--bare", str(work), str(hub / f"{droid}.git"), cwd=tmp_path)
        app = apps / droid
        git("init", "-q", cwd=app)
        git("remote", "add", "origin", f"git@github.com:owner/{droid}.git", cwd=app)
    advice = dict(ADVICE)
    k2 = {
        **ADVICE["suggestions"][0],
        "id": "0badc0de",
        "kind": "change_threshold",
        "droid": "t2-k2",
        "file": "config/strategy.yaml",
        "target": "overbought.rsi_min",
        "current": "70",
        "proposed": "75",
        "details": {},
    }
    advice["suggestions"] = [ADVICE["suggestions"][0], k2]
    advice["suggestions"][0] = {
        **advice["suggestions"][0],
        "current": "moderate",
        "proposed": "mild",
    }
    (apps / "t2-3po/var/suggestions/2026-11-22_advice.json").write_text(json.dumps(advice))
    write_exec(tmp_path / "bin/gh", FAKE_GH)
    return tmp_path / "github"


@pytest.fixture
def prs(droids: Droids, github: Path, tmp_path: Path) -> PullRequests:
    return PullRequests(
        droids,
        tmp_path / "state/repos",
        gh=str(tmp_path / "bin/gh"),
        git_url=f"file://{github}/{{slug}}.git",
    )


def test_repo_slug() -> None:
    assert repo_slug("git@github.com:owner/t2-d2.git") == "owner/t2-d2"
    assert repo_slug("https://github.com/owner/t2-k2") == "owner/t2-k2"
    with pytest.raises(PullRequestError):
        repo_slug("https://gitlab.com/owner/x.git")


async def test_opens_a_pull_request_with_exactly_the_change(
    prs: PullRequests, github: Path, tmp_path: Path
) -> None:
    pr = await prs.open("e3a79f4f")
    assert (pr.url, pr.created) == ("https://github.com/owner/t2-d2/pull/31", True)

    bare = github / "owner/t2-d2.git"
    branch = "task/3po-e3a79f4f"
    diff = git("diff", "main", branch, cwd=bare)
    assert "-        strategy: moderate\n+        strategy: mild" in diff
    body = [
        line for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]
    assert body == ["-        strategy: moderate", "+        strategy: mild"]
    message = git("log", "-1", "--format=%B", branch, cwd=bare)
    assert message.startswith("Move TSLA from moderate to mild")
    assert "t2-3po (e3a79f4f)" in message
    assert git("rev-parse", "main", cwd=bare) == git(
        "rev-parse", "main~0", cwd=bare
    )  # main untouched

    log = (tmp_path / "bin/gh.log").read_text()
    create = next(line for line in log.splitlines() if line.startswith("pr create"))
    assert "-R owner/t2-d2 --base main --head task/3po-e3a79f4f" in create
    assert "--title Move TSLA from moderate to mild" in create

    again = await prs.open("e3a79f4f")
    assert again.created is False and again.url == pr.url


async def test_threshold_pull_request_on_t2_k2(prs: PullRequests, github: Path) -> None:
    await prs.open("0badc0de")
    diff = git("diff", "main", "task/3po-0badc0de", cwd=github / "owner/t2-k2.git")
    assert "-  rsi_min: 70.0   # inclusive\n+  rsi_min: 75.0   # inclusive" in diff


async def test_refuses_a_stale_suggestion(prs: PullRequests, github: Path, tmp_path: Path) -> None:
    work = tmp_path / "seed/t2-d2"
    stocks = work / "config/stocks.yaml"
    stocks.write_text(stocks.read_text().replace("strategy: moderate", "strategy: aggressive"))
    git("commit", "-q", "-am", "manual change", cwd=work)
    git("push", "-q", str(github / "owner/t2-d2.git"), "main", cwd=work)

    with pytest.raises(PullRequestError, match="config has changed"):
        await prs.open("e3a79f4f")
    branches = git("branch", "--list", "task/*", cwd=github / "owner/t2-d2.git")
    assert branches == ""


async def test_unknown_suggestion(prs: PullRequests) -> None:
    with pytest.raises(PullRequestError, match="no suggestion deadbeef"):
        await prs.open("deadbeef")


async def test_works_with_a_relative_state_directory(
    droids: Droids, github: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deployed service runs with STATE_DIR=var; git must not nest it under itself."""
    monkeypatch.chdir(tmp_path)
    prs = PullRequests(
        droids,
        Path("var/repos"),
        gh=str(tmp_path / "bin/gh"),
        git_url=f"file://{github}/{{slug}}.git",
    )
    assert (await prs.open("e3a79f4f")).created is True
    assert (tmp_path / "var/repos/t2-d2/.git").is_dir()
    assert not (tmp_path / "var/repos/var").exists()


@pytest.fixture
def private_prs(droids: Droids, github: Path, tmp_path: Path, apps: Path) -> PullRequests:
    """The same, once the droids read t2-config."""
    work = write_private(tmp_path / "seed/t2-config")
    git("init", "-q", "-b", "main", cwd=work)
    git("add", ".", cwd=work)
    git("commit", "-q", "-m", "seed", cwd=work)
    bare = github / "owner/t2-config.git"
    git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
    git("clone", "-q", str(bare), str(apps / "t2-config"), cwd=tmp_path)
    remote = "git@github.com:owner/t2-config.git"
    git("remote", "set-url", "origin", remote, cwd=apps / "t2-config")
    droids.config_dir, droids.home = "../t2-config", apps / "t2-hq"
    (tmp_path / "bin/private").write_text("true")
    return PullRequests(
        droids,
        tmp_path / "state/repos",
        gh=str(tmp_path / "bin/gh"),
        git_url=f"file://{github}/{{slug}}.git",
    )


def suggest(apps: Path, **changes: object) -> None:
    """Replace the stored advice with one suggestion."""
    suggestion = {**ADVICE["suggestions"][0], "id": "0badc0de", "details": {}, **changes}
    path = apps / "t2-3po/var/suggestions/2026-11-22_advice.json"
    path.write_text(json.dumps({**ADVICE, "suggestions": [suggestion]}))


@pytest.mark.parametrize(
    ("droid", "file", "target"),
    [
        ("t2-d2", "config/strategy.yaml", "modes.mild.min_daily_dip_pct"),
        ("t2-k2", "strategy.yaml", "sell.overbought.rsi_min"),
    ],
)
async def test_a_suggestion_goes_to_the_private_repository(
    private_prs: PullRequests,
    github: Path,
    apps: Path,
    tmp_path: Path,
    droid: str,
    file: str,
    target: str,
) -> None:
    """In the old form, with ``config/`` and no section, or in t2-config's own."""
    strategy = yaml.safe_load((apps / "t2-config/strategy.yaml").read_text())
    section = "buy" if droid == "t2-d2" else "sell"
    keys = [section, *target.removeprefix(f"{section}.").split(".")]
    value = strategy
    for key in keys:
        value = value[key]
    new = float(value) - 1
    suggest(
        apps,
        kind="change_threshold",
        droid=droid,
        file=file,
        target=target,
        current=str(value),
        proposed=str(new),
    )
    pr = await private_prs.open("0badc0de")
    assert pr.created
    text = git("show", "task/3po-0badc0de:strategy.yaml", cwd=github / "owner/t2-config.git")
    after = yaml.safe_load(text)
    for key in keys:
        after = after[key]
    assert after == new
    log = (tmp_path / "bin/gh.log").read_text()
    assert "pr create -R owner/t2-config" in log
    assert "owner/t2-d2" not in log and "owner/t2-k2" not in log


@pytest.mark.parametrize("answer", ["false", ""])
async def test_nothing_is_sent_unless_the_repository_is_private(
    private_prs: PullRequests, github: Path, tmp_path: Path, answer: str
) -> None:
    (tmp_path / "bin/private").write_text(answer)
    with pytest.raises(PullRequestError, match="nothing was sent"):
        await private_prs.open("e3a79f4f")
    assert git("branch", "--list", "task/*", cwd=github / "owner/t2-config.git") == ""
    assert "pr " not in (tmp_path / "bin/gh.log").read_text()


async def test_refuses_what_would_make_the_configuration_invalid(
    private_prs: PullRequests, github: Path, apps: Path
) -> None:
    stocks = yaml.safe_load((apps / "t2-config/stocks.yaml").read_text())
    [stock, *_] = stocks["markets"]["uk"]["tickers"]
    change = {"target": stock["symbol"], "current": stock["strategy"]}
    suggest(apps, **change, proposed="no_such_mode")
    with pytest.raises(PullRequestError, match="would make t2-config invalid"):
        await private_prs.open("0badc0de")
    assert git("branch", "--list", "task/*", cwd=github / "owner/t2-config.git") == ""
    suggest(apps, **change, proposed="aggressive")
    assert (await private_prs.open("0badc0de")).created  # the refusal left nothing behind


async def test_a_suggestion_for_the_private_files_waits_for_the_setting(
    prs: PullRequests, apps: Path
) -> None:
    suggest(apps, file="stocks.yaml")
    with pytest.raises(PullRequestError, match="T2_CONFIG_DIR isn't set"):
        await prs.open("0badc0de")


async def test_a_daily_suggestion_only_goes_to_the_private_repository(
    prs: PullRequests, github: Path, tmp_path: Path
) -> None:
    with pytest.raises(PullRequestError, match="no private t2-config"):
        await prs.open("e3a79f4f", daily=True)
    assert git("branch", "--list", "task/*", cwd=github / "owner/t2-d2.git") == ""
    log = tmp_path / "bin/gh.log"
    assert not log.exists() or "pr create" not in log.read_text()


async def test_a_daily_suggestion_says_how_to_answer_it(
    private_prs: PullRequests, github: Path, apps: Path, tmp_path: Path
) -> None:
    stocks = yaml.safe_load((apps / "t2-config/stocks.yaml").read_text())
    [stock, *_] = stocks["markets"]["uk"]["tickers"]
    new = "moderate" if stock["strategy"] != "moderate" else "mild"
    suggest(apps, target=stock["symbol"], current=stock["strategy"], proposed=new)

    pr = await private_prs.open("0badc0de", daily=True)
    assert pr.created and pr.title == f"Move {stock['symbol']} from {stock['strategy']} to {new}"
    diff = git("diff", "main", "task/3po-0badc0de", cwd=github / "owner/t2-config.git")
    changed = [x for x in diff.splitlines() if x[:1] in "+-" and x[:3] not in ("+++", "---")]
    assert len(changed) == 2  # the one line, before and after
    log = (tmp_path / "bin/gh.log").read_text()
    assert "in a daily review" in log and "**Close** to turn it down" in log
    assert "accepted by the operator" not in log
    assert "--state open" in log  # one closed long ago doesn't stop a new one

    (tmp_path / "bin/state").write_text("MERGED\n")
    assert await private_prs.state(pr.url) == "MERGED"
