"""Playlist lookup and audio-only downloads for YouTube / YouTube Music."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yt_dlp

ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

AUDIO_FORMATS = {
    "mp3": {"codec": "mp3", "quality": "192"},
    "m4a": {"codec": "m4a", "quality": "0"},
    "opus": {"codec": "opus", "quality": "0"},
    "flac": {"codec": "flac", "quality": "0"},
}

INDEX_NAME = ".youmuzik.json"
INVALID_FS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
THUMB_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def _ffmpeg_version(binary: Path) -> tuple[int, ...]:
    try:
        result = subprocess.run(
            [str(binary), "-version"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return (0,)
    text = (result.stdout or "") + (result.stderr or "")
    match = re.search(r"ffmpeg version\s+n?(\d+)(?:\.(\d+))?(?:\.(\d+))?", text, re.I)
    if match:
        return tuple(int(part or 0) for part in match.groups())
    if "ffmpeg version N-" in text or "ffmpeg version n-" in text:
        return (1,)
    return (0,)


def find_ffmpeg() -> str | None:
    candidates: list[Path] = []
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(Path(which))

    search_roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
        Path(r"C:\ffmpeg\bin"),
        Path.home() / "scoop" / "apps" / "ffmpeg" / "current" / "bin",
        Path(r"C:\Program Files\ffmpeg\bin"),
    ]
    for root in search_roots:
        if root.is_file() and root.name.lower().startswith("ffmpeg"):
            candidates.append(root)
        elif root.is_dir():
            candidates.extend(root.rglob("ffmpeg.exe") if root.name == "Packages" else root.glob("ffmpeg.exe"))

    ranked: list[tuple[tuple[int, ...], Path]] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = str(candidate.resolve())
        except OSError:
            continue
        if resolved in seen or not candidate.is_file():
            continue
        seen.add(resolved)
        ranked.append((_ffmpeg_version(candidate), candidate))

    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0], reverse=True)
    best_version, best = ranked[0]
    if best_version <= (1,):
        return str(best.parent)
    return str(best.parent)


FFMPEG_DIR = find_ffmpeg()


def default_download_dir() -> Path:
    music = Path.home() / "Music" / "YouMuzik"
    music.mkdir(parents=True, exist_ok=True)
    return music


def is_supported_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_HOSTS


def normalize_url(url: str) -> str:
    raw = url.strip()
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    query = parse_qs(parsed.query)
    playlist_id = (query.get("list") or [None])[0]
    video_id = (query.get("v") or [None])[0]

    if host in {"youtu.be", "www.youtu.be"}:
        video_id = parsed.path.strip("/") or video_id

    if playlist_id and playlist_id not in {"WL", "LL"}:
        return f"https://music.youtube.com/playlist?list={playlist_id}"
    if playlist_id in {"WL", "LL"}:
        return f"https://www.youtube.com/playlist?list={playlist_id}"
    if video_id:
        return f"https://music.youtube.com/watch?v={video_id}"
    return raw


def track_stem(artist: str, title: str, video_id: str) -> str:
    artist = (artist or "").strip()
    title = (title or "").strip()
    if artist and title.lower().startswith(artist.lower()):
        return safe_name(title, video_id)
    return safe_name(f"{artist} - {title}".strip(" -"), video_id)


def safe_name(value: str, fallback: str = "track") -> str:
    cleaned = INVALID_FS.sub("_", (value or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:120] or fallback


def cookie_opts(browser: str | None, cookies_file: str | None) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    if cookies_file:
        path = Path(cookies_file).expanduser()
        if path.is_file():
            opts["cookiefile"] = str(path)
            return opts
    if browser and browser != "none":
        opts["cookiesfrombrowser"] = (browser,)
    return opts


def _artist_of(entry: dict[str, Any]) -> str:
    artists = entry.get("artists")
    if isinstance(artists, list) and artists:
        names = []
        for item in artists:
            if isinstance(item, dict):
                names.append(str(item.get("name") or item.get("artist") or ""))
            else:
                names.append(str(item))
        joined = ", ".join(n for n in names if n)
        if joined:
            return joined
    for key in ("artist", "creator", "album_artist", "uploader", "channel"):
        value = entry.get(key)
        if value:
            return str(value)
    return "Unknown artist"


def _title_of(entry: dict[str, Any]) -> str:
    return str(entry.get("track") or entry.get("title") or "Untitled")


def _entry_id(entry: dict[str, Any]) -> str:
    return str(entry.get("id") or entry.get("url") or uuid.uuid4())


def _duration_of(entry: dict[str, Any]) -> int | None:
    duration = entry.get("duration")
    if isinstance(duration, (int, float)):
        return int(duration)
    return None


def fetch_playlist(
    url: str,
    browser: str | None = None,
    cookies_file: str | None = None,
) -> dict[str, Any]:
    if not is_supported_url(url):
        raise ValueError("Нужна ссылка на YouTube или YouTube Music.")

    target = normalize_url(url)
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
        "noplaylist": False,
        "js_runtimes": {"node": {}},
        **cookie_opts(browser, cookies_file),
    }

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)

    if not info:
        raise RuntimeError("Не удалось прочитать ссылку. Если плейлист приватный, включи cookies браузера.")

    entries = info.get("entries")
    tracks: list[dict[str, Any]] = []

    if entries is None:
        entries = [info]

    for entry in entries:
        if not entry:
            continue
        video_id = _entry_id(entry)
        tracks.append(
            {
                "id": video_id,
                "title": _title_of(entry),
                "artist": _artist_of(entry),
                "duration": _duration_of(entry),
                "url": f"https://music.youtube.com/watch?v={video_id}",
                "thumbnail": entry.get("thumbnail")
                or (entry.get("thumbnails") or [{}])[-1].get("url"),
            }
        )

    if not tracks:
        raise RuntimeError("В плейлисте нет доступных треков.")

    return {
        "id": info.get("id") or "",
        "title": info.get("title") or info.get("playlist_title") or "Плейлист",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "count": len(tracks),
        "tracks": tracks,
        "source": target,
    }


def load_index(folder: Path) -> dict[str, str]:
    path = folder / INDEX_NAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items()}
    return {}


def save_index(folder: Path, index: dict[str, str]) -> None:
    path = folder / INDEX_NAME
    path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")


@dataclass
class TrackState:
    id: str
    title: str
    artist: str
    status: str = "queued"
    progress: float = 0.0
    message: str = ""
    filename: str = ""


@dataclass
class Job:
    id: str
    folder: str
    fmt: str
    playlist_title: str
    tracks: list[TrackState]
    status: str = "running"
    error: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            done = sum(1 for t in self.tracks if t.status in {"done", "skipped", "error"})
            return {
                "id": self.id,
                "status": self.status,
                "error": self.error,
                "folder": self.folder,
                "format": self.fmt,
                "playlist": self.playlist_title,
                "done": done,
                "total": len(self.tracks),
                "tracks": [
                    {
                        "id": t.id,
                        "title": t.title,
                        "artist": t.artist,
                        "status": t.status,
                        "progress": round(t.progress, 1),
                        "message": t.message,
                        "filename": t.filename,
                    }
                    for t in self.tracks
                ],
            }


class JobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def add(self, job: Job) -> None:
        with self._lock:
            self._jobs[job.id] = job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)


JOBS = JobStore()


def _cleanup_thumbnails(folder: Path, stem: str) -> None:
    for leftover in folder.glob(f"{stem}.*"):
        if leftover.suffix.lower() in THUMB_EXTS:
            leftover.unlink(missing_ok=True)


def _find_output(folder: Path, stem: str, ext: str) -> Path | None:
    candidate = folder / f"{stem}.{ext}"
    if candidate.is_file():
        return candidate
    matches = list(folder.glob(f"{stem}.*"))
    for match in matches:
        if match.suffix.lower() in {".mp3", ".m4a", ".opus", ".flac", ".ogg", ".webm"}:
            return match
    return None


def download_tracks(
    job: Job,
    selected: list[dict[str, Any]],
    browser: str | None,
    cookies_file: str | None,
) -> None:
    folder = Path(job.folder)
    folder.mkdir(parents=True, exist_ok=True)
    index = load_index(folder)
    fmt = AUDIO_FORMATS.get(job.fmt, AUDIO_FORMATS["mp3"])
    ext = job.fmt if job.fmt != "m4a" else "m4a"

    playlist_dir = folder / safe_name(job.playlist_title, "playlist")
    playlist_dir.mkdir(parents=True, exist_ok=True)
    index = load_index(playlist_dir)

    try:
        for i, track in enumerate(selected):
            state = job.tracks[i]
            if job.cancel.is_set():
                with job.lock:
                    state.status = "cancelled"
                    state.message = "Остановлено"
                    job.status = "cancelled"
                break

            video_id = track["id"]
            existing_name = index.get(video_id)
            if existing_name and (playlist_dir / existing_name).is_file():
                with job.lock:
                    state.status = "skipped"
                    state.progress = 100
                    state.filename = existing_name
                    state.message = "Уже скачан"
                continue

            stem = track_stem(track["artist"], track["title"], video_id)
            already = _find_output(playlist_dir, stem, ext)
            if already:
                index[video_id] = already.name
                save_index(playlist_dir, index)
                with job.lock:
                    state.status = "skipped"
                    state.progress = 100
                    state.filename = already.name
                    state.message = "Уже скачан"
                continue

            with job.lock:
                state.status = "downloading"
                state.message = "Скачиваю аудио"
                state.progress = 0

            def hook(data: dict[str, Any], current: TrackState = state) -> None:
                if job.cancel.is_set():
                    raise yt_dlp.utils.DownloadCancelled("cancelled")
                status = data.get("status")
                if status == "downloading":
                    total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                    downloaded = data.get("downloaded_bytes") or 0
                    pct = (downloaded / total * 100) if total else current.progress
                    with job.lock:
                        current.progress = min(99.0, float(pct))
                        current.message = "Скачиваю аудио"
                elif status == "finished":
                    with job.lock:
                        current.progress = 99.0
                        current.message = "Достаю музыку из клипа"

            outtmpl = str(playlist_dir / f"{stem}.%(ext)s")
            opts: dict[str, Any] = {
                "format": "bestaudio/best",
                "outtmpl": outtmpl,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "ignoreerrors": False,
                "windowsfilenames": True,
                "js_runtimes": {"node": {}},
                "writethumbnail": True,
                "progress_hooks": [hook],
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": fmt["codec"],
                        "preferredquality": fmt["quality"],
                    },
                    {"key": "FFmpegMetadata", "add_metadata": True},
                    {"key": "EmbedThumbnail", "already_have_thumbnail": False},
                ],
                **cookie_opts(browser, cookies_file),
            }
            if FFMPEG_DIR:
                opts["ffmpeg_location"] = FFMPEG_DIR

            try:
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        ydl.download([track.get("url") or f"https://music.youtube.com/watch?v={video_id}"])
                except Exception:
                    output = _find_output(playlist_dir, stem, ext)
                    if not output:
                        opts["writethumbnail"] = False
                        opts["postprocessors"] = [
                            {
                                "key": "FFmpegExtractAudio",
                                "preferredcodec": fmt["codec"],
                                "preferredquality": fmt["quality"],
                            },
                            {"key": "FFmpegMetadata", "add_metadata": True},
                        ]
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            ydl.download([track.get("url") or f"https://music.youtube.com/watch?v={video_id}"])

                output = _find_output(playlist_dir, stem, ext)
                if not output:
                    raise RuntimeError("Файл после конвертации не найден")

                _cleanup_thumbnails(playlist_dir, stem)
                index[video_id] = output.name
                save_index(playlist_dir, index)
                with job.lock:
                    state.status = "done"
                    state.progress = 100
                    state.filename = output.name
                    state.message = "Готово"
            except Exception as exc:  # noqa: BLE001
                if job.cancel.is_set():
                    with job.lock:
                        state.status = "cancelled"
                        state.message = "Остановлено"
                        job.status = "cancelled"
                    break
                with job.lock:
                    state.status = "error"
                    state.message = str(exc)[:240]
            time.sleep(0.35)

        with job.lock:
            if job.status != "cancelled":
                job.status = "finished"
            job.folder = str(playlist_dir)
    except Exception as exc:  # noqa: BLE001
        with job.lock:
            job.status = "error"
            job.error = str(exc)[:300]


def start_download_job(
    playlist_title: str,
    tracks: list[dict[str, Any]],
    folder: str | None,
    fmt: str,
    browser: str | None,
    cookies_file: str | None,
) -> Job:
    if fmt not in AUDIO_FORMATS:
        fmt = "mp3"
    target = Path(folder).expanduser() if folder else default_download_dir()
    target.mkdir(parents=True, exist_ok=True)

    job = Job(
        id=uuid.uuid4().hex[:12],
        folder=str(target),
        fmt=fmt,
        playlist_title=playlist_title or "playlist",
        tracks=[
            TrackState(id=t["id"], title=t["title"], artist=t["artist"])
            for t in tracks
        ],
    )
    JOBS.add(job)
    thread = threading.Thread(
        target=download_tracks,
        args=(job, tracks, browser, cookies_file),
        daemon=True,
    )
    thread.start()
    return job


def open_folder(path: str) -> None:
    folder = Path(path)
    if not folder.exists():
        raise FileNotFoundError(path)
    if os.name == "nt":
        os.startfile(folder)  # type: ignore[attr-defined]
    elif os.name == "posix":
        os.system(f'xdg-open "{folder}"')
