"""Общая часть интеграций: HTTP с ретраями, классификация ошибок, работа с каталогом запуска.

Только стандартная библиотека Python 3.9+, чтобы MCP-сервер запускался без установки пакетов.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
USER_AGENT = "qa-design-multi-agent/1.0"


class ToolError(Exception):
    """Ошибка инструмента, понятная агенту.

    kind: config | validation | auth | not_found | conflict | rate_limit | unavailable | network | precondition | empty_source
    retryable: имеет ли смысл повторять тот же вызов позже.
    """

    def __init__(self, kind, message, status=None, retryable=False, details=None):
        super().__init__(message)
        self.kind, self.message, self.status = kind, message, status
        self.retryable, self.details = retryable, details

    def as_dict(self):
        out = {"error": self.kind, "message": self.message, "retryable": self.retryable}
        if self.status is not None:
            out["http_status"] = self.status
        if self.details:
            out["details"] = self.details
        return out


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def env(name, default=None, required=True):
    value = os.environ.get(name, "").strip() or default
    if required and not value:
        raise ToolError("config", f"Не задана переменная окружения {name}. См. .env.example и README.")
    return value


def atlassian_site():
    """Адрес сайта Atlassian без суффикса /wiki: из него строятся адреса Jira и Confluence."""
    site = env("ATLASSIAN_BASE_URL", required=False)
    if not site:
        return None
    site = site.rstrip("/")
    return site[:-5] if site.endswith("/wiki") else site


def basic_auth(user, token):
    return "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()


def _backoff_base():
    try:
        return float(os.environ.get("QA_TOOLS_BACKOFF_SECONDS", "1"))
    except ValueError:
        return 1.0


def _classify(status, body_text):
    snippet = (body_text or "")[:500]
    if status in (400, 422):
        return ToolError("validation", f"Внешняя система отклонила запрос ({status}): {snippet}", status)
    if status in (401, 403):
        return ToolError("auth", f"Нет доступа ({status}). Проверьте токен и права пользователя.", status)
    if status == 404:
        return ToolError("not_found", f"Объект не найден (404): {snippet}", status)
    if status == 409:
        return ToolError("conflict", f"Конфликт (409): {snippet}", status)
    if status == 429:
        return ToolError("rate_limit", "Превышен лимит запросов (429).", status, retryable=True)
    if status in RETRYABLE_STATUS:
        return ToolError("unavailable", f"Сервис временно недоступен ({status}).", status, retryable=True)
    return ToolError("http", f"Неожиданный ответ ({status}): {snippet}", status)


def http_json(method, url, *, headers=None, params=None, body=None, timeout=30, retries=3, retry=True):
    """Запрос с JSON-ответом.

    retry=True - повторять временные ошибки (429, 5xx, таймаут) с растущей паузой.
    Для операций записи передаётся retry=False: повтор решает вызывающий код после проверки,
    не выполнилась ли операция (см. create_idempotent).
    """
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    attempts = retries if retry else 1
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err = _classify(exc.code, exc.read().decode("utf-8", "replace"))
            wait = exc.headers.get("Retry-After") if exc.headers else None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
            err = ToolError("network", f"Сетевая ошибка или таймаут: {getattr(exc, 'reason', exc)}", retryable=True)
            wait = None
        if not err.retryable or attempt == attempts:
            raise err
        try:
            pause = float(wait) if wait else _backoff_base() * 2 ** (attempt - 1)
        except ValueError:
            pause = _backoff_base() * 2 ** (attempt - 1)
        time.sleep(min(pause, 30))
    raise ToolError("network", "Запрос не выполнен")  # недостижимо


def create_idempotent(find, create, attempts=3):
    """Создание без дублей: перед каждой попыткой ищем уже созданный объект.

    find() -> объект или None; create() -> объект. Возвращает (объект, "existing" | "created").
    Если ответ на создание потерян (таймаут, 5xx), следующая попытка сначала найдёт созданный объект.
    """
    last = None
    for attempt in range(1, attempts + 1):
        found = find()
        if found is not None:
            return found, "existing"
        try:
            return create(), "created"
        except ToolError as exc:
            last = exc
            if not exc.retryable or attempt == attempts:
                raise
            time.sleep(_backoff_base() * 2 ** (attempt - 1))
    raise last


# ---------- каталог запуска ----------

def artifacts_root():
    custom = os.environ.get("QA_ARTIFACTS_DIR", "").strip()
    return Path(custom).resolve() if custom else PROJECT_ROOT / "artifacts"


def run_dir(run_id, must_exist=True):
    if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id):
        raise ToolError("validation", "run_id: только латиница, цифры, '.', '_', '-', до 64 символов")
    path = artifacts_root() / run_id
    if must_exist and not path.is_dir():
        raise ToolError("precondition", f"Нет каталога запуска artifacts/{run_id}. Оркестратор создаёт его на шаге Preflight.")
    return path


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ToolError("precondition", f"Нет файла {Path(path).name}")
    except json.JSONDecodeError as exc:
        raise ToolError("precondition", f"{Path(path).name} не является корректным JSON: {exc}")


def write_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def label_safe(value):
    """Метка без пробелов и спецсимволов: подходит для Jira labels и тегов Qase."""
    return re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-")


def check_publication_preconditions(rdir, artifact_file, gate_id):
    """Детерминированная защита публикации, которую модель не может обойти:

    1. QG1 и Gate этого артефакта пройдены в последнем 04-quality-gates.json;
    2. артефакт не менялся после проверки (sha256 совпадает с записанным валидатором);
    3. в run-state.json записано решение человека approve по публикации.
    Возвращает (ошибки, approval).
    """
    problems = []
    qg_path = rdir / "04-quality-gates.json"
    if not qg_path.is_file():
        return ["нет 04-quality-gates.json: Quality Gates не запускались"], None
    qg = read_json(qg_path)
    gates = {g["id"]: g["status"] for g in qg.get("gates", [])}
    for gid in ("QG1", gate_id):
        if gates.get(gid) != "pass":
            problems.append(f"{gid} не пройден (статус: {gates.get(gid, 'не проверялся')})")
    expected = qg.get("artifact_sha256", {}).get(artifact_file)
    actual = sha256_file(rdir / artifact_file) if (rdir / artifact_file).is_file() else None
    if actual is None:
        problems.append(f"нет файла {artifact_file}")
    elif expected != actual:
        problems.append(f"{artifact_file} изменён после проверки Quality Gates: перезапустите проверку")
    approval = None
    state_path = rdir / "run-state.json"
    if state_path.is_file():
        state = read_json(state_path)
        decisions = [d for d in state.get("decisions", []) if d.get("type") == "publication"]
        if decisions and decisions[-1].get("decision") == "approve":
            approval = decisions[-1]
    if approval is None:
        problems.append("нет решения человека о публикации (run_state.py decide --type publication --decision approve)")
    return problems, approval
