"""Загрузчик personas-файлов (Этап 3, ROADMAP.md).

Файлы .ai_workforce/personas/*.md используются как системные промпты
субагентов. При загрузке выполняется проверка целостности: файл обязан
существовать, быть непустым и содержать строку «Системное имя: Agent_Xxx»,
совпадающую с реестром — защита от перепутанных или подменённых файлов.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .models import AgentName

logger = logging.getLogger("orchestrator.persona_loader")

_SYSTEM_NAME_RE = re.compile(r"Системное имя:\s*(?P<name>Agent_[A-Za-z]+)")


class PersonaLoaderError(Exception):
    """Persona-файл отсутствует, пуст или не проходит проверку имени."""


@dataclass(frozen=True)
class Persona:
    """Загруженная персона: системный промпт целиком."""

    agent: AgentName
    display_name: str
    system_prompt: str

    @property
    def short(self) -> str:
        return f"{self.display_name} ({self.agent.value})"


def load_persona(persona_path: Path | str) -> Persona:
    """Прочитать persona-файл (.md) и вернуть Persona для системного промпта.

    Бросает PersonaLoaderError с понятной причиной при любой проблеме.
    """
    path = Path(persona_path)
    if not path.exists():
        raise PersonaLoaderError(f"Persona-файл не найден: {path}")

    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise PersonaLoaderError(f"Persona-файл пуст: {path}")

    match = _SYSTEM_NAME_RE.search(text)
    if match is None:
        raise PersonaLoaderError(
            f"В persona-файле нет строки 'Системное имя: Agent_...': {path}"
        )
    declared = match.group("name")
    try:
        agent = AgentName(declared)
    except ValueError:
        raise PersonaLoaderError(
            f"Persona-файл объявляет неизвестного агента '{declared}': {path}"
        ) from None

    first_line = text.splitlines()[0].lstrip("# ").strip()
    persona = Persona(agent=agent, display_name=first_line, system_prompt=text)
    logger.info("Персона загружена: %s", persona.short)
    return persona
