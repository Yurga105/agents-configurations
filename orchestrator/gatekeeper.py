"""Программный Гейткипер конвейера (Этап 3, ROADMAP.md).

Три механические проверки, не зависящие от мнения модели:
1. Handoff-гейт: не-терминальная передача допустима только получателям
   из паспорта агента (субагенты работают только через Фасилитатора);
   терминальный статус (DONE/VERIFIED/WAITING_USER/BLOCKED) возвращает
   эстафету строго Фасилитатору — единой точке связи с Product Owner.
2. Гейт секций: обязательные секции ответа задаются реестром и сообщаются
   агенту заранее (build_format_directive) — проверка детерминированная.
3. Гейт циклов: автостоп при error_loop_count >= 3 (жёсткий стоп с
   эскалацией Пользователю, facilitator.md п. 2.4).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .agent_registry import TERMINAL_STATUSES, get_spec
from .markers import Marker
from .models import AgentName, AgentStatus

logger = logging.getLogger("orchestrator.gatekeeper")

DEFAULT_MAX_ERROR_LOOPS = 3


@dataclass(frozen=True)
class GateResult:
    """Результат гейт-проверки: passed + понятная причина отказа."""

    passed: bool
    reason: str
    missing_sections: tuple[str, ...] = ()


class Gatekeeper:
    """Гейт-проверки передач и ответов агентов."""

    def __init__(self, max_error_loops: int = DEFAULT_MAX_ERROR_LOOPS) -> None:
        self.max_error_loops = max_error_loops

    def check_handoff(
        self, from_agent: AgentName, marker: Marker
    ) -> GateResult:
        """Проверить допустимость передачи по паспорту агента-отправителя."""
        spec = get_spec(from_agent)
        target = marker.transfer_to

        # О-4 пилота (сессия 4): гейт не различал «этап завершён» и «проект
        # завершён» — Планировщик закрыл весь конвейер статусом DONE после
        # готового ТЗ. DONE зарезервирован за Фасилитатором как единой
        # точкой закрытия проекта; субагенты завершают этап передачей
        # [STATUS: IN_PROGRESS] Фасилитатору.
        if (
            marker.status is AgentStatus.DONE
            and from_agent is not AgentName.FACILITATOR
        ):
            return GateResult(
                False,
                f"Статус DONE зарезервирован за Agent_Facilitator "
                f"(финальное закрытие проекта). Агент {from_agent.value} "
                f"завершает свой этап передачей [STATUS: IN_PROGRESS] "
                f"Фасилитатору.",
            )

        if marker.status in TERMINAL_STATUSES:
            if target is AgentName.FACILITATOR:
                return GateResult(True, "Терминальный статус возвращён Фасилитатору.")
            return GateResult(
                False,
                f"Терминальный статус {marker.status.value} обязан возвращаться "
                f"Agent_Facilitator (получено: {target.value}).",
            )

        if target in spec.handoff_targets:
            return GateResult(
                True,
                f"Передача {from_agent.value} -> {target.value} допустима.",
            )
        allowed = ", ".join(sorted(t.value for t in spec.handoff_targets))
        return GateResult(
            False,
            f"Агент {from_agent.value} не может передавать {target.value}. "
            f"Допустимые получатели: {allowed} "
            "(терминальные статусы — только Agent_Facilitator).",
        )

    def check_sections(
        self, agent: AgentName, response: str
    ) -> GateResult:
        """Проверить наличие обязательных секций в ответе агента."""
        spec = get_spec(agent)
        missing = tuple(
            section for section in spec.required_sections if section not in response
        )
        if missing:
            return GateResult(
                False,
                f"Ответ агента {agent.value} не содержит секции: "
                + ", ".join(missing),
                missing_sections=missing,
            )
        return GateResult(True, "Обязательные секции на месте.")

    def check_turn(
        self, from_agent: AgentName, marker: Marker, response: str
    ) -> GateResult:
        """Комплексная проверка хода: handoff + секции ответа."""
        handoff = self.check_handoff(from_agent, marker)
        if not handoff.passed:
            return handoff
        return self.check_sections(from_agent, response)

    def should_block(self, error_loop_count: int) -> bool:
        """Автостоп: счётчик неудачных циклов достиг предела."""
        return error_loop_count >= self.max_error_loops
