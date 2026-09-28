"""Unit-тесты клиента Z.ai: парсинг ответа, стриминг SSE и рост max_tokens.

Сеть не используется: _request/_request_stream подменяются заглушками,
_parse_response и StreamAccumulator проверяются напрямую на словарях
формата OpenAI chat completions (включая SSE-чанки стриминга).
"""

from __future__ import annotations

import asyncio

import pytest

from orchestrator.config import Config
from orchestrator.zai_client import (
    MAX_TOKENS_CEILING,
    TOKEN_LIMIT_MARKER,
    ChatResult,
    StreamAccumulator,
    ZaiClient,
    ZaiClientError,
    ZaiRetryableError,
)


def _api_response(content: str, finish_reason: str = "stop") -> dict:
    """Словарь ответа Z.ai: reasoning_content намеренно не попадает в content."""
    return {
        "choices": [
            {
                "message": {
                    "content": content,
                    "reasoning_content": "долгие рассуждения модели",
                },
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 8192,
            "total_tokens": 8292,
        },
    }


class TestParseResponse:
    def test_full_content_parsed_with_stats(self):
        result = ZaiClient._parse_response(
            _api_response("[TRANSFER_TO: Agent_X][STATUS: STARTED]\n## ФИЧИ")
        )
        assert result.content.startswith("[TRANSFER_TO:")
        assert result.finish_reason == "stop"
        assert result.prompt_tokens == 100
        assert result.completion_tokens == 8192
        assert result.total_tokens == 8292

    def test_empty_content_with_length_raises_retryable(self):
        with pytest.raises(ZaiRetryableError, match=r"finish_reason=length"):
            ZaiClient._parse_response(_api_response("", finish_reason="length"))

    def test_token_limit_error_carries_marker_and_tokens(self):
        with pytest.raises(ZaiRetryableError) as exc_info:
            ZaiClient._parse_response(_api_response("", finish_reason="length"))
        assert TOKEN_LIMIT_MARKER in str(exc_info.value)
        assert "completion_tokens=8192" in str(exc_info.value)

    def test_empty_content_with_stop_is_not_transport_error(self):
        """Пустой ответ без length — не ошибка транспорта: конвейер решает
        вопрос ретраем формата (событие empty_response в протоколе)."""
        result = ZaiClient._parse_response(_api_response("", finish_reason="stop"))
        assert result.content == ""
        assert result.finish_reason == "stop"

    def test_whitespace_content_with_length_raises(self):
        with pytest.raises(ZaiRetryableError):
            ZaiClient._parse_response(_api_response("   \n", finish_reason="length"))

    def test_broken_structure_raises_client_error(self):
        with pytest.raises(ZaiClientError, match="Неожиданная структура"):
            ZaiClient._parse_response({"choices": []})


class TestTokenLimitGrowth:
    """И-2: ретрай «лимит исчерпан рассуждениями» удваивает max_tokens."""

    @staticmethod
    def _make_client(monkeypatch) -> ZaiClient:
        async def _no_sleep(delay: float) -> None:
            return None

        monkeypatch.setattr("orchestrator.zai_client.asyncio.sleep", _no_sleep)
        config = Config()
        config.max_retries = 3
        return ZaiClient(config)

    def test_max_tokens_doubles_after_token_limit(self, monkeypatch):
        client = self._make_client(monkeypatch)
        seen: list[int | None] = []

        async def fake_request(payload: dict) -> ChatResult:
            seen.append(payload.get("max_tokens"))
            if len(seen) == 1:
                raise ZaiRetryableError(f"{TOKEN_LIMIT_MARKER} лимит исчерпан")
            return ChatResult(content="готово")

        monkeypatch.setattr(client, "_request", fake_request)
        result = client.chat_sync(
            [{"role": "user", "content": "x"}], max_tokens=8192
        )
        assert result.content == "готово"
        assert seen == [8192, 16384]

    def test_growth_capped_by_ceiling_then_client_error(self, monkeypatch):
        client = self._make_client(monkeypatch)
        seen: list[int | None] = []

        async def always_exhausted(payload: dict) -> ChatResult:
            seen.append(payload.get("max_tokens"))
            raise ZaiRetryableError(f"{TOKEN_LIMIT_MARKER} лимит исчерпан")

        monkeypatch.setattr(client, "_request", always_exhausted)
        with pytest.raises(ZaiClientError, match="после 3 попыток"):
            client.chat_sync(
                [{"role": "user", "content": "x"}], max_tokens=16384
            )
        assert seen == [16384, MAX_TOKENS_CEILING, MAX_TOKENS_CEILING]

    def test_other_retryables_keep_limit(self, monkeypatch):
        client = self._make_client(monkeypatch)
        seen: list[int | None] = []

        async def flaky(payload: dict) -> ChatResult:
            seen.append(payload.get("max_tokens"))
            if len(seen) == 1:
                raise ZaiRetryableError("Сетевая ошибка")
            return ChatResult(content="готово")

        monkeypatch.setattr(client, "_request", flaky)
        client.chat_sync([{"role": "user", "content": "x"}], max_tokens=2048)
        assert seen == [2048, 2048]


def _sse_chunk(
    content: str = "",
    reasoning: str = "",
    finish_reason: str | None = None,
    usage: dict | None = None,
) -> dict:
    """Словарь SSE-чанка стриминга (OpenAI-совместимый формат Z.ai)."""
    delta: dict = {}
    if reasoning:
        delta["reasoning_content"] = reasoning
    if content:
        delta["content"] = content
    choice: dict = {"index": 0, "delta": delta}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    chunk: dict = {"choices": [choice]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


class TestStreamAccumulator:
    """О-3: раздельная аккумуляция reasoning/content и живые дельты."""

    def test_accumulates_and_emits_deltas(self):
        events: list[tuple[str, str]] = []
        accumulator = StreamAccumulator(
            on_delta=lambda kind, text: events.append((kind, text))
        )
        accumulator.feed(_sse_chunk(reasoning="думаю над"))
        accumulator.feed(_sse_chunk(reasoning=" задачей"))
        accumulator.feed(_sse_chunk(content="[TRANSFER_TO: Agent_Planner]"))
        accumulator.feed(
            _sse_chunk(
                content="[STATUS: STARTED]",
                finish_reason="stop",
                usage={
                    "prompt_tokens": 100,
                    "completion_tokens": 8192,
                    "total_tokens": 8292,
                },
            )
        )
        accumulator.mark_done()
        result = accumulator.finish()
        assert result.content == "[TRANSFER_TO: Agent_Planner][STATUS: STARTED]"
        assert result.reasoning_content == "думаю над задачей"
        assert result.finish_reason == "stop"
        assert result.total_tokens == 8292
        assert events[0] == ("reasoning", "думаю над")
        assert events[-1] == ("content", "[STATUS: STARTED]")

    def test_usage_only_chunk_is_accepted(self):
        accumulator = StreamAccumulator()
        accumulator.feed(_sse_chunk(content="ok", finish_reason="stop"))
        accumulator.feed({"choices": [], "usage": {"total_tokens": 5}})
        accumulator.mark_done()
        assert accumulator.finish().total_tokens == 5

    def test_token_limit_raises_retryable_with_marker(self):
        """И-2 в стриме: reasoning съел лимит, content пуст, length."""
        accumulator = StreamAccumulator()
        accumulator.feed(
            _sse_chunk(
                reasoning="очень долгие рассуждения",
                finish_reason="length",
                usage={"completion_tokens": 8192, "total_tokens": 8292},
            )
        )
        with pytest.raises(ZaiRetryableError) as exc_info:
            accumulator.finish()
        assert TOKEN_LIMIT_MARKER in str(exc_info.value)
        assert "completion_tokens=8192" in str(exc_info.value)

    def test_broken_stream_without_content_raises_retryable(self):
        accumulator = StreamAccumulator()  # нет [DONE], нет ни одной дельты
        with pytest.raises(ZaiRetryableError, match="Обрыв SSE-потока"):
            accumulator.finish()

    def test_content_without_done_is_accepted(self):
        """Сервер может не прислать [DONE]: контент есть — ответ годен."""
        accumulator = StreamAccumulator()
        accumulator.feed(_sse_chunk(content="[TRANSFER_TO: X]", finish_reason="stop"))
        assert accumulator.finish().content.startswith("[TRANSFER_TO")


class TestChatStreamRetries:
    """chat_stream: ретраи идентичны chat() — И-2 удваивает max_tokens."""

    @staticmethod
    def _make_client(monkeypatch) -> ZaiClient:
        async def _no_sleep(delay: float) -> None:
            return None

        monkeypatch.setattr("orchestrator.zai_client.asyncio.sleep", _no_sleep)
        config = Config()
        config.max_retries = 3
        return ZaiClient(config)

    def test_stream_flag_and_token_limit_growth(self, monkeypatch):
        client = self._make_client(monkeypatch)
        seen: list[dict] = []

        async def fake_stream(payload: dict, on_delta) -> ChatResult:
            seen.append(dict(payload))  # копия: ретраи мутируют payload
            if len(seen) == 1:
                raise ZaiRetryableError(f"{TOKEN_LIMIT_MARKER} лимит исчерпан")
            if on_delta is not None:
                on_delta("content", "готово")
            return ChatResult(content="готово")

        async def run() -> ChatResult:
            return await client.chat_stream(
                [{"role": "user", "content": "x"}], max_tokens=8192
            )

        monkeypatch.setattr(client, "_request_stream", fake_stream)
        result = asyncio.run(run())
        assert result.content == "готово"
        assert seen[0]["stream"] is True
        assert [payload["max_tokens"] for payload in seen] == [8192, 16384]

    def test_retry_replays_stream_from_scratch(self, monkeypatch):
        """Повтор стрима начинает поток заново — дельты повторяются."""
        client = self._make_client(monkeypatch)
        calls = 0

        async def flaky(payload: dict, on_delta) -> ChatResult:
            nonlocal calls
            calls += 1
            if on_delta is not None:
                on_delta("reasoning", f"попытка {calls}")
            if calls == 1:
                raise ZaiRetryableError("Сетевая ошибка (стрим)")
            return ChatResult(content="готово")

        deltas: list[tuple[str, str]] = []

        async def run() -> ChatResult:
            return await client.chat_stream(
                [{"role": "user", "content": "x"}],
                on_delta=lambda kind, text: deltas.append((kind, text)),
            )

        monkeypatch.setattr(client, "_request_stream", flaky)
        result = asyncio.run(run())
        assert result.content == "готово"
        assert deltas == [("reasoning", "попытка 1"), ("reasoning", "попытка 2")]