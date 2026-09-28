"""Unit-тесты реестра агентов (Этап 3)."""

from __future__ import annotations

import pytest

from orchestrator.agent_registry import (
    AgentRegistryError,
    TERMINAL_STATUSES,
    all_specs,
    build_format_directive,
    get_spec,
    resolve_agent,
)
from orchestrator.models import AgentName, AgentStatus


class TestRegistryContent:
    def test_registry_covers_all_known_agents(self):
        assert {spec.agent for spec in all_specs()} == set(AgentName)

    def test_persona_files_exist_on_disk(self):
        for spec in all_specs():
            assert spec.persona_path.exists(), spec.persona_path

    def test_pipeline_stages_unique(self):
        stages = [spec.pipeline_stage for spec in all_specs()]
        assert len(stages) == len(set(stages))

    def test_facilitator_is_central_hub(self):
        """Субагенты передают только Фасилитатору; он — всем исполнителям."""
        for spec in all_specs():
            if spec.agent is AgentName.FACILITATOR:
                continue
            assert spec.handoff_targets == frozenset({AgentName.FACILITATOR})

    def test_get_spec_unknown_agent_raises(self):
        with pytest.raises(AgentRegistryError):
            get_spec("Agent_Reviewer")


class TestResolve:
    def test_resolve_valid_name(self):
        assert isinstance(get_spec(AgentName.CODER).pipeline_stage, str)

    def test_resolve_rejects_unknown_agent(self):
        with pytest.raises(AgentRegistryError, match="Agent_Reviewer"):
            resolve_agent("Agent_Reviewer")

    def test_terminal_statuses(self):
        assert TERMINAL_STATUSES == frozenset(
            {
                AgentStatus.DONE,
                AgentStatus.VERIFIED,
                AgentStatus.WAITING_USER,
                AgentStatus.BLOCKED,
            }
        )


class TestFormatDirective:
    def test_directive_lists_marker_and_sections(self):
        spec = get_spec(AgentName.PLANNER)
        directive = build_format_directive(spec)
        assert "[TRANSFER_TO:" in directive
        for section in spec.required_sections:
            assert section in directive
        assert "Agent_Facilitator" in directive

    def test_directive_includes_statuses(self):
        directive = build_format_directive(get_spec(AgentName.TESTER))
        for status in AgentStatus:
            assert status.value in directive


class TestTokenBudgets:
    """И-2 пилота: бюджета max_tokens должно хватать на reasoning + ответ,
    а reasoning_effort="max" выжигает лимит дотла (glm-5.3 always-thinking).
    """

    @pytest.mark.parametrize(
        "agent, floor",
        [
            (AgentName.FACILITATOR, 2048),
            (AgentName.PLANNER, 16384),
            (AgentName.CODER, 16384),
            (AgentName.TESTER, 8192),
        ],
    )
    def test_token_budget_floors(self, agent, floor):
        assert get_spec(agent).max_tokens >= floor, agent

    def test_no_agent_uses_max_reasoning_effort(self):
        for spec in all_specs():
            assert spec.reasoning_effort != "max", spec.agent
