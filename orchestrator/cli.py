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

Запуск: python -m orchestrator.cli [--task ...] [--mode AUTO|STEP]
        [--no-mechanical].
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from dataclasses import dataclass, field

from .config import ConfigError, REPO_ROOT, load_config
from .materializer import Materializer
from .models import AgentStatus
from .pipeline import KIND_HANDOFF, KIND_TERMINAL, Pipeline, StepOutcome
from .session_log import SessionLog
from .state_manager import StateManager
from .zai_client import ZaiClient, ZaiClientError
from .workspace import Workspace

logger = logging.getLogger("orchestrator.cli")

#: Предохранитель сессии: суммарный максимум шагов конвейера.
DEFAULT_MAX_SESSION_STEPS = 30

STATE_FILE = REPO_ROOT / ".ai_workforce" / "project_state.json"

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
        help="задача для фабрики (без флага будет запрошена вводом)",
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

    mode = args.mode or config.pipeline_mode
    state_manager = StateManager(STATE_FILE)
    try:
        state = state_manager.load()
    except Exception:
        state = state_manager.load_or_recover()

    task = args.task
    if not task:
        try:
            task = input("Опишите задачу для фабрики: ").strip()
        except EOFError:
            task = ""
    if not task:
        print("Пустая задача — сессия отменена.")
        return 2

    session_log = SessionLog(
        config.log_dir, task=task, model=config.zai_model, mode=mode
    )

    # Этап 5: рабочее окружение Flutter и механические гейты.
    workspace = None
    if not args.no_mechanical:
        workspace = Workspace(
            config.workspace_path, flutter_executable=config.flutter_path or None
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
    )
    ui = ConsoleUI()

    print(f"Фабрика AaaT | модель: {config.zai_model} | режим: {mode}")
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
