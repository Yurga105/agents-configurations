"""Тесты рабочего окружения Flutter (Этап 5, ROADMAP.md).

subprocess и shutil.which подменяются: реальные вызовы flutter
в unit-тестах недопустимы (медленно и зависит от машины).
"""

from __future__ import annotations

import subprocess as real_subprocess
from types import SimpleNamespace

from orchestrator.models import AgentName, AgentStatus
from orchestrator.workspace import (
    CommandResult,
    MechanicalGates,
    Workspace,
    build_gate_feedback,
    tail,
)


def make_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    """Двойник CompletedProcess для подмены subprocess.run."""
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class TestCommandResult:
    def test_ok_and_output(self):
        result = CommandResult("flutter analyze", 0, stdout="No issues found!\n")
        assert result.ok
        assert result.output == "No issues found!"

    def test_failed_combines_stdout_and_stderr(self):
        result = CommandResult(
            "flutter analyze", 1, stdout="Analyzing...", stderr="error: x"
        )
        assert not result.ok
        assert "Analyzing" in result.output
        assert "error: x" in result.output


class TestWorkspaceDir:
    def test_ensure_creates_dir(self, tmp_path):
        ws = Workspace(tmp_path / "ws")
        assert not ws.root.exists()
        created = ws.ensure()
        assert created == ws.root
        assert ws.root.is_dir()

    def test_describe_reports_missing_project(self, tmp_path):
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        assert str(ws.root) in ws.describe()
        assert "pubspec.yaml не найден" in ws.describe()

    def test_describe_detects_flutter_project(self, tmp_path):
        ws = Workspace(tmp_path / "ws")
        ws.ensure()
        (ws.root / "pubspec.yaml").write_text("name: demo", encoding="utf-8")
        assert "Flutter-проект: да" in ws.describe()

    def test_describe_when_not_created(self, tmp_path):
        assert "ещё не создан" in Workspace(tmp_path / "ghost").describe()


class TestWorkspaceRun:
    def test_run_missing_executable_returns_127(self, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.workspace.shutil.which", lambda name: None)
        result = Workspace(tmp_path / "ws").run(["flutter", "analyze"])
        assert result.returncode == 127
        assert not result.ok
        assert "не найден" in result.stderr

    def test_run_success_in_workspace_root(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: f"C:/bin/{name}.bat"
        )
        captured = {}

        def fake_run(cmd, **kwargs):
            captured.update(cmd=cmd, cwd=kwargs.get("cwd"))
            return make_proc(0, stdout="No issues found!")

        monkeypatch.setattr("orchestrator.workspace.subprocess.run", fake_run)
        ws = Workspace(tmp_path / "ws")
        result = ws.run(["flutter", "analyze"], timeout=5)
        assert result.ok
        assert result.command == "C:/bin/flutter.bat analyze"
        assert captured["cmd"] == ["C:/bin/flutter.bat", "analyze"]
        assert captured["cwd"] == str(ws.root)

    def test_run_failure_captures_output(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: "C:/bin/flutter.bat"
        )
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: make_proc(
                1, stdout="Analyzing...", stderr="error • lib/main.dart:3: x"
            ),
        )
        result = Workspace(tmp_path / "ws").run(["flutter", "analyze"])
        assert not result.ok
        assert "lib/main.dart" in result.output

    def test_run_empty_args(self, tmp_path):
        result = Workspace(tmp_path / "ws").run([])
        assert result.returncode == 2

    def test_run_timeout_returns_124(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: "C:/bin/flutter.bat"
        )

        def fake_run(cmd, **kw):
            raise real_subprocess.TimeoutExpired(cmd, kw.get("timeout", 1))

        monkeypatch.setattr("orchestrator.workspace.subprocess.run", fake_run)
        result = Workspace(tmp_path / "ws").run(["flutter", "test"], timeout=1)
        assert result.returncode == 124
        assert "таймаут" in result.stderr


class TestFlutterPathOverride:
    """FLUTTER_PATH из конфига приоритетнее поиска в PATH (Этап 5)."""

    @staticmethod
    def _make_bin(tmp_path):
        bin_dir = tmp_path / "sdk" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "flutter.bat").write_text("@echo off", encoding="ascii")
        return bin_dir

    def test_bin_dir_resolves_to_flutter_bat(self, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.workspace.shutil.which", lambda name: None)
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return make_proc(0, stdout="Flutter 3.47.5")

        monkeypatch.setattr("orchestrator.workspace.subprocess.run", fake_run)
        bin_dir = self._make_bin(tmp_path)
        ws = Workspace(tmp_path / "ws", flutter_executable=bin_dir)
        result = ws.run(["flutter", "--version"])
        assert result.ok
        assert captured["cmd"][0] == str(bin_dir / "flutter.bat")

    def test_direct_file_path(self, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.workspace.shutil.which", lambda name: None)
        captured = {}
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: (captured.__setitem__("cmd", cmd), make_proc(0))[1],
        )
        flutter_bat = self._make_bin(tmp_path) / "flutter.bat"
        ws = Workspace(tmp_path / "ws", flutter_executable=flutter_bat)
        assert ws.run(["flutter", "analyze"]).ok
        assert captured["cmd"][0] == str(flutter_bat)

    def test_broken_path_falls_back_to_which(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: "C:/PATH/flutter.bat"
        )
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: make_proc(0, stdout="No issues found!"),
        )
        ws = Workspace(tmp_path / "ws", flutter_executable=tmp_path / "ghost" / "bin")
        result = ws.run(["flutter", "analyze"])
        assert result.ok
        assert "C:/PATH/flutter.bat" in result.command

    def test_env_check_uses_override(self, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.workspace.shutil.which", lambda name: None)
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: make_proc(
                0,
                stdout=(
                    "Flutter 3.47.5 • channel stable • "
                    "https://github.com/flutter/flutter.git\n"
                    "Tools • Dart 3.13.4 • DevTools 2.60.0"
                ),
            ),
        )
        bin_dir = self._make_bin(tmp_path)
        env = Workspace(tmp_path, flutter_executable=bin_dir).check_flutter_env()
        assert env.available
        assert env.flutter_version == "3.47.5"
        assert env.dart_version == "3.13.4"
        assert env.channel == "stable"


class TestFlutterEnv:
    def test_unavailable_without_flutter(self, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.workspace.shutil.which", lambda name: None)
        env = Workspace(tmp_path).check_flutter_env()
        assert not env.available
        assert "не найден" in env.describe()

    def test_parses_versions(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: "C:/sdk/flutter.bat"
        )
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: make_proc(
                0,
                stdout=(
                    "Flutter 3.24.3 • channel stable • Windows\n"
                    "Tools • Dart 3.5.3\n"
                ),
            ),
        )
        env = Workspace(tmp_path).check_flutter_env()
        assert env.available
        assert env.flutter_version == "3.24.3"
        assert env.dart_version == "3.5.3"
        assert env.channel == "stable"
        described = env.describe()
        assert "Flutter 3.24.3" in described
        assert "Dart 3.5.3" in described

    def test_version_command_failure_means_unavailable(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: "C:/sdk/flutter.bat"
        )
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: make_proc(1, stderr="boom"),
        )
        assert not Workspace(tmp_path).check_flutter_env().available


class TestTail:
    def test_short_text_intact(self):
        assert tail("короткий лог") == "короткий лог"

    def test_long_text_keeps_ending_and_marker(self):
        text = "\n".join(f"line {i}" for i in range(200))
        cut = tail(text, limit=100)
        assert cut.startswith("[…начало усечено…]")
        assert cut.endswith("line 199")


class TestMechanicalGates:
    def test_commands_by_agent_and_status(self, tmp_path):
        gates = MechanicalGates(Workspace(tmp_path))
        assert gates.command_for(
            AgentName.CODER, AgentStatus.IN_PROGRESS
        ) == ["flutter", "analyze"]
        assert gates.command_for(
            AgentName.CODER, AgentStatus.STARTED
        ) == ["flutter", "analyze"]
        assert gates.command_for(
            AgentName.TESTER, AgentStatus.VERIFIED
        ) == ["flutter", "test"]
        assert (
            gates.command_for(AgentName.TESTER, AgentStatus.IN_PROGRESS) is None
        )
        assert gates.command_for(AgentName.FACILITATOR, AgentStatus.DONE) is None
        assert gates.command_for(AgentName.PLANNER, AgentStatus.STARTED) is None

    def test_check_runs_command_and_returns_result(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "orchestrator.workspace.shutil.which", lambda name: "C:/bin/flutter.bat"
        )
        monkeypatch.setattr(
            "orchestrator.workspace.subprocess.run",
            lambda cmd, **kw: make_proc(0, stdout="No issues found!"),
        )
        ws = Workspace(tmp_path)
        ws.ensure()
        (ws.root / "pubspec.yaml").write_text("name: demo", encoding="utf-8")
        result = MechanicalGates(ws).check(AgentName.CODER, AgentStatus.IN_PROGRESS)
        assert result is not None
        assert result.ok

    def test_check_skips_agents_without_gate(self):
        class NoRunWorkspace:
            def run(self, args, timeout=0):
                raise AssertionError("гейт не должен запускаться")

        gates = MechanicalGates(NoRunWorkspace())  # type: ignore[arg-type]
        assert gates.check(AgentName.FACILITATOR, AgentStatus.DONE) is None


class TestBuildGateFeedback:
    def test_success_is_a_fact(self):
        result = CommandResult(
            "flutter analyze", 0, stdout="No issues found!", duration_sec=12.3
        )
        feedback = build_gate_feedback(result)
        assert "ФАКТ" in feedback
        assert "flutter analyze" in feedback

    def test_failure_carries_log_and_instruction(self):
        result = CommandResult(
            "flutter analyze",
            1,
            stderr="error • lib/main.dart:3 • undefined name 'x'",
        )
        feedback = build_gate_feedback(result)
        assert "МЕХАНИЧЕСКИЙ ГЕЙТ ПРОВАЛЕН" in feedback
        assert "код возврата: 1" in feedback
        assert "lib/main.dart:3" in feedback
        assert "повтори ответ" in feedback

