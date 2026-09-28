"""Unit-тесты загрузчика personas (Этап 3)."""

from __future__ import annotations

import pytest

from orchestrator.agent_registry import get_spec, all_specs
from orchestrator.models import AgentName
from orchestrator.persona_loader import PersonaLoaderError, load_persona


class TestRealPersonas:
    def test_all_registry_personas_load_with_matching_agent(self):
        """Каждый persona-файл реестра грузится и объявляет своего агента."""
        for spec in all_specs():
            persona = load_persona(spec.persona_path)
            assert persona.agent is spec.agent
            assert persona.display_name
            assert "Системное имя" in persona.system_prompt

    def test_facilitator_persona_content(self):
        persona = load_persona(get_spec(AgentName.FACILITATOR).persona_path)
        assert "ФАСИЛИТАТОР" in persona.display_name
        assert persona.short.startswith("ДОЛЖНОСТНАЯ ИНСТРУКЦИЯ")


class TestValidation:
    def test_missing_file(self, tmp_path):
        with pytest.raises(PersonaLoaderError, match="не найден"):
            load_persona(tmp_path / "ghost.md")

    def test_empty_file(self, tmp_path):
        path = tmp_path / "empty.md"
        path.write_text("   \n", encoding="utf-8")
        with pytest.raises(PersonaLoaderError, match="пуст"):
            load_persona(path)

    def test_no_system_name_line(self, tmp_path):
        path = tmp_path / "no_name.md"
        path.write_text("# Должностная инструкция без имени\nТекст.", encoding="utf-8")
        with pytest.raises(PersonaLoaderError, match="Системное имя"):
            load_persona(path)

    def test_unknown_declared_agent(self, tmp_path):
        path = tmp_path / "ghost_agent.md"
        path.write_text(
            "# Инструкция\nСистемное имя: Agent_Ghost\nРоль: призрак.\n",
            encoding="utf-8",
        )
        with pytest.raises(PersonaLoaderError, match="Agent_Ghost"):
            load_persona(path)

    def test_mismatched_file_rejected_even_if_valid_name(self, tmp_path):
        """Файл планировщика не выдаст себя за фасилитатора: имя сверяется
        с содержимым файла, а не с ожиданием вызывающего."""
        path = tmp_path / "planner_copy.md"
        path.write_text(
            "# Инструкция\nСистемное имя: Agent_Planner\nРоль: планировщик.\n",
            encoding="utf-8",
        )
        persona = load_persona(path)
        assert persona.agent is AgentName.PLANNER
