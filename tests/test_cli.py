"""Тесты канала связи Фасилитатор <-> Product Owner (Этап 4, ROADMAP.md).

DoD этапа: режимы переключаются; каждое WAITING_USER останавливает
конвейер и показывает вопрос с вариантами; лог сессии воспроизводим.
"""

from __future__ import annotations

import asyncio

import pytest

from conftest import (
    F_SECTIONS,
    P_SECTIONS,
    T_SECTIONS,
    ScriptedClient,
    reply,
)

from orchestrator.cli import (
    ProjectError,
    extract_question,
    resolve_project,
    run_session,
)
from orchestrator.pipeline import Pipeline
from orchestrator.session_log import SessionLog


class FakeUI:
    """Программируемый двойник ConsoleUI для dry-run тестов."""

    def __init__(self, answers=None, decisions=None):
        self.answers = list(answers or [])
        self.decisions = list(decisions or [])
        self.questions: list[tuple[str, list[str]]] = []
        self.confirmations = 0
        self.finals: list[tuple[str, str]] = []
        self.turns_shown = 0

    def show_turn(self, from_agent, transfer, gate_reason):
        self.turns_shown += 1

    def ask(self, question, options):
        self.questions.append((question, options))
        return self.answers.pop(0) if self.answers else ""

    def confirm_transfer(self):
        self.confirmations += 1
        return self.decisions.pop(0) if self.decisions else "continue"

    def show_final(self, status, reason):
        self.finals.append((status, reason))


class TestExtractQuestion:
    def test_question_section_with_options(self):
        response = (
            "[TRANSFER_TO: Agent_Facilitator][STATUS: WAITING_USER]\n"
            "## РЕЗЮМЕ\nжду решения\n"
            "## ВОПРОС\nКакой стек выбрать?\n- Python\n- Go\n"
        )
        question, options = extract_question(response)
        assert question == "Какой стек выбрать?"
        assert options == ["Python", "Go"]

    def test_no_question_section_whole_response(self):
        response = (
            "[TRANSFER_TO: Agent_Facilitator][STATUS: WAITING_USER]\n"
            "## РЕЗЮМЕ\nПросто вопрос без секции?"
        )
        question, options = extract_question(response)
        assert options == []
        assert "РЕЗЮМЕ" in question

    def test_star_bullets_also_options(self):
        response = "## ВОПРОС\nЧто делаем?\n* Вариант А\n* Вариант Б"
        _, options = extract_question(response)
        assert options == ["Вариант А", "Вариант Б"]

# === PART 2 ===


class TestAutoMode:
    def test_auto_runs_to_done_without_confirmations(self, make_state):
        # DONE — терминал Фасилитатора: субагенты завершают этап IN_PROGRESS
        # (гейт отклоняет DONE от субагентов, О-4 пилота).
        client = ScriptedClient(
            [
                reply("Agent_Planner", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", P_SECTIONS),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        ui = FakeUI()
        result = asyncio.run(
            run_session(
                Pipeline(client, make_state()), ui, "задача", mode="AUTO"
            )
        )
        assert result.final_status == "DONE"
        assert ui.confirmations == 0
        assert ui.finals[-1][0] == "DONE"

    def test_waiting_user_stops_asks_then_continues(self, make_state):
        client = ScriptedClient(
            [
                reply(
                    "Agent_Facilitator",
                    "WAITING_USER",
                    F_SECTIONS + "\n## ВОПРОС\nКакой стек?\n- Python\n- Go",
                ),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        ui = FakeUI(answers=["Python"])
        state_manager = make_state()
        result = asyncio.run(
            run_session(
                Pipeline(client, state_manager), ui, "задача", mode="AUTO"
            )
        )
        assert ui.questions == [("Какой стек?", ["Python", "Go"])]
        assert result.user_answers == ["Python"]
        assert result.final_status == "DONE"
        # Ответ Product Owner попал в задачу следующего хода
        second_user = client.calls[1]["messages"][1]["content"]
        assert "ОТВЕТ PRODUCT OWNER" in second_user
        assert "Python" in second_user
        # И зафиксирован в history состояния
        user_events = [
            event
            for event in state_manager.load().history
            if event.event == "user_input"
        ]
        assert len(user_events) == 1
        assert "Python" in user_events[0].details

    def test_blocked_stops_session_with_reason(self, make_state):
        client = ScriptedClient(["мусор без маркера"])
        ui = FakeUI()
        result = asyncio.run(
            run_session(
                Pipeline(client, make_state(), format_retries=0),
                ui,
                "задача",
                mode="AUTO",
            )
        )
        assert result.final_status == "BLOCKED"
        assert "маркер" in ui.finals[-1][1]


class TestStepMode:
    def test_step_mode_confirms_each_handoff(self, make_state):
        # Две нетерминальные передачи — два подтверждения; терминал DONE
        # от Фасилитатора завершает сессию без подтверждения.
        client = ScriptedClient(
            [
                reply("Agent_Planner", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", P_SECTIONS),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        ui = FakeUI(decisions=["continue", "continue"])
        result = asyncio.run(
            run_session(
                Pipeline(client, make_state()), ui, "задача", mode="STEP"
            )
        )
        assert ui.confirmations == 2
        assert result.final_status == "DONE"

    def test_step_switches_to_auto_on_request(self, make_state):
        # Звёздная топология: субагенты передают только Фасилитатору.
        client = ScriptedClient(
            [
                reply("Agent_Planner", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "IN_PROGRESS", P_SECTIONS),
                reply("Agent_Tester", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "VERIFIED", T_SECTIONS),
            ]
        )
        ui = FakeUI(decisions=["auto"])
        result = asyncio.run(
            run_session(
                Pipeline(client, make_state()), ui, "задача", mode="STEP"
            )
        )
        assert ui.confirmations == 1
        assert result.final_status == "VERIFIED"

    def test_step_stop_by_user(self, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Planner", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "DONE", P_SECTIONS),
            ]
        )
        ui = FakeUI(decisions=["stop"])
        result = asyncio.run(
            run_session(
                Pipeline(client, make_state()), ui, "задача", mode="STEP"
            )
        )
        assert result.final_status == "STOPPED"
        assert len(client.calls) == 1

    def test_unknown_mode_rejected(self, make_state):
        ui = FakeUI()
        raised = False
        try:
            asyncio.run(
                run_session(
                    Pipeline(ScriptedClient([]), make_state()),
                    ui,
                    "задача",
                    mode="MANUAL",
                )
            )
        except ValueError:
            raised = True
        assert raised, "ожидалось исключение ValueError"


class TestSessionLogIntegration:
    def test_session_log_records_user_answer(self, tmp_path, make_state):
        client = ScriptedClient(
            [
                reply(
                    "Agent_Facilitator",
                    "WAITING_USER",
                    F_SECTIONS + "\n## ВОПРОС\nКакой стек?\n- Python",
                ),
                reply("Agent_Facilitator", "DONE", F_SECTIONS),
            ]
        )
        ui = FakeUI(answers=["Python"])
        log = SessionLog(tmp_path, task="задача")
        result = asyncio.run(
            run_session(
                Pipeline(client, make_state(), session_log=log),
                ui,
                "задача",
                mode="AUTO",
                session_log=log,
            )
        )
        assert result.final_status == "DONE"
        text = log.path.read_text(encoding="utf-8")
        assert "## Вопрос Product Owner" in text
        assert "**Ответ:** Python" in text
        assert "## Итог сессии" in text
        assert "Ходов конвейера: 2" in text
        assert "Ответов Product Owner: 1" in text


class TestResolveProject:
    """Проектная схема запуска: одна папка = один продукт (fail fast)."""

    @staticmethod
    def _make_project(tmp_path, name="pregnancy-tracker"):
        root = tmp_path / name
        root.mkdir()
        (root / "product_brief.md").write_text(
            "# Бриф\nЦель: трекер беременности.", encoding="utf-8"
        )
        return root

    def test_layout_inside_project_folder(self, tmp_path):
        root = self._make_project(tmp_path)
        ctx = resolve_project(str(root))
        assert ctx.root == root.resolve()
        assert ctx.project_name == "pregnancy_tracker"
        assert (
            ctx.state_file == root.resolve() / ".ai_workforce" / "project_state.json"
        )
        assert ctx.workspace_path == root.resolve() / "workspace"
        assert ctx.log_dir == root.resolve() / "logs"
        assert "трекер беременности" in ctx.brief

    def test_missing_brief_fails_fast(self, tmp_path):
        root = tmp_path / "empty-project"
        root.mkdir()
        with pytest.raises(ProjectError, match="product_brief"):
            resolve_project(str(root))

    def test_empty_brief_rejected(self, tmp_path):
        root = tmp_path / "empty-brief"
        root.mkdir()
        (root / "product_brief.md").write_text("   \n", encoding="utf-8")
        with pytest.raises(ProjectError, match="пуст"):
            resolve_project(str(root))

    def test_missing_folder_rejected(self, tmp_path):
        with pytest.raises(ProjectError, match="Папка проекта не найдена"):
            resolve_project(str(tmp_path / "no-such-project"))

    def test_cyrillic_folder_falls_back_to_safe_name(self, tmp_path):
        root = self._make_project(tmp_path, name="Моё приложение")
        assert resolve_project(str(root)).project_name == "app"
