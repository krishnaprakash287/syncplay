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

SAAVN_API_URL = "https://www.jiosaavn.com/api.php"
SAAVN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9",
    "Referer": "https://www.jiosaavn.com/",
    "Origin": "https://www.jiosaavn.com",
}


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

    if base_url.startswith("http://"):
        base_url = "https://" + base_url[7:]

    target = "_320." if is_320 else "_160."
    upgraded = re.sub(r"_(?:12|48|96|160|320)\.", target, base_url)
    return upgraded, base_url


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
    stream_url, fallback_url = decrypt_media_urls(enc_url, is_320=is_320) if enc_url else ("", "")

    if not stream_url:
        preview = str(more.get("vlink") or item.get("media_preview_url") or "").strip()
        if preview:
            preview = preview.replace("http://", "https://", 1)
            stream_url = preview.replace("preview.saavncdn.com", "aac.saavncdn.com").replace("_96_p.mp4", "_160.mp4")
            fallback_url = preview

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
        "fallback_stream_url": fallback_url or stream_url,
        "source": "jiosaavn",
    }


def saavn_get(params: Dict[str, Any], api_version: Optional[str] = "4") -> Any:
    full_params = {
        "_format": "json",
        "_marker": "0",
        "ctx": "web6dot0",
        "cc": "in",
    }
    if api_version:
        full_params["api_version"] = api_version
    full_params.update(params)
    resp = requests.get(SAAVN_API_URL, params=full_params, headers=SAAVN_HEADERS, timeout=12)
    resp.raise_for_status()
    return safe_json(resp.text)


def fetch_songs_by_ids(song_ids: List[str]) -> List[Dict[str, Any]]:
    if not song_ids:
        return []
    data = saavn_get({"__call": "song.getDetails", "pids": ",".join(song_ids[:20])}, api_version=None)
    items: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        if isinstance(data.get("songs"), list):
            items = data["songs"]
        else:
            for sid in song_ids:
                if isinstance(data.get(sid), dict):
                    items.append(data[sid])
    tracks: List[Dict[str, Any]] = []
    seen = set()
    for item in items:
        track = normalize_song(item)
        if track and track["video_id"] not in seen:
            seen.add(track["video_id"])
            tracks.append(track)
    return tracks


def search_songs(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    seen = set()

    # 1. Primary: search.getResults (v4)
    try:
        data = saavn_get({"__call": "search.getResults", "q": query, "p": 1, "n": limit}, api_version="4")
        results = data.get("results", []) if isinstance(data, dict) else []
        for item in results:
            track = normalize_song(item)
            if track and track["video_id"] not in seen:
                seen.add(track["video_id"])
                tracks.append(track)
    except Exception:
        pass

    # 2. Fallback: autocomplete.get + song.getDetails
    if not tracks:
        auto = saavn_get(
            {"__call": "autocomplete.get", "includeMetaTags": "1", "query": query},
            api_version=None,
        )
        song_entries = (auto.get("songs") or {}).get("data", []) if isinstance(auto, dict) else []
        ids = [str(s.get("id")) for s in song_entries if isinstance(s, dict) and s.get("id")]
        tracks = fetch_songs_by_ids(ids[:limit])

    return tracks


def get_radio_songs(song_id: str, limit: int = 15) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    seen = {song_id}

    try:
        data = saavn_get({"__call": "reco.getreco", "pid": song_id}, api_version="4")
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

    if not tracks:
        try:
            base_list = fetch_songs_by_ids([song_id])
            if base_list and base_list[0].get("artists"):
                first_artist = base_list[0]["artists"].split(",")[0].strip()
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
    try:
        tracks = fetch_songs_by_ids([song_id])
        if not tracks:
            return jsonify({"error": "Song not found"}), 404
        return jsonify({"track": tracks[0]})
    except Exception as exc:
        return jsonify({"error": f"Song lookup failed: {exc}"}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
