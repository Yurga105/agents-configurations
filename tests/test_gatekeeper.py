"""Unit-тесты Гейткипера (Этап 3)."""

from __future__ import annotations

from orchestrator.gatekeeper import Gatekeeper
from orchestrator.markers import parse_marker
from orchestrator.models import AgentName

gk = Gatekeeper()

PLANNER_SECTIONS = "## ФИЧИ\n…\n## СХЕМА_ДАННЫХ\n…\n## АРХИТЕКТУРА\n…\n## ШАГИ\n…"
CODER_SECTIONS = "## ФАЙЛЫ\n…\n## КОД\n…"


class TestHandoffGate:
    def test_facilitator_to_planner_allowed(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Planner][STATUS: STARTED]")
        assert gk.check_handoff(AgentName.FACILITATOR, marker).passed

    def test_planner_directly_to_coder_forbidden(self):
        """Субагенты работают только через Фасилитатора."""
        marker = parse_marker("[TRANSFER_TO: Agent_Coder][STATUS: STARTED]")
        result = gk.check_handoff(AgentName.PLANNER, marker)
        assert not result.passed
        assert "не может передавать" in result.reason

    def test_coder_directly_to_tester_forbidden(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Tester][STATUS: STARTED]")
        assert not gk.check_handoff(AgentName.CODER, marker).passed

    def test_terminal_status_must_return_to_facilitator(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Facilitator][STATUS: VERIFIED]")
        assert gk.check_handoff(AgentName.TESTER, marker).passed

    def test_terminal_status_to_other_agent_forbidden(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Planner][STATUS: DONE]")
        result = gk.check_handoff(AgentName.TESTER, marker)
        assert not result.passed
        assert "Agent_Facilitator" in result.reason


class TestSectionGate:
    def test_full_planner_answer_passes(self):
        response = f"[TRANSFER_TO: Agent_Facilitator][STATUS: IN_PROGRESS]\n{PLANNER_SECTIONS}"
        assert gk.check_sections(AgentName.PLANNER, response).passed

    def test_missing_section_reported(self):
        response = "## ФИЧИ\n…\n## СХЕМА_ДАННЫХ\n…\n## АРХИТЕКТУРА\n…"
        result = gk.check_sections(AgentName.PLANNER, response)
        assert not result.passed
        assert result.missing_sections == ("## ШАГИ",)

    def test_coder_sections(self):
        assert gk.check_sections(AgentName.CODER, CODER_SECTIONS).passed


class TestTurnGate:
    def test_turn_combines_handoff_and_sections(self):
        marker = parse_marker(
            f"[TRANSFER_TO: Agent_Facilitator][STATUS: IN_PROGRESS]\n{PLANNER_SECTIONS}"
        )
        assert gk.check_turn(AgentName.PLANNER, marker, PLANNER_SECTIONS).passed

    def test_turn_fails_on_handoff_even_with_sections(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Tester][STATUS: IN_PROGRESS]")
        assert not gk.check_turn(AgentName.PLANNER, marker, PLANNER_SECTIONS).passed


class TestDoneReservedForFacilitator:
    """О-4 пилота (сессия 4): DONE субагента закрывал весь конвейер.
    Теперь DONE зарезервирован за Фасилитатором; субагенту гейт
    возвращает задачу с требованием [STATUS: IN_PROGRESS]."""

    def test_planner_done_rejected(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Facilitator][STATUS: DONE]")
        result = gk.check_handoff(AgentName.PLANNER, marker)
        assert not result.passed
        assert "DONE зарезервирован" in result.reason
        assert "IN_PROGRESS" in result.reason

    def test_coder_done_rejected(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Facilitator][STATUS: DONE]")
        assert not gk.check_handoff(AgentName.CODER, marker).passed

    def test_facilitator_done_allowed(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Facilitator][STATUS: DONE]")
        assert gk.check_handoff(AgentName.FACILITATOR, marker).passed

    def test_tester_verified_still_allowed(self):
        marker = parse_marker("[TRANSFER_TO: Agent_Facilitator][STATUS: VERIFIED]")
        assert gk.check_handoff(AgentName.TESTER, marker).passed

    def test_planner_waiting_user_still_allowed(self):
        marker = parse_marker(
            "[TRANSFER_TO: Agent_Facilitator][STATUS: WAITING_USER]"
        )
        assert gk.check_handoff(AgentName.PLANNER, marker).passed


class TestLoopGate:
    def test_should_block_at_three(self):
        assert not gk.should_block(2)
        assert gk.should_block(3)

    def test_custom_limit(self):
        strict = Gatekeeper(max_error_loops=1)
        assert strict.should_block(1)
