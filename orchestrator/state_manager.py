"""Менеджер состояния проекта (Этап 2, ROADMAP.md).

Ответственности:
- чтение/запись файла .ai_workforce/project_state.json;
- атомарная запись: сначала временный файл, затем os.replace —
  наполовину записанное состояние невозможно даже при падении процесса;
- ведение history и инкремент/сброс счётчика error_loop_count;
- детектирование повреждённого файла состояния (DoD Этапа 2):
  повреждение не «ломает процесс», а превращается в понятную ошибку
  StateManagerError; load_or_recover дополнительно откладывает битый файл
  и восстанавливает состояние по умолчанию.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from .models import HistoryEvent, ProjectState

logger = logging.getLogger("orchestrator.state_manager")


class StateManagerError(Exception):
    """Файл состояния отсутствует, повреждён или не соответствует схеме."""


def default_state(project_name: str = "clear_template") -> ProjectState:
    """Стартовое состояние мастер-шаблона (стадия INITIALIZATION)."""
    return ProjectState(
        project_name=project_name,
        current_stage="INITIALIZATION",
        active_agent="Agent_Facilitator",
    )


class StateManager:
    """Атомарное чтение/запись и сопровождение файла состояния."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> ProjectState:
        """Прочитать и провалидировать состояние.

        Бросает StateManagerError с понятной причиной — вместо сырых
        json.JSONDecodeError / pydantic.ValidationError наружу.
        """
        if not self._path.exists():
            raise StateManagerError(f"Файл состояния не найден: {self._path}")
        raw = self._path.read_text(encoding="utf-8")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as error:
            raise StateManagerError(
                f"Файл состояния повреждён (невалидный JSON): {self._path}; "
                f"причина: {error.msg} "
                f"(строка {error.lineno}, позиция {error.colno})"
            ) from error
        try:
            return ProjectState.model_validate(data)
        except ValidationError as error:
            raise StateManagerError(
                f"Файл состояния не соответствует схеме ProjectState: "
                f"{self._path}. Причины: {error}"
            ) from error

    def save(self, state: ProjectState) -> None:
        """Атомарно записать состояние (tmp-файл + os.replace)."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp_path.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, self._path)
        logger.info("Состояние атомарно сохранено: %s", self._path)

    def record_event(self, event: str, details: str = "") -> ProjectState:
        """Добавить запись в history и сохранить состояние."""
        state = self.load()
        state.history.append(
            HistoryEvent(
                timestamp=datetime.now().isoformat(timespec="seconds"),
                event=event,
                details=details,
            )
        )
        self.save(state)
        logger.info("Событие зафиксировано: %s", event)
        return state

    def increment_error_loop(self) -> int:
        """Инкремент счётчика неудачных циклов; возвращает новое значение."""
        state = self.load()
        state.error_loop_count += 1
        self.save(state)
        logger.warning("error_loop_count: %s", state.error_loop_count)
        return state.error_loop_count

    def reset_error_loop(self) -> None:
        """Сброс счётчика неудачных циклов после успеха."""
        state = self.load()
        state.error_loop_count = 0
        self.save(state)
        logger.info("error_loop_count сброшен в 0")

    def load_or_recover(
        self, fallback: ProjectState | None = None
    ) -> ProjectState:
        """Загрузить состояние; при повреждении — восстановиться.

        Повреждённый файл не удаляется, а откладывается рядом как
        <имя>.corrupted-<время>.json для разбора. Затем записывается
        и возвращается состояние по умолчанию (или переданный fallback).
        """
        try:
            return self.load()
        except StateManagerError as error:
            logger.warning("Файл состояния недоступен/повреждён: %s", error)
            if self._path.exists():
                stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
                backup = self._path.with_name(
                    f"{self._path.stem}.corrupted-{stamp}{self._path.suffix}"
                )
                os.replace(self._path, backup)
                logger.warning("Повреждённый файл отложен: %s", backup)
            recovered = fallback if fallback is not None else default_state()
            self.save(recovered)
            logger.info("Состояние восстановлено по умолчанию: %s", self._path)
            return recovered
