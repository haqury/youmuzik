"""Local YouTube Music playlist downloader."""

from __future__ import annotations

import webbrowser
from pathlib import Path
from threading import Timer

from flask import Flask, jsonify, render_template, request

from downloader import (
    JOBS,
    default_download_dir,
    fetch_playlist,
    is_supported_url,
    open_folder,
    start_download_job,
)

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024


@app.get("/")
def index():
    return render_template("index.html", default_folder=str(default_download_dir()))


@app.post("/api/preview")
def preview():
    data = request.get_json(silent=True) or {}
    url = str(data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "Вставь ссылку на плейлист."}), 400
    if not is_supported_url(url):
        return jsonify({"error": "Поддерживаются ссылки YouTube и YouTube Music."}), 400
    try:
        playlist = fetch_playlist(
            url,
            browser=data.get("browser") or None,
            cookies_file=data.get("cookies_file") or None,
        )
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400
    return jsonify(playlist)


@app.post("/api/download")
def download():
    data = request.get_json(silent=True) or {}
    tracks = data.get("tracks") or []
    if not isinstance(tracks, list) or not tracks:
        return jsonify({"error": "Выбери хотя бы один трек."}), 400

    cleaned = []
    for track in tracks:
        if not isinstance(track, dict) or not track.get("id"):
            continue
        cleaned.append(
            {
                "id": str(track["id"]),
                "title": str(track.get("title") or "Untitled"),
                "artist": str(track.get("artist") or "Unknown artist"),
                "url": str(track.get("url") or f"https://music.youtube.com/watch?v={track['id']}"),
            }
        )
    if not cleaned:
        return jsonify({"error": "Выбери хотя бы один трек."}), 400

    folder = str(data.get("folder") or "").strip() or None
    if folder:
        path = Path(folder).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return jsonify({"error": f"Не могу создать папку: {exc}"}), 400

    job = start_download_job(
        playlist_title=str(data.get("playlist") or "playlist"),
        tracks=cleaned,
        folder=folder,
        fmt=str(data.get("format") or "mp3"),
        browser=data.get("browser") or None,
        cookies_file=data.get("cookies_file") or None,
    )
    return jsonify(job.snapshot())


@app.get("/api/jobs/<job_id>")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Задача не найдена."}), 404
    return jsonify(job.snapshot())


@app.post("/api/jobs/<job_id>/cancel")
def job_cancel(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Задача не найдена."}), 404
    job.cancel.set()
    return jsonify({"ok": True})


@app.post("/api/open-folder")
def api_open_folder():
    data = request.get_json(silent=True) or {}
    path = str(data.get("path") or default_download_dir())
    try:
        open_folder(path)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True})


def main() -> None:
    host = "127.0.0.1"
    port = 8765
    Timer(0.8, lambda: webbrowser.open(f"http://{host}:{port}")).start()
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
