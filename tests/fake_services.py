"""Фейковые Confluence, Jira и Qase для автотестов интеграций.

Реализует только те эндпоинты, которые вызывают инструменты, и умеет имитировать сбои:
потерянный ответ после фактического создания объекта (проверка идемпотентности) и
ошибку валидации для конкретного объекта (проверка Partial Failure).
"""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


class State:
    def __init__(self):
        self.pages = {}
        self.jira_projects = {"DEMO": {"id": "10000", "name": "Demo", "style": "next-gen"}}
        self.issue_types = [
            {"id": "1", "name": "Epic", "subtask": False, "hierarchyLevel": 1},
            {"id": "2", "name": "Story", "subtask": False, "hierarchyLevel": 0},
            {"id": "3", "name": "Task", "subtask": False, "hierarchyLevel": 0},
            {"id": "4", "name": "Subtask", "subtask": True, "hierarchyLevel": -1},
        ]
        self.required_fields = {}            # issue type id -> [field]
        self.issues = {}                     # key -> issue
        self.links = []                      # (inward, outward): inward blocks outward
        self.qase_projects = {"DEMO": {"title": "Demo"}}
        self.suites, self.cases = [], []
        self.lost_response_labels = set()    # Jira: создать, но ответить 503 (однократно)
        self.reject_labels = set()           # Jira: ответить 400 для задачи с этой меткой
        self.lost_response_titles = set()    # Qase: создать кейс, но ответить 502 (однократно)
        self.create_calls = {"jira_issue": 0, "qase_case": 0, "qase_suite": 0, "jira_link": 0}
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    state: State = None

    def log_message(self, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def _auth(self, qase):
        if qase:
            return self.headers.get("Token") == "qase-token"
        return (self.headers.get("Authorization") or "").startswith("Basic ")

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def _route(self, method):
        url = urlparse(self.path)
        path, q = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        qase = path.startswith("/v1/")
        if not self._auth(qase):
            return self._send(401, {"message": "unauthorized"})
        with self.state.lock:
            try:
                code, payload = (self._qase if qase else self._atlassian)(method, path, q)
            except KeyError as exc:
                code, payload = 404, {"errorMessages": [f"not found {exc}"]}
        self._send(code, payload)

    # ---------- Confluence + Jira ----------
    def _atlassian(self, method, path, q):
        st = self.state
        m = re.fullmatch(r"/wiki/api/v2/pages/(\d+)", path)
        if m:
            page = st.pages[m.group(1)]
            return 200, {"id": m.group(1), "title": page["title"], "version": {"number": page["version"]},
                         "body": {"storage": {"value": page["storage"]}}, "_links": {"webui": f"/spaces/QA/pages/{m.group(1)}"}}
        m = re.fullmatch(r"/rest/api/3/project/(\w+)", path)
        if m:
            p = st.jira_projects[m.group(1)]
            return 200, {"key": m.group(1), **p, "issueTypes": st.issue_types}
        m = re.fullmatch(r"/rest/api/3/issue/createmeta/(\w+)/issuetypes", path)
        if m:
            st.jira_projects[m.group(1)]
            return 200, {"issueTypes": st.issue_types, "total": len(st.issue_types)}
        m = re.fullmatch(r"/rest/api/3/issue/createmeta/(\w+)/issuetypes/(\d+)", path)
        if m:
            base = [{"fieldId": "summary", "name": "Summary", "required": True, "hasDefaultValue": False},
                    {"fieldId": "reporter", "name": "Reporter", "required": True, "hasDefaultValue": True}]
            return 200, {"fields": base + st.required_fields.get(m.group(2), [])}
        if path == "/rest/api/3/priority/search":
            return 200, {"values": [{"name": n} for n in ("Highest", "High", "Medium", "Low", "Lowest")]}
        if path == "/rest/api/3/issueLinkType":
            return 200, {"issueLinkTypes": [{"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}]}
        if path == "/rest/api/3/search/jql":
            labels = re.findall(r'labels = "([^"]+)"', unquote(q.get("jql", "")))
            found = [i for i in st.issues.values() if all(l in i["fields"]["labels"] for l in labels)]
            return 200, {"issues": [{"key": i["key"], "id": i["id"], "fields": {"summary": i["fields"]["summary"]}} for i in found]}
        if path == "/rest/api/3/issue" and method == "POST":
            return self._create_issue(self._body()["fields"])
        m = re.fullmatch(r"/rest/api/3/issue/([A-Z]+-\d+)", path)
        if m:
            key = m.group(1)
            st.issues[key]
            links = [{"type": {"name": "Blocks"}, "inwardIssue": {"key": a}} for a, b in st.links if b == key]
            links += [{"type": {"name": "Blocks"}, "outwardIssue": {"key": b}} for a, b in st.links if a == key]
            return 200, {"key": key, "fields": {"issuelinks": links}}
        if path == "/rest/api/3/issueLink" and method == "POST":
            body = self._body()
            st.issues[body["inwardIssue"]["key"]], st.issues[body["outwardIssue"]["key"]]
            st.links.append((body["inwardIssue"]["key"], body["outwardIssue"]["key"]))
            st.create_calls["jira_link"] += 1
            return 201, {}
        return 404, {"errorMessages": [f"no route {method} {path}"]}

    def _create_issue(self, fields):
        st = self.state
        st.create_calls["jira_issue"] += 1
        project = fields["project"]["key"]
        st.jira_projects[project]
        types = {t["id"]: t for t in st.issue_types}
        if fields["issuetype"]["id"] not in types:
            return 400, {"errors": {"issuetype": "invalid"}}
        if fields.get("description", {}).get("type") != "doc":
            return 400, {"errors": {"description": "ADF required"}}
        if any(l in st.reject_labels for l in fields["labels"]):
            return 400, {"errors": {"summary": "rejected by test"}}
        if "parent" in fields:
            st.issues[fields["parent"]["key"]]
        key = f"{project}-{len(st.issues) + 1}"
        st.issues[key] = {"key": key, "id": str(10000 + len(st.issues)), "fields": fields}
        lost = [l for l in fields["labels"] if l in st.lost_response_labels]
        if lost:
            st.lost_response_labels -= set(lost)
            return 503, {"errorMessages": ["upstream timeout (issue was created)"]}
        return 201, {"key": key, "id": st.issues[key]["id"]}

    # ---------- Qase ----------
    def _qase(self, method, path, q):
        st = self.state
        m = re.fullmatch(r"/v1/project/(\w+)", path)
        if m:
            p = st.qase_projects[m.group(1)]
            return 200, {"status": True, "result": {"code": m.group(1), "title": p["title"], "counts": {"cases": len(st.cases)}}}
        m = re.fullmatch(r"/v1/suite/(\w+)", path)
        if m:
            st.qase_projects[m.group(1)]
            if method == "POST":
                body = self._body()
                st.create_calls["qase_suite"] += 1
                if body.get("parent_id") and not any(s["id"] == body["parent_id"] for s in st.suites):
                    return 400, {"status": False, "errorMessage": "parent not found"}
                suite = {"id": len(st.suites) + 1, "title": body["title"], "parent_id": body.get("parent_id")}
                st.suites.append(suite)
                return 200, {"status": True, "result": {"id": suite["id"]}}
            return 200, self._page(st.suites, q)
        m = re.fullmatch(r"/v1/case/(\w+)", path)
        if m:
            st.qase_projects[m.group(1)]
            if method == "POST":
                return self._create_case(self._body())
            search = q.get("search", "").lower()
            return 200, self._page([c for c in st.cases if search in c["title"].lower()], q)
        return 404, {"status": False, "errorMessage": f"no route {method} {path}"}

    def _page(self, items, q):
        offset, limit = int(q.get("offset", 0)), int(q.get("limit", 10))
        chunk = items[offset:offset + limit]
        return {"status": True, "result": {"total": len(items), "filtered": len(items), "count": len(chunk), "entities": chunk}}

    def _create_case(self, body):
        st = self.state
        st.create_calls["qase_case"] += 1
        if not any(s["id"] == body.get("suite_id") for s in st.suites):
            return 400, {"status": False, "errorMessage": "suite not found"}
        if body.get("priority") not in (1, 2, 3) or not body.get("steps"):
            return 422, {"status": False, "errorMessage": "invalid case"}
        case = {"id": len(st.cases) + 1, "title": body["title"], "suite_id": body["suite_id"],
                "tags": [{"title": t, "internal_id": n} for n, t in enumerate(body.get("tags", []))]}
        st.cases.append(case)
        if body["title"] in st.lost_response_titles:
            st.lost_response_titles.discard(body["title"])
            return 502, {"status": False, "errorMessage": "bad gateway (case was created)"}
        return 200, {"status": True, "result": {"id": case["id"]}}


def start():
    state = State()
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state
