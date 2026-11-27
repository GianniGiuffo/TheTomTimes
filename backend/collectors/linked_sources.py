"""Fetch and retain the readable text of public pages cited in Shorts."""

import json
import re
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

from backend.collectors.article import FETCH_ERRORS, HIDDEN_TAGS, VOID_TAGS, public_document
from backend.collectors.rss import clip_text


MAX_PAGES = 32
MAX_TEXT = 12_000
HIDDEN_SECTION = re.compile(r"(?:^|[\s_-])(?:cookies?|paywall|consent|newsletter|advertisement|banner)(?:$|[\s_-])", re.I)
CONTENT_TAGS = {"title", "h1", "h2", "h3", "p", "li", "blockquote"}
PAYWALL = re.compile(r"""["']isAccessibleForFree["']\s*:\s*(?:false|["']false["'])""", re.I)


class LinkedPageHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.heading = ""
        self.meta = {}
        self.language = ""
        self.primary = []
        self.paragraphs = []
        self.depth = 0
        self.skipped = []
        self.block = None

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        hidden = tag in HIDDEN_TAGS or "hidden" in attrs or attrs.get("aria-hidden") == "true"
        if tag in {"div", "section", "dialog"}:
            labels = " ".join(attrs.get(key) or "" for key in ("class", "id"))
            hidden |= bool(HIDDEN_SECTION.search(labels))
        if hidden or self.skipped:
            if tag not in VOID_TAGS:
                self.skipped.append(tag)
            return
        if tag in {"main", "article"}:
            self.depth += 1
        if tag == "html" and attrs.get("lang"):
            self.language = attrs["lang"].lower().split("-")[0]
        if tag == "meta" and (value := attrs.get("content")):
            name = attrs.get("property") or attrs.get("name")
            if name in {"og:title", "og:description", "description"}:
                self.meta.setdefault(name, " ".join(value.split()))
        if tag in CONTENT_TAGS and self.block is None and (tag != "li" or self.depth):
            self.block = (tag, self.depth > 0, [])
        if tag == "br" and self.block:
            self.block[2].append(" ")

    def handle_endtag(self, tag):
        if self.skipped:
            if tag in self.skipped:
                while self.skipped.pop() != tag:
                    pass
            return
        if tag in {"main", "article"} and self.depth:
            self.depth -= 1
        if self.block and tag == self.block[0]:
            _, primary, words = self.block
            text = " ".join("".join(words).split())
            self.block = None
            if tag == "title":
                self.title = self.title or text
            elif tag == "h1":
                self.heading = self.heading or text
            elif len(text) >= 35:
                (self.primary if primary else self.paragraphs).append(text)

    def handle_data(self, data):
        if not self.skipped and self.block:
            self.block[2].append(data)


def extract_page(text):
    if PAYWALL.search(text):
        return {"status": "restricted"}
    if re.search(r"<(?:!doctype|html|title|meta|body|main|article|p)\b", text, re.I):
        parser = LinkedPageHTML()
        parser.feed(text)
        parser.close()
        title = parser.heading or parser.meta.get("og:title") or parser.title
        language = parser.language
        description = parser.meta.get("og:description") or parser.meta.get("description") or ""
        paragraphs = parser.primary or parser.paragraphs
    else:
        title, language, description = "", "", ""
        paragraphs = [" ".join(line.split()) for line in text.splitlines()]
    content = "\n".join(dict.fromkeys(part for part in [description, *paragraphs] if part))
    return {"status": "read" if len(content) >= 60 else "no_text",
            "title": clip_text(title, 200), "text": clip_text(content, MAX_TEXT), "language": language}


def fetch_source_page(url):
    try:
        endpoint = urlsplit(url)
        url = endpoint._replace(scheme="https", fragment="").geturl()
        final, payload, encoding = public_document(url, ("text/html", "application/xhtml+xml", "text/plain"))
        try:
            text = payload.decode(encoding or "utf-8", errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        return {"url": final, **extract_page(text)}
    except (*FETCH_ERRORS, AssertionError):
        return {"status": "unavailable"}


def load_source_pages(db, urls, now, *, replay=False):
    if not urls:
        return {}
    placeholders = ", ".join("?" for _ in urls)
    rows = db.execute(f"SELECT url, checked_at, page FROM youtube_source_pages WHERE url IN ({placeholders})",
                      tuple(urls))
    refresh = (now - timedelta(hours=24)).isoformat()
    retry = (now - timedelta(minutes=15)).isoformat()
    pages = {}
    for row in rows:
        page = json.loads(row["page"])
        if replay or row["checked_at"] >= (retry if page["status"] == "unavailable" else refresh):
            pages[row["url"]] = page
    if replay:
        return pages
    remaining = [url for url in urls if url not in pages]
    if remaining:
        worker = ThreadPoolExecutor(max_workers=4)
        tasks = {worker.submit(fetch_source_page, urls[key]): key for key in remaining[:MAX_PAGES]}
        try:
            done, _ = wait(tasks, timeout=40)
            new_pages = {tasks[task]: task.result() for task in done}
        finally:
            worker.shutdown(wait=False, cancel_futures=True)
        with db:
            db.executemany(
                "INSERT INTO youtube_source_pages VALUES (?, ?, ?) ON CONFLICT(url) DO UPDATE SET "
                "checked_at = excluded.checked_at, page = excluded.page WHERE checked_at <= excluded.checked_at",
                [(key, now.isoformat(), json.dumps(page, ensure_ascii=False)) for key, page in new_pages.items()],
            )
        pages.update(new_pages)
    return pages
