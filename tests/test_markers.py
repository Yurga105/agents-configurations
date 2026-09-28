"""Unit-тесты парсера маркеров (Этап 2, DoD ROADMAP.md).

Группа «без ложных срабатываний»: посторонние упоминания формата
(в цитатах, в середине текста) маркером не признаются.
"""

from __future__ import annotations

import pytest

from orchestrator.markers import Marker, MarkerError, parse_marker
from orchestrator.models import AgentName, AgentStatus


def test_valid_marker_at_start():
    marker = parse_marker("[TRANSFER_TO: Agent_Coder][STATUS: DONE]\nГотово.")
    assert isinstance(marker, Marker)
    assert marker.transfer_to is AgentName.CODER
    assert marker.status is AgentStatus.DONE
    assert marker.raw == "[TRANSFER_TO: Agent_Coder][STATUS: DONE]"


def test_leading_whitespace_and_newlines_allowed():
    marker = parse_marker("  \n [TRANSFER_TO: Agent_Planner][STATUS: STARTED] текст")
    assert marker.transfer_to is AgentName.PLANNER
    assert marker.status is AgentStatus.STARTED


def test_compact_marker_without_inner_spaces():
    marker = parse_marker("[TRANSFER_TO:Agent_Tester][STATUS:IN_PROGRESS]")
    assert marker.transfer_to is AgentName.TESTER
    assert marker.status is AgentStatus.IN_PROGRESS


def test_all_registry_pairs_accepted():
    for agent in AgentName:
        for status in AgentStatus:
            marker = parse_marker(
                f"[TRANSFER_TO: {agent.value}][STATUS: {status.value}]"
            )
            assert marker.transfer_to is agent
            assert marker.status is status


def test_missing_marker_raises():
    with pytest.raises(MarkerError, match="не найден"):
        parse_marker("Задача выполнена, передаю дальше.")


def test_empty_answer_raises():
    with pytest.raises(MarkerError):
        parse_marker("   \n  ")


def test_duplicate_marker_raises():
    text = (
        "[TRANSFER_TO: Agent_Coder][STATUS: DONE]\n"
        "[TRANSFER_TO: Agent_Tester][STATUS: STARTED]"
    )
    with pytest.raises(MarkerError, match="ровно один"):
        parse_marker(text)


def test_marker_not_at_start_raises():
    with pytest.raises(MarkerError, match="начале сообщения"):
        parse_marker(
            "Итоги работы: всё сделано.\n[TRANSFER_TO: Agent_Coder][STATUS: DONE]"
        )


def test_unknown_agent_raises_with_allowed_list():
    with pytest.raises(MarkerError, match="Agent_Reviewer"):
        parse_marker("[TRANSFER_TO: Agent_Reviewer][STATUS: DONE]")


def test_unknown_status_raises_with_allowed_list():
    with pytest.raises(MarkerError, match="FAILED"):
        parse_marker("[TRANSFER_TO: Agent_Coder][STATUS: FAILED]")


def test_lowercase_status_rejected():
    """Реестр строгий: регистр важен (нет ложных срабатываний)."""
    with pytest.raises(MarkerError, match="Неизвестный статус"):
        parse_marker("[TRANSFER_TO: Agent_Coder][STATUS: done]")


def test_marker_mentioned_inside_code_block_is_not_a_marker():
    """Упоминание формата в цитате — не валидный маркер: ошибка,
    а не ложное распознавание."""
    text = "Пример оформления: `[TRANSFER_TO: Agent_Coder][STATUS: DONE]`"
    with pytest.raises(MarkerError):
        parse_marker(text)


def test_marker_body_in_prose_not_recognized_as_valid():
    with pytest.raises(MarkerError):
        parse_marker(
            "Разбор задачи завершён (см. [TRANSFER_TO: Agent_Coder][STATUS: DONE])."
        )
