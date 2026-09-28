"""Конвейер субагентов (Этапы 3-5, ROADMAP.md).

Исполняемая цепочка Фасилитатор -> Планировщик -> Кодер -> Тестер ->
Фасилитатор. Один ход (turn) конвейера:

    состояние -> persona агента -> промпт (система + задача + история)
    -> запрос к API -> строгий парсер маркера -> гейт-проверка
    -> механический гейт (Этап 5: flutter analyze/test) -> обновление
    project_state.json.

Правила устойчивости (ROADMAP, риски):
- модель не выдала валидный маркер: повторный запрос с напоминанием
  формата (максимум 2 повтора), затем конвейер переходит в BLOCKED;
- гейт не пройден: error_loop_count += 1, задача возвращается тому же
  агенту; при error_loop_count >= 3 — жёсткий стоп со статусом BLOCKED;
- успешный ход сбрасывает error_loop_count в 0.

Материализация (завершение Этапа 5, при подключённом workspace): файлы из
ответов Кодера/Тестера (### <путь> + блок кода) записываются в workspace ДО
механического гейта; первый ответ Кодера в пустом workspace предваряется
flutter create (bootstrap каркаса).

Механические гейты (Этап 5, при подключённом workspace):
- ответ Кодера проверяется flutter analyze: провал возвращает задачу
  Кодеру с логом ошибок (как факт в следующем промпте);
- вердикт VERIFIED Тестера подтверждается flutter test: красный тест
  не даёт VERIFIED пройти — задача возвращается Тестеру;
- механический провал наращивает error_loop_count по общим правилам.

Два уровня запуска (Этап 4):
- step() — один шаг с исходом StepOutcome: внешний цикл (CLI, режимы
  AUTO/STEP) сам решает, когда продолжать и когда останавливаться;
- run() — автопрогон до терминального статуса, BLOCKED или лимита ходов.

При подключённом SessionLog каждый ход трассируется в markdown-протокол
сессии: полные промпты и ответы моделей.

Клиент внедряется как зависимость (duck typing: async chat(...) ->
объект с .content/.total_tokens), что делает возможным сухой прогон
dry-run с заглушкой без обращения к реальному API.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from .agent_registry import TERMINAL_STATUSES, build_format_directive, get_spec
from .context_manager import ContextManager
from .gatekeeper import Gatekeeper, GateResult
from .markers import Marker, MarkerError, parse_marker
from .materializer import Materializer
from .models import AgentName, AgentStatus, HistoryEvent
from .persona_loader import Persona, load_persona
from .session_log import SessionLog
from .state_manager import StateManager
from .workspace import MechanicalGates, Workspace, build_gate_feedback

logger = logging.getLogger("orchestrator.pipeline")

#: Повторные запросы с напоминанием формата при невалидном маркере.
DEFAULT_FORMAT_RETRIES = 2

FORMAT_REMINDER = (
    "\n\n!!! НАПОМИНАНИЕ ФОРМАТА !!!\n"
    "Предыдущий ответ не содержал корректного маркера. Первой строкой "
    "ответа обязан быть маркер вида "
    "[TRANSFER_TO: Agent_Xxx][STATUS: Yyy] без текста перед ним."
)

#: Исходы шага конвейера (StepOutcome.kind) для внешнего цикла.
KIND_HANDOFF = "handoff"
KIND_GATE_RETURNED = "gate_returned"
KIND_MECH_RETURNED = "mech_returned"
KIND_MARKER_FAILED = "marker_failed"
KIND_BLOCKED = "blocked"
KIND_TERMINAL = "terminal"


@dataclass
class TurnResult:
    """Итог одного хода конвейера."""

    from_agent: AgentName
    response: str
    attempts: int
    marker: Marker | None = None
    gate: GateResult | None = None
    messages: list[dict] = field(default_factory=list)
    total_tokens: int = 0


@dataclass
class PipelineReport:
    """Итог прогона конвейера."""

    final_status: AgentStatus
    stopped_reason: str
    turns: list[TurnResult] = field(default_factory=list)
    total_tokens: int = 0
    blocked: bool = False

    @property
    def turns_count(self) -> int:
        return len(self.turns)


@dataclass
class StepOutcome:
    """Исход одного шага конвейера для внешнего цикла (CLI, Этап 4)."""

    kind: str
    turn: TurnResult
    final_status: AgentStatus | None = None
    stopped_reason: str = ""
    error_loops: int = 0

    @property
    def is_terminal_stop(self) -> bool:
        """Шаг останавливает внешний цикл (BLOCKED или терминал)."""
        return self.kind in (KIND_MARKER_FAILED, KIND_BLOCKED, KIND_TERMINAL)


class Pipeline:
    """Цикл запуска субагентов с гейт-проверками и ведением состояния."""

    def __init__(
        self,
        client,
        state_manager: StateManager,
        gatekeeper: Gatekeeper | None = None,
        context: ContextManager | None = None,
        format_retries: int = DEFAULT_FORMAT_RETRIES,
        max_turns: int = 12,
        session_log: SessionLog | None = None,
        workspace: Workspace | None = None,
        materializer: Materializer | None = None,
    ) -> None:
        self._client = client
        self._states = state_manager
        self._gates = gatekeeper or Gatekeeper()
        self._ctx = context or ContextManager()
        self._format_retries = format_retries
        self._max_turns = max_turns
        self._session_log = session_log
        self._mech = MechanicalGates(workspace) if workspace is not None else None
        self._materializer = materializer
        #: Одноразовый факт механического гейта для следующего промпта.
        self._feedback = ""
        #: Одноразовый факт материализации кода для следующего промпта.
        self._mat_feedback = ""

    async def run_turn(self, task: str) -> TurnResult:
        """Один ход: опрос активного агента, парсинг маркера, гейт."""
        state = self._states.load()
        agent = state.active_agent
        spec = get_spec(agent)
        persona: Persona = load_persona(spec.persona_path)

        system_prompt = persona.system_prompt + build_format_directive(spec)
        user_message = self._ctx.build_user_message(
            task, self._ctx.compress_history(state.history)
        )
        facts = [fact for fact in (self._feedback, self._mat_feedback) if fact]
        if facts:
            # Факты предыдущего хода: механический гейт (Этап 5),
            # материализация кода (завершение Этапа 5).
            user_message = f"{user_message}\n\n" + "\n\n".join(facts)
            self._feedback = ""
            self._mat_feedback = ""

        marker: Marker | None = None
        response = ""
        attempts = 0
        total_tokens = 0
        max_attempts = 1 + self._format_retries
        reminder = ""
        last_messages: list[dict] = []
        while attempts < max_attempts:
            attempts += 1
            last_messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message + reminder},
            ]
            result = await self._client.chat(
                messages=last_messages,
                max_tokens=spec.max_tokens,
                thinking="enabled",
                reasoning_effort=spec.reasoning_effort,
            )
            response = result.content
            total_tokens = result.total_tokens
            try:
                marker = parse_marker(response)
                break
            except MarkerError as error:
                logger.warning(
                    "Попытка %s/%s: маркер не распознан (%s)",
                    attempts,
                    max_attempts,
                    error,
                )
                marker = None
                reminder = FORMAT_REMINDER

        turn = TurnResult(
            from_agent=agent,
            response=response,
            attempts=attempts,
            marker=marker,
            messages=last_messages,
            total_tokens=total_tokens,
        )
        if marker is not None:
            turn.gate = self._gates.check_turn(agent, marker, response)
        return turn

    async def step(self, task: str) -> StepOutcome:
        """Один шаг конвейера: ход, гейт, обновление состояния.

        Возвращает исход StepOutcome для внешнего цикла (CLI, автопрогон):
        HANDOFF — передача состоялась; GATE_RETURNED — задача возвращена
        тому же агенту; MARKER_FAILED/BLOCKED/TERMINAL — цикл остановлен.
        """
        turn = await self.run_turn(task)
        self._log_turn(turn)

        if turn.marker is None:
            loops = self._states.increment_error_loop()
            self._record(
                turn.from_agent,
                "marker_format_failed",
                f"Маркер не выдан за {turn.attempts} попытки; конвейер BLOCKED.",
            )
            return StepOutcome(
                kind=KIND_MARKER_FAILED,
                turn=turn,
                final_status=AgentStatus.BLOCKED,
                stopped_reason="BLOCKED: модель не выдала валидный маркер",
                error_loops=loops,
            )

        assert turn.gate is not None
        if not turn.gate.passed:
            loops = self._states.increment_error_loop()
            self._record(
                turn.from_agent,
                "gate_returned",
                f"Гейт не пройден: {turn.gate.reason}",
            )
            if self._gates.should_block(loops):
                reason = f"BLOCKED: error_loop_count={loops} (предел циклов)"
                self._record(turn.from_agent, "pipeline_blocked", reason)
                return StepOutcome(
                    kind=KIND_BLOCKED,
                    turn=turn,
                    final_status=AgentStatus.BLOCKED,
                    stopped_reason=reason,
                    error_loops=loops,
                )
            return StepOutcome(
                kind=KIND_GATE_RETURNED, turn=turn, error_loops=loops
            )

        marker = turn.marker
        # Завершение Этапа 5: материализация кода Кодера/Тестера в workspace —
        # до механического гейта, чтобы analyze/test проверяли реальный код.
        if self._materializer is not None:
            mat = self._materializer.apply(turn.from_agent, turn.response)
            if mat.written or mat.rejected or mat.bootstrapped:
                if self._session_log is not None:
                    self._session_log.log_event("materialize", mat.describe())
                self._mat_feedback = f"ФАКТ (материализация): {mat.describe()}."
        if self._mech is not None:
            # Механический гейт (Этап 5): flutter analyze для Кодера,
            # flutter test для вердикта VERIFIED Тестера. Результат —
            # факт для следующего промпта; провал возвращает задачу агенту.
            mech = self._mech.check(turn.from_agent, marker.status)
            if mech is not None:
                if self._session_log is not None:
                    self._session_log.log_event(
                        "mechanical_gate",
                        f"`{mech.command}` -> "
                        + ("OK" if mech.ok else f"код {mech.returncode}"),
                    )
                if not mech.ok:
                    loops = self._states.increment_error_loop()
                    self._record(
                        turn.from_agent,
                        "mechanical_gate_failed",
                        f"{mech.command}: код {mech.returncode}; "
                        "ответ возвращён агенту с логом ошибок",
                    )
                    self._feedback = build_gate_feedback(mech)
                    if self._gates.should_block(loops):
                        reason = (
                            f"BLOCKED: error_loop_count={loops} "
                            "(предел циклов, механический гейт)"
                        )
                        self._record(turn.from_agent, "pipeline_blocked", reason)
                        return StepOutcome(
                            kind=KIND_BLOCKED,
                            turn=turn,
                            final_status=AgentStatus.BLOCKED,
                            stopped_reason=reason,
                            error_loops=loops,
                        )
                    return StepOutcome(
                        kind=KIND_MECH_RETURNED, turn=turn, error_loops=loops
                    )
                self._feedback = build_gate_feedback(mech)

        self._states.reset_error_loop()
        self._record(
            turn.from_agent,
            "handoff",
            f"{turn.from_agent.value} -> {marker.transfer_to.value} "
            f"[{marker.status.value}]",
        )
        state = self._states.load()
        state.active_agent = marker.transfer_to
        self._states.save(state)

        if marker.status in TERMINAL_STATUSES:
            return StepOutcome(
                kind=KIND_TERMINAL,
                turn=turn,
                final_status=marker.status,
                stopped_reason=f"терминальный статус {marker.status.value}",
            )
        return StepOutcome(kind=KIND_HANDOFF, turn=turn)

    async def run(self, task: str) -> PipelineReport:
        """Прогнать конвейер до терминального статуса, BLOCKED или лимита."""
        report = PipelineReport(
            final_status=AgentStatus.IN_PROGRESS,
            stopped_reason="остановлен: исчерпан лимит ходов",
        )
        for _ in range(self._max_turns):
            outcome = await self.step(task)
            report.turns.append(outcome.turn)
            report.total_tokens += outcome.turn.total_tokens

            if outcome.is_terminal_stop:
                report.final_status = outcome.final_status or AgentStatus.BLOCKED
                report.stopped_reason = outcome.stopped_reason
                report.blocked = outcome.kind in (KIND_MARKER_FAILED, KIND_BLOCKED)
                return report
        return report

    def record_event(self, event: str, details: str) -> None:
        """Зафиксировать внешнее событие (например, ответ Product Owner)."""
        self._record(AgentName.FACILITATOR, event, details)

    def _log_turn(self, turn: TurnResult) -> None:
        """Дописать ход в протокол сессии (если он подключён)."""
        if self._session_log is None:
            return
        self._session_log.log_turn(
            from_agent=turn.from_agent.value,
            messages=turn.messages,
            response=turn.response,
            marker=turn.marker.raw if turn.marker is not None else "",
            gate_reason=(
                turn.gate.reason if turn.gate is not None else "маркер не распознан"
            ),
            attempts=turn.attempts,
        )

    def _record(self, agent: AgentName, event: str, details: str) -> None:
        """Атомарно дописать событие в history с указанием агента."""
        state = self._states.load()
        state.history.append(
            HistoryEvent(
                timestamp=datetime.now().isoformat(timespec="seconds"),
                event=event,
                details=f"[{agent.value}] {details}",
            )
        )
        self._states.save(state)
