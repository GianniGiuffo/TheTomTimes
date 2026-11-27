"""Collect, retain and rank YouTube Shorts for one briefing."""

import argparse
import json
import logging
import math
import shutil
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from backend.collectors.rss import clip_text
from backend.collectors.linked_sources import load_source_pages
from backend.collectors.youtube import METADATA_TTL, list_shorts, read_captions, read_metadata, shorts_url, transcribe
from backend.database import DEFAULT_DB, connect, title_key
from backend.interests import LEXICON_NAME
from backend.lexicon import translated_titles
from backend.video_ranking import score_video, select_videos, source_cards, terms_for
from backend.video_sources import REFERENCE, citations_for, terms_for_translation, urls_to_check


LOG = logging.getLogger(__name__)


def read_cache(db, channel, start, end, limit, ids=None):
    query = "SELECT video_id, checked_at, metadata, transcript FROM youtube_shorts WHERE channel = ?"
    if ids is None:
        rows = db.execute(query + " AND published_at BETWEEN ? AND ? ORDER BY published_at DESC LIMIT ?",
                          (channel, start, end, limit))
    elif ids:
        placeholders = ", ".join("?" for _ in ids)
        rows = db.execute(query + f" AND video_id IN ({placeholders})", (channel, *ids))
    else:
        return {}
    return {row["video_id"]: (row["checked_at"], json.loads(row["metadata"]), json.loads(row["transcript"] or "null"))
            for row in rows}


def store_metadata(db, video, now):
    with db:
        db.execute(
            "INSERT INTO youtube_shorts (video_id, channel, published_at, checked_at, metadata) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(video_id) DO UPDATE SET channel=excluded.channel, published_at=excluded.published_at, "
            "checked_at=excluded.checked_at, metadata=excluded.metadata "
            "WHERE youtube_shorts.checked_at <= excluded.checked_at",
            (video["id"], video["channel_id"], video["published_at"], now.isoformat(), json.dumps(video)),
        )


def store_transcript(db, video, transcript):
    with db:
        db.execute("UPDATE youtube_shorts SET transcript = ? WHERE video_id = ? AND transcript IS NULL",
                   (json.dumps(transcript), video["id"]))
        row = db.execute("SELECT transcript FROM youtube_shorts WHERE video_id = ?", (video["id"],)).fetchone()
    video["transcript"] = json.loads(row["transcript"])


def collect_channel(db, channel, config, language, now, *, replay=False):
    start = (now - timedelta(hours=config["window_hours"])).isoformat()
    end = now.isoformat()
    report = {"channel": channel["name"], "status": "ok", "listed": 0, "with_metadata": 0, "errors": []}
    limit = config["shorts_per_channel"]
    ids = None
    if replay:
        report["status"] = "replay"
    else:
        try:
            ids = list_shorts(channel, limit)
            report["listed"] = len(ids)
        except (OSError, ValueError) as error:
            report.update(status="cache", errors=[str(error)])
            LOG.warning("Scheda Shorts di %s: %s", channel["name"], error)
    cached = read_cache(db, channel["id"], start, end, limit, ids)
    if ids is None:
        ids = cached.keys()
    refresh_after = (now - METADATA_TTL).isoformat()
    videos = []
    for video_id in ids:
        checked, video, transcript = cached.get(video_id, ("", None, None))
        if video is None or (report["status"] == "ok" and not transcript and checked < refresh_after
                             and start <= video["published_at"] <= end):
            try:
                video = read_metadata(video_id, channel, language)
                store_metadata(db, video, now)
            except (OSError, ValueError) as error:
                report["errors"].append(f"{video_id}: {error}")
                LOG.warning("Metadati Short %s: %s", video_id, error)
        if video and start <= video["published_at"] <= end:
            videos.append({**video, "transcript": transcript})
    report["with_metadata"] = len(videos)
    return videos, report


def enrich_speech(db, videos, config, language):
    remaining = config["audio_budget_seconds"]
    for video in videos:
        if video["transcript"]:
            continue
        transcript = read_captions(video["id"], video["tracks"]) if video["tracks"] else None
        if transcript:
            store_transcript(db, video, transcript)
    if not remaining:
        return 0
    remote = config.get("ssh_target")
    requirements = ("ffmpeg", "ssh" if remote else config["executable"])
    missing = next((tool for tool in requirements if not shutil.which(tool)), None)
    unavailable = None
    if missing:
        unavailable = f"Eseguibile assente: {missing}"
    elif not remote and not Path(config["model"]).is_file():
        unavailable = f"Modello Whisper assente: {config['model']}"
    if unavailable:
        LOG.warning("%s", unavailable)
    for video in videos:
        duration = video["duration"]
        if video["transcript"] or type(duration) not in (int, float) or not 0 < duration <= remaining:
            continue
        if unavailable:
            video["transcription_error"] = unavailable
            continue
        remaining -= math.ceil(duration)
        try:
            transcript = transcribe(video, config, language)
            if transcript:
                store_transcript(db, video, transcript)
        except (OSError, ValueError) as error:
            video["transcription_error"] = str(error)
            LOG.warning("Trascrizione Short %s: %s", video["id"], error)
    return config["audio_budget_seconds"] - remaining


def video_card(video, decision, channel):
    text = REFERENCE.sub(" ", video["description"])
    if not text.strip() and video["transcript"]:
        text = " ".join(segment["text"] for segment in video["transcript"]["segments"])
    summary = clip_text(" ".join(text.split()), 240)
    return {
        "youtube_id": video["id"], "category": decision["category"], "title": video["title"],
        "source_name": channel["name"], "summary": summary or video["title"],
    }


def rank_shorts(path, config, interests, now, articles, *, replay=False):
    channels = {item["id"]: item for item in config["channels"]}
    language = interests["language"]
    categories = terms_for(interests["interests"], config.get("aliases", {}))
    exclusions = {item["category"]: [title_key(term) for term in item.get("exclude", [])]
                  for item in interests["interests"]}
    article_sources = source_cards(articles)
    reports = []
    videos = []
    with closing(connect(path)) as db:
        for channel in channels.values():
            collected, report = collect_channel(db, channel, config, language, now, replay=replay)
            videos.extend(collected)
            reports.append(report)
        # Only metadata signals determine which missing transcripts get CPU time first.
        videos.sort(key=lambda video: (
            -score_video(video, categories, channels[video["channel_id"]], now, config, {},
                         preliminary=True, exclusions=exclusions)["score"],
            video["id"],
        ))
        consumed = 0 if replay else enrich_speech(db, videos, config["whisper"], language)
        citations = {video["id"]: citations_for(video, article_sources) for video in videos}
        pages = load_source_pages(db, urls_to_check(citations.values()), now, replay=replay)

    translation_terms = terms_for_translation(videos, citations, pages, language)
    translations = translated_titles(path.parent / LEXICON_NAME, translation_terms, replay=replay)
    ranked = [(video, score_video(video, categories, channels[video["channel_id"]], now, config, article_sources,
                                  exclusions=exclusions, citations=citations[video["id"]], source_pages=pages,
                                  translations=translations, language=language))
              for video in videos]
    ranked.sort(key=lambda item: (item[1]["score"], item[0]["published_at"], item[0]["id"]), reverse=True)
    selected = select_videos(ranked, config)
    audit = {
        "collected_at": now.isoformat(),
        "minimum_score": config["minimum_score"],
        "edition_size": config["edition_size"],
        "channels": reports,
        "whisper_audio_seconds": consumed,
        "candidates": [{
            "id": video["id"], "title": video["title"], "published_at": video["published_at"],
            "channel": channels[video["channel_id"]]["name"],
            "duration_seconds": video["duration"],
            "date_precision": video["date_precision"],
            "transcript_origin": (video["transcript"] or {}).get("provenance"),
            "transcript_words": sum(len(segment["text"].split())
                                    for segment in (video["transcript"] or {}).get("segments", [])),
            "description_chars": len(video["description"]),
            "transcription_error": video.get("transcription_error"),
            **decision,
        } for video, decision in ranked],
    }
    return [video_card(video, decision, channels[video["channel_id"]]) for video, decision in selected], audit


def inspect_short(path, video_id):
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        row = db.execute("SELECT metadata, transcript FROM youtube_shorts WHERE video_id = ?", (video_id,)).fetchone()
    if row is None:
        raise ValueError(f"Short {video_id} assente dalla cache")
    return json.loads(row[0]) | {"transcript": json.loads(row[1] or "null")}


def report_text(audit):
    candidates = audit["candidates"]
    threshold = audit.get("minimum_score")
    selected = sum(item["selected"] for item in candidates)
    speech = sum(bool(item["transcript_origin"]) for item in candidates)
    reasons = {
        "selected": "Selezionato",
        "below_threshold": "Sotto soglia",
        "excluded_term": "Contiene un termine escluso",
        "channel_already_selected": "Canale già selezionato",
        "similar_story": "Notizia già coperta",
        "edition_full": "Posti esauriti",
    }
    origins = {"creator": "Creator", "automatic": "Automatici", "whisper": "Whisper"}
    fields = {"speech": "parlato", "title": "titolo", "description": "descrizione"}
    lines = [
        "# Graduatoria Shorts",
        "",
        f"Raccolta del {audit['collected_at']}. {selected} selezionati su {len(candidates)}. "
        f"{speech} candidati con testo del parlato.",
        f"Soglia editoriale {threshold:g}/100." if threshold is not None else "",
        "",
        "| Short | Canale | Totale | Pertinenza / Fonti / Recenza / Canale | Parlato | Esito e riscontri |",
        "| --- | --- | ---: | ---: | --- | --- |",
    ]
    for item in candidates:
        title = item["title"].replace("[", r"\[").replace("]", r"\]").replace("|", r"\|")
        origin = origins.get(item["transcript_origin"], "Assente")
        words = item.get("transcript_words")
        if words:
            origin += f", {words} parole"
        matches = []
        for match in item["matches"]:
            field = fields[match["field"]]
            if "start" in match:
                minutes, seconds = divmod(int(match["start"]), 60)
                field += f" {minutes}:{seconds:02}"
            matches.append(f"{match['term']} ({field})")
        rejected = [item["term"] for item in item.get("exclusions", [])]
        evidence = ", ".join(matches + rejected) or "nessun termine riconosciuto"
        reason = reasons.get(item["reason"], item["reason"])
        if threshold is not None and item["reason"] == "below_threshold":
            reason += f" di {threshold - item['score']:.2f}"
        values = " / ".join(f"{item['components'][part]:.2f}" for part in ("relevance", "sources", "recency", "channel"))
        lines.append(f"| [{title}]({shorts_url(item['id'])}) | {item.get('channel', '—')} | {item['score']:.2f} "
                     f"| {values} | {origin} | {reason}. {evidence} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mostra la graduatoria Shorts o i dati di uno Short archiviato.")
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("video_id", nargs="?")
    selector.add_argument("--report", type=Path, help="legge il file JSON della graduatoria e genera una tabella Markdown")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args(argv)
    try:
        if args.report:
            print(report_text(json.loads(args.report.read_bytes())))
        else:
            print(json.dumps(inspect_short(args.db, args.video_id), indent=2))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Errore: {error}\n")


if __name__ == "__main__":
    main()
