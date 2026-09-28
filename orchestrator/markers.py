"""Строгий парсер маркеров передачи эстафеты (Этап 2, ROADMAP.md).

Формат (facilitator.md, п. 2.5):
    [TRANSFER_TO: Agent_Xxx][STATUS: Yyy]

Правила (риски ROADMAP: «модель не выдала маркер или выдала невалидный»):
- маркер обязан стоять в начале сообщения (до него — только пробелы);
- в сообщении допускается ровно одна пара маркеров;
- значения проверяются по реестрам AgentName / AgentStatus из models.py;
- любое нарушение — MarkerError с понятным описанием (для повторного
  запроса модели с напоминанием формата, максимум 2 повтора, затем BLOCKED).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import AgentName, AgentStatus

_MARKER_BODY = (
    r"\[TRANSFER_TO:\s*(?P<agent>[A-Za-z_]+)\s*\]"
    r"\[STATUS:\s*(?P<status>[A-Za-z_]+)\s*\]"
)
_ANYWHERE_RE = re.compile(_MARKER_BODY)
_LEADING_RE = re.compile(rf"^\s*{_MARKER_BODY}")


class MarkerError(Exception):
    """Ответ агента не содержит корректного маркера передачи."""


@dataclass(frozen=True)
class Marker:
    """Распознанный маркер: получатель, статус и исходный текст."""

    transfer_to: AgentName
    status: AgentStatus
    raw: str


def parse_marker(text: str) -> Marker:
    """Распарсить ответ агента и вернуть единственный маркер передачи.

    Бросает MarkerError, если маркер отсутствует, продублирован,
    стоит не в начале сообщения или содержит недопустимое значение.
    """
    if not isinstance(text, str) or not text.strip():
        raise MarkerError("Пустой ответ агента: маркер отсутствует.")

    matches = list(_ANYWHERE_RE.finditer(text))
    if not matches:
        raise MarkerError(
            "Маркер [TRANSFER_TO: ...][STATUS: ...] не найден в ответе."
        )
    if len(matches) > 1:
        raise MarkerError(
            f"Найдено маркеров: {len(matches)} — допустим ровно один."
        )
    if not _LEADING_RE.match(text):
        raise MarkerError(
            "Маркер должен стоять в начале сообщения "
            "(перед ним допускаются только пробельные символы)."
        )

    match = matches[0]
    agent_raw = match.group("agent")
    status_raw = match.group("status")

    try:
        agent = AgentName(agent_raw)
    except ValueError:
        allowed = ", ".join(item.value for item in AgentName)
        raise MarkerError(
            f"Неизвестный агент в маркере: '{agent_raw}'. "
            f"Допустимые значения: {allowed}."
        ) from None

    try:
        status = AgentStatus(status_raw)
    except ValueError:
        allowed = ", ".join(item.value for item in AgentStatus)
        raise MarkerError(
            f"Неизвестный статус в маркере: '{status_raw}'. "
            f"Допустимые значения: {allowed}."
        ) from None

    return Marker(transfer_to=agent, status=status, raw=match.group(0).strip())
