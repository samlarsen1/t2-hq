"""The configuration format, its example files, and ``t2-hq check-config``."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from private import write_private
from t2hq.cli import _check_config
from t2hq.t2config import FILES, ConfigFolder, find_config
from t2hq.tradeconfig import APP_DIR, check_folder, main

EXAMPLES = APP_DIR / "examples"


@pytest.fixture
def folder(tmp_path: Path) -> ConfigFolder:
    """A configuration of the operator's own: the examples, each with one thing changed."""
    return ConfigFolder(write_private(tmp_path / "t2-config"), is_example=False)


def _edit(folder: ConfigFolder, name: str, old: str, new: str) -> None:
    text = folder.file(name).read_text()
    assert old in text
    folder.file(name).write_text(text.replace(old, new, 1))


def test_the_examples_are_valid() -> None:
    assert check_folder(find_config(APP_DIR, None), EXAMPLES) == []


def test_a_filled_in_folder_is_valid(folder: ConfigFolder) -> None:
    assert check_folder(folder, EXAMPLES) == []


@pytest.mark.parametrize(
    ("name", "old", "new", "problem"),
    [
        ("stocks.yaml", "strategy: mild", "strategy: mlid", "uses the mode 'mlid'"),
        ("stocks.yaml", "GSKl_EQ", "ULVRl_EQ", "listed more than once: ULVRl_EQ"),
        ("stocks.yaml", "t212_ticker: GSKl_EQ", "t212_ticker: GSK", "t212_ticker"),
        ("stocks.yaml", "  us:", "  usa:", "markets.usa"),
        ("strategy.yaml", "[weekly_check]", "[weekly]", "names the session 'weekly'"),
        ("schedules.yaml", "[deep_value]", "[deep]", "names the mode 'deep'"),
        # Without quotes YAML makes it a date, which would never match and never stop a trade.
        ("schedules.yaml", '"2027-01-01"', "2027-01-01", "blackout_dates.uk.0"),
        ("schedules.yaml", '"2027-01-01"', '"2027-02-30"', "not a date"),
        ("schedules.yaml", "Europe/London", "Europe/Lundon", "unknown time zone"),
        ("schedules.yaml", "uk_midday:", "uk/midday:", "session names"),
        ("schedules.yaml", '12:00 Europe/London"', '12:00\\nUnit=x"', "one line"),
        # Typos and wrong types
        ("strategy.yaml", "max_trades_per_run", "max_trade_per_run", "max_trade_per_run"),
        ("strategy.yaml", "min_cash_reserve_gbp: 500.0", 'min_cash_reserve_gbp: "500"', "number"),
        ("strategy.yaml", "min_cash_reserve_gbp: 500.0", "min_cash_reserve_gbp: .nan", "finite"),
        ("strategy.yaml", "min_daily_dip_pct: -4.0", "min_daily_dip_pct: 4.0", "less than 0"),
        ("strategy.yaml", "      min_daily_dip_pct: -4.0\n", "", "needs min_daily_dip_pct"),
        ("strategy.yaml", "      min_weekly_dip_pct: -6.0\n", "", "needs min_weekly_dip_pct"),
        ("strategy.yaml", "rsi_min: 80.0", "rsi_min: null", "2 signals are on"),
        ("strategy.yaml", "\nsell:", "\nshared: {}\nsell:", "shared"),
        # YAML would quietly keep the second one
        (
            "strategy.yaml",
            "max_trades_per_run: 1",
            "max_trades_per_run: 1\n    max_trades_per_run: 9",
            "'max_trades_per_run' is set 2 times",
        ),
        ("strategy.yaml", "buy:", "buy: [", "not valid YAML"),
    ],
)
def test_mistakes_are_found(
    folder: ConfigFolder, name: str, old: str, new: str, problem: str
) -> None:
    _edit(folder, name, old, new)
    problems = check_folder(folder, EXAMPLES)
    assert any(problem in found for found in problems), problems


def test_the_amount_sold_can_depend_on_the_mode(folder: ConfigFolder) -> None:
    amounts = "{ gain_fraction: 0.1, max_position_sell_pct: 5.0 }"
    _edit(folder, "strategy.yaml", "\nsell:\n", f"\nsell:\n  by_strategy:\n    mild: {amounts}\n")
    assert check_folder(folder, EXAMPLES) == []

    _edit(folder, "strategy.yaml", f"    mild: {amounts}", f"    mlid: {amounts}")
    assert check_folder(folder, EXAMPLES) == [
        "strategy.yaml: sell.by_strategy names the mode 'mlid', not in buy.modes"
    ]
    _edit(folder, "strategy.yaml", amounts, "{ gain_fraction: 0.1 }")
    [problem] = check_folder(folder, EXAMPLES)
    assert "sell.by_strategy.mlid.max_position_sell_pct" in problem


def test_an_empty_thesis_is_found(folder: ConfigFolder) -> None:
    folder.file("thesis.md").write_text("\n")
    assert check_folder(folder, EXAMPLES) == ["thesis.md: is empty"]


def test_copied_examples_are_not_a_configuration(folder: ConfigFolder) -> None:
    example = ConfigFolder(EXAMPLES, is_example=True)
    for name in FILES:
        shutil.copy(example.file(name), folder.file(name))
    # Rewording a comment doesn't make it the operator's own.
    _edit(folder, "strategy.yaml", "# EXAMPLE: made-up", "# Made-up")
    problems = check_folder(folder, EXAMPLES)
    assert [problem.split(":")[0] for problem in problems] == [
        "stocks.yaml",
        "strategy.yaml",
        "thesis.md",
    ]


def test_the_command_reports_problems_with_exit_code_2(
    folder: ConfigFolder, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _check_config(None, None) == 0
    assert "made-up examples" in capsys.readouterr().out
    assert _check_config(str(folder.path), None) == 0
    assert _check_config(None, str(folder.path)) == 0
    _edit(folder, "stocks.yaml", "strategy: mild", "strategy: mlid")
    assert _check_config(str(folder.path), None) == 2
    assert _check_config(str(tmp_path / "nowhere"), None) == 2


def _t2_config(src: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(APP_DIR / "bin" / "t2-config"), *args],
        env={"T2_SRC": str(src), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def test_the_copies_are_kept_the_same(tmp_path: Path) -> None:
    (tmp_path / "t2-k2").mkdir()
    before = _t2_config(tmp_path, "check")
    assert before.returncode == 0, before.stderr
    assert "ok     t2-hq" in before.stdout
    assert "none   t2-k2" in before.stdout

    assert _t2_config(tmp_path, "sync", "t2-k2").returncode == 0
    copied = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()}
    assert copied == {
        "t2-k2/src/t2k2/t2config.py",
        "t2-k2/examples/stocks.example.yaml",
        "t2-k2/examples/strategy.example.yaml",
    }
    assert "ok     t2-k2" in _t2_config(tmp_path, "check").stdout

    (tmp_path / "t2-k2/examples/stocks.example.yaml").write_text("mine")
    after = _t2_config(tmp_path, "check")
    assert after.returncode == 1
    assert "DIFFER t2-k2: examples/stocks.example.yaml" in after.stderr
    assert _t2_config(tmp_path, "sync").returncode == 2


def test_the_deploy_check_agrees(folder: ConfigFolder, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(folder.path)]) == 0
    _edit(folder, "stocks.yaml", "strategy: mild", "strategy: mlid")
    assert main([str(folder.path)]) == 2
    assert "uses the mode 'mlid'" in capsys.readouterr().err
    assert main([str(folder.path / "missing")]) == 2
