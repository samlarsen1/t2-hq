"""What the factory may do on its own, for each category of change. Rules only: no model, no I/O.

===  ==========================  =================================  ==============================
     Category                    Work starts                        Merge
===  ==========================  =================================  ==============================
1    Patches, vulnerabilities    on its own                         on its own, once switched on
2    Small improvements          on its own, from a labelled issue  on its own, once switched on
3    New features                once the issue is ``accepted``     the operator
4    Stock configuration         the operator's Open PR button      the operator
5    Strategy and thesis         the operator's Open PR button      the operator
===  ==========================  =================================  ==============================

A label only claims a category. What the change touches can raise it, never lower it, and a change
to anything that guards the factory or talks to Trading212 always waits for the operator. The one
exception is Dependabot moving a pinned GitHub Action to a newer release (``pinned_update``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import IntEnum
from fnmatch import fnmatchcase

from .t2config import SCHEDULES, STOCKS, STRATEGY, THESIS


class Category(IntEnum):
    PATCH = 1
    IMPROVEMENT = 2
    FEATURE = 3
    CONFIG = 4
    THESIS = 5

    @property
    def title(self) -> str:
        return f"Category {self.value}: {_TITLES[self]}"


_TITLES = {
    Category.PATCH: "patch",
    Category.IMPROVEMENT: "improvement",
    Category.FEATURE: "new feature",
    Category.CONFIG: "stock configuration",
    Category.THESIS: "strategy or thesis",
}
LABELS = {
    "cat:1-patch": Category.PATCH,
    "cat:2-improvement": Category.IMPROVEMENT,
    "cat:3-feature": Category.FEATURE,
    "cat:4-config": Category.CONFIG,
    "cat:5-thesis": Category.THESIS,
}
REPOS = ("t2-hq", "t2-d2", "t2-k2", "t2-bb8", "t2-3po", "t2-r2", "t2-core")
# The only categories AUTO_MERGE may name.
MAY_MERGE_ITSELF = frozenset({Category.PATCH, Category.IMPROVEMENT})
# These place real orders. The Builder patches their dependencies and never writes their code.
TRADING_REPOS = frozenset({"t2-d2", "t2-k2"})
# A bigger improvement than this, in added and deleted lines, is worth the operator's eyes.
MAX_IMPROVEMENT_LINES = 300

_PATCH_FILES = ("uv.lock", "pyproject.toml", "*/pyproject.toml")
_GUARDED = (
    ".github/*",
    ".gitattributes",
    ".gitignore",
    ".pre-commit-config.yaml",
    ".secrets.baseline",
    "CLAUDE.md",
    "*/CLAUDE.md",
    ".claude/*",
    "bin/*",
    "contract/*",
    "deploy/*",
    "*t2contract.py",
    "*t2config.py",
    "*client.py",
    "*t212.py",
    # t2-hq: what decides, builds, deploys, or limits the assistant
    "src/t2hq/agent.py",
    "src/t2hq/autodeploy.py",
    "src/t2hq/builder.py",
    "src/t2hq/cli.py",
    "src/t2hq/config.py",
    "src/t2hq/configedit.py",
    "src/t2hq/droids.py",
    "src/t2hq/finder.py",
    "src/t2hq/policy.py",
    "src/t2hq/prs.py",
    "src/t2hq/pulls.py",
    "src/t2hq/sandbox.py",
    "src/t2hq/tradeconfig.py",
)
_WORKFLOWS = (".github/workflows/*.yml", ".github/workflows/*.yaml")
_PIN = re.compile(
    r"(\s*(?:- )?uses: )([\w.-]+/[\w.-]+)((?:/[\w.-]+)*)@([0-9a-f]{40}) # v(\d+)\.(\d+)\.(\d+)"
)
# Documents, tests and repository settings. The same list is in .github/workflows/version.yml.
_NOT_DEPLOYED = re.compile(
    r"(\.github|\.claude|\.serena|docs)/.*|(.*/)?tests/.*|([A-Z]+|install)\.md|LICENSE"
    r"|\.(gitignore|gitattributes|pre-commit-config\.yaml|secrets\.baseline|env\.example)"
)


@dataclass(frozen=True)
class FileChange:
    path: str
    added: int
    deleted: int


def _matches(path: str, patterns: Sequence[str]) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def config_category(path: str) -> Category | None:
    """The category of a strategy file, or None if it isn't one.

    Both a droid's own files and the ones in ``t2-config``, which have no folder.
    """
    if path.startswith("theses/") or path in ("config/strategy.yaml", STRATEGY, THESIS):
        return Category.THESIS
    if path.startswith("config/") or path in (STOCKS, SCHEDULES):
        return Category.CONFIG
    return None


def labelled(labels: Collection[str]) -> Category | None:
    """The highest category the labels claim."""
    return max((LABELS[name] for name in labels if name in LABELS), default=None)


def effective(claimed: Category, changes: Sequence[FileChange]) -> Category:
    """The claimed category, raised to what the changed files amount to."""
    found = [claimed]
    for change in changes:
        found.append(
            config_category(change.path)
            or (Category.PATCH if _matches(change.path, _PATCH_FILES) else Category.IMPROVEMENT)
        )
    return max(found)


def gets_deployed(path: str) -> bool:
    """Whether a change to this file only reaches the apps with a new version."""
    return not _NOT_DEPLOYED.fullmatch(path)


def raised(version: str, category: Category) -> str:
    major, minor, patch = (int(part) for part in version.split("."))
    if category >= Category.FEATURE:
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


@dataclass(frozen=True)
class Pin:
    """A GitHub Action at an exact commit, and the release that commit is said to be."""

    repo: str
    tag: str
    commit: str


def pinned_update(change: FileChange, patch: str) -> list[Pin] | None:
    """The new pins, if all a workflow's diff does is move actions to newer releases.

    None if it does anything else: another action, a new major version, an older release, or any
    other line. That each commit really is the release is for the caller to check.
    """
    lines = patch.splitlines()
    old = [line[1:] for line in lines if line.startswith("-")]
    new = [line[1:] for line in lines if line.startswith("+")]
    # GitHub leaves out or cuts off a long diff, which the counts show.
    if not new or (len(new), len(old)) != (change.added, change.deleted) or len(new) != len(old):
        return None
    if not _matches(change.path, _WORKFLOWS):
        return None
    pins = []
    for before, after in zip(old, new, strict=True):
        a, b = _PIN.fullmatch(before), _PIN.fullmatch(after)
        if a is None or b is None or a.group(1, 2, 3) != b.group(1, 2, 3):
            return None
        was, now = (tuple(int(n) for n in m.group(5, 6, 7)) for m in (a, b))
        if was[0] != now[0] or now <= was:
            return None
        pins.append(Pin(b[2], f"v{b[5]}.{b[6]}.{b[7]}", b[4]))
    return pins


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return "tests/" in path or name.startswith("test_") or name == "conftest.py"


def approval_reasons(
    repo: str,
    category: Category,
    changes: Sequence[FileChange],
    auto_merge: Collection[Category],
    auto_merge_repos: Collection[str],
    *,
    pins_checked: bool = False,
) -> list[str]:
    """Why the operator has to merge this. Empty if it may merge itself.

    ``pins_checked`` says that every workflow change passed ``pinned_update`` and that each commit
    is the release it names. Nothing else lets a workflow change through.
    """
    if category not in MAY_MERGE_ITSELF:
        return [f"category {category.value} always needs your approval"]
    reasons = []
    if category not in auto_merge:
        reasons.append(f"automatic merging is off for category {category.value}")
    if repo not in auto_merge_repos:
        reasons.append(f"automatic merging is off for {repo}")
    if not changes:
        reasons.append("the changed files are unknown")
    guarded = sorted(
        c.path
        for c in changes
        if _matches(c.path, _GUARDED) and not (pins_checked and _matches(c.path, _WORKFLOWS))
    )
    if guarded:
        reasons.append(f"it changes guarded files ({', '.join(guarded[:3])})")
    # A version bump is one line in each. More is a change to what gets installed, which is
    # expected of a patch's lock file and nothing else.
    for change in changes:
        locked = change.path == "uv.lock" and category is not Category.PATCH
        if (locked or change.path.endswith("pyproject.toml")) and change.added > 1:
            reasons.append("it changes dependencies or project settings")
            break
    if any(c.deleted and _is_test(c.path) for c in changes):
        reasons.append("it removes or rewrites lines in tests")
    if category is Category.IMPROVEMENT:
        lines = sum(c.added + c.deleted for c in changes if c.path != "uv.lock")
        if lines > MAX_IMPROVEMENT_LINES:
            reasons.append(f"it is large ({lines} lines)")
    return reasons
