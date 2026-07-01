from __future__ import annotations

import json
from typing import Any, Protocol

import httpx

from .config import Settings


def _extract_json_object(text: str) -> str:
    """Return the first balanced top-level {...} object found in text.

    Reasoning models sometimes wrap the JSON in prose or a thinking preamble;
    this pulls out the object while respecting braces inside strings.
    """
    start = text.find("{")
    if start == -1:
        raise json.JSONDecodeError("no JSON object found", text, 0)
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise json.JSONDecodeError("unbalanced JSON object", text, start)


def _parse_json_block(text: str) -> dict[str, Any]:
    """Parse a JSON object from model output, tolerating ```json fences and prose."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```", 2)[1]
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.strip().rstrip("`").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return json.loads(_extract_json_object(cleaned))


class LLMProvider(Protocol):
    def complete_json(self, prompt: str, *, system: str) -> dict[str, Any]: ...

    def complete_chat(self, message: str, *, system: str) -> str: ...


# Planning and synthesis call `complete_json` at temperature 0 -- those outputs feed
# directly into recipe execution and must be reproducible. Conversational replies use
# this higher temperature instead, since they're meant to read like a real chat, not a
# deterministic classifier.
_CHAT_TEMPERATURE = 0.7


class OpenAICompatibleProvider:
    """Chat-completions provider for any OpenAI-compatible endpoint (OpenAI, OpenRouter)."""

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4.1-mini",
        *,
        base_url: str = "https://api.openai.com/v1/chat/completions",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url
        self.extra_headers = extra_headers or {}

    def complete_json(self, prompt: str, *, system: str) -> dict[str, Any]:
        response = httpx.post(
            self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}", **self.extra_headers},
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0,
            },
            timeout=120,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return _parse_json_block(content)

    def complete_chat(self, message: str, *, system: str) -> str:
        response = httpx.post(
            self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}", **self.extra_headers},
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": message},
                ],
                "temperature": _CHAT_TEMPERATURE,
            },
            timeout=120,
        )
        response.raise_for_status()
        return str(response.json()["choices"][0]["message"]["content"]).strip()


class OpenRouterProvider(OpenAICompatibleProvider):
    """OpenRouter (https://openrouter.ai) -- OpenAI-compatible chat completions."""

    def __init__(self, api_key: str, model: str = "deepseek/deepseek-v4-flash") -> None:
        super().__init__(
            api_key,
            model,
            base_url="https://openrouter.ai/api/v1/chat/completions",
            extra_headers={
                "HTTP-Referer": "https://github.com/watermelon-notion-agent",
                "X-Title": "Watermelon Notion Agent",
            },
        )


class AnthropicCompatibleProvider:
    def __init__(self, api_key: str, model: str = "claude-3-5-haiku-latest") -> None:
        self.api_key = api_key
        self.model = model

    def complete_json(self, prompt: str, *, system: str) -> dict[str, Any]:
        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 1500,
                "temperature": 0,
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        response.raise_for_status()
        content = response.json()["content"][0]["text"]
        return _parse_json_block(content)

    def complete_chat(self, message: str, *, system: str) -> str:
        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 1024,
                "temperature": _CHAT_TEMPERATURE,
                "system": system,
                "messages": [{"role": "user", "content": message}],
            },
            timeout=120,
        )
        response.raise_for_status()
        return str(response.json()["content"][0]["text"]).strip()


class DeepSeekHttpProvider(OpenAICompatibleProvider):
    """DeepSeek's OpenAI-compatible chat completions endpoint (used by `doctor`)."""

    def __init__(self, api_key: str, model: str = "deepseek-chat") -> None:
        super().__init__(api_key, model, base_url="https://api.deepseek.com/chat/completions")


def build_agent_model(settings: Settings):
    """Build the PydanticAI model that drives the agent tool-loop.

    Resolves in priority order:
      * ``DEEPSEEK_API_KEY``                       -> DeepSeek direct.
      * ``LLM_PROVIDER=openrouter`` + key          -> OpenRouter (defaults to a
        DeepSeek model) so an existing OpenRouter->DeepSeek setup drives the loop.
      * ``LLM_PROVIDER=openai`` + key              -> OpenAI-compatible.
    Returns ``None`` (offline heuristic ``FunctionModel``) when no key is set.
    pydantic-ai is imported lazily so this module stays importable without it.
    """
    provider = settings.llm_provider.lower()
    if settings.deepseek_api_key:
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.deepseek import DeepSeekProvider

        return OpenAIChatModel(
            settings.llm_model or "deepseek-chat",
            provider=DeepSeekProvider(api_key=settings.deepseek_api_key),
        )
    if provider == "openrouter" and settings.openrouter_api_key:
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        return OpenAIChatModel(
            settings.llm_model or "deepseek/deepseek-v4-flash",
            provider=OpenAIProvider(
                base_url="https://openrouter.ai/api/v1", api_key=settings.openrouter_api_key
            ),
        )
    if provider == "openai" and settings.openai_api_key:
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        return OpenAIChatModel(
            settings.llm_model or "gpt-4.1-mini",
            provider=OpenAIProvider(api_key=settings.openai_api_key),
        )
    return None


def build_llm_provider(settings: Settings) -> LLMProvider:
    provider = settings.llm_provider.lower()
    if provider == "deepseek":
        if not settings.deepseek_api_key:
            raise RuntimeError("LLM_PROVIDER=deepseek requires DEEPSEEK_API_KEY")
        return DeepSeekHttpProvider(settings.deepseek_api_key, settings.llm_model or "deepseek-chat")
    if provider == "openrouter":
        if not settings.openrouter_api_key:
            raise RuntimeError("LLM_PROVIDER=openrouter requires OPENROUTER_API_KEY")
        return OpenRouterProvider(
            settings.openrouter_api_key, settings.llm_model or "deepseek/deepseek-v4-flash"
        )
    if provider == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("LLM_PROVIDER=openai requires OPENAI_API_KEY")
        return OpenAICompatibleProvider(settings.openai_api_key, settings.llm_model or "gpt-4.1-mini")
    if provider == "anthropic":
        if not settings.anthropic_api_key:
            raise RuntimeError("LLM_PROVIDER=anthropic requires ANTHROPIC_API_KEY")
        return AnthropicCompatibleProvider(
            settings.anthropic_api_key, settings.llm_model or "claude-3-5-haiku-latest"
        )
    raise RuntimeError(f"Unsupported LLM_PROVIDER: {settings.llm_provider}")
