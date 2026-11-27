"""Serve the local profile and public Shorts scores behind Nginx."""

import argparse
import json
import logging
import re
import signal
import sqlite3
import subprocess
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import urlsplit

from backend.collectors.youtube import load_youtube, shorts_url
from backend.database import title_key
from backend.interests import (
    LEXICON_NAME,
    PROFILE_NAME,
    PROJECT,
    expanded_interests,
    load_active_interests,
    normalize_profile,
    profile_revision,
    save_profile,
)
from backend.main import YOUTUBE_ID, validate_date, validate_keys
from backend.shorts import inspect_short


LOG = logging.getLogger(__name__)
API_ADDRESS = ("127.0.0.1", 8765)
MAX_PROFILE_BYTES = 32 * 1024


def profile_view(project, original=None, *, expand=True):
    if original is None:
        original = load_active_interests(project, expand=False)["interests"]
    revision = profile_revision(original)
    if not expand:
        return {"revision": revision, "interests": original}
    interests = expanded_interests(original, project / "data" / LEXICON_NAME)
    youtube_path = project / "config" / "youtube.yaml"
    aliases = load_youtube(youtube_path).get("aliases", {}) if youtube_path.is_file() else {}
    for item in interests:
        used = {title_key(term) for term in [*item["include"], *item["exclude"]]}
        item["shorts_aliases"] = [term for term in aliases.get(item["category"], []) if title_key(term) not in used]
    return {"revision": revision, "interests": interests}


def shorts_view(project, day):
    date = validate_date(day, "data").isoformat()
    audit = json.loads((project / "output" / f"edition-shorts-{date}.json").read_bytes())
    youtube_path = project / "config" / "youtube.yaml"
    config = load_youtube(youtube_path) if youtube_path.is_file() else {}
    channels = {item["id"]: item["name"] for item in config.get("channels", [])}
    candidates = []
    for item in audit["candidates"]:
        if not re.fullmatch(YOUTUBE_ID, item["id"]):
            continue
        public = {key: item[key] for key in ("id", "title", "score", "components", "selected", "reason",
                                            "category", "matches", "transcript_origin", "published_at") if key in item}
        public["exclusions"] = item.get("exclusions", [])
        public["url"] = shorts_url(item["id"])
        public["sources"] = [{key: source[key] for key in (
            "url", "checked_url", "page_title", "name", "field", "start", "points", "analysis",
            "text_chars", "matching_terms",
        ) if key in source}
                             for source in item.get("sources", [])]
        for field in ("channel", "duration_seconds", "transcript_words", "description_chars"):
            public[field] = item.get(field)
        if "channel" not in item:
            try:
                video = inspect_short(project / "data" / "news.sqlite3", item["id"])
            except (OSError, sqlite3.Error, ValueError):
                video = {}
            if video:
                public.update(channel=channels.get(video["channel_id"]), duration_seconds=video["duration"],
                              description_chars=len(video["description"]),
                              transcript_words=sum(len(part["text"].split())
                                                   for part in (video["transcript"] or {}).get("segments", [])))
        candidates.append(public)
    reports = [{key: channel.get(key) for key in ("channel", "listed", "with_metadata", "status")}
               for channel in audit.get("channels", [])]
    return {"date": date, "minimum_score": audit.get("minimum_score", config.get("minimum_score", 55)),
            "collected_at": audit["collected_at"], "candidates": candidates, "channels": reports}


class SiteAPI(ThreadingHTTPServer):
    def __init__(self, project, address=API_ADDRESS):
        self.project = project
        self.profile_lock = Lock()
        super().__init__(address, SiteHandler)


class SiteHandler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        try:
            if self.path == "/api/health":
                self.send_json(HTTPStatus.OK, {"status": "ok"})
            elif self.path in {"/api/interests", "/api/interests?expand=0"}:
                self.send_json(HTTPStatus.OK, profile_view(self.server.project, expand=self.path == "/api/interests"))
            elif match := re.fullmatch(r"/api/shorts/([\d-]{10})", self.path, flags=re.ASCII):
                self.send_json(HTTPStatus.OK, shorts_view(self.server.project, match[1]))
            else:
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "Pagina non disponibile."})
        except FileNotFoundError:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Graduatoria non disponibile per questa edizione."})
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except (OSError, sqlite3.Error) as error:
            LOG.warning("Lettura dati del sito: %s", error)
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Dati momentaneamente non disponibili."})

    def do_PUT(self):
        if self.path != "/api/interests":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Pagina non disponibile."})
            return
        try:
            origin = urlsplit(self.headers.get("Origin", ""))
            if origin.scheme not in {"http", "https"} or origin.netloc.casefold() != self.headers.get("Host", "").casefold():
                self.send_json(HTTPStatus.FORBIDDEN, {"error": "Apri il profilo dal sito per salvare le modifiche."})
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_PROFILE_BYTES:
                raise ValueError("Dimensione del profilo non valida.")
            try:
                payload = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ValueError("Il corpo del profilo deve contenere JSON valido.") from error
            validate_keys(payload, "profilo", {"revision", "interests"})
            interests = normalize_profile(payload["interests"])
            project = self.server.project
            with self.server.profile_lock:
                if payload["revision"] != profile_revision(load_active_interests(project, expand=False)["interests"]):
                    self.send_json(HTTPStatus.CONFLICT, {"error": "Il profilo è cambiato. Ricarica la pagina prima di salvare."})
                    return
                save_profile(project / "data" / PROFILE_NAME, interests)
            updated = profile_view(project, interests, expand=False)
            self.send_json(HTTPStatus.OK, updated)
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except (OSError, sqlite3.Error) as error:
            LOG.warning("Salvataggio profilo: %s", error)
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Salvataggio momentaneamente non disponibile."})


def main():
    parser = argparse.ArgumentParser(description="Avvia Nginx e le API locali di TheTomTimes.")
    parser.add_argument("--api-only", action="store_true", help="avvia le API per lo sviluppo")
    parser.add_argument("--project-dir", type=Path, default=PROJECT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    with SiteAPI(args.project_dir.resolve()) as api:
        if args.api_only:
            api.serve_forever()
            return 0
        with subprocess.Popen(["nginx", "-g", "daemon off;"]) as nginx:
            for signo in (signal.SIGTERM, signal.SIGINT):
                signal.signal(signo, lambda *_: nginx.terminate())
            thread = Thread(target=api.serve_forever, daemon=True)
            thread.start()
            try:
                return nginx.wait()
            finally:
                api.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
