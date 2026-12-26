"""Tests for the reference copy of the module that finds the configuration folder."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import t2config as c


@pytest.fixture
def app(tmp_path: Path) -> Path:
    """An app with examples, beside a filled-in t2-config."""
    app = tmp_path / "t2-d2"
    (app / "examples").mkdir(parents=True)
    (tmp_path / "t2-config").mkdir()
    for name in c.FILES:
        stem, suffix = name.rsplit(".", 1)
        (app / "examples" / f"{stem}.example.{suffix}").write_text("example")
        (tmp_path / "t2-config" / name).write_text("mine")
    return app


def test_a_relative_path_starts_at_the_app_not_the_working_directory(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "a" / "b"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    folder = c.find_config(app, "../t2-config")
    assert folder.path == (tmp_path / "t2-config").resolve()
    assert not folder.is_example
    assert folder.file(c.STRATEGY).read_text() == "mine"


def test_a_full_path_works(app: Path, tmp_path: Path) -> None:
    assert c.find_config(app, str(tmp_path / "t2-config")).file(c.THESIS).read_text() == "mine"


@pytest.mark.parametrize("setting", [None, "", "  "])
def test_without_a_setting_the_examples_are_used_and_the_neighbour_is_mentioned(
    app: Path, tmp_path: Path, setting: str | None
) -> None:
    folder = c.find_config(app, setting)
    assert folder.is_example
    assert folder.file(c.STOCKS).read_text() == "example"
    assert folder.unused == tmp_path.resolve() / "t2-config"


def test_a_wrong_folder_stops_and_never_falls_back(app: Path, tmp_path: Path) -> None:
    with pytest.raises(c.ConfigFolderError, match="t2-confg"):
        c.find_config(app, "../t2-confg")
    # The examples can't be passed off as real configuration either: their names differ.
    with pytest.raises(c.ConfigFolderError, match="missing"):
        c.find_config(app, "examples")


def test_only_the_files_an_app_needs_must_be_there(app: Path, tmp_path: Path) -> None:
    (tmp_path / "t2-config" / c.THESIS).unlink()
    c.find_config(app, "../t2-config", needs=[c.STOCKS, c.STRATEGY])
    with pytest.raises(c.ConfigFolderError, match="thesis.md"):
        c.find_config(app, "../t2-config")


def test_only_known_files_can_be_asked_for(app: Path) -> None:
    with pytest.raises(ValueError):
        c.find_config(app, None).file("../.env")


def test_a_report_names_the_commit_but_not_the_place(app: Path, tmp_path: Path) -> None:
    folder = c.find_config(app, "../t2-config")
    assert folder.summary() == {"folder": "t2-config", "example": False, "commit": None}

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", str(folder.path), *identity, *args], check=True)

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "x")
    commit = str(folder.summary()["commit"])
    assert len(commit) >= 7 and "dirty" not in commit
    folder.file(c.STOCKS).write_text("changed")
    assert folder.summary()["commit"] == f"{commit}-dirty"
    assert c.find_config(app, None).summary()["example"] is True
