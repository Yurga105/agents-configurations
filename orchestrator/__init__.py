"""Пакет AaaT Orchestrator.

Автономная ИИ-фабрика разработки (Agents as a Template).
Управляется локальным Python-оркестратором через API Z.ai (модель glm-5.3).

Состав пакета растёт по этапам (.ai_workforce/ROADMAP.md):
    config.py        - настройки из .env                      (Этап 1)
    zai_client.py    - обёртка chat completions API Z.ai      (Этап 1/2)
    models.py        - pydantic-схемы: ProjectState, реестры  (Этап 2)
    markers.py       - строгий парсер [TRANSFER_TO][STATUS]   (Этап 2)
    state_manager.py - атомарные чтение/запись состояния      (Этап 2)
"""

__version__ = "0.2.0"
