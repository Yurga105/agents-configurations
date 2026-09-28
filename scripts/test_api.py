"""Смоук-тест Этапа 1 (ROADMAP.md): проверка связности с API Z.ai.

Запуск (из корня репозитория):
    .venv\\Scripts\\python.exe scripts\\test_api.py

DoD Этапа 1: тестовый запрос к API возвращает ответ модели.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Корень репозитория в sys.path, чтобы импортировать пакет orchestrator
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator.config import ConfigError, load_config
from orchestrator.zai_client import ChatResult, ZaiClient, ZaiClientError

EXPECTED = "AaaT pipeline online"


def main() -> int:
    # 1. Проверка конфигурации (.env)
    try:
        config = load_config()
    except ConfigError as error:
        print(f"[CONFIG ERROR] {error}")
        print("Исправьте файл .env в корне репозитория и повторите запуск.")
        return 2

    print(f"Endpoint: {config.zai_base_url}/chat/completions")
    print(f"Model:    {config.zai_model}")
    print("Отправка тестового запроса...")

    # 2. Тестовый запрос к модели
    client = ZaiClient(config)
    messages = [
        {
            "role": "system",
            "content": (
                "You are a connectivity probe. "
                "Answer strictly with the requested phrase."
            ),
        },
        {"role": "user", "content": f"Reply with exactly this phrase: {EXPECTED}"},
    ]
    # glm-5.3 всегда «думает» (thinking.type=enabled, отключение запрещено):
    # берём минимальный уровень reasoning_effort="low" и лимит 512 токенов
    # с запасом на reasoning + видимый ответ.
    try:
        result: ChatResult = client.chat_sync(
            messages,
            max_tokens=512,
            thinking="enabled",
            reasoning_effort="low",
        )
    except ZaiClientError as error:
        print(f"[API ERROR] {error}")
        return 1

    # 3. Вердикт (формат фабрики)
    print("[OK] Ответ модели:")
    print(result.content)
    print(
        f"Токены: prompt={result.prompt_tokens}, "
        f"completion={result.completion_tokens}, total={result.total_tokens}; "
        f"finish_reason={result.finish_reason}"
    )
    if EXPECTED.lower() in result.content.lower():
        print("[STATUS: VERIFIED] DoD Этапа 1 выполнен: API отвечает.")
        return 0
    print("[WARN] Модель ответила неожиданным текстом — проверьте ZAI_MODEL в .env.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
