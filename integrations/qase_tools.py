"""Qase: чтение структуры проекта, план и публикация тестовой модели строго по артефакту 03-test-design.json.

Разрешённые операции: чтение проекта, сьютов и кейсов, создание сьюта и кейса. Изменения и удаления нет.
"""
from __future__ import annotations

from common import (ToolError, check_publication_preconditions, create_idempotent, env, http_json, label_safe,
                    now_iso, read_json, run_dir, write_json)

ARTIFACT = "03-test-design.json"
LEDGER = "07-qase-publication.json"
PRIORITY = {"high": 1, "medium": 2, "low": 3}
FATAL_KINDS = {"auth", "config", "rate_limit", "unavailable", "network"}


def _base():
    return env("QASE_API_URL", default="https://api.qase.io/v1").rstrip("/")


def _web():
    return env("QASE_WEB_URL", default="https://app.qase.io").rstrip("/")


def _headers():
    return {"Token": env("QASE_API_TOKEN")}


def _call(method, path, params=None, body=None, retry=True):
    data = http_json(method, _base() + path, headers=_headers(), params=params, body=body, retry=retry)
    if isinstance(data, dict) and data.get("status") is False:
        raise ToolError("validation", f"Qase отклонил запрос: {data.get('errorMessage')}", details=data.get("errorFields"))
    return data.get("result", data) if isinstance(data, dict) else data


def _paged(path, params=None):
    out, offset = [], 0
    while True:
        result = _call("GET", path, {**(params or {}), "limit": 100, "offset": offset})
        entities = result.get("entities", [])
        out += entities
        offset += len(entities)
        if not entities or offset >= result.get("filtered", result.get("total", 0)):
            return out


def _suites(code):
    return [{"id": s["id"], "title": s["title"], "parent_id": s.get("parent_id")} for s in _paged(f"/suite/{code}")]


def get_project_meta(project):
    proj = _call("GET", f"/project/{project}")
    return {
        "project": {"code": proj.get("code", project), "title": proj.get("title"), "counts": proj.get("counts")},
        "suites": _suites(project),
        "note": "Новые сьюты встраиваются в существующую структуру: сьют с тем же названием у того же родителя используется повторно.",
    }


def _tag_titles(case):
    return {(t.get("title") if isinstance(t, dict) else str(t)).lower() for t in case.get("tags") or []}


def _tags(run_id, tc):
    tags = ["qa-design-agent", f"qa-run-{label_safe(run_id)}", label_safe(tc["id"]), tc["type"], tc["technique"]]
    if tc["status"] == "needs_clarification":
        tags.append("needs-clarification")
    return tags


def _find_case(code, run_id, title):
    run_tag = f"qa-run-{label_safe(run_id)}"
    for case in _call("GET", f"/case/{code}", {"search": title, "limit": 100}).get("entities", []):
        if case.get("title", "").strip() == title.strip() and run_tag in _tag_titles(case):
            return {"id": case["id"]}
    return None


def _find_suite(code, title, parent_id):
    for s in _suites(code):
        if s["title"].strip().lower() == title.strip().lower() and (s["parent_id"] or None) == (parent_id or None):
            return {"id": s["id"]}
    return None


def _description(tc, review, run_id):
    reqs = {r["id"]: r for r in review["requirements"]}
    issues = {i["id"]: i for i in review["issues"]}
    lines = [f"**Тип проверки:** {tc['type']}. **Техника:** {tc['technique']}.", "", "**Требования:**"]
    lines += [f"- {r}: {reqs[r]['statement']} ({reqs[r]['source_ref']})" if r in reqs else f"- {r}" for r in tc["requirement_ids"]]
    if tc["open_issue_ids"]:
        lines += ["", "**Ждёт уточнения требований:**"]
        lines += [f"- {i} ({issues[i]['severity']}): {issues[i]['question']}" if i in issues else f"- {i}" for i in tc["open_issue_ids"]]
    if tc["test_data"]:
        lines += ["", f"**Тестовые данные:** {tc['test_data']}"]
    lines += ["", f"Создано QA Design Agent. Запуск {run_id}, локальный ID {tc['id']}."]
    return "\n".join(lines)


def _ordered_suites(suites):
    by_id, done, out = {s["id"]: s for s in suites}, set(), []

    def visit(s, path=()):
        if s["id"] in done or s["id"] in path:
            return
        if s["parent_id"] in by_id:
            visit(by_id[s["parent_id"]], path + (s["id"],))
        done.add(s["id"])
        out.append(s)

    for s in suites:
        visit(s)
    return out


def _load(run_id):
    rdir = run_dir(run_id)
    return rdir, read_json(rdir / ARTIFACT), read_json(rdir / "01-requirement-review.json")


def plan_publication(run_id):
    rdir, model, _ = _load(run_id)
    code = model["target"]["project"]
    pre, approval = check_publication_preconditions(rdir, ARTIFACT, "QG3")
    blocking = [p for p in pre if "решения человека" not in p]
    meta = get_project_meta(code)
    ledger = read_json(rdir / LEDGER) if (rdir / LEDGER).is_file() else {"suites": {}, "items": {}}
    existing = {(s["title"].strip().lower(), s["parent_id"] or None): s["id"] for s in meta["suites"]}
    remote_ids, suites = {}, []
    for s in _ordered_suites(model["suites"]):
        parent = remote_ids.get(s["parent_id"]) if s["parent_id"] else None
        known = (ledger["suites"].get(s["id"]) or {}).get("id") or existing.get((s["title"].strip().lower(), parent))
        remote_ids[s["id"]] = known
        suites.append({"local_id": s["id"], "title": s["title"],
                       "action": f"используется существующий сьют {known}" if known else "будет создан"})
    cases = []
    for tc in model["test_cases"]:
        done = (ledger["items"].get(tc["id"]) or {}).get("id")
        found = None if done else _find_case(code, run_id, tc["title"])
        action = f"уже в журнале: {code}-{done}" if done else (f"уже есть в Qase: {code}-{found['id']}" if found else "будет создан")
        cases.append({"local_id": tc["id"], "title": tc["title"], "type": tc["type"], "status": tc["status"], "action": action})
    return {
        "ready": not blocking,
        "blocking_problems": blocking,
        "human_approval": f"есть: {approval['by']}, {approval['at']}" if approval else "ещё нет (нужна до публикации)",
        "project": meta["project"],
        "suites": suites,
        "cases": cases,
    }


def publish_test_model(run_id):
    rdir, model, review = _load(run_id)
    pre, approval = check_publication_preconditions(rdir, ARTIFACT, "QG3")
    if pre:
        raise ToolError("precondition", "Публикация в Qase не выполнена: " + "; ".join(pre), details=pre)
    code = model["target"]["project"]
    _call("GET", f"/project/{code}")
    web = _web()
    ledger_path = rdir / LEDGER
    ledger = read_json(ledger_path) if ledger_path.is_file() else {
        "system": "qase", "run_id": run_id, "project": code, "web_url": web, "suites": {}, "items": {}}
    ledger.update({"approved_by": approval["by"], "approved_at": approval["at"],
                   "started_at": ledger.get("started_at") or now_iso(), "status": "in_progress"})
    write_json(ledger_path, ledger)

    stopped = None
    stats = {"suite_created": 0, "suite_existing": 0, "created": 0, "existing": 0}
    suite_ids = {lid: s["id"] for lid, s in ledger["suites"].items() if s.get("id")}
    for s in _ordered_suites(model["suites"]):
        if s["id"] in suite_ids:
            continue
        record = {"local_id": s["id"], "title": s["title"], "at": now_iso()}
        parent = suite_ids.get(s["parent_id"]) if s["parent_id"] else None
        if stopped:
            record.update(status="not_attempted", error=stopped)
        elif s["parent_id"] and parent is None:
            record.update(status="failed", error=f"родительский сьют {s['parent_id']} не создан")
        else:
            body = {"title": s["title"], "description": f"Создано QA Design Agent, запуск {run_id}."}
            if parent:
                body["parent_id"] = parent
            try:
                suite, how = create_idempotent(
                    lambda: _find_suite(code, s["title"], parent),
                    lambda: _call("POST", f"/suite/{code}", body=body, retry=False))
                suite_ids[s["id"]] = suite["id"]
                stats["suite_" + how] += 1
                record.update(status=how, id=suite["id"], url=f"{web}/project/{code}?suite={suite['id']}")
            except ToolError as exc:
                record.update(status="failed", error=exc.message)
                if exc.kind in FATAL_KINDS:
                    stopped = f"публикация остановлена после ошибки {exc.kind}: {exc.message}"
        ledger["suites"][s["id"]] = record
        write_json(ledger_path, ledger)

    for tc in model["test_cases"]:
        if (ledger["items"].get(tc["id"]) or {}).get("id"):
            continue
        record = {"local_id": tc["id"], "title": tc["title"], "at": now_iso()}
        if stopped:
            record.update(status="not_attempted", error=stopped)
        elif tc["suite_id"] not in suite_ids:
            record.update(status="failed", error=f"сьют {tc['suite_id']} не создан")
        else:
            body = {
                "title": tc["title"],
                "description": _description(tc, review, run_id),
                "preconditions": "\n".join(f"- {p}" for p in tc["preconditions"]),
                "suite_id": suite_ids[tc["suite_id"]],
                "priority": PRIORITY[tc["priority"]],
                "tags": _tags(run_id, tc),
                "steps": [{"action": st["action"], "expected_result": st["expected_result"],
                           "data": tc["test_data"] if i == 0 else ""} for i, st in enumerate(tc["steps"])],
            }
            try:
                case, how = create_idempotent(
                    lambda: _find_case(code, run_id, tc["title"]),
                    lambda: _call("POST", f"/case/{code}", body=body, retry=False))
                stats[how] += 1
                record.update(status=how, id=case["id"], url=f"{web}/case/{code}-{case['id']}")
            except ToolError as exc:
                record.update(status="failed", error=exc.message)
                if exc.kind in FATAL_KINDS:
                    stopped = f"публикация остановлена после ошибки {exc.kind}: {exc.message}"
        ledger["items"][tc["id"]] = record
        write_json(ledger_path, ledger)

    entries = list(ledger["suites"].values()) + list(ledger["items"].values())
    ok = [e for e in entries if e["status"] in ("created", "existing")]
    failed = [e for e in entries if e["status"] not in ("created", "existing")]
    ledger["status"] = "success" if not failed else ("partial" if ok else "failed")
    ledger["finished_at"] = now_iso()
    write_json(ledger_path, ledger)
    cases_ok = [i for i in ledger["items"].values() if i["status"] in ("created", "existing")]
    return {
        "status": ledger["status"],
        "ledger": f"artifacts/{run_id}/{LEDGER}",
        "suites_in_this_call": {"created": stats["suite_created"], "reused_or_found": stats["suite_existing"]},
        "cases_in_this_call": {"created": stats["created"], "found_existing": stats["existing"]},
        "cases_published_total": len(cases_ok),
        "failed": [{"local_id": e["local_id"], "error": e.get("error")} for e in failed],
        "mapping": {lid: f"{code}-{i['id']}" for lid, i in ledger["items"].items() if i.get("id")},
        "resume": "Повторный вызов продолжит с места сбоя: созданное по журналу и найденное по тегу запуска не создаётся заново.",
    }


RUN_ID = {"type": "string", "description": "Идентификатор запуска"}
TOOLS = [
    {
        "name": "get_project_meta",
        "description": "Только чтение. Проект Qase и его структура сьютов (id, название, родитель).",
        "inputSchema": {"type": "object", "properties": {"project": {"type": "string", "description": "Код проекта Qase"}},
                        "required": ["project"], "additionalProperties": False},
        "handler": lambda a: get_project_meta(a["project"]),
    },
    {
        "name": "plan_publication",
        "description": ("Только чтение. Проверяет, можно ли опубликовать 03-test-design.json: Quality Gates, неизменность артефакта, "
                        "проект. Показывает, какие сьюты и кейсы будут созданы, а какие уже существуют."),
        "inputSchema": {"type": "object", "properties": {"run_id": RUN_ID}, "required": ["run_id"], "additionalProperties": False},
        "handler": lambda a: plan_publication(a["run_id"]),
    },
    {
        "name": "publish_test_model",
        "description": ("ЗАПИСЬ в Qase. Создаёт сьюты и тест-кейсы строго по 03-test-design.json после решения человека. "
                        "Идемпотентно: повторный вызов не создаёт дублей и продолжает с места сбоя. Журнал: 07-qase-publication.json."),
        "inputSchema": {"type": "object", "properties": {"run_id": RUN_ID}, "required": ["run_id"], "additionalProperties": False},
        "handler": lambda a: publish_test_model(a["run_id"]),
    },
]
