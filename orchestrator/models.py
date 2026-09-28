"""Модели данных оркестратора AaaT (Этап 2, ROADMAP.md).

Единственный источник правды о структении состояния проекта — файл
.ai_workforce/project_state.json. Его валидацию выполняет pydantic-схема
ProjectState; изменения владельца Фасилитатора без обновления схемы здесь
проходить перестанут (fail fast вместо тихой порчи данных).
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Stage(str, Enum):
    """Стадии State Machine.

    Мастер-проект (развёртывание фабрики, ROADMAP.md, матрица):
        INITIALIZATION, PIPELINE_READY, USER_LOOP_READY,
        WORKSPACE_LINKED, PILOT, STABLE_FACTORY.
    Целевые приложения (конвейер Фасилитатора):
        PLANNING -> CODING -> TESTING -> DELIVERY.
    """

    INITIALIZATION = "INITIALIZATION"
    PIPELINE_READY = "PIPELINE_READY"
    USER_LOOP_READY = "USER_LOOP_READY"
    WORKSPACE_LINKED = "WORKSPACE_LINKED"
    PILOT = "PILOT"
    STABLE_FACTORY = "STABLE_FACTORY"
    PLANNING = "PLANNING"
    CODING = "CODING"
    TESTING = "TESTING"
    DELIVERY = "DELIVERY"


class AgentName(str, Enum):
    """Системные имена субагентов конвейера (personas/*.md)."""

    FACILITATOR = "Agent_Facilitator"
    PLANNER = "Agent_Planner"
    CODER = "Agent_Coder"
    TESTER = "Agent_Tester"


class AgentStatus(str, Enum):
    """Допустимые значения STATUS в маркерах (facilitator.md, п. 2.5)."""

    STARTED = "STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    WAITING_USER = "WAITING_USER"
    RETURNED = "RETURNED"
    DONE = "DONE"
    BLOCKED = "BLOCKED"
    VERIFIED = "VERIFIED"


class HistoryEvent(BaseModel):
    """Запись в истории проекта (массив history файла состояния)."""

    timestamp: str = Field(min_length=1, description="ISO-отметка времени")
    event: str = Field(min_length=1, description="Код события")
    details: str = Field(default="", description="Человекочитаемое пояснение")


class ProjectState(BaseModel):
    """Схема файла .ai_workforce/project_state.json."""

    project_name: str = Field(min_length=1)
    current_stage: Stage
    active_agent: AgentName
    error_loop_count: int = Field(default=0, ge=0)
    required_resources: list[str] = Field(default_factory=list)
    history: list[HistoryEvent] = Field(default_factory=list)
