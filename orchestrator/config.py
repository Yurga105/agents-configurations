"""Загрузка конфигурации оркестратора AaaT (Этап 1, ROADMAP.md).

Все настройки читаются из файла .env в корне репозитория.
Секреты хранятся только в .env (исключён из git через .gitignore).
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Корень репозитория = родительская папка пакета orchestrator
REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".env"

PLACEHOLDER_API_KEY = "your_zai_api_key_here"


class ConfigError(Exception):
    """Ошибка конфигурации: обязательные параметры отсутствуют или некорректны."""


class Config:
    """Рабочая конфигурация оркестратора."""

    def __init__(self) -> None:
        load_dotenv(ENV_FILE)
        self.zai_api_key: str = os.getenv("ZAI_API_KEY", "").strip()
        self.zai_base_url: str = (
            os.getenv("ZAI_BASE_URL", "https://api.z.ai/api/paas/v4").strip().rstrip("/")
        )
        self.zai_model: str = os.getenv("ZAI_MODEL", "glm-5.3").strip()
        self.workspace_path: Path = Path(
            os.getenv("WORKSPACE_PATH", str(REPO_ROOT / "workspace"))
        )
        self.pipeline_mode: str = os.getenv("PIPELINE_MODE", "AUTO").strip().upper()
        # Путь к Flutter SDK (Этап 5): папка bin или сам flutter(.bat).
        # Приоритетнее PATH; пусто — искать flutter в PATH.
        self.flutter_path: str = os.getenv("FLUTTER_PATH", "").strip()
        self.log_dir: Path = Path(os.getenv("LOG_DIR", str(REPO_ROOT / "logs")))
        self.request_timeout_seconds: float = float(
            os.getenv("REQUEST_TIMEOUT_SECONDS", "120")
        )
        self.max_retries: int = int(os.getenv("MAX_RETRIES", "3"))

    def validate(self) -> None:
        """Быстрый отказ (fail fast) при некорректной конфигурации."""
        problems: list[str] = []
        if not self.zai_api_key or self.zai_api_key == PLACEHOLDER_API_KEY:
            problems.append("ZAI_API_KEY не задан. Впишите реальный ключ в файл .env.")
        if not self.zai_base_url:
            problems.append("ZAI_BASE_URL пуст.")
        if not self.zai_model:
            problems.append("ZAI_MODEL пуст.")
        if self.pipeline_mode not in {"AUTO", "STEP"}:
            problems.append("PIPELINE_MODE должен быть AUTO или STEP.")
        if self.max_retries < 1:
            problems.append("MAX_RETRIES должен быть >= 1.")
        if problems:
            raise ConfigError("Некорректная конфигурация:\n- " + "\n- ".join(problems))


def load_config() -> Config:
    """Загрузить и провалидировать конфигурацию оркестратора."""
    config = Config()
    config.validate()
    return config
