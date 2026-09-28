"""Unit-тесты сжатия контекста (Этап 3)."""

from __future__ import annotations

from orchestrator.context_manager import ContextManager
from orchestrator.models import HistoryEvent


def event(n: int) -> HistoryEvent:
    return HistoryEvent(
        timestamp=f"2026-09-28T12:{n:02d}:00",
        event=f"event_{n}",
        details=f"детали события {n}",
    )


class TestCompressHistory:
    def test_empty_history(self):
        assert ContextManager().compress_history([]) == "(история проекта пуста)"

    def test_short_history_kept_full(self):
        events = [event(1), event(2)]
        text = ContextManager().compress_history(events)
        assert "event_1" in text and "event_2" in text
        assert "сжато" not in text

    def test_long_history_collapses_old_events(self):
        events = [event(n) for n in range(30)]
        manager = ContextManager(budget_chars=200, keep_last_events=3)
        text = manager.compress_history(events)
        assert "сжато: опущено 27" in text
        # последние keep_last_events остаются целиком
        assert "event_29" in text and "event_27" in text
        # старые события свёрнуты в сводку
        assert "event_1:" not in text

    def test_overlong_details_truncated_per_event(self):
        long_event = HistoryEvent(
            timestamp="2026-09-28T12:00:00",
            event="huge",
            details="x" * 2000,
        )
        text = ContextManager().compress_history([long_event])
        assert len(text) < 600
        assert text.endswith("…")


class TestBuildUserMessage:
    def test_message_contains_task_and_history(self):
        manager = ContextManager()
        history = manager.compress_history([event(1)])
        message = manager.build_user_message("Сделать счётчик", history)
        assert "АКТУАЛЬНАЯ ЗАДАЧА" in message
        assert "Сделать счётчик" in message
        assert "event_1" in message

    def test_message_respects_budget(self):
        manager = ContextManager(budget_chars=300)
        history = "h" * 5000
        message = manager.build_user_message("задача", history)
        assert len(message) <= 300
        assert "усечён" in message

    def test_brief_becomes_leading_section(self):
        manager = ContextManager()
        history = manager.compress_history([event(1)])
        message = manager.build_user_message(
            "Сделать счётчик", history, brief="# Бриф\nАудитория: врачи"
        )
        assert "ПРОДУКТОВЫЙ БРИФ" in message
        assert "Аудитория: врачи" in message
        assert message.index("ПРОДУКТОВЫЙ БРИФ") < message.index("АКТУАЛЬНАЯ ЗАДАЧА")

    def test_no_brief_no_section(self):
        message = ContextManager().build_user_message("задача", "история")
        assert "ПРОДУКТОВЫЙ БРИФ" not in message

    def test_overlong_brief_truncated_by_budget(self):
        manager = ContextManager(budget_chars=200)
        message = manager.build_user_message("задача", "история", brief="б" * 5000)
        assert len(message) <= 200
        assert "усечён" in message


class TestTruncate:
    def test_short_text_untouched(self):
        assert ContextManager.truncate("коротко", 100) == "коротко"

    def test_long_text_gets_marker(self):
        result = ContextManager.truncate("a" * 500, 100)
        assert len(result) == 100
        assert result.endswith("]")

    def test_zero_limit(self):
        assert ContextManager.truncate("текст", 0) == ""
