#!/usr/bin/env python3
"""MCP-сервер (stdio) с инструментами Confluence, Jira или Qase.

Запуск: python3 integrations/qa_mcp_server.py --system confluence|jira|qase

Каждая система поднимается отдельным сервером, поэтому в OpenCode инструменты получают префикс
системы (confluence_*, jira_*, qase_*) и права выдаются агентам по префиксу.
Протокол: JSON-RPC 2.0, одно сообщение на строку. Логи пишутся только в stderr.
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import ToolError  # noqa: E402

VERSION = "1.0.0"
PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
EMPTY_LISTS = {"resources/list": "resources", "resources/templates/list": "resourceTemplates", "prompts/list": "prompts"}
INSTRUCTIONS = {
    "confluence": "Только чтение Confluence. Снимок страницы требований сохраняется в каталог запуска кодом, без пересказа моделью.",
    "jira": "Метаданные проекта и план публикации - чтение. publish_tasks - запись, только после решения человека и пройденных Quality Gates.",
    "qase": "Структура проекта и план публикации - чтение. publish_test_model - запись, только после решения человека и пройденных Quality Gates.",
}


def load_tools(system):
    if system == "confluence":
        import confluence_tools as module
    elif system == "jira":
        import jira_tools as module
    else:
        import qase_tools as module
    return {t["name"]: t for t in module.TOOLS}


def log(message):
    print(f"[qa-mcp] {message}", file=sys.stderr, flush=True)


def tool_result(payload, is_error=False):
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}], "isError": is_error}


def handle(message, system, tools):
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        requested = params.get("protocolVersion")
        return {
            "protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": f"qa-{system}", "version": VERSION},
            "instructions": INSTRUCTIONS[system],
        }
    if method in ("ping", "logging/setLevel"):
        return {}
    if method in EMPTY_LISTS:  # сервер предоставляет только tools; пустые списки вместо ошибки для клиентов, которые их запрашивают
        return {EMPTY_LISTS[method]: []}
    if method == "tools/list":
        return {"tools": [{k: t[k] for k in ("name", "description", "inputSchema")} for t in tools.values()]}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        tool = tools.get(name)
        if tool is None:
            raise LookupError(f"Неизвестный инструмент {name}")
        missing = [k for k in tool["inputSchema"].get("required", []) if k not in args]
        if missing:
            return tool_result({"error": "validation", "message": f"Не переданы параметры: {', '.join(missing)}", "retryable": False}, True)
        log(f"call {name} {json.dumps(args, ensure_ascii=False)}")
        try:
            return tool_result(tool["handler"](args))
        except ToolError as exc:
            log(f"{name} -> {exc.kind}: {exc.message}")
            return tool_result(exc.as_dict(), True)
        except Exception as exc:  # непредвиденная ошибка возвращается агенту, сервер продолжает работу
            log(traceback.format_exc())
            return tool_result({"error": "internal", "message": f"{type(exc).__name__}: {exc}", "retryable": False}, True)
    raise LookupError(f"Метод не поддерживается: {method}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system", required=True, choices=["confluence", "jira", "qase"])
    system = parser.parse_args().system
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # протокол в UTF-8 независимо от локали терминала
        stream.reconfigure(encoding="utf-8", errors="replace" if stream is sys.stderr else "strict")
    tools = load_tools(system)
    log(f"started system={system} tools={','.join(tools)}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            print(json.dumps(reply), flush=True)
            continue
        if "id" not in message:  # уведомление: ответ не нужен
            continue
        try:
            reply = {"jsonrpc": "2.0", "id": message["id"], "result": handle(message, system, tools)}
        except LookupError as exc:
            reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": str(exc)}}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
