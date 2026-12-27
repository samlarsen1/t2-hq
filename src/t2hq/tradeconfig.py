"""The format of the T2 configuration files, and the check behind ``t2-hq check-config``.

The files say what may be traded, when and how. Checking is strict on purpose: an unknown name, a
repeated key or a value of the wrong type is a problem, because a droid could otherwise carry on
with something the operator didn't mean.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Hashable
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .t2config import (
    FILES,
    SCHEDULES,
    STOCKS,
    STRATEGY,
    THESIS,
    ConfigFolder,
    ConfigFolderError,
    find_config,
)

# This app's own folder: the checkout that holds src/ and examples/.
APP_DIR = Path(__file__).resolve().parents[2]

Market = Literal["uk", "us", "europe"]
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday"]
OrderType = Literal["limit", "market"]
Name = Annotated[str, Field(min_length=1)]
Share = Annotated[float, Field(gt=0, le=100)]
Fall = Annotated[float, Field(ge=-100, lt=0)]
Days = Annotated[int, Field(ge=1)]

# Session names become systemd unit names, and schedules a line in a timer.
_SESSION = re.compile(r"[a-z0-9_]+")
_SCHEDULE = re.compile(r"[A-Za-z0-9*.,:/~ _+-]+")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


# --- stocks.yaml ----------------------------------------------------------------------------


class Stock(_Strict):
    symbol: Name
    t212_ticker: str = Field(pattern=r"^[A-Za-z0-9._]+_EQ$")
    name: Name
    strategy: Name


class MarketStocks(_Strict):
    currency: Name
    exchange: Name
    tickers: list[Stock]


class Watched(_Strict):
    symbol: Name
    name: Name


class Stocks(_Strict):
    markets: dict[Market, MarketStocks]
    watchlist: list[Watched] = []
    # Trading212 code -> Yahoo Finance symbol, where the automatic translation is wrong
    yahoo_symbols: dict[str, Name] = {}

    @property
    def traded(self) -> list[Stock]:
        return [stock for market in self.markets.values() for stock in market.tickers]

    @model_validator(mode="after")
    def _lists_each_stock_once(self) -> Self:
        if not self.traded:
            raise ValueError("lists no stocks")
        counts = Counter(stock.t212_ticker for stock in self.traded)
        repeated = sorted(ticker for ticker, count in counts.items() if count > 1)
        if repeated:
            raise ValueError(f"listed more than once: {', '.join(repeated)}")
        return self


# --- schedules.yaml -------------------------------------------------------------------------


class Session(_Strict):
    schedule: Name
    description: str = ""
    enabled: bool = True
    markets: list[Market] = Field(min_length=1)
    strategies: list[str] | None = None
    action: Literal["trade", "analyse", "report"]

    @field_validator("schedule")
    @classmethod
    def _is_one_timer_line(cls, value: str) -> str:
        if not _SCHEDULE.fullmatch(value):
            raise ValueError("must be one line in systemd's OnCalendar format")
        zone = value.split()[-1]
        if zone[0].isalpha() and "/" in zone:
            try:
                ZoneInfo(zone)
            except (KeyError, OSError, ValueError):  # ZoneInfoNotFoundError is a KeyError
                raise ValueError(f"unknown time zone {zone!r}") from None
        return value


class Schedules(_Strict):
    sessions: dict[str, Session] = Field(min_length=1)
    blackout_dates: dict[Market, list[str]] = {}

    @field_validator("sessions")
    @classmethod
    def _names_fit_a_unit(cls, value: dict[str, Session]) -> dict[str, Session]:
        bad = [name for name in value if not _SESSION.fullmatch(name)]
        if bad:
            raise ValueError(f"use only a-z, 0-9 and _ in session names: {', '.join(bad)}")
        return value

    @field_validator("blackout_dates")
    @classmethod
    def _are_dates(cls, value: dict[Market, list[str]]) -> dict[Market, list[str]]:
        for day in (day for days in value.values() for day in days):
            try:
                same = date.fromisoformat(day).isoformat() == day
            except ValueError:
                same = False
            if not same:
                raise ValueError(f"{day!r} is not a date written as YYYY-MM-DD")
        return value


# --- strategy.yaml --------------------------------------------------------------------------


class Mode(_Strict):
    """One way of buying. Each stock names the mode it uses."""

    description: str = ""
    trigger: Literal["daily_dip", "long_term_downtrend"] = "daily_dip"
    min_daily_dip_pct: Fall | None = None
    min_weekly_dip_pct: Fall | None = None
    require_both_timeframes: bool = False
    max_pct_above_52w_low: float | None = Field(default=None, ge=0)
    min_quarter_change_pct: Fall | None = None
    min_half_year_change_pct: Fall | None = None
    trade_weekday: Weekday | None = None
    trade_sessions: list[str] | None = None
    require_rising_trend_sma: bool = True
    max_position_increase_pct: Share
    max_cash_deploy_pct: Share
    max_portfolio_weight_pct: Share
    order_type: OrderType
    limit_discount_pct: float = Field(ge=0, lt=100)
    min_trade_gbp: float = Field(ge=0)

    @model_validator(mode="after")
    def _has_its_thresholds(self) -> Self:
        if self.trigger == "daily_dip":
            if self.min_daily_dip_pct is None:
                raise ValueError("the daily_dip trigger needs min_daily_dip_pct")
            if self.require_both_timeframes and self.min_weekly_dip_pct is None:
                raise ValueError("require_both_timeframes needs min_weekly_dip_pct")
        elif (
            self.max_pct_above_52w_low is None
            and self.min_quarter_change_pct is None
            and self.min_half_year_change_pct is None
        ):
            raise ValueError("the long_term_downtrend trigger needs at least one threshold")
        return self


class GlobalLimits(_Strict):
    absolute_max_cash_deploy_pct: Share
    min_cash_reserve_gbp: float = Field(ge=0)
    min_trade_floor_gbp: float = Field(ge=0)
    limit_order_expiry_days: Days
    max_trades_per_run: int = Field(ge=0)
    ticker_cooldown_hours: int = Field(ge=0)


class Analysis(_Strict):
    daily_lookback_days: Days
    weekly_lookback_days: Days
    rsi_max_buy: float = Field(ge=0, le=100)
    quarter_lookback_days: Days = 63
    half_year_lookback_days: Days = 126
    year_lookback_days: Days = 252
    trend_sma_days: Days = 200
    trend_slope_days: Days = 20


class Buy(_Strict):
    modes: dict[str, Mode] = Field(min_length=1)
    global_limits: GlobalLimits
    analysis: Analysis


class Overbought(_Strict):
    """When a holding counts as overbought. A null threshold turns that signal off."""

    rsi_period: int = Field(ge=2)
    rsi_min: float | None = Field(ge=0, le=100)
    sma_period: int = Field(ge=2)
    min_pct_above_sma: float | None
    run_up_days: Days
    min_run_up_pct: float | None
    min_signals: int = Field(ge=1)

    @model_validator(mode="after")
    def _can_fire(self) -> Self:
        thresholds = (self.rsi_min, self.min_pct_above_sma, self.min_run_up_pct)
        enabled = sum(threshold is not None for threshold in thresholds)
        if self.min_signals > enabled:
            raise ValueError(f"min_signals is {self.min_signals}, but {enabled} signals are on")
        return self


class Harvest(_Strict):
    min_gain_pct: float = Field(ge=0)
    gain_fraction: float = Field(gt=0, le=1)
    max_position_sell_pct: Share
    min_order_value: float = Field(ge=0)
    order_type: OrderType
    limit_offset_pct: float = Field(ge=-10, le=10)
    time_validity: Literal["DAY", "GOOD_TILL_CANCEL"]
    order_expiry_days: Days | None
    quantity_decimals: int = Field(ge=0, le=8)


class SellAmount(_Strict):
    """How much to sell of the stocks on one mode, instead of the amounts in ``harvest``."""

    gain_fraction: float = Field(gt=0, le=1)
    max_position_sell_pct: Share


class Sell(_Strict):
    overbought: Overbought
    harvest: Harvest
    by_strategy: dict[str, SellAmount] = {}
    max_orders_per_run: int = Field(ge=0)
    exclude_tickers: list[str] = []


class Strategy(_Strict):
    buy: Buy
    sell: Sell


# --- checking a folder ----------------------------------------------------------------------


class _Loader(yaml.SafeLoader):
    """Refuses a repeated key, where YAML would quietly keep the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        for key, count in Counter(keys).items():
            if count > 1:
                line = node.start_mark.line + 1
                raise yaml.YAMLError(f"{key!r} is set {count} times in the block at line {line}")
        return super().construct_mapping(node, deep)


def _read_yaml(path: Path) -> Any:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)


def _load[T: _Strict](
    folder: ConfigFolder, name: str, model: type[T], problems: list[str]
) -> T | None:
    try:
        return model.model_validate(_read_yaml(folder.file(name)))
    except ValidationError as exc:
        for error in exc.errors():
            where = ".".join(str(part) for part in error["loc"] if part != "[key]")
            message = error["msg"].removeprefix("Value error, ")
            problems.append(f"{name}: {where + ': ' if where else ''}{message}")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"{name}: can't be read ({type(exc).__name__})")
    except yaml.YAMLError as exc:
        problems.append(f"{name}: not valid YAML: {' '.join(str(exc).split())}")
    return None


def _same_as_example(folder: ConfigFolder, examples: ConfigFolder, name: str) -> bool:
    mine, example = folder.file(name), examples.file(name)
    try:
        if name == THESIS:
            return mine.read_text(encoding="utf-8") == example.read_text(encoding="utf-8")
        return bool(_read_yaml(mine) == _read_yaml(example))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return False


def check_folder(folder: ConfigFolder, examples: Path) -> list[str]:
    """Every problem in a configuration folder, worded for the operator. Empty when it is fine.

    Args:
        folder: The folder to check.
        examples: The example files, to notice one that was copied and never filled in.
    """
    problems: list[str] = []
    stocks = _load(folder, STOCKS, Stocks, problems)
    schedules = _load(folder, SCHEDULES, Schedules, problems)
    strategy = _load(folder, STRATEGY, Strategy, problems)
    try:
        if not folder.file(THESIS).read_text(encoding="utf-8").strip():
            problems.append(f"{THESIS}: is empty")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"{THESIS}: can't be read ({type(exc).__name__})")

    # Names that one file uses and another defines.
    if strategy and stocks:
        problems += [
            f"{STOCKS}: {stock.symbol} uses the mode {stock.strategy!r}, not in {STRATEGY}"
            for stock in stocks.traded
            if stock.strategy not in strategy.buy.modes
        ]
    if strategy:
        problems += [
            f"{STRATEGY}: sell.by_strategy names the mode {mode!r}, not in buy.modes"
            for mode in strategy.sell.by_strategy
            if mode not in strategy.buy.modes
        ]
    if strategy and schedules:
        problems += [
            f"{STRATEGY}: buy.modes.{mode} names the session {session!r}, not in {SCHEDULES}"
            for mode, settings in strategy.buy.modes.items()
            for session in settings.trade_sessions or []
            if session not in schedules.sessions
        ]
        problems += [
            f"{SCHEDULES}: sessions.{name} names the mode {mode!r}, not in {STRATEGY}"
            for name, session_settings in schedules.sessions.items()
            for mode in session_settings.strategies or []
            if mode not in strategy.buy.modes
        ]

    if not folder.is_example:
        reference = ConfigFolder(examples, is_example=True)
        # Market hours and holidays may well suit someone as they are; the rest can't.
        problems += [
            f"{name}: is still the made-up example"
            for name in FILES
            if name != SCHEDULES and _same_as_example(folder, reference, name)
        ]
    return problems


def main(argv: list[str]) -> int:
    """Check one folder for ``bin/t2-deploy``. Unlike ``t2-hq``, this never loads ``.env``."""
    try:
        folder = find_config(APP_DIR, str(Path(argv[0]).absolute()))
    except ConfigFolderError as exc:
        print(exc, file=sys.stderr)
        return 2
    problems = check_folder(folder, APP_DIR / "examples")
    print("\n".join(problems), end="\n" if problems else "", file=sys.stderr)
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
