from flask import Flask, jsonify, render_template, request
from config import MAX_DELAY_MS

app = Flask(__name__)
_yt = None


def _get_yt():
    global _yt
    if _yt is None:
        from services.ytmusic_service import YTMusicService
        _yt = YTMusicService()
    return _yt


@app.after_request
def disable_static_cache(response):
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index():
    return render_template("index.html", max_delay_ms=MAX_DELAY_MS)


@app.get("/api/state")
def api_state():
    return jsonify({
        "mode": "cloud",
        "status": "Online player ready",
        "error": "",
        "is_active": False,
        "is_playing": False,
        "calibrating": False,
        "current_track": None,
        "current_index": -1,
        "queue": [],
        "position": 0.0,
        "duration": 0.0,
        "master_volume": 0.85,
        "enabled_devices": [],
        "device_errors": {},
        "max_delay_ms": MAX_DELAY_MS,
    })


@app.get("/api/search")
def api_search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"tracks": []})
    try:
        tracks = _get_yt().search_songs(q)
        return jsonify({"tracks": [t.__dict__ for t in tracks]})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Search failed: {exc}"}), 502


@app.get("/api/radio")
def api_radio():
    video_id = (request.args.get("video_id") or "").strip()
    if not video_id:
        return jsonify({"tracks": []})
    try:
        tracks = _get_yt().get_radio_queue(video_id)
        return jsonify({"tracks": [t.__dict__ for t in tracks]})
    except Exception:  # noqa: BLE001
        return jsonify({"tracks": []})


@app.get("/api/devices")
def api_devices():
    return jsonify({"mode": "cloud", "devices": []})


@app.get("/api/microphones")
def api_microphones():
    return jsonify({"microphones": []})
