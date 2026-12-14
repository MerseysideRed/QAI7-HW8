"""Confluence: только чтение. Снимок страницы требований в каталог запуска.

Снимок пишет код, а не модель: текст источника не перепечатывается LLM и не искажается.
"""
from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser

from common import ToolError, atlassian_site, basic_auth, env, http_json, now_iso, run_dir, write_json

PAGE_ID_RE = re.compile(r"(?:/pages/(?:edit-v2/)?|pageId=)(\d+)")


def _base():
    site = atlassian_site()
    base = env("CONFLUENCE_BASE_URL", default=(site + "/wiki") if site else None)
    return base.rstrip("/")


def _headers():
    return {"Authorization": basic_auth(env("ATLASSIAN_EMAIL"), env("ATLASSIAN_API_TOKEN"))}


def parse_page_ref(ref):
    ref = str(ref).strip()
    if ref.isdigit():
        return ref
    match = PAGE_ID_RE.search(ref)
    if match:
        return match.group(1)
    raise ToolError("validation", f"Не удалось определить ID страницы из '{ref}'. Передайте числовой ID или ссылку вида .../pages/<id>/...")


class StorageToMarkdown(HTMLParser):
    """Упрощённое преобразование Confluence storage format (XHTML) в Markdown."""

    BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "table", "blockquote", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.lists, self.links = [], [], []
        self.cell, self.row, self.in_table, self.header_row = None, None, 0, False
        self.skip = 0
        self.link_title, self.link_body = None, False

    def _text(self, text):
        if self.skip:
            return
        if self.cell is not None:
            self.cell.append(text)
        else:
            self.out.append(text)

    def _nl(self, n=1):
        """Гарантирует n переводов строки в конце вывода (не добавляет лишних)."""
        if self.cell is not None or not "".join(self.out).strip():
            return
        tail = "".join(self.out[-4:])
        have = len(tail) - len(tail.rstrip("\n"))
        if have < n:
            self.out.append("\n" * (n - have))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("ac:parameter", "ac:emoticon", "ac:image", "ac:placeholder"):
            self.skip += 1
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._nl(2)
            self._text("#" * int(tag[1]) + " ")
        elif tag in ("p", "div", "blockquote"):
            if not self.lists:
                self._nl(2)
        elif tag == "br":
            self._text("\n")
        elif tag in ("ul", "ol"):
            self._nl(1 if self.lists else 2)
            self.lists.append([tag, 0])
        elif tag == "li":
            self._nl()
            kind = self.lists[-1] if self.lists else ["ul", 0]
            kind[1] += 1
            indent = "  " * (len(self.lists) - 1)
            self._text(f"{indent}{kind[1]}. " if kind[0] == "ol" else f"{indent}- ")
        elif tag == "table":
            self.in_table += 1
            self._nl(2)
        elif tag == "tr":
            self.row, self.header_row = [], False
        elif tag in ("td", "th"):
            self.cell = []
            if tag == "th":
                self.header_row = True
        elif tag == "a":
            href = a.get("href", "")
            match = PAGE_ID_RE.search(href)
            if match:
                self.links.append({"page_id": match.group(1), "href": href})
        elif tag == "ri:page":
            title = a.get("ri:content-title")
            if title:
                self.links.append({"title": title, "space_key": a.get("ri:space-key")})
                self.link_title, self.link_body = title, False
        elif tag in ("ac:plain-text-link-body", "ac:link-body"):
            self.link_body = True
        elif tag in ("pre", "ac:plain-text-body"):
            self._nl(2)
            self._text("```\n")

    def handle_endtag(self, tag):
        if tag in ("ac:parameter", "ac:emoticon", "ac:image", "ac:placeholder"):
            self.skip = max(0, self.skip - 1)
            return
        if tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self._nl()
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()).replace("|", "\\|"))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.out.append("| " + " | ".join(self.row) + " |\n")
            if self.header_row:
                self.out.append("|" + "---|" * len(self.row) + "\n")
            self.row = None
        elif tag == "table":
            self.in_table -= 1
            self._nl()
        elif tag in ("pre", "ac:plain-text-body"):
            self._text("\n```")
            self._nl(2)
        elif tag == "ac:link" and self.link_title:
            if not self.link_body:
                self._text(f"[{self.link_title}]")
            self.link_title = None
        elif tag in ("p", "div") and self.lists:
            pass
        elif tag in self.BLOCK:
            self._nl()

    def unknown_decl(self, data):
        if data.startswith("CDATA["):
            self._text(data[6:])

    def handle_data(self, data):
        if self.cell is None and not self.in_table and data.strip() == "" and "\n" in data:
            return
        self._text(data)

    def markdown(self):
        text = "".join(self.out).replace("\xa0", " ")
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() + "\n"


def storage_to_markdown(storage):
    parser = StorageToMarkdown()
    parser.feed(storage or "")
    parser.close()
    return parser.markdown(), parser.links


def fetch_page(page_ref):
    page_id = parse_page_ref(page_ref)
    base = _base()
    data = http_json("GET", f"{base}/api/v2/pages/{page_id}", headers=_headers(), params={"body-format": "storage"})
    storage = ((data.get("body") or {}).get("storage") or {}).get("value", "")
    text, links = storage_to_markdown(storage)
    webui = (data.get("_links") or {}).get("webui", "")
    return {
        "page_id": str(data.get("id", page_id)),
        "title": data.get("title", ""),
        "version": str((data.get("version") or {}).get("number", "")),
        "url": base + webui if webui else f"{base}/pages/viewpage.action?pageId={page_id}",
        "text": text,
        "links": links,
    }


def snapshot_page(run_id, page, linked_pages=None):
    """Сохраняет 00-source-requirements.md и 00-source-meta.json."""
    rdir = run_dir(run_id)
    pages = [fetch_page(page)]
    for ref in linked_pages or []:
        linked = fetch_page(ref)
        if linked["page_id"] != pages[0]["page_id"]:
            pages.append(linked)
    main = pages[0]
    if not main["text"].strip():
        raise ToolError("empty_source", f"Страница {main['page_id']} пустая: требований нет. Снимок не создан.")

    fetched_at = now_iso()
    lines = [
        "# Снимок требований", "",
        "- Источник: Confluence",
        f"- page_id: {main['page_id']}",
        f"- Название: {main['title']}",
        f"- Версия страницы: {main['version']}",
        f"- URL: {main['url']}",
        f"- Получено: {fetched_at} (инструмент confluence_snapshot_page)", "",
    ]
    for i, p in enumerate(pages):
        lines += ["---", ""]
        if i:
            lines += [f"Связанная страница: page_id {p['page_id']}, версия {p['version']}, {p['url']}", ""]
        first_line = p["text"].lstrip().split("\n", 1)[0].lstrip("#").strip()
        if first_line != p["title"].strip():
            lines += [f"## {p['title']}", ""]
        lines += [p["text"]]
    snapshot = "\n".join(lines).rstrip() + "\n"
    (rdir / "00-source-requirements.md").write_text(snapshot, encoding="utf-8")

    meta = {
        "system": "confluence",
        "fetched_at": fetched_at,
        "page_id": main["page_id"],
        "title": main["title"],
        "version": main["version"],
        "url": main["url"],
        "snapshot_path": "00-source-requirements.md",
        "snapshot_sha256": hashlib.sha256(snapshot.encode("utf-8")).hexdigest(),
        "pages": [{k: p[k] for k in ("page_id", "title", "version", "url")} for p in pages],
    }
    write_json(rdir / "00-source-meta.json", meta)

    known = {p["page_id"] for p in pages}
    referenced = [l for l in main["links"] if l.get("page_id") not in known]
    return {
        "status": "ok",
        "snapshot_path": f"artifacts/{run_id}/00-source-requirements.md",
        "meta_path": f"artifacts/{run_id}/00-source-meta.json",
        "page_id": main["page_id"],
        "title": main["title"],
        "version": main["version"],
        "pages_included": len(pages),
        "characters": len(snapshot),
        "referenced_pages_not_included": referenced,
        "hint": "Связанные страницы включаются, только если основная страница прямо называет их частью требований: повторите вызов с linked_pages.",
    }


TOOLS = [
    {
        "name": "snapshot_page",
        "description": (
            "Только чтение Confluence. Получает страницу требований (и, при необходимости, связанные страницы) "
            "и сохраняет снимок в artifacts/<run_id>/00-source-requirements.md и 00-source-meta.json. "
            "Возвращает метаданные страницы и список ссылок на другие страницы, не включённые в снимок."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Идентификатор запуска (каталог artifacts/<run_id> уже создан)"},
                "page": {"type": "string", "description": "ID страницы или ссылка на неё"},
                "linked_pages": {"type": "array", "items": {"type": "string"},
                                 "description": "ID или ссылки связанных страниц, которые основная страница называет частью требований"},
            },
            "required": ["run_id", "page"],
            "additionalProperties": False,
        },
        "handler": lambda a: snapshot_page(a["run_id"], a["page"], a.get("linked_pages")),
    },
]
