#!/usr/bin/env python3
"""Quality Gates для артефактов мультиагентной системы QA Design.

Использование:
    python3 scripts/validate_artifacts.py --run-dir artifacts/<run_id> --stage review
    python3 scripts/validate_artifacts.py --run-dir artifacts/<run_id> --stage all
    python3 scripts/validate_artifacts.py --run-dir artifacts/<run_id> --stage tasks --no-write

Этапы: review - QG1; tasks - QG1+QG2; tests - QG1+QG3; all - QG1-QG4.
Официальную проверку запускает оркестратор (результат пишется в <run-dir>/04-quality-gates.json).
Субагенты проверяют свой артефакт с --no-write: результат только выводится и файл Gates не меняется.

Коды возврата: 0 - все Gates пройдены, 1 - есть непройденный Gate,
2 - ошибка окружения или параметров.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

try:
    from jsonschema import Draft202012Validator as SchemaValidator
except ImportError:
    try:  # старые версии jsonschema: схемы используют только ключевые слова, совместимые с draft 7
        from jsonschema import Draft7Validator as SchemaValidator
    except ImportError:
        print("Не установлен пакет jsonschema: pip3 install jsonschema", file=sys.stderr)
        sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / ".opencode" / "skills"
FILES = {
    "requirement-review": "01-requirement-review.json",
    "task-design": "02-task-design.json",
    "test-design": "03-test-design.json",
}


class Gate:
    def __init__(self, gate_id, name):
        self.id, self.name, self.checks = gate_id, name, []

    def add(self, check, problems, warn=False):
        """problems - список строк; пустой список означает pass."""
        status = "pass" if not problems else ("warn" if warn else "fail")
        self.checks.append({"check": check, "status": status, "details": problems})

    @property
    def status(self):
        return "fail" if any(c["status"] == "fail" for c in self.checks) else "pass"

    def as_dict(self):
        return {"id": self.id, "name": self.name, "status": self.status, "checks": self.checks}


def load(run_dir, name, gate):
    """Читает артефакт и проверяет его по схеме. Возвращает dict или None."""
    path = run_dir / FILES[name]
    if not path.is_file():
        gate.add("файл артефакта существует", [f"нет файла {path.name}"])
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        gate.add("файл является корректным JSON", [str(exc)])
        return None
    schema = json.loads((SKILLS / name / "schema" / "output.schema.json").read_text(encoding="utf-8"))
    errors = sorted(SchemaValidator(schema).iter_errors(data), key=lambda e: list(e.absolute_path))
    problems = ["/".join(map(str, e.absolute_path)) + ": " + e.message for e in errors]
    gate.add("соответствие JSON Schema", problems)
    return None if problems else data


def duplicates(values):
    return [v for v, n in Counter(values).items() if n > 1]


def check_review(run_dir):
    gate = Gate("QG1", "Requirement review")
    data = load(run_dir, "requirement-review", gate)
    if data is None:
        return gate, None, False

    reqs, issues = data["requirements"], data["issues"]
    req_ids = [r["id"] for r in reqs]
    gate.add("ID требований и проблем уникальны",
             [f"дубль {d}" for d in duplicates(req_ids) + duplicates([i["id"] for i in issues])])

    known = set(req_ids)
    gate.add("проблемы ссылаются на существующие требования",
             [f"{i['id']}: нет требования {r}" for i in issues for r in i["requirement_ids"] if r not in known])

    snapshot = run_dir / data["source"]["snapshot_path"]
    gate.add("снимок требований сохранён", [] if snapshot.is_file() else [f"нет файла {data['source']['snapshot_path']}"])

    gate.add("run_id совпадает с каталогом запуска",
             [] if data["run_id"] == run_dir.resolve().name else [f"run_id {data['run_id']}, каталог {run_dir.resolve().name}"])

    meta_path = run_dir / "00-source-meta.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        problems = [f"source.{k}: в ревью '{data['source'][k]}', в снимке '{meta.get(k)}'"
                    for k in ("page_id", "title", "version") if str(data["source"][k]) != str(meta.get(k))]
        gate.add("источник в ревью совпадает с метаданными снимка", problems)

    severities = {r: set() for r in req_ids}
    for i in issues:
        for r in i["requirement_ids"]:
            if r in severities:
                severities[r].add(i["severity"])
    problems = []
    for r in reqs:
        sev = severities[r["id"]]
        expected = "blocked" if "blocker" in sev else ("has_issues" if sev else "clear")
        if r["status"] != expected:
            problems.append(f"{r['id']}: статус {r['status']}, по проблемам должен быть {expected}")
    gate.add("статусы требований выведены из проблем", problems)

    gate.add("нетестируемое требование имеет проблему",
             [f"{r['id']}: testable=false без проблемы" for r in reqs if not r["testable"] and not severities[r["id"]]])

    counts = Counter(i["severity"] for i in issues)
    s = data["summary"]
    actual = {
        "requirements_total": len(reqs),
        "requirements_blocked": sum(1 for r in reqs if r["status"] == "blocked"),
        "issues_total": len(issues),
        "blocker": counts["blocker"], "major": counts["major"], "minor": counts["minor"],
    }
    gate.add("счётчики summary совпадают с содержимым",
             [f"{k}: указано {s[k]}, фактически {v}" for k, v in actual.items() if s[k] != v])

    expected = "fail" if counts["blocker"] else ("pass_with_risks" if counts["major"] else "pass")
    gate.add("вердикт соответствует критичности проблем",
             [] if data["verdict"] == expected else [f"вердикт {data['verdict']}, должен быть {expected}"])

    decision = data.get("scope_decision", {}).get("decision")
    allowed = gate.status == "pass" and (data["verdict"] != "fail" or decision == "proceed_with_exclusions")
    if gate.status == "pass" and not allowed:
        gate.add("разрешение на продолжение",
                 ["вердикт fail: нужны исправление требований или решение человека (scope_decision)"])
    return gate, data, allowed


def eligible(review, testable_only=False):
    return [r["id"] for r in review["requirements"]
            if r["status"] != "blocked" and (r["testable"] or not testable_only)]


def check_input(data, review, gate):
    src = data["input_artifact"]
    problems = []
    if data["run_id"] != review["run_id"] or src["run_id"] != review["run_id"]:
        problems.append("run_id не совпадает с артефактом ревью")
    if src["contract_version"] != review["contract_version"]:
        problems.append("версия контракта входного артефакта не совпадает")
    gate.add("артефакт построен на ревью этого запуска", problems)


def check_coverage_set(coverage, expected_ids, gate):
    listed = [c["requirement_id"] for c in coverage]
    problems = [f"{d}: указано несколько раз" for d in duplicates(listed)]
    problems += [f"{r}: нет в coverage" for r in expected_ids if r not in listed]
    problems += [f"{r}: требование не допущено к проектированию" for r in listed if r not in expected_ids]
    gate.add("каждое допущенное требование есть в coverage ровно один раз", problems)


def has_cycle(graph):
    state = {}

    def visit(node):
        if state.get(node) == 1:
            return True
        if state.get(node) == 2:
            return False
        state[node] = 1
        if any(visit(n) for n in graph.get(node, [])):
            return True
        state[node] = 2
        return False

    return any(visit(n) for n in graph)


def check_tasks(run_dir, review):
    gate = Gate("QG2", "Task design")
    data = load(run_dir, "task-design", gate)
    if data is None:
        return gate, None
    check_input(data, review, gate)

    tasks = data["tasks"]
    ids = [t["id"] for t in tasks]
    known = set(ids)
    gate.add("ID задач уникальны", [f"дубль {d}" for d in duplicates(ids)])

    problems = []
    for t in tasks:
        for ref in ([t["parent_id"]] if t["parent_id"] else []) + t["depends_on"]:
            if ref not in known:
                problems.append(f"{t['id']}: нет задачи {ref}")
            if ref == t["id"]:
                problems.append(f"{t['id']}: ссылка на саму себя")
    if has_cycle({t["id"]: t["depends_on"] for t in tasks}):
        problems.append("зависимости depends_on образуют цикл")
    gate.add("связи между задачами корректны", problems)

    allowed = set(eligible(review))
    all_reqs = {r["id"] for r in review["requirements"]}
    problems = []
    for t in tasks:
        for r in t["requirement_ids"]:
            if r not in all_reqs:
                problems.append(f"{t['id']}: нет требования {r}")
            elif r not in allowed:
                problems.append(f"{t['id']}: требование {r} заблокировано")
    gate.add("задачи ссылаются только на допущенные требования", problems)

    parents = {t["parent_id"] for t in tasks if t["parent_id"]}
    problems = []
    for t in tasks:
        if t["requirement_ids"] and not t["acceptance_criteria"]:
            problems.append(f"{t['id']}: нет критериев приёмки")
        if not t["requirement_ids"] and t["id"] not in parents:
            problems.append(f"{t['id']}: нет требований и нет дочерних задач")
    gate.add("у каждой задачи есть критерии приёмки и трассировка", problems)

    check_coverage_set(data["coverage"], eligible(review), gate)
    by_id = {t["id"]: t for t in tasks}
    problems, covered = [], set()
    for c in data["coverage"]:
        rid = c["requirement_id"]
        if c["status"] == "covered":
            covered.add(rid)
            if not c["task_ids"]:
                problems.append(f"{rid}: covered без задач")
            for tid in c["task_ids"]:
                if tid not in by_id:
                    problems.append(f"{rid}: нет задачи {tid}")
                elif rid not in by_id[tid]["requirement_ids"]:
                    problems.append(f"{rid}: задача {tid} не ссылается на требование")
        elif not c.get("reason", "").strip():
            problems.append(f"{rid}: excluded без причины")
    gate.add("coverage подтверждается содержимым задач", problems)

    issue_ids = {i["id"] for i in review["issues"]}
    problems = [f"{t['id']}: нет проблемы {i}" for t in tasks for i in t["open_issue_ids"] if i not in issue_ids]
    for i in review["issues"]:
        if i["severity"] != "major":
            continue
        for rid in i["requirement_ids"]:
            if rid in covered and not any(
                    rid in t["requirement_ids"] and i["id"] in t["open_issue_ids"] for t in tasks):
                problems.append(f"{i['id']}: открытый вопрос по {rid} не перенесён в задачи")
    gate.add("открытые вопросы major перенесены в задачи", problems)

    s = data["summary"]
    actual = {"tasks_total": len(tasks), "requirements_covered": len(covered),
              "requirements_excluded": sum(1 for c in data["coverage"] if c["status"] == "excluded")}
    gate.add("счётчики summary совпадают с содержимым",
             [f"{k}: указано {s[k]}, фактически {v}" for k, v in actual.items() if s[k] != v])
    return gate, data


def check_tests(run_dir, review):
    gate = Gate("QG3", "Test design")
    data = load(run_dir, "test-design", gate)
    if data is None:
        return gate, None
    check_input(data, review, gate)

    cases, suites = data["test_cases"], data["suites"]
    suite_ids = {s["id"] for s in suites}
    problems = [f"дубль {d}" for d in duplicates([c["id"] for c in cases]) + duplicates([s["id"] for s in suites])]
    problems += [f"одинаковое название: {d}" for d in duplicates([c["title"].strip().lower() for c in cases])]
    gate.add("ID и названия кейсов уникальны", problems)

    problems = [f"{c['id']}: нет сьюта {c['suite_id']}" for c in cases if c["suite_id"] not in suite_ids]
    problems += [f"{s['id']}: нет родительского сьюта {s['parent_id']}" for s in suites
                 if s["parent_id"] and s["parent_id"] not in suite_ids]
    gate.add("кейсы и сьюты связаны корректно", problems)

    allowed = set(eligible(review))
    all_reqs = {r["id"] for r in review["requirements"]}
    issue_ids = {i["id"] for i in review["issues"]}
    problems = []
    for c in cases:
        for r in c["requirement_ids"]:
            if r not in all_reqs:
                problems.append(f"{c['id']}: нет требования {r}")
            elif r not in allowed:
                problems.append(f"{c['id']}: требование {r} заблокировано")
        problems += [f"{c['id']}: нет проблемы {i}" for i in c["open_issue_ids"] if i not in issue_ids]
        if c["status"] == "needs_clarification" and not c["open_issue_ids"]:
            problems.append(f"{c['id']}: needs_clarification без ссылки на проблему")
    gate.add("кейсы ссылаются на допущенные требования и существующие проблемы", problems)

    check_coverage_set(data["coverage"], eligible(review), gate)
    testable = set(eligible(review, testable_only=True))
    types = {}
    for c in cases:
        for r in c["requirement_ids"]:
            types.setdefault(r, Counter())[c["type"]] += 1
    case_ids = {c["id"] for c in cases}
    problems = []
    for c in data["coverage"]:
        rid, have = c["requirement_id"], types.get(c["requirement_id"], Counter())
        na = {n["type"] for n in c["not_applicable"]}
        problems += [f"{rid}: нет кейса {t}" for t in c["test_case_ids"] if t not in case_ids]
        if c["status"] == "covered":
            if rid not in testable:
                problems.append(f"{rid}: нетестируемое требование не может быть covered")
            if not have["positive"]:
                problems.append(f"{rid}: нет позитивного кейса")
            for kind in ("negative", "boundary"):
                if not have[kind] and kind not in na:
                    problems.append(f"{rid}: нет кейса {kind} и нет обоснования неприменимости")
        else:
            if not c.get("reason", "").strip():
                problems.append(f"{rid}: {c['status']} без причины")
            if c["status"] == "partially_covered" and not sum(have.values()):
                problems.append(f"{rid}: partially_covered без кейсов")
            if c["status"] == "excluded" and sum(have.values()):
                problems.append(f"{rid}: excluded, но на требование ссылаются кейсы")
    gate.add("позитивные, негативные и граничные сценарии есть или обоснованно неприменимы", problems)

    counts = Counter(c["type"] for c in cases)
    s = data["summary"]
    actual = {"test_cases_total": len(cases), "positive": counts["positive"], "negative": counts["negative"],
              "boundary": counts["boundary"],
              "needs_clarification": sum(1 for c in cases if c["status"] == "needs_clarification")}
    gate.add("счётчики summary совпадают с содержимым",
             [f"{k}: указано {s[k]}, фактически {v}" for k, v in actual.items() if s[k] != v])
    return gate, data


def check_cross(review, tasks, tests):
    gate = Gate("QG4", "Cross-check")
    if tasks is None or tests is None:
        gate.add("оба артефакта проектирования доступны", ["проверка невозможна: один из артефактов не прошёл свой Gate"])
        return gate
    gate.add("единый run_id во всех артефактах",
             [] if len({review["run_id"], tasks["run_id"], tests["run_id"]}) == 1 else ["run_id различаются"])
    in_tasks = {c["requirement_id"] for c in tasks["coverage"] if c["status"] == "covered"}
    in_tests = {c["requirement_id"] for c in tests["coverage"] if c["status"] != "excluded"}
    notes = [f"{r}: есть задача, нет тестов" for r in sorted(in_tasks - in_tests)]
    notes += [f"{r}: есть тесты, нет задачи" for r in sorted(in_tests - in_tasks)]
    gate.add("покрытие задачами и тестами согласовано", notes, warn=True)
    return gate


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--stage", required=True, choices=["review", "tasks", "tests", "all"])
    parser.add_argument("--no-write", action="store_true",
                        help="самопроверка субагента: не записывать 04-quality-gates.json")
    args = parser.parse_args()
    if not args.run_dir.is_dir():
        print(f"Нет каталога {args.run_dir}", file=sys.stderr)
        return 2

    qg1, review, allowed = check_review(args.run_dir)
    gates, passed_files = [qg1], []
    if qg1.status == "pass":
        passed_files.append(FILES["requirement-review"])
    if args.stage != "review":
        if not allowed:
            print("QG1 не пройден или нет разрешения на продолжение: этапы проектирования не проверяются", file=sys.stderr)
        else:
            tasks = tests = None
            if args.stage in ("tasks", "all"):
                qg2, tasks = check_tasks(args.run_dir, review)
                gates.append(qg2)
                if qg2.status == "pass":
                    passed_files.append(FILES["task-design"])
            if args.stage in ("tests", "all"):
                qg3, tests = check_tests(args.run_dir, review)
                gates.append(qg3)
                if qg3.status == "pass":
                    passed_files.append(FILES["test-design"])
            if args.stage == "all":
                gates.append(check_cross(review, tasks, tests))

    overall = "fail" if any(g.status == "fail" for g in gates) else "pass"
    result = {
        "run_id": review["run_id"] if review else None,
        "stage": args.stage,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall": overall,
        "downstream_allowed": allowed,
        "gates": [g.as_dict() for g in gates],
        "artifact_sha256": {name: sha256(args.run_dir / name) for name in passed_files},
    }
    if not args.no_write:
        (args.run_dir / "04-quality-gates.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for g in gates:
        print(f"{g.id} {g.name}: {g.status}")
        for c in g.checks:
            if c["status"] != "pass":
                for d in c["details"]:
                    print(f"  [{c['status']}] {c['check']}: {d}")
    print(f"overall: {overall}; downstream_allowed: {str(allowed).lower()}"
          + ("; файл Gates не записан (--no-write)" if args.no_write else "; результат: 04-quality-gates.json"))
    return 0 if overall == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
