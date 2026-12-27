"""Counting versions from the series in VERSION and the release tags."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from t2hq import versions
from t2hq.versions import VersionError, following, gets_deployed, latest, series
from test_deploy_pending import SCRIPT, commit, estate, git

__all__ = ["estate"]  # a fixture


@pytest.mark.parametrize(
    ("wanted", "released", "expected"),
    [
        ((1, 0), "", "v1.0.0"),
        ((0, 4), "v0.4.9", "v0.4.10"),
        ((0, 5), "v0.4.9", "v0.5.0"),
        ((1, 0), "v0.4.9", "v1.0.0"),
        ((0, 4), "v0.5.0", "v0.5.1"),  # never down
    ],
)
def test_the_next_version(wanted: tuple[int, int], released: str, expected: str) -> None:
    assert following(wanted, released) == expected


def test_reading_a_series() -> None:
    assert series("1.4\n") == series("1.4.7") == (1, 4)
    for text in ("", "1", "v1.4", "1.4-beta", "1.4.7.1"):
        with pytest.raises(VersionError):
            series(text)


def test_the_latest_tag_is_by_number() -> None:
    assert latest(["v0.9.0", "v0.10.0", "vnext", "v1.0"]) == "v0.10.0"
    assert latest([]) == ""


def test_what_gets_deployed() -> None:
    for path in ("src/a.py", "uv.lock", "VERSION", "thesis.md", "stocks.yaml", "src/a/prompt.md"):
        assert gets_deployed(path)
    for path in ("README.md", "tests/a.py", "packages/a/tests/b.py", ".github/x.yml", "docs/a.md"):
        assert not gets_deployed(path)


def test_it_runs_by_itself(estate: Path) -> None:
    work = estate / "work/t2-r2"
    (work / "VERSION").write_text("0.3\n")
    commit(work, None)
    argv = [sys.executable, "-I", "-S", str(versions.__file__), str(work)]
    result = subprocess.run(argv, capture_output=True, text=True, check=True)
    assert result.stdout == "v0.1.0 v0.3.0\n"
    (work / "VERSION").write_text("soon\n")
    commit(work, None)
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert result.returncode == 1 and "two numbers" in result.stderr


def release(estate: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """``t2-deploy release`` with a stand-in for uv, so no tests run."""
    uv = estate / "bin/uv"
    uv.parent.mkdir(exist_ok=True)
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{uv.parent}:{os.environ['PATH']}",
        "T2_SRC": str(estate / "src"),
        "T2_APPS": str(estate / "apps"),
        "XDG_CONFIG_HOME": str(estate / "no-config"),
        "T2_SYSTEMCTL": "false",
    }
    argv = [str(SCRIPT), "release", *args]
    return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)


def test_the_deploy_tool_picks_the_version(estate: Path) -> None:
    result = release(estate, "t2-r2")
    assert result.returncode == 1 and "nothing to release since v0.1.0" in result.stderr
    commit(estate / "work/t2-r2", None)
    git("pull", "-q", cwd=estate / "src/t2-r2")
    result = release(estate, "t2-r2", "v0.2.0")
    assert result.returncode == 1 and "the next version is v0.1.1, not v0.2.0" in result.stderr
    result = release(estate, "t2-r2")
    assert result.returncode == 0, result.stderr
    assert git("ls-remote", "--tags", "origin", "v0.1.1", cwd=estate / "src/t2-r2")
