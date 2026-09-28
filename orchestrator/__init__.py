"""Пакет AaaT Orchestrator.

Автономная ИИ-фабрика разработки (Agents as a Template).
Управляется локальным Python-оркестратором через API Z.ai (модель glm-5.3).

Состав пакета растёт по этапам (.ai_workforce/ROADMAP.md):
    config.py        - настройки из .env                      (Этап 1)
    zai_client.py    - обёртка chat completions API Z.ai      (Этап 1/2)
    models.py        - pydantic-схемы: ProjectState, реестры  (Этап 2)
    markers.py       - строгий парсер [TRANSFER_TO][STATUS]   (Этап 2)
    state_manager.py - атомарные чтение/запись состояния      (Этап 2)
    agent_registry.py     - реестр: агент <-> persona <-> стадия   (Этап 3)
    persona_loader.py     - personas/*.md как системные промпты   (Этап 3)
    context_manager.py    - сжатие истории под лимит контекста    (Этап 3)
    gatekeeper.py         - гейты: handoff, секции, циклы ошибок  (Этап 3)
    pipeline.py           - цикл конвейера субагентов             (Этап 3/4)
    session_log.py        - markdown-протоколы сессий в logs/     (Этап 4)
    cli.py                - канал связи Фасилитатор <-> Product   (Этап 4)
                           Owner: режимы AUTO/STEP, WAITING_USER
    workspace.py          - окружение Flutter и механические      (Этап 5)
                           гейты flutter analyze / flutter test
"""

__version__ = "0.5.0"
