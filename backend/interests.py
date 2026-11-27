"""Validate the personal profile and prepare terms for collection and ranking."""

import hashlib
import json
from pathlib import Path

from backend.collectors.discovery import DEFAULT_INTERESTS, load_interest_config, validate_interests
from backend.database import title_key
from backend.lexicon import lookup_terms
from backend.main import SITE_DIR, write_if_changed


PROJECT = SITE_DIR.parent
PROFILE_NAME = "interests-profile.json"
LEXICON_NAME = "online-lexicon.sqlite3"


def normalize_profile(interests):
    validate_interests(interests, allow_empty_keywords=True)
    if len(interests) > 12:
        raise ValueError("Puoi salvare fino a 12 categorie.")
    result = []
    categories = set()
    for interest in interests:
        category = interest["category"].strip()
        category_key = title_key(category)
        keywords = [keyword.strip() for keyword in interest["keywords"]]
        if not category_key or '"' in category or category_key in categories:
            raise ValueError("Usa nomi di categoria distinti, senza virgolette doppie.")
        if len(keywords) > 12:
            raise ValueError(f"{category}: usa fino a 12 parole chiave.")
        keys = [title_key(term) for term in keywords]
        if "" in keys or len(set(keys)) != len(keys):
            raise ValueError(f"{category}: usa parole chiave distinte.")
        if any(len(term) > 48 for term in [category, *keywords]):
            raise ValueError("Categorie e parole chiave possono avere fino a 48 caratteri.")
        result.append({"category": category, "keywords": keywords})
        categories.add(category_key)
    return result


def read_profile(path, defaults):
    try:
        return normalize_profile(json.loads(path.read_bytes()))
    except FileNotFoundError:
        return defaults


def profile_revision(interests):
    payload = json.dumps(interests, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def save_profile(path, interests):
    payload = (json.dumps(interests, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_if_changed(path, payload)


def unique_terms(terms):
    result = {}
    for term in terms:
        if key := title_key(term):
            result.setdefault(key, term)
    return list(result.values())


def expanded_interests(interests, dictionary, *, enabled=True):
    if not enabled:
        return interests
    vocabulary = unique_terms(term for item in interests for term in (item["category"], *item["keywords"]))
    lexical = lookup_terms(dictionary, vocabulary)
    result = []
    for interest in interests:
        seeds = unique_terms([interest["category"], *interest["keywords"]])
        terms = [{"term": term, **lexical[title_key(term)]} for term in seeds]
        include = unique_terms([*seeds, *(synonym for item in terms for synonym in item["synonyms"])])[:36]
        included = {title_key(term) for term in include}
        exclude = unique_terms(antonym for item in terms for antonym in item["antonyms"]
                               if title_key(antonym) not in included)[:20]
        result.append({**interest, "terms": terms, "include": include, "exclude": exclude})
    return result


def load_active_interests(project=PROJECT, *, override=None, replay=False, expand=True):
    path = Path(project) / "config" / "interests.yaml"
    base = load_interest_config(override or (path if path.is_file() else DEFAULT_INTERESTS))
    profile_path = Path(project) / "data" / PROFILE_NAME
    has_profile = override is None and profile_path.is_file()
    interests = read_profile(profile_path, base["interests"]) if has_profile else base["interests"]
    dictionary = Path(project) / "data" / LEXICON_NAME
    # Old saved acquisitions preserve the original ranking until an editor has a profile.
    base["interests"] = expanded_interests(interests, dictionary, enabled=expand and (has_profile or not replay))
    return base
