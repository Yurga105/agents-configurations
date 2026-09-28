"""Реестр субагентов конвейера (Этап 3, ROADMAP.md).

Единая точка правды о соответствии:
    имя агента <-> persona-файл <-> стадия конвейера,
а также параметры, необходимые конвейеру:
    обязательные секции ответа (гейт), допустимые получатели эстафеты,
    reasoning_effort/max_tokens для glm-5.3 (выводы Этапа 1:
    координация — low, планирование — max, код/анализ — high).

Схема конвейера (ROADMAP): Фасилитатор -> Планировщик -> (гейт) ->
Кодер -> (гейт) -> Тестер -> (гейт) -> Фасилитатор -> Product Owner.
Субагенты передают эстафету только через Фасилитатора.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import REPO_ROOT
from .models import AgentName, AgentStatus

PERSONAS_DIR = REPO_ROOT / ".ai_workforce" / "personas"

#: Статусы, завершающие прогон конвейера (эстафета возвращается
#: Фасилитатору как единственной точке связи с Product Owner).
TERMINAL_STATUSES = frozenset(
    {
        AgentStatus.DONE,
        AgentStatus.VERIFIED,
        AgentStatus.WAITING_USER,
        AgentStatus.BLOCKED,
    }
)


class AgentRegistryError(Exception):
    """Агент отсутствует в реестре конвейера."""


@dataclass(frozen=True)
class AgentSpec:
    """Паспорт агента конвейера."""

    agent: AgentName
    persona_filename: str
    pipeline_stage: str
    required_sections: tuple[str, ...]
    handoff_targets: frozenset[AgentName]
    reasoning_effort: str
    max_tokens: int

    @property
    def persona_path(self) -> Path:
        return PERSONAS_DIR / self.persona_filename


_REGISTRY: dict[AgentName, AgentSpec] = {
    AgentName.FACILITATOR: AgentSpec(
        agent=AgentName.FACILITATOR,
        persona_filename="facilitator.md",
        pipeline_stage="COORDINATION",
        required_sections=("## РЕЗЮМЕ", "## ПЕРЕДАЧА"),
        handoff_targets=frozenset(
            {AgentName.PLANNER, AgentName.CODER, AgentName.TESTER}
        ),
        reasoning_effort="low",
        max_tokens=2048,
    ),
    AgentName.PLANNER: AgentSpec(
        agent=AgentName.PLANNER,
        persona_filename="planner.md",
        pipeline_stage="PLANNING",
        required_sections=("## ФИЧИ", "## СХЕМА_ДАННЫХ", "## АРХИТЕКТУРА", "## ШАГИ"),
        handoff_targets=frozenset({AgentName.FACILITATOR}),
        # И-2 пилота: reasoning_effort="max" при max_tokens=8192 оставлял
        # пустой content (весь бюджет уходил на рассуждения glm-5.3).
        reasoning_effort="high",
        max_tokens=16384,
    ),
    AgentName.CODER: AgentSpec(
        agent=AgentName.CODER,
        persona_filename="coder.md",
        pipeline_stage="CODING",
        required_sections=("## ФАЙЛЫ", "## КОД"),
        handoff_targets=frozenset({AgentName.FACILITATOR}),
        reasoning_effort="high",
        max_tokens=16384,
    ),
    AgentName.TESTER: AgentSpec(
        agent=AgentName.TESTER,
        persona_filename="tester.md",
        pipeline_stage="TESTING",
        required_sections=("## ВЕРДИКТ", "## ТЕСТЫ"),
        handoff_targets=frozenset({AgentName.FACILITATOR}),
        reasoning_effort="high",
        max_tokens=8192,
    ),
}


def get_spec(agent: AgentName | str) -> AgentSpec:
    """Спецификация агента. Бросает AgentRegistryError, если не найден.

    Строка также допустима и прогоняется через строгий resolve_agent —
    неизвестное имя даёт понятную ошибку со списком допустимых значений.
    """
    key = resolve_agent(agent) if isinstance(agent, str) else agent
    try:
        return _REGISTRY[key]
    except KeyError:
        raise AgentRegistryError(
            f"Агент отсутствует в реестре конвейера: {key.value}"
        ) from None


def resolve_agent(name: str) -> AgentName:
    """Строгое разрешение имени агента (отклоняет неизвестные имена)."""
    try:
        return AgentName(name)
    except ValueError:
        allowed = ", ".join(item.value for item in _REGISTRY)
        raise AgentRegistryError(
            f"Неизвестный агент: '{name}'. Допустимые значения: {allowed}."
        ) from None


def all_specs() -> tuple[AgentSpec, ...]:
    """Все спецификации реестра (порядок фиксирован словарём)."""
    return tuple(_REGISTRY.values())


def build_format_directive(spec: AgentSpec) -> str:
    """Инструкция формата ответа: маркер + обязательные секции.

    Добавляется к системному промпту, чтобы гейт-проверка секций была
    детерминированной: агент знает список секций заранее.
    """
    sections = "\n".join(f"- {name}" for name in spec.required_sections)
    targets = ", ".join(target.value for target in spec.handoff_targets)
    statuses = ", ".join(status.value for status in AgentStatus)
    done_note = ""
    if spec.agent is not AgentName.FACILITATOR:
        # О-4 пилота: субагенты закрывали проект статусом DONE.
        done_note = (
            "   ВАЖНО: статус DONE зарезервирован за Фасилитатором\n"
            "   (финальное закрытие всего проекта). Свой этап завершайте\n"
            "   передачей [STATUS: IN_PROGRESS] Фасилитатору — маркер с\n"
            "   DONE гейт вернёт вам задачу.\n"
        )
    return (
        "\n\n--- ФОРМАТ ОТВЕТА (СТРОГО) ---\n"
        "1) Самая первая строка ответа — маркер передачи эстафеты:\n"
        "   [TRANSFER_TO: <имя_агента>][STATUS: <статус>]\n"
        f"   Допустимые получатели для вас: {targets} либо "
        f"Agent_Facilitator при завершающем статусе.\n"
        f"   Допустимые статусы: {statuses}.\n"
        f"{done_note}"
        "2) Далее — обязательные секции (заголовки без изменений):\n"
        f"{sections}\n"
        "3) Нарушение формата ведёт к автоматическому возврату задачи."
    )
