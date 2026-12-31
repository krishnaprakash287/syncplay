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

# Try direct Mumbai (bom1) first, then Cloudflare Worker proxy
SAAVN_DIRECT_ENDPOINTS: List[str] = [
    "https://www.jiosaavn.com/api.php",
    *([SAAVN_PROXY_URL] if SAAVN_PROXY_URL else []),
]
SAAVN_MIRRORS: List[str] = [
    "https://saavn.sumit.co/api",
]
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9",
    "Referer": "https://www.jiosaavn.com/",
    "Origin": "https://www.jiosaavn.com",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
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
    enc_url = str(
        more.get("encrypted_media_url")
        or item.get("encrypted_media_url")
        or more.get("media_url")
        or item.get("media_url")
        or ""
    ).strip()
    is_320 = str(more.get("320kbps") or item.get("320kbps") or "").lower() == "true"

    if enc_url.startswith("http"):
        stream_url = force_https(enc_url)
        fallback_url = stream_url
    else:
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
            or item.get("singers")
            or item.get("subtitle")
        )
        or "Unknown Artist"
    )
    thumb = force_https(str(item.get("image") or more.get("image") or ""))
    thumb = re.sub(r"-(?:50x50|150x150)\.", "-500x500.", thumb)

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


def saavn_endpoint_get(endpoint: str, params: Dict[str, Any], v4: bool = False) -> Any:
    base_params: Dict[str, Any] = {
        "_format": "json",
        "_marker": "0",
    }
    if v4:
        base_params["ctx"] = "web6dot0"
        base_params["api_version"] = "4"
    r = requests.get(
        endpoint,
        params={**base_params, **params},
        headers=HEADERS,
        timeout=6,
    )
    r.raise_for_status()
    return safe_json(r.text)


def get_songs_from_endpoint(endpoint: str, song_ids: List[str]) -> List[Dict[str, Any]]:
    clean_ids = [s for s in dict.fromkeys(song_ids) if s][:20]
    if not clean_ids:
        return []
    tracks: List[Dict[str, Any]] = []
    seen = set()
    try:
        data = saavn_endpoint_get(endpoint, {"__call": "song.getDetails", "pids": ",".join(clean_ids)}, v4=False)
        items: List[Any] = []
        if isinstance(data, dict):
            if isinstance(data.get("songs"), list):
                items = data["songs"]
            else:
                for sid in clean_ids:
                    if isinstance(data.get(sid), dict):
                        items.append(data[sid])
                if not items:
                    items = [v for v in data.values() if isinstance(v, dict) and (v.get("id") or v.get("song"))]
        for item in items:
            t = normalize_direct_song(item)
            if t and t["video_id"] not in seen:
                seen.add(t["video_id"])
                tracks.append(t)
    except Exception:
        pass
    return tracks


def search_autocomplete_endpoint(endpoint: str, query: str, limit: int = 20) -> List[Dict[str, Any]]:
    song_ids: List[str] = []
    album_ids: List[str] = []
    try:
        data = saavn_endpoint_get(endpoint, {"__call": "autocomplete.get", "query": query}, v4=False)
        if not isinstance(data, dict):
            return []

        for section in ("topquery", "songs"):
            entries = (data.get(section) or {}).get("data") or []
            for entry in entries:
                if isinstance(entry, dict):
                    etype = str(entry.get("type") or "").lower()
                    sid = clean_text(entry.get("id"))
                    if sid and (section == "songs" or etype == "song"):
                        if sid not in song_ids:
                            song_ids.append(sid)

        for entry in ((data.get("albums") or {}).get("data") or [])[:2]:
            if isinstance(entry, dict):
                aid = clean_text(entry.get("id"))
                if aid and aid not in album_ids:
                    album_ids.append(aid)
    except Exception:
        return []

    tracks = get_songs_from_endpoint(endpoint, song_ids)
    seen = {t["video_id"] for t in tracks}

    if len(tracks) < 8 and album_ids:
        for aid in album_ids:
            try:
                adata = saavn_endpoint_get(endpoint, {"__call": "content.getAlbumDetails", "albumid": aid}, v4=False)
                song_list = (adata.get("songs") or adata.get("list") or []) if isinstance(adata, dict) else []
                for item in song_list:
                    t = normalize_direct_song(item)
                    if t and t["video_id"] not in seen:
                        seen.add(t["video_id"])
                        tracks.append(t)
                        if len(tracks) >= limit:
                            return tracks
            except Exception:
                continue

    return tracks[:limit]


def search_itunes_fallback(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    seen = set()
    try:
        r = requests.get(
            "https://itunes.apple.com/search",
            params={"term": query, "media": "music", "entity": "song", "country": "IN", "limit": limit},
            timeout=6,
        )
        if not r.ok:
            return []
        for item in (r.json().get("results") or []):
            tid = str(item.get("trackId") or "").strip()
            preview = force_https(item.get("previewUrl") or "")
            title = clean_text(item.get("trackName"))
            if not tid or not preview or not title:
                continue
            vid = f"itunes_{tid}"
            if vid in seen:
                continue
            seen.add(vid)
            thumb = force_https(str(item.get("artworkUrl100") or "")).replace("100x100bb", "500x500bb")
            tracks.append(
                {
                    "video_id": vid,
                    "title": f"{title} (Preview)",
                    "artists": clean_text(item.get("artistName")) or "Unknown Artist",
                    "album": clean_text(item.get("collectionName")),
                    "duration": "0:30",
                    "duration_seconds": 30,
                    "thumbnail": thumb,
                    "stream_url": preview,
                    "fallback_stream_url": preview,
                    "source": "itunes",
                }
            )
    except Exception:
        pass
    return tracks


def search_songs(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    # 1. Try JioSaavn direct (Vercel bom1) then Cloudflare Worker via autocomplete.get
    for endpoint in SAAVN_DIRECT_ENDPOINTS:
        tracks = search_autocomplete_endpoint(endpoint, query, limit=limit)
        if tracks:
            return tracks

    # 2. Try public JioSaavn REST mirror (saavn.sumit.co)
    seen = set()
    for base in SAAVN_MIRRORS:
        try:
            r = requests.get(
                f"{base}/search/songs",
                params={"query": query, "page": 0, "limit": limit},
                headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"},
                timeout=6,
            )
            if r.ok:
                payload = r.json()
                data = payload.get("data") if isinstance(payload, dict) else {}
                results = (data.get("results") if isinstance(data, dict) else data) or []
                tracks: List[Dict[str, Any]] = []
                for item in results:
                    t = normalize_mirror_song(item)
                    if t and t["video_id"] not in seen:
                        seen.add(t["video_id"])
                        tracks.append(t)
                if tracks:
                    return tracks
        except Exception:
            continue

    # 3. Last-resort fallback so search never breaks during a demo (iTunes India 30s previews)
    return search_itunes_fallback(query, limit=limit)


def get_radio_songs(song_id: str, limit: int = 15) -> List[Dict[str, Any]]:
    if song_id.startswith("itunes_"):
        return []
    tracks: List[Dict[str, Any]] = []
    seen = {song_id}

    for base in SAAVN_MIRRORS:
        try:
            r = requests.get(
                f"{base}/songs/{song_id}/suggestions",
                params={"limit": limit},
                headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"},
                timeout=6,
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

    for endpoint in SAAVN_DIRECT_ENDPOINTS:
        base_list = get_songs_from_endpoint(endpoint, [song_id])
        if base_list and base_list[0].get("artists"):
            artist = base_list[0]["artists"].split(",")[0].strip()
            for t in search_songs(artist, limit=limit + 5):
                if t["video_id"] not in seen:
                    seen.add(t["video_id"])
                    tracks.append(t)
                    if len(tracks) >= limit:
                        return tracks
            if tracks:
                return tracks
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
    for endpoint in SAAVN_DIRECT_ENDPOINTS:
        found = get_songs_from_endpoint(endpoint, [song_id])
        if found:
            return jsonify({"track": found[0]})
    for base in SAAVN_MIRRORS:
        try:
            r = requests.get(
                f"{base}/songs/{song_id}",
                headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"},
                timeout=6,
            )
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
