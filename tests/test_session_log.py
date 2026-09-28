"""Тесты markdown-протоколов сессий (Этап 4, ROADMAP.md)."""

from __future__ import annotations

import asyncio

from conftest import F_SECTIONS, P_SECTIONS, ScriptedClient, reply

from orchestrator.pipeline import Pipeline
from orchestrator.session_log import SessionLog


class TestSessionLogBasics:
    def test_creates_markdown_file_with_header(self, tmp_path):
        log = SessionLog(tmp_path, task="сделать X", model="glm-5.3", mode="STEP")
        assert log.path.exists()
        assert log.path.name.startswith("session_")
        assert log.path.suffix == ".md"
        header = log.path.read_text(encoding="utf-8")
        assert "# Протокол сессии AaaT" in header
        assert "glm-5.3" in header
        assert "STEP" in header
        assert "сделать X" in header

    def test_name_collision_appends_suffix(self, tmp_path):
        first = SessionLog(tmp_path, task="t")
        second = SessionLog(tmp_path, task="t")
        assert first.path != second.path
        assert second.path.exists()

    def test_creates_missing_log_dir(self, tmp_path):
        log = SessionLog(tmp_path / "nested" / "logs", task="t")
        assert log.path.parent.is_dir()


class TestSessionLogTurns:
    def test_log_turn_writes_full_trace(self, tmp_path):
        log = SessionLog(tmp_path, task="t")
        log.log_turn(
            from_agent="Agent_Facilitator",
            messages=[
                {"role": "system", "content": "SYSTEM_PROMPT"},
                {"role": "user", "content": "USER_MESSAGE"},
            ],
            response="ОТВЕТ",
            marker="[TRANSFER_TO: Agent_Planner][STATUS: STARTED]",
            gate_reason="пройден",
            attempts=2,
        )
        text = log.path.read_text(encoding="utf-8")
        assert "## Ход 1 — Agent_Facilitator" in text
        assert "### Промпт [system]" in text
        assert "SYSTEM_PROMPT" in text
        assert "### Промпт [user]" in text
        assert "USER_MESSAGE" in text
        assert "### Ответ модели" in text
        assert "ОТВЕТ" in text
        assert "[TRANSFER_TO: Agent_Planner][STATUS: STARTED]" in text
        assert "Попыток запроса: 2" in text
        assert log.turns_logged == 1

    def test_triple_backticks_in_content_survive(self, tmp_path):
        log = SessionLog(tmp_path, task="t")
        code = "```python\nprint('x')\n```"
        log.log_turn("Agent_Coder", [{"role": "user", "content": code}], code)
        text = log.path.read_text(encoding="utf-8")
        assert "```python" in text
        assert "print('x')" in text

    def test_user_input_and_finalize(self, tmp_path):
        log = SessionLog(tmp_path, task="t")
        log.log_user_input("Какой стек?", ["Python", "Go"], "Python")
        log.finalize("VERIFIED", "готово", turns=4, user_answers=1)
        text = log.path.read_text(encoding="utf-8")
        assert "## Вопрос Product Owner" in text
        assert "Какой стек?" in text
        assert "- Python" in text
        assert "**Ответ:** Python" in text
        assert "## Итог сессии" in text
        assert "VERIFIED" in text


class TestPipelineSessionLogIntegration:
    def test_pipeline_logs_every_turn(self, tmp_path, make_state):
        client = ScriptedClient(
            [
                reply("Agent_Planner", "STARTED", F_SECTIONS),
                reply("Agent_Facilitator", "DONE", P_SECTIONS),
            ]
        )
        log = SessionLog(tmp_path / "logs", task="задача")
        report = asyncio.run(
            Pipeline(client, make_state(), session_log=log, max_turns=2).run(
                "задача"
            )
        )
        assert report.final_status.value == "DONE"
        text = log.path.read_text(encoding="utf-8")
        assert text.count("## Ход") == 2
        assert text.count("### Промпт [system]") == 2
        assert text.count("### Промпт [user]") == 2
        assert text.count("### Ответ модели") == 2
        # Воспроизводимость: промпты содержат персону и задачу
        assert "ФАСИЛИТАТОР" in text
        assert "задача" in text

    def test_invalid_marker_still_traced(self, tmp_path, make_state):
        client = ScriptedClient(["мусор без маркера"])
        log = SessionLog(tmp_path / "logs", task="задача")
        asyncio.run(
            Pipeline(client, make_state(), format_retries=0, session_log=log).run(
                "задача"
            )
        )
        text = log.path.read_text(encoding="utf-8")
        assert "## Ход 1" in text
        assert "маркер не распознан" in text
