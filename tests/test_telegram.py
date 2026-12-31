"""The Telegram client, against a mock Bot API."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from t2hq.telegram import StyledText, Telegram, TelegramError, Update, link_entities, split_message


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits between attempts instead of sleeping."""
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("t2hq.telegram.asyncio.sleep", sleep)
    return waits


TOKEN = "123456:SECRET-TOKEN"  # pragma: allowlist secret


Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler) -> tuple[Telegram, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.url.path.rsplit("/", 1)[-1], **json.loads(request.content)})
        return handler(request)

    return Telegram(TOKEN, httpx.AsyncClient(transport=httpx.MockTransport(record))), calls


def ok(result: Any) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def test_parse_message_and_callback() -> None:
    message = Update.parse(
        {"update_id": 5, "message": {"message_id": 9, "chat": {"id": 42}, "text": "hi"}}
    )
    assert (message.chat_id, message.text, message.callback_id) == (42, "hi", None)
    callback = Update.parse(
        {
            "update_id": 6,
            "callback_query": {
                "id": "cb1",
                "data": "acc:e3a79f4f",
                "message": {"message_id": 10, "chat": {"id": 42}},
            },
        }
    )
    assert (callback.chat_id, callback.message_id, callback.callback_data) == (
        42,
        10,
        "acc:e3a79f4f",
    )


def test_split_message() -> None:
    assert split_message("short") == ["short"]
    parts = split_message("\n".join(["x" * 30] * 10), limit=100)
    assert all(len(p) <= 100 for p in parts) and len(parts) == 4
    assert split_message("y" * 250, limit=100) == ["y" * 100, "y" * 100, "y" * 50]
    assert split_message("") == ["."]


async def test_send_puts_buttons_on_the_last_part() -> None:
    telegram, calls = client(lambda r: ok({"message_id": len(r.content)}))
    await telegram.send(42, "a" * 4500, [[("✅ Accept", "acc:x")]])
    assert [c["method"] for c in calls] == ["sendMessage", "sendMessage"]
    assert "reply_markup" not in calls[0]
    assert calls[1]["reply_markup"] == {
        "inline_keyboard": [[{"text": "✅ Accept", "callback_data": "acc:x"}]]
    }


async def test_only_styled_text_is_sent_with_bold_labels() -> None:
    text = (
        "🔭 T2-3PO review\n\n"
        "🟢 Example & <Co> (EXCO): opinion BUY\n"
        "🚀 Role: growth · Strategy: mild, no change\n"
        "⚠️ Risk: *none*, at 10:30 or so"
    )
    telegram, calls = client(lambda r: ok({"message_id": 1}))
    await telegram.send(42, text)
    await telegram.send(42, StyledText(text))

    assert "entities" not in calls[0] and calls[1]["text"] == text
    # Telegram counts in UTF-16 units.
    raw = text.encode("utf-16-le")
    bold = [
        raw[2 * e["offset"] : 2 * (e["offset"] + e["length"])].decode("utf-16-le")
        for e in calls[1]["entities"]
    ]
    assert bold == ["🔭 T2-3PO review", "Example & <Co> (EXCO):", "Role:", "Strategy:", "Risk:"]


async def test_links_are_sent_on_the_words() -> None:
    url = "https://github.com/owner/t2-d2/pull/34"
    text = StyledText("🟢 t2-d2 #34 is ready to review: Fix: a 🚀 thing", {"Fix: a 🚀 thing": url})
    telegram, calls = client(lambda r: ok({"message_id": 1}))
    await telegram.send(42, text)

    raw = calls[0]["text"].encode("utf-16-le")
    assert [
        (e["type"], raw[2 * e["offset"] : 2 * (e["offset"] + e["length"])].decode("utf-16-le"))
        for e in calls[0]["entities"]
    ] == [("bold", "t2-d2 #34 is ready to review:"), ("text_link", "Fix: a 🚀 thing")]
    assert calls[0]["entities"][1]["url"] == url
    assert link_entities("another part", text.links) == []


async def test_updates_passes_offset_and_timeout() -> None:
    telegram, calls = client(
        lambda r: ok([{"update_id": 7, "message": {"chat": {"id": 1}, "text": "x"}}])
    )
    [update] = await telegram.updates(offset=7, timeout=50)
    assert update.update_id == 7
    assert calls[0]["offset"] == 7 and calls[0]["timeout"] == 50


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(401, json={"ok": False, "description": "Unauthorized"}),
        lambda r: httpx.Response(502, text="<html>bad gateway</html>"),
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("boom", request=r)),
    ],
)
async def test_errors_never_contain_the_token(handler: Any) -> None:
    telegram, _ = client(handler)
    with pytest.raises(TelegramError) as caught:
        await telegram.send(42, "hi")
    assert TOKEN not in str(caught.value) and "SECRET" not in repr(caught.value)
    assert caught.value.__cause__ is None


async def test_a_send_is_retried_after_a_dropped_connection(pauses: list[float]) -> None:
    attempts = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadError("dropped", request=request)
        if attempts == 2:
            return httpx.Response(502, text="<html>bad gateway</html>")
        return ok({"message_id": 3})

    telegram, _ = client(flaky)
    assert await telegram.send(42, "hi") == 3
    assert attempts == 3 and pauses == [1.0, 2.0]


async def test_a_send_waits_as_long_as_telegram_asks(pauses: list[float]) -> None:
    limited = {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 5}}
    responses = [httpx.Response(429, json=limited), ok({"message_id": 1})]
    telegram, _ = client(lambda r: responses.pop(0))
    await telegram.send(42, "hi")
    assert pauses == [5.0]


async def test_a_refused_send_is_not_retried(pauses: list[float]) -> None:
    refused = {"ok": False, "description": "Bad Request"}
    telegram, calls = client(lambda r: httpx.Response(400, json=refused))
    with pytest.raises(TelegramError, match="Bad Request"):
        await telegram.send(42, "hi")
    assert len(calls) == 1 and pauses == []


async def test_a_poll_fails_at_once_and_gives_up_soon_after_its_long_poll() -> None:
    timeouts: list[float] = []

    def drop(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"]["read"])
        raise httpx.ReadError("dropped", request=request)

    telegram, _ = client(drop)
    with pytest.raises(TelegramError):
        await telegram.updates(offset=None, timeout=25)
    assert timeouts == [35.0]  # one attempt: the poll loop does its own backing off


async def test_a_link_button_opens_its_url() -> None:
    telegram, calls = client(lambda r: ok({"message_id": 1}))
    link = "https://github.com/owner/t2-d2/pull/31"
    await telegram.send(42, "ready", [[("Review", link), ("Reject", "rej:x")]])
    assert calls[0]["reply_markup"]["inline_keyboard"] == [
        [{"text": "Review", "url": link}, {"text": "Reject", "callback_data": "rej:x"}]
    ]
