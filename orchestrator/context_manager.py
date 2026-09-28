"""Сжатие контекста для укладки промпта в лимит модели (Этап 3, ROADMAP.md).

Стратегия Этапа 3 — механическое усечение с символольным бюджетом:
- свежие события history попадают в промпт целиком;
- при превышении бюджета старые события сворачиваются в компактную сводку
  («опущено N событий, границы …»), а не выбрасываются молча;
- финальная страховка: truncate() укорачивает любое сообщение до лимита.

Суммаризация истории через саму модель — отдельная задача Этапа 7.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .models import HistoryEvent

logger = logging.getLogger("orchestrator.context_manager")

DEFAULT_CONTEXT_BUDGET_CHARS = 24_000
DEFAULT_KEEP_LAST_EVENTS = 6


@dataclass
class ContextManager:
    """Управление размером промпта конвейера."""

    budget_chars: int = DEFAULT_CONTEXT_BUDGET_CHARS
    keep_last_events: int = DEFAULT_KEEP_LAST_EVENTS
    _omitted_total: int = field(default=0, init=False, repr=False)

    def compress_history(self, events: list[HistoryEvent]) -> str:
        """История проекта в виде компактного текста для промпта.

        Если суммарная длина записей укладывается в бюджет — возвращаются
        все; иначе последние keep_last_events остаются целиком, а более
        старые заменяются сводной строкой.
        """
        if not events:
            return "(история проекта пуста)"

        def render(event: HistoryEvent) -> str:
            details = event.details or ""
            if len(details) > 400:
                details = details[:400] + "…"
            return f"[{event.timestamp}] {event.event}: {details}"

        full = "\n".join(render(event) for event in events)
        if len(full) <= self.budget_chars:
            return full

        kept = events[-self.keep_last_events :]
        kept_text = "\n".join(render(event) for event in kept)
        omitted_count = len(events) - len(kept)
        summary = (
            f"(сжато: опущено {omitted_count} более ранних событий; "
            f"первое опущенное: {events[0].event}, "
            f"последнее опущенное: {events[omitted_count - 1].event})"
        )
        logger.info(
            "История сжата: %s событий -> оставлено %s (%s символов)",
            len(events),
            len(kept),
            len(summary) + len(kept_text),
        )
        return f"{summary}\n{kept_text}"

    def build_user_message(self, task: str, history_text: str) -> str:
        """Пользовательское сообщение: актуальная задача + сжатая история."""
        message = (
            "АКТУАЛЬНАЯ ЗАДАЧА:\n"
            f"{task.strip()}\n\n"
            "ИСТОРИЯ ПРОЕКТА (сжата при необходимости):\n"
            f"{history_text}"
        )
        return self.truncate(message, self.budget_chars)

    @staticmethod
    def truncate(text: str, limit: int) -> str:
        """Жёсткое усечение с явным маркером обрыва."""
        if limit <= 0:
            return ""
        if len(text) <= limit:
            return text
        marker = "\n…[контекст усечён: превышен лимит]"
        return text[: max(limit - len(marker), 0)] + marker
