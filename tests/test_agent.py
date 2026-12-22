"""The agent calls its read-only tools and answers from what they return."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel

from t2hq.agent import INSTRUCTIONS, Deps, build_agent
from t2hq.cli import _asker
from t2hq.config import Settings
from t2hq.droids import Droids
from t2hq.llm import GEMINI_RETRY, build_model
from t2hq.pacing import PacedModel


def scripted(tool: str, args: dict[str, Any]) -> tuple[FunctionModel, list[Any]]:
    """Call ``tool`` once, then answer with what it returned."""
    returned: list[Any] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        for message in messages:
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    returned.append(part.content)
                    return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=[ToolCallPart(tool_name=tool, args=args)])

    return FunctionModel(respond), returned


async def test_tools_are_read_only(droids: Droids) -> None:
    model, _ = scripted("status", {})
    agent = build_agent(model)
    names = set(agent._function_toolset.tools)  # noqa: SLF001 - checking the tool list
    assert names == {
        "status",
        "last_report",
        "recent_runs",
        "show_config",
        "dry_run",
        "suggestions",
    }
    assert "No tool can place, change or cancel an order" in INSTRUCTIONS


async def test_status_tool(droids: Droids) -> None:
    model, returned = scripted("status", {})
    result = await build_agent(model).run("how are things?", deps=Deps(droids))
    assert result.output == "done"
    assert returned[0]["droids"]["t2-d2"]["last_run"]["status"] == "ok"


async def test_dry_run_tool(droids: Droids, apps: Path) -> None:
    model, returned = scripted("dry_run", {"droid": "t2-d2", "session": "eu_morning"})
    await build_agent(model).run("dry-run d2", deps=Deps(droids))
    assert returned[0]["summary"] == "3 decisions, 0 trades simulated"
    assert "--dry-run" in (apps / "t2-d2/.venv/bin/calls.log").read_text()


async def test_tool_errors_come_back_as_text(droids: Droids) -> None:
    model, returned = scripted("dry_run", {"droid": "t2-d2"})
    await build_agent(model).run("dry-run d2", deps=Deps(droids))
    assert "needs a session" in returned[0]


async def test_large_results_are_clipped(droids: Droids, apps: Path) -> None:
    big = {"status": "ok", "result": {"decisions": [{"reason": "x" * 100}] * 200}}
    (apps / "t2-d2/var/runs/20261120T000000Z-big.json").write_text(json.dumps(big))
    model, returned = scripted("last_report", {"droid": "t2-d2"})
    await build_agent(model).run("last d2 run?", deps=Deps(droids))
    assert returned[0].endswith("(truncated)") and len(returned[0]) < 7000


def settings(**values: Any) -> Settings:
    return Settings(google_api_key=SecretStr("k"), _env_file=None, **values)  # type: ignore[call-arg]


def names(model: Model) -> list[str]:
    return [m.model_name for m in model.models] if isinstance(model, FallbackModel) else []


def test_model_toggle() -> None:
    assert isinstance(build_model(settings(gemini_model="gemini-a")), PacedModel)
    listed = build_model(settings(gemini_model=" gemini-a, gemini-b ,"))
    assert names(listed) == ["gemini-a", "gemini-b"]
    with_ollama = build_model(
        settings(gemini_model="gemini-a", ollama_fallback=True, ollama_model="local")
    )
    assert names(with_ollama) == ["gemini-a", "local"]
    local = build_model(settings(model_provider="ollama"))
    assert not isinstance(local, PacedModel | FallbackModel)
    with pytest.raises(ValueError, match="at least one model"):
        settings(gemini_model=" , ")


@pytest.fixture
def gemini(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand in for the Gemini API: a model answers unless it's in ``down``."""
    api: dict[str, Any] = {"down": set(), "calls": [], "timeouts": set()}

    async def send(self: httpx2.AsyncClient, request: httpx2.Request, **_: Any) -> httpx2.Response:
        name = request.url.path.rsplit("/", 1)[-1].split(":")[0]
        api["calls"].append(name)
        api["timeouts"].add(request.extensions["timeout"]["read"])
        if name in api["down"]:
            error = {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}
            return httpx2.Response(503, json={"error": error}, request=request)
        content = {"role": "model", "parts": [{"text": f"from {name}"}]}
        body = {"candidates": [{"content": content, "finishReason": "STOP"}], "modelVersion": name}
        return httpx2.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr(GEMINI_RETRY, "initial_delay", 0.01)
    monkeypatch.setattr(GEMINI_RETRY, "max_delay", 0.01)
    return api


async def test_an_overloaded_model_hands_over_at_once(
    droids: Droids, gemini: dict[str, Any]
) -> None:
    gemini["down"] = {"gemini-a"}
    ask = _asker(settings(gemini_model="gemini-a,gemini-b"), droids)
    assert await ask("hello", []) == "from gemini-b"
    assert gemini["calls"] == ["gemini-a", "gemini-b"]
    assert gemini["timeouts"] == {30}


async def test_when_every_model_fails_the_operator_is_told(
    droids: Droids, gemini: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    gemini["down"] = {"gemini-a", "gemini-b"}
    ask = _asker(settings(gemini_model="gemini-a,gemini-b"), droids)
    assert "every model failed" in await ask("hello", [])
    assert gemini["calls"] == ["gemini-a"] + ["gemini-b"] * 3
    assert "gemini-a" in caplog.text and "gemini-b" in caplog.text and "503" in caplog.text
