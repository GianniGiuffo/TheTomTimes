import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.collectors.youtube import DEFAULT_YOUTUBE, list_shorts, load_youtube, shorts_url, subtitle_tracks
from backend.database import store_run
from backend.main import SITE_DIR, validate_edition
from backend.pipeline import main
from backend.shorts import inspect_short, rank_shorts
from backend.video_ranking import score_video, select_videos, source_cards


NOW = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
INTERESTS = {"language": "it", "interests": [{"category": "Tecnologia", "keywords": ["Linux", "open source"]}]}
FIRST = "abcdefghijk"
SECOND = "abcdefghijl"


class ShortsTest(unittest.TestCase):
    def setUp(self):
        self.config = load_youtube(DEFAULT_YOUTUBE)
        self.channel = self.config["channels"][0]
        self.config["channels"] = [self.channel]

    def video(self, video_id=FIRST, **changes):
        return {
            "id": video_id, "channel_id": self.channel["id"], "title": "Linux: un nuovo aggiornamento",
            "description": "", "published_at": (NOW - timedelta(hours=1)).isoformat(),
            "date_precision": "second", "duration": 45, "tracks": [], "language": "it",
            **changes,
        }

    def test_only_actual_shorts_tab_entries_are_eligible(self):
        response = {
            "channel_id": self.channel["id"], "webpage_url": "https://www.youtube.com/@breakingitaly/shorts",
            "entries": [
                {"id": FIRST, "url": shorts_url(FIRST), "duration": 161},
                {"id": SECOND, "url": f"https://www.youtube.com/watch?v={SECOND}", "duration": 20},
                {"id": FIRST, "url": shorts_url(FIRST)},
                {"id": "123", "url": shorts_url("123")},
            ],
        }
        with patch("backend.collectors.youtube.yt_dlp", return_value=json.dumps(response).encode()):
            self.assertEqual(list_shorts(self.channel, 8), [FIRST])
        response["webpage_url"] = response["webpage_url"].replace("/shorts", "/videos")
        with patch("backend.collectors.youtube.yt_dlp", return_value=json.dumps(response).encode()):
            with self.assertRaises(ValueError):
                list_shorts(self.channel, 8)

    def test_original_creator_captions_precede_asr_and_translations(self):
        track = [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=id"}]
        data = {
            "language": "it", "subtitles": {"en": track, "it": track},
            "automatic_captions": {"it-orig": track, "en": [{"ext": "json3", "url": track[0]["url"] + "&tlang=en"}]},
        }
        self.assertEqual(subtitle_tracks(data, "it"), [
            {"language": "it", "provenance": "creator"},
            {"language": "it-orig", "provenance": "automatic"},
            {"language": "en", "provenance": "creator"},
        ])

    def test_cached_caption_and_whisper_fallback_respect_budget(self):
        first = self.video(tracks=[{"language": "it", "provenance": "creator"}])
        second = self.video(SECOND, duration=50)
        third = self.video("abcdefghijm", duration=52)
        caption = {"provenance": "creator", "segments": [{"start": 2, "text": "Linux open source"}]}
        speech = {**caption, "provenance": "whisper"}
        self.config["whisper"]["audio_budget_seconds"] = 50
        with TemporaryDirectory() as temporary:
            db = Path(temporary) / "shorts.sqlite3"
            model = Path(temporary) / "base-q5_1.bin"
            model.touch()
            self.config["whisper"]["model"] = str(model)
            with (patch("backend.shorts.list_shorts", return_value=[FIRST, SECOND, third["id"]]),
                  patch("backend.shorts.read_metadata", side_effect=[first, second, third]),
                  patch("backend.shorts.read_captions", return_value=caption),
                  patch("backend.shorts.shutil.which", return_value="found"),
                  patch("backend.shorts.transcribe", return_value=speech) as asr):
                cards, audit = rank_shorts(db, self.config, INTERESTS, NOW, [])
            asr.assert_called_once()
            self.assertEqual(asr.call_args.args[0]["id"], SECOND)
            self.assertEqual(audit["whisper_audio_seconds"], 50)
            self.assertEqual(len(cards), 1)
            self.assertEqual(inspect_short(db, FIRST)["transcript"], caption)
            self.assertEqual(inspect_short(db, SECOND)["transcript"], speech)
            with (patch("backend.shorts.list_shorts", side_effect=OSError("offline")),
                  patch("backend.shorts.read_metadata") as metadata,
                  patch("backend.shorts.read_captions") as captions):
                fallback, audit = rank_shorts(db, self.config, INTERESTS, NOW, [], replay=False)
            metadata.assert_not_called()
            captions.assert_not_called()
            self.assertEqual(fallback, cards)
            self.assertEqual(audit["channels"][0]["status"], "cache")

    def test_rank_uses_timestamp_caps_metadata_and_values_corroboration(self):
        topics = [("Tecnologia", ["linux", "open source"])]
        phrase = "Oggi il kernel Linux adotta questo nuovo driver open source"
        article = {"title": "Linux e il nuovo driver", "summary": phrase, "original_url": "https://example.com/a",
                   "source_name": "Fedora"}
        video = self.video(
            title="Linux e open source",
            description="Fonte Linux https://example.com/a\nSponsor Linux https://amzn.to/esempio",
            transcript={"segments": [{"start": 6, "text": phrase}, {"start": 10, "text": "Secondo Fedora, Linux evolve"}]},
        )
        page = {"status": "read", "url": "https://example.com/a", "title": article["title"], "text": phrase}
        score = score_video(video, topics, self.channel, NOW, self.config, source_cards([article]),
                            source_pages={page["url"]: page})
        self.assertEqual(score["components"]["relevance"], 65)
        self.assertEqual(score["components"]["sources"], 15)
        self.assertEqual(score["matches"][0]["start"], 6)
        self.assertEqual(score["sources"][1]["points"], 0)
        self.assertEqual(score["sources"][2]["name"], "Fedora")
        self.assertEqual(score["sources"][2]["start"], 10)
        self.assertEqual(score["sources"][2]["points"], 0)
        metadata = score_video({**video, "transcript": None}, topics, self.channel, NOW, self.config, {})
        self.assertEqual(metadata["components"]["relevance"], 32.5)
        self.assertTrue(metadata["provisional"])
        self.assertEqual(metadata["components"]["sources"], 0)
        duplicate = {**video, "id": SECOND, "channel_id": "second-channel"}
        selected = select_videos([(video, score), (duplicate, score.copy())], self.config)
        self.assertEqual([item[0]["id"] for item in selected], [FIRST])

    def test_publisher_accepts_shorts_but_rejects_invalid_or_duplicate_ids(self):
        article = {"title": "Notizia Linux", "category": "Tecnologia", "summary": "Sommario"}
        card = {**article, "youtube_id": FIRST, "source_name": "Geopop"}
        edition = {"date": NOW.date().isoformat(), "title": "Edizione", "featured": article, "stories": [],
                   "videos": [card]}
        validate_edition(edition, NOW.date(), SITE_DIR)
        with self.assertRaisesRegex(ValueError, "duplicato"):
            validate_edition({**edition, "videos": [card, card]}, NOW.date(), SITE_DIR)
        with self.assertRaisesRegex(ValueError, "ID YouTube"):
            validate_edition({**edition, "videos": [{**card, "youtube_id": "watch?v=123"}]}, NOW.date(), SITE_DIR)

    def test_pipeline_reuses_cached_shorts_and_publishes_video_audit(self):
        day = NOW.date()
        speech = {"provenance": "automatic", "segments": [{"start": 1, "text": "Linux e open source"}]}
        video = self.video(tracks=[{"language": "it", "provenance": "automatic"}])
        self.config["whisper"]["audio_budget_seconds"] = 0
        article = {"title": "Linux e open source", "category": "Tecnologia", "summary": "Sommario",
                   "source_name": "Fedora", "original_url": "https://example.com/a"}
        with TemporaryDirectory() as temporary:
            project = Path(temporary)
            site = project / "site"
            site.mkdir()
            (site / "hugo.toml").touch()
            (project / "docker-compose.yml").touch()
            database = project / "data" / "news.sqlite3"
            run_id, _, _ = store_run(database, day, NOW, [article], [])
            with (patch("backend.shorts.list_shorts", return_value=[FIRST]),
                  patch("backend.shorts.read_metadata", return_value=video),
                  patch("backend.shorts.read_captions", return_value=speech)):
                rank_shorts(database, self.config, INTERESTS, NOW, [article])
            with (patch("backend.pipeline.subprocess.run") as compose,
                  patch("backend.shorts.list_shorts") as discovery):
                main(["--project-dir", str(project), "--date", day.isoformat(), "--run-id", str(run_id),
                      "--youtube-config", str(DEFAULT_YOUTUBE)])
            compose.assert_called_once()
            discovery.assert_not_called()
            edition = json.loads((site / "content" / "daily" / f"{day}.md").read_bytes())
            self.assertEqual(edition["params"]["videos"][0]["youtube_id"], FIRST)
            audit = json.loads((project / "output" / f"edition-shorts-{day}.json").read_bytes())
            self.assertTrue(audit["candidates"][0]["selected"])
