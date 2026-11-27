import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.collectors.linked_sources import extract_page, fetch_source_page, load_source_pages
from backend.database import connect
from backend.video_sources import analyze_citations, citations_for, terms_for_translation, urls_to_check


class LinkedSourcesTest(unittest.TestCase):
    def test_readable_text_uses_main_and_ignores_navigation_and_cookie_boxes(self):
        html = ("<!doctype html><html><title>Notizia</title><body><nav><p>Questo è un testo di navigazione.</p></nav>"
                "<main><h1>Voyager 1</h1><p>La missione Voyager continua a trasmettere nuove misurazioni verso Terra.</p>"
                '<div class="cookie-banner"><p>Accetta cookie e condizioni generali del sito.</p></div></main>'
                "<footer><p>Queste altre notizie non fanno parte della pagina.</p></footer></body></html>")
        page = extract_page(html)
        self.assertEqual(page["status"], "read")
        self.assertEqual(page["title"], "Voyager 1")
        self.assertIn("misurazioni", page["text"])
        self.assertNotIn("cookie", page["text"])
        self.assertNotIn("navigazione", page["text"])
        self.assertEqual(extract_page('<script>{"isAccessibleForFree": false}</script>')["status"], "restricted")

    def test_pages_must_be_readable_and_pertinent_even_without_profile_matches(self):
        video = {"title": "Voyager comunica dalla missione interstellare",
                 "description": "https://example.com/voyager\nhttps://example.com/altra\nhttps://example.com/assente"
                                "\nSponsor: https://amzn.to/test",
                 "transcript": {"segments": []}}
        citations = citations_for(video, {})
        urls = urls_to_check([citations])
        self.assertNotIn("https://amzn.to/test", urls)
        pages = {
            "https://example.com/voyager": {"status": "read", "title": "Missione Voyager interstellare",
                                            "text": "La sonda continua le proprie attività oltre il Sistema Solare."},
            "https://example.com/altra": {"status": "read", "title": "Guida alla preparazione della pizza",
                                          "text": "Istruzioni per impastare la farina e preparare il forno in casa."},
            "https://example.com/assente": {"status": "unavailable"},
        }
        pertinent, unrelated, unavailable, advert = analyze_citations(video, citations, pages)
        self.assertEqual((pertinent["analysis"], pertinent["points"]), ("pertinent", 7.5))
        self.assertEqual((unrelated["analysis"], unrelated["points"]), ("not_relevant", 0))
        self.assertEqual((unavailable["analysis"], unavailable["points"]), ("unavailable", 0))
        self.assertEqual((advert["analysis"], advert["points"]), ("promotional", 0))

    def test_sources_reuse_verified_cache_and_replay_does_not_request_links(self):
        with TemporaryDirectory() as directory, closing(connect(Path(directory) / "test.sqlite3")) as db:
            now = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
            url = "https://example.com/voyager"
            page = {"status": "read", "url": url, "title": "Voyager", "text": "Dati della missione"}
            with patch("backend.collectors.linked_sources.fetch_source_page", return_value=page) as fetch:
                self.assertEqual(load_source_pages(db, {url: url}, now), {url: page})
                self.assertEqual(load_source_pages(db, {url: url}, now, replay=True), {url: page})
                missing = "https://example.com/missing"
                self.assertEqual(load_source_pages(db, {missing: missing}, now, replay=True), {})
                fetch.assert_called_once_with(url)

    def test_foreign_page_needs_a_matched_concept_and_promotional_campaigns_are_excluded(self):
        source_url = "https://example.com/friendship"
        promotion = "https://example.com/it/campaign/black-friday-deals"
        video = {"id": "abcdefghijk", "language": "en", "title": "Proposta per dare valore legale all’amicizia",
                 "description": f"Amicizia e diritto: {source_url}\n{promotion}"}
        citations = citations_for(video, {})
        self.assertEqual(urls_to_check([citations]), {source_url: source_url})
        pages = {source_url: {"status": "read", "language": "en", "title": "Should friendship be legally recognised?",
                              "text": "The proposal concerns legal recognition and changes to the social system."}}
        self.assertIn("amicizia", terms_for_translation([video], {video["id"]: citations}, pages))
        self.assertEqual(analyze_citations(video, citations, pages)[0]["points"], 0)
        credited, skipped = analyze_citations(video, citations, pages, {"amicizia": {"en": "Friendship"}})
        self.assertEqual((credited["analysis"], credited["points"]), ("pertinent", 7.5))
        self.assertIn("amicizia", credited["matching_terms"])
        self.assertEqual((skipped["analysis"], skipped["points"]), ("promotional", 0))

    def test_source_fetch_cannot_follow_a_link_to_loopback(self):
        self.assertEqual(fetch_source_page("https://127.0.0.1/secret"), {"status": "unavailable"})
