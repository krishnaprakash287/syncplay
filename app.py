import base64
import html
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import requests
from flask import Flask, jsonify, render_template, request
from pyDes import ECB, PAD_PKCS5, des

app = Flask(__name__, template_folder="templates", static_folder="static")

SAAVN_API_URL = "https://www.jiosaavn.com/api.php"
SAAVN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.jiosaavn.com/",
}

_HTTP = requests.Session()
_HTTP.headers.update(SAAVN_HEADERS)
_DES_CIPHER = des(b"38346591", ECB, b"\0\0\0\0\0\0\0\0", pad=None, padmode=PAD_PKCS5)


@app.after_request
def add_cache_headers(response):
    if request.path.startswith("/static/") or request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def clean_text(value: Any) -> str:
    if not value:
        return ""
    text = html.unescape(str(value))
    return re.sub(r"\s+", " ", text).strip()


def fmt_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def upgrade_image(url: str) -> str:
    if not url:
        return ""
    url = str(url).strip()
    if url.startswith("http://"):
        url = "https://" + url[7:]
    url = re.sub(r"-\d+x\d+\.(jpg|jpeg|png|webp)$", r"-500x500.\1", url)
    url = url.replace("150x150", "500x500").replace("50x50", "500x500")
    return url


def decrypt_media_urls(encrypted_url: str, high_quality: bool = True) -> Tuple[str, str]:
    """Return (primary_url, fallback_url) from a JioSaavn encrypted_media_url."""
    if not encrypted_url:
        return "", ""
    try:
        raw = base64.b64decode(encrypted_url.strip())
        decrypted = _DES_CIPHER.decrypt(raw, padmode=PAD_PKCS5).decode("utf-8", errors="ignore").strip()
    except Exception:
        return "", ""

    if not decrypted:
        return "", ""

    if decrypted.startswith("http://"):
        decrypted = "https://" + decrypted[7:]

    target = "_320." if high_quality else "_160."
    fallback_target = "_160." if high_quality else "_96."

    primary = re.sub(r"_(?:12|48|96|160|320)\.", target, decrypted)
    fallback = re.sub(r"_(?:12|48|96|160|320)\.", fallback_target, decrypted)
    if fallback == primary:
        fallback = decrypted if decrypted != primary else ""
    return primary, fallback


def extract_artists(item: Dict[str, Any], more: Dict[str, Any]) -> str:
    artist_map = more.get("artistMap") or {}
    primary = artist_map.get("primary_artists") or artist_map.get("artists") or []
    if isinstance(primary, list) and primary:
        names = []
        for entry in primary:
            name = clean_text(entry.get("name")) if isinstance(entry, dict) else ""
            if name and name not in names:
                names.append(name)
        if names:
            return ", ".join(names[:4])

    for key in ("primary_artists", "singers", "music", "subtitle"):
        val = clean_text(more.get(key) or item.get(key))
        if val:
            return val
    return "Unknown Artist"


def normalize_song(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    more = item.get("more_info") if isinstance(item.get("more_info"), dict) else {}

    song_id = clean_text(item.get("id") or item.get("songid"))
    title = clean_text(item.get("title") or item.get("song"))
    enc_url = str(more.get("encrypted_media_url") or item.get("encrypted_media_url") or "").strip()

    is_320 = str(more.get("320kbps") or item.get("320kbps") or "").lower() == "true"
    stream_url, fallback_url = decrypt_media_urls(enc_url, high_quality=is_320) if enc_url else ("", "")

    if not stream_url:
        fallback_preview = str(more.get("vlink") or item.get("media_preview_url") or "").strip()
        if fallback_preview:
            stream_url = fallback_preview.replace("http://", "https://", 1)

    if not song_id or not title or not stream_url:
        return None

    try:
        dur_sec = int(float(more.get("duration") or item.get("duration") or 0))
    except (TypeError, ValueError):
        dur_sec = 0

    album = clean_text(more.get("album") or item.get("album"))
    artists = extract_artists(item, more)
    thumbnail = upgrade_image(str(item.get("image") or more.get("image") or ""))

    return {
        "video_id": song_id,
        "title": title,
        "artists": artists,
        "album": album,
        "duration": fmt_duration(dur_sec),
        "duration_seconds": dur_sec,
        "thumbnail": thumbnail,
        "stream_url": stream_url,
        "fallback_stream_url": fallback_url,
        "source": "jiosaavn",
    }


def saavn_get(params: Dict[str, Any]) -> Any:
    full_params = {
        "_format": "json",
        "_marker": "0",
        "ctx": "web6dot0",
        "api_version": "4",
        "cc": "in",
    }
    full_params.update(params)
    resp = _HTTP.get(SAAVN_API_URL, params=full_params, timeout=12)
    resp.raise_for_status()
    return resp.json()


def _extract_song_list(data: Any, song_id: str = "") -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        songs = data.get("songs")
        if isinstance(songs, list) and songs:
            return songs
        if song_id and isinstance(data.get(song_id), dict):
            return [data[song_id]]
    return []


def search_songs(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    data = saavn_get(
        {
            "__call": "search.getResults",
            "q": query,
            "p": 1,
            "n": limit,
        }
    )
    results = data.get("results", []) if isinstance(data, dict) else []
    tracks: List[Dict[str, Any]] = []
    seen = set()
    for item in results:
        track = normalize_song(item)
        if track and track["video_id"] not in seen:
            seen.add(track["video_id"])
            tracks.append(track)
    return tracks


def get_radio_songs(song_id: str, limit: int = 15) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    seen = {song_id}

    try:
        data = saavn_get({"__call": "reco.getreco", "pid": song_id})
        items = data if isinstance(data, list) else (data.get("results") if isinstance(data, dict) else [])
        for item in items or []:
            track = normalize_song(item)
            if track and track["video_id"] not in seen:
                seen.add(track["video_id"])
                tracks.append(track)
                if len(tracks) >= limit:
                    return tracks
    except Exception:
        pass

    # Fallback: fetch song details and search by primary artist
    if not tracks:
        try:
            details = saavn_get({"__call": "song.getDetails", "pids": song_id})
            songs = _extract_song_list(details, song_id)
            if songs:
                base = normalize_song(songs[0])
                if base and base.get("artists"):
                    first_artist = base["artists"].split(",")[0].strip()
                    for t in search_songs(first_artist, limit=limit + 5):
                        if t["video_id"] not in seen:
                            seen.add(t["video_id"])
                            tracks.append(t)
                            if len(tracks) >= limit:
                                break
        except Exception:
            pass

    return tracks


@app.route("/")
def index():
    return render_template("index.html", max_delay_ms=1000)


@app.route("/api/devices")
def api_devices():
    return jsonify({"mode": "cloud", "devices": []})


@app.route("/api/microphones")
def api_microphones():
    return jsonify({"microphones": []})


@app.route("/api/state")
def api_state():
    return jsonify(
        {
            "mode": "cloud",
            "status": "Online player ready",
            "error": "",
            "is_active": False,
            "is_playing": False,
            "current_track": None,
            "current_index": -1,
            "queue": [],
            "position": 0,
            "duration": 0,
            "master_volume": 0.85,
            "enabled_devices": [0],
            "device_errors": {},
        }
    )


@app.route("/api/search")
def api_search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"tracks": []})
    try:
        tracks = search_songs(q, limit=20)
        return jsonify({"tracks": tracks})
    except Exception:
        return jsonify({"error": "Search service is temporarily unavailable.", "tracks": []}), 502


@app.route("/api/radio")
def api_radio():
    song_id = (request.args.get("video_id") or request.args.get("id") or "").strip()
    if not song_id:
        return jsonify({"tracks": []})
    try:
        tracks = get_radio_songs(song_id, limit=15)
        return jsonify({"tracks": tracks})
    except Exception:
        return jsonify({"error": "Could not load radio recommendations.", "tracks": []}), 502


@app.route("/api/song")
def api_song():
    song_id = (request.args.get("id") or request.args.get("video_id") or "").strip()
    if not song_id:
        return jsonify({"error": "Missing song id"}), 400
    try:
        data = saavn_get({"__call": "song.getDetails", "pids": song_id})
        songs = _extract_song_list(data, song_id)
        track = normalize_song(songs[0]) if songs else None
        if not track:
            return jsonify({"error": "Song not found"}), 404
        return jsonify({"track": track})
    except Exception:
        return jsonify({"error": "Song lookup is temporarily unavailable."}), 502


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
