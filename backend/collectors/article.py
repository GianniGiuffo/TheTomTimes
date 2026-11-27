"""Find usable text for selected articles using public publisher pages and RSS."""

import http.client
import logging
import re
from contextlib import closing
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import ParseError

from backend.collectors.rss import MAX_FEED_BYTES, MAX_SOURCE_TEXT, PublicHTTPSConnection, clip_text, parse_feed
from backend.database import title_key
from backend.main import validate_web_url


LOG = logging.getLogger(__name__)
REDIRECTS = {301, 302, 303, 307, 308}
FETCH_ERRORS = (ValueError, OSError, http.client.HTTPException, ParseError)
HIDDEN_TAGS = {"aside", "footer", "form", "nav", "noscript", "script", "style", "template"}
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
             "meta", "param", "source", "track", "wbr"}


def public_document(url, media_types):
    for _ in range(4):
        endpoint = validate_web_url(url, "page", schemes=("https",))
        if endpoint.port not in (None, 443):
            raise ValueError("La pagina deve usare HTTPS sulla porta 443")
        path = endpoint.path or "/"
        if endpoint.query:
            path += "?" + endpoint.query
        with closing(PublicHTTPSConnection(endpoint.hostname, timeout=4)) as connection:
            connection.request("GET", path, headers={
                "User-Agent": "TheTomTimes/0.1 article reader",
                "Accept": ", ".join(media_types),
            })
            with connection.getresponse() as response:
                if response.status in REDIRECTS and (target := response.getheader("Location")):
                    url = urljoin(url, target)
                    continue
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                media = response.headers.get_content_type()
                if media not in media_types:
                    raise ValueError(f"Formato inatteso: {media}")
                payload = response.read(MAX_FEED_BYTES + 1)
                if len(payload) > MAX_FEED_BYTES:
                    raise ValueError("Documento oltre 2 MB")
                return url, payload, response.headers.get_content_charset()
    raise ValueError("Troppi reindirizzamenti")


class PublisherHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.feeds = []
        self.headlines = []
        self.descriptions = {}
        self.articles = []
        self.article_depth = 0
        self.skipped = []
        self.paragraph = None
        self.anchor = None

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        hidden = tag in HIDDEN_TAGS or "hidden" in attrs or attrs.get("aria-hidden") == "true"
        if hidden or self.skipped:
            if tag not in VOID_TAGS:
                self.skipped.append(tag)
            return
        if tag == "link" and attrs.get("type") == "application/rss+xml" and "alternate" in (attrs.get("rel") or "").split():
            if attrs.get("href"):
                self.feeds.append(attrs["href"])
        if tag == "meta" and attrs.get("content"):
            name = attrs.get("property") or attrs.get("name")
            if name in {"og:description", "description"}:
                self.descriptions.setdefault(name, attrs["content"])
        if tag == "article":
            if not self.article_depth:
                self.articles.append([])
            self.article_depth += 1
        if tag == "p" and self.article_depth == 1:
            self.paragraph = []
        if tag == "a" and attrs.get("href"):
            self.anchor = (attrs["href"], [])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skipped:
            if tag in self.skipped:
                while self.skipped.pop() != tag:
                    pass
            return
        if tag == "article" and self.article_depth:
            if self.article_depth == 1:
                self.paragraph = None
            self.article_depth -= 1
        if tag == "p" and self.article_depth == 1 and self.paragraph is not None:
            paragraph = " ".join("".join(self.paragraph).split())
            if len(paragraph) >= 50:
                self.articles[-1].append(paragraph)
            self.paragraph = None
        if tag == "a" and self.anchor is not None:
            href, parts = self.anchor
            self.headlines.append((href, title_key("".join(parts))))
            self.anchor = None

    def handle_data(self, data):
        if not self.skipped:
            if self.article_depth == 1 and self.paragraph is not None:
                self.paragraph.append(data)
            if self.anchor is not None:
                self.anchor[1].append(data)


def publisher_page(url):
    final, data, encoding = public_document(url, ("text/html", "application/xhtml+xml"))
    try:
        html = data.decode(encoding or "utf-8", errors="replace")
    except LookupError:
        html = data.decode("utf-8", errors="replace")
    parser = PublisherHTML()
    try:
        parser.feed(html)
        parser.close()
    except AssertionError as error:
        raise ValueError("HTML della testata non valido") from error
    if re.search(r'["\']isAccessibleForFree["\']\s*:\s*(?:false|["\']false["\'])', html, re.I):
        parser.articles.clear()
    return final, parser


def google_news(url):
    return urlsplit(url).hostname == "news.google.com"


def host_key(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def publisher_links(home, hrefs):
    for href in hrefs:
        try:
            link = validate_web_url(urljoin(home, href), "link", schemes=("https",))
        except ValueError:
            continue
        yield link._replace(fragment="").geturl()


def sufficient(text, title):
    words = title_key(text).split()
    return len(text) >= 120 and len(set(words) - set(title_key(title).split())) >= 12


class ArticleText:
    def __init__(self, collected_at):
        self.collected_at = collected_at
        self.homepages = {}
        self.feeds = {}

    def publisher_match(self, url, card):
        if url not in self.homepages:
            try:
                self.homepages[url] = publisher_page(url)
            except FETCH_ERRORS as error:
                LOG.debug("Pagina della testata %s: %s", url, error)
                self.homepages[url] = (url, PublisherHTML())
        home, page = self.homepages[url]
        headline = title_key(card["title"])
        links = {link for link in publisher_links(home, (href for href, label in page.headlines if label == headline))
                 if host_key(link) == host_key(home) and link != home}
        for feed in list(dict.fromkeys(publisher_links(home, page.feeds)))[:2]:
            if feed not in self.feeds:
                try:
                    final, payload, _ = public_document(feed, ("application/rss+xml", "application/xml", "text/xml"))
                    source = {"url": final, "category": card["category"], "name": card["source_name"],
                              "window_hours": 168}
                    self.feeds[feed] = list(parse_feed(payload, source, self.collected_at + timedelta(days=1)))
                except FETCH_ERRORS as error:
                    LOG.debug("Feed della testata %s: %s", feed, error)
                    self.feeds[feed] = []
            matches = [item for item in self.feeds[feed] if title_key(item["title"]) == headline
                       and host_key(item["original_url"]) == host_key(home)
                       and same_day(item, card)]
            if len(matches) == 1:
                match = matches[0]
                text = match.get("_rss_text", match["summary"])
                return match["original_url"], text
        return (next(iter(links)), "") if len(links) == 1 else (None, "")

    def __call__(self, card):
        url = card["original_url"]
        if google_news(url) and card.get("_publisher_url"):
            direct, text = self.publisher_match(card["_publisher_url"], card)
            if sufficient(text, card["title"]):
                return text, "publisher_rss"
            url = direct or url
        try:
            final, page = publisher_page(url)
        except FETCH_ERRORS as error:
            LOG.debug("Pagina dell'articolo %s: %s", url, error)
            return "", "publisher_link_unresolved" if google_news(url) else "fetch_failed"
        if google_news(final):
            return "", "publisher_link_unresolved"
        endpoint = urlsplit(final)
        if endpoint.path in {"", "/"} and not endpoint.query:
            return "", "no_usable_text"
        articles = [" ".join(dict.fromkeys(paragraphs)) for paragraphs in page.articles]
        candidates = [*articles, *page.descriptions.values()]
        for text in candidates:
            text = clip_text(" ".join(text.split()), MAX_SOURCE_TEXT)
            if sufficient(text, card["title"]):
                return text, "publisher_page"
        return "", "no_usable_text"


def same_day(first, second):
    if "published_at" not in first or "published_at" not in second:
        return True
    return abs(datetime.fromisoformat(first["published_at"]) - datetime.fromisoformat(second["published_at"])) <= timedelta(hours=24)
