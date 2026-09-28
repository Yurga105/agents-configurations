"""Клиент Z.ai для оркестратора AaaT (Этапы 1-2, ROADMAP.md).

Ответственности (Правило 3 Конституции, адаптация для оркестратора):
- запросы chat completions по OpenAI-совместимому протоколу Z.ai;
- ретраи с экспоненциальной задержкой на 429/5xx и сетевых ошибках;
- явные таймауты и учёт расхода токенов;
- понятные логи и тексты ошибок.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import httpx

from .config import Config

logger = logging.getLogger("orchestrator.zai_client")


@dataclass
class ChatResult:
    """Результат одного вызова chat completions."""

    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    finish_reason: str = ""
    raw: dict = field(default_factory=dict)


class ZaiRetryableError(Exception):
    """Повторяемая ошибка: сеть, 429, 5xx, невалидный JSON ответа."""


class ZaiClientError(Exception):
    """Итоговая ошибка: попытки исчерпаны или ошибка неповторяемая (4xx)."""


class ZaiClient:
    """OpenAI-совместимый клиент Z.ai (по умолчанию модель glm-5.3)."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._endpoint = f"{config.zai_base_url}/chat/completions"
        self._headers = {
            "Authorization": f"Bearer {config.zai_api_key}",
            "Content-Type": "application/json",
            "Accept-Language": "en-US,en",
        }

    async def chat(
        self,
        messages: list[dict],
        temperature: float = 0.3,
        max_tokens: int | None = None,
        thinking: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ChatResult:
        """Отправить запрос к модели с ретраями и экспоненциальной задержкой.

        thinking: None — режим по умолчанию на сервере; строка — значение
        ``thinking.type`` ("enabled"/"disabled" для GLM-4.x/4.7). Внимание:
        glm-5.3 всегда думает (forced thinking) и принимает только
        "enabled"; значение "disabled" отвергается с HTTP 400 (код 1210).

        reasoning_effort: уровень reasoning для glm-5.x — "low" | "high" |
        "max" (по умолчанию на сервере "max"). Для коротких технических
        запросов (смоук-тесты, парсинг маркеров) используйте "low" и
        достаточный max_tokens: reasoning-текст расходует лимит до
        появления видимого ответа.
        """
        payload: dict = {
            "model": self._config.zai_model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if thinking is not None:
            payload["thinking"] = {"type": thinking}
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort

        attempt = 0
        last_error: Exception | None = None
        while attempt < self._config.max_retries:
            attempt += 1
            try:
                return await self._request(payload)
            except ZaiRetryableError as error:
                last_error = error
                if attempt >= self._config.max_retries:
                    break
                delay = min(2.0 ** attempt, 30.0)
                logger.warning(
                    "Попытка %s/%s не удалась (%s). Повтор через %.1f сек.",
                    attempt,
                    self._config.max_retries,
                    error,
                    delay,
                )
                await asyncio.sleep(delay)
        raise ZaiClientError(
            f"Запрос к Z.ai не удался после {attempt} попыток: {last_error}"
        ) from last_error

    def chat_sync(
        self,
        messages: list[dict],
        temperature: float = 0.3,
        max_tokens: int | None = None,
        thinking: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ChatResult:
        """Синхронная обёртка для скриптов и смоук-тестов."""
        return asyncio.run(
            self.chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking=thinking,
                reasoning_effort=reasoning_effort,
            )
        )

    async def _request(self, payload: dict) -> ChatResult:
        """Одна HTTP-попытка. Классифицирует ошибки на повторяемые/нет."""
        try:
            async with httpx.AsyncClient(
                timeout=self._config.request_timeout_seconds
            ) as client:
                response = await client.post(
                    self._endpoint, headers=self._headers, json=payload
                )
        except httpx.HTTPError as error:
            raise ZaiRetryableError(f"Сетевая ошибка: {error!r}") from error

        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError as error:
                raise ZaiRetryableError(f"Невалидный JSON в ответе: {error}") from error
            return self._parse_response(data)

        body = response.text[:500]
        if response.status_code == 429 or response.status_code >= 500:
            raise ZaiRetryableError(f"HTTP {response.status_code}: {body}")
        raise ZaiClientError(
            f"HTTP {response.status_code} (неповторяемая ошибка): {body}"
        )

    @staticmethod
    def _parse_response(data: dict) -> ChatResult:
        """Извлечь контент и статистику из ответа API."""
        try:
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            return ChatResult(
                content=(choice.get("message") or {}).get("content", ""),
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
                total_tokens=int(usage.get("total_tokens", 0)),
                finish_reason=str(choice.get("finish_reason", "")),
                raw=data,
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ZaiClientError(f"Неожиданная структура ответа: {data}") from error
