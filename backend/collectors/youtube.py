"""Read public Shorts tabs, reuse captions and transcribe audio on demand."""

import json
import logging
import math
import re
import shlex
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from backend.collectors.discovery import load_yaml
from backend.main import SITE_DIR, YOUTUBE_ID, validate_keys, validate_text


LOG = logging.getLogger(__name__)
DEFAULT_YOUTUBE = SITE_DIR.parent / "config" / "youtube.yaml"
YOUTUBE = "https://www.youtube.com"
CHANNEL_ID = r"UC[A-Za-z0-9_-]{22}"
LANGUAGE_TAG = r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*"
METADATA_TTL = timedelta(hours=6)

# The SSH connection carries only a temporary mono WAV and the resulting JSON.
REMOTE_WHISPER = """set -eu
work=$(mktemp -d)
trap 'rm -f -- "$work/audio.wav" "$work/result.json"; rmdir -- "$work"' EXIT
cat > "$work/audio.wav"
timeout -k 5 "$1" "$2" -m "$3" -t "$4" -l "$5" -ng -np -oj -of "$work/result" -f "$work/audio.wav"
cat "$work/result.json"
"""


def bounded_integer(value, location, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{location}: usa un intero da {lower} a {upper}")


def load_youtube(path):
    config = load_yaml(path)
    validate_keys(config, "youtube.yaml", {
        "channels", "window_hours", "shorts_per_channel", "edition_size", "minimum_score", "whisper",
    }, {"aliases"})
    bounded_integer(config["window_hours"], "window_hours", 1, 168)
    bounded_integer(config["shorts_per_channel"], "shorts_per_channel", 1, 30)
    bounded_integer(config["edition_size"], "edition_size", 1, 10)
    bounded_integer(config["minimum_score"], "minimum_score", 0, 100)
    aliases = config.get("aliases", {})
    if not isinstance(aliases, dict):
        raise ValueError("aliases: usa una mappa categoria → elenco di termini")
    for category, terms in aliases.items():
        validate_text(category, "aliases")
        if not isinstance(terms, list):
            raise ValueError(f"aliases.{category}: usa un elenco di termini")
        for term in terms:
            validate_text(term, f"aliases.{category}")
    channels = config["channels"]
    if not isinstance(channels, list) or not channels:
        raise ValueError("channels: inserisci almeno un canale YouTube")
    seen = set()
    for channel in channels:
        validate_keys(channel, "channels", {"name", "handle", "id"}, {"priority"})
        for field in ("name", "handle", "id"):
            validate_text(channel[field], f"channels.{field}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", channel["handle"]):
            raise ValueError("channels.handle: usa il nome del canale senza @")
        if not re.fullmatch(CHANNEL_ID, channel["id"]) or channel["id"] in seen:
            raise ValueError("channels.id: ID del canale non valido o ripetuto")
        seen.add(channel["id"])
        bounded_integer(channel.get("priority", 50), "channels.priority", 0, 100)
    whisper = config["whisper"]
    validate_keys(whisper, "whisper", {
        "executable", "model", "threads", "audio_budget_seconds", "timeout_seconds",
    }, {"ssh_target"})
    for field in ("executable", "model"):
        validate_text(whisper[field], f"whisper.{field}")
    if "ssh_target" in whisper:
        validate_text(whisper["ssh_target"], "whisper.ssh_target")
        if not re.fullmatch(r"(?:[A-Za-z0-9_][\w-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*", whisper["ssh_target"]):
            raise ValueError("whisper.ssh_target: usa un host SSH oppure utente@host")
    bounded_integer(whisper["threads"], "whisper.threads", 1, 4)
    bounded_integer(whisper["audio_budget_seconds"], "whisper.audio_budget_seconds", 0, 1800)
    bounded_integer(whisper["timeout_seconds"], "whisper.timeout_seconds", 10, 1800)
    return config


def run_tool(command, timeout, *, input_path=None):
    try:
        if input_path is None:
            result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout)
        else:
            with input_path.open("rb") as audio:
                result = subprocess.run(command, capture_output=True, stdin=audio, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise OSError(f"{command[0]}: tempo limite superato") from error
    if result.returncode:
        lines = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = lines[-1][:350] if lines else f"codice {result.returncode}"
        raise OSError(f"{command[0]}: {detail}")
    return result.stdout


def yt_dlp(*options, timeout=45):
    command = ["yt-dlp", "--ignore-config", "--no-update", "--socket-timeout", "10",
               "--retries", "1", "--extractor-retries", "1"]
    if not shutil.which("deno") and shutil.which("node"):
        command.extend(["--js-runtimes", "node"])
    return run_tool([*command, *options], timeout)


def shorts_url(video_id):
    return f"{YOUTUBE}/shorts/{video_id}"


def list_shorts(channel, limit):
    tab = f"{YOUTUBE}/@{channel['handle']}/shorts"
    payload = json.loads(yt_dlp("--flat-playlist", "--playlist-end", str(limit), "--dump-single-json", tab))
    if not isinstance(payload, dict):
        raise ValueError("Risposta della scheda Shorts non valida")
    page = urlsplit(payload.get("webpage_url") or "")
    if (payload.get("channel_id") != channel["id"] or page.hostname not in {"www.youtube.com", "youtube.com"}
            or not page.path.rstrip("/").casefold().endswith("/shorts")):
        raise ValueError("La risposta non corrisponde alla scheda Shorts del canale configurato")
    ids = []
    for entry in payload.get("entries") or ():
        if not isinstance(entry, dict):
            continue
        video_id = entry.get("id") or ""
        if isinstance(video_id, str) and re.fullmatch(YOUTUBE_ID, video_id) and entry.get("url") == shorts_url(video_id):
            ids.append(video_id)
    return list(dict.fromkeys(ids))


def publication_time(info):
    for key in ("release_timestamp", "timestamp"):
        stamp = info.get(key)
        if type(stamp) in (int, float) and math.isfinite(stamp) and 0 < stamp < 4102444800:
            return datetime.fromtimestamp(stamp, timezone.utc).replace(microsecond=0).isoformat()
    value = info.get("release_date") or info.get("upload_date") or ""
    if re.fullmatch(r"[0-9]{8}", value):
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=timezone.utc).isoformat()
    raise ValueError("Data di pubblicazione assente")


def subtitle_tracks(info, preferred_language):
    original = str(info.get("language") or "").split("-")[0].lower()
    preferred = list(dict.fromkeys(language for language in (original, preferred_language, "en") if language))
    tracks = []
    for key, provenance in (("subtitles", "creator"), ("automatic_captions", "automatic")):
        for lang, formats in (info.get(key) or {}).items():
            if not re.fullmatch(LANGUAGE_TAG, lang) or not any(
                item.get("ext") == "json3" and "tlang" not in parse_qs(urlsplit(item.get("url") or "").query)
                for item in formats
            ):
                continue
            base = lang.split("-")[0].lower()
            order = preferred.index(base) if base in preferred else len(preferred)
            tracks.append((order, provenance != "creator", not lang.endswith("-orig"), lang, provenance))
    return [dict(language=lang, provenance=provenance) for _, _, _, lang, provenance in sorted(tracks)[:3]]


def read_metadata(video_id, channel, language):
    info = json.loads(yt_dlp("--no-playlist", "--skip-download", "--ignore-no-formats-error",
                            "--dump-json", shorts_url(video_id)))
    if (not isinstance(info, dict) or info.get("id") != video_id or info.get("channel_id") != channel["id"]
            or info.get("live_status") in {"is_live", "is_upcoming", "post_live", "was_live"}):
        raise ValueError("ID o canale inatteso, oppure diretta")
    title = " ".join(str(info.get("title") or "").split())
    validate_text(title, "Short.title")
    return {
        "id": video_id, "title": title, "description": str(info.get("description") or ""),
        "channel_id": channel["id"], "published_at": publication_time(info),
        "date_precision": "second" if info.get("release_timestamp") or info.get("timestamp") else "day",
        "duration": info.get("duration"), "language": info.get("language"),
        "chapters": info.get("chapters") or [], "tags": info.get("tags") or [],
        "tracks": subtitle_tracks(info, language),
    }


def read_captions(video_id, tracks):
    for track in tracks:
        automatic = track["provenance"] == "automatic"
        mode = ("--write-auto-subs", "--no-write-subs") if automatic else ("--write-subs", "--no-write-auto-subs")
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            try:
                yt_dlp("--no-playlist", "--skip-download", "--ignore-no-formats-error", *mode,
                       "--sub-langs", re.escape(track["language"]), "--sub-format", "json3",
                       "-o", str(folder / "captions.%(ext)s"), shorts_url(video_id))
                path = folder / f"captions.{track['language']}.json3"
                if not path.is_file():
                    continue
                events = json.loads(path.read_bytes()).get("events", [])
                segments = []
                for event in events:
                    value = " ".join("".join(part.get("utf8", "") for part in event.get("segs", [])).split())
                    if value and (not segments or value != segments[-1]["text"]):
                        segments.append({"start": event.get("tStartMs", 0) / 1000, "text": value})
                if segments:
                    return {**track, "segments": segments}
            except (OSError, ValueError, TypeError, AttributeError) as error:
                LOG.warning("Sottotitoli %s (%s): %s", video_id, track["language"], error)
    return None


def whisper_audio(audio, config, language):
    timeout = config["timeout_seconds"]
    arguments = [config["executable"], config["model"], str(config["threads"]), language]
    if target := config.get("ssh_target"):
        remote = shlex.join(["sh", "-c", REMOTE_WHISPER, "whisper", str(timeout), *arguments])
        return json.loads(run_tool(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                                    target, remote], timeout + 20, input_path=audio))
    executable, model, threads, language = arguments
    output = audio.with_name("transcript")
    run_tool([executable, "-m", model, "-t", threads, "-l", language, "-ng", "-np",
              "-oj", "-of", str(output), "-f", str(audio)], timeout)
    return json.loads(output.with_suffix(".json").read_bytes())


def transcribe(video, config, preferred_language):
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        yt_dlp("--no-playlist", "-f", "bestaudio", "-o", str(folder / "audio.%(ext)s"),
               shorts_url(video["id"]), timeout=75)
        sources = list(folder.glob("audio.*"))
        if len(sources) != 1:
            raise OSError("Traccia audio assente")
        audio = folder / "speech.wav"
        run_tool(["ffmpeg", "-nostdin", "-v", "error", "-i", str(sources[0]), "-vn", "-ar", "16000",
                  "-ac", "1", "-c:a", "pcm_s16le", str(audio)], 30)
        language = str(video.get("language") or preferred_language).split("-")[0].lower()
        payload = whisper_audio(audio, config, language)
    try:
        segments = [{"start": part["offsets"]["from"] / 1000, "text": " ".join(part["text"].split())}
                    for part in payload["transcription"] if part["text"].strip()]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Risposta JSON di whisper.cpp non valida") from error
    return {"provenance": "whisper", "language": payload.get("result", {}).get("language", language),
            "model": Path(config["model"]).name, "segments": segments} if segments else None
