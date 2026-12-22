"""The LLM toggle: Gemini's free tier or a local Ollama model, optionally with fallback."""

from __future__ import annotations

from google.genai.types import HttpRetryOptions
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.ollama import OllamaProvider

from .config import Settings
from .pacing import PacedModel

# Someone is waiting for the answer, so a model with another after it isn't retried: the next one
# is tried at once. The last retries rate limits and server errors a few times.
GEMINI_RETRY = HttpRetryOptions(
    attempts=3,
    initial_delay=5.0,
    max_delay=20.0,
    exp_base=2.0,
    http_status_codes=[429, 500, 502, 503, 504],
)
GEMINI_NO_RETRY = HttpRetryOptions(attempts=1)
# Give up on a stuck request after this long. The provider's default is 20 minutes.
GEMINI_TIMEOUT_SECONDS = 30


def _ollama(settings: Settings) -> Model:
    return OpenAIChatModel(
        settings.ollama_model, provider=OllamaProvider(base_url=settings.ollama_base_url)
    )


def build_model(settings: Settings) -> Model:
    """The model for the agent. With several, a request that fails on one goes to the next.

    Raises:
        ValueError: If the provider is Google and ``GOOGLE_API_KEY`` is missing.
    """
    if settings.model_provider == "ollama":
        return _ollama(settings)
    if settings.google_api_key is None:
        raise ValueError("GOOGLE_API_KEY is not set")
    key = settings.google_api_key.get_secret_value()
    names = settings.gemini_models
    models: list[Model] = []
    for index, name in enumerate(names):
        last = index == len(names) - 1 and not settings.ollama_fallback
        provider = GoogleProvider(
            api_key=key, retry_options=GEMINI_RETRY if last else GEMINI_NO_RETRY
        )
        gemini = GoogleModel(name, provider=provider, settings={"timeout": GEMINI_TIMEOUT_SECONDS})
        # Each model has its own per-minute limit, so each gets its own pacing.
        models.append(PacedModel(gemini, settings.gemini_min_interval_seconds))
    if settings.ollama_fallback:
        models.append(_ollama(settings))
    return models[0] if len(models) == 1 else FallbackModel(*models)


def describe_error(exc: Exception) -> str:
    """The error, or each model's own error when every model failed."""
    if isinstance(exc, ExceptionGroup):
        return "; ".join(describe_error(inner) for inner in exc.exceptions)
    return f"{type(exc).__name__}: {exc}"
