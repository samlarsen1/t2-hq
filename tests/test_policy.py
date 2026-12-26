"""What each category of change may do on its own."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from t2hq.config import Settings
from t2hq.policy import (
    LABELS,
    MAX_IMPROVEMENT_LINES,
    REPOS,
    TRADING_REPOS,
    Category,
    FileChange,
    approval_reasons,
    config_category,
    effective,
    labelled,
)

ROOT = Path(__file__).parent.parent
ON = (Category.PATCH, Category.IMPROVEMENT)
VERSION = [FileChange("pyproject.toml", 1, 1), FileChange("uv.lock", 1, 1)]
CODE = [FileChange("src/t2r2/ledger.py", 20, 5), FileChange("tests/test_ledger.py", 9, 0), *VERSION]


def reasons(category: Category, *changes: FileChange, repo: str = "t2-r2") -> list[str]:
    return approval_reasons(repo, category, changes, ON, set(REPOS) - TRADING_REPOS)


def test_small_changes_merge_themselves_only_when_switched_on() -> None:
    assert reasons(Category.IMPROVEMENT, *CODE) == []
    patch = [FileChange("pyproject.toml", 1, 1), FileChange("uv.lock", 40, 40)]
    assert reasons(Category.PATCH, *patch) == []
    assert approval_reasons("t2-r2", Category.PATCH, patch, (), REPOS) == [
        "automatic merging is off for category 1"
    ]
    assert reasons(Category.PATCH, *patch, repo="t2-d2") == ["automatic merging is off for t2-d2"]


@pytest.mark.parametrize("category", [Category.FEATURE, Category.CONFIG, Category.THESIS])
def test_the_rest_always_needs_approval(category: Category) -> None:
    assert approval_reasons("t2-r2", category, CODE, list(Category), REPOS) == [
        f"category {category.value} always needs your approval"
    ]


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (FileChange(".github/workflows/ci.yml", 1, 1), "guarded"),
        (FileChange("CLAUDE.md", 1, 0), "guarded"),
        (FileChange("src/t2r2/t212.py", 1, 0), "guarded"),
        (FileChange("src/t2hq/policy.py", 1, 0), "guarded"),
        (FileChange("deploy/systemd/t2r2.timer", 1, 1), "guarded"),
        (FileChange("pyproject.toml", 2, 1), "dependencies"),
        (FileChange("uv.lock", 9, 1), "dependencies"),
        (FileChange("tests/test_ledger.py", 5, 1), "tests"),
        (FileChange("src/t2r2/ledger.py", MAX_IMPROVEMENT_LINES, 1), "large"),
    ],
)
def test_an_improvement_that_needs_eyes(change: FileChange, why: str) -> None:
    found = reasons(Category.IMPROVEMENT, change)
    assert len(found) == 1 and why in found[0]


def test_every_guarded_module_exists() -> None:
    """So a renamed module doesn't quietly lose its guard."""
    from t2hq.policy import _GUARDED

    for pattern in _GUARDED:
        if pattern.startswith("src/"):
            assert (ROOT / pattern).is_file(), pattern


def test_what_is_touched_raises_the_category() -> None:
    lock = FileChange("uv.lock", 3, 3)
    assert effective(Category.PATCH, [lock]) is Category.PATCH
    assert effective(Category.PATCH, [lock, *CODE]) is Category.IMPROVEMENT
    assert effective(Category.FEATURE, [lock]) is Category.FEATURE
    assert effective(Category.PATCH, [FileChange("config/stocks.yaml", 1, 1)]) is Category.CONFIG
    for path in ("config/strategy.yaml", "theses/macro/core.md"):
        assert effective(Category.IMPROVEMENT, [FileChange(path, 1, 1)]) is Category.THESIS
    assert labelled({"cat:1-patch", "cat:3-feature", "idea"}) is Category.FEATURE
    assert labelled({"idea"}) is None


def test_labels_exist() -> None:
    names = {label["name"] for label in json.loads((ROOT / ".github/labels.json").read_text())}
    assert set(LABELS) | {"stuck"} <= names


def test_settings() -> None:
    def make(**values: str) -> Settings:
        return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]

    assert make().auto_merge_categories == []
    assert not TRADING_REPOS & set(make().auto_merge_repo_names)
    assert make(auto_merge="1, 2").auto_merge_categories == list(ON)
    for bad in ({"auto_merge": "3"}, {"auto_merge": "all"}, {"auto_merge_repos": "t2-x"}):
        with pytest.raises(ValidationError):
            make(**bad)


def test_the_private_configuration_is_the_operators() -> None:
    assert config_category("stocks.yaml") == config_category("schedules.yaml") == Category.CONFIG
    assert config_category("strategy.yaml") == config_category("thesis.md") == Category.THESIS
    assert "t2-config" not in REPOS  # the Builder and the Finder have no business there
