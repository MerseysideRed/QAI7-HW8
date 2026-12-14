#!/usr/bin/env python3
"""Итоговый отчёт запуска: 05-final-report.md.

Отчёт собирается кодом из артефактов, State и журналов публикации, поэтому числа, статусы,
ключи Jira и ID Qase в нём совпадают с фактическими данными, а не с памятью модели.

Использование:
    python3 scripts/build_report.py --run-dir artifacts/<run_id>
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAGE_TITLES = {
    "preflight": "Preflight", "requirement_review": "Получение требований и ревью", "qg1": "QG1",
    "task_design": "Проектирование задач", "test_design": "Проектирование тестов", "qg_design": "QG2-QG4",
    "report": "Отчёт", "approval": "Решение о публикации", "publish_jira": "Публикация в Jira",
    "publish_qase": "Публикация в Qase", "final_report": "Итоговый отчёт",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def cell(value):
    text = "-" if value in (None, "", []) else (", ".join(value) if isinstance(value, list) else str(value))
    return text.replace("|", "\\|").replace("\n", " ")


def table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return out


def agent_versions():
    versions = {}
    for path in sorted((ROOT / ".opencode" / "agents").glob("*.md")):
        match = re.search(r"Версия инструкции:\s*([\d.]+)", path.read_text(encoding="utf-8"))
        versions[path.stem] = match.group(1) if match else "?"
    return versions


def build(run_dir):
    review = load(run_dir / "01-requirement-review.json")
    if review is None:
        sys.exit("Нет 01-requirement-review.json: отчёт строится после ревью")
    meta = load(run_dir / "00-source-meta.json") or review["source"]
    tasks = load(run_dir / "02-task-design.json")
    tests = load(run_dir / "03-test-design.json")
    gates = load(run_dir / "04-quality-gates.json")
    jira = load(run_dir / "06-jira-publication.json")
    qase = load(run_dir / "07-qase-publication.json")
    state = load(run_dir / "run-state.json")

    jira_keys = {lid: i.get("key") for lid, i in (jira or {}).get("items", {}).items() if i.get("key")}
    qase_code = (qase or {}).get("project", "")
    qase_ids = {lid: f"{qase_code}-{i['id']}" for lid, i in (qase or {}).get("items", {}).items() if i.get("id")}
    issues = {i["id"]: i for i in review["issues"]}
    s = review["summary"]
    L = []

    # ---------- шапка ----------
    versions = agent_versions()
    skill_versions = [f"requirement-review {review['skill_version']}"]
    if tasks:
        skill_versions.append(f"task-design {tasks['skill_version']}")
    if tests:
        skill_versions.append(f"test-design {tests['skill_version']}")
    L += [f"# Итоговый отчёт: {meta.get('title')}", ""]
    L.append(f"- Запуск: `{review['run_id']}` · статус запуска: **{(state or {}).get('status', 'не отслеживался')}** · "
             f"отчёт сформирован: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    L.append(f"- Источник: Confluence, страница `{meta.get('page_id')}`, версия {meta.get('version')}"
             + (f", {meta['url']}" if meta.get("url") else ""))
    L.append("- Версии: агенты " + ", ".join(f"{k} {v}" for k, v in versions.items()) + "; Skills " + ", ".join(skill_versions))
    L.append("")

    # ---------- 1. итог ----------
    gate_status = {g["id"]: g["status"] for g in (gates or {}).get("gates", [])}
    L += ["## 1. Итог", ""]
    if gates:
        L.append(f"- Quality Gates: **{gates['overall']}** (" + ", ".join(f"{k} {v}" for k, v in gate_status.items())
                 + f"), проверено {gates['checked_at']}, этап `{gates['stage']}`.")
    else:
        L.append("- Quality Gates не запускались.")
    L.append(f"- Ревью требований: вердикт `{review['verdict']}`, требований {s['requirements_total']} "
             f"(заблокировано {s['requirements_blocked']}), проблем {s['issues_total']}: blocker {s['blocker']}, "
             f"major {s['major']}, minor {s['minor']}.")
    if tasks:
        ts = tasks["summary"]
        L.append(f"- Задачи: {ts['tasks_total']}, требований покрыто {ts['requirements_covered']}, исключено {ts['requirements_excluded']}.")
    if tests:
        cs = tests["summary"]
        L.append(f"- Тест-кейсы: {cs['test_cases_total']} (позитивных {cs['positive']}, негативных {cs['negative']}, "
                 f"граничных {cs['boundary']}), ждут уточнения {cs['needs_clarification']}.")
    for name, ledger in (("Jira", jira), ("Qase", qase)):
        if ledger:
            L.append(f"- Публикация в {name}: `{ledger.get('status')}`, подтвердил {ledger.get('approved_by')} {ledger.get('approved_at')}.")
    if not jira and not qase:
        L.append("- Публикация не выполнялась (см. раздел 10).")
    L.append("")

    # ---------- 2. агенты и этапы ----------
    L += ["## 2. Агенты и этапы", ""]
    if state:
        L += table(["Этап", "Исполнитель", "Статус", "Попытки", "Циклы исправления", "Примечание"],
                   [[STAGE_TITLES.get(n, n), st["agent"], st["status"], st["attempts"], st["fix_cycles"], st.get("note")]
                    for n, st in state["stages"].items()])
        if state["decisions"]:
            L += ["", "Решения человека:"]
            L += [f"- {d['type']}: `{d['decision']}`, {d['by']}, {d['at']}" + (f". {d['note']}" if d.get("note") else "")
                  for d in state["decisions"]]
    else:
        L.append("State запуска не найден (run-state.json).")
    L.append("")

    # ---------- 3. Quality Gates ----------
    L += ["## 3. Quality Gates", ""]
    if gates:
        rows = []
        for g in gates["gates"]:
            notes = [f"[{c['status']}] {c['check']}: {d}" for c in g["checks"] if c["status"] != "pass" for d in c["details"]]
            rows.append([f"{g['id']} {g['name']}", g["status"], "; ".join(notes) if notes else None])
        L += table(["Gate", "Статус", "Замечания"], rows)
    else:
        L.append("Проверка не запускалась.")
    L.append("")

    # ---------- 4. проблемы требований ----------
    L += ["## 4. Проблемы требований", "",
          f"Вердикт: `{review['verdict']}`. Требований: {s['requirements_total']}, заблокировано: {s['requirements_blocked']}. "
          f"Проблем: blocker {s['blocker']}, major {s['major']}, minor {s['minor']}.", ""]
    if review.get("scope_decision"):
        sd = review["scope_decision"]
        L += [f"Решение по объёму: `{sd['decision']}`, {sd['decided_by']}, {sd['decided_at']}.", ""]
    if review["issues"]:
        L += table(["ID", "Критичность", "Категория", "Требования", "Суть", "Вопрос владельцу требований"],
                   [[i["id"], i["severity"], i["category"], i["requirement_ids"], i["description"], i["question"]]
                    for i in review["issues"]])
    else:
        L.append("Проблем не найдено.")
    L.append("")

    # ---------- 5. задачи ----------
    L += ["## 5. Задачи", ""]
    if tasks:
        L += table(["ID", "Тип", "Название", "Требования", "Зависит от", "Открытые вопросы", "Jira"],
                   [[t["id"], t["issue_type"], t["summary"], t["requirement_ids"] or "через дочерние", t["depends_on"],
                     t["open_issue_ids"], jira_keys.get(t["id"])] for t in tasks["tasks"]])
        excluded = [c for c in tasks["coverage"] if c["status"] == "excluded"]
        if excluded:
            L += ["", "Исключены из задач:"] + [f"- {c['requirement_id']}: {c.get('reason')}" for c in excluded]
    else:
        L.append("Артефакт 02-task-design.json отсутствует.")
    L.append("")

    # ---------- 6. тестовая модель ----------
    L += ["## 6. Тестовая модель", ""]
    if tests:
        kinds = {}
        for c in tests["test_cases"]:
            for r in c["requirement_ids"]:
                kinds.setdefault(r, Counter())[c["type"]] += 1
        rows = []
        for cov in tests["coverage"]:
            have, na = kinds.get(cov["requirement_id"], Counter()), {n["type"]: n["reason"] for n in cov["not_applicable"]}
            comment = cov.get("reason") or "; ".join(f"{k}: {v}" for k, v in na.items())
            rows.append([cov["requirement_id"], cov["status"], have["positive"],
                         have["negative"] or ("неприменимо" if "negative" in na else 0),
                         have["boundary"] or ("неприменимо" if "boundary" in na else 0), comment])
        L += table(["Требование", "Покрытие", "Позитивные", "Негативные", "Граничные", "Комментарий"], rows)
        L += ["", "Тест-кейсы:", ""]
        suites = {x["id"]: x["title"] for x in tests["suites"]}
        L += table(["ID", "Сьют", "Название", "Тип", "Приоритет", "Статус", "Qase"],
                   [[c["id"], suites.get(c["suite_id"]), c["title"], c["type"], c["priority"], c["status"], qase_ids.get(c["id"])]
                    for c in tests["test_cases"]])
    else:
        L.append("Артефакт 03-test-design.json отсутствует.")
    L.append("")

    # ---------- 7. трассировка ----------
    L += ["## 7. Трассировка", ""]
    by_req_tasks, by_req_cases, by_req_issues = {}, {}, {}
    for t in (tasks or {}).get("tasks", []):
        for r in t["requirement_ids"]:
            by_req_tasks.setdefault(r, []).append(t["id"] + (f" ({jira_keys[t['id']]})" if t["id"] in jira_keys else ""))
    for c in (tests or {}).get("test_cases", []):
        for r in c["requirement_ids"]:
            by_req_cases.setdefault(r, []).append(c["id"] + (f" ({qase_ids[c['id']]})" if c["id"] in qase_ids else ""))
    for i in review["issues"]:
        for r in i["requirement_ids"]:
            by_req_issues.setdefault(r, []).append(i["id"])
    L += table(["Требование", "Статус", "Задачи", "Тест-кейсы", "Проблемы"],
               [[r["id"], r["status"], by_req_tasks.get(r["id"]), by_req_cases.get(r["id"]), by_req_issues.get(r["id"])]
                for r in review["requirements"]])
    L.append("")

    # ---------- 8. допущения ----------
    L += ["## 8. Допущения и ограничения запуска", ""]
    notes = [f"task-design: {a}" for a in (tasks or {}).get("assumptions", [])]
    notes += [f"test-design: {a}" for a in (tests or {}).get("assumptions", [])]
    for g in (gates or {}).get("gates", []):
        notes += [f"{g['id']}: {d}" for c in g["checks"] if c["status"] == "warn" for d in c["details"]]
    if meta.get("pages") and len(meta["pages"]) > 1:
        notes.append("В снимок включены связанные страницы: " + ", ".join(p["page_id"] for p in meta["pages"][1:]))
    L += [f"- {n}" for n in notes] or ["- Нет."]
    L.append("")

    # ---------- 9. решения человека ----------
    L += ["## 9. Требуется решение человека", ""]
    todo = []
    for i in review["issues"]:
        if i["severity"] in ("blocker", "major"):
            affected_tasks = [t["id"] for t in (tasks or {}).get("tasks", []) if i["id"] in t["open_issue_ids"]]
            affected_cases = [c["id"] for c in (tests or {}).get("test_cases", []) if i["id"] in c["open_issue_ids"]]
            impact = ", ".join(filter(None, [", ".join(i["requirement_ids"]), ", ".join(affected_tasks), ", ".join(affected_cases)]))
            todo.append(f"Ответить на {i['id']} ({i['severity']}): {i['question']} Влияет на: {impact or 'документ в целом'}.")
    minor = [i["id"] for i in review["issues"] if i["severity"] == "minor"]
    if minor:
        todo.append(f"Уточнить minor-вопросы: {', '.join(minor)} (не меняют состав задач и основных проверок).")
    for g in (gates or {}).get("gates", []):
        if g["status"] == "fail":
            todo.append(f"{g['id']} не пройден: решить, исправлять артефакт или требования.")
    if state:
        if state["stages"]["approval"]["status"] in ("pending", "waiting_human") and state["params"]["publish"] == "after_approval":
            todo.append("Подтвердить или отклонить публикацию задач в Jira и тест-кейсов в Qase.")
    for name, ledger in (("Jira", jira), ("Qase", qase)):
        if ledger and ledger.get("status") != "success":
            todo.append(f"Разобрать несозданные объекты в {name} (раздел 10) и повторить публикацию: она продолжится с места сбоя.")
    L += [f"{n}. {t}" for n, t in enumerate(todo, 1)] or ["Нет."]
    L.append("")

    # ---------- 10. публикация ----------
    L += ["## 10. Публикация", ""]
    if not jira and not qase:
        reason = "параметр publish: no"
        if state and state["params"]["publish"] == "after_approval":
            pub = [d for d in state["decisions"] if d["type"] == "publication"]
            reason = f"решение человека: {pub[-1]['decision']}" if pub else "ожидает решения человека"
        L.append(f"Не выполнялась ({reason}).")
    if jira:
        L += [f"### Jira, проект {jira['project']}", "",
              f"Статус: `{jira['status']}`. Подтвердил: {jira.get('approved_by')}, {jira.get('approved_at')}.", ""]
        L += table(["Локальный ID", "Ключ", "Результат", "Ошибка"],
                   [[lid, i.get("key"), i["status"], i.get("error")] for lid, i in jira["items"].items()])
        if jira.get("links"):
            L += ["", "Связи Blocks:", ""]
            L += table(["Задача", "Заблокирована", "Результат", "Направление проверено", "Ошибка"],
                       [[l["from"], l["to"], l["status"], "да" if l.get("direction_verified") else "нет", l.get("error") or l.get("warning")]
                        for l in jira["links"]])
        L.append("")
    if qase:
        L += [f"### Qase, проект {qase['project']}", "",
              f"Статус: `{qase['status']}`. Подтвердил: {qase.get('approved_by')}, {qase.get('approved_at')}.", ""]
        L += table(["Сьют", "ID в Qase", "Результат", "Ошибка"],
                   [[f"{lid} {s_['title']}", s_.get("id"), "создан" if s_["status"] == "created" else
                     ("использован существующий" if s_["status"] == "existing" else s_["status"]), s_.get("error")]
                    for lid, s_ in qase["suites"].items()])
        L += [""]
        L += table(["Тест-кейс", "ID в Qase", "Результат", "Ошибка"],
                   [[lid, qase_ids.get(lid), i["status"], i.get("error")] for lid, i in qase["items"].items()])
        L.append("")

    report = "\n".join(L).rstrip() + "\n"
    (run_dir / "05-final-report.md").write_text(report, encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-dir", required=True, type=Path)
    args = parser.parse_args()
    if not args.run_dir.is_dir():
        print(f"Нет каталога {args.run_dir}", file=sys.stderr)
        return 2
    build(args.run_dir)
    print(f"Отчёт: {args.run_dir / '05-final-report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
