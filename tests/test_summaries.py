import json
import sqlite3
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from backend.collectors.article import ArticleText
from backend.collectors.rss import MISSING_SUMMARY, parse_feed
from backend.database import read_acquisition, store_run
from backend.pipeline import main
from backend.summaries import LlamaCpp, Ollama, ProviderUnavailable, apply_summaries, validate_summary


CONFIG = {
    "base_url": "http://127.0.0.1:8081",
    "model": "lfm-local",
    "timeout_seconds": 1800,
}


def card(title, summary="Il progetto Linux analizza dati di 4 satelliti."):
    return {
        "title": title,
        "summary": summary,
        "original_url": "https://example.com/" + title.lower().replace(" ", "-"),
        "category": "Scienza",
        "source_name": "Testata",
        "published_at": "2026-11-16T09:00:00Z",
    }


class SummariesTest(unittest.TestCase):
    def test_rss_body_reaches_model_without_leaking_private_fields_into_edition(self):
        day = date(2026, 11, 16)
        now = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
        text = ("La missione analizza l'atmosfera di 4 satelliti attraverso sensori ottici; "
                "i risultati saranno pubblicati dopo la calibrazione degli strumenti a terra.")
        feed = f"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
          <item><title>Missione NASA</title><link>https://example.com/missione</link>
          <content:encoded><![CDATA[<p>{text}</p><script>da ignorare</script>]]></content:encoded></item>
        </channel></rss>"""
        source = {"url": "https://example.com/feed", "name": "Testata", "category": "Scienza"}
        parsed, = parse_feed(feed.encode(), source, now)
        self.assertEqual(parsed["_rss_text"], text)
        with TemporaryDirectory() as temporary:
            db = Path(temporary) / "news.sqlite3"
            old_card = {key: value for key, value in parsed.items() if not key.startswith("_")}
            run, _, _ = store_run(db, day, now, [old_card], [])
            store_run(db, day, now, [parsed], [])
            _, [saved] = read_acquisition(db, day, run, include_summary_sources=True)
            _, public = read_acquisition(db, day, run)
        self.assertEqual(public, [old_card])
        provider = Mock()
        provider.generate.return_value = ('{"summary":"La missione studia 4 satelliti."}', "lfm-local")
        enrich = Mock()
        [result], [audit] = apply_summaries([(80, saved)], provider, enrich)
        self.assertIn(text, provider.generate.call_args.args[0])
        enrich.assert_not_called()
        self.assertEqual(audit["input_source"], "rss_content")
        self.assertEqual(result, old_card | {"summary": "La missione studia 4 satelliti."})

    def test_google_news_without_excerpt_can_use_publisher_rss_from_old_acquisition(self):
        day = date(2026, 11, 16)
        now = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
        original = card("Missione NASA", MISSING_SUMMARY) | {
            "original_url": "https://news.google.com/rss/articles/test",
            "_publisher_url": "https://example.com/",
        }
        homepage = b'<link rel="alternate" type="application/rss+xml" href="/feed/">'
        feed = b"""<rss><channel>
          <item><title>Missione NASA</title><link>https://example.com/articolo</link>
          <pubDate>Mon, 16 Nov 2026 09:00:00 GMT</pubDate>
          <description>La squadra ha collocato nuovi sensori ottici sulle piattaforme di rilevazione.
          Gli strumenti registreranno dati su 4 satelliti per la ricerca atmosferica.</description></item>
        </channel></rss>"""
        with TemporaryDirectory() as temporary:
            db = Path(temporary) / "news.sqlite3"
            run, _, _ = store_run(db, day, now, [original], [])
            with sqlite3.connect(db) as connection:
                connection.execute("UPDATE articles SET card = json_remove(card, '$._publisher_url')")
            connection.close()
            _, [saved] = read_acquisition(db, day, run, include_summary_sources=True)
        provider = Mock()
        provider.generate.return_value = ('{"summary":"Gli strumenti monitoreranno 4 satelliti."}', "lfm-local")
        with patch("backend.collectors.article.public_document", side_effect=[
            ("https://example.com/", homepage, "utf-8"),
            ("https://example.com/feed/", feed, "utf-8"),
        ]) as fetch:
            [result], [audit] = apply_summaries([(80, saved)], provider, ArticleText(now))
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result["original_url"], original["original_url"])
        self.assertEqual(result["summary"], "Gli strumenti monitoreranno 4 satelliti.")
        self.assertEqual((audit["status"], audit["input_source"]), ("generated", "publisher_rss"))

    def test_paywall_and_non_article_text_are_ignored(self):
        text = (b"Il progetto mette in servizio sensori ottici capaci di seguire 4 satelliti, "
                b"con gruppi indipendenti per la calibrazione nelle stazioni di terra.")
        url = "https://example.com/missione-nasa"
        original = card("Missione NASA", MISSING_SUMMARY) | {"original_url": url}
        for html, expected in (
            (b"<article><nav><p>" + text + b"</p></nav></article>", ("", "no_usable_text")),
            (b'<script type="application/ld+json">{"isAccessibleForFree":false}</script>'
             b"<article><p>" + text + b"</p></article>", ("", "no_usable_text")),
            (b"<article><p>" + text + b"</p></article>", (text.decode(), "publisher_page")),
        ):
            with self.subTest(expected=expected[1]), patch(
                "backend.collectors.article.public_document", return_value=(url, html, "utf-8"),
            ):
                self.assertEqual(ArticleText(datetime(2026, 11, 16, 12, tzinfo=timezone.utc))(original), expected)

    def test_empty_valid_response_records_model_abstention_and_keeps_excerpt(self):
        original = card("Missione NASA")
        provider = Mock()
        provider.generate.return_value = ('{"summary":""}', "lfm-local")
        [result], [audit] = apply_summaries([(80, original)], provider)
        self.assertEqual(result, original)
        self.assertEqual(audit["status"], "insufficient_facts")

    def test_summary_validation_rejects_extra_fields_markup_and_new_numbers(self):
        excerpt = "Il progetto riguarda 4 satelliti."
        for payload in (
            '{"summary":"Sono 4 satelliti.","category":"Tecnologia"}',
            '{"summary":"Sono 4 satelliti.","summary":"Altra frase."}',
            '{"summary":"<b>Sono 4 satelliti.</b>"}',
            '{"summary":"Sono 5 satelliti."}',
            '{"summary":""}',
            '{"summary":null}',
            r'{"summary":"\ud800"}',
            'Non JSON',
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                validate_summary(payload, "Studio sui satelliti", excerpt)
        self.assertEqual(validate_summary('{"summary":"Il progetto studia 4 satelliti."}',
                                          "Studio sui satelliti", excerpt),
                         "Il progetto studia 4 satelliti.")

    def test_provider_contracts_use_structured_output_and_handle_truncation(self):
        text = '{"summary":"Il progetto studia 4 satelliti."}'
        for client, response, route, status in (
            (Ollama(CONFIG), {"model": "lfm-local", "done": True, "done_reason": "stop",
                              "message": {"content": text}}, "/api/chat", "done_reason"),
            (LlamaCpp(CONFIG), {"model": "lfm-local", "choices": [{"finish_reason": "stop",
                                "message": {"content": text}}]}, "/v1/chat/completions", "finish_reason"),
        ):
            with self.subTest(route=route), patch.object(client, "post", return_value=response) as request:
                self.assertEqual(client.generate("Titolo ed estratto"), (text, "lfm-local"))
                path, body = request.call_args.args
                self.assertEqual(path, route)
                self.assertFalse(body["stream"])
                if route == "/api/chat":
                    self.assertFalse(body["think"])
                    self.assertNotIn("reasoning_budget_tokens", body)
                    self.assertEqual(body["format"]["required"], ["summary"])
                    response[status] = "length"
                else:
                    self.assertEqual(body["reasoning_budget_tokens"], 0)
                    self.assertEqual(body["response_format"]["schema"]["required"], ["summary"])
                    response["choices"][0][status] = "length"
                with self.assertRaisesRegex(ValueError, "incompleta"):
                    client.generate("Titolo ed estratto")

    def test_missing_excerpt_and_failures_keep_source_text(self):
        selected = [(81, card("Primo", MISSING_SUMMARY)), (72, card("Secondo")),
                    (64, card("Terzo")), (61, card("Quarto")), (51, card("Quinto"))]
        provider = Mock()
        provider.generate.side_effect = [
            ('{"summary":"Sono analizzati dati di 4 satelliti."}', "lfm-local"),
            ('{"summary":"Sono stati lanciati 5 satelliti."}', "lfm-local"),
            ProviderUnavailable("timeout"),
        ]
        with self.assertLogs("backend.summaries", level="WARNING"):
            cards, audit = apply_summaries(selected, provider)
        self.assertEqual(provider.generate.call_count, 3)
        self.assertEqual([entry["status"] for entry in audit], [
            "missing_excerpt", "generated", "invalid_response", "provider_unavailable", "provider_unavailable",
        ])
        self.assertEqual([entry["ranking_score"] for entry in audit], [81, 72, 64, 61, 51])
        self.assertEqual(cards[1]["summary"], "Sono analizzati dati di 4 satelliti.")
        self.assertEqual(cards[:1] + cards[2:], [selected[index][1] for index in (0, 2, 3, 4)])

    def test_pipeline_sends_only_selected_stories_and_preserves_ranking(self):
        day = date(2026, 11, 16)
        now = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as temporary, patch("backend.pipeline.subprocess.run"):
            project = Path(temporary)
            (project / "site").mkdir()
            (project / "site" / "hugo.toml").touch()
            (project / "docker-compose.yml").touch()
            config = project / "summaries.yaml"
            config.write_text(json.dumps(CONFIG | {"provider": "llama_cpp", "model_revision": "Q4_K_M"}),
                              encoding="utf-8")
            run_id, _, _ = store_run(project / "data" / "news.sqlite3", day, now, [
                card("Linux e open source"),
                card("Missione NASA", "La NASA ha pubblicato immagini di 4 satelliti."),
                card("Un concorso locale", "Il comune presenta il progetto."),
            ], [])
            args = ["--date", str(day), "--run-id", str(run_id), "--project-dir", str(project)]
            path = project / "output" / f"edition-ranked-{day}.json"
            main(args)
            original = json.loads(path.read_text(encoding="utf-8"))
            with patch.object(LlamaCpp, "generate",
                              return_value=('{"summary":"Il progetto riguarda 4 satelliti."}', "modello-server")) as call:
                main(args + ["--summary-config", str(config)])
            self.assertEqual(call.call_count, 2)
            self.assertNotIn("concorso", str(call.call_args_list))
            updated = json.loads(path.read_text(encoding="utf-8"))
            for before, after in zip([original["featured"], *original["stories"]],
                                     [updated["featured"], *updated["stories"]]):
                self.assertEqual(after, before | {"summary": "Il progetto riguarda 4 satelliti."})
            audit_file = project / "output" / f"edition-summaries-{day}.json"
            audit = json.loads(audit_file.read_text(encoding="utf-8"))
            self.assertEqual(audit["model_revision"], "Q4_K_M")
            self.assertEqual(audit["articles"][0]["response_model"], "modello-server")
            self.assertGreater(audit["articles"][0]["ranking_score"], audit["articles"][1]["ranking_score"])
