"""Unit-тесты менеджера состояния (Этап 2, DoD ROADMAP.md).

DoD: повреждённый project_state.json детектируется и не ломает процесс.
"""

from __future__ import annotations

import json

import pytest

from orchestrator.models import ProjectState
from orchestrator.state_manager import (
    StateManager,
    StateManagerError,
    default_state,
)

VALID_PAYLOAD = {
    "project_name": "clear_template",
    "current_stage": "INITIALIZATION",
    "active_agent": "Agent_Facilitator",
    "error_loop_count": 0,
    "required_resources": [],
    "history": [
        {
            "timestamp": "2026-09-28T11:45:00",
            "event": "roadmap_stage_1_complete",
            "details": "Смоук-тест VERIFIED: кириллица сохраняется.",
        }
    ],
}


@pytest.fixture()
def manager(tmp_path):
    state_path = tmp_path / "project_state.json"
    state_path.write_text(
        json.dumps(VALID_PAYLOAD, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return StateManager(state_path)


class TestLoadSave:
    def test_roundtrip(self, manager):
        state = manager.load()
        assert state.project_name == "clear_template"
        state.error_loop_count = 2
        manager.save(state)
        assert manager.load().error_loop_count == 2

    def test_cyrillic_survives_roundtrip(self, manager):
        manager.save(manager.load())
        raw = manager.path.read_text(encoding="utf-8")
        assert "кириллица сохраняется" in json.loads(raw)["history"][0]["details"]

    def test_no_tmp_files_left_behind(self, manager):
        manager.save(manager.load())
        leftovers = list(manager.path.parent.glob("*.tmp"))
        assert leftovers == []

    def test_missing_file_raises(self, tmp_path):
        empty = StateManager(tmp_path / "absent.json")
        with pytest.raises(StateManagerError, match="не найден"):
            empty.load()

    def test_corrupted_json_detected(self, tmp_path):
        path = tmp_path / "broken.json"
        path.write_text('{"project_name": "x", ', encoding="utf-8")
        with pytest.raises(StateManagerError, match="повреждён"):
            StateManager(path).load()

    def test_schema_violation_detected(self, tmp_path):
        path = tmp_path / "wrong_schema.json"
        payload = dict(VALID_PAYLOAD, current_stage="PRODUCTION")
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(StateManagerError, match="не соответствует схеме"):
            StateManager(path).load()

    def test_save_creates_parent_dirs(self, tmp_path):
        path = tmp_path / "nested" / "dir" / "state.json"
        StateManager(path).save(default_state("demo"))
        assert ProjectState.model_validate_json(
            path.read_text(encoding="utf-8")
        ).project_name == "demo"


class TestHistoryAndLoops:
    def test_record_event_appends_history(self, manager):
        state = manager.record_event(
            "unit_test", "проверка записи событий"
        )
        assert state.history[-1].event == "unit_test"
        assert len(manager.load().history) == 2

    def test_increment_error_loop(self, manager):
        assert manager.increment_error_loop() == 1
        assert manager.increment_error_loop() == 2
        assert manager.load().error_loop_count == 2

    def test_reset_error_loop(self, manager):
        manager.increment_error_loop()
        manager.reset_error_loop()
        assert manager.load().error_loop_count == 0


class TestRecovery:
    def test_load_or_recover_keeps_corrupted_backup(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text("{ это не JSON", encoding="utf-8")
        manager = StateManager(path)
        recovered = manager.load_or_recover()
        assert recovered.current_stage.value == "INITIALIZATION"
        backups = list(tmp_path.glob("state.corrupted-*.json"))
        assert len(backups) == 1
        assert manager.load().project_name == recovered.project_name

    def test_load_or_recover_uses_fallback(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text("not json at all", encoding="utf-8")
        fallback = default_state("my_project")
        recovered = StateManager(path).load_or_recover(fallback)
        assert recovered.project_name == "my_project"

    def test_load_or_recover_missing_file(self, tmp_path):
        manager = StateManager(tmp_path / "absent.json")
        assert manager.load_or_recover().project_name == "clear_template"

    def test_load_or_recover_healthy_file_passthrough(self, manager):
        assert manager.load_or_recover() == manager.load()
