import os
from flask import Flask, jsonify, render_template, request
from config import MAX_DELAY_MS
from services.ytmusic_service import YTMusicService

if os.environ.get("VERCEL"):
    # Cloud preview mode (no local audio hardware on Vercel)
    app = Flask(__name__)
    yt = YTMusicService()

    @app.get("/")
    def index():
        return render_template("index.html", max_delay_ms=MAX_DELAY_MS)

    @app.get("/api/state")
    def api_state():
        return jsonify({
            "status": "Cloud preview (run locally on laptop for multi-speaker audio)",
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
            tracks = yt.search_songs(q)
            return jsonify({"tracks": [t.__dict__ for t in tracks]})
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"Search failed: {exc}"}), 502

    @app.get("/api/devices")
    def api_devices():
        return jsonify({"devices": []})

    @app.get("/api/microphones")
    def api_microphones():
        return jsonify({"microphones": []})

    @app.route("/api/<path:_subpath>", methods=["POST"])
    def api_cloud_unsupported(_subpath: str):
        return jsonify({
            "ok": False,
            "error": "Multi-output audio playback requires running SyncPlay locally on a laptop/PC.",
        }), 501
else:
    from server import create_app

    app, _bridge = create_app()
