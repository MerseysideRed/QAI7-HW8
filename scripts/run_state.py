#!/usr/bin/env python3
"""State запуска: где находится процесс, что уже сделано, какие решения принял человек.

Context отвечает на вопрос «что агент сейчас знает», State - «где агент сейчас находится».
State хранится в artifacts/<run_id>/run-state.json и меняется только этим скриптом, поэтому
оркестратор может продолжить запуск с точки сбоя и не может «нарисовать» успех.

Команды:
    init    --run-dir D --source S --jira KEY --qase CODE [--publish no|after_approval] [--conventions PATH]
    set     --run-dir D --stage NAME --status STATUS [--note TEXT] [--fix-cycle]
    decide  --run-dir D --type scope|publication --decision VALUE --by NAME [--note TEXT]
    finish  --run-dir D --status SUCCESS|PARTIAL|FAILED|REQUIRES_HUMAN_DECISION|CANCELLED [--note TEXT]
    show    --run-dir D
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

STAGES = [
    ("preflight", "qa-orchestrator"),
    ("requirement_review", "requirement-reviewer"),
    ("qg1", "qa-orchestrator"),
    ("task_design", "task-designer"),
    ("test_design", "test-designer"),
    ("qg_design", "qa-orchestrator"),
    ("report", "qa-orchestrator"),
    ("approval", "human"),
    ("publish_jira", "task-designer"),
    ("publish_qase", "test-designer"),
    ("final_report", "qa-orchestrator"),
]
STATUSES = ["pending", "in_progress", "done", "failed", "skipped", "waiting_human"]
FINAL = ["SUCCESS", "PARTIAL", "FAILED", "REQUIRES_HUMAN_DECISION", "CANCELLED"]
DECISIONS = {"scope": ["proceed_with_exclusions", "stop"], "publication": ["approve", "decline"]}
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
STATE_FILE = "run-state.json"


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(run_dir):
    path = run_dir / STATE_FILE
    if not path.is_file():
        sys.exit(f"Нет {path}: сначала выполните init")
    return json.loads(path.read_text(encoding="utf-8"))


def save(run_dir, state):
    state["updated_at"] = now()
    tmp = run_dir / (STATE_FILE + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(run_dir / STATE_FILE)


def event(state, stage, status, note=None):
    state["events"].append({"at": now(), "stage": stage, "status": status, "note": note})


def next_stage(state):
    for name, _ in STAGES:
        if state["stages"][name]["status"] in ("pending", "in_progress", "failed", "waiting_human"):
            return name
    return None


def summary(state):
    lines = [f"run_id: {state['run_id']}  status: {state['status']}"]
    lines += [f"  {name:<19} {s['status']:<14} agent={s['agent']} attempts={s['attempts']} fix_cycles={s['fix_cycles']}"
              + (f"  note: {s['note']}" if s.get("note") else "") for name, s in state["stages"].items()]
    for d in state["decisions"]:
        lines.append(f"  decision: {d['type']}={d['decision']} by {d['by']} at {d['at']}")
    lines.append(f"next: {next_stage(state) or '-'}")
    return "\n".join(lines)


def cmd_init(args):
    run_dir = args.run_dir
    if not RUN_ID_RE.match(run_dir.name):
        sys.exit("Имя каталога (run_id): латиница, цифры, '.', '_', '-', до 64 символов")
    if (run_dir / STATE_FILE).is_file():
        state = load(run_dir)
        print("RESUME: запуск уже существует, продолжение с первого незавершённого этапа")
        print(summary(state))
        return 0
    run_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "run_id": run_dir.name,
        "created_at": now(),
        "status": "IN_PROGRESS",
        "params": {"requirements_source": args.source, "jira_project": args.jira, "qase_project": args.qase,
                   "publish": args.publish, "project_conventions": args.conventions},
        "stages": {name: {"agent": agent, "status": "pending", "attempts": 0, "fix_cycles": 0, "note": None,
                          "updated_at": None} for name, agent in STAGES},
        "decisions": [],
        "events": [],
    }
    state["stages"]["preflight"].update(status="done", attempts=1, updated_at=now())
    if args.publish == "no":
        for name in ("approval", "publish_jira", "publish_qase"):
            state["stages"][name].update(status="skipped", note="publish: no")
    event(state, "preflight", "done", "каталог и State созданы")
    save(run_dir, state)
    print("NEW: запуск создан")
    print(summary(state))
    return 0


def cmd_set(args):
    state = load(args.run_dir)
    stage = state["stages"][args.stage]
    if args.status == "in_progress":
        stage["attempts"] += 1
    if args.fix_cycle:
        stage["fix_cycles"] += 1
        if stage["fix_cycles"] > 2:
            print("ВНИМАНИЕ: больше двух циклов исправления. По правилам нужна эскалация человеку.", file=sys.stderr)
    stage.update(status=args.status, note=args.note, updated_at=now())
    event(state, args.stage, args.status, args.note)
    save(args.run_dir, state)
    print(summary(state))
    return 0


def cmd_decide(args):
    if args.decision not in DECISIONS[args.type]:
        sys.exit(f"Для {args.type} допустимо: {', '.join(DECISIONS[args.type])}")
    state = load(args.run_dir)
    record = {"type": args.type, "decision": args.decision, "by": args.by, "at": now(), "note": args.note}
    state["decisions"].append(record)
    if args.type == "scope":
        review_path = args.run_dir / "01-requirement-review.json"
        review = json.loads(review_path.read_text(encoding="utf-8"))
        review["scope_decision"] = {"decision": args.decision, "decided_by": args.by, "decided_at": record["at"]}
        if args.note:
            review["scope_decision"]["note"] = args.note
        review_path.write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.type == "publication":
        state["stages"]["approval"].update(status="done", note=f"{args.decision} ({args.by})", updated_at=now())
        if args.decision == "decline":
            for name in ("publish_jira", "publish_qase"):
                state["stages"][name].update(status="skipped", note="человек отклонил публикацию", updated_at=now())
    event(state, "decision", args.decision, f"{args.type} by {args.by}")
    save(args.run_dir, state)
    print(summary(state))
    return 0


def success_blockers(run_dir, state):
    problems = []
    qg_path = run_dir / "04-quality-gates.json"
    qg = json.loads(qg_path.read_text(encoding="utf-8")) if qg_path.is_file() else {}
    if qg.get("stage") != "all" or qg.get("overall") != "pass":
        problems.append("последняя проверка Quality Gates не stage=all/overall=pass")
    for name, _ in STAGES:
        if name == "final_report":
            continue
        if state["stages"][name]["status"] not in ("done", "skipped"):
            problems.append(f"этап {name} в статусе {state['stages'][name]['status']}")
    for name, ledger_file in (("publish_jira", "06-jira-publication.json"), ("publish_qase", "07-qase-publication.json")):
        if state["stages"][name]["status"] == "done":
            path = run_dir / ledger_file
            status = json.loads(path.read_text(encoding="utf-8")).get("status") if path.is_file() else None
            if status != "success":
                problems.append(f"{ledger_file}: статус публикации {status}")
    return problems


def cmd_finish(args):
    state = load(args.run_dir)
    if args.status == "SUCCESS":
        problems = success_blockers(args.run_dir, state)
        if problems:
            print("SUCCESS нельзя установить:\n- " + "\n- ".join(problems), file=sys.stderr)
            return 1
    state["status"] = args.status
    state["finished_at"] = now()
    state["final_note"] = args.note
    event(state, "final", args.status, args.note)
    save(args.run_dir, state)
    print(summary(state))
    return 0


def cmd_show(args):
    print(summary(load(args.run_dir)))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--source", required=True)
    p.add_argument("--jira", required=True)
    p.add_argument("--qase", required=True)
    p.add_argument("--publish", choices=["no", "after_approval"], default="no")
    p.add_argument("--conventions")
    p = sub.add_parser("set")
    p.add_argument("--stage", required=True, choices=[s for s, _ in STAGES])
    p.add_argument("--status", required=True, choices=STATUSES)
    p.add_argument("--note")
    p.add_argument("--fix-cycle", action="store_true")
    p = sub.add_parser("decide")
    p.add_argument("--type", required=True, choices=list(DECISIONS))
    p.add_argument("--decision", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--note")
    p = sub.add_parser("finish")
    p.add_argument("--status", required=True, choices=FINAL)
    p.add_argument("--note")
    sub.add_parser("show")
    for sp in sub.choices.values():
        sp.add_argument("--run-dir", required=True, type=Path)
    args = parser.parse_args()
    return {"init": cmd_init, "set": cmd_set, "decide": cmd_decide, "finish": cmd_finish, "show": cmd_show}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
