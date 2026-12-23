# TrueDev Workflow для Antigravity

[English](README.md) | **Русский**

Нативный плагин для Antigravity, который не даёт длинным задачам разработки расползаться: разбивает ТЗ на слайсы и ведёт каждый слайс по шагам с жёсткими гейтами подтверждения на уровне хуков движка. Сделан по мотивам [truedev-codex-workflow](https://github.com/itpartypattaya/truedev-codex-workflow) с полной адаптацией под контракты плагинов и хуков Antigravity.

## Что внутри

| Компонент | Назначение |
| --- | --- |
| Скилл `project-init` | Превращает ТЗ в требования, PRD, архитектуру, план и зависимые слайсы (`docs/plan/slice-NNN-*.md`) |
| Скилл `lifecycle` | Ведёт один слайс через 10 шагов (`CONTEXT_CHECK → SCOPE → PLAN → COMPONENTS → IMPLEMENT → TEST → VERIFY → REVIEW → DOCUMENT → CLOSE`), из них 5 — пользовательские гейты |
| Хуки Antigravity (`hooks.json`) | Fail-closed перехватчик `PreToolUse`, напоминания `Stop` и `SessionStart` (`exit 0` + JSON) |
| Python-раннер (`scripts/truedev_workflow.py`) | State-машина на стандартной библиотеке Python: файловые блокировки, проверка `.gitignore`, безопасный `inspect` и контроль целостности через `GIT_INDEX_FILE` + `write-tree` |
| Правила (`rules/AGENTS.md`) | Действуют только в проектах с `.truedev/` или при явном вызове `project-init` / `lifecycle` |

## Ключевые особенности под Antigravity

### Архитектура и замок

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
        direction LR
        I1["INPUT_VALIDATION"] --> I2["PRD (гейт)"] --> I3["ARCHITECTURE (гейт)"] --> I4["PLANNING (гейт)"] --> I5["DECOMPOSITION (гейт)"] --> I6["FINALIZE (гейт)"]
    end

    subgraph SlicePlan["lifecycle: план и гейты (на слайс)"]
        direction LR
        L1["CONTEXT_CHECK"] --> L2["SCOPE (гейт)"] --> L3["PLAN"] --> L4{"Компакт"} --> L5["COMPONENTS (гейт / skip)"]
    end

    subgraph SliceExec["lifecycle: код, проверка и закрытие"]
        direction LR
        L6["IMPLEMENT"] --> L7["TEST"] --> L8["VERIFY (гейт)"] --> L9["REVIEW (гейт)"] --> L10["DOCUMENT"] --> L11["CLOSE (гейт)"] --> L12["Архив"]
    end

    Init -->|"docs/plan/slice-NNN-*.md"| SlicePlan
    SlicePlan --> SliceExec
```

### Как работает защита гейта и контроль целостности

```mermaid
sequenceDiagram
    participant U as Пользователь
    participant A as Агент Antigravity
    participant H as Хук PreToolUse
    participant R as truedev_workflow.py

    A->>R: gate --step X (работа шага сделана)
    R->>R: Запись head_sha + tree_sha
    A->>H: edit_file / write_file / mcp_* (при открытом гейте)
    H->>R: Проверка .truedev/, PLUGIN_ROOT и статуса гейта
    R-->>H: Гейт открыт -> exit 0 + {"decision": "deny"}
    H-->>A: Инструмент заблокирован

    A->>U: Показывает отчёт и ждёт явного аппрува
    U-->>A: Подтверждает шаг
    A->>H: run_command: truedev_workflow.py approve --step X --user-confirmed
    H-->>U: decision: "force_ask" (подтверждение в UI)
    U-->>R: Подтверждено
    R->>R: Сверка head_sha + tree_sha (временный GIT_INDEX_FILE)
    R-->>A: Переход к следующему шагу
```

- **Сначала работа, потом гейт**: каждый шаг начинается в `in_progress`, файлы можно менять. Команда `gate --step X` говорит, что работа шага сделана: запоминает дерево и запирает правки. `approve` ведёт дальше, `reopen` возвращает шаг в работу. Обе — только с согласия пользователя.
- **Fail-closed контракт (`exit 0` + `{"decision": "deny"}`)**: в Antigravity ненулевой код возврата хука считается ошибкой и пропускает инструмент (*fail-open*). Поэтому при любой ошибке или открытом гейте `PreToolUse` завершается с `exit 0` и явным `deny`. `Stop` и `SessionStart` только напоминают: при сбое они молчат.
- **Какие инструменты видит**: `PreToolUse` контролирует правки файлов (`edit_file`, `write_file`), команды (`run_command`), субагентов и рой (`invoke_subagent`, `define_subagent`, `send_message`, `post_message`, `swarm`, `run_workflow`), фон и расписания (`manage_task`, `schedule`), MCP (`call_mcp_tool`, `mcp_.*`), генерацию картинок и браузер.
- **Решения пользователя подтверждаются в интерфейсе**: `approve`, `reopen`, `skip-compact`, `abandon`, `recover`, любой `--user-confirmed` или `--accept-changes`, а также `skip` с причиной, отличной от `non-ui`, дают `force_ask`. Хук разбирает команду тем же парсером, что и раннер, и признаёт только этот установленный скрипт, вызванный по полному пути без переменных.
- **Защита служебных файлов**: пока процесс активен, прямые правки `.truedev/`, `truedev.project.json`, `PLUGIN_ROOT` и `~/.gemini/config/hooks.json` запрещены на **всех** шагах, а не только при открытом гейте.
- **Проверка файла состояния**: `.truedev/*.json` может приехать из чужого репозитория, поэтому поля проверяются, а свободный текст из них не попадает в системное сообщение. Повреждённый файл запирает правки; `abandon --user-confirmed` убирает его в архив.
- **Multi-workspace и `worktree`**: замок ищет `.truedev/` по `cwd`, `workspacePaths`, целевому `Path` инструмента и связанным `git worktree`, поэтому открытый гейт действует во всех. Команды, `Stop` и `SessionStart` работают только со своим рабочим деревом.
- **Привязка к ветке**: `finish`, `gate`, `approve`, `reopen` и `skip` отказывают на другой ветке, не той, где начат процесс; `recover --user-confirmed` привязывает его к текущей.
- **Чекпоинт после `PLAN`**: выставляет `awaiting_compact = true` и запирает правки. Снимается командой `skip-compact --user-confirmed` после `/compact`. Новая (не-субагентская) сессия снимает его сама, только если Antigravity передал команде `finish --step PLAN` переменную `ANTIGRAVITY_CONVERSATION_ID`; какой случай у вас, написано в выводе этой команды.
- **Контроль целостности дерева**: при открытии гейта фиксирует `head_sha` и `tree_sha` через временный `GIT_INDEX_FILE` и `git write-tree`; `approve` откажет, если файлы изменились после открытия гейта или дерево не удалось проверить (`integrity_ok: null` в `status`), если не передан `--accept-changes`. Игнорируемые файлы не проверяются, а у вложенного репозитория или сабмодуля виден только его коммит. После расчёта в `.git/objects` остаются объекты без ссылок, их потом убирает `git gc`.

### Чего плагин не обещает

Это защита от агента, который отвлёкся, а не песочница. Между гейтами у агента обычный терминал, и до состояния можно добраться окольным путём; при открытом гейте хук видит только то, что ему передал Antigravity. Если хук не запустился или работал дольше 15 секунд, Antigravity пропускает инструмент.

Контракт хуков (запуск из папки плагина через `cmd /c` или `sh -c`; поля `cwd`, `workspacePaths`, `conversationId`, `toolCall.args.CommandLine`) взят из документации, которая поставляется с Antigravity. Тесты отправляют хуку такие данные, но сам Antigravity не запускают. Файловые инструменты узнаются по именам из `matcher` в `hooks.json` и по полям `Path`, `path` и `TargetFile`, рабочая папка вызова — по `Cwd`; в той документации этих имён нет, они не проверены.

## Требования

- Antigravity с поддержкой плагинов и хуков
- Git
- Python 3.9+ (только стандартная библиотека, без внешних зависимостей), доступный как `python` или `python3`
- Проверено на Windows. Хуки пробуют и `python3`, поэтому на macOS и Linux плагин должен работать, но там его ещё никто не проверял
- Путь к плагину из букв, цифр, пробелов и `. _ - + ~`: раннер по пути со скобками, кавычками или `&` хук не узнаёт

## Установка

Склонировать репозиторий и подключить в `~/.gemini/config/plugins/` через junction:

```powershell
git clone https://github.com/itpartypattaya/truedev-agy-workflow.git "$HOME\Documents\truedev-agy-workflow"
New-Item -ItemType Junction -Path "$HOME\.gemini\config\plugins\truedev-agy-workflow" -Target "$HOME\Documents\truedev-agy-workflow"
agy plugin validate "$HOME\.gemini\config\plugins\truedev-agy-workflow" --strict
```

После установки начни новую сессию Antigravity, чтобы подгрузились хуки, скиллы и правила.

## Команды раннера

`<RUNNER>` — полный путь к скрипту буквами, например `C:\Users\<имя>\.gemini\config\plugins\truedev-agy-workflow\scripts\truedev_workflow.py`. Пока процесс активен, хук признаёт раннер только в виде одной простой команды с этим путём в двойных кавычках: без переменных, скобок, конвейеров и одинарных кавычек. `python3` и `py -3` тоже подходят, перед командой можно поставить `--repo "<путь>"`.

```text
python "<RUNNER>" detect
python "<RUNNER>" status
python "<RUNNER>" init --workflow project-init
python "<RUNNER>" init --workflow lifecycle --slice docs/plan/slice-001-example.md
python "<RUNNER>" inspect git-status
python "<RUNNER>" inspect git-diff
python "<RUNNER>" inspect file docs/PRD.md
python "<RUNNER>" finish --step CONTEXT_CHECK
python "<RUNNER>" gate --step SCOPE
python "<RUNNER>" approve --step SCOPE --user-confirmed
python "<RUNNER>" reopen --step SCOPE --user-confirmed
python "<RUNNER>" skip --step COMPONENTS --reason non-ui
python "<RUNNER>" skip-compact --user-confirmed
python "<RUNNER>" recover --user-confirmed
python "<RUNNER>" abandon --workflow lifecycle --user-confirmed
```

## Обновление с 0.1.0

Версия 0.1.0 открывала гейт при входе в шаг, когда документ ещё нельзя было написать. Процесс, оставленный ею на таком гейте, остаётся запертым, а `status` в поле `next_action` подсказывает, как продолжить: если работы шага ещё нет — `reopen --step X --user-confirmed`, сделать её и `gate --step X`; если есть — обычный `approve`.

## Проверка и тесты

```powershell
python -m unittest discover -s tests -v
agy plugin validate . --strict
```
