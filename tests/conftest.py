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
