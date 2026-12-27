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
    gets_deployed,
    labelled,
    pinned_update,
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


WORKFLOW = ".github/workflows/ci.yml"
OLD_PIN = f"-      - uses: some/action@{'a' * 40} # v1.2.3"
NEW_PIN = f"+      - uses: some/action@{'b' * 40} # v1.3.0"


def pins(*lines: str, path: str = WORKFLOW) -> list[tuple[str, str]] | None:
    added = sum(line.startswith("+") for line in lines)
    change = FileChange(path, added, sum(line.startswith("-") for line in lines))
    found = pinned_update(change, "\n".join(["@@ -1,2 +1,2 @@", " jobs:", *lines]))
    return None if found is None else [(pin.repo, pin.tag) for pin in found]


def test_a_newer_release_of_a_pinned_action_is_recognised() -> None:
    assert pins(OLD_PIN, NEW_PIN) == [("some/action", "v1.3.0")]
    old, new = (line.replace("some/action", "some/action/sub") for line in (OLD_PIN, NEW_PIN))
    assert pins(old, new) == [("some/action", "v1.3.0")]


@pytest.mark.parametrize(
    "lines",
    [
        (),
        (OLD_PIN, NEW_PIN.replace("v1.3.0", "v2.0.0")),  # a new major version
        (OLD_PIN, NEW_PIN.replace("v1.3.0", "v1.2.2")),  # older
        (OLD_PIN, NEW_PIN.replace("some/action", "other/action")),
        (OLD_PIN, NEW_PIN.replace("b" * 40, "v1.3.0")),  # not a commit
        (OLD_PIN, NEW_PIN.replace("  - uses", "- uses")),
        (OLD_PIN, NEW_PIN + "; curl example.com"),
        (OLD_PIN, NEW_PIN, "+      - run: something"),
        (OLD_PIN, "-permissions: {}", NEW_PIN, "+permissions: write-all"),
    ],
)
def test_any_other_workflow_change_is_not(lines: tuple[str, ...]) -> None:
    assert pins(*lines) is None


def test_a_pin_outside_a_workflow_or_a_cut_off_diff_is_not_recognised() -> None:
    assert pins(OLD_PIN, NEW_PIN, path="docs/ci.yml") is None
    assert pinned_update(FileChange(WORKFLOW, 2, 2), f"{OLD_PIN}\n{NEW_PIN}") is None


def test_checked_pins_only_unlock_workflows() -> None:
    def found(path: str, repo: str = "t2-r2") -> list[str]:
        changes = [FileChange(path, 1, 1)]
        allowed = set(REPOS) - TRADING_REPOS
        return approval_reasons(repo, Category.PATCH, changes, ON, allowed, pins_checked=True)

    assert found(WORKFLOW) == []
    assert "guarded" in found("bin/t2-deploy")[0]
    assert "guarded" in found(".github/CODEOWNERS")[0]
    assert found(WORKFLOW, "t2-d2") == ["automatic merging is off for t2-d2"]


def test_what_gets_deployed() -> None:
    for path in ("src/a.py", "uv.lock", "bin/x", "thesis.md", "stocks.yaml", "src/a/prompt.md"):
        assert gets_deployed(path)
    for path in ("README.md", "tests/test_a.py", "packages/a/tests/b.py", WORKFLOW, "docs/a.md"):
        assert not gets_deployed(path)
