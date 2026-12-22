"""``bin/t2-deploy pending``, against scratch remotes, checkouts and apps."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "bin/t2-deploy"
DROIDS = ("t2-d2", "t2-k2", "t2-bb8", "t2-3po", "t2-r2", "t2-hq")


def git(*args: str, cwd: Path) -> str:
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    return subprocess.run(
        ["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(work: Path, version: str | None, tag: str | None = None) -> None:
    """Commit to the remote's main, with a new version or without one."""
    if version:
        scheduler = work.name == "t2-d2"
        path = work / ("services/scheduler/pyproject.toml" if scheduler else "pyproject.toml")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
    else:
        (work / "notes.txt").write_text("more")
    git("add", ".", cwd=work)
    git("commit", "-q", "-m", "change", cwd=work)
    if tag:
        git("tag", "-a", tag, "-m", tag, cwd=work)
    git("push", "-q", "--follow-tags", "origin", "main", cwd=work)


@pytest.fixture
def estate(tmp_path: Path) -> Path:
    """Every droid at v0.1.0: released, checked out in src/ and deployed in apps/."""
    for name in DROIDS:
        remote = tmp_path / "remotes" / f"{name}.git"
        git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
        for place in ("work", "src", "apps"):
            (tmp_path / place).mkdir(exist_ok=True)
        git("clone", "-q", str(remote), str(tmp_path / "work" / name), cwd=tmp_path)
        git("checkout", "-q", "-B", "main", cwd=tmp_path / "work" / name)
        commit(tmp_path / "work" / name, "0.1.0", "v0.1.0")
        for place in ("src", "apps"):
            git("clone", "-q", str(remote), str(tmp_path / place / name), cwd=tmp_path)
        git("checkout", "-q", "--detach", "v0.1.0", cwd=tmp_path / "apps" / name)
    return tmp_path


def pending(estate: Path) -> tuple[int, dict[str, str]]:
    env = {
        **os.environ,
        "T2_SRC": str(estate / "src"),
        "T2_APPS": str(estate / "apps"),
        "XDG_CONFIG_HOME": str(estate / "no-config"),
        "T2_SYSTEMCTL": "false",
    }
    result = subprocess.run([str(SCRIPT), "pending"], env=env, capture_output=True, text=True)
    lines = [line.split(maxsplit=1) for line in result.stdout.splitlines()]
    return result.returncode, {droid: rest for droid, rest in lines}


def test_says_what_each_droid_needs(estate: Path) -> None:
    work = estate / "work"
    commit(work / "t2-d2", "0.10.0")
    commit(work / "t2-3po", "0.2.0", "v0.2.0")
    commit(work / "t2-k2", None)
    subprocess.run(["rm", "-rf", str(estate / "apps/t2-r2")], check=True)

    before = git("rev-parse", "HEAD", "main", cwd=estate / "src/t2-d2")
    code, found = pending(estate)
    assert code == 0
    assert found == {
        "t2-d2": "v0.10.0 is merged, not released: t2-deploy release t2-d2 v0.10.0",
        "t2-k2": "up to date (v0.1.0); 1 commit(s) on main without a version bump",
        "t2-bb8": "up to date (v0.1.0)",
        "t2-3po": "v0.2.0 is released, v0.1.0 is deployed: t2-deploy deploy t2-3po v0.2.0",
        "t2-r2": "v0.1.0 is released, nothing is deployed: t2-deploy deploy t2-r2 v0.1.0",
        "t2-hq": "up to date (v0.1.0)",
    }
    assert git("rev-parse", "HEAD", "main", cwd=estate / "src/t2-d2") == before
    assert git("describe", "--tags", cwd=estate / "apps/t2-3po") == "v0.1.0"


def test_an_unreachable_repository_is_reported_and_the_rest_checked(estate: Path) -> None:
    git("remote", "set-url", "origin", str(estate / "gone.git"), cwd=estate / "src/t2-k2")
    code, found = pending(estate)
    assert code == 1
    assert found["t2-k2"].startswith("couldn't fetch")
    assert found["t2-hq"] == "up to date (v0.1.0)"
