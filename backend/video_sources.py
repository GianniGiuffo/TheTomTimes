"""Find the citations in a Short and compare them with the pages we could read."""

import re
from itertools import zip_longest
from urllib.parse import urlsplit

from backend.database import normalize_url, title_key


REFERENCE = re.compile(r"https?://[^\s<>\"]+|\b10\.\d{4,9}/[^\s<>\"]+", re.I)
PROMOTION = re.compile(r"\b(?:sponsor(?:izzato)?|affiliat[oi]|sconto|coupon|acquista|shop|iscriviti)\b", re.I)
PROMOTIONAL_HOSTS = {"amzn.to", "amazon.it", "amazon.com", "patreon.com"}
PROMOTIONAL_ROUTE = re.compile(r"(?:^|/)(?:deals?|coupons?|promotions?|sconti|offerte)(?:/|$)|"
                               r"(?:^|/)campaigns?/[^/]*(?:deals?|black-friday|discount|sconti)", re.I)
ATTRIBUTION = re.compile(
    r"\b(?:secondo|font[ei]|dati (?:di|del|della|dei|delle)|pubblicat[oaie] da) (?:i |le |il |la |l )?"
)
STOP_WORDS = set("""
    alla allo agli alle anche ancora altro avere come cosa degli della delle dello dopo dove ecco fare fino
    fonte fonti fatto grazie loro negli nelle nella nello ogni oltre oggi oppure parte perche perché poco prima
    quale quali quasi questo questa questi queste quello quella quelli quelle quanto stesso stata state stati
    stato sono sulla sullo sulle sugli solo tutto tutta tutti tutte verso video short shorts canale descrizione
    link una all per the this that these those from another more most about after also been before between does doing
    good have into other over same some than their there they through using very what when where which
    will with would your and alors avec dans cette comme sont leurs pour nous vous entre ainsi
""".split())


def is_promotional(url):
    endpoint = urlsplit(url)
    host = endpoint.hostname or ""
    return bool(PROMOTIONAL_ROUTE.search(endpoint.path)) or any(
        host == domain or host.endswith(f".{domain}") for domain in PROMOTIONAL_HOSTS
    )


def transcript_segments(video):
    return (video.get("transcript") or {}).get("segments", [])


def citation_fields(video):
    previous = ""
    for raw in video["description"].splitlines():
        line = raw.strip()
        if not line:
            previous = ""
            continue
        context = REFERENCE.sub(" ", line).strip()
        yield line, context or previous, "description", None
        previous = context if not REFERENCE.search(line) else ""
    for segment in transcript_segments(video):
        line = segment["text"]
        yield line, REFERENCE.sub(" ", line).strip(), "speech", segment["start"]


def citation_url(value):
    value = value.rstrip(".,;:!?]}")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value if value.lower().startswith(("http://", "https://")) else f"https://doi.org/{value}"


def citations_for(video, articles):
    links, names = {}, {}
    publishers = {title_key(name): name for article in articles.values() if (name := article.get("source_name"))}
    publishers = {key: publishers[key] for key in sorted(publishers, key=len, reverse=True) if len(key) >= 3}
    for line, context, field, start in citation_fields(video):
        evidence = {"field": field, "start": start, "context": context, "points": 0}
        for match in REFERENCE.finditer(line):
            url = citation_url(match[0])
            try:
                key = normalize_url(url)
                if not urlsplit(key).hostname:
                    continue
                promotional = bool(PROMOTION.search(context)) or is_promotional(key)
            except ValueError:
                continue
            if key not in links or (links[key]["analysis"] == "promotional" and not promotional):
                links[key] = {**evidence, "url": url, "analysis": "promotional" if promotional else "not_checked"}
        normalized = title_key(context)
        for match in ATTRIBUTION.finditer(normalized):
            tail = normalized[match.end():] + " "
            publisher = next((key for key in publishers if tail.startswith(f"{key} ")), None)
            if publisher:
                names.setdefault(publisher, {**evidence, "name": publishers[publisher], "analysis": "name_only"})
    return links, list(names.values())


def urls_to_check(citations):
    groups = [
        [(key, citation["url"]) for key, citation in links.items() if citation["analysis"] != "promotional"]
        for links, _ in citations
    ]
    return dict(item for batch in zip_longest(*groups) for item in batch if item is not None)


def topic_words(value):
    return {word for word in title_key(value).split() if word not in STOP_WORDS and (
        (len(word) >= 3 and not word.isdecimal()) or (any(ch.isalpha() for ch in word) and any(ch.isdigit() for ch in word))
    )}


def foreign_page(page, language):
    return language == "it" and page.get("language") in {"en", "fr", "es", "de"}


def cognate_terms(title, other):
    prefixes = {term[:5] for term in other if len(term) >= 5}
    return {term for term in title if len(term) >= 5 and term[:5] in prefixes}


def terms_for_translation(videos, citations, pages, language="it"):
    requested = []
    for video in videos:
        title = topic_words(video["title"])
        for key, evidence in citations[video["id"]][0].items():
            page = pages.get(key) or {}
            if page.get("status") != "read" or not foreign_page(page, language):
                continue
            weak = cognate_terms(title, topic_words(page["title"] + " " + page["text"]))
            if len(weak) >= 2:
                context = topic_words(evidence["context"])
                requested.extend(sorted(title - weak, key=lambda term: (term not in context, -len(term), term))[:2])
    return list(dict.fromkeys(requested))[:12]


def passage_terms(words, source):
    for index in range(len(words) - 7):
        passage = " ".join(words[index:index + 8])
        terms = topic_words(passage)
        if len(terms) >= 3 and f" {passage} " in source:
            return terms
    return set()


def match_page(video, context, page, spoken, translations, language):
    title = topic_words(video["title"])
    page_title = topic_words(page["title"])
    page_text = topic_words(page["text"])
    merged = page_title | page_text
    source = f" {title_key(page['title'] + ' ' + page['text'])} "
    exact = passage_terms(spoken, source)
    if exact:
        return "corroborated", 15, exact
    headline = title & page_title
    context_matches = topic_words(context) & merged
    title_matches = title & merged
    speech_matches = set(spoken) & page_text
    # Overlap in a specific headline is stronger than isolated terms anywhere on a page.
    if len(headline) >= 2 and len(headline) * 2 >= min(len(title), len(page_title)):
        return "pertinent", 7.5, headline
    if len(title_matches) >= 3 and len(title_matches) * 2 >= len(title):
        return "pertinent", 7.5, title_matches
    if len(context_matches) >= 3 and (context_matches & title or len(context_matches & speech_matches) >= 2):
        return "pertinent", 7.5, context_matches
    if len(title_matches) >= 2 and len(title_matches & speech_matches) >= 2 and len(speech_matches & page_title) >= 3:
        return "pertinent", 7.5, title_matches
    if foreign_page(page, language):
        weak = cognate_terms(title, merged)
        translated = {
            term for term in title - weak
            if (candidate := translations.get(term, {}).get(page["language"]))
            and f" {title_key(candidate)} " in f" {title_key(page['title'])} "
        }
        if len(weak) >= 2 and translated:
            return "pertinent", 7.5, weak | translated
    return "not_relevant", 0, set()


def analyze_citations(video, citations, pages, translations=None, *, language="it"):
    links, names = citations
    spoken = title_key(" ".join(segment["text"] for segment in transcript_segments(video))).split()
    results = []
    for key, citation in links.items():
        page = pages.get(key)
        if citation["analysis"] == "promotional" or not page:
            results.append(citation)
            continue
        evidence = {**citation, "checked_url": page.get("url"), "page_title": page.get("title"),
                    "text_chars": len(page.get("text", "")), "analysis": page["status"]}
        if page.get("url") and is_promotional(page["url"]):
            evidence["analysis"] = "promotional"
        elif page["status"] == "read":
            status, points, terms = match_page(video, citation["context"], page, spoken, translations or {}, language)
            evidence.update(analysis=status, points=points, matching_terms=sorted(terms)[:8])
        results.append(evidence)
    return [*results, *names]
