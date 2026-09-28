# agents-configurations

Мастер-шаблон автономной ИИ-фабрики разработки (концепция **AaaT** — Agents as a Template): локальный Python-оркестратор управляет конвейером субагентов (Фасилитатор → Планировщик → Кодер → Тестер) через API Z.ai (модель glm-5.3) и производит офлайн Flutter-приложения на локальных JSON-данных.

## Быстрый старт

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env   # заполните ZAI_API_KEY и FLUTTER_PATH
.venv\Scripts\python.exe -m pytest -q          # самопроверка фабрики
.venv\Scripts\python.exe -m orchestrator.cli --task "Ваша идея" --mode AUTO
```

## Структура репозитория

| Путь | Назначение |
|---|---|
| `orchestrator/` | Ядро: конфигурация, клиент API, конвейер, гейты, CLI |
| `.ai_workforce/` | Персоны агентов, Конституция (CONVENTIONS.md), ROADMAP, состояние проекта |
| `workspace/` | Целевой Flutter-проект (создаётся фабрикой; вне git) |
| `logs/` | Markdown-протоколы сессий (вне git) |
| `tests/` | Unit- и интеграционные тесты (pytest) |
| `docs/` | Документация, включая пользовательскую E2E-инструкцию |

## Документация

- 📋 **[docs/E2E_GUIDE.md](docs/E2E_GUIDE.md)** — полная пользовательская инструкция: как запустить фабрику для разработки приложения (настройки, примеры промптов, FAQ).
- 🗺️ [.ai_workforce/ROADMAP.md](.ai_workforce/ROADMAP.md) — план развёртывания фабрики по этапам.
- 📜 [.ai_workforce/CONVENTIONS.md](.ai_workforce/CONVENTIONS.md) — Конституция фабрики: правила кодинга для всех агентов.

## Ключевые принципы

- **Качество не зависит от мнения модели**: механические гейты `flutter analyze` / `flutter test` проверяют каждый ответ Кодера и вердикт Тестера.
- **Полная трассировка**: каждый промпт и ответ фиксируется в `logs/session_<дата>.md`.
- **Автостопы**: 3 неудачных цикла подряд → BLOCKED; лимит шагов сессии → LIMIT.
- **Безопасность**: секреты только в `.env` (вне git).
