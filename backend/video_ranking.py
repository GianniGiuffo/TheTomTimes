"""Score Shorts with the same interest categories as the RSS briefing."""

from datetime import datetime
from difflib import SequenceMatcher

from backend.database import normalize_url, title_key
from backend.video_sources import REFERENCE, analyze_citations, citations_for


def terms_for(interests, aliases):
    categories = []
    for item in interests:
        category = item["category"]
        excluded = {title_key(term) for term in item.get("exclude", [])}
        terms = {*item.get("include", item["keywords"]), *aliases.get(category, [])}
        categories.append((category, sorted({key for term in terms if (key := title_key(term)) and key not in excluded})))
    return categories


def relevance(video, categories, exclusions, *, use_speech=True):
    title = f" {title_key(video['title'])} "
    description = f" {title_key(REFERENCE.sub(' ', video['description']))} "
    words = []
    starts = []
    transcript = (video.get("transcript") or {}) if use_speech else {}
    for segment in transcript.get("segments", []):
        tokens = title_key(segment["text"]).split()
        words.extend(tokens)
        starts.extend([segment["start"]] * len(tokens))
    speech = f" {' '.join(words)} "
    matches = []
    vetoes = []
    for category, terms in categories:
        found = []
        for term in terms:
            needle = f" {term} "
            position = speech.find(needle)
            if position != -1:
                found.append({"term": term, "field": "speech", "points": 3,
                              "start": starts[speech.count(" ", 0, position)]})
            elif needle in title:
                found.append({"term": term, "field": "title", "points": 2})
            elif needle in description:
                found.append({"term": term, "field": "description", "points": 1})
        blocked = [term for term in exclusions.get(category, [])
                   if any(f" {term} " in field for field in (title, description, speech))]
        if found and blocked:
            vetoes.extend({"category": category, "term": term} for term in blocked)
        elif found:
            matches.append((sum(match["points"] for match in found), category, found, terms))
    points, category, found, terms = max(matches, key=lambda item: item[0], default=(0, None, [], []))
    return min(points / 6, 1 if words else .5), category, found, terms, vetoes


def source_cards(articles):
    return {normalize_url(article["original_url"]): article
            for article in articles if article.get("original_url")}


def score_video(video, categories, channel, now, config, articles, *, preliminary=False, exclusions=None,
                source_pages=None, citations=None, translations=None, language="it"):
    interest, category, matches, _, vetoes = relevance(video, categories, exclusions or {},
                                                           use_speech=not preliminary)
    age = (now - datetime.fromisoformat(video["published_at"])).total_seconds() / 3600
    recency = max(0, 1 - age / config["window_hours"]) * 15
    sources = [] if preliminary else analyze_citations(
        video, citations if citations is not None else citations_for(video, articles), source_pages or {}, translations,
        language=language,
    )
    components = {
        "relevance": round(interest * 65, 4), "recency": round(recency, 4),
        "sources": max((item["points"] for item in sources), default=0),
        "channel": channel.get("priority", 50) / 20,
    }
    return {
        "score": round(sum(components.values()), 4), "category": category, "matches": matches,
        "sources": sources, "exclusions": vetoes, "components": components,
        "provisional": not bool(video.get("transcript")),
    }


def same_story(first, second):
    left, right = (title_key(item["title"]) for item in (first, second))
    if not left or not right:
        return False
    if left == right:
        return True
    if min(len(left), len(right)) >= 25 and SequenceMatcher(None, left, right).ratio() >= .86:
        return True
    first_words, second_words = ({word for word in text.split() if len(word) > 3} for text in (left, right))
    shared = first_words & second_words
    return len(shared) >= 3 and len(shared) / len(first_words | second_words) >= .65


def corroborating_urls(decision):
    return {normalize_url(item.get("checked_url") or item["url"]) for item in decision["sources"] if item["points"] == 15}


def select_videos(ranked, config):
    selected = []
    seen_channels = set()
    for video, decision in ranked:
        decision["selected"] = False
        if not decision["matches"] and decision["exclusions"]:
            decision["reason"] = "excluded_term"
        elif decision["score"] < config["minimum_score"] or not decision["matches"]:
            decision["reason"] = "below_threshold"
        elif video["channel_id"] in seen_channels:
            decision["reason"] = "channel_already_selected"
        elif any(same_story(video, existing) or corroborating_urls(decision) & corroborating_urls(previous)
                 for existing, previous in selected):
            decision["reason"] = "similar_story"
        elif len(selected) == config["edition_size"]:
            decision["reason"] = "edition_full"
        else:
            decision.update(selected=True, reason="selected")
            selected.append((video, decision))
            seen_channels.add(video["channel_id"])
    return selected
