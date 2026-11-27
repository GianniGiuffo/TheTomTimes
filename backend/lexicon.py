"""Look up Italian synonyms and antonyms on public dictionary pages."""

import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from html import unescape
from html.parser import HTMLParser
from threading import Lock
from time import time
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from backend.database import title_key


VIRGILIO = "https://sapere.virgilio.it/parole/sinonimi-e-contrari/"
TRECCANI = "https://www.treccani.it/vocabolario/"
KAIKKI = "https://kaikki.org/itwiktionary/Inglese/meaning/"
WIKI_API = "https://it.wiktionary.org/w/rest.php/v1/page/"
WIKI_PAGE = "https://it.wiktionary.org/wiki/"
WIKIPEDIA_API = "https://it.wikipedia.org/w/rest.php/v1/page/"
MAX_BYTES = 600_000
RELATIONS = ("synonyms", "antonyms")
PROFILE_CACHE_PREFIX = "italian-relations-v2:"
RETRY_AFTER = {}
RETRY_LOCK = Lock()


class DictionaryRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in {
            "it.wiktionary.org", "sapere.virgilio.it", "it.wikipedia.org", "www.treccani.it", "kaikki.org",
        }:
            raise ValueError("Reindirizzamento del dizionario non supportato")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_entry(url):
    host = urlsplit(url).hostname
    with RETRY_LOCK:
        if RETRY_AFTER.get(host, 0) > time():
            raise OSError("Il dizionario ha chiesto di attendere prima di nuove richieste")
    opener = build_opener(DictionaryRedirects())
    request = Request(url, headers={"User-Agent": "TheTomTimes/0.1 (+https://github.com/; Italian lexical lookup)"})
    try:
        with opener.open(request, timeout=3) as response:
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Voce del dizionario troppo grande")
            return data.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
    except HTTPError as error:
        try:
            if error.code == 404:
                return None
            if error.code == 429:
                wait_seconds = error.headers.get("Retry-After", "")
                with RETRY_LOCK:
                    RETRY_AFTER[host] = time() + (int(wait_seconds) if wait_seconds.isdecimal() else 60)
            raise
        finally:
            error.close()


def parse_virgilio(html):
    result = {field: [] for field in RELATIONS}
    sections = re.split(r'<p\b[^>]*\bclass=["\x27]sct-macrotipo["\x27][^>]*>\s*(Sinonimi|Contrari)\s*</p\s*>',
                        html, flags=re.I)
    for label, section in zip(sections[1::2], sections[2::2]):
        field = "synonyms" if label.lower() == "sinonimi" else "antonyms"
        paragraphs = re.match(r"(?:\s*<p\b[^>]*>[\s\S]*?</p\s*>)+", section, flags=re.I)
        if paragraphs:
            for text in re.findall(r'<a\b[^>]*\bhref="/parole/sinonimi-e-contrari/[^"]+"[^>]*>([^<]+)</a\s*>',
                                   paragraphs[0], flags=re.I):
                result[field].append(unescape(text))
    return result


class TreccaniEntry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.paragraph = False
        self.lines = []

    def handle_starttag(self, tag, attrs):
        if tag == "div" and (self.depth or "term-content" in (dict(attrs).get("class") or "").split()):
            self.depth += 1
        if self.depth and tag == "p":
            self.paragraph = True
            self.lines.append("\n")

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            self.depth -= 1
        if tag == "p":
            self.paragraph = False

    def handle_data(self, text):
        if self.depth and self.paragraph:
            self.lines.append(text)


def parse_treccani(html):
    result = {field: [] for field in RELATIONS}
    if re.search(r"""["']isAccessibleForFree["']\s*:\s*(?:false|["']false["'])""", html, flags=re.I):
        return result
    entry = TreccaniEntry()
    entry.feed(html)
    entry.close()
    text = re.sub(r"\[[^]]*\]|\([^)]*\)", " ", "".join(entry.lines))
    for marker, group in re.findall(r"([≈↔])\s*([^≈↔‖↑↓⇑⇓■●.;!?\n]+)", text):
        field = "synonyms" if marker == "≈" else "antonyms"
        for word in group.split(","):
            word = " ".join(word.split())
            if re.fullmatch(r"[^\W\d_]+(?:[ ’'-][^\W\d_]+)*", word):
                result[field].append(word)
    return result


def gloss_links(definition):
    """Read Italian glosses that consist of linked terms in a foreign-language entry."""
    glosses = []
    for group in definition.split(","):
        links = re.findall(r"\[\[([^]|#]+)(?:\|([^]]+))?\]\]", group)
        remaining = re.sub(r"\[\[[^]]+\]\]", "", group)
        if links and not remaining.strip(" \t.;"):
            glosses.append(" ".join(label or target for target, label in links))
    return glosses


def wiki_relations(wikitext):
    result = {field: [] for field in RELATIONS}
    italian = False
    english = False
    field = None
    lemma = None
    for line in wikitext.splitlines():
        line = line.strip()
        heading = re.fullmatch(r"==\s*([^=]+?)\s*==", line)
        if heading:
            italian = heading[1].casefold() in {"{{-it-}}", "italiano"}
            english = heading[1].casefold() in {"{{-en-}}", "inglese"}
            field = None
        elif english and line.startswith("# "):
            result["synonyms"].extend(gloss_links(line[2:]))
        elif italian:
            if line.startswith("{{-"):
                kind = re.match(r"{{-(sin|ant)-(?:[|}])", line, flags=re.I)
                field = ({"sin": "synonyms", "ant": "antonyms"}[kind[1].lower()] if kind else None)
            elif field and line.startswith(("*", "#")):
                result[field].extend(re.findall(r"\[\[([^]|#]+)(?:\|[^]]*)?\]\]", line))
            elif form := re.match(r"^#\s*''(?:plurale|femminile|maschile|singolare) di''\s*\[\[([^]|#]+)", line, re.I):
                lemma = form[1]
    return result, lemma


def wikizionario(term):
    key = quote(term.strip().casefold().replace(" ", "_"), safe="")
    page = fetch_entry(WIKI_API + key)
    if page is None:
        return {}, None
    parsed = json.loads(page)
    result, lemma = wiki_relations(parsed["source"])
    if lemma and not any(result.values()):
        key = quote(lemma.strip().casefold().replace(" ", "_"), safe="")
        entry = fetch_entry(WIKI_API + key)
        if entry is not None:
            result, _ = wiki_relations(json.loads(entry)["source"])
    return result, {"name": "Wikizionario", "url": WIKI_PAGE + key}


def canonical_term(term):
    return "open source" if title_key(term) in {"opensource", "open source"} else term


def english_glosses(term):
    word = " ".join(term.strip().casefold().split())
    if not re.fullmatch(r"[a-z]+(?:[ -][a-z]+)+", word):
        return [], None
    encoded = quote(word, safe="")
    url = f"{KAIKKI}{word[0]}/{quote(word[:2], safe='')}/{encoded}.html"
    html = fetch_entry(url)
    if html is None:
        return [], None
    labels = []
    for text in re.findall(r'<span class="gloss">([^<]+)</span>', html):
        for part in unescape(text).split(","):
            label = " ".join(part.split())
            if re.fullmatch(r"[^\W\d_]+(?:[ ’'-][^\W\d_]+){0,3}", label):
                labels.append(label)
    return labels, {"name": "Kaikki (Wikizionario)", "url": url} if labels else None


def lexicon_entry(term):
    key = title_key(term)
    canonical = canonical_term(term)
    result = {field: [] for field in RELATIONS}
    links = []
    errors = False
    if canonical != term and title_key(canonical) != key:
        result["synonyms"].append(canonical)
    url = VIRGILIO + quote(canonical.strip().casefold().replace(" ", "-"), safe="")
    try:
        html = fetch_entry(url)
        if html is not None:
            related = parse_virgilio(html)
            if any(related.values()):
                links.append({"name": "Sapere Virgilio", "url": url})
                for field in RELATIONS:
                    result[field].extend(related[field])
    except (OSError, LookupError, ValueError):
        errors = True
    english_phrase = title_key(canonical) == "open source"
    if not all(result.values()) or english_phrase:
        try:
            related, source = wikizionario(canonical)
            if source:
                links.append(source)
            for field in RELATIONS:
                if english_phrase:
                    result[field][:0] = related.get(field, [])
                else:
                    result[field].extend(related.get(field, []))
        except (OSError, LookupError, ValueError, TypeError):
            errors = True
    if not links or (english_phrase and not any(source["name"] == "Wikizionario" for source in links)):
        try:
            glosses, source = english_glosses(canonical)
            if source:
                result["synonyms"][:0] = glosses
                links.append(source)
        except (OSError, LookupError, ValueError, TypeError):
            errors = True
    if not all(result.values()):
        url = TRECCANI + quote(canonical.strip().casefold().replace(" ", "-"), safe="") + "_(Sinonimi-e-Contrari)/"
        try:
            html = fetch_entry(url)
            related = parse_treccani(html) if html is not None else {}
            if any(related.values()):
                links.append({"name": "Treccani", "url": url})
                for field in RELATIONS:
                    result[field].extend(related[field])
        except (OSError, LookupError, ValueError):
            errors = True
    for field in RELATIONS:
        terms = {}
        for value in result[field]:
            label = " ".join(value.replace("_", " ").split())
            normalized = title_key(label)
            if normalized and normalized != key and len(label) <= 48 and '"' not in label and ":" not in label:
                terms.setdefault(normalized, label)
        result[field] = list(terms.values())[:6]
    return {**result, "sources": links, "status": ("partial" if errors else "found") if any(result.values()) else (
        "unavailable" if errors else "none"
    )}


def empty_entry():
    return {field: [] for field in (*RELATIONS, "sources")} | {"status": "unavailable"}


def cached_lookup(path, terms, lookup, default, *, prefix="", fetch=True):
    keys = {title_key(term): term for term in terms}
    if not keys:
        return {}
    path.parent.mkdir(parents=True, exist_ok=True)
    now = int(time())
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS lookups (term TEXT PRIMARY KEY, expires INTEGER, result TEXT)")
        placeholders = ", ".join("?" for _ in keys)
        cached = db.execute(
            f"SELECT term, result FROM lookups WHERE (expires > ? OR ?) AND term IN ({placeholders})",
            (now, not fetch, *(prefix + key for key in keys)),
        ).fetchall()
        result = {key.removeprefix(prefix): json.loads(value) for key, value in cached}
        outstanding = keys.keys() - result.keys()
        if outstanding and fetch:
            workers = ThreadPoolExecutor(max_workers=4)
            tasks = {workers.submit(lookup, keys[key]): key for key in keys if key in outstanding}
            try:
                done, _ = wait(tasks, timeout=14)
                fresh = {tasks[task]: task.result() for task in done}
            finally:
                workers.shutdown(wait=False, cancel_futures=True)
            with db:
                db.executemany("INSERT OR REPLACE INTO lookups VALUES (?, ?, ?)", (
                    (prefix + key, now + (300 if value["status"] in {"unavailable", "partial"} else 86400), json.dumps(value))
                    for key, value in fresh.items()
                ))
            result.update(fresh)
        return {key: result.get(key, default) for key in keys}


def lookup_terms(path, terms):
    """Cache online responses while preserving a short deadline for profile saves."""
    canonical = {title_key(term): canonical_term(term) for term in terms}
    entries = cached_lookup(path, canonical.values(), lexicon_entry, empty_entry(), prefix=PROFILE_CACHE_PREFIX)
    result = {}
    for key, term in canonical.items():
        normalized = title_key(term)
        entry = entries[normalized]
        if key != normalized:
            synonyms = [item for item in entry["synonyms"] if title_key(item) != key]
            entry = {**entry, "synonyms": [*synonyms[:5], term]}
        result[key] = entry
    return result


def linked_titles(term):
    url = WIKIPEDIA_API + quote(term.strip().replace(" ", "_").capitalize(), safe="") + "/links/language"
    try:
        response = fetch_entry(url)
        titles = {item["code"]: item["title"] for item in json.loads(response or "[]")
                  if item.get("code") in {"en", "fr", "es", "de"}}
        return {"status": "found" if titles else "none", "titles": titles}
    except (OSError, LookupError, ValueError, TypeError):
        return {"status": "unavailable", "titles": {}}


def translated_titles(path, terms, *, replay=False):
    result = cached_lookup(path, terms, linked_titles, {"titles": {}}, prefix="wiki-title:", fetch=not replay)
    return {key: value["titles"] for key, value in result.items()}
