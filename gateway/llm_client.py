"""OpenAI-compatible async LLM client with strict timeout and validation."""

from __future__ import annotations

from typing import Protocol

import httpx

from .config import GatewayConfig
from .models import BattleState, CommanderDecision
from .prompt_compiler import compile_messages, parse_llm_decision


class CommanderLLMClient(Protocol):
    async def decide(self, state: BattleState) -> CommanderDecision: ...


class OpenAICompatibleClient:
    """Calls any OpenAI-compatible /chat/completions endpoint."""

    def __init__(
        self,
        config: GatewayConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._transport = transport

    async def decide(self, state: BattleState) -> CommanderDecision:
        if not self._config.llm_configured():
            raise RuntimeError("LLM client is not configured (missing API key or disabled)")

        base_url = self._config.llm_base_url.rstrip("/")
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._config.llm_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._config.llm_model,
            "temperature": self._config.llm_temperature,
            "messages": compile_messages(state),
        }

        async with httpx.AsyncClient(
            timeout=self._config.llm_timeout_s,
            transport=self._transport,
        ) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("LLM response missing choices list")
        message = choices[0].get("message", {})
        content = message.get("content", "")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM response missing text content")

        return parse_llm_decision(content, seq=state.seq)
