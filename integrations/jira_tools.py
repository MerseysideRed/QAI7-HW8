"""Jira: чтение метаданных проекта, план и публикация задач строго по артефакту 02-task-design.json.

Разрешённые операции: чтение проекта, поиск, создание задачи, создание связи. Изменения и удаления нет.
"""
from __future__ import annotations

from common import (ToolError, atlassian_site, basic_auth, check_publication_preconditions, create_idempotent, env,
                    http_json, label_safe, now_iso, read_json, run_dir, write_json)

ARTIFACT = "02-task-design.json"
LEDGER = "06-jira-publication.json"
STANDARD_FIELDS = {"summary", "issuetype", "project", "reporter", "description", "labels", "parent", "priority"}
FATAL_KINDS = {"auth", "config", "rate_limit", "unavailable", "network"}


def _base():
    return env("JIRA_BASE_URL", default=atlassian_site()).rstrip("/")


def _headers():
    return {"Authorization": basic_auth(env("ATLASSIAN_EMAIL"), env("ATLASSIAN_API_TOKEN"))}


def _get(path, params=None):
    return http_json("GET", _base() + path, headers=_headers(), params=params)


# ---------- метаданные ----------

def _list(data, *keys):
    for key in keys:
        if isinstance(data.get(key), list):
            return data[key]
    return []


def get_project_meta(project):
    proj = _get(f"/rest/api/3/project/{project}")
    types_raw = _list(_get(f"/rest/api/3/issue/createmeta/{project}/issuetypes"), "issueTypes", "values")
    if not types_raw:
        types_raw = proj.get("issueTypes", [])
    issue_types = []
    for t in types_raw:
        fields = _list(_get(f"/rest/api/3/issue/createmeta/{project}/issuetypes/{t['id']}"), "fields", "values")
        required = [
            {"field_id": f.get("fieldId") or f.get("key"), "name": f.get("name")}
            for f in fields
            if f.get("required") and not f.get("hasDefaultValue")
            and (f.get("fieldId") or f.get("key")) not in STANDARD_FIELDS
        ]
        issue_types.append({
            "id": str(t["id"]), "name": t["name"], "subtask": bool(t.get("subtask")),
            "hierarchy_level": t.get("hierarchyLevel", -1 if t.get("subtask") else 0),
            "required_fields_without_default": required,
        })
    try:
        priorities = [p["name"] for p in _list(_get("/rest/api/3/priority/search", {"maxResults": 100}), "values")]
    except ToolError:
        priorities = [p["name"] for p in http_json("GET", _base() + "/rest/api/3/priority", headers=_headers())]
    link_types = [lt["name"] for lt in _get("/rest/api/3/issueLinkType").get("issueLinkTypes", [])]
    return {
        "project": {"key": proj.get("key", project), "name": proj.get("name"), "id": str(proj.get("id", "")),
                    "style": proj.get("style")},
        "issue_types": issue_types,
        "priorities": priorities,
        "link_types": link_types,
    }


# ---------- построение задач ----------

def _labels(run_id, local_id):
    return ["qa-design-agent", f"qa-run-{label_safe(run_id)}", f"qa-{label_safe(local_id)}"]


def _find_issue(project, run_id, local_id):
    run_label, local_label = _labels(run_id, local_id)[1:]
    jql = f'project = "{project}" AND labels = "{run_label}" AND labels = "{local_label}" ORDER BY created ASC'
    data = _get("/rest/api/3/search/jql", {"jql": jql, "fields": "summary,labels", "maxResults": 5})
    issues = data.get("issues") or []
    return {"key": issues[0]["key"], "id": str(issues[0].get("id", ""))} if issues else None


def _text(t):
    return {"type": "text", "text": t}


def _paragraphs(text):
    return [{"type": "paragraph", "content": [_text(line)]} for line in str(text).split("\n") if line.strip()]


def _bullets(items):
    return {"type": "bulletList", "content": [
        {"type": "listItem", "content": [{"type": "paragraph", "content": [_text(i)]}]} for i in items if i.strip()]}


def _heading(t):
    return {"type": "heading", "attrs": {"level": 3}, "content": [_text(t)]}


def build_description(task, review, run_id, source):
    reqs = {r["id"]: r for r in review["requirements"]}
    issues = {i["id"]: i for i in review["issues"]}
    content = _paragraphs(task["description"])
    if task["acceptance_criteria"]:
        content += [_heading("Критерии приёмки"), _bullets(task["acceptance_criteria"])]
    if task["open_issue_ids"]:
        content += [_heading("Открытые вопросы к требованиям"), _bullets(
            [f"{i} ({issues[i]['severity']}): {issues[i]['question']}" if i in issues else i for i in task["open_issue_ids"]])]
    if task["assumptions"]:
        content += [_heading("Допущения"), _bullets(task["assumptions"])]
    if task["requirement_ids"]:
        content += [_heading("Трассировка"), _bullets(
            [f"{r}: {reqs[r]['statement']} ({reqs[r]['source_ref']})" if r in reqs else r for r in task["requirement_ids"]])]
    footer = f"Создано QA Design Agent. Запуск {run_id}, локальный ID {task['id']}."
    if source:
        footer += f" Источник: {source.get('title')} (Confluence, версия {source.get('version')}) {source.get('url', '')}".rstrip()
    content += _paragraphs(footer)
    return {"type": "doc", "version": 1, "content": content}


def _ordered(tasks):
    """Родители раньше дочерних задач, порядок артефакта сохраняется."""
    by_id, done, out = {t["id"]: t for t in tasks}, set(), []

    def visit(t, path=()):
        if t["id"] in done or t["id"] in path:
            return
        if t["parent_id"] in by_id:
            visit(by_id[t["parent_id"]], path + (t["id"],))
        done.add(t["id"])
        out.append(t)

    for t in tasks:
        visit(t)
    return out


def _load(run_id):
    rdir = run_dir(run_id)
    design = read_json(rdir / ARTIFACT)
    review = read_json(rdir / "01-requirement-review.json")
    meta_path = rdir / "00-source-meta.json"
    source = read_json(meta_path) if meta_path.is_file() else review.get("source")
    return rdir, design, review, source


def _check_against_meta(design, meta):
    problems = []
    types = {t["name"].lower(): t for t in meta["issue_types"]}
    tasks = {t["id"]: t for t in design["tasks"]}
    for t in design["tasks"]:
        it = types.get(t["issue_type"].lower())
        if not it:
            problems.append(f"{t['id']}: в проекте нет типа задачи '{t['issue_type']}' (есть: {', '.join(x['name'] for x in meta['issue_types'])})")
            continue
        for f in it["required_fields_without_default"]:
            problems.append(f"{t['id']}: тип '{it['name']}' требует поле '{f['name']}' ({f['field_id']}), которого нет в артефакте")
        if t["priority"] and t["priority"] not in meta["priorities"]:
            problems.append(f"{t['id']}: приоритета '{t['priority']}' нет в проекте")
        parent = tasks.get(t["parent_id"]) if t["parent_id"] else None
        if parent:
            pt = types.get(parent["issue_type"].lower())
            if pt and pt["hierarchy_level"] != it["hierarchy_level"] + 1:
                problems.append(f"{t['id']}: '{it['name']}' не может быть дочерним для '{pt['name']}' по иерархии проекта")
    if any(t["depends_on"] for t in design["tasks"]) and "Blocks" not in meta["link_types"]:
        problems.append("в Jira нет типа связи 'Blocks', а в артефакте есть зависимости depends_on")
    return problems


def plan_publication(run_id):
    rdir, design, review, _ = _load(run_id)
    project = design["target"]["project"]
    pre, approval = check_publication_preconditions(rdir, ARTIFACT, "QG2")
    blocking = [p for p in pre if "решения человека" not in p]
    meta = get_project_meta(project)
    blocking += _check_against_meta(design, meta)
    ledger = read_json(rdir / LEDGER) if (rdir / LEDGER).is_file() else {"items": {}}
    items = []
    for t in _ordered(design["tasks"]):
        done = ledger["items"].get(t["id"], {})
        if done.get("key"):
            action = f"уже в журнале: {done['key']}"
        else:
            found = _find_issue(project, run_id, t["id"])
            action = f"уже есть в Jira: {found['key']}" if found else "будет создана"
        items.append({"local_id": t["id"], "issue_type": t["issue_type"], "summary": t["summary"],
                      "parent": t["parent_id"], "depends_on": t["depends_on"], "action": action})
    return {
        "ready": not blocking,
        "blocking_problems": blocking,
        "human_approval": f"есть: {approval['by']}, {approval['at']}" if approval else "ещё нет (нужна до публикации)",
        "project": meta["project"],
        "items": items,
        "links_planned": sum(len(t["depends_on"]) for t in design["tasks"]),
    }


# ---------- публикация ----------

def _issue_links(key):
    fields = _get(f"/rest/api/3/issue/{key}", {"fields": "issuelinks"}).get("fields", {})
    return fields.get("issuelinks", [])


def _blocks_link(dependent_key, blocker_key):
    """Ищет связь Blocks между задачами. Возвращает 'ok', 'reversed' или None."""
    for link in _issue_links(dependent_key):
        if (link.get("type") or {}).get("name") != "Blocks":
            continue
        if (link.get("inwardIssue") or {}).get("key") == blocker_key:
            return "ok"          # у зависимой задачи: "is blocked by <blocker>"
        if (link.get("outwardIssue") or {}).get("key") == blocker_key:
            return "reversed"    # у зависимой задачи: "blocks <blocker>"
    return None


def publish_tasks(run_id):
    rdir, design, review, source = _load(run_id)
    pre, approval = check_publication_preconditions(rdir, ARTIFACT, "QG2")
    if pre:
        raise ToolError("precondition", "Публикация в Jira не выполнена: " + "; ".join(pre), details=pre)
    project = design["target"]["project"]
    meta = get_project_meta(project)
    problems = _check_against_meta(design, meta)
    if problems:
        raise ToolError("precondition", "Метаданные проекта не позволяют создать задачи по артефакту. Нужна эскалация.",
                        details=problems)

    types = {t["name"].lower(): t["id"] for t in meta["issue_types"]}
    base = _base()
    ledger_path = rdir / LEDGER
    ledger = read_json(ledger_path) if ledger_path.is_file() else {
        "system": "jira", "run_id": run_id, "project": project, "base_url": base, "items": {}, "links": []}
    ledger.update({"approved_by": approval["by"], "approved_at": approval["at"],
                   "started_at": ledger.get("started_at") or now_iso(), "status": "in_progress"})
    write_json(ledger_path, ledger)

    keys = {lid: item["key"] for lid, item in ledger["items"].items() if item.get("key")}
    stats = {"created": 0, "existing": 0}
    stopped = None
    for t in _ordered(design["tasks"]):
        if t["id"] in keys:
            continue
        record = {"local_id": t["id"], "summary": t["summary"], "at": now_iso()}
        if stopped:
            record.update(status="not_attempted", error=stopped)
        elif t["parent_id"] and t["parent_id"] not in keys:
            record.update(status="failed", error=f"родительская задача {t['parent_id']} не создана")
        else:
            fields = {
                "project": {"key": project},
                "issuetype": {"id": types[t["issue_type"].lower()]},
                "summary": t["summary"],
                "description": build_description(t, review, run_id, source),
                "labels": _labels(run_id, t["id"]),
            }
            if t["parent_id"]:
                fields["parent"] = {"key": keys[t["parent_id"]]}
            if t["priority"]:
                fields["priority"] = {"name": t["priority"]}
            try:
                issue, how = create_idempotent(
                    lambda: _find_issue(project, run_id, t["id"]),
                    lambda: http_json("POST", base + "/rest/api/3/issue", headers=_headers(),
                                      body={"fields": fields}, retry=False))
                keys[t["id"]] = issue["key"]
                stats[how] += 1
                record.update(status=how, key=issue["key"], url=f"{base}/browse/{issue['key']}")
            except ToolError as exc:
                record.update(status="failed", error=exc.message)
                if exc.kind in FATAL_KINDS:
                    stopped = f"публикация остановлена после ошибки {exc.kind}: {exc.message}"
        ledger["items"][t["id"]] = record
        write_json(ledger_path, ledger)

    swap = False
    done_links = {(l["from"], l["to"]) for l in ledger["links"] if l["status"] in ("created", "existing")}
    for t in design["tasks"]:
        for dep in t["depends_on"]:
            if (t["id"], dep) in done_links:
                continue
            link = {"from": t["id"], "to": dep, "type": "Blocks", "meaning": f"{dep} blocks {t['id']}", "at": now_iso()}
            if stopped or t["id"] not in keys or dep not in keys:
                link.update(status="not_attempted", error=stopped or "одна из задач не создана")
            else:
                dependent, blocker = keys[t["id"]], keys[dep]
                inward, outward = (dependent, blocker) if swap else (blocker, dependent)
                try:
                    _, how = create_idempotent(
                        lambda: _blocks_link(dependent, blocker),
                        lambda: http_json("POST", base + "/rest/api/3/issueLink", headers=_headers(), retry=False,
                                          body={"type": {"name": "Blocks"}, "inwardIssue": {"key": inward},
                                                "outwardIssue": {"key": outward}}))
                    direction = _blocks_link(dependent, blocker)
                    if direction == "reversed" and how == "created":
                        swap = not swap
                    link.update(status=how, direction_verified=direction == "ok",
                                warning=None if direction == "ok" else "направление связи не подтверждено чтением задачи")
                except ToolError as exc:
                    link.update(status="failed", error=exc.message)
            ledger["links"] = [l for l in ledger["links"] if (l["from"], l["to"]) != (t["id"], dep)] + [link]
            write_json(ledger_path, ledger)

    failed = [i for i in ledger["items"].values() if i["status"] not in ("created", "existing")]
    failed_links = [l for l in ledger["links"] if l["status"] not in ("created", "existing")]
    ok = [i for i in ledger["items"].values() if i["status"] in ("created", "existing")]
    ledger["status"] = "success" if not failed and not failed_links else ("partial" if ok else "failed")
    ledger["finished_at"] = now_iso()
    write_json(ledger_path, ledger)
    return {
        "status": ledger["status"],
        "ledger": f"artifacts/{run_id}/{LEDGER}",
        "created_in_this_call": stats["created"],
        "found_existing_in_this_call": stats["existing"],
        "published_total": len(ok),
        "failed": [{"local_id": i["local_id"], "error": i.get("error")} for i in failed],
        "links": {"ok": sum(1 for l in ledger["links"] if l["status"] in ("created", "existing")),
                  "failed": [{"from": l["from"], "to": l["to"], "error": l.get("error")} for l in failed_links]},
        "mapping": {lid: i.get("key") for lid, i in ledger["items"].items()},
        "resume": "Повторный вызов продолжит с места сбоя: созданные задачи из журнала и найденные по меткам не создаются заново.",
    }


RUN_ID = {"type": "string", "description": "Идентификатор запуска"}
TOOLS = [
    {
        "name": "get_project_meta",
        "description": "Только чтение. Метаданные проекта Jira: типы задач с уровнем иерархии и обязательными полями, приоритеты, типы связей.",
        "inputSchema": {"type": "object", "properties": {"project": {"type": "string", "description": "Ключ проекта Jira"}},
                        "required": ["project"], "additionalProperties": False},
        "handler": lambda a: get_project_meta(a["project"]),
    },
    {
        "name": "plan_publication",
        "description": ("Только чтение. Проверяет, можно ли опубликовать 02-task-design.json: Quality Gates, неизменность артефакта, "
                        "соответствие метаданным проекта. Показывает, какие задачи будут созданы, а какие уже существуют."),
        "inputSchema": {"type": "object", "properties": {"run_id": RUN_ID}, "required": ["run_id"], "additionalProperties": False},
        "handler": lambda a: plan_publication(a["run_id"]),
    },
    {
        "name": "publish_tasks",
        "description": ("ЗАПИСЬ в Jira. Создаёт задачи и связи строго по 02-task-design.json после решения человека. Идемпотентно: "
                        "повторный вызов не создаёт дублей и продолжает с места сбоя. Журнал: 06-jira-publication.json."),
        "inputSchema": {"type": "object", "properties": {"run_id": RUN_ID}, "required": ["run_id"], "additionalProperties": False},
        "handler": lambda a: publish_tasks(a["run_id"]),
    },
]
