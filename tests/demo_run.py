#!/usr/bin/env python3
"""Демо-прогон на тестовом стенде: examples/demo-run/.

Что настоящее: MCP-серверы (по протоколу, как из OpenCode), State, Quality Gates, план и
публикация с журналами, итоговый отчёт.
Что подставлено: Confluence, Jira и Qase - фейковые сервисы из tests/fake_services.py;
артефакты 01-03 вместо LLM-агентов взяты из образца tests/fixtures/sample-run.

Для наглядности в Jira и Qase имитируется потерянный ответ на создание одного объекта:
в журнале этот объект будет отмечен как найденный (existing), а не созданный повторно.

Запуск из корня репозитория:
    python3 tests/demo_run.py
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import fake_services  # noqa: E402
from test_flow import FIXTURE, PAGE_STORAGE, Mcp  # noqa: E402

RUN_ID = "demo-run"
OUT = ROOT / "examples"
NOTE = "артефакт из образца tests/fixtures (LLM-агент на стенде не запускался)"


def sh(*args):
    proc = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True)
    print(f"$ python3 {' '.join(args)}\n{proc.stdout}{proc.stderr}")
    if proc.returncode not in (0,):
        raise SystemExit(f"команда завершилась с кодом {proc.returncode}")


def state(*args):
    sh("scripts/run_state.py", args[0], "--run-dir", f"examples/{RUN_ID}", *args[1:])


def call(client, tool, **arguments):
    result, is_error = client.call(tool, **arguments)
    print(f"> {tool}({arguments}) -> isError={is_error}\n{json.dumps(result, ensure_ascii=False, indent=2)[:1500]}\n")
    if is_error:
        raise SystemExit(f"{tool}: {result}")
    return result


def main():
    rdir = OUT / RUN_ID
    if rdir.exists():
        shutil.rmtree(rdir)
    server, fake = fake_services.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    fake.pages["65537"] = {"title": "Восстановление пароля", "version": 3, "storage": PAGE_STORAGE}
    os.environ.update({"ATLASSIAN_BASE_URL": base, "ATLASSIAN_EMAIL": "demo@example.com", "ATLASSIAN_API_TOKEN": "demo",
                       "QASE_API_URL": base + "/v1", "QASE_API_TOKEN": "qase-token",
                       "QA_ARTIFACTS_DIR": str(OUT), "QA_TOOLS_BACKOFF_SECONDS": "0"})
    clients = {s: Mcp(s, dict(os.environ)) for s in ("confluence", "jira", "qase")}
    try:
        state("init", "--source", "65537", "--jira", "DEMO", "--qase", "DEMO", "--publish", "after_approval")

        state("set", "--stage", "requirement_review", "--status", "in_progress")
        call(clients["confluence"], "snapshot_page", run_id=RUN_ID, page=f"{base}/wiki/spaces/QA/pages/65537/Reset")
        for name in ("01-requirement-review.json", "02-task-design.json", "03-test-design.json"):
            data = json.loads((FIXTURE / name).read_text(encoding="utf-8"))
            data["run_id"] = RUN_ID
            if "input_artifact" in data:
                data["input_artifact"]["run_id"] = RUN_ID
                data["target"]["project"] = "DEMO"
            else:
                data["source"].update(page_id="65537", version="3", title="Восстановление пароля")
            (rdir / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        state("set", "--stage", "requirement_review", "--status", "done", "--note", NOTE)

        state("set", "--stage", "qg1", "--status", "in_progress")
        sh("scripts/validate_artifacts.py", "--run-dir", f"examples/{RUN_ID}", "--stage", "review")
        state("set", "--stage", "qg1", "--status", "done")

        for stage in ("task_design", "test_design"):
            state("set", "--stage", stage, "--status", "in_progress")
            state("set", "--stage", stage, "--status", "done", "--note", NOTE)
        state("set", "--stage", "qg_design", "--status", "in_progress")
        sh("scripts/validate_artifacts.py", "--run-dir", f"examples/{RUN_ID}", "--stage", "all")
        state("set", "--stage", "qg_design", "--status", "done")

        state("set", "--stage", "report", "--status", "in_progress")
        sh("scripts/build_report.py", "--run-dir", f"examples/{RUN_ID}")
        state("set", "--stage", "report", "--status", "done")

        state("set", "--stage", "approval", "--status", "waiting_human")
        call(clients["jira"], "plan_publication", run_id=RUN_ID)
        call(clients["qase"], "plan_publication", run_id=RUN_ID)
        state("decide", "--type", "publication", "--decision", "approve", "--by", "demo-stand",
              "--note", "решение записано скриптом демо-прогона")

        fake.lost_response_labels.add("qa-task-003")
        fake.lost_response_titles.add("Смена пароля по действующей ссылке")
        for stage, system, tool in (("publish_jira", "jira", "publish_tasks"), ("publish_qase", "qase", "publish_test_model")):
            state("set", "--stage", stage, "--status", "in_progress")
            result = call(clients[system], tool, run_id=RUN_ID)
            state("set", "--stage", stage, "--status", "done" if result["status"] == "success" else "failed",
                  "--note", f"журнал: {result['status']}")

        state("set", "--stage", "final_report", "--status", "in_progress")
        state("finish", "--status", "SUCCESS", "--note", "демо-прогон на тестовом стенде")
        sh("scripts/build_report.py", "--run-dir", f"examples/{RUN_ID}")
        state("set", "--stage", "final_report", "--status", "done")
        print(f"Готово: {rdir.relative_to(ROOT)}")
    finally:
        for client in clients.values():
            client.close()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
