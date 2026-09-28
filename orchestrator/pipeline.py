"""Конвейер субагентов (Этап 3, ROADMAP.md).

Исполняемая цепочка Фасилитатор -> Планировщик -> Кодер -> Тестер ->
Фасилитатор. Один ход (turn) конвейера:

    состояние -> persona агента -> промпт (система + задача + история)
    -> запрос к API -> строгий парсер маркера -> гейт-проверка
    -> обновление project_state.json.

Правила устойчивости (ROADMAP, риски):
- модель не выдала валидный маркер: повторный запрос с напоминанием
  формата (максимум 2 повтора), затем конвейер переходит в BLOCKED;
- гейт не пройден: error_loop_count += 1, задача возвращается тому же
  агенту; при error_loop_count >= 3 — жёсткий стоп со статусом BLOCKED;
- успешный ход сбрасывает error_loop_count в 0.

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
from .models import AgentName, AgentStatus, HistoryEvent
from .persona_loader import Persona, load_persona
from .state_manager import StateManager

logger = logging.getLogger("orchestrator.pipeline")

#: Повторные запросы с напоминанием формата при невалидном маркере.
DEFAULT_FORMAT_RETRIES = 2

FORMAT_REMINDER = (
    "\n\n!!! НАПОМИНАНИЕ ФОРМАТА !!!\n"
    "Предыдущий ответ не содержал корректного маркера. Первой строкой "
    "ответа обязан быть маркер вида "
    "[TRANSFER_TO: Agent_Xxx][STATUS: Yyy] без текста перед ним."
)


@dataclass
class TurnResult:
    """Итог одного хода конвейера."""

    from_agent: AgentName
    response: str
    attempts: int
    marker: Marker | None = None
    gate: GateResult | None = None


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
    ) -> None:
        self._client = client
        self._states = state_manager
        self._gates = gatekeeper or Gatekeeper()
        self._ctx = context or ContextManager()
        self._format_retries = format_retries
        self._max_turns = max_turns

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

        marker: Marker | None = None
        response = ""
        attempts = 0
        max_attempts = 1 + self._format_retries
        reminder = ""
        while attempts < max_attempts:
            attempts += 1
            result = await self._client.chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message + reminder},
                ],
                max_tokens=spec.max_tokens,
                thinking="enabled",
                reasoning_effort=spec.reasoning_effort,
            )
            response = result.content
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
            from_agent=agent, response=response, attempts=attempts, marker=marker
        )
        if marker is None:
            self._record(
                agent,
                "marker_format_failed",
                f"Маркер не выдан за {attempts} попытки; конвейер BLOCKED.",
            )
            return turn

        turn.gate = self._gates.check_turn(agent, marker, response)
        return turn

    async def run(self, task: str) -> PipelineReport:
        """Прогнать конвейер до терминального статуса, BLOCKED или лимита."""
        report = PipelineReport(
            final_status=AgentStatus.IN_PROGRESS,
            stopped_reason="остановлен: исчерпан лимит ходов",
        )
        for _ in range(self._max_turns):
            turn = await self.run_turn(task)
            report.turns.append(turn)

            if turn.marker is None:
                report.final_status = AgentStatus.BLOCKED
                report.stopped_reason = "BLOCKED: модель не выдала валидный маркер"
                report.blocked = True
                self._states.increment_error_loop()
                return report

            assert turn.gate is not None
            if not turn.gate.passed:
                loops = self._states.increment_error_loop()
                self._record(
                    turn.from_agent,
                    "gate_returned",
                    f"Гейт не пройден: {turn.gate.reason}",
                )
                if self._gates.should_block(loops):
                    report.final_status = AgentStatus.BLOCKED
                    report.stopped_reason = (
                        f"BLOCKED: error_loop_count={loops} (предел циклов)"
                    )
                    report.blocked = True
                    self._record(
                        turn.from_agent, "pipeline_blocked", report.stopped_reason
                    )
                    return report
                continue

            marker = turn.marker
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
                report.final_status = marker.status
                report.stopped_reason = f"терминальный статус {marker.status.value}"
                return report
        return report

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
