"""Markdown-протоколы сессий фабрики (Этап 4, ROADMAP.md).

Каждая сессия конвейера пишется в logs/session_<дата_время>.md:
- заголовок: дата, модель, режим, задача;
- каждый ход: полные промпты (system/user) и ответ модели, маркер,
  вердикт гейта, число попыток — полная трассировка для воспроизведения;
- вопросы Product Owner и его ответы;
- итог сессии.

Запись ведётся дозаписью с немедленным сбросом на диск: протокол
остаётся читаемым даже при аварийном завершении процесса.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("orchestrator.session_log")

#: Лимит записи рассуждений модели в протокол хода (О-3): полный поток
#: наблюдается в терминале через стриминг, протоколу достаточно префикса.
REASONING_LOG_LIMIT = 600


def _short_reasoning(reasoning: str) -> str:
    """Свёрнутые рассуждения: префикс и счётчик, а не полный поток."""
    text = reasoning.strip()
    if len(text) <= REASONING_LOG_LIMIT:
        return text
    return (
        text[:REASONING_LOG_LIMIT]
        + f"\n…[свёрнуто: всего {len(text)} символов; полный поток — терминал]"
    )


def _fence(text: str) -> str:
    """Ограждение код-блока, не конфликтующее с содержимым."""
    return "````" if "```" in text else "```"


class SessionLog:
    """Файл протокола одной сессии конвейера."""

    def __init__(
        self,
        log_dir: Path | str,
        task: str,
        model: str = "",
        mode: str = "AUTO",
        brief: str = "",
    ) -> None:
        self._dir = Path(log_dir)
        self._dir.mkdir(parents=True, exist_ok=True)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self._dir / f"session_{stamp}.md"
        suffix = 1
        while path.exists():
            path = self._dir / f"session_{stamp}_{suffix}.md"
            suffix += 1
        self._path = path
        self._turns = 0

        header = [
            f"# Протокол сессии AaaT — {stamp}",
            f"- Дата: {datetime.now().isoformat(timespec='seconds')}",
            f"- Модель: {model or '—'}",
            f"- Режим: {mode}",
            f"- Задача: {task}",
        ]
        if brief.strip():
            # Проектная схема запуска: бриф фиксируется в шапке протокола,
            # чтобы видение Product Owner было частью документа сессии.
            header += ["", "## Продуктовый бриф (product_brief.md)", brief.strip()]
        self._append("\n".join(header + [""]))
        logger.info("Протокол сессии открыт: %s", self._path)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def turns_logged(self) -> int:
        return self._turns

    def log_turn(
        self,
        from_agent: str,
        messages: list[dict],
        response: str,
        reasoning: str = "",
        marker: str = "",
        gate_reason: str = "",
        attempts: int = 1,
    ) -> None:
        """Зафиксировать ход: промпты, свёрнутые рассуждения, ответ, гейт."""
        self._turns += 1
        lines = [
            f"## Ход {self._turns} — {from_agent}",
            f"- Попыток запроса: {attempts}",
            f"- Маркер: `{marker or '—'}`",
            f"- Гейт: {gate_reason or '—'}",
            "",
        ]
        for message in messages:
            role = message.get("role", "?")
            content = message.get("content", "")
            fence = _fence(content)
            lines += [f"### Промпт [{role}]", fence, content, fence, ""]
        if reasoning.strip():
            lines += [
                "### Рассуждения модели (свёрнуто)",
                _short_reasoning(reasoning),
                "",
            ]
        fence = _fence(response)
        lines += ["### Ответ модели", fence, response, fence, ""]
        self._append("\n".join(lines))

    def log_user_input(
        self, question: str, options: list[str], answer: str
    ) -> None:
        """Зафиксировать вопрос Фасилитатора и ответ Product Owner."""
        lines = ["## Вопрос Product Owner", question, ""]
        if options:
            lines += ["Варианты:"] + [f"- {option}" for option in options] + [""]
        lines += [f"**Ответ:** {answer}", ""]
        self._append("\n".join(lines))

    def log_event(self, event: str, details: str = "") -> None:
        """Зафиксировать служебное событие сессии."""
        self._append(f"## Событие: {event}\n{details}\n")

    def finalize(
        self,
        final_status: str,
        reason: str,
        turns: int = 0,
        user_answers: int = 0,
    ) -> None:
        """Итоговая секция протокола."""
        self._append(
            "\n".join(
                [
                    "## Итог сессии",
                    f"- Финальный статус: {final_status}",
                    f"- Причина: {reason}",
                    f"- Ходов конвейера: {turns}",
                    f"- Ответов Product Owner: {user_answers}",
                    "",
                ]
            )
        )
        logger.info(
            "Протокол сессии закрыт: %s (ходов: %s)", self._path, turns
        )

    def _append(self, text: str) -> None:
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n")
