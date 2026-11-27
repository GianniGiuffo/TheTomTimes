"""Collect, rank and publish a daily briefing with Docker Compose."""

import argparse
import json
import logging
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from backend.collectors.article import ArticleText
from backend.collectors.discovery import search_sources
from backend.collectors.rss import DEFAULT_SOURCES, acquire, load_sources
from backend.collectors.youtube import load_youtube
from backend.database import export_edition, format_edition, read_acquisition
from backend.interests import PROFILE_NAME, load_active_interests
from backend.main import SITE_DIR, publish, validate_date, write_if_changed
from backend.ranking import DEFAULT_RANKING, load_ranking, score_stories, select_stories
from backend.render import render_site
from backend.shorts import rank_shorts
from backend.summaries import apply_summaries, load_summaries


LOG = logging.getLogger(__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Seleziona e pubblica il briefing giornaliero.")
    parser.add_argument("--date", required=True, help="data del briefing YYYY-MM-DD")
    parser.add_argument("--db", type=Path, help="database SQLite")
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCES, help="configurazione dei feed diretti")
    parser.add_argument("--interests", type=Path, help="sostituisce il profilo con un file degli interessi")
    parser.add_argument("--ranking", type=Path, default=DEFAULT_RANKING, help="configurazione del ranking")
    parser.add_argument("--summary-config", type=Path, help="abilita i riassunti con questa configurazione YAML")
    parser.add_argument("--youtube-config", type=Path, help="abilita gli Shorts con questa configurazione YAML")
    parser.add_argument("--run-id", type=int, help="riutilizza un’acquisizione salvata")
    parser.add_argument("--project-dir", type=Path, default=SITE_DIR.parent, help="progetto da pubblicare con Compose")
    parser.add_argument("--render-root", type=Path, help="genera il sito per il servizio Nginx già in esecuzione")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        day = validate_date(args.date, "--date")
        project = args.project_dir.resolve()
        if (not (project / "site" / "hugo.toml").is_file()
                or (args.render_root is None and not (project / "docker-compose.yml").is_file())):
            raise ValueError(f"Progetto Hugo e Compose assente in {project}")
        output = project / "output" / f"edition-ranked-{day.isoformat()}.json"
        db = args.db or project / "data" / "news.sqlite3"
        protected = {path.resolve() for path in (args.sources, args.ranking, project / "data" / PROFILE_NAME,
                                                project / "config" / "interests.yaml")}
        if args.interests is not None:
            protected.add(args.interests.resolve())
        if args.youtube_config is not None:
            protected.add(args.youtube_config.resolve())
            video_audit = output.with_name(f"edition-shorts-{day.isoformat()}.json")
        if args.summary_config is not None:
            protected.add(args.summary_config.resolve())
            audit_file = output.with_name(f"edition-summaries-{day.isoformat()}.json")
            if audit_file.resolve() in protected | {output.resolve(), db.resolve()}:
                raise ValueError("Il log dei riassunti deve usare un file distinto.")
        destinations = [output, db]
        if args.summary_config is not None:
            destinations.append(audit_file)
        if args.youtube_config is not None:
            destinations.append(video_audit)
        resolved = {path.resolve() for path in destinations}
        if len(resolved) != len(destinations) or protected.intersection(resolved):
            raise ValueError("Database, configurazioni e JSON di uscita devono usare file distinti.")
        interests = load_active_interests(project, override=args.interests, replay=args.run_id is not None)
        ranking = load_ranking(args.ranking)
        if args.summary_config is not None:
            summary_config, provider = load_summaries(args.summary_config)
        if args.youtube_config is not None:
            youtube = load_youtube(args.youtube_config)
        run_id = args.run_id
        if run_id is None:
            sources = load_sources(args.sources) + search_sources(interests)
            run_id = acquire(sources, day, datetime.now(timezone.utc), db)
        collected_at, cards = read_acquisition(db, day, run_id, include_summary_sources=args.summary_config is not None)
        scored = score_stories(cards, interests["interests"], ranking, collected_at)
        selected = select_stories(scored, ranking["edition_size"])
        if not selected:
            raise ValueError(f"Acquisizione {run_id}: nessuna notizia pertinente alle parole chiave.")

        LOG.info("Acquisizione %d: %d selezionate su %d notizie", run_id, len(selected), len(cards))
        if args.youtube_config is not None:
            videos, audit = rank_shorts(db, youtube, interests, collected_at, cards, replay=args.run_id is not None)
            payload = (json.dumps(audit, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            write_if_changed(video_audit, payload)
            LOG.info("Shorts selezionati: %d su %d. Esiti in %s", len(videos), len(audit["candidates"]), video_audit)
        for score, card in selected:
            LOG.info("%5.1f | %s | %s", score, card["category"], card["title"])
        cards = [card for _, card in selected]
        if args.summary_config is not None:
            article_text = ArticleText(collected_at) if summary_config.get("enrich_articles", False) else None
            cards, decisions = apply_summaries(selected, provider, article_text)
            audit = {
                "date": day.isoformat(),
                "run_id": run_id,
                "provider": summary_config["provider"],
                "model": summary_config["model"],
                "model_revision": summary_config["model_revision"],
                "articles": decisions,
            }
            payload = (json.dumps(audit, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            write_if_changed(audit_file, payload)
            generated = sum(entry["status"] == "generated" for entry in decisions)
            LOG.info("Riassunti generati: %d su %d. Esiti in %s", generated, len(decisions), audit_file)
        edition = format_edition(day, cards)
        if args.youtube_config is not None:
            edition["videos"] = videos
        export_edition(edition, day, output, project / "site")
        publish(output, day.isoformat(), project / "site")
        if args.render_root is not None:
            render_site(project / "site", args.render_root.resolve())
        else:
            subprocess.run(["docker", "compose", "up", "--build", "-d", "--wait", "web"],
                           cwd=project, check=True)
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Errore: {error}\n")
    print(f"Briefing pubblicato su /daily/{day.isoformat()}/. JSON in {output}")


if __name__ == "__main__":
    main()
