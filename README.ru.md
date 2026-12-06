# TrueDev Workflow для Antigravity

[English](README.md) | **Русский**

Нативный плагин для Antigravity, который не даёт длинным задачам разработки расползаться: разбивает ТЗ на слайсы и ведёт каждый слайс по шагам с жёсткими гейтами подтверждения на уровне хуков движка. Сделан по мотивам [truedev-codex-workflow](https://github.com/itpartypattaya/truedev-codex-workflow) с полной адаптацией под контракты плагинов и хуков Antigravity.

## Что внутри

| Компонент | Назначение |
| --- | --- |
| Скилл `project-init` | Превращает ТЗ в требования, PRD, архитектуру, план и зависимые слайсы (`docs/plan/slice-NNN-*.md`) |
| Скилл `lifecycle` | Ведёт один слайс через 10 шагов (`CONTEXT_CHECK → SCOPE → PLAN → COMPONENTS → IMPLEMENT → TEST → VERIFY → REVIEW → DOCUMENT → CLOSE`), из них 5 — пользовательские гейты |
| Хуки Antigravity (`hooks.json`) | Fail-closed перехватчики `PreToolUse`, `Stop` и `SessionStart` (`exit 0` + JSON) |
| Python-раннер (`scripts/truedev_workflow.py`) | State-машина на стандартной библиотеке Python: файловые блокировки, проверка `.gitignore`, безопасный `inspect` и контроль целостности через `GIT_INDEX_FILE` + `write-tree` |
| Правила (`rules/AGENTS.md`) | Действуют только в проектах с `.truedev/` или при явном вызове `project-init` / `lifecycle` |

## Ключевые особенности под Antigravity

### Архитектура и fail-closed замок

```mermaid
flowchart LR
    A["Агент Antigravity"] -->|"Вызов инструмента"| H1["Хук PreToolUse"]
    A -->|"Конец хода"| H2["Хук Stop"]
    A -->|"Новая сессия"| H3["Хук SessionStart"]

    H1 -->|"stdin JSON (exit 0 + allow/deny/force_ask)"| R["truedev_workflow.py"]
    H2 -->|"stdin JSON (exit 0 + continue/{})"| R
    H3 -->|"stdin JSON (exit 0 + injectSteps)"| R

    R -->|"Блокировка файла + атомарная запись"| S[".truedev/ (project-init.json, lifecycle.json)"]
    R -->|"Временный GIT_INDEX_FILE + write-tree"| G["Рабочее дерево Git и HEAD"]
```

### Пайплайн и гейты подтверждения

```mermaid
flowchart TD
    subgraph Init["project-init (один раз на ТЗ)"]
        I1["INPUT_VALIDATION"] --> I2["PRD (гейт)"]
        I2 --> I3["ARCHITECTURE (гейт)"]
        I3 --> I4["PLANNING (гейт)"]
        I4 --> I5["DECOMPOSITION (гейт)"]
        I5 --> I6["FINALIZE (гейт)"]
    end

    I6 -->|"docs/plan/slice-NNN-*.md"| L1

    subgraph Slice["lifecycle (на каждый слайс)"]
        L1["CONTEXT_CHECK"] --> L2["SCOPE (гейт)"]
        L2 --> L3["PLAN"]
        L3 --> L4{"Чекпоинт компактизации"}
        L4 -->|"Новая сессия или skip-compact"| L5["COMPONENTS (гейт / skip non-ui)"]
        L5 --> L6["IMPLEMENT"]
        L6 --> L7["TEST"]
        L7 --> L8["VERIFY (гейт)"]
        L8 --> L9["REVIEW (гейт)"]
        L9 --> L10["DOCUMENT"]
        L10 --> L11["CLOSE (гейт)"]
        L11 --> L12["Архив .truedev/archive/"]
    end
```

### Как работает защита гейта и контроль целостности

```mermaid
sequenceDiagram
    participant U as Пользователь
    participant A as Агент Antigravity
    participant H as Хук PreToolUse
    participant R as truedev_workflow.py

    A->>H: edit_file / write_file / mcp_* (при открытом гейте)
    H->>R: Проверка .truedev/, PLUGIN_ROOT и статуса гейта
    R-->>H: Гейт открыт -> exit 0 + {"decision": "deny"}
    H-->>A: Инструмент заблокирован

    A->>U: Показывает отчёт и ждёт явного аппрува
    U-->>A: Подтверждает шаг
    A->>H: run_command: truedev_workflow.py approve --user-confirmed
    H-->>U: decision: "force_ask" (подтверждение в UI)
    U-->>R: Подтверждено
    R->>R: Сверка head_sha + tree_sha (временный GIT_INDEX_FILE)
    R-->>A: Переход к следующему шагу
```

- **Fail-closed контракт (`exit 0` + `{"decision": "deny"}`)**: в Antigravity ненулевой код возврата хука считается ошибкой и пропускает инструмент (*fail-open*). Поэтому при любой ошибке или открытом гейте `PreToolUse` завершается с `exit 0` и явным `deny`.
- **Закрыты векторы обхода**: `PreToolUse` контролирует правки файлов (`edit_file`, `write_file`), команды (`run_command`), субагентов и рой (`invoke_subagent`, `define_subagent`, `send_message`, `post_message`, `swarm`, `run_workflow`), фон и расписания (`manage_task`, `schedule`), MCP (`call_mcp_tool`, `mcp_.*`), генерацию картинок и браузер.
- **Безусловная защита служебных файлов**: прямые правки `.truedev/`, `truedev.project.json`, `PLUGIN_ROOT` и `~/.gemini/config/hooks.json` запрещены на **всех** шагах, а не только при открытом гейте.
- **Multi-workspace и `worktree`**: ищет `.truedev/` по `cwd`, `workspacePaths`, целевому `Path` инструмента и связанным `git worktree`.
- **Чекпоинт после `PLAN`**: выставляет `awaiting_compact = true` и сохраняет `plan_conversation_id`. Снимается либо автоматически в новой (не-субагентской) сессии при первом сообщении пользователя, либо вручную после `/compact` командой `skip-compact --user-confirmed`.
- **Контроль целостности дерева**: при открытии гейта фиксирует `head_sha` и `tree_sha` через временный `GIT_INDEX_FILE` и `git write-tree`; `approve` откажет, если файлы изменились после открытия гейта (если не передан `--accept-changes`).

## Требования

- Antigravity с поддержкой плагинов и хуков
- Git
- Python 3.9+ (только стандартная библиотека, без внешних зависимостей)

## Установка

Склонировать репозиторий и подключить в `~/.gemini/config/plugins/` через junction:

```powershell
git clone https://github.com/itpartypattaya/truedev-agy-workflow.git "$HOME\Documents\truedev-agy-workflow"
New-Item -ItemType Junction -Path "$HOME\.gemini\config\plugins\truedev-agy-workflow" -Target "$HOME\Documents\truedev-agy-workflow"
agy plugin validate "$HOME\.gemini\config\plugins\truedev-agy-workflow" --strict
```

После установки начни новую сессию Antigravity, чтобы подгрузились хуки, скиллы и правила.

## Проверка и тесты

```powershell
python -m unittest discover -s tests -v
agy plugin validate . --strict
```
