import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import time
from unittest.mock import patch

from backend.collectors.discovery import search_sources
from backend.interests import LEXICON_NAME, PROFILE_NAME, load_active_interests, normalize_profile, save_profile
from backend.lexicon import PROFILE_CACHE_PREFIX, lexicon_entry, parse_treccani, parse_virgilio, wiki_relations
from backend.ranking import DEFAULT_RANKING, load_ranking, score_stories
from backend.site_server import SiteAPI, profile_view, shorts_view
from backend.video_ranking import score_video, select_videos, terms_for


NOW = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.project = Path(self.directory.name)
        data = self.project / "data"
        data.mkdir()
        self.profile = data / PROFILE_NAME
        with closing(sqlite3.connect(data / LEXICON_NAME)) as db, db:
            db.execute("CREATE TABLE lookups (term TEXT PRIMARY KEY, expires INTEGER, result TEXT)")
            db.executemany("INSERT INTO lookups VALUES (?, ?, ?)", [
                (PROFILE_CACHE_PREFIX + term, int(time()) + 3600, json.dumps({"synonyms": [synonym], "antonyms": [antonym],
                                                      "status": "found", "sources": []}))
                for term, synonym, antonym in [("aumento", "incremento", "calo"), ("aperto", "accessibile", "chiuso")]
            ])

    def test_saved_profile_rebuilds_category_and_keyword_terms(self):
        save_profile(self.profile, [{"category": "Aumento", "keywords": ["Aperto"]}])
        first = profile_view(self.project)
        category, = first["interests"]
        self.assertEqual(category["include"], ["Aumento", "Aperto", "incremento", "accessibile"])
        self.assertEqual(category["exclude"], ["calo", "chiuso"])
        source, = search_sources(load_active_interests(self.project))
        self.assertIn('("Aumento" OR "Aperto" OR "incremento" OR "accessibile") -"calo" -"chiuso"', source["query"])
        save_profile(self.profile, [{"category": "Aumento", "keywords": []}])
        second = profile_view(self.project)
        self.assertNotEqual(second["revision"], first["revision"])
        self.assertEqual(second["interests"][0]["include"], ["Aumento", "incremento"])
        self.assertEqual(second["interests"][0]["exclude"], ["calo"])

    def test_antonym_filters_rss_and_short_in_the_matching_category(self):
        save_profile(self.profile, [{"category": "Aumento", "keywords": []}])
        interests = load_active_interests(self.project)["interests"]
        stories = [{"title": "Incremento degli investimenti", "summary": "Dati del settore",
                    "category": "Aumento", "original_url": "https://example.com/test"},
                   {"title": "Incremento e calo", "summary": "Dati del settore",
                    "category": "Aumento", "original_url": "https://example.com/veto"}]
        selected, = score_stories(stories, interests, load_ranking(DEFAULT_RANKING), NOW)
        self.assertEqual(selected[1]["original_url"], "https://example.com/test")

        video = {"id": "abcdefghijk", "title": "Incremento degli investimenti", "description": "",
                 "published_at": NOW.isoformat(), "channel_id": "test", "transcript": {
                     "segments": [{"text": "L’aumento nasconde un calo", "start": 2}],
                 }}
        config = {"window_hours": 48, "minimum_score": 55, "edition_size": 3}
        decision = score_video(video, terms_for(interests, {}), {"priority": 50}, NOW, config, {},
                               exclusions={"Aumento": ["calo"]})
        self.assertEqual(select_videos([(video, decision)], config), [])
        self.assertEqual(decision["reason"], "excluded_term")
        self.assertEqual(decision["exclusions"], [{"category": "Aumento", "term": "calo"}])

    def test_validation_removes_blank_spaces_and_rejects_duplicate_categories(self):
        clean = normalize_profile([{"category": "  Aumento  ", "keywords": [" Aperto "]}])
        self.assertEqual(clean, [{"category": "Aumento", "keywords": ["Aperto"]}])
        with self.assertRaisesRegex(ValueError, "distinti"):
            normalize_profile([*clean, {"category": "aumento", "keywords": []}])

    def test_put_persists_json_before_online_lookup_and_get_reloads_saved_interests(self):
        save_profile(self.profile, [{"category": "Aumento", "keywords": []}])
        with SiteAPI(self.project, ("127.0.0.1", 0)) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                host, port = server.server_address
                origin = f"http://{host}:{port}"

                def request(method, path, **kwargs):
                    with closing(HTTPConnection(host, port, timeout=3)) as conn:
                        conn.request(method, path, **kwargs)
                        response = conn.getresponse()
                        return response.status, json.load(response)

                _, before = request("GET", "/api/interests?expand=0")
                body = json.dumps({"revision": before["revision"], "interests": [
                    {"category": "Aperto", "keywords": ["opensource"]},
                ]})
                headers = {"Origin": origin, "Content-Type": "text/plain;charset=UTF-8"}
                with patch("backend.site_server.expanded_interests", side_effect=OSError("offline")) as expand:
                    status, saved = request("PUT", "/api/interests", body=body, headers=headers)
                    self.assertEqual(status, 200)
                    self.assertEqual(request("GET", "/api/interests?expand=0"), (200, saved))
                    expand.assert_not_called()
                self.assertEqual(json.loads(self.profile.read_bytes()), saved["interests"])
                self.assertEqual(request("PUT", "/api/interests", body=body, headers=headers)[0], 409)
                self.assertEqual(request("PUT", "/api/interests",
                                         headers={**headers, "Origin": "https://example.org"})[0], 403)
            finally:
                server.shutdown()
                thread.join()

    def test_dictionary_parsers_keep_only_explicit_relations(self):
        html = ('<p class="sct-macrotipo">Sinonimi</p><p><a href="/parole/sinonimi-e-contrari/ricerca">ricerca</a></p>'
                '<p class="sct-macrotipo">Contrari</p><p><a href="/parole/sinonimi-e-contrari/calo">calo</a></p>'
                '<div><a href="/parole/sinonimi-e-contrari/altro">altro</a></div>')
        self.assertEqual(parse_virgilio(html), {"synonyms": ["ricerca"], "antonyms": ["calo"]})
        text = ("== {{-it-}} ==\n{{-sin-}}\n* [[perlustrazione]]\n{{-ant-}}\n* [[abbandono]]\n"
                "== {{-en-}} ==\n{{-sin-}}\n* [[survey]]")
        self.assertEqual(wiki_relations(text), ({"synonyms": ["perlustrazione"], "antonyms": ["abbandono"]}, None))
        form = "== {{-it-}} ==\n# ''plurale di'' [[esplorazione]]"
        self.assertEqual(wiki_relations(form)[1], "esplorazione")
        translated = (
            "=={{-en-}}==\n# [[risorsa]] [[aperta]], [[disponibile]]\n#* ''Esempio [[ignorato]]''\n"
            "=={{-it-}}==\n# definizione con [[parole]] da escludere"
        )
        self.assertEqual(wiki_relations(translated)[0], {"synonyms": ["risorsa aperta", "disponibile"], "antonyms": []})
        treccani = ('<div class="term-content"><div class="term-paragraph0"><p>≈ chiaro, [qualifica] evidente. '
                    '↔ oscuro, ambiguo. ↑ ulteriore.</p></div></div><p>≈ esterno.</p>')
        self.assertEqual(parse_treccani(treccani), {"synonyms": ["chiaro", "evidente"], "antonyms": ["oscuro", "ambiguo"]})
        with (patch("backend.lexicon.fetch_entry", return_value=None),
              patch("backend.lexicon.wikizionario", return_value=(wiki_relations(translated)[0], {
                  "name": "Wikizionario", "url": "https://it.wiktionary.org/wiki/open_source",
              })) as wiki):
            self.assertEqual(lexicon_entry("opensource")["synonyms"], ["risorsa aperta", "disponibile", "open source"])
            wiki.assert_called_once_with("open source")

    def test_daily_api_reads_legacy_log_by_date_and_hides_private_details(self):
        output = self.project / "output"
        output.mkdir()
        audit = {"collected_at": NOW.isoformat(), "channels": [], "candidates": [{
            "id": "abcdefghijk", "title": "Incremento", "score": 47, "transcription_error": "/private/path",
            "sources": [{"url": "https://example.com/", "context": "raw text", "points": 0}],
        }]}
        (output / "edition-shorts-2026-11-18.json").write_text(json.dumps(audit), encoding="utf-8")
        view = shorts_view(self.project, "2026-11-18")
        video, = view["candidates"]
        self.assertEqual(video["url"], "https://www.youtube.com/shorts/abcdefghijk")
        self.assertIsNone(video["channel"])
        self.assertNotIn("transcription_error", video)
        self.assertNotIn("context", video["sources"][0])
        with self.assertRaises(FileNotFoundError):
            shorts_view(self.project, "2026-11-17")
