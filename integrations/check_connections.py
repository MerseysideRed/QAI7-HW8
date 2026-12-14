#!/usr/bin/env python3
"""Проверка доступа к Confluence, Jira и Qase до запуска агентов (только чтение).

Использование:
    python3 integrations/check_connections.py --page <ID или ссылка> --jira <KEY> --qase <CODE>

Ничего не создаёт и не пишет. Помогает найти ошибку токена или адреса до того, как будут
потрачены вызовы модели.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import ToolError  # noqa: E402
import confluence_tools  # noqa: E402
import jira_tools  # noqa: E402
import qase_tools  # noqa: E402


def check(name, fn):
    try:
        print(f"[ok]   {name}: {fn()}")
        return True
    except ToolError as exc:
        print(f"[fail] {name}: {exc.kind}: {exc.message}")
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--page", required=True)
    parser.add_argument("--jira", required=True)
    parser.add_argument("--qase", required=True)
    args = parser.parse_args()

    def page():
        p = confluence_tools.fetch_page(args.page)
        return f"'{p['title']}', версия {p['version']}, {len(p['text'])} символов текста"

    def jira():
        m = jira_tools.get_project_meta(args.jira)
        types = ", ".join(t["name"] for t in m["issue_types"])
        required = sorted({f["name"] for t in m["issue_types"] for f in t["required_fields_without_default"]})
        return (f"проект {m['project']['key']} '{m['project']['name']}', типы: {types}"
                + (f"; обязательные поля без значения по умолчанию: {', '.join(required)}" if required else ""))

    def qase():
        m = qase_tools.get_project_meta(args.qase)
        return f"проект {m['project']['code']} '{m['project']['title']}', сьютов: {len(m['suites'])}"

    results = [check("Confluence", page), check("Jira", jira), check("Qase", qase)]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
