"""Материализация кода агентов в workspace (завершение Этапа 5, ROADMAP.md).

Кодер (секция ## КОД) и Тестер (секция ## ТЕСТЫ) передают файлы в едином
парсибельном формате (Конституция, Правило 4):

    ### <относительный путь от корня проекта>
    ```dart
    ...содержимое файла...
    ```

Материализатор (предусловие пилота, Этап 6):
- извлекает файлы из ответа агента и записывает их в workspace ДО запуска
  механического гейта — flutter analyze/test проверяют реальный код, а не
  пустую папку (закрывает «вакуумный» rc=0 на каталоге без Dart-файлов);
- первый ответ Кодера в ещё не созданном Flutter-проекте предваряется
  flutter create (bootstrap каркаса);
- пути строго относительные и внутри workspace: '..', диски, '~' и
  абсолютные пути отклоняются (защита от выхода за границы целевого проекта).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import AgentName
from .workspace import Workspace, tail

logger = logging.getLogger("orchestrator.materializer")

#: Платформа каркаса flutter create — решение Product Owner: разработка пилота
#: заточена на Android (web/windows не создаются; analyze/test не требуют Android SDK).
DEFAULT_PLATFORMS = ("android",)

#: Заголовок-путь: 2-4 решётки + путь с расширением (### lib/main.dart).
_PATH_HEADING_RE = re.compile(r"^#{2,4}\s+(\S+\.[A-Za-z0-9]+)\s*$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_PACKAGE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class ExtractedFile:
    """Файл, извлечённый из ответа агента."""

    path: str
    content: str


@dataclass
class MaterializeResult:
    """Итог материализации одного ответа агента."""

    written: list[Path] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    bootstrapped: bool = False

    def describe(self) -> str:
        parts: list[str] = []
        if self.bootstrapped:
            parts.append("flutter create выполнен (bootstrap каркаса)")
        if self.written:
            names = ", ".join(path.name for path in self.written[:8])
            extra = f" (+{len(self.written) - 8})" if len(self.written) > 8 else ""
            parts.append(f"записано файлов: {len(self.written)} [{names}{extra}]")
        if self.rejected:
            parts.append("ОТКЛОНЕНЫ: " + "; ".join(self.rejected))
        return "; ".join(parts) if parts else "файлы не найдены"


def extract_files(text: str) -> list[ExtractedFile]:
    """Извлечь файлы: заголовок-путь + следующий fenced-блок кода."""
    files: list[ExtractedFile] = []
    pending: str | None = None
    in_block = False
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if in_block:
            if line.startswith("```"):
                content = "\n".join(lines).rstrip("\n")
                if content.strip() and pending is not None:
                    files.append(ExtractedFile(pending, content + "\n"))
                in_block, lines, pending = False, [], None
            else:
                lines.append(raw)
            continue
        heading = _PATH_HEADING_RE.match(line)
        if heading:
            pending = heading.group(1).strip("`*")
        elif line.startswith("```") and pending is not None:
            in_block = True
    return files


def safe_relative_path(raw: str) -> Path | None:
    """Относительный путь без выхода за границы проекта, иначе None."""
    cleaned = raw.strip().strip("`*").replace("\\", "/")
    if not cleaned or cleaned.startswith(("/", "~")) or _DRIVE_RE.match(cleaned):
        return None
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts or ".." in parts or any(_DRIVE_RE.match(part) for part in parts):
        return None
    return Path(*parts)


def sanitize_project_name(name: str) -> str:
    """Имя Dart-пакета для flutter create: [a-z][a-z0-9_]*."""
    cleaned = re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)[:64].strip("_")
    if not cleaned:
        return "aaat_app"
    if not _PACKAGE_NAME_RE.match(cleaned):
        return f"app_{cleaned}"
    return cleaned


def write_files(
    root: Path, files: list[ExtractedFile]
) -> tuple[list[Path], list[str]]:
    """Записать файлы в root; вернуть (записанные, отклонённые)."""
    written: list[Path] = []
    rejected: list[str] = []
    root = root.resolve()
    for item in files:
        relative = safe_relative_path(item.path)
        if relative is None:
            rejected.append(f"{item.path} (недопустимый путь)")
            continue
        target = (root / relative).resolve()
        if root not in target.parents:
            rejected.append(f"{item.path} (вне workspace)")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item.content, encoding="utf-8", newline="\n")
        written.append(target)
    return written, rejected


class Materializer:
    """Материализация ответов Кодера/Тестера в целевой проект."""

    def __init__(
        self,
        workspace: Workspace,
        project_name: str = "",
        platforms: tuple[str, ...] = DEFAULT_PLATFORMS,
    ) -> None:
        self._workspace = workspace
        self._project_name = sanitize_project_name(project_name)
        self._platforms = tuple(platforms) or DEFAULT_PLATFORMS

    def apply(self, agent: AgentName, response: str) -> MaterializeResult:
        """Записать файлы из ответа агента в workspace (если они есть)."""
        result = MaterializeResult()
        if agent not in (AgentName.CODER, AgentName.TESTER):
            return result
        files = extract_files(response)
        if not files:
            return result
        if (
            agent is AgentName.CODER
            and not self._workspace.is_flutter_project
            and self._bootstrap()
        ):
            result.bootstrapped = True
        result.written, result.rejected = write_files(self._workspace.root, files)
        logger.info("Материализация %s: %s", agent.value, result.describe())
        return result

    def _bootstrap(self) -> bool:
        """Создать каркас Flutter-проекта (flutter create)."""
        args = [
            "flutter",
            "create",
            ".",
            "--project-name",
            self._project_name,
            "--platforms",
            ",".join(self._platforms),
        ]
        outcome = self._workspace.run(args)
        if outcome.ok:
            logger.info("Bootstrap каркаса: %s", outcome.command)
            return True
        logger.warning(
            "flutter create провалился (код %s): %s",
            outcome.returncode,
            tail(outcome.output, limit=400),
        )
        return False

