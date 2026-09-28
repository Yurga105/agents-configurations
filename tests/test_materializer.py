"""Тесты материализатора кода (завершение Этапа 5, предусловие Этапа 6).

Проверки DoD:
1) файлы из ответов Кодера/Тестера записываются в workspace;
2) недопустимые пути (.. , диски, абсолютные, ~) отклоняются;
3) flutter create (bootstrap) выполняется только для Кодера и только
   при отсутствии pubspec.yaml;
4) конвейер материализует код до механического гейта (analyze/test
   видят реальный код, «вакуумный» rc=0 закрыт).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from orchestrator.materializer import (
    Materializer,
    extract_files,
    safe_relative_path,
    sanitize_project_name,
)
from orchestrator.models import AgentName, AgentStatus
from orchestrator.pipeline import Pipeline
from orchestrator.state_manager import StateManager
from orchestrator.workspace import MechanicalGates, Workspace

CODER_REPLY = (
    "[TRANSFER_TO: Agent_Facilitator][STATUS: IN_PROGRESS]\n"
    "## ФАЙЛЫ\n- lib/main.dart - точка входа\n\n"
    "## КОД\n"
    "### lib/main.dart\n"
    "```dart\nvoid main() {}\n```\n"
)

TESTER_REPLY = (
    "[TRANSFER_TO: Agent_Facilitator][STATUS: VERIFIED]\n"
    "## ВЕРДИКТ\nошибок нет\n\n"
    "## ТЕСТЫ\n"
    "### test/smoke_test.dart\n"
    "```dart\nvoid main() {}\n```\n"
)

ESCAPE_REPLY = (
    "## КОД\n"
    "### ../evil.dart\n```dart\nx\n```\n"
    "### lib/ok.dart\n```dart\ny\n```\n"
)


def _no_run(args, timeout=300):
    raise AssertionError("workspace.run не должен вызываться")


def _make_state(tmp_path, active_agent="Agent_Facilitator"):
    path = tmp_path / "project_state.json"
    path.write_text(
        json.dumps(
            {
                "project_name": "Git Helper",
                "current_stage": "PLANNING",
                "active_agent": active_agent,
                "error_loop_count": 0,
                "required_resources": [],
                "history": [],
            }
        ),
        encoding="utf-8",
    )
    return StateManager(path)


class ScriptedClient:
    """Заглушка API Z.ai (как в test_pipeline.py)."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)

    async def chat(self, messages, **kwargs):
        return SimpleNamespace(content=self._replies.pop(0), total_tokens=42)


class TestExtractFiles:
    def test_single_file(self):
        files = extract_files(
            "## КОД\n### lib/main.dart\n```dart\nvoid main() {}\n```\n"
        )
        assert len(files) == 1
        assert files[0].path == "lib/main.dart"
        assert "void main()" in files[0].content

    def test_multiple_files_in_order(self):
        files = extract_files(
            "### pubspec.yaml\n```yaml\nname: demo\n```\n"
            "### lib/src/data.dart\n```dart\nclass Repo {}\n```\n"
        )
        assert [f.path for f in files] == ["pubspec.yaml", "lib/src/data.dart"]

    def test_block_without_path_heading_ignored(self):
        assert extract_files("текст\n```\nпроизвольный блок\n```\n") == []

    def test_non_path_heading_ignored(self):
        assert extract_files("### Пояснение\n```dart\nvoid x() {}\n```\n") == []

    def test_backslash_path_supported(self):
        files = extract_files("### lib\\main.dart\n```dart\nz\n```\n")
        assert files and files[0].path == "lib\\main.dart"


class TestSafeRelativePath:
    def test_valid_paths(self):
        assert safe_relative_path("lib/main.dart") is not None
        assert safe_relative_path("assets/data/commands.json").name == "commands.json"

    def test_rejects_escapes(self):
        assert safe_relative_path("../evil.dart") is None
        assert safe_relative_path("/abs/path.dart") is None
        assert safe_relative_path("C:\\evil.dart") is None
        assert safe_relative_path("~/home.dart") is None
        assert safe_relative_path("") is None


class TestSanitizeProjectName:
    def test_human_name_to_package(self):
        assert sanitize_project_name("Git Helper") == "git_helper"

    def test_empty_falls_back(self):
        assert sanitize_project_name("") == "aaat_app"

    def test_leading_digit_prefixed(self):
        assert sanitize_project_name("1notes") == "app_1notes"


class TestMaterializerApply:
    def test_coder_files_written_without_bootstrap(self, tmp_path, monkeypatch):
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        (ws.root / "pubspec.yaml").write_text("name: demo", encoding="utf-8")
        monkeypatch.setattr(ws, "run", _no_run)

        result = Materializer(ws, "Git Helper").apply(AgentName.CODER, CODER_REPLY)

        assert len(result.written) == 1
        assert not result.bootstrapped
        assert "void main()" in (ws.root / "lib" / "main.dart").read_text(
            encoding="utf-8"
        )

    def test_bootstrap_when_no_pubspec(self, tmp_path, monkeypatch):
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        captured: dict = {}

        def fake_run(args, timeout=300):
            captured["args"] = list(args)
            # Имитация результата flutter create.
            (ws.root / "pubspec.yaml").write_text("name: x", encoding="utf-8")
            return SimpleNamespace(command=" ".join(args), returncode=0, ok=True)

        monkeypatch.setattr(ws, "run", fake_run)
        result = Materializer(ws, "Git Helper").apply(AgentName.CODER, CODER_REPLY)

        assert result.bootstrapped
        assert captured["args"][:3] == ["flutter", "create", "."]
        assert "git_helper" in captured["args"]
        assert (ws.root / "lib" / "main.dart").exists()

    def test_tester_writes_files_without_bootstrap(self, tmp_path, monkeypatch):
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        monkeypatch.setattr(ws, "run", _no_run)

        result = Materializer(ws, "Git Helper").apply(AgentName.TESTER, TESTER_REPLY)

        assert (ws.root / "test" / "smoke_test.dart").exists()
        assert not result.bootstrapped

    def test_facilitator_response_ignored(self, tmp_path):
        ws = Workspace(tmp_path / "ws")
        result = Materializer(ws).apply(
            AgentName.FACILITATOR, "## КОД\n### x.dart\n```dart\nx\n```\n"
        )
        assert not result.written and not result.bootstrapped

    def test_escape_paths_rejected_others_written(self, tmp_path, monkeypatch):
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        (ws.root / "pubspec.yaml").write_text("name: demo", encoding="utf-8")
        monkeypatch.setattr(ws, "run", _no_run)

        result = Materializer(ws).apply(AgentName.CODER, ESCAPE_REPLY)

        assert len(result.written) == 1
        assert "evil.dart" in result.rejected[0]
        assert not (tmp_path / "evil.dart").exists()

    def test_response_without_files_is_noop(self, tmp_path):
        ws = Workspace(tmp_path / "ws")
        result = Materializer(ws).apply(AgentName.CODER, "## КОД\nтекст без блоков")
        assert not result.written and not result.rejected


class TestPipelineMaterializesBeforeGate:
    def test_coder_turn_materializes_then_analyze(self, tmp_path, monkeypatch):
        state = _make_state(tmp_path, active_agent="Agent_Coder")
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        (ws.root / "pubspec.yaml").write_text("name: demo", encoding="utf-8")
        gate: dict = {}

        def fake_run(args, timeout=300):
            gate["args"] = list(args)
            return SimpleNamespace(
                command=" ".join(args),
                returncode=0,
                stdout="No issues found!",
                stderr="",
                duration_sec=1.0,
                ok=True,
            )

        monkeypatch.setattr(ws, "run", fake_run)
        client = ScriptedClient([CODER_REPLY])
        pipeline = Pipeline(
            client,
            state,
            max_turns=1,
            workspace=ws,
            materializer=Materializer(ws, "Git Helper"),
        )
        report = asyncio.run(pipeline.run("задача"))

        # Код записан ДО гейта, гейт проверял реальный проект.
        assert (ws.root / "lib" / "main.dart").exists()
        assert gate["args"] == ["flutter", "analyze"]
        assert report.final_status is AgentStatus.IN_PROGRESS
        assert state.load().active_agent is AgentName.FACILITATOR


class TestGateWithoutFlutterProject:
    def test_check_fails_when_no_flutter_project(self, tmp_path):
        ws = Workspace(tmp_path)
        ws.ensure()
        result = MechanicalGates(ws).check(
            AgentName.CODER, AgentStatus.IN_PROGRESS
        )
        assert result is not None
        assert not result.ok
        assert result.returncode == 1
        assert "pubspec.yaml" in result.stderr


