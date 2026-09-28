"""Unit-тесты моделей состояния (Этап 2, DoD ROADMAP.md)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from orchestrator.models import (
    AgentName,
    AgentStatus,
    HistoryEvent,
    ProjectState,
    Stage,
)


def make_state(**overrides) -> ProjectState:
    """Валидное состояние, идентичное реальному project_state.json."""
    base = dict(
        project_name="clear_template",
        current_stage="INITIALIZATION",
        active_agent="Agent_Facilitator",
        error_loop_count=0,
        required_resources=[],
        history=[
            HistoryEvent(
                timestamp="2026-09-28T11:45:00",
                event="roadmap_stage_1_complete",
                details="Смоук-тест VERIFIED: API Z.ai отвечает.",
            )
        ],
    )
    base.update(overrides)
    return ProjectState.model_validate(base)


class TestEnums:
    def test_all_deployment_stages_present(self):
        expected = {
            "INITIALIZATION", "PIPELINE_READY", "USER_LOOP_READY",
            "WORKSPACE_LINKED", "PILOT", "STABLE_FACTORY",
        }
        assert expected <= {stage.value for stage in Stage}

    def test_all_pipeline_stages_present(self):
        expected = {"PLANNING", "CODING", "TESTING", "DELIVERY"}
        assert expected <= {stage.value for stage in Stage}

    def test_all_agents_present(self):
        expected = {
            "Agent_Facilitator", "Agent_Planner", "Agent_Coder", "Agent_Tester",
        }
        assert expected == {agent.value for agent in AgentName}

    def test_all_statuses_match_facilitator_manifest(self):
        """Реестр STATUS строго по facilitator.md, п. 2.5."""
        expected = {
            "STARTED", "IN_PROGRESS", "WAITING_USER", "RETURNED",
            "DONE", "BLOCKED", "VERIFIED",
        }
        assert expected == {status.value for status in AgentStatus}


class TestProjectState:
    def test_valid_state_parses(self):
        state = make_state()
        assert state.current_stage is Stage.INITIALIZATION
        assert state.active_agent is AgentName.FACILITATOR
        assert len(state.history) == 1
        assert state.history[0].event == "roadmap_stage_1_complete"

    def test_defaults_for_optional_fields(self):
        state = ProjectState(
            project_name="p",
            current_stage="INITIALIZATION",
            active_agent="Agent_Facilitator",
        )
        assert state.error_loop_count == 0
        assert state.required_resources == []
        assert state.history == []

    def test_unknown_stage_rejected(self):
        with pytest.raises(ValidationError):
            make_state(current_stage="PRODUCTION")

    def test_unknown_agent_rejected(self):
        with pytest.raises(ValidationError):
            make_state(active_agent="Agent_Reviewer")

    def test_negative_error_loop_rejected(self):
        with pytest.raises(ValidationError):
            make_state(error_loop_count=-1)

    def test_empty_project_name_rejected(self):
        with pytest.raises(ValidationError):
            make_state(project_name="")

    def test_history_event_requires_timestamp_and_event(self):
        with pytest.raises(ValidationError):
            HistoryEvent(details="без ключевых полей")

    def test_json_roundtrip(self):
        state = make_state()
        restored = ProjectState.model_validate_json(state.model_dump_json())
        assert restored == state
