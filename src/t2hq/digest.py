"""Messages the orchestrator sends on its own: the advice digest, review summaries and alerts.

They are formatted by code from structured data, not written by the model.
"""

from __future__ import annotations

from typing import Any

from .droids import report_summary
from .policy import config_category
from .telegram import Buttons, StyledText

ACCEPT = "acc"
REJECT = "rej"
OPEN_PR = "pr"


def advice_messages(run: dict[str, Any]) -> list[tuple[str, Buttons | None]]:
    """One header message, then one message per suggestion with accept and reject buttons."""
    suggestions = run.get("suggestions") or []
    created = str(run.get("created_at", ""))[:10]
    what = "holdings check" if run.get("source") == "holdings" else "strategy advice"
    header = f"T2-3PO {what}, {created}: {len(suggestions)} suggestion(s)."
    if not suggestions:
        header += "\n\nNo changes suggested."
    no_change = str(run.get("no_change") or "").strip()
    if no_change:
        header += f"\n\nKeep as is: {no_change}"
    dropped = run.get("dropped") or []
    if dropped:
        header += f"\n\n{len(dropped)} draft(s) were dropped by the checks; see the report."
    messages: list[tuple[str, Buttons | None]] = [(StyledText(header), None)]
    for number, s in enumerate(suggestions, start=1):
        evidence = "\n".join(f"- {item}" for item in s.get("evidence") or [])
        category = config_category(str(s.get("file") or ""))
        repeat = " (suggested before)" if s.get("repeat") else ""
        text = (
            f"{number}. {_title(s)}{repeat}\n"
            + (f"{category.title}\n" if category else "")
            + f"Confidence: {s.get('confidence')}\n"
            f"Change: {s.get('droid')} {s.get('file')}: {s.get('target')} "
            f"{s.get('current') or '(new)'} -> {s.get('proposed')}\n\n"
            f"Why: {s.get('rationale')}\n"
            + (f"Evidence:\n{evidence}\n" if evidence else "")
            + f"Effect: {s.get('expected_effect')}\n"
            f"Risk: {s.get('risk')}\n"
            f"Reviewer: {s.get('reviewer_note')}\n\n"
            f"Open PR: t2-hq makes the change in a pull request for you to review. "
            f"Accept: you've made it yourself. Reject: it isn't suggested again. "
            f"Id {s.get('id')}"
        )
        buttons: Buttons = [
            [("📝 Open PR", f"{OPEN_PR}:{s.get('id')}")],
            [("✅ Accept", f"{ACCEPT}:{s.get('id')}"), ("❌ Reject", f"{REJECT}:{s.get('id')}")],
        ]
        messages.append((StyledText(text), buttons))
    return messages


def _title(s: dict[str, Any]) -> str:
    details = s.get("details") or {}
    target = details.get("symbol", s.get("target"))
    kind = s.get("kind")
    if kind == "change_mode":
        return f"Move {target} from {s.get('current')} to {s.get('proposed')}"
    if kind == "add_holding":
        return f"Add {target} ({details.get('name', '')}) as {s.get('proposed')}"
    if kind == "remove_holding":
        return f"Move {target} to the watchlist"
    return f"Change {s.get('droid')} {s.get('target')} to {s.get('proposed')}"


SUMMARY_LINES = 5
SUMMARY_LINE_CHARS = 200
# Holdings are sent a few to a message, as there can be dozens. Telegram's limit is 4096.
GROUP_CHARS = 3500
MESSAGE_CHARS = 3000


def _stock_summaries(result: Any) -> list[str]:
    """Each ``result.stocks[].summary``, cut to five lines of 200 characters here too, so a long
    summary can't flood the chat. Stocks without one are skipped."""
    stocks = result.get("stocks") if isinstance(result, dict) else None
    summaries = []
    for entry in stocks if isinstance(stocks, list) else []:
        summary = entry.get("summary") if isinstance(entry, dict) else None
        if isinstance(summary, str) and summary.strip():
            lines = [line[:SUMMARY_LINE_CHARS] for line in summary.strip().splitlines()]
            summaries.append("\n".join(lines[:SUMMARY_LINES]))
    return summaries


def holdings_messages(report: dict[str, Any]) -> list[str]:
    """The overview, then every holding's summary, from a finished t2-3po ``holdings`` run.

    The check is spread over several days, and the runs before the last have no ``message``.
    """
    if report.get("droid") != "t2-3po" or report.get("command") != "holdings":
        return []
    result = report.get("result")
    message = result.get("message") if isinstance(result, dict) else None
    if not isinstance(message, str) or not message.strip():
        return []
    label = "🗂 T2-3PO holdings check" + (" (dry run)" if report.get("dry_run") else "")
    messages = [f"{label}\n\n{message.strip()[:MESSAGE_CHARS]}"]
    group = ""
    for summary in _stock_summaries(result):
        if group and len(group) + len(summary) > GROUP_CHARS:
            messages.append(group)
            group = ""
        group += ("\n\n" if group else "") + summary
    return [StyledText(text) for text in [*messages, group] if text]


def review_messages(report: dict[str, Any]) -> list[str]:
    """One message per stock in a t2-3po ``review`` run report: its recommendation in five lines.

    The lines come from t2-3po's ``result.stocks[].summary``.
    """
    if report.get("droid") != "t2-3po" or report.get("command") != "review":
        return []
    label = "T2-3PO review (dry run)" if report.get("dry_run") else "T2-3PO review"
    return [
        StyledText(f"🔭 {label}\n\n{summary}") for summary in _stock_summaries(report.get("result"))
    ]


def failure_alert(report: dict[str, Any]) -> str:
    summary = report_summary(report)
    errors = "; ".join(str(e) for e in summary.get("errors") or [])[:500]
    return (
        f"⚠️ {summary.get('droid')} {summary.get('command')}: {summary.get('status')} "
        f"at {str(summary.get('finished_at'))[:16]} UTC\n"
        f"{summary.get('summary') or ''}" + (f"\nErrors: {errors}" if errors else "")
    )


def parse_callback(data: str | None) -> tuple[str, str] | None:
    """(action, suggestion id) from an advice button's data, or None for any other button."""
    if not data or ":" not in data:
        return None
    action, _, suggestion_id = data.partition(":")
    if action not in (ACCEPT, REJECT, OPEN_PR):
        return None
    return action, suggestion_id
