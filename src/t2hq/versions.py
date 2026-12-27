"""Which version a merged change gets: a person sets the series, the release tags do the counting.

A repository's ``VERSION`` file says ``major.minor``. The last number isn't in any file: it is one
more than the highest release tag of that series. It is only decided when a release is tagged, after
the merge, so two pull requests can never claim the same version.

``bin/t2-deploy`` runs this file by itself, so it uses the standard library only:

    versions.py <repository> [ref]    prints the latest release and the next one, "-" for none
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable

TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
# A third number, as in a pyproject.toml, is allowed and ignored.
_SERIES = re.compile(r"(\d+)\.(\d+)(?:\.\d+)?")
FILE = "VERSION"
# Where a repository without a VERSION file has its version. t2-d2 is a workspace.
PROJECTS = ("services/scheduler/pyproject.toml", "pyproject.toml")
# Documents, tests and repository settings: merging only these releases nothing.
_NOT_DEPLOYED = re.compile(
    r"(\.github|\.claude|\.serena|docs)/.*|(.*/)?tests/.*|([A-Z]+|install)\.md|LICENSE"
    r"|\.(gitignore|gitattributes|pre-commit-config\.yaml|secrets\.baseline|env\.example)"
)


class VersionError(Exception):
    """The repository's version can't be read. The message is for the operator."""


def version_key(tag: str) -> tuple[int, ...]:
    """``v1.10.0`` as numbers that compare. Empty, so lowest, if it isn't a release tag."""
    match = TAG.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else ()


def latest(tags: Iterable[str]) -> str:
    """The highest release tag, or nothing."""
    return max((tag for tag in tags if version_key(tag)), key=version_key, default="")


def gets_deployed(path: str) -> bool:
    """Whether a change to this file matters to the deployed app."""
    return not _NOT_DEPLOYED.fullmatch(path)


def series(text: str) -> tuple[int, int]:
    """``1.4`` as numbers."""
    match = _SERIES.fullmatch(text.strip())
    if match is None:
        raise VersionError(f"{FILE} must be two numbers, like 1.4")
    return int(match[1]), int(match[2])


def project_series(text: str) -> tuple[int, int]:
    """The series of a ``pyproject.toml`` that has a version of its own."""
    try:
        return series(str(tomllib.loads(text)["project"]["version"]))
    except (ValueError, KeyError, TypeError, VersionError):
        raise VersionError(f"no {FILE} file, and no usable version in pyproject.toml") from None


def following(wanted: tuple[int, int], released: str) -> str:
    """The tag after ``released``.

    A new series starts at 0. Versions never go down: if undoing a change also puts an older series
    back in the file, the latest one goes on.
    """
    last = version_key(released)
    if not last or wanted > last[:2]:
        return f"v{wanted[0]}.{wanted[1]}.0"
    return f"v{last[0]}.{last[1]}.{last[2] + 1}"


def _git(repo: str, *args: str) -> str | None:
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=False)
    return result.stdout if result.returncode == 0 else None


def plan(repo: str, ref: str = "HEAD") -> tuple[str, str]:
    """The latest release, and the version to release ``ref`` as. Either can be empty."""
    tags = _git(repo, "tag", "--list", "v*")
    if tags is None:
        raise VersionError(f"can't read {repo}")
    released = latest(tags.split())
    if released:
        changed = _git(repo, "diff", "--name-only", "--no-renames", "-z", released, ref)
        if changed is None:
            raise VersionError(f"can't compare {ref} with {released}")
        if not any(gets_deployed(path) for path in changed.split("\0") if path):
            return released, ""
    text = _git(repo, "show", f"{ref}:{FILE}")
    if text is not None:
        return released, following(series(text), released)
    for path in PROJECTS:
        text = _git(repo, "show", f"{ref}:{path}")
        if text is not None:
            return released, following(project_series(text), released)
    raise VersionError(f"no {FILE} file")


def main(argv: list[str]) -> int:
    try:
        released, following_one = plan(*argv)
    except VersionError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(released or "-", following_one or "-")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
