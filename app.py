import base64
import html
import json
import os
import re
from typing import Any, Dict, List, Optional

import requests
from flask import Flask, jsonify, render_template, request
from pyDes import ECB, PAD_PKCS5, des

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)

SAAVN_PROXY_URL = (
    os.environ.get("SAAVN_PROXY_URL")
    or "https://floral-breeze-5661.kp13226663.workers.dev"
).strip().rstrip("/")
SAAVN_DIRECT_URL = SAAVN_PROXY_URL or "https://www.jiosaavn.com/api.php"
SAAVN_MIRRORS: List[str] = [
    "https://saavn.sumit.co/api",
]
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9",
}


def clean_text(value: Any) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", html.unescape(str(value))).strip()


def fmt_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def force_https(url: str) -> str:
    url = str(url or "").strip()
    return "https://" + url[7:] if url.startswith("http://") else url


def pick_best_media(items: Any, prefer: tuple[str, ...]) -> str:
    if not isinstance(items, list) or not items:
        return ""
    by_q = {}
    for entry in items:
        if isinstance(entry, dict):
            u = force_https(entry.get("url") or entry.get("link") or "")
            q = str(entry.get("quality") or "").lower()
            if u:
                by_q[q] = u
    for q in prefer:
        if q in by_q:
            return by_q[q]
    last = items[-1]
    return force_https(last.get("url") or last.get("link") or "") if isinstance(last, dict) else ""


def normalize_mirror_song(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    song_id = clean_text(item.get("id"))
    title = clean_text(item.get("name") or item.get("title"))
    downloads = item.get("downloadUrl") or []
    stream_url = pick_best_media(downloads, ("320kbps", "160kbps", "96kbps", "48kbps"))
    fallback_url = pick_best_media(downloads, ("160kbps", "96kbps", "48kbps", "320kbps"))

    if not song_id or not title or not stream_url:
        return None

    try:
        dur_sec = int(float(item.get("duration") or 0))
    except (TypeError, ValueError):
        dur_sec = 0

    album_obj = item.get("album")
    album = clean_text(album_obj.get("name") if isinstance(album_obj, dict) else album_obj)

    artists_obj = item.get("artists")
    artist_names: List[str] = []
    if isinstance(artists_obj, dict):
        for entry in (artists_obj.get("primary") or artists_obj.get("all") or []):
            name = clean_text(entry.get("name")) if isinstance(entry, dict) else ""
            if name and name not in artist_names:
                artist_names.append(name)
    artists = ", ".join(artist_names[:4]) or clean_text(item.get("primaryArtists")) or "Unknown Artist"
    thumbnail = pick_best_media(item.get("image"), ("500x500", "150x150", "50x50"))

    return {
        "video_id": song_id,
        "title": title,
        "artists": artists,
        "album": album,
        "duration": fmt_duration(dur_sec),
        "duration_seconds": dur_sec,
        "thumbnail": thumbnail,
        "stream_url": stream_url,
        "fallback_stream_url": fallback_url or stream_url,
        "source": "jiosaavn",
    }


def safe_json(text: str) -> Any:
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        match = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
        if match:
            return json.loads(match.group(1))
        raise


def decrypt_media_urls(encrypted_url: str, is_320: bool = False) -> tuple[str, str]:
    if not encrypted_url:
        return "", ""
    try:
        cipher = des(b"38346591", ECB, b"\0\0\0\0\0\0\0\0", pad=None, padmode=PAD_PKCS5)
        raw = base64.b64decode(encrypted_url.strip())
        base_url = cipher.decrypt(raw, padmode=PAD_PKCS5).decode("utf-8", errors="ignore").strip()
    except Exception:
        return "", ""
    if not base_url:
        return "", ""
    base_url = force_https(base_url)
    target = "_320." if is_320 else "_160."
    upgraded = re.sub(r"_(?:12|48|96|160|320)\.", target, base_url)
    return upgraded, base_url


def normalize_direct_song(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    more = item.get("more_info") if isinstance(item.get("more_info"), dict) else {}
    song_id = clean_text(item.get("id") or item.get("songid"))
    title = clean_text(item.get("title") or item.get("song"))
    enc_url = str(more.get("encrypted_media_url") or item.get("encrypted_media_url") or "").strip()
    is_320 = str(more.get("320kbps") or item.get("320kbps") or "").lower() == "true"
    stream_url, fallback_url = decrypt_media_urls(enc_url, is_320=is_320) if enc_url else ("", "")

    if not song_id or not title or not stream_url:
        return None
    try:
        dur_sec = int(float(more.get("duration") or item.get("duration") or 0))
    except (TypeError, ValueError):
        dur_sec = 0

    album = clean_text(more.get("album") or item.get("album"))
    artists = (
        clean_text(
            more.get("primary_artists")
            or item.get("primary_artists")
            or more.get("singers")
            or item.get("subtitle")
        )
        or "Unknown Artist"
    )
    thumb = force_https(str(item.get("image") or more.get("image") or "")).replace("150x150", "500x500")

    return {
        "video_id": song_id,
        "title": title,
        "artists": artists,
        "album": album,
        "duration": fmt_duration(dur_sec),
        "duration_seconds": dur_sec,
        "thumbnail": thumb,
        "stream_url": stream_url,
        "fallback_stream_url": fallback_url or stream_url,
        "source": "jiosaavn",
    }


def saavn_direct_get(params: Dict[str, Any]) -> Any:
    r = requests.get(
        SAAVN_DIRECT_URL,
        params={
            "_format": "json",
            "_marker": "0",
            "ctx": "web6dot0",
            "api_version": "4",
            **params,
        },
        headers={**HEADERS, "Referer": "https://www.jiosaavn.com/"},
        timeout=8,
    )
    r.raise_for_status()
    return safe_json(r.text)


def search_direct(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    seen = set()
    try:
        data = saavn_direct_get({"__call": "search.getResults", "q": query, "p": 1, "n": limit})
        for item in (data.get("results") if isinstance(data, dict) else []) or []:
            t = normalize_direct_song(item)
            if t and t["video_id"] not in seen:
                seen.add(t["video_id"])
                tracks.append(t)
    except Exception:
        pass
    return tracks


def get_song_direct(song_id: str) -> Optional[Dict[str, Any]]:
    try:
        data = saavn_direct_get({"__call": "song.getDetails", "pids": song_id})
        if isinstance(data, dict):
            songs = data.get("songs")
            if isinstance(songs, list) and songs:
                return normalize_direct_song(songs[0])
            if song_id in data and isinstance(data[song_id], dict):
                return normalize_direct_song(data[song_id])
    except Exception:
        pass
    return None


def search_songs(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    # 1. Primary: personal Cloudflare Worker proxy
    if SAAVN_PROXY_URL:
        tracks = search_direct(query, limit=limit)
        if tracks:
            return tracks

    # 2. Fallback: public REST mirrors
    tracks: List[Dict[str, Any]] = []
    seen = set()
    for base in SAAVN_MIRRORS:
        try:
            r = requests.get(
                f"{base}/search/songs",
                params={"query": query, "page": 0, "limit": limit},
                headers=HEADERS,
                timeout=8,
            )
            if r.ok:
                payload = r.json()
                data = payload.get("data") if isinstance(payload, dict) else {}
                results = (data.get("results") if isinstance(data, dict) else data) or []
                for item in results:
                    t = normalize_mirror_song(item)
                    if t and t["video_id"] not in seen:
                        seen.add(t["video_id"])
                        tracks.append(t)
                if tracks:
                    return tracks
        except Exception:
            continue

    # 3. Last resort: direct jiosaavn.com/api.php
    if not SAAVN_PROXY_URL:
        return search_direct(query, limit=limit)
    return []


def get_radio_songs(song_id: str, limit: int = 15) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    seen = {song_id}

    for base in SAAVN_MIRRORS:
        try:
            r = requests.get(
                f"{base}/songs/{song_id}/suggestions",
                params={"limit": limit},
                headers=HEADERS,
                timeout=8,
            )
            if r.ok:
                payload = r.json()
                items = (payload.get("data") if isinstance(payload, dict) else []) or []
                for item in items:
                    t = normalize_mirror_song(item)
                    if t and t["video_id"] not in seen:
                        seen.add(t["video_id"])
                        tracks.append(t)
                        if len(tracks) >= limit:
                            return tracks
                if tracks:
                    return tracks
        except Exception:
            continue

    # Fallback: look up song artist via Cloudflare Worker and search similar songs
    base_track = get_song_direct(song_id)
    if base_track and base_track.get("artists"):
        artist = base_track["artists"].split(",")[0].strip()
        for t in search_songs(artist, limit=limit + 5):
            if t["video_id"] not in seen:
                seen.add(t["video_id"])
                tracks.append(t)
                if len(tracks) >= limit:
                    break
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
    except Exception as exc:
        return jsonify({"error": f"Search failed: {exc}", "tracks": []}), 502


@app.route("/api/radio")
def api_radio():
    song_id = (request.args.get("video_id") or request.args.get("id") or "").strip()
    if not song_id:
        return jsonify({"tracks": []})
    try:
        tracks = get_radio_songs(song_id, limit=15)
        return jsonify({"tracks": tracks})
    except Exception as exc:
        return jsonify({"error": f"Radio failed: {exc}", "tracks": []}), 502


@app.route("/api/song")
def api_song():
    song_id = (request.args.get("id") or request.args.get("video_id") or "").strip()
    if not song_id:
        return jsonify({"error": "Missing song id"}), 400
    if SAAVN_PROXY_URL:
        track = get_song_direct(song_id)
        if track:
            return jsonify({"track": track})
    for base in SAAVN_MIRRORS:
        try:
            r = requests.get(f"{base}/songs/{song_id}", headers=HEADERS, timeout=8)
            if r.ok:
                items = r.json().get("data") or []
                if items:
                    track = normalize_mirror_song(items[0])
                    if track:
                        return jsonify({"track": track})
        except Exception:
            continue
    return jsonify({"error": "Song not found"}), 404


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
