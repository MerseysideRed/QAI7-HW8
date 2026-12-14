# QA Design: мультиагентная система в OpenCode

Домашнее задание к занятию 8 «Архитектура AI Agents и Multi Agent QA». Это доработка задания к занятию 7 ([QAI07/homework-02-qa-design-agent](https://github.com/MerseysideRed/QAI07/tree/main/homework-02-qa-design-agent)): единая инструкция агента `qa-design` разделена на четыре агента в OpenCode, к ним подключены Skills из того задания и интеграции с Confluence, Jira и Qase.

> **Статус: заготовка.** Агенты, конфигурация OpenCode и интеграции готовы, но подключений к настоящим Confluence, Jira и Qase пока нет, и боевой запуск не выполнялся. Детерминированная часть (MCP-серверы, State, Quality Gates, публикация, отчёт) проверена автотестами и [демо-прогоном на тестовом стенде](examples/demo-run/). Для боевого запуска нужны только доступы и токены, см. раздел «Запуск».

## Агенты

| Агент | Файл | Режим | Отвечает за | Skill | Внешняя система |
|---|---|---|---|---|---|
| QA Orchestrator | [`qa-orchestrator.md`](.opencode/agents/qa-orchestrator.md) | primary | маршрут запуска, State, Quality Gates, решения человека, отчёт | - | нет доступа |
| Requirement Reviewer | [`requirement-reviewer.md`](.opencode/agents/requirement-reviewer.md) | subagent | снимок требований и ревью | `requirement-review` | Confluence: чтение |
| Task Designer | [`task-designer.md`](.opencode/agents/task-designer.md) | subagent | задачи для Jira и их публикация | `task-design` | Jira: метаданные, план, создание |
| Test Designer | [`test-designer.md`](.opencode/agents/test-designer.md) | subagent | тестовая модель и её публикация в Qase | `test-design` | Qase: структура, план, создание |

## Как это работает

```mermaid
flowchart TD
    U([Task Prompt]) --> O[QA Orchestrator]
    O -->|handoff| R[Requirement Reviewer]
    R -->|confluence_snapshot_page| C[(Confluence)]
    R --> A1[00 снимок, 01 ревью]
    A1 --> G1{QG1}
    G1 -->|"fail: исправление, не более 2 раз"| R
    G1 -->|pass| P((параллельно))
    P -->|handoff| T[Task Designer]
    P -->|handoff| S[Test Designer]
    T --> A2[02 задачи]
    S --> A3[03 тест-модель]
    A2 --> G2{QG2-QG4}
    A3 --> G2
    G2 -->|"fail: исправление автору"| P
    G2 -->|pass| REP[05 отчёт и план публикации]
    REP --> H{Решение человека}
    H -->|approve| PJ[Task Designer: jira_publish_tasks]
    H -->|approve| PQ[Test Designer: qase_publish_test_model]
    PJ --> J[(Jira)]
    PQ --> Q[(Qase)]
    PJ --> L1[06 журнал Jira]
    PQ --> L2[07 журнал Qase]
    L1 --> F[05 итоговый отчёт с ключами Jira и ID Qase]
    L2 --> F
```

Последовательность одного запуска:

```mermaid
sequenceDiagram
    actor H as Человек
    participant O as Orchestrator
    participant R as Requirement Reviewer
    participant T as Task Designer
    participant S as Test Designer
    participant X as Скрипты (State, QG, отчёт)
    H->>O: Task Prompt
    O->>X: run_state.py init
    O->>R: handoff requirement_review/create
    R->>R: confluence_snapshot_page, Skill requirement-review, самопроверка
    R-->>O: result done
    O->>X: validate_artifacts.py --stage review (QG1)
    par проектирование
        O->>T: handoff task_design/create
        T->>T: jira_get_project_meta, Skill task-design, самопроверка
        T-->>O: result done
    and
        O->>S: handoff test_design/create
        S->>S: qase_get_project_meta, Skill test-design, самопроверка
        S-->>O: result done
    end
    O->>X: validate_artifacts.py --stage all (QG2-QG4), build_report.py
    par план публикации
        O->>T: handoff publish_jira/plan_publication
    and
        O->>S: handoff publish_qase/plan_publication
    end
    O->>H: итог, вопросы к требованиям, план публикации
    H-->>O: approve, имя
    O->>X: run_state.py decide --type publication
    par публикация
        O->>T: handoff publish_jira/publish
        T->>H: OpenCode: разрешить jira_publish_tasks?
        T-->>O: result: ключи Jira
    and
        O->>S: handoff publish_qase/publish
        S->>H: OpenCode: разрешить qase_publish_test_model?
        S-->>O: result: ID Qase
    end
    O->>X: run_state.py finish, build_report.py
    O-->>H: путь к отчёту, статус, вопросы
```

## Что изменилось по сравнению с заданием к занятию 7

| Инструкция `qa-design` (занятие 7) | Где теперь |
|---|---|
| Role, Responsibility, Scope | разделены: оркестратор отвечает за маршрут, каждый субагент - за свой этап |
| Workflow 1. Preflight | оркестратор; каталог и State создаёт `scripts/run_state.py` |
| Workflow 2. Retrieval | `requirement-reviewer`; снимок пишет инструмент `confluence_snapshot_page`, а не модель |
| Workflow 3. Requirement review | `requirement-reviewer` |
| Workflow 4, 6. Quality Gates | оркестратор; субагенты дополнительно проверяют себя тем же скриптом с `--no-write` |
| Workflow 5. Task design и Test design | `task-designer` и `test-designer`, запускаются параллельно и не могут читать результаты друг друга |
| Workflow 7. Final report | `scripts/build_report.py`: числа, ключи и ID берутся из файлов |
| Workflow 8. Publication | решение человека - оркестратор; запись - субагенты через инструменты публикации, которые проверяют условия кодом |
| Tools | права разделены по агентам (таблица ниже) |
| Constraints | общие - в [`AGENTS.md`](AGENTS.md), частные - в агентах, жёсткие - в `permission` и в коде инструментов |
| Failure Behaviour, Escalation | у оркестратора - для запуска в целом, у субагентов - для своего этапа |
| Skills `requirement-review`, `task-design`, `test-design` | без изменений, версии 1.0.0 |

Новое: State запуска, контракт поручений между агентами, MCP-сервер для трёх систем, план публикации, журналы публикации, идемпотентность, обработка частичного сбоя, автотесты.

## Почему агентов именно четыре

По лекции разделять систему на агентов стоит, когда частям нужны разные права, разные контексты или независимая проверка. Здесь есть все три причины:

- **Права.** Каждый субагент видит только свою внешнюю систему, оркестратор - ни одной. Ошибка или неверная инструкция в одном агенте не дотянется до чужой системы.
- **Контекст.** `requirement-reviewer` читает источник целиком. Проектировщики получают проверенное ревью и читают снимок точечно. Оркестратор не загружает артефакты, а работает с выводом проверок и короткими ответами `result:`.
- **Независимость.** `task-designer` и `test-designer` работают параллельно и не видят результатов друг друга: это закреплено запретом `read` на чужой артефакт. Поэтому расхождения в покрытии, найденные QG4, - это действительно независимая сверка.

Цена мультиагентности - больше вызовов модели и межагентный контракт. Контракт описан в [`contracts/ARTIFACT-CONTRACTS.md`](contracts/ARTIFACT-CONTRACTS.md), а State хранится в файле, поэтому запуск можно продолжить с точки остановки.

## Права агентов (Least Privilege)

| Действие | Orchestrator | Requirement Reviewer | Task Designer | Test Designer |
|---|---|---|---|---|
| Вызов субагентов (`task`) | только эти три | нет | нет | нет |
| Shell | `run_state.py`, `validate_artifacts.py`, `build_report.py` | `validate_artifacts.py ... --no-write` | `validate_artifacts.py ... --no-write` | `validate_artifacts.py ... --no-write` |
| Запись файлов | нет (только через скрипты) | `01-requirement-review.json` | `02-task-design.json` | `03-test-design.json` |
| Чтение | всё | всё | всё, кроме `03` и `07` | всё, кроме `02` и `06` |
| Skills | нет | `requirement-review` | `task-design` | `test-design` |
| Confluence | нет | `confluence_snapshot_page` | нет | нет |
| Jira | нет | нет | `get_project_meta`, `plan_publication`; `publish_tasks` с подтверждением | нет |
| Qase | нет | нет | нет | `get_project_meta`, `plan_publication`; `publish_test_model` с подтверждением |
| Web | нет | нет | нет | нет |

Права заданы во frontmatter агентов, общий запрет на инструменты внешних систем - в [`opencode.json`](opencode.json).

## Интеграции

Для Confluence, Jira и Qase написан один MCP-сервер [`integrations/qa_mcp_server.py`](integrations/qa_mcp_server.py) на стандартной библиотеке Python. В `opencode.json` он подключён три раза, по разу на систему, поэтому инструменты получают префиксы `confluence_*`, `jira_*`, `qase_*` и права выдаются по префиксу. Внутри сервер обращается к REST API: Confluence `api/v2/pages`, Jira `rest/api/3`, Qase `v1`.

Почему не готовые MCP-серверы Atlassian и Qase: у них десятки инструментов, включая изменение и удаление. Здесь у сервера есть только операции, нужные процессу, и правила, которые нельзя оставлять модели:

- снимок страницы пишет код, поэтому текст требований не пересказывается моделью;
- задачи и кейсы создаются из файла артефакта, а не из аргументов, которые сформировала модель;
- публикация отклоняется, если Gate не пройден, артефакт изменён после проверки или нет решения человека;
- временные ошибки (429, 5xx, таймаут) повторяются с паузой, постоянные (400, 401, 403, 404) - нет;
- перед каждой попыткой создания объект ищется по меткам запуска, поэтому повтор после потерянного ответа не создаёт дубль;
- при частичном сбое созданное не удаляется, журнал фиксирует состояние, повторный вызов продолжает с места сбоя.

Подробности: раздел 3 [контрактов](contracts/ARTIFACT-CONTRACTS.md).

## Состав

| Путь | Что это |
|---|---|
| [`AGENTS.md`](AGENTS.md) | общие правила проекта для всех агентов |
| [`opencode.json`](opencode.json) | конфигурация OpenCode: агент по умолчанию, MCP-серверы, общие запреты |
| [`.opencode/agents/`](.opencode/agents/) | четыре агента |
| [`.opencode/skills/`](.opencode/skills/) | Skills из задания к занятию 7 со схемами результатов |
| [`integrations/`](integrations/) | MCP-сервер и проверка доступа к системам |
| [`scripts/run_state.py`](scripts/run_state.py) | State запуска: этапы, попытки, решения человека, итоговый статус |
| [`scripts/validate_artifacts.py`](scripts/validate_artifacts.py) | Quality Gates QG1-QG4 |
| [`scripts/build_report.py`](scripts/build_report.py) | итоговый отчёт из артефактов, State и журналов |
| [`contracts/ARTIFACT-CONTRACTS.md`](contracts/ARTIFACT-CONTRACTS.md) | контракты артефактов, поручений и инструментов |
| [`examples/demo-confluence-page.md`](examples/demo-confluence-page.md) | демо-требования для страницы Confluence |
| [`examples/demo-run/`](examples/demo-run/) | демо-прогон на тестовом стенде |
| [`tests/`](tests/) | автотесты и демо-прогон на фейковых Confluence, Jira и Qase |
| [`artifacts/`](artifacts/) | результаты боевых запусков (пока пусто) |

## Проектные решения по темам лекции

| Тема | Как применено |
|---|---|
| Agent Runtime | OpenCode. Цикл Reason - Select - Act - Observe - Update выполняет каждый агент; следующий шаг оркестратора зависит от вывода проверки и ответа субагента |
| Planner, Executor, Critic, Orchestrator | Orchestrator - оркестратор и планировщик; субагенты - исполнители; Critic - детерминированный `validate_artifacts.py` и самопроверка внутри Skills |
| Skill ≠ Tool | Skills задают методику и внешние системы не вызывают; инструменты MCP выполняют действия и методики не содержат |
| AGENTS.md и SKILL.md | общие правила вынесены в `AGENTS.md`, роли - в файлы агентов, методики - в Skills |
| Context и State | Context субагента - поручение и нужные артефакты. State - `run-state.json`, его меняет только скрипт; по нему запуск продолжается после остановки |
| Memory | долговременной памяти нет: всё нужное хранится в артефактах запуска, требования каждый раз читаются из источника |
| Tool Calling: Read и Write | инструменты чтения разрешены без подтверждения, инструменты записи - с `ask`. Для записи есть план, который показывается человеку до решения |
| MCP и REST API | собственный MCP-сервер поверх REST API: стандартный интерфейс для OpenCode и полный контроль над операциями |
| Ошибки инструментов | классификация, повтор только временных ошибок с растущей паузой и учётом `Retry-After`, понятная агенту ошибка с признаком `retryable` |
| Idempotency | журнал публикации и поиск по меткам запуска перед каждой попыткой создания |
| Partial Failure | ветки Jira и Qase независимы; созданное не удаляется; статусы `partial` в журнале и `PARTIAL` у запуска; повтор продолжает с места сбоя |
| Human-in-the-Loop | решение по вердикту `fail`, по Gate после двух исправлений, по блокирующим проблемам метаданных и перед публикацией. Перед записью человек видит план; решение записывается в State с именем и временем |
| Итоговые статусы | `SUCCESS`, `PARTIAL`, `FAILED`, `REQUIRES_HUMAN_DECISION`, `CANCELLED`; `run_state.py` не даёт поставить `SUCCESS`, если факты его не подтверждают |

## Запуск

### 1. Окружение

- OpenCode с подключённой моделью, которая поддерживает вызов инструментов. Конфигурация написана в формате OpenCode 1; OpenCode 2 читает этот формат без миграции.
- `python3` 3.9 или новее. MCP-серверу внешние пакеты не нужны.
- Для Quality Gates: `pip3 install jsonschema`.

### 2. Внешние системы

1. Atlassian Cloud (подойдёт бесплатный план) с Confluence и Jira.
2. В Confluence создать страницу с текстом из [`examples/demo-confluence-page.md`](examples/demo-confluence-page.md) и скопировать её ссылку.
3. В Jira создать проект, в котором есть типы Epic, Story и Task (например, шаблон Scrum).
4. В Qase создать проект.
5. Создать токены: Atlassian API token и Qase API token.

### 3. Токены и проверка доступа

```bash
git clone https://github.com/MerseysideRed/QAI7-HW8.git && cd QAI7-HW8
cp .env.example .env        # заполнить
set -a; source .env; set +a
python3 integrations/check_connections.py --page "<ссылка на страницу>" --jira <KEY> --qase <CODE>
```

Скрипт только читает данные. Он показывает, видны ли страница и проекты, и сообщает, есть ли в Jira обязательные поля, которые агент не заполняет. Файл `.env` в репозиторий не попадает.

### 4. Запуск агентов

OpenCode нужно запускать из корня репозитория: там лежат `opencode.json`, `AGENTS.md` и `.opencode/`.

```bash
opencode
```

Агент по умолчанию - `qa-orchestrator`. Task Prompt:

```
requirements_source: <ссылка на страницу Confluence>
run_id: run-01
jira_project: <KEY>
qase_project: <CODE>
publish: after_approval
```

Чего ожидать:

1. Оркестратор создаёт `artifacts/run-01/` и State, затем по очереди вызывает субагентов. Работу субагентов видно в их дочерних сессиях.
2. После проверок он показывает итог, вопросы к требованиям и план публикации и спрашивает, публиковать ли и кто подтверждает.
3. При согласии OpenCode отдельно запросит разрешение на вызов `jira_publish_tasks` и `qase_publish_test_model`.
4. В конце оркестратор даёт путь к `05-final-report.md` со ссылками на созданные задачи и кейсы.

С `publish: no` запуск заканчивается после проверок и отчёта, во внешние системы ничего не пишется.

Если запуск прервался, повторите тот же Task Prompt с тем же `run_id`: оркестратор продолжит с первого незавершённого этапа, а публикация - с места сбоя.

## Проверка без внешних систем

```bash
python3 -m unittest discover -s tests -v
```

Тесты поднимают фейковые Confluence, Jira и Qase и работают с MCP-сервером по протоколу, как OpenCode. Проверяются:

- снимок страницы, преобразование разметки Confluence, ошибки (пустая страница, нет страницы, недопустимый `run_id`);
- QG1 замечает расхождение между ревью и снимком источника;
- публикация не выполняется без решения человека, при изменённом после проверки артефакте и при несовпадении метаданных проекта;
- потерянный ответ после создания задачи или кейса не приводит к дублю, повторная публикация ничего не создаёт;
- частичный сбой: остальные задачи создаются, повтор досоздаёт только недостающее;
- связи Blocks создаются в правильном направлении, сьют с тем же названием используется повторно;
- State не даёт поставить `SUCCESS` без решения о публикации, отчёт содержит ключи Jira и ID Qase.

LLM-агенты в тестах не запускаются: проверяется детерминированная часть, через которую агенты получают данные и пишут во внешние системы.

## Результаты

Боевого запуска пока не было: подключений к Confluence, Jira и Qase нет.

[`examples/demo-run/`](examples/demo-run/) - прогон на тестовом стенде: MCP-серверы, State, Quality Gates, публикация с журналами и итоговый отчёт работают по-настоящему, внешние системы фейковые, а результаты агентов подставлены из образца. Что именно подставлено, описано в README этой папки. Повторить прогон: `python3 tests/demo_run.py`.

Результаты боевых запусков будут появляться в [`artifacts/<run_id>/`](artifacts/).
