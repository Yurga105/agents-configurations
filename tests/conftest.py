"""Общие хелперы тестов конвейера (Этапы 3-4).

ScriptedClient подменяет API Z.ai предзаданными ответами;
сценарии ответов содержат обязательные секции реестра агентов.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from orchestrator.state_manager import StateManager

F_SECTIONS = "## РЕЗЮМЕ\nкоординация\n## ПЕРЕДАЧА\nпередача дальше"
P_SECTIONS = (
    "## ФИЧИ\nфичи\n## СХЕМА_ДАННЫХ\nсхема\n## АРХИТЕКТУРА\nслои\n## ШАГИ\nшаги"
)
C_SECTIONS = "## ФАЙЛЫ\nфайлы\n## КОД\nкод"
T_SECTIONS = "## ВЕРДИКТ\nвердикт\n## ТЕСТЫ\nтесты"


def reply(agent: str, status: str, sections: str) -> str:
    """Ответ агента: маркер + обязательные секции."""
    return f"[TRANSFER_TO: {agent}][STATUS: {status}]\n{sections}"


class ScriptedClient:
    """Заглушка API Z.ai: выдаёт предзаданные ответы по порядку."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls: list[dict] = []

    async def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        return SimpleNamespace(
            content=self._replies.pop(0),
            prompt_tokens=10,
            completion_tokens=32,
            total_tokens=42,
            finish_reason="stop",
        )


@pytest.fixture()
def make_state(tmp_path):
    """Фабрика файла состояния во временной папке."""

    def _make(active_agent: str = "Agent_Facilitator", error_loops: int = 0):
        path = tmp_path / "project_state.json"
        path.write_text(
            json.dumps(
                {
                    "project_name": "dry_run",
                    "current_stage": "PLANNING",
                    "active_agent": active_agent,
                    "error_loop_count": error_loops,
                    "required_resources": [],
                    "history": [],
                }
            ),
            encoding="utf-8",
        )
        return StateManager(path)

    return _make


class ScriptedStreamClient:
    """Заглушка API со стримингом: ответ выдаётся дельтами + рассуждения.

    Контракт chat_stream() реального ZaiClient: колбэк
    on_delta(kind, text) для reasoning/content, результат с полем
    reasoning_content (О-3: живой ход модели в терминале).
    """

    def __init__(self, replies: list[str], reasoning: str = "обдумываю задачу"):
        self._replies = list(replies)
        self._reasoning = reasoning
        self.calls: list[dict] = []

    async def chat_stream(self, messages, on_delta=None, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        reply_text = self._replies.pop(0)
        if on_delta is not None:
            if self._reasoning:
                on_delta("reasoning", self._reasoning)
            for index in range(0, len(reply_text), 7):
                on_delta("content", reply_text[index : index + 7])
        return SimpleNamespace(
            content=reply_text,
            reasoning_content=self._reasoning,
            prompt_tokens=10,
            completion_tokens=32,
            total_tokens=42,
            finish_reason="stop",
        )


class ProgressCollector:
    """Двойник ConsoleProgress: накапливает события живого прогресса."""

    def __init__(self) -> None:
        self.turns_started: list[tuple[str, int, int]] = []
        self.deltas: list[tuple[str, str]] = []
        self.events: list[str] = []
        self.waiting: list[int] = []

    def turn_start(self, agent, spec, attempt, max_attempts):
        self.turns_started.append((agent, attempt, max_attempts))

    def waiting_first_token(self, seconds):
        self.waiting.append(seconds)

    def delta(self, kind, text):
        self.deltas.append((kind, text))

    def event(self, text):
        self.events.append(text)
