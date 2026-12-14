"""Автотесты детерминированной части системы: MCP-серверы, Quality Gates, State, отчёт.

LLM-агенты здесь не запускаются. Проверяется всё, через что агенты получают данные и
что защищает внешние системы: протокол MCP, снимок источника, план и публикация с
идемпотентностью, Partial Failure, защита от публикации непроверенного артефакта.

Запуск из корня репозитория:
    python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "sample-run"
sys.path.insert(0, str(ROOT / "tests"))

import fake_services  # noqa: E402

PAGE_STORAGE = (
    "<h2>Восстановление пароля</h2><ol>"
    "<li><p>На экране входа есть ссылка «Забыли пароль?», ведущая на форму восстановления.</p></li>"
    "<li><p>Пользователь вводит email. Если email зарегистрирован, система отправляет письмо со ссылкой для сброса пароля.</p></li>"
    "<li><p>Ссылка действует 30 минут и может быть использована один раз.</p></li>"
    "<li><p>Новый пароль: от 8 до 64 символов, минимум одна буква и одна цифра.</p></li>"
    "<li><p>После успешной смены пароля все активные сессии пользователя завершаются.</p></li>"
    "<li><p>Система должна быстро реагировать на запрос восстановления.</p></li>"
    "<li><p>Количество запросов восстановления ограничено.</p></li></ol>"
    '<p>Термины: <ac:link><ri:page ri:content-title="Глоссарий"/></ac:link>.</p>'
)


class Mcp:
    """Минимальный MCP-клиент поверх stdio, как у OpenCode."""

    def __init__(self, system, env):
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "integrations" / "qa_mcp_server.py"), "--system", system],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=env, cwd=ROOT)
        self.next_id = 0
        init = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "0"}})
        assert init["result"]["protocolVersion"] == "2025-06-18"
        self.notify("notifications/initialized")

    def notify(self, method):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None):
        self.next_id += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        assert reply["id"] == self.next_id
        return reply

    def call(self, name, **arguments):
        result = self.request("tools/call", {"name": name, "arguments": arguments})["result"]
        return json.loads(result["content"][0]["text"]), result["isError"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=5)
        self.proc.stdout.close()
        self.proc.stderr.close()


def script(*args, check=True):
    proc = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError(f"{args} -> {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


class FlowTest(unittest.TestCase):
    run_id = "demo-run"

    def setUp(self):
        self.server, self.fake = fake_services.start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.tmp = Path(tempfile.mkdtemp())
        self.artifacts = self.tmp / "artifacts"
        self.env = {**os.environ, "ATLASSIAN_BASE_URL": base, "ATLASSIAN_EMAIL": "qa@example.com",
                    "ATLASSIAN_API_TOKEN": "atl-token", "QASE_API_URL": base + "/v1", "QASE_API_TOKEN": "qase-token",
                    "QA_ARTIFACTS_DIR": str(self.artifacts), "QA_TOOLS_BACKOFF_SECONDS": "0"}
        self.fake.pages["65537"] = {"title": "Восстановление пароля", "version": 3, "storage": PAGE_STORAGE}
        self.rdir = self.artifacts / self.run_id
        self.clients = {}

    def tearDown(self):
        for client in self.clients.values():
            client.close()
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp)

    def mcp(self, system):
        if system not in self.clients:
            self.clients[system] = Mcp(system, self.env)
        return self.clients[system]

    def state(self, *args, check=True):
        return script("scripts/run_state.py", args[0], "--run-dir", str(self.rdir), *args[1:], check=check)

    def prepare_design(self):
        """Запуск до пройденных Quality Gates: снимок через MCP, артефакты агентов из фикстуры."""
        self.state("init", "--source", "65537", "--jira", "DEMO", "--qase", "DEMO", "--publish", "after_approval")
        snap, err = self.mcp("confluence").call("snapshot_page", run_id=self.run_id,
                                                page="https://site.atlassian.net/wiki/spaces/QA/pages/65537/Reset")
        self.assertFalse(err, snap)
        for name in ("01-requirement-review.json", "02-task-design.json", "03-test-design.json"):
            data = json.loads((FIXTURE / name).read_text(encoding="utf-8"))
            data["run_id"] = self.run_id
            if "input_artifact" in data:
                data["input_artifact"]["run_id"] = self.run_id
                data["target"]["project"] = "DEMO"
            else:
                data["source"].update(page_id="65537", version="3", title="Восстановление пароля")
            (self.rdir / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        script("scripts/validate_artifacts.py", "--run-dir", str(self.rdir), "--stage", "all")
        return snap

    # ---------- протокол и снимок ----------

    def test_protocol_and_tool_lists(self):
        names = {s: [t["name"] for t in self.mcp(s).request("tools/list")["result"]["tools"]]
                 for s in ("confluence", "jira", "qase")}
        self.assertEqual(names["confluence"], ["snapshot_page"])
        self.assertEqual(names["jira"], ["get_project_meta", "plan_publication", "publish_tasks"])
        self.assertEqual(names["qase"], ["get_project_meta", "plan_publication", "publish_test_model"])
        self.assertEqual(self.mcp("jira").request("resources/list")["result"], {"resources": []})
        self.assertEqual(self.mcp("jira").request("unknown/method")["error"]["code"], -32601)
        result, err = self.mcp("jira").call("plan_publication")
        self.assertTrue(err)
        self.assertEqual(result["error"], "validation")

    def test_snapshot_and_review_gate(self):
        snap = self.prepare_design()
        self.assertEqual((snap["page_id"], snap["version"]), ("65537", "3"))
        self.assertEqual(snap["referenced_pages_not_included"], [{"title": "Глоссарий", "space_key": None}])
        text = (self.rdir / "00-source-requirements.md").read_text(encoding="utf-8")
        self.assertIn("7. Количество запросов восстановления ограничено.", text)
        review = json.loads((self.rdir / "01-requirement-review.json").read_text(encoding="utf-8"))
        review["source"]["version"] = "4"
        (self.rdir / "01-requirement-review.json").write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
        proc = script("scripts/validate_artifacts.py", "--run-dir", str(self.rdir), "--stage", "review", check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("source.version", proc.stdout)

    def test_snapshot_errors(self):
        self.state("init", "--source", "1", "--jira", "DEMO", "--qase", "DEMO")
        self.fake.pages["2"] = {"title": "Пустая", "version": 1, "storage": "<p> </p>"}
        result, err = self.mcp("confluence").call("snapshot_page", run_id=self.run_id, page="2")
        self.assertTrue(err)
        self.assertEqual(result["error"], "empty_source")
        result, err = self.mcp("confluence").call("snapshot_page", run_id=self.run_id, page="999")
        self.assertEqual(result["error"], "not_found")
        result, err = self.mcp("confluence").call("snapshot_page", run_id="../etc", page="65537")
        self.assertEqual(result["error"], "validation")
        self.assertFalse((self.rdir / "00-source-requirements.md").exists())

    # ---------- Jira ----------

    def test_jira_publication_is_guarded_idempotent_and_linked(self):
        self.prepare_design()
        jira = self.mcp("jira")
        plan, err = jira.call("plan_publication", run_id=self.run_id)
        self.assertFalse(err, plan)
        self.assertTrue(plan["ready"])
        self.assertIn("ещё нет", plan["human_approval"])
        self.assertEqual([i["action"] for i in plan["items"]], ["будет создана"] * 5)

        result, err = jira.call("publish_tasks", run_id=self.run_id)
        self.assertTrue(err)
        self.assertEqual(result["error"], "precondition")
        self.assertEqual(self.fake.create_calls["jira_issue"], 0)

        self.state("decide", "--type", "publication", "--decision", "approve", "--by", "Tester")
        self.fake.lost_response_labels.add("qa-task-003")
        result, err = jira.call("publish_tasks", run_id=self.run_id)
        self.assertFalse(err, result)
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(self.fake.issues), 5, "потерянный ответ не должен приводить к дублю")
        self.assertEqual((result["created_in_this_call"], result["found_existing_in_this_call"]), (4, 1))
        self.assertEqual(result["links"]["ok"], 3)
        mapping = result["mapping"]
        self.assertIn((mapping["TASK-002"], mapping["TASK-003"]), self.fake.links, "TASK-002 blocks TASK-003")
        child = self.fake.issues[mapping["TASK-002"]]["fields"]
        self.assertEqual(child["parent"], {"key": mapping["TASK-001"]})
        self.assertIn("qa-run-demo-run", child["labels"])

        again, err = jira.call("publish_tasks", run_id=self.run_id)
        self.assertFalse(err)
        self.assertEqual((again["created_in_this_call"], again["published_total"]), (0, 5))
        self.assertEqual((len(self.fake.issues), len(self.fake.links)), (5, 3))

    def test_jira_partial_failure_and_resume(self):
        self.prepare_design()
        self.state("decide", "--type", "publication", "--decision", "approve", "--by", "Tester")
        self.fake.reject_labels.add("qa-task-004")
        jira = self.mcp("jira")
        result, _ = jira.call("publish_tasks", run_id=self.run_id)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([f["local_id"] for f in result["failed"]], ["TASK-004"])
        self.assertEqual(len(self.fake.issues), 4)
        self.assertEqual(len(result["links"]["failed"]), 1)

        self.fake.reject_labels.clear()
        result, _ = jira.call("publish_tasks", run_id=self.run_id)
        self.assertEqual(result["status"], "success")
        self.assertEqual((result["created_in_this_call"], len(self.fake.issues), len(self.fake.links)), (1, 5, 3))

    def test_jira_metadata_mismatch_blocks_publication(self):
        self.prepare_design()
        self.state("decide", "--type", "publication", "--decision", "approve", "--by", "Tester")
        self.fake.issue_types = [t for t in self.fake.issue_types if t["name"] != "Epic"]
        self.fake.required_fields["2"] = [{"fieldId": "customfield_1", "name": "Team", "required": True, "hasDefaultValue": False}]
        jira = self.mcp("jira")
        plan, _ = jira.call("plan_publication", run_id=self.run_id)
        self.assertFalse(plan["ready"])
        self.assertTrue(any("Epic" in p for p in plan["blocking_problems"]))
        self.assertTrue(any("Team" in p for p in plan["blocking_problems"]))
        result, err = jira.call("publish_tasks", run_id=self.run_id)
        self.assertTrue(err)
        self.assertEqual(self.fake.create_calls["jira_issue"], 0)

    # ---------- Qase ----------

    def test_qase_publication_and_tamper_protection(self):
        self.prepare_design()
        self.state("decide", "--type", "publication", "--decision", "approve", "--by", "Tester")
        self.fake.suites.append({"id": 1, "title": "Восстановление пароля", "parent_id": None})
        qase = self.mcp("qase")

        path = self.rdir / "03-test-design.json"
        original = path.read_text(encoding="utf-8")
        path.write_text(original.replace("Passw0rdTest", "Passw0rdTest2"), encoding="utf-8")
        result, err = qase.call("publish_test_model", run_id=self.run_id)
        self.assertTrue(err)
        self.assertIn("изменён после проверки", result["message"])
        path.write_text(original, encoding="utf-8")

        title = "Смена пароля по действующей ссылке"
        self.fake.lost_response_titles.add(title)
        result, err = qase.call("publish_test_model", run_id=self.run_id)
        self.assertFalse(err, result)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["suites_in_this_call"], {"created": 4, "reused_or_found": 1})
        self.assertEqual(result["cases_in_this_call"], {"created": 16, "found_existing": 1})
        self.assertEqual(len(self.fake.cases), 17, "потерянный ответ не должен приводить к дублю")
        self.assertEqual(sum(1 for c in self.fake.cases if c["title"] == title), 1)

        again, _ = qase.call("publish_test_model", run_id=self.run_id)
        self.assertEqual((again["cases_in_this_call"]["created"], again["cases_published_total"]), (0, 17))
        self.assertEqual((len(self.fake.cases), len(self.fake.suites)), (17, 5))

    # ---------- State и отчёт ----------

    def test_state_report_and_success_guard(self):
        self.prepare_design()
        for stage in ("requirement_review", "qg1", "task_design", "test_design", "qg_design", "report"):
            self.state("set", "--stage", stage, "--status", "done")
        proc = self.state("finish", "--status", "SUCCESS", check=False)
        self.assertEqual(proc.returncode, 1, "без решения о публикации успех ставить нельзя")
        self.assertIn("approval", proc.stderr)

        self.state("decide", "--type", "publication", "--decision", "approve", "--by", "Tester")
        self.mcp("jira").call("publish_tasks", run_id=self.run_id)
        self.mcp("qase").call("publish_test_model", run_id=self.run_id)
        for stage in ("publish_jira", "publish_qase"):
            self.state("set", "--stage", stage, "--status", "done")
        script("scripts/build_report.py", "--run-dir", str(self.rdir))
        self.state("finish", "--status", "SUCCESS")
        self.state("set", "--stage", "final_report", "--status", "done")
        script("scripts/build_report.py", "--run-dir", str(self.rdir))

        report = (self.rdir / "05-final-report.md").read_text(encoding="utf-8")
        self.assertIn("статус запуска: **SUCCESS**", report)
        self.assertIn("| TASK-003 | Story | Задать новый пароль по ссылке из письма |", report)
        self.assertIn("DEMO-", report)
        self.assertIn("Ответить на ISS-003 (major)", report)
        self.assertIn("publication: `approve`, Tester", report)

    def test_scope_decision_written_to_review(self):
        self.prepare_design()
        self.state("decide", "--type", "scope", "--decision", "proceed_with_exclusions", "--by", "Tester", "--note", "без REQ-007")
        review = json.loads((self.rdir / "01-requirement-review.json").read_text(encoding="utf-8"))
        self.assertEqual(review["scope_decision"]["decided_by"], "Tester")
        script("scripts/validate_artifacts.py", "--run-dir", str(self.rdir), "--stage", "review")

    def test_resume_keeps_state(self):
        self.state("init", "--source", "65537", "--jira", "DEMO", "--qase", "DEMO")
        self.state("set", "--stage", "requirement_review", "--status", "in_progress")
        proc = self.state("init", "--source", "65537", "--jira", "DEMO", "--qase", "DEMO")
        self.assertIn("RESUME", proc.stdout)
        self.assertIn("next: requirement_review", proc.stdout)


if __name__ == "__main__":
    unittest.main()
