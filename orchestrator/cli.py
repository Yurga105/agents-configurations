"""Консольный канал связи Фасилитатор <-> Product Owner (Этап 4, ROADMAP.md).

Замыкает петлю: конвейер субагентов получает возможность задавать
вопросы Пользователю (WAITING_USER) и получать ответы, а Пользователь —
наблюдать и контролировать фабрику.

Режимы работы:
- AUTO  — ходы идут подряд; остановки только на WAITING_USER (вопрос
  Пользователю с вариантами), BLOCKED и терминальных статусах;
- STEP  — после каждой передачи эстафеты запрашивается подтверждение;
  на подсказке можно продолжить (y), переключиться в AUTO (a) или
  остановить сессию (Enter/n).

Протокол сессии пишется SessionLog в logs/ с полной трассировкой
сообщений агентов (воспроизводимость).

Этап 5: при старте проверяется рабочее окружение Flutter (workspace/,
flutter --version; версии фиксируются в протоколе) и включаются
механические гейты: flutter analyze для Кодера, flutter test для
вердикта VERIFIED Тестера (отключаются флагом --no-mechanical).

О-3 (стриминг): ходы модели идут в терминал live — рассуждения серым
потоком, видимый ответ обычным текстом (ConsoleProgress + chat_stream).

Проектная схема запуска: --project <путь к папке продукта> с обязательным
product_brief.md внутри; состояние (.ai_workforce/), workspace/ и logs/
живут в папке проекта; бриф подкладывается секцией в каждый промпт;
--task при этом опционален. Без --project фабрика работает как раньше.

Запуск: python -m orchestrator.cli [--project <путь>] [--task ...]
        [--mode AUTO|STEP] [--no-mechanical].
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .agent_registry import AgentSpec
from .config import ConfigError, REPO_ROOT, load_config
from .materializer import Materializer
from .models import AgentStatus
from .pipeline import (
    KIND_HANDOFF,
    KIND_TERMINAL,
    Pipeline,
    ProgressReporter,
    StepOutcome,
)
from .session_log import SessionLog
from .state_manager import StateManager, default_state
from .zai_client import ZaiClient, ZaiClientError
from .workspace import Workspace

logger = logging.getLogger("orchestrator.cli")

#: Предохранитель сессии: суммарный максимум шагов конвейера.
DEFAULT_MAX_SESSION_STEPS = 30

STATE_FILE = REPO_ROOT / ".ai_workforce" / "project_state.json"

#: Задача по умолчанию для проектного запуска: бриф уже в каждом промпте,
#: --task становится опциональным уточнением Product Owner.
DEFAULT_PROJECT_TASK = (
    "Реализовать продукт проекта «{name}» строго по продуктовому брифу "
    "(секция ПРОДУКТОВЫЙ БРИФ в каждом промпте); при неоднозначностях "
    "задавайте вопросы Product Owner."
)

_QUESTION_RE = re.compile(
    r"##\s*ВОПРОС[^\n]*\n(?P<body>.*?)(?=\n##\s|\Z)", re.IGNORECASE | re.DOTALL
)
_OPTION_RE = re.compile(r"^\s*[-*]\s+(?P<text>.+?)\s*$", re.MULTILINE)


def extract_question(agent_response: str) -> tuple[str, list[str]]:
    """Извлечь вопрос и варианты из ответа Фасилитатора.

    Фасилитатор оформляет вопрос секцией "## ВОПРОС": текст вопроса,
    затем варианты строками "- вариант" (если выбор предлагается).
    Без секции вопросом считается весь ответ (вариантов нет).
    """
    match = _QUESTION_RE.search(agent_response)
    body = match.group("body").strip() if match else agent_response.strip()
    options = [m.group("text") for m in _OPTION_RE.finditer(body)]
    if options:
        question = _OPTION_RE.sub("", body).strip()
    else:
        question = body
    return question, options


@dataclass
class SessionResult:
    """Итог сессии для Пользователя."""

    final_status: str
    reason: str
    turns: int = 0
    user_answers: list[str] = field(default_factory=list)


class ProjectError(Exception):
    """Проект не принят: нет папки, нет брифа или бриф пуст."""


@dataclass(frozen=True)
class ProjectContext:
    """Пути и бриф проекта при проектной схеме запуска (--project).

    Одна папка = один продукт: состояние (.ai_workforce/), рабочее
    окружение (workspace/) и протоколы (logs/) живут внутри папки
    проекта; product_brief.md обязателен и подкладывается секцией
    в каждый промпт субагентам.
    """

    root: Path
    brief: str
    project_name: str
    state_file: Path
    workspace_path: Path
    log_dir: Path


def _project_name_from(folder_name: str) -> str:
    """Имя проекта для state/flutter create: [a-z0-9_], непустое."""
    lowered = folder_name.strip().lower()
    cleaned = re.sub(r"[^a-z0-9_]+", "_", lowered).strip("_")
    return cleaned or "app"


def resolve_project(raw_path: str) -> ProjectContext:
    """Проверить папку проекта и собрать контекст (fail fast).

    Бриф обязателен: без него фабрика не знает, ЧТО строить, и честно
    отказывается стартовать вместо выдумывания собственного ТЗ.
    """
    root = Path(raw_path).expanduser().resolve()
    if not root.is_dir():
        raise ProjectError(f"Папка проекта не найдена: {root}")
    brief_path = root / "product_brief.md"
    if not brief_path.is_file():
        raise ProjectError(
            f"В папке проекта нет product_brief.md ({brief_path}). Опишите "
            "в брифе цель продукта, аудиторию, функции и ограничения — "
            "фабрика не стартует без него."
        )
    brief = brief_path.read_text(encoding="utf-8").strip()
    if not brief:
        raise ProjectError(f"product_brief.md пуст: {brief_path}")
    return ProjectContext(
        root=root,
        brief=brief,
        project_name=_project_name_from(root.name),
        state_file=root / ".ai_workforce" / "project_state.json",
        workspace_path=root / "workspace",
        log_dir=root / "logs",
    )


class ConsoleUI:
    """Консольный интерфейс Product Owner (print + input)."""

    def show_turn(
        self, from_agent: str, transfer: str, gate_reason: str
    ) -> None:
        print(f"\n——— {from_agent} ———")
        print(f"Передача: {transfer}")
        print(f"Гейт: {gate_reason}")

    def ask(self, question: str, options: list[str]) -> str:
        print("\n=== ВОПРОС ФАСИЛИТАТОРА (нужен ваш ответ) ===")
        print(question)
        if options:
            for index, option in enumerate(options, start=1):
                print(f"  {index}. {option}")
        while True:
            try:
                raw = input(
                    "Введите номер варианта или свой ответ"
                    + (" (пусто — повтор вопроса): " if options else ": ")
                ).strip()
            except EOFError:
                print("(ввод недоступен — ответ: пропуск)")
                return ""
            if not options:
                return raw
            if not raw:
                continue
            if raw.isdigit():
                index = int(raw)
                if 1 <= index <= len(options):
                    return options[index - 1]
                print(f"Нет варианта с номером {index}; доступно 1..{len(options)}")
                continue
            return raw

    def confirm_transfer(self) -> str:
        """Решение после передачи эстафеты в режиме STEP."""
        try:
            raw = input(
                "[y — продолжить, a — переключиться в AUTO и продолжить, "
                "Enter/n — остановить]: "
            ).strip().lower()
        except EOFError:
            return "stop"
        return {
            "y": "continue",
            "д": "continue",
            "да": "continue",
            "a": "auto",
            "а": "auto",
        }.get(raw, "stop")

    def show_final(self, status: str, reason: str) -> None:
        print(f"\n=== Сессия завершена: {status} ===")
        print(f"Причина: {reason}")


def _describe_transfer(outcome: StepOutcome) -> tuple[str, str]:
    """Строка передачи и вердикт гейта для отображения."""
    turn = outcome.turn
    if turn.marker is None:
        transfer = "(маркер не распознан)"
    else:
        transfer = (
            f"{turn.from_agent.value} -> {turn.marker.transfer_to.value} "
            f"[{turn.marker.status.value}]"
        )
    gate = turn.gate.reason if turn.gate is not None else "маркер не распознан"
    return transfer, gate

# === PART 2 ===


class ConsoleProgress(ProgressReporter):
    """Живой прогресс хода конвейера в терминале (О-3, стриминг).

    Рассуждения модели стримятся приглушённым серым цветом, видимый
    ответ — обычным; до первого токена каждые 30 секунд печатается
    таймер ожидания. Ошибки вывода поглощаются: прогресс не имеет
    права ломать ход конвейера.
    """

    _GRAY = "\033[90m"
    _RESET = "\033[0m"

    def __init__(self) -> None:
        self._color = sys.stdout.isatty()

    def turn_start(
        self, agent: str, spec: AgentSpec, attempt: int, max_attempts: int
    ) -> None:
        suffix = "" if attempt <= 1 else f" | повтор формата {attempt}/{max_attempts}"
        print(
            f"\n——— {agent}{suffix} "
            f"(effort={spec.reasoning_effort}, max_tokens={spec.max_tokens}) ———"
        )

    def waiting_first_token(self, seconds: int) -> None:
        print(f"  ⏳ ждём первый токен ответа… {seconds} с")

    def delta(self, kind: str, text: str) -> None:
        try:
            if kind == "reasoning" and self._color:
                sys.stdout.write(self._GRAY + text + self._RESET)
            else:
                sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass

    def event(self, text: str) -> None:
        print(f"  · {text}")


async def run_session(
    pipeline: Pipeline,
    ui,
    task: str,
    mode: str = "AUTO",
    session_log: SessionLog | None = None,
    max_steps: int = DEFAULT_MAX_SESSION_STEPS,
) -> SessionResult:
    """Диалоговый цикл сессии: конвейер + Product Owner.

    AUTO — остановки на WAITING_USER/BLOCKED/терминале; STEP — плюс
    подтверждение каждой передачи (с возможностью уйти в AUTO).
    """
    if mode not in ("AUTO", "STEP"):
        raise ValueError(f"Неизвестный режим сессии: {mode}")

    current_task = task
    answers: list[str] = []
    turns = 0

    def finish(status: str, reason: str) -> SessionResult:
        if session_log is not None:
            session_log.finalize(
                status, reason, turns=turns, user_answers=len(answers)
            )
        ui.show_final(status, reason)
        return SessionResult(status, reason, turns=turns, user_answers=answers)

    for _ in range(max_steps):
        outcome = await pipeline.step(current_task)
        turns += 1
        transfer, gate_reason = _describe_transfer(outcome)
        ui.show_turn(outcome.turn.from_agent.value, transfer, gate_reason)

        if (
            outcome.kind == KIND_TERMINAL
            and outcome.final_status is AgentStatus.WAITING_USER
        ):
            question, options = extract_question(outcome.turn.response)
            answer = ui.ask(question, options)
            answers.append(answer)
            if session_log is not None:
                session_log.log_user_input(question, options, answer)
            pipeline.record_event("user_input", f"Ответ Product Owner: {answer}")
            current_task = (
                f"{current_task}\n\nОТВЕТ PRODUCT OWNER "
                f"(на вопрос Фасилитатора):\n{answer}"
            )
            continue

        if outcome.is_terminal_stop:
            status = (outcome.final_status or AgentStatus.BLOCKED).value
            if session_log is not None:
                session_log.log_event("session_finished", outcome.stopped_reason)
            return finish(status, outcome.stopped_reason)

        if outcome.kind == KIND_HANDOFF and mode == "STEP":
            decision = ui.confirm_transfer()
            if decision == "stop":
                return finish("STOPPED", "остановлено Пользователем (режим STEP)")
            if decision == "auto":
                mode = "AUTO"
                print("Режим переключён: AUTO (подтверждения отключены)")

    return finish(
        "LIMIT", f"остановлено: достигнут лимит сессии ({max_steps} шагов)"
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator.cli",
        description="Мастер-шаблон автономной ИИ-фабрики (AaaT): "
        "диалог Фасилитатор <-> Product Owner.",
    )
    parser.add_argument(
        "--task",
        help="задача для фабрики (без флага будет запрошена вводом; "
        "с --task в проекте — уточнение к брифу)",
    )
    parser.add_argument(
        "--project",
        help="папка проекта (одна папка = один продукт): требует "
        "product_brief.md; state/workspace/logs размещаются в ней",
    )
    parser.add_argument(
        "--mode",
        choices=["AUTO", "STEP"],
        help="режим сессии (по умолчанию — PIPELINE_MODE из .env)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=DEFAULT_MAX_SESSION_STEPS,
        help="предохранитель: максимум шагов конвейера за сессию",
    )
    parser.add_argument(
        "--no-mechanical",
        action="store_true",
        help="отключить механические гейты Этапа 5 "
        "(flutter analyze/test) на этот запуск",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s: %(message)s"
    )
    args = build_arg_parser().parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Конфигурация недоступна: {error}")
        return 2

    # Проектная схема запуска: одна папка = один продукт (fail fast без брифа).
    project: ProjectContext | None = None
    if args.project:
        try:
            project = resolve_project(args.project)
        except ProjectError as error:
            print(f"Проект не принят: {error}")
            return 2

    mode = args.mode or config.pipeline_mode
    if project is not None:
        state_manager = StateManager(project.state_file)
        fallback = default_state(project.project_name)
    else:
        state_manager = StateManager(STATE_FILE)
        fallback = None
    try:
        state = state_manager.load()
    except Exception:
        state = state_manager.load_or_recover(fallback)

    if project is not None:
        task = args.task or DEFAULT_PROJECT_TASK.format(name=project.project_name)
    else:
        task = args.task
        if not task:
            try:
                task = input("Опишите задачу для фабрики: ").strip()
            except EOFError:
                task = ""
    if not task:
        print("Пустая задача — сессия отменена.")
        return 2

    brief = project.brief if project is not None else ""
    session_log = SessionLog(
        project.log_dir if project is not None else config.log_dir,
        task=task,
        model=config.zai_model,
        mode=mode,
        brief=brief,
    )

    # Этап 5: рабочее окружение Flutter и механические гейты.
    workspace = None
    if not args.no_mechanical:
        workspace = Workspace(
            project.workspace_path if project is not None else config.workspace_path,
            flutter_executable=config.flutter_path or None,
        )
        workspace.ensure()
        flutter_env = workspace.check_flutter_env()
        session_log.log_event("flutter_env", flutter_env.describe())
        print(f"Flutter SDK: {flutter_env.describe()}")
    # Завершение Этапа 5: материализация кода агентов в workspace
    # (bootstrap flutter create + запись файлов до механических гейтов).
    materializer = (
        Materializer(workspace, project_name=state.project_name)
        if workspace is not None
        else None
    )
    pipeline = Pipeline(
        ZaiClient(config),
        state_manager,
        session_log=session_log,
        workspace=workspace,
        materializer=materializer,
        brief=brief,
        progress=ConsoleProgress(),
    )
    ui = ConsoleUI()

    if sys.platform == "win32":
        # Включение обработки ANSI-кодов в терминале Windows
        # (серый поток рассуждений модели).
        os.system("")
    header = f"Фабрика AaaT | модель: {config.zai_model} | режим: {mode}"
    if project is not None:
        header += (
            f"\nПроект: {project.root}"
            f"\nБриф: product_brief.md, {len(project.brief)} символов"
        )
    print(header)
    try:
        result = asyncio.run(
            run_session(
                pipeline,
                ui,
                task,
                mode=mode,
                session_log=session_log,
                max_steps=args.max_steps,
            )
        )
    except ZaiClientError as error:
        session_log.log_event("api_error", str(error))
        session_log.finalize("API_ERROR", str(error), turns=0, user_answers=0)
        print(f"Ошибка API Z.ai: {error}")
        return 1
    except KeyboardInterrupt:
        session_log.finalize("INTERRUPTED", "прервано Пользователем")
        print("\nСессия прервана Пользователем.")
        return 130

    print(f"Протокол сессии: {session_log.path}")
    return 0 if result.final_status in ("VERIFIED", "DONE", "WAITING_USER") else 1


if __name__ == "__main__":
    sys.exit(main())
