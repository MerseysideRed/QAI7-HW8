# Контракты взаимодействия

Агенты обмениваются файлами и короткими сообщениями, а не историей диалога. Ниже три вида контрактов: артефакты (что лежит в каталоге запуска), поручения между агентами и инструменты внешних систем.

## 1. Артефакты

| Артефакт | Producer | Consumer | Schema | Version |
|---|---|---|---|---|
| `run-state.json` | `scripts/run_state.py` (команды оркестратора) | оркестратор, отчёт, проверка успеха | `stages`, `decisions`, `events`, `status` | - |
| `00-source-requirements.md` | инструмент `confluence_snapshot_page` | `requirement-reviewer`; точечно `task-designer`, `test-designer` | Markdown: шапка с системой, ID, названием, версией и URL страницы, затем текст | - |
| `00-source-meta.json` | инструмент `confluence_snapshot_page` | `requirement-reviewer`, QG1, отчёт | `page_id`, `title`, `version`, `url`, `snapshot_sha256`, `pages[]` | - |
| `01-requirement-review.json` | `requirement-reviewer` (Skill `requirement-review`) | QG1, `task-designer`, `test-designer`, инструменты публикации, отчёт | `.opencode/skills/requirement-review/schema/output.schema.json` | 1.0.0 |
| `02-task-design.json` | `task-designer` (Skill `task-design`) | QG2, QG4, `jira_publish_tasks`, отчёт | `.opencode/skills/task-design/schema/output.schema.json` | 1.0.0 |
| `03-test-design.json` | `test-designer` (Skill `test-design`) | QG3, QG4, `qase_publish_test_model`, отчёт | `.opencode/skills/test-design/schema/output.schema.json` | 1.0.0 |
| `04-quality-gates.json` | `scripts/validate_artifacts.py` | оркестратор, инструменты публикации, отчёт | `overall`, `downstream_allowed`, `gates[].checks[]`, `artifact_sha256` | - |
| `05-final-report.md` | `scripts/build_report.py` | человек | разделы 1-10, см. скрипт | - |
| `06-jira-publication.json` | инструмент `jira_publish_tasks` | оркестратор, повторная публикация, отчёт | `items{local_id: key, status, error}`, `links[]`, `status`, `approved_by` | - |
| `07-qase-publication.json` | инструмент `qase_publish_test_model` | оркестратор, повторная публикация, отчёт | `suites{}`, `items{local_id: id, status, error}`, `status`, `approved_by` | - |

Правило владения: каждый файл пишет только его Producer. Это закреплено правами `edit` в инструкциях агентов: субагент может записать только свой JSON, оркестратор не может записать ничего, кроме как через скрипты.

### Validation

`scripts/validate_artifacts.py` проверяет JSON Schema, затем правила, которые схемой не выражаются.

- **QG1 requirement-review:** ссылки проблем на требования; статус требования выводится из критичности проблем; счётчики и вердикт совпадают с содержимым; снимок существует; `run_id` совпадает с каталогом; `source` совпадает с `00-source-meta.json` (модель не исказила ID, название и версию страницы).
- **QG2 task-design:** построен на ревью того же запуска; нет ссылок на заблокированные требования; каждое допущенное требование покрыто или исключено с причиной; покрытие подтверждается содержимым задач; проблемы `major` перенесены; зависимости без циклов.
- **QG3 test-design:** построен на ревью того же запуска; покрытие считается по фактическим кейсам; для покрытого требования есть позитивный кейс, а негативный и граничный есть или обоснованно неприменимы; кейс `needs_clarification` ссылается на проблему.
- **QG4 cross-check:** единый `run_id`; расхождения покрытия между задачами и тестами выводятся как предупреждения.

Для каждого артефакта, прошедшего свой Gate, в `04-quality-gates.json` записывается `sha256`. Инструменты публикации сверяют его с текущим файлом: артефакт, изменённый после проверки, не публикуется.

### Versioning

- `contract_version` меняется при изменении структуры: мажорная версия - несовместимое изменение, минорная - новое необязательное поле.
- `skill_version` меняется при изменении методики и записывается в каждый артефакт.
- Версия инструкции агента записана в его файле и попадает в отчёт.
- Consumer не работает с неизвестной мажорной версией контракта.

## 2. Поручения между агентами (`qa-handoff/1.0`)

Оркестратор вызывает субагента инструментом `task`. Субагент получает только текст поручения: переписка оркестратора ему не видна.

Поручение:

```yaml
handoff:
  contract: qa-handoff/1.0
  run_id: <run_id>
  run_dir: artifacts/<run_id>
  stage: requirement_review | task_design | test_design | publish_jira | publish_qase
  mode: create | fix | plan_publication | publish
  inputs: [файлы, которые нужно прочитать]
  params: {requirements_source | project | project_conventions}
  fix_checks: [непройденные проверки дословно]   # только для mode: fix
```

Ответ субагента (последнее сообщение):

```yaml
result:
  contract: qa-handoff/1.0
  agent: <имя субагента>
  stage: <этап>
  mode: <режим>
  status: done | failed | needs_human
  artifacts: [созданные или изменённые файлы]
  self_check: pass | "fail: <проверки>"
  summary: "<одна строка с числами>"
  notes: [не более 5 строк]
```

| Отправитель | Получатель | stage / mode | Входы | Результат |
|---|---|---|---|---|
| оркестратор | `requirement-reviewer` | `requirement_review` / `create`, `fix` | `requirements_source` | `00-*`, `01-requirement-review.json` |
| оркестратор | `task-designer` | `task_design` / `create`, `fix` | `01`, `00` | `02-task-design.json` |
| оркестратор | `test-designer` | `test_design` / `create`, `fix` | `01`, `00` | `03-test-design.json` |
| оркестратор | `task-designer` | `publish_jira` / `plan_publication`, `publish` | `02`, `04`, `run-state.json` | план или `06-jira-publication.json` |
| оркестратор | `test-designer` | `publish_qase` / `plan_publication`, `publish` | `03`, `04`, `run-state.json` | план или `07-qase-publication.json` |

`status` субагента - сигнал, а не факт. Оркестратор принимает решение по выводу `validate_artifacts.py` и журналам публикации.

## 3. Инструменты внешних систем

Инструменты предоставляет MCP-сервер `integrations/qa_mcp_server.py`, по одному процессу на систему. В OpenCode имя инструмента получает префикс сервера.

| Инструмент | Тип | Агент | Что делает |
|---|---|---|---|
| `confluence_snapshot_page` | Read | `requirement-reviewer` | читает страницу (и указанные связанные), пишет `00-*` |
| `jira_get_project_meta` | Read | `task-designer` | типы задач, иерархия, обязательные поля, приоритеты, типы связей |
| `jira_plan_publication` | Read | `task-designer` | проверяет готовность к публикации, показывает, что будет создано |
| `jira_publish_tasks` | Write, `ask` | `task-designer` | создаёт задачи и связи `Blocks`, ведёт журнал `06` |
| `qase_get_project_meta` | Read | `test-designer` | проект и структура сьютов |
| `qase_plan_publication` | Read | `test-designer` | проверяет готовность к публикации, показывает, что будет создано |
| `qase_publish_test_model` | Write, `ask` | `test-designer` | создаёт сьюты и кейсы, ведёт журнал `07` |

Операций изменения и удаления в инструментах нет.

### Ошибки инструментов

Инструмент возвращает `isError: true` и JSON `{error, message, retryable, http_status?, details?}`.

| `error` | Причина | Повтор |
|---|---|---|
| `network`, `unavailable`, `rate_limit` | таймаут, 5xx, 429 | инструмент уже повторил до 3 раз с растущей паузой и учётом `Retry-After` |
| `validation` | 400, 422, неверные параметры | нет: нужно исправить вход |
| `auth` | 401, 403 | нет: проверить токен и права |
| `not_found` | 404 | нет |
| `config` | не задана переменная окружения | нет |
| `precondition` | Gate не пройден, артефакт изменён после проверки, нет решения человека, метаданные проекта не подходят | нет: эскалация |
| `empty_source` | страница без текста | нет |

### Идемпотентность публикации

- Журнал `06`/`07` обновляется после каждого объекта. Повторный вызов пропускает то, что уже записано в журнале.
- Каждый объект получает метки запуска: в Jira `qa-run-<run_id>` и `qa-<local_id>`, в Qase теги `qa-run-<run_id>` и `<local_id>`.
- Запись не повторяется вслепую. Перед каждой попыткой создания инструмент ищет объект по меткам: если ответ на создание потерялся (таймаут, 5xx), повторная попытка найдёт созданный объект и не сделает дубль.
- При частичном сбое созданное не удаляется: статус журнала `partial`, повторный вызов продолжает с места сбоя.

### Защита публикации (выполняется кодом)

Публикация отклоняется с `error: precondition`, если:

1. QG1 или Gate публикуемого артефакта не пройден в последнем `04-quality-gates.json`;
2. `sha256` артефакта не совпадает с записанным при проверке;
3. в `run-state.json` нет решения человека `publication: approve`;
4. метаданные проекта Jira не позволяют создать задачу по артефакту (нет типа, обязательное поле без значения, неверная иерархия, нет приоритета).

## 4. Error Handling

| Ситуация | Действие |
|---|---|
| Входного артефакта нет | субагент не начинает работу, `status: failed` |
| Артефакт не проходит Gate | оркестратор возвращает его автору с `fix_checks` (не более двух раз), затем эскалация |
| Версия контракта не поддерживается | не начинать работу, сообщить оркестратору |
| `downstream_allowed: false` | этапы проектирования не запускаются |
| Публикация `partial` | созданное сохраняется, повтор продолжает с места сбоя, итог запуска `PARTIAL` до успешного повтора |
