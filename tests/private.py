"""A made-up private configuration for tests: the examples, each with one thing changed."""

from __future__ import annotations

import shutil
from pathlib import Path

from t2hq.t2config import FILES, ConfigFolder
from t2hq.tradeconfig import APP_DIR

CHANGES = {
    "stocks.yaml": ("name: Unilever", "name: Unilever plc"),
    "strategy.yaml": ("min_daily_dip_pct: -5.0", "min_daily_dip_pct: -4.5"),
    "thesis.md": ("ten years", "nine years"),
}


def write_private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    example = ConfigFolder(APP_DIR / "examples", is_example=True)
    for name in FILES:
        shutil.copy(example.file(name), path / name)
    for name, (old, new) in CHANGES.items():
        text = (path / name).read_text()
        assert old in text
        (path / name).write_text(text.replace(old, new, 1))
    return path
