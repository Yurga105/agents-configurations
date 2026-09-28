"""Клиент Z.ai для оркестратора AaaT (Этапы 1-2, ROADMAP.md).

Ответственности (Правило 3 Конституции, адаптация для оркестратора):
- запросы chat completions по OpenAI-совместимому протоколу Z.ai;
- стриминг ответов (chat_stream): SSE-чанки data: с раздельной трансляцией
  рассуждений (delta.reasoning_content) и видимого ответа (delta.content)
  в колбэк on_delta — живой ход модели вместо «чёрного экрана» (О-3);
- ретраи с экспоненциальной задержкой на 429/5xx и сетевых ошибках;
- явные таймауты и учёт расхода токенов;
- понятные логи и тексты ошибок.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from .config import Config

logger = logging.getLogger("orchestrator.zai_client")

#: Потолок адаптивного роста max_tokens при ретраях «лимит исчерпан
#: рассуждениями» (И-2 пилота): каждое удвоение ограничено этим значением.
MAX_TOKENS_CEILING = 32768

#: Маркер ошибки «пустой ответ из-за исчерпания лимита токенов» (И-2).
TOKEN_LIMIT_MARKER = "[token_limit_exhausted]"


@dataclass
class ChatResult:
    """Результат одного вызова chat completions."""

    content: str
    reasoning_content: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    finish_reason: str = ""
    raw: dict = field(default_factory=dict)


class ZaiRetryableError(Exception):
    """Повторяемая ошибка: сеть, 429, 5xx, невалидный JSON ответа."""


class ZaiClientError(Exception):
    """Итоговая ошибка: попытки исчерпаны или ошибка неповторяемая (4xx)."""


@dataclass
class StreamAccumulator:
    """Аккумулятор SSE-чанков стриминга — тестируемое ядро chat_stream.

    Раздельно собирает видимый ответ (delta.content) и рассуждения модели
    (delta.reasoning_content) и сразу транслирует дельты в колбэк
    on_delta(kind, text), где kind — "reasoning" | "content". Обрыв потока
    без [DONE] и пустой контент классифицируются как повторяемые ошибки.
    """

    on_delta: Callable[[str, str], None] | None = None
    content_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict = field(default_factory=dict)
    done: bool = False

    def feed(self, chunk: dict) -> None:
        """Поглотить один SSE-чанк (словарь из строки data: {...})."""
        if not isinstance(chunk, dict):
            return
        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            return
        choice = choices[0] or {}
        if choice.get("finish_reason"):
            self.finish_reason = str(choice["finish_reason"])
        delta = choice.get("delta") or {}
        reasoning = delta.get("reasoning_content") or ""
        if reasoning:
            self.reasoning_parts.append(reasoning)
            if self.on_delta is not None:
                self.on_delta("reasoning", reasoning)
        content = delta.get("content") or ""
        if content:
            self.content_parts.append(content)
            if self.on_delta is not None:
                self.on_delta("content", content)

    def mark_done(self) -> None:
        """Зафиксировать терминальный чанк data: [DONE]."""
        self.done = True

    def finish(self) -> ChatResult:
        """Собрать итог потока; И-2 и обрыв — повторяемые ошибки."""
        content = "".join(self.content_parts)
        reasoning = "".join(self.reasoning_parts)
        usage = self.usage or {}
        try:
            completion_tokens = int(usage.get("completion_tokens", 0) or 0)
            prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
            total_tokens = int(usage.get("total_tokens", 0) or 0)
        except (TypeError, ValueError) as error:
            raise ZaiClientError(
                f"Некорректная секция usage в SSE-потоке: {usage}"
            ) from error
        if not content.strip() and self.finish_reason == "length":
            logger.warning(
                "Стрим: пустой content при finish_reason=length "
                "(completion_tokens=%s).",
                completion_tokens,
            )
            raise ZaiRetryableError(
                f"{TOKEN_LIMIT_MARKER} Лимит токенов исчерпан до появления "
                f"видимого ответа (finish_reason=length, "
                f"completion_tokens={completion_tokens}): reasoning-модель "
                f"потратила весь max_tokens на рассуждения"
            )
        if not content.strip() and not self.done and not reasoning:
            raise ZaiRetryableError(
                "Обрыв SSE-потока: чанк data: [DONE] не получен, "
                "ни reasoning, ни content не пришли"
            )
        return ChatResult(
            content=content,
            reasoning_content=reasoning,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            finish_reason=self.finish_reason,
        )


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

        return await self._run_with_retries(payload, self._request)

    async def chat_stream(
        self,
        messages: list[dict],
        temperature: float = 0.3,
        max_tokens: int | None = None,
        thinking: str | None = None,
        reasoning_effort: str | None = None,
        on_delta: Callable[[str, str], None] | None = None,
    ) -> ChatResult:
        """Стриминговый запрос: ход модели транслируется в on_delta.

        payload дополнен "stream": true; сервер отвечает SSE-чанками
        data: {...} до data: [DONE]. Рассуждения (delta.reasoning_content)
        и видимый ответ (delta.content) приходят раздельно и сразу уходят
        в on_delta(kind, text) — терминал показывает живой поток мыслей
        вместо минут «чёрного экрана» (О-3 пилота).

        Возвращаемый ChatResult идентичен chat() плюс reasoning_content;
        семантика ретраев и защиты И-2 полностью совпадает с chat()
        (удвоение max_tokens при «лимит исчерпан рассуждениями»,
        экспоненциальная задержка). При повторе поток начинается заново —
        дельты on_delta могут повториться.
        """
        payload: dict = {
            "model": self._config.zai_model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if thinking is not None:
            payload["thinking"] = {"type": thinking}
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        return await self._run_with_retries(
            payload,
            lambda stream_payload: self._request_stream(stream_payload, on_delta),
        )

    async def _run_with_retries(self, payload: dict, fetch) -> ChatResult:
        """Ретраи с экспоненциальной задержкой; И-2: адаптивный рост
        max_tokens при исчерпании лимита рассуждениями."""
        attempt = 0
        last_error: Exception | None = None
        while attempt < self._config.max_retries:
            attempt += 1
            try:
                return await fetch(payload)
            except ZaiRetryableError as error:
                last_error = error
                if TOKEN_LIMIT_MARKER in str(error):
                    # И-2 пилота: reasoning-модель израсходовала max_tokens
                    # на рассуждения (content пуст, finish_reason=length).
                    # Повтор с тем же лимитом воспроизведёт причину —
                    # удваиваем бюджет до потолка.
                    current = payload.get("max_tokens")
                    if isinstance(current, int) and current < MAX_TOKENS_CEILING:
                        payload["max_tokens"] = min(current * 2, MAX_TOKENS_CEILING)
                        logger.warning(
                            "max_tokens поднят до %s и запрос повторяется.",
                            payload["max_tokens"],
                        )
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

    async def _request_stream(
        self, payload: dict, on_delta: Callable[[str, str], None] | None = None
    ) -> ChatResult:
        """Одна SSE-попытка стриминга (см. chat_stream).

        Сетевые ошибки (включая обрыв соединения во время чтения) —
        повторяемые; 429/5xx — повторяемые; прочие 4xx — нет.
        """
        accumulator = StreamAccumulator(on_delta=on_delta)
        try:
            async with httpx.AsyncClient(
                timeout=self._config.request_timeout_seconds
            ) as client:
                async with client.stream(
                    "POST", self._endpoint, headers=self._headers, json=payload
                ) as response:
                    if response.status_code != 200:
                        body = (await response.aread()).decode("utf-8", "replace")
                        body = body[:500]
                        if response.status_code == 429 or response.status_code >= 500:
                            raise ZaiRetryableError(
                                f"HTTP {response.status_code}: {body}"
                            )
                        raise ZaiClientError(
                            f"HTTP {response.status_code} "
                            f"(неповторяемая ошибка): {body}"
                        )
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if not data:
                            continue
                        if data == "[DONE]":
                            accumulator.mark_done()
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError as error:
                            raise ZaiRetryableError(
                                f"Невалидный JSON в SSE-чанке: {error}"
                            ) from error
                        accumulator.feed(chunk)
        except httpx.HTTPError as error:
            raise ZaiRetryableError(f"Сетевая ошибка (стрим): {error!r}") from error
        return accumulator.finish()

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
        """Извлечь контент и статистику из ответа API.

        И-2 пилота: glm-5.3 (always-thinking) способна израсходовать весь
        max_tokens на reasoning и вернуть HTTP 200 с пустым content и
        finish_reason="length". Такой ответ бесполезен конвейеру (маркер
        не появится) и не «вылечится» напоминанием формата, поэтому
        классифицируется как повторяемая ошибка — chat() повторит запрос
        с удвоенным лимитом (см. TOKEN_LIMIT_MARKER / MAX_TOKENS_CEILING).
        """
        try:
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            content = (choice.get("message") or {}).get("content", "") or ""
            finish_reason = str(choice.get("finish_reason", "") or "")
            completion_tokens = int(usage.get("completion_tokens", 0))
            prompt_tokens = int(usage.get("prompt_tokens", 0))
            total_tokens = int(usage.get("total_tokens", 0))
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ZaiClientError(f"Неожиданная структура ответа: {data}") from error
        if not content.strip() and finish_reason == "length":
            logger.warning(
                "Пустой content при finish_reason=length: reasoning израсходовал "
                "лимит токенов (completion_tokens=%s).",
                completion_tokens,
            )
            raise ZaiRetryableError(
                f"{TOKEN_LIMIT_MARKER} Лимит токенов исчерпан до появления "
                f"видимого ответа (finish_reason=length, "
                f"completion_tokens={completion_tokens}): reasoning-модель "
                f"потратила весь max_tokens на рассуждения"
            )
        return ChatResult(
            content=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            finish_reason=finish_reason,
            raw=data,
        )
