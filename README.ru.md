# TrueDev Workflow для Antigravity

[English](README.md) | **Русский**

Плагин для Antigravity, который не даёт агенту убежать вперёд вас. Он разбивает ТЗ на небольшие слайсы и ведёт каждый по фиксированным шагам. В ключевых точках агент обязан остановиться: пока вы не подтвердите шаг, хуки плагина отклоняют его правки и команды. Сделан по мотивам [truedev-codex-workflow](https://github.com/itpartypattaya/truedev-codex-workflow), под плагины и хуки Antigravity.

## Быстрый старт

```powershell
agy plugin install https://github.com/itpartypattaya/truedev-agy-workflow
```

Откройте новую сессию Antigravity в своём Git-репозитории, добавьте `.truedev/` в `.gitignore` и попросите обычными словами:

> Используй скилл project-init для SPEC.md.

> Используй скилл lifecycle для docs/plan/slice-001-example.md.

Агент дойдёт до первого гейта, покажет сделанное и будет ждать. Ответьте «подтверждаю SCOPE» или скажите, что поменять. После этого Antigravity попросит подтвердить команду `approve`: этот клик и есть ваша подпись.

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
- **Решения пользователя подтверждаются в интерфейсе** (кроме запусков без окна, где отключены все вопросы, см. ниже): `approve`, `reopen`, `skip-compact`, `abandon`, `recover`, любой `--user-confirmed` или `--accept-changes`, а также `skip` с причиной, отличной от `non-ui`, дают `force_ask`. Хук разбирает команду тем же парсером, что и раннер, и признаёт только этот установленный скрипт, вызванный по полному пути без переменных.
- **Решению нужно ваше слово**: пока открыт гейт или чекпоинт, эти команды отклоняются, если после его открытия вы ничего не написали в разговор и не ответили на вопрос агента. Субагент решать не может никогда. Время хук берёт из журнала разговора Antigravity (`transcriptPath`); если прочитать его не удалось, он, как обычно, просит подтверждение.
- **Защита служебных файлов**: пока процесс активен, прямые правки `.truedev/`, `truedev.project.json`, `PLUGIN_ROOT` и `~/.gemini/config/hooks.json` запрещены на **всех** шагах, а не только при открытом гейте.
- **Проверка файла состояния**: `.truedev/*.json` может приехать из чужого репозитория, поэтому поля проверяются, а свободный текст из них не попадает в системное сообщение. Повреждённый файл запирает правки; `abandon --user-confirmed` убирает его в архив.
- **Multi-workspace и `worktree`**: замок ищет `.truedev/` по `cwd`, `workspacePaths`, целевому `Path` инструмента и связанным `git worktree`, поэтому открытый гейт действует во всех. Если открыта папка с несколькими репозиториями, вызов, который не называет ни один из них, отклоняется, пока в одном из них открыт гейт. Команды, `Stop` и `SessionStart` работают только со своим рабочим деревом.
- **Привязка к ветке**: `finish`, `gate`, `approve`, `reopen` и `skip` отказывают на другой ветке, не той, где начат процесс; `recover --user-confirmed` привязывает его к текущей. Rebase этой же ветки, вставший на конфликте, чужой веткой не считается: `status` советует `git rebase --continue` или `--abort`, а `recover` ждёт конца rebase. При открытом гейте хук не даст агенту выполнить эти команды Git, поэтому закончите rebase сами, в своём терминале. Изменённые файлы `recover` не принимает: если они отличаются от снимка открытого гейта, `approve` по-прежнему требует `--accept-changes`.
- **Чекпоинт после `PLAN`**: выставляет `awaiting_compact = true` и запирает правки. Снимается командой `skip-compact --user-confirmed` после `/compact`. Новая (не-субагентская) сессия снимает его сама, только если Antigravity передал команде `finish --step PLAN` переменную `ANTIGRAVITY_CONVERSATION_ID`; какой случай у вас, написано в выводе этой команды. Снимает его хук `SessionStart`: если в новой сессии чекпоинт всё ещё открыт, значит, хук не сработал, и выход — `skip-compact`.
- **Контроль целостности дерева**: при открытии гейта фиксирует `head_sha` и `tree_sha` через временный `GIT_INDEX_FILE` и `git write-tree`; `approve` откажет, если файлы изменились после открытия гейта или дерево не удалось проверить (`integrity_ok: null` в `status`), если не передан `--accept-changes`. Отказ и `status` называют изменившиеся файлы, до 20 штук; полный список даёт `status --all-changes`. Если сдвинулся только HEAD, а файлы те же, так и будет написано. Игнорируемые файлы не проверяются, а у вложенного репозитория или сабмодуля виден только его коммит: если файлы в нём изменены, до открытия гейта или после, проверка отвечает «не проверено» и называет его, а `approve` требует `--accept-changes`. В сабмодуле не проверяются игнорируемые файлы и файлы с пометкой `assume-unchanged` или `skip-worktree`. После расчёта в `.git/objects` остаются объекты без ссылок, их потом убирает `git gc`.

### Чего плагин не обещает

Это защита от агента, который отвлёкся, а не песочница. Между гейтами у агента обычный терминал, и до состояния можно добраться окольным путём; при открытом гейте хук видит только то, что ему передал Antigravity. Если хук не запустился или работал дольше 15 секунд, Antigravity пропускает инструмент.

Раннер не видит, загрузил ли Antigravity хуки, и `status` прямо пишет об этом в поле `enforcement`. Без хуков правку при открытом гейте никто не отклонит; раннер всё равно держит порядок шагов, а `approve` заметит изменившиеся файлы. Проверить просто: при открытом гейте попросите агента поправить любой файл, в отказе должно быть слово `TrueDev`.

Если в Antigravity открыт сам сабмодуль, хук не видит гейт, открытый во внешнем репозитории, и правку пропустит.

`inspect git-diff` и `inspect file` не печатают файлы, где обычно лежат секреты, например `.env`, `*.pem`, `credentials.json` или `secrets/`: они называют файл и скрывают содержимое, в том числе если в диффе он переименован. Шаблоны вроде `.env.example` показываются. Проверка идёт по имени и касается только команд `inspect`: через `read_file` агент такой файл по-прежнему откроет.

Хук видит вызовы по одному. Если агент отправит `gate` или `finish --step PLAN` одной пачкой с правкой, правка может пройти раньше, чем встанет замок; скиллы велят выполнять команды раннера по одной. Работу над собственным исходным кодом плагин охранять не может: свою папку он защищает от правок.

**Где вас не спросят.** Запуск без окна `agy -p` с `--dangerously-skip-permissions` или `"toolPermission": "always-proceed"` выполняет `approve --user-confirmed` без вопроса, хотя хук его требует. Открытый гейт и там блокирует правки и команды, а подтвердить его в том же ходе, где он открыт, агент не может: хук отказывает, пока вы после этого что-нибудь не напишете. Но смысла сообщения он не понимает: если вы попросите переделать, а агент всё равно подтвердит, остановил бы его только вопрос. Десктопное приложение показывает вопрос и в режиме «Турбо»: обычные команды там идут без вопросов, а решения о гейте — нет.

### Что проверено вживую

Версии с 0.2.0 по 0.3.0 прогнали внутри Antigravity CLI 1.6.4 на Windows, на моделях Gemini:

- слайс от начала до архива, со снятием чекпоинта новой сессией, и `project-init` до второго гейта;
- при открытом гейте отклонены запись и правка файлов, команды, смена ветки, запуск субагента и прямая правка `.truedev/`; чтение разрешено;
- подтверждение `approve`: «Deny» оставляет гейт закрытым, варианта «разрешать всегда» нет;
- напоминание `Stop` на чужой ветке и работа хуков внутри субагента;
- гейт, видимый из родительской папки, и `recover` с последующим `approve` при изменённых файлах (отклонено);
- с `always-proceed`: `approve` в том же ходе, где открыт гейт (отклонён), и после следующего сообщения (выполнен).

Изменения после 0.3.0 прогнали в том же CLI на одноразовых репозиториях:

- `init` с несуществующим слайсом (отклонён), запись и команда при открытом гейте (отклонены), `approve` в том же ходе, где открыт гейт (отклонён);
- файлы изменены без ведома агента: `status` и `approve` назвали их, `inspect` скрыл содержимое `.env`;
- изменение только внутри сабмодуля: `approve` отказал с «не проверено» и прошёл с `--accept-changes`;
- rebase, вставший на конфликте: верный совет, отказ `recover`, без напоминания `Stop`; после `git rebase --continue` работа продолжилась;
- чекпоинт после `PLAN` не дал записать файл и снялся новой сессией.

В десктопном приложении 2.43.1 на Windows, версии 0.2.1 и 0.3.0:

- при открытом гейте отклонены запись и правка файла, команда и запуск субагента; чтение разрешено;
- если вопросы включены, на `approve` приложение показывает пояснение плагина и только разовое «да»; без ответа оно ждёт, отказ оставляет гейт закрытым;
- в режиме «Турбо» на версии 0.3.0: `approve` в том же ходе, где открыт гейт, отклонён; после сообщения или ответа на вопрос агента приложение всё равно показало подтверждение и ждало его.

Вживую не проверены: изменения после 0.3.0 в десктопном приложении, IDE, macOS и Linux, MCP и браузер при открытом гейте. Модульные тесты отправляют хуку записанные формы данных, сам Antigravity они не запускают.

## Требования

- Antigravity с поддержкой плагинов и хуков
- Git
- Python 3.9+ (только стандартная библиотека, без внешних зависимостей), доступный как `python` или `python3`
- Проверено на Windows. Хуки пробуют и `python3`, поэтому на macOS и Linux плагин должен работать, но там его ещё никто не проверял
- Пути без служебных символов оболочки (`$`, `%`, `!`, `;`, `{`, обратный апостроф) — и к плагину, и в аргументах раннера: такую команду хук отклонит

## Установка и обновление

```powershell
agy plugin install https://github.com/itpartypattaya/truedev-agy-workflow
```

Эта же команда обновляет плагин: она заменяет установленную копию. После неё начните новую сессию Antigravity, чтобы подгрузились хуки, скиллы и правила. Проверить — `agy plugin list`, удалить — `agy plugin uninstall truedev-agy-workflow`.

Для работы над самим плагином склонируйте репозиторий и подключите папку через junction:

```powershell
git clone https://github.com/itpartypattaya/truedev-agy-workflow.git "$HOME\Documents\truedev-agy-workflow"
New-Item -ItemType Junction -Path "$HOME\.gemini\config\plugins\truedev-agy-workflow" -Target "$HOME\Documents\truedev-agy-workflow"
```

## Команды раннера

`<RUNNER>` — полный путь к скрипту буквами, например `C:\Users\<имя>\.gemini\config\plugins\truedev-agy-workflow\scripts\truedev_workflow.py`. Пока процесс активен, хук признаёт раннер только в виде одной простой команды с этим путём в двойных кавычках: без переменных, скобок, конвейеров и одинарных кавычек. `python3` и `py -3` тоже подходят, перед командой можно поставить `--repo "<путь>"`.

```text
python "<RUNNER>" detect
python "<RUNNER>" status
python "<RUNNER>" status --all-changes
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

Версия 0.1.0 открывала гейт при входе в шаг, когда документ ещё нельзя было написать. Процесс, оставленный ею на таком гейте, остаётся запертым, а `status` в поле `next_action` подсказывает, как продолжить: если работы шага ещё нет — `reopen --step X --user-confirmed`, сделать её и `gate --step X`; если есть — обычный `approve`. Все изменения — в [CHANGELOG](CHANGELOG.md).

## Проверка и тесты

```powershell
python -m unittest discover -s tests -v
agy plugin validate . --strict
```

## Лицензия

[MIT](LICENSE).
