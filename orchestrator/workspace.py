"""Рабочее окружение Flutter (Этап 5, ROADMAP.md).

Связывает фабрику с реальным целевым проектом:

- Workspace — изолированная папка целевого Flutter-проекта
  (workspace/, путь из .env WORKSPACE_PATH) и запуск команд в ней;
- check_flutter_env — доступность и версии SDK (flutter --version),
  зафиксированные в заголовке протокола сессии;
- MechanicalGates — механические гейты, не зависящие от мнения модели:
  flutter analyze — автоматический гейт Кодера; flutter test — гейт
  Тестера для вердикта VERIFIED. Результат подкладывается в следующий
  промпт как факт (build_gate_feedback).

Если Flutter SDK не найден, команды возвращают честный красный
результат (код 127) с пояснением — конвейер вернёт задачу агенту,
а автостоп error_loop_count >= 3 остановит бесконечный цикл.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .models import AgentName, AgentStatus

logger = logging.getLogger("orchestrator.workspace")

#: Таймаут flutter-команд (анализ/тесты могут быть небыстрыми).
FLUTTER_TIMEOUT_SEC = 300

#: Лимит лога механического гейта, подкладываемого в промпт.
FEEDBACK_LOG_LIMIT = 2000

_FLUTTER_VERSION_RE = re.compile(r"Flutter\s+(\S+)")
_DART_VERSION_RE = re.compile(r"Dart\s+(\S+)")
_CHANNEL_RE = re.compile(r"channel\s+(\S+)")


@dataclass
class CommandResult:
    """Итог команды в workspace."""

    command: str
    returncode: int
    stdout: str = ""
    stderr: str = ""
    duration_sec: float = 0.0

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def output(self) -> str:
        """Комбинированный вывод (stdout + stderr) для лога."""
        parts = [part for part in (self.stdout.strip(), self.stderr.strip()) if part]
        return "\n".join(parts)


@dataclass
class FlutterEnv:
    """Состояние Flutter SDK на машине (фиксация версий, Этап 5)."""

    available: bool
    executable: str = ""
    flutter_version: str = ""
    dart_version: str = ""
    channel: str = ""
    checked_at: str = ""

    def describe(self) -> str:
        if not self.available:
            return (
                "Flutter SDK не найден (задайте FLUTTER_PATH в .env "
                "или добавьте flutter в PATH) — механические гейты "
                "(flutter analyze / flutter test) будут возвращать ошибку."
            )
        parts = [f"Flutter {self.flutter_version or '?'}"]
        if self.channel:
            parts.append(f"channel {self.channel}")
        if self.dart_version:
            parts.append(f"Dart {self.dart_version}")
        return ", ".join(parts) + f" — {self.executable}"


def tail(text: str, limit: int = FEEDBACK_LOG_LIMIT) -> str:
    """Последние `limit` символов лога (ошибки обычно в конце)."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    newline = cut.find("\n")
    if newline != -1:
        cut = cut[newline + 1 :]
    return "[…начало усечено…]\n" + cut


class Workspace:
    """Изолированная папка целевого Flutter-проекта и команды в ней."""

    def __init__(
        self, root: Path | str, flutter_executable: Path | str | None = None
    ) -> None:
        self._root = Path(root)
        #: Явный путь к flutter из конфига (FLUTTER_PATH), если задан.
        self._flutter = self._normalize_flutter(flutter_executable)

    @staticmethod
    def _normalize_flutter(value: Path | str | None) -> Path | None:
        """FLUTTER_PATH — папка bin или сам исполняемый файл flutter(.bat)."""
        if not value:
            return None
        path = Path(value)
        if path.is_dir():
            path = path / ("flutter.bat" if os.name == "nt" else "flutter")
        if path.exists():
            return path
        logger.warning("FLUTTER_PATH '%s' не существует; ищем flutter в PATH", value)
        return None

    def _resolve_flutter(self) -> str | None:
        """Исполняемый файл flutter: конфиг приоритетнее PATH."""
        if self._flutter is not None:
            return str(self._flutter)
        return shutil.which("flutter")

    @property
    def root(self) -> Path:
        return self._root

    def ensure(self) -> Path:
        """Создать директорию workspace при необходимости."""
        self._root.mkdir(parents=True, exist_ok=True)
        return self._root

    @property
    def is_flutter_project(self) -> bool:
        return (self._root / "pubspec.yaml").is_file()

    def describe(self) -> str:
        """Сводка путей для контекста задач (передача путей агентам)."""
        if not self._root.exists():
            return f"WORKSPACE: {self._root} (ещё не создан)"
        files = sum(1 for item in self._root.rglob("*") if item.is_file())
        project = "да" if self.is_flutter_project else "нет (pubspec.yaml не найден)"
        return (
            f"WORKSPACE: {self._root}\n"
            f"- Flutter-проект: {project}\n"
            f"- Файлов: {files}"
        )

    def check_flutter_env(self, timeout: int = 60) -> FlutterEnv:
        """flutter --version: доступность и версии SDK."""
        stamp = datetime.now().isoformat(timespec="seconds")
        executable = self._resolve_flutter()
        if executable is None:
            logger.warning("Flutter SDK не найден (FLUTTER_PATH и PATH пусты)")
            return FlutterEnv(available=False, checked_at=stamp)

        result = self._run_raw([executable, "--version"], timeout=timeout)
        if result.returncode != 0:
            logger.warning("flutter --version завершился кодом %s", result.returncode)
            return FlutterEnv(available=False, checked_at=stamp)

        flutter_version = ""
        dart_version = ""
        channel = ""
        for line in (result.stdout or "").splitlines():
            if not flutter_version:
                match = _FLUTTER_VERSION_RE.search(line)
                if match:
                    flutter_version = match.group(1)
                    channel_match = _CHANNEL_RE.search(line)
                    channel = channel_match.group(1) if channel_match else ""
            dart_match = _DART_VERSION_RE.search(line)
            if dart_match:
                dart_version = dart_match.group(1)
        env = FlutterEnv(
            available=True,
            executable=executable,
            flutter_version=flutter_version,
            dart_version=dart_version,
            channel=channel,
            checked_at=stamp,
        )
        logger.info("Flutter SDK: %s", env.describe())
        return env

    def run(
        self, args: list[str], timeout: int = FLUTTER_TIMEOUT_SEC
    ) -> CommandResult:
        """Выполнить команду в корне workspace (flutter analyze/test/...)."""
        if not args:
            return CommandResult(command="", returncode=2, stderr="пустая команда")
        self.ensure()
        executable = (
            self._resolve_flutter() if args[0] == "flutter" else shutil.which(args[0])
        )
        if executable is None:
            message = (
                f"'{args[0]}' не найден (PATH/FLUTTER_PATH) — "
                "команда не может быть исполнена"
            )
            logger.warning(message)
            return CommandResult(
                command=" ".join(args), returncode=127, stderr=message
            )
        return self._run_raw([executable, *args[1:]], timeout=timeout)

    def _run_raw(self, cmd: list[str], timeout: int) -> CommandResult:
        command = " ".join(cmd)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self._root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            duration = time.monotonic() - started
            logger.error("Команда '%s': таймаут %ss", command, timeout)
            return CommandResult(
                command=command,
                returncode=124,
                stderr=f"таймаут: команда не завершилась за {timeout} с",
                duration_sec=duration,
            )
        duration = time.monotonic() - started
        logger.info(
            "Команда '%s' -> код %s (%.1f с)", command, proc.returncode, duration
        )
        return CommandResult(
            command=command,
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            duration_sec=duration,
        )


class MechanicalGates:
    """Механические гейты Этапа 5, не зависящие от мнения модели.

    - Кодер: flutter analyze — автоматический гейт каждого его ответа;
    - Тестер: flutter test — обязателен для подтверждения вердикта
      VERIFIED (красный тест не даёт VERIFIED пройти).
    """

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    def command_for(
        self, agent: AgentName, status: AgentStatus
    ) -> list[str] | None:
        """Команда гейта для хода агента или None (гейт не требуется)."""
        if agent is AgentName.CODER:
            return ["flutter", "analyze"]
        if agent is AgentName.TESTER and status is AgentStatus.VERIFIED:
            return ["flutter", "test"]
        return None

    def check(
        self, agent: AgentName, status: AgentStatus
    ) -> CommandResult | None:
        """Исполнить механический гейт хода (None — гейт не требуется)."""
        args = self.command_for(agent, status)
        if args is None:
            return None
        if not getattr(self._workspace, "is_flutter_project", True):
            # Закрывает «вакуумный» rc=0 на каталоге без Dart-файлов:
            # гейт без Flutter-проекта — гарантированно красный (getattr —
            # duck-typing двойникам с программируемым run доверяем).
            message = (
                "workspace не содержит Flutter-проект (pubspec.yaml не найден): "
                "передайте полный каркас проекта, начиная с pubspec.yaml"
            )
            logger.warning("Механический гейт не может исполниться: %s", message)
            return CommandResult(command=" ".join(args), returncode=1, stderr=message)
        result = self._workspace.run(args)
        verdict = "OK" if result.ok else f"код {result.returncode}"
        logger.info(
            "Механический гейт %s: '%s' -> %s", agent.value, result.command, verdict
        )
        return result


def build_gate_feedback(result: CommandResult) -> str:
    """Результат гейта как факт для следующего промпта."""
    if result.ok:
        return (
            f"ФАКТ (механический гейт пройден): `{result.command}` — код 0 "
            f"({result.duration_sec:.0f} с)."
        )
    return (
        "!!! МЕХАНИЧЕСКИЙ ГЕЙТ ПРОВАЛЕН !!!\n"
        f"Команда: `{result.command}`; код возврата: {result.returncode}.\n"
        "Ответ отклонён: устрани проблемы и повтори ответ в том же формате.\n"
        f"Лог команды (возможно усечён):\n{tail(result.output)}"
    )

