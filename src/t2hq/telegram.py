"""A minimal Telegram Bot API client: long polling, messages and inline buttons.

The bot token is part of every request URL, so errors never include the URL or the request.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

import httpx

API = "https://api.telegram.org"
# Telegram rejects messages over 4096 characters.
MAX_MESSAGE = 4000
# Attempts at a call before giving up. A long poll gets one: the poll loop does its own retrying.
ATTEMPTS = 4
# Never wait longer than this between attempts, whatever Telegram asks for, in seconds.
MAX_WAIT = 60.0
# How long past the end of a long poll to wait for its answer, in seconds.
POLL_GRACE = 10.0

# Rows of (label, action). An https:// action opens that link; anything else is callback data.
Buttons = list[list[tuple[str, str]]]


class TelegramError(Exception):
    """A Telegram API call failed. The message never contains the token."""

    def __init__(
        self, message: str, *, temporary: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.temporary = temporary
        self.retry_after = retry_after


@dataclass(frozen=True)
class Update:
    update_id: int
    chat_id: int | None
    text: str | None = None
    message_id: int | None = None
    callback_id: str | None = None
    callback_data: str | None = None

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> Update:
        if "callback_query" in raw:
            query = raw["callback_query"]
            message = query.get("message") or {}
            return cls(
                update_id=int(raw["update_id"]),
                chat_id=(message.get("chat") or {}).get("id"),
                message_id=message.get("message_id"),
                callback_id=query.get("id"),
                callback_data=query.get("data"),
            )
        message = raw.get("message") or raw.get("edited_message") or {}
        return cls(
            update_id=int(raw["update_id"]),
            chat_id=(message.get("chat") or {}).get("id"),
            text=message.get("text"),
            message_id=message.get("message_id"),
        )


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Split on line breaks into chunks Telegram accepts."""
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            chunks.append(current)
            current = ""
        current += line
    if current or not chunks:
        chunks.append(current)
    return [chunk.rstrip("\n") or "." for chunk in chunks]


class StyledText(str):
    """A message to send with its headings and labels in bold, and some of its words as links.

    ``links`` maps words in the text to the address they open. The text itself stays plain.
    """

    links: dict[str, str]

    def __new__(cls, text: str, links: dict[str, str] | None = None) -> StyledText:
        styled = super().__new__(cls, text)
        styled.links = links or {}
        return styled


# A label ends in a colon, at the start of a line (after any emoji) or after a " · ".
_LABEL = re.compile(r"(?:^[^\w\n]*| · )(\w[^:·\n]{0,60}:)(?=\s|$)", re.MULTILINE)


def _utf16(text: str) -> int:
    """Length as Telegram counts it: most emojis count as two."""
    return len(text.encode("utf-16-le")) // 2


def bold_entities(text: str) -> list[dict[str, Any]]:
    """Where Telegram should use bold: every label, and the first line if it has none.

    Entities are used rather than HTML or Markdown, so nothing in the text needs escaping and no
    character in it can break the message.
    """
    spans = [match.span(1) for match in _LABEL.finditer(text)]
    first = text.split("\n", 1)[0]
    if first and not any(start < len(first) for start, _ in spans):
        spans.insert(0, (0, len(first)))
    return [
        {"type": "bold", "offset": _utf16(text[:start]), "length": _utf16(text[start:end])}
        for start, end in spans
    ]


def link_entities(text: str, links: dict[str, str]) -> list[dict[str, Any]]:
    """Where Telegram should show a link: the last place each of ``links`` appears."""
    return [
        {
            "type": "text_link",
            "offset": _utf16(text[:start]),
            "length": _utf16(words),
            "url": url,
        }
        for words, url in links.items()
        if words and (start := text.rfind(words)) != -1
    ]


class Telegram:
    def __init__(self, token: str, http: httpx.AsyncClient | None = None) -> None:
        self._base = f"{API}/bot{token}"
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=20.0))

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, **params: Any) -> Any:
        """Call the API, trying again after a temporary failure.

        A connection can drop after Telegram has acted, so a message may rarely arrive twice;
        that is better than not at all.
        """
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return await self._call_once(method, params)
            except TelegramError as exc:
                if not exc.temporary or attempt == ATTEMPTS:
                    raise
                wait = exc.retry_after or 2.0 ** (attempt - 1)
            await asyncio.sleep(min(wait, MAX_WAIT))
        raise AssertionError("unreachable")

    async def _call_once(
        self, method: str, params: dict[str, Any], timeout: httpx.Timeout | None = None
    ) -> Any:
        try:
            response = await self._http.post(
                f"{self._base}/{method}", json=params, timeout=timeout or self._http.timeout
            )
        except httpx.HTTPError as exc:
            raise TelegramError(f"{method}: {type(exc).__name__}", temporary=True) from None
        temporary = response.status_code == 429 or response.status_code >= 500
        try:
            body = response.json()
        except ValueError:
            raise TelegramError(
                f"{method}: HTTP {response.status_code}", temporary=temporary
            ) from None
        if not body.get("ok"):
            retry_after = (body.get("parameters") or {}).get("retry_after")
            raise TelegramError(
                f"{method}: {body.get('description', response.status_code)}",
                temporary=temporary,
                retry_after=None if retry_after is None else float(retry_after),
            )
        return body.get("result")

    async def updates(self, offset: int | None, timeout: int) -> list[Update]:
        """One long poll, without retries."""
        params: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = offset
        limits = httpx.Timeout(10.0, read=timeout + POLL_GRACE)
        result = await self._call_once("getUpdates", params, limits)
        return [Update.parse(raw) for raw in result]

    async def send(self, chat_id: int, text: str, buttons: Buttons | None = None) -> int:
        """Send text, split if long; buttons go on the last part. Returns its message id.

        A ``StyledText`` gets its bold labels and links; anything else is sent as it is.
        """
        message_id = 0
        parts = split_message(text)
        for index, part in enumerate(parts):
            params: dict[str, Any] = {
                "chat_id": chat_id,
                "text": part,
                "disable_web_page_preview": True,
            }
            if isinstance(text, StyledText):
                params["entities"] = [*bold_entities(part), *link_entities(part, text.links)]
            if buttons and index == len(parts) - 1:
                params["reply_markup"] = _keyboard(buttons)
            result = await self._call("sendMessage", **params)
            message_id = int(result["message_id"])
        return message_id

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        await self._call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    async def set_buttons(self, chat_id: int, message_id: int, buttons: Buttons | None) -> None:
        await self._call(
            "editMessageReplyMarkup",
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=_keyboard(buttons or []),
        )

    async def typing(self, chat_id: int) -> None:
        await self._call("sendChatAction", chat_id=chat_id, action="typing")


def _keyboard(buttons: Buttons) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": label, "url" if action.startswith("https://") else "callback_data": action}
                for label, action in row
            ]
            for row in buttons
        ]
    }
