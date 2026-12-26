"""Find the folder that holds the stocks, schedules, strategy and thesis.

Vendored, unchanged, into every app that reads them. The reference copy lives in t2-hq at
``contract/t2config.py``; edit it there and run ``bin/t2-config sync <app>``. See t2-hq's
CONTRACT.md for the rules.

Standard library only, so every app can carry it without new dependencies.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SETTING = "T2_CONFIG_DIR"
USUAL_NAME = "t2-config"

STOCKS = "stocks.yaml"
SCHEDULES = "schedules.yaml"
STRATEGY = "strategy.yaml"
THESIS = "thesis.md"
FILES = (STOCKS, SCHEDULES, STRATEGY, THESIS)


class ConfigFolderError(Exception):
    """The configuration folder, or a file in it, is missing. A configuration error: exit 2."""


@dataclass(frozen=True)
class ConfigFolder:
    """Where an app's configuration is.

    Attributes:
        path: The folder, as an absolute path.
        is_example: True for the made-up example files. Never place a real order on them.
        unused: A ``t2-config`` folder beside the app that isn't being used, because
            ``T2_CONFIG_DIR`` isn't set. Worth telling the operator about.
    """

    path: Path
    is_example: bool
    unused: Path | None = None

    def file(self, name: str) -> Path:
        """The path of one of ``FILES``, such as ``strategy.yaml``."""
        if name not in FILES:
            raise ValueError(f"{name!r} is not a configuration file")
        if not self.is_example:
            return self.path / name
        stem, suffix = name.rsplit(".", 1)
        return self.path / f"{stem}.example.{suffix}"

    def summary(self) -> dict[str, object]:
        """What to record in a run report: which configuration, without its place on the disk."""
        commit = None if self.is_example else _commit(self.path)
        return {"folder": self.path.name, "example": self.is_example, "commit": commit}


def _commit(path: Path) -> str | None:
    """The folder's Git commit, with ``-dirty`` after it for changes that aren't committed."""
    describe = ["git", "-C", str(path), "describe", "--always", "--exclude=*", "--dirty"]
    # Ask about this folder only: not a repository named in Git's own variables (as in a hook), nor
    # one that the folder merely sits inside.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(path.parent)
    try:
        done = subprocess.run(
            describe, capture_output=True, text=True, timeout=10, check=True, env=env
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def find_config(app_dir: Path, setting: str | None, needs: Sequence[str] = FILES) -> ConfigFolder:
    """Find the configuration folder, and check that the files the app needs are there.

    Args:
        app_dir: The app's own folder. A relative setting starts here, wherever the app was
            started from.
        setting: The value of ``T2_CONFIG_DIR``. Without one, the app's ``examples`` are used.
        needs: The files this app reads.

    Raises:
        ConfigFolderError: If the folder or a needed file is missing. A folder that was asked for
            is never replaced by the examples.
    """
    app_dir = app_dir.resolve()
    value = (setting or "").strip()
    if value:
        folder = ConfigFolder((app_dir / Path(value).expanduser()).resolve(), is_example=False)
        source = f"{SETTING}={value}"
    else:
        beside = app_dir.parent / USUAL_NAME
        folder = ConfigFolder(
            app_dir / "examples", is_example=True, unused=beside if beside.is_dir() else None
        )
        source = f"{SETTING} isn't set, so the examples are used"
    if not folder.path.is_dir():
        raise ConfigFolderError(f"no configuration folder at {folder.path} ({source})")
    missing = [str(folder.file(name)) for name in needs if not folder.file(name).is_file()]
    if missing:
        raise ConfigFolderError(f"missing configuration: {', '.join(missing)} ({source})")
    return folder
