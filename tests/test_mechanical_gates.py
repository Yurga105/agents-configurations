"""Интеграционные тесты механических гейтов в конвейере (Этап 5, DoD).

DoD этапа:
- ответ Кодера, не прошедший flutter analyze, автоматически
  возвращается на доработку с логом ошибок;
- Тестер обязан подтверждать вердикт VERIFIED результатом flutter test.

FakeWorkspace — двойник Workspace (duck typing) с программируемыми
результатами команд; ScriptedClient подменяет API Z.ai.
"""

from __future__ import annotations

import asyncio

from conftest import (
    C_SECTIONS,
    F_SECTIONS,
    P_SECTIONS,
    T_SECTIONS,
    ScriptedClient,
    reply,
)

from orchestrator.models import AgentName, AgentStatus
from orchestrator.pipeline import (
    KIND_HANDOFF,
    KIND_MECH_RETURNED,
    KIND_TERMINAL,
    Pipeline,
)
from orchestrator.session_log import SessionLog
from orchestrator.workspace import CommandResult


def analyze_ok() -> CommandResult:
    return CommandResult(
        "flutter analyze", 0, stdout="No issues found!", duration_sec=10.0
    )


def analyze_fail() -> CommandResult:
    return CommandResult(
        "flutter analyze",
        1,
        stdout="Analyzing...",
        stderr="error • lib/main.dart:3 • undefined name 'counter'",
        duration_sec=10.0,
    )


def flutter_test_ok() -> CommandResult:
    return CommandResult(
        "flutter test", 0, stdout="All tests passed!", duration_sec=25.0
    )


def flutter_test_fail() -> CommandResult:
    return CommandResult(
        "flutter test",
        1,
        stdout="00:01 +0 -1: counter increments [E]",
        stderr="Expected: 1\nActual: 0",
        duration_sec=25.0,
    )


class FakeWorkspace:
    """Двойник Workspace: выдаёт предзаданные результаты команд."""

    def __init__(self, results: list[CommandResult]) -> None:
        self._results = list(results)
        self.calls: list[list[str]] = []

    def ensure(self):
        return True

    def run(self, args, timeout=300):
        self.calls.append(list(args))
        return self._results.pop(0)


class TestCoderGate:
    def test_green_cycle_runs_both_gates_and_feeds_fact(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Coder", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Tester", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "VERIFIED", T_SECTIONS),
            ]
        )
        fake = FakeWorkspace([analyze_ok(), flutter_test_ok()])
        report = asyncio.run(
            Pipeline(client, make_state(), workspace=fake).run("задача")
        )

        assert report.final_status is AgentStatus.VERIFIED
        assert fake.calls == [["flutter", "analyze"], ["flutter", "test"]]
        # Факт analyze подложен в следующий промпт (ход Фасилитатора).
        follow_up = client.calls[2]["messages"][1]["content"]
        assert "ФАКТ (механический гейт пройден)" in follow_up
        assert "flutter analyze" in follow_up

    def test_analyze_failure_returns_to_coder_with_log(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Coder", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        fake = FakeWorkspace([analyze_fail(), analyze_ok()])
        sm = make_state()
        pipeline = Pipeline(client, sm, workspace=fake)

        assert asyncio.run(pipeline.step("задача")).kind == KIND_HANDOFF
        returned = asyncio.run(pipeline.step("задача"))

        # DoD: провал analyze возвращает задачу Кодеру, а не пропускает.
        assert returned.kind == KIND_MECH_RETURNED
        assert sm.load().active_agent == "Agent_Coder"
        assert sm.load().error_loop_count == 1
        events = [event.event for event in sm.load().history]
        assert "mechanical_gate_failed" in events

        # Повторный ход Кодера: лог гейта подложен в промпт, analyze зелёный.
        assert asyncio.run(pipeline.step("задача")).kind == KIND_HANDOFF
        retry_prompt = client.calls[2]["messages"][1]["content"]
        assert "МЕХАНИЧЕСКИЙ ГЕЙТ ПРОВАЛЕН" in retry_prompt
        assert "lib/main.dart:3" in retry_prompt
        assert sm.load().error_loop_count == 0
        assert sm.load().active_agent == "Agent_Facilitator"
        final = asyncio.run(pipeline.step("задача"))
        assert final.kind == KIND_TERMINAL

    def test_three_red_analyzes_block_pipeline(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Coder", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
            ]
        )
        fake = FakeWorkspace([analyze_fail(), analyze_fail(), analyze_fail()])
        report = asyncio.run(
            Pipeline(client, make_state(), workspace=fake).run("задача")
        )

        assert report.blocked
        assert report.final_status is AgentStatus.BLOCKED
        assert "механический гейт" in report.stopped_reason


class TestTesterGate:
    def test_red_test_rejects_verified_verdict(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Tester", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "VERIFIED", T_SECTIONS),
                reply("Agent_Facilitator", "VERIFIED", T_SECTIONS),
            ]
        )
        fake = FakeWorkspace([flutter_test_fail(), flutter_test_ok()])
        sm = make_state()
        pipeline = Pipeline(client, sm, workspace=fake)

        assert asyncio.run(pipeline.step("задача")).kind == KIND_HANDOFF
        returned = asyncio.run(pipeline.step("задача"))

        # DoD: VERIFIED без зелёного flutter test не проходит гейт.
        assert returned.kind == KIND_MECH_RETURNED
        assert sm.load().active_agent == "Agent_Tester"

        # Повторный вердикт: лог красного теста подложен, зелёный — терминал.
        final = asyncio.run(pipeline.step("задача"))
        retry_prompt = client.calls[2]["messages"][1]["content"]
        assert "МЕХАНИЧЕСКИЙ ГЕЙТ ПРОВАЛЕН" in retry_prompt
        assert "flutter test" in retry_prompt
        assert "Expected: 1" in retry_prompt
        assert final.kind == KIND_TERMINAL
        assert final.final_status is AgentStatus.VERIFIED
        assert fake.calls == [["flutter", "test"], ["flutter", "test"]]

    def test_non_verified_status_skips_flutter_test(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Tester", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", T_SECTIONS),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        fake = FakeWorkspace([])
        report = asyncio.run(
            Pipeline(client, make_state(), workspace=fake).run("задача")
        )
        assert fake.calls == []
        assert report.final_status is AgentStatus.DONE


class TestIntegrationDetails:
    def test_gate_events_written_to_session_log(self, tmp_path, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Coder", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        fake = FakeWorkspace([analyze_ok()])
        log = SessionLog(tmp_path / "logs", task="задача")
        asyncio.run(
            Pipeline(
                client, make_state(), session_log=log, workspace=fake
            ).run("задача")
        )
        content = log.path.read_text(encoding="utf-8")
        assert "mechanical_gate" in content
        assert "flutter analyze" in content

    def test_without_workspace_behaviour_unchanged(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Planner", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", P_SECTIONS),
                reply("Agent_Coder", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", C_SECTIONS),
                reply("Agent_Tester", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "VERIFIED", T_SECTIONS),
            ]
        )
        report = asyncio.run(Pipeline(client, make_state()).run("задача"))
        assert report.final_status is AgentStatus.VERIFIED
        assert report.turns_count == 6

