"""The version check in .github/workflows/version.yml, run on scratch merges."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from t2hq.policy import gets_deployed
from test_deploy_pending import git

WORKFLOW = Path(__file__).parent.parent / ".github/workflows/version.yml"
PROJECT = '[project]\nname = "x"\nversion = "{}"\n'


def check(root: Path, before: dict[str, str], after: dict[str, str]) -> tuple[bool, str]:
    """Run the workflow's script on a pull request that changes ``before`` to add ``after``."""
    git("init", "-q", "-b", "main", cwd=root)
    for files, branch in ((before, "main"), (after, "change")):
        if branch != "main":
            git("checkout", "-q", "-b", branch, cwd=root)
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        git("add", ".", cwd=root)
        git("commit", "-q", "-m", branch, cwd=root)
    git("checkout", "-q", "main", cwd=root)
    git("merge", "-q", "--no-ff", "-m", "merge", "change", cwd=root)
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["new-version"]["steps"]
    argv = ["bash", "-e", "-c", steps[-1]["run"]]
    result = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False)
    return result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    ("new", "passes"),
    [("1.9.1", True), ("1.10.0", True), ("1.9.0", False), ("1.8.9", False), ("2.0", False)],
)
@pytest.mark.parametrize("file", ["pyproject.toml", "services/scheduler/pyproject.toml", "VERSION"])
def test_a_change_needs_a_higher_version(tmp_path: Path, file: str, new: str, passes: bool) -> None:
    text = "{}\n" if file == "VERSION" else PROJECT
    before = {"pyproject.toml": PROJECT.format("3.0.0"), file: text.format("1.9.0"), "a.py": "1"}
    ok, output = check(tmp_path, before, {file: text.format(new), "a.py": "2"})
    assert ok == passes, output
    assert passes or f"raise the version in {file}" in output


def test_the_first_version_is_accepted(tmp_path: Path) -> None:
    assert check(tmp_path, {"stocks.yaml": "a"}, {"VERSION": "1.0.0\n"})[0]


@pytest.mark.parametrize(
    "path",
    [
        *("README.md", "CLAUDE.md", "install.md", "LICENSE", "docs/a.md", ".gitignore"),
        *("tests/test_a.py", "packages/a/tests/b.py", ".github/workflows/ci.yml", ".env.example"),
        *("thesis.md", "stocks.yaml", "uv.lock", "src/a.py", "src/a/prompt.md", "deploy/a.timer"),
        *("latests/a.py", "bin/t2-deploy", "src/docs/a.py", "theses/README.md"),
    ],
)
def test_the_check_and_the_deploy_runner_agree(tmp_path: Path, path: str) -> None:
    before = {"pyproject.toml": PROJECT.format("1.0.0")}
    assert check(tmp_path, before, {path: "x"})[0] is not gets_deployed(path)
