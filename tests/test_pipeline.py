"""Dry-run тесты конвейера (Этап 3, DoD ROADMAP.md).

Заглушка ScriptedClient подменяет API Z.ai: ответы предзаданы сценарием,
персоны и файл состояния — реальные. Проверки DoD:
1) сухой прогон проходит полный цикл до VERIFIED;
2) передача несуществующему агенту отклоняется (BLOCKED);
3) при 3 неудачных циклах конвейер переходит в BLOCKED.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from conftest import ProgressCollector, ScriptedStreamClient
from orchestrator.models import AgentName, AgentStatus
from orchestrator.pipeline import Pipeline
from orchestrator.session_log import SessionLog
from orchestrator.state_manager import StateManager

F_SECTIONS = "## РЕЗЮМЕ\nкоординация\n## ПЕРЕДАЧА\nпередача дальше"
P_SECTIONS = (
    "## ФИЧИ\nфичи\n## СХЕМА_ДАННЫХ\nсхема\n## АРХИТЕКТУРА\nслои\n## ШАГИ\nшаги"
)
C_SECTIONS = "## ФАЙЛЫ\nфайлы\n## КОД\nкод"
T_SECTIONS = "## ВЕРДИКТ\nвердикт\n## ТЕСТЫ\nтесты"


def reply(agent: str, status: str, sections: str) -> str:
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


#: Полный цикл: Фасилитатор -> Планировщик -> Кодер -> Тестер -> Фасилитатор.
FULL_CYCLE = [
    reply("Agent_Planner", "STARTED", F_SECTIONS),
    reply("Agent_Facilitator", "IN_PROGRESS", P_SECTIONS),
    reply("Agent_Coder", "STARTED", F_SECTIONS),
    reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
    reply("Agent_Tester", "STARTED", F_SECTIONS),
    reply("Agent_Facilitator", "VERIFIED", T_SECTIONS),
]


class TestDryRunFullCycle:
    def test_full_cycle_reaches_verified(self, make_state):
        sm = make_state()
        client = ScriptedClient(FULL_CYCLE)
        report = asyncio.run(
            Pipeline(client, sm).run("Пилотная задача: офлайн-справочник")
        )
        assert report.final_status is AgentStatus.VERIFIED
        assert not report.blocked
        assert report.turns_count == 6
        state = sm.load()
        assert state.active_agent is AgentName.FACILITATOR
        assert state.error_loop_count == 0
        events = [h.event for h in state.history]
        assert events.count("handoff") == 6
        assert "marker_format_failed" not in events

    def test_real_persona_and_format_in_prompt(self, make_state):
        client = ScriptedClient(FULL_CYCLE)
        asyncio.run(Pipeline(client, make_state()).run("задача"))
        system = client.calls[0]["messages"][0]["content"]
        user = client.calls[0]["messages"][1]["content"]
        assert "ФАСИЛИТАТОР" in system  # реальная persona загружена
        assert "ФОРМАТ ОТВЕТА" in system
        assert "задача" in user

    def test_reasoning_params_from_registry(self, make_state):
        client = ScriptedClient([FULL_CYCLE[0]])
        asyncio.run(Pipeline(client, make_state()).run_turn("задача"))
        kwargs = client.calls[0]["kwargs"]
        assert kwargs["reasoning_effort"] == "low"  # фасилитатор
        assert kwargs["max_tokens"] == 2048
        assert kwargs["thinking"] == "enabled"

    def test_waiting_user_is_terminal(self, make_state):
        client = ScriptedClient(
            [reply("Agent_Facilitator", "WAITING_USER", F_SECTIONS)]
        )
        report = asyncio.run(Pipeline(client, make_state()).run("задача"))
        assert report.final_status is AgentStatus.WAITING_USER
        assert report.turns_count == 1

    def test_success_resets_error_loop(self, make_state):
        sm = make_state(error_loops=2)
        client = ScriptedClient([FULL_CYCLE[0]])
        asyncio.run(Pipeline(client, sm, max_turns=1).run("задача"))
        assert sm.load().error_loop_count == 0

class TestUnknownAgentRejected:
    def test_transfer_to_unknown_agent_blocks(self, make_state):
        sm = make_state()
        client = ScriptedClient(
            [reply("Agent_Reviewer", "DONE", F_SECTIONS)] * 3
        )
        report = asyncio.run(Pipeline(client, sm).run("задача"))
        assert report.blocked
        assert report.final_status is AgentStatus.BLOCKED
        assert len(client.calls) == 3  # 1 запрос + 2 повтора с напоминанием
        assert "НАПОМИНАНИЕ ФОРМАТА" in client.calls[-1]["messages"][1]["content"]
        assert any(
            h.event == "marker_format_failed" for h in sm.load().history
        )


class TestErrorLoopBlocked:
    def test_three_failed_gate_cycles_block(self, make_state):
        sm = make_state()
        # маркер валиден, но обязательных секций нет -> гейт возвращает задачу
        client = ScriptedClient(
            [reply("Agent_Planner", "STARTED", "ответ без секций")] * 3
        )
        report = asyncio.run(Pipeline(client, sm).run("задача"))
        assert report.blocked
        assert report.final_status is AgentStatus.BLOCKED
        assert "error_loop_count=3" in report.stopped_reason
        state = sm.load()
        assert state.error_loop_count == 3
        events = [h.event for h in state.history]
        assert events.count("gate_returned") == 3
        assert "pipeline_blocked" in events

    def test_invalid_handoff_returns_task_to_same_agent(self, make_state):
        sm = make_state(active_agent="Agent_Coder")
        client = ScriptedClient([reply("Agent_Tester", "STARTED", C_SECTIONS)])
        report = asyncio.run(Pipeline(client, sm, max_turns=1).run("задача"))
        assert report.final_status is AgentStatus.IN_PROGRESS
        state = sm.load()
        assert state.active_agent is AgentName.CODER  # задача возвращена
        assert state.error_loop_count == 1
        assert any(h.event == "gate_returned" for h in state.history)


class TestEmptyResponseLogging:
    """И-2 пилота: пустой ответ модели фиксируется в протокол сессии."""

    def test_empty_response_logged_with_details(self, make_state):
        class FakeSessionLog:
            def __init__(self) -> None:
                self.events: list[tuple[str, str]] = []

            def log_event(self, name: str, details: str) -> None:
                self.events.append((name, details))

        fake_log = FakeSessionLog()
        client = ScriptedClient(["", "", ""])  # все 3 попытки пустые
        turn = asyncio.run(
            Pipeline(client, make_state(), session_log=fake_log).run_turn("задача")
        )
        assert turn.marker is None
        assert turn.attempts == 3  # 1 запрос + 2 повтора с напоминанием
        names = [name for name, _ in fake_log.events]
        assert names.count("empty_response") == 3
        assert "finish_reason=" in fake_log.events[0][1]
        assert "completion_tokens=32" in fake_log.events[0][1]

    def test_nonempty_response_not_logged_as_empty(self, make_state):
        class FakeSessionLog:
            def __init__(self) -> None:
                self.events: list[tuple[str, str]] = []

            def log_event(self, name: str, details: str) -> None:
                self.events.append((name, details))

        fake_log = FakeSessionLog()
        client = ScriptedClient([FULL_CYCLE[0]])
        asyncio.run(
            Pipeline(client, make_state(), session_log=fake_log).run_turn("задача")
        )
        assert fake_log.events == []


class TestSubagentDoneRejected:
    """О-4 пилота (сессия 4): DONE Планировщика закрывал весь конвейер.
    Теперь гейт возвращает задачу — сессия продолжается до IN_PROGRESS."""

    def test_planner_done_returns_task_not_terminal(self, make_state):
        sm = make_state(active_agent="Agent_Planner")
        client = ScriptedClient(
            [
                reply("Agent_Facilitator", "DONE", P_SECTIONS),  # отклонено гейтом
                reply("Agent_Facilitator", "IN_PROGRESS", P_SECTIONS),  # корректно
            ]
        )
        report = asyncio.run(Pipeline(client, sm, max_turns=2).run("задача"))
        # Лимит ходов исчерпан, терминала DONE не было — статус IN_PROGRESS.
        assert report.final_status is AgentStatus.IN_PROGRESS
        state = sm.load()
        assert state.active_agent is AgentName.FACILITATOR
        events = [h.event for h in state.history]
        assert events.count("gate_returned") == 1
        assert "handoff" in events


class TestLiveProgressAndBrief:
    """О-3: стриминг дельт в прогресс; проектная схема: бриф в промпте."""

    def test_stream_client_used_with_progress(self, make_state):
        progress = ProgressCollector()
        client = ScriptedStreamClient([reply("Agent_Planner", "STARTED", F_SECTIONS)])
        turn = asyncio.run(
            Pipeline(client, make_state(), progress=progress).run_turn("задача")
        )
        assert progress.turns_started == [("Agent_Facilitator", 1, 3)]
        kinds = [kind for kind, _ in progress.deltas]
        assert "reasoning" in kinds and "content" in kinds
        streamed = "".join(text for kind, text in progress.deltas if kind == "content")
        assert streamed == turn.response
        assert turn.reasoning_content == "обдумываю задачу"
        assert progress.waiting == []  # дельты пришли раньше таймера (30 с)

    def test_plain_client_without_stream_still_works(self, make_state):
        client = ScriptedClient([FULL_CYCLE[0]])
        turn = asyncio.run(Pipeline(client, make_state()).run_turn("задача"))
        assert turn.marker is not None
        assert turn.reasoning_content == ""  # у обычного chat() нет рассуждений

    def test_brief_injected_into_prompt(self, make_state):
        client = ScriptedClient([FULL_CYCLE[0]])
        asyncio.run(
            Pipeline(
                client, make_state(), brief="Аудитория: беременные женщины"
            ).run_turn("задача")
        )
        user_message = client.calls[0]["messages"][1]["content"]
        assert "ПРОДУКТОВЫЙ БРИФ" in user_message
        assert "беременные женщины" in user_message
        assert user_message.index("ПРОДУКТОВЫЙ БРИФ") < user_message.index(
            "АКТУАЛЬНАЯ ЗАДАЧА"
        )

    def test_no_brief_keeps_prompt_clean(self, make_state):
        client = ScriptedClient([FULL_CYCLE[0]])
        asyncio.run(Pipeline(client, make_state()).run_turn("задача"))
        assert "ПРОДУКТОВЫЙ БРИФ" not in client.calls[0]["messages"][1]["content"]

    def test_reasoning_logged_collapsed_to_session(self, tmp_path, make_state):
        log = SessionLog(tmp_path / "logs", task="задача")
        client = ScriptedStreamClient([FULL_CYCLE[0]])
        asyncio.run(
            Pipeline(client, make_state(), session_log=log).step("задача")
        )
        text = log.path.read_text(encoding="utf-8")
        assert "### Рассуждения модели (свёрнуто)" in text
        assert "обдумываю задачу" in text

    def test_format_retry_numbered_in_turn_start(self, make_state):
        progress = ProgressCollector()
        client = ScriptedClient(
            ["без маркера", FULL_CYCLE[0]]
        )
        asyncio.run(
            Pipeline(client, make_state(), progress=progress).run_turn("задача")
        )
        assert progress.turns_started == [
            ("Agent_Facilitator", 1, 3),
            ("Agent_Facilitator", 2, 3),
        ]
