from dataclasses import asdict
import json
import mimetypes
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any

from flask import Flask, jsonify, render_template, request

from audio.auto_sync import InputDevice, calibrate_devices, list_input_devices
from audio.devices import AudioDevice, list_output_devices
from audio.engine import MusicEngine
from config import MAX_DELAY_MS
from services.ytmusic_service import Track, YTMusicService

mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/javascript", ".js")

PRESETS_PATH = Path(__file__).resolve().parent / "device_presets.json"


def _device_key(dev: AudioDevice) -> str:
    return f"{dev.name}|{dev.hostapi}"


def _track_to_dict(track: Track | None) -> dict[str, Any] | None:
    return asdict(track) if track is not None else None


def _dict_to_track(data: dict[str, Any]) -> Track | None:
    video_id = str(data.get("video_id") or "").strip()
    if not video_id:
        return None
    try:
        duration_seconds = max(0, int(data.get("duration_seconds") or 0))
    except (TypeError, ValueError):
        duration_seconds = 0
    return Track(
        video_id=video_id,
        title=str(data.get("title") or "Untitled"),
        artists=str(data.get("artists") or "Unknown Artist"),
        album=str(data.get("album") or ""),
        duration=str(data.get("duration") or "--:--"),
        duration_seconds=duration_seconds,
    )


class PlaybackBridge:
    """Thread-safe wrapper exposing MusicEngine state, auto sync, and presets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._calibrating = False
        self._radio_gen = 0
        self.yt = YTMusicService()

        self.status = "Ready"
        self.error = ""
        self.is_active = False
        self.is_playing = False
        self.current_track: Track | None = None
        self.current_index = -1
        self.position = 0.0
        self.duration = 0.0
        self.master_volume = 0.85

        self._saved_devices: dict[str, dict[str, Any]] = {}
        self._device_map: dict[int, AudioDevice] = {}
        self._mic_map: dict[int, InputDevice] = {}
        self.enabled_devices: set[int] = set()
        self.device_volumes: dict[int, float] = {}
        self.device_delays_ms: dict[int, float] = {}
        self.device_errors: dict[int, str] = {}

        self._load_presets()

        self.engine = MusicEngine(
            on_status=self._on_status,
            on_track_change=self._on_track_change,
            on_device_error=self._on_device_error,
            on_progress=self._on_progress,
        )
        self.engine.set_master_volume(self.master_volume)

        all_devs = self._index_all_devices()
        self._restore_saved_devices(all_devs)
        self.list_microphones()

    # ---------- Preset Persistence ----------

    def _load_presets(self) -> None:
        if not PRESETS_PATH.is_file():
            return
        try:
            raw = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            print(f"[presets] Could not read {PRESETS_PATH.name}: {exc}")
            return

        if not isinstance(raw, dict):
            return

        try:
            mv = float(raw.get("master_volume", 0.85))
            self.master_volume = max(0.0, min(1.2, mv))
        except (TypeError, ValueError):
            pass

        devices = raw.get("devices")
        if isinstance(devices, dict):
            cleaned: dict[str, dict[str, Any]] = {}
            for key, entry in devices.items():
                if not isinstance(key, str) or not isinstance(entry, dict):
                    continue
                try:
                    vol = max(0.0, min(1.5, float(entry.get("volume", 1.0))))
                except (TypeError, ValueError):
                    vol = 1.0
                try:
                    delay = max(0.0, min(float(MAX_DELAY_MS), float(entry.get("delay_ms", 0.0))))
                except (TypeError, ValueError):
                    delay = 0.0
                cleaned[key] = {
                    "name": str(entry.get("name") or key.split("|", 1)[0]),
                    "hostapi": str(entry.get("hostapi") or ""),
                    "enabled": bool(entry.get("enabled", False)),
                    "volume": vol,
                    "delay_ms": delay,
                }
            self._saved_devices = cleaned

    def _save_presets(self) -> None:
        with self._lock:
            payload = {
                "master_volume": round(self.master_volume, 4),
                "devices": dict(self._saved_devices),
            }

        with self._file_lock:
            try:
                PRESETS_PATH.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix="presets_", suffix=".tmp", dir=str(PRESETS_PATH.parent)
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        json.dump(payload, handle, indent=2)
                    os.replace(tmp_name, PRESETS_PATH)
                except Exception:
                    if os.path.exists(tmp_name):
                        os.remove(tmp_name)
                    raise
            except Exception as exc:  # noqa: BLE001
                print(f"[presets] Failed to save {PRESETS_PATH.name}: {exc}")

    def _find_saved_profile_unlocked(
        self, dev: AudioDevice, *, exact_only: bool = False
    ) -> dict[str, Any] | None:
        exact = self._saved_devices.get(_device_key(dev))
        if exact is not None or exact_only:
            return exact
        for entry in self._saved_devices.values():
            if entry.get("name") == dev.name:
                return entry
        return None

    def _upsert_saved_profile_unlocked(
        self,
        dev: AudioDevice,
        *,
        enabled: bool | None = None,
        volume: float | None = None,
        delay_ms: float | None = None,
    ) -> None:
        key = _device_key(dev)
        existing = self._saved_devices.get(key) or {
            "name": dev.name,
            "hostapi": dev.hostapi,
            "enabled": dev.index in self.enabled_devices,
            "volume": self.device_volumes.get(dev.index, 1.0),
            "delay_ms": self.device_delays_ms.get(dev.index, 0.0),
        }
        if enabled is not None:
            existing["enabled"] = bool(enabled)
        if volume is not None:
            existing["volume"] = round(float(volume), 4)
        if delay_ms is not None:
            existing["delay_ms"] = round(float(delay_ms), 2)
        self._saved_devices[key] = existing

    def _apply_saved_values_for_devices(
        self, devices: list[AudioDevice], *, exact_only: bool = False
    ) -> list[tuple[AudioDevice, bool]]:
        to_sync: list[tuple[AudioDevice, float, float, bool]] = []
        with self._lock:
            for dev in devices:
                profile = self._find_saved_profile_unlocked(dev, exact_only=exact_only)
                if profile is None:
                    continue
                vol = self.device_volumes.get(dev.index, float(profile.get("volume", 1.0)))
                delay = self.device_delays_ms.get(dev.index, float(profile.get("delay_ms", 0.0)))
                self.device_volumes[dev.index] = vol
                self.device_delays_ms[dev.index] = delay
                to_sync.append((dev, vol, delay, bool(profile.get("enabled", False))))

        for dev, vol, delay, _ in to_sync:
            self.engine.set_device_volume(dev.index, vol)
            self.engine.set_device_delay_ms(dev.index, delay)

        return [(dev, was_enabled) for dev, _, _, was_enabled in to_sync]

    def _restore_saved_devices(self, all_devices: list[AudioDevice]) -> None:
        # Match exact name|hostapi so the same physical device isn't enabled on multiple APIs
        matched = self._apply_saved_values_for_devices(all_devices, exact_only=True)
        restored_any = False
        for dev, was_enabled in matched:
            if was_enabled and not dev.is_handsfree:
                self.set_device_enabled(dev.index, True, persist=False)
                restored_any = True

        if not restored_any:
            self._auto_select_default()

    # ---------- Engine Callbacks ----------

    def _on_status(self, message: str) -> None:
        with self._lock:
            self.status = message
            lower = message.lower()
            if lower.startswith("stream error:"):
                self.error = message
                self.is_active = False
                self.is_playing = False
            elif lower == "stopped" or lower == "finished queue":
                self.is_active = False
                self.is_playing = False
            elif lower.startswith("playing "):
                self.error = ""
                self.is_active = True
                self.is_playing = True
            elif lower.startswith("paused "):
                self.is_active = True
                self.is_playing = False
            elif (
                lower.startswith("resolving ")
                or lower.startswith("buffering ")
                or lower.startswith("retrying ")
            ):
                self.error = ""
                self.is_active = True

    def _on_track_change(self, track: Track | None, idx: int) -> None:
        with self._lock:
            self.current_track = track
            self.current_index = idx
            self.position = 0.0
            self.duration = float(track.duration_seconds) if track else 0.0
            if track is not None:
                self.is_active = True
                self.is_playing = True

    def _on_progress(self, pos: float, dur: float) -> None:
        with self._lock:
            self.position = max(0.0, float(pos))
            if dur > 0:
                self.duration = float(dur)

    def _on_device_error(self, device_index: int, message: str) -> None:
        with self._lock:
            self.enabled_devices.discard(device_index)
            self.device_errors[device_index] = message

    # ---------- Device & Microphone Helpers ----------

    def _index_all_devices(self) -> list[AudioDevice]:
        all_devs = list_output_devices(prefer_best_hostapi=False)
        with self._lock:
            self._device_map = {d.index: d for d in all_devs}
        return all_devs

    def _auto_select_default(self) -> None:
        preferred = list_output_devices(prefer_best_hostapi=True)
        for dev in preferred:
            if dev.is_default and not dev.is_handsfree:
                self.set_device_enabled(dev.index, True, persist=False)
                return
        for dev in preferred:
            if not dev.is_handsfree:
                self.set_device_enabled(dev.index, True, persist=False)
                return

    def list_microphones(self) -> list[dict[str, Any]]:
        mics = list_input_devices(prefer_best_hostapi=True)
        all_mics = list_input_devices(prefer_best_hostapi=False)
        with self._lock:
            self._mic_map = {m.index: m for m in all_mics}
        return [asdict(m) for m in mics]

    def list_devices(self, show_all: bool = False) -> list[dict[str, Any]]:
        devices = list_output_devices(prefer_best_hostapi=not show_all)
        with self._lock:
            for d in devices:
                self._device_map[d.index] = d
        self._apply_saved_values_for_devices(devices, exact_only=show_all)

        with self._lock:
            result = []
            for d in devices:
                result.append(
                    {
                        "index": d.index,
                        "name": d.name,
                        "hostapi": d.hostapi,
                        "max_output_channels": d.max_output_channels,
                        "default_samplerate": d.default_samplerate,
                        "is_default": d.is_default,
                        "is_handsfree": d.is_handsfree,
                        "enabled": d.index in self.enabled_devices,
                        "volume": self.device_volumes.get(d.index, 1.0),
                        "delay_ms": self.device_delays_ms.get(d.index, 0.0),
                        "error": self.device_errors.get(d.index, ""),
                    }
                )
        return result

    def refresh_devices(self, show_all: bool = False) -> list[dict[str, Any]]:
        self.engine.refresh_devices()
        with self._lock:
            self.enabled_devices.clear()
            self.device_volumes.clear()
            self.device_delays_ms.clear()
            self.device_errors.clear()
            self.is_active = False
            self.is_playing = False
            self.current_track = None
            self.position = 0.0
            self.duration = 0.0
            self.status = "Devices refreshed"
        all_devs = self._index_all_devices()
        self._restore_saved_devices(all_devs)
        self.list_microphones()
        return self.list_devices(show_all=show_all)

    def set_device_enabled(self, device_index: int, enabled: bool, persist: bool = True) -> bool:
        with self._lock:
            dev = self._device_map.get(device_index)
            if dev is None:
                return False
            if enabled:
                self.enabled_devices.add(device_index)
                self.device_volumes.setdefault(device_index, 1.0)
                self.device_delays_ms.setdefault(device_index, 0.0)
                self.device_errors.pop(device_index, None)
            else:
                self.enabled_devices.discard(device_index)
            if persist:
                self._upsert_saved_profile_unlocked(dev, enabled=enabled)

        self.engine.set_device_enabled(dev, enabled)
        if persist:
            self._save_presets()
        return True

    def set_device_volume(self, device_index: int, volume: float) -> float:
        vol = max(0.0, min(1.5, float(volume)))
        with self._lock:
            self.device_volumes[device_index] = vol
            dev = self._device_map.get(device_index)
            if dev is not None:
                self._upsert_saved_profile_unlocked(dev, volume=vol)
        self.engine.set_device_volume(device_index, vol)
        self._save_presets()
        return vol

    def set_device_delay(self, device_index: int, delay_ms: float) -> float:
        delay = max(0.0, min(float(MAX_DELAY_MS), float(delay_ms)))
        with self._lock:
            self.device_delays_ms[device_index] = delay
            dev = self._device_map.get(device_index)
            if dev is not None:
                self._upsert_saved_profile_unlocked(dev, delay_ms=delay)
        self.engine.set_device_delay_ms(device_index, delay)
        self._save_presets()
        return delay

    # ---------- Acoustic Auto Sync ----------

    def run_auto_sync(self, mic_index: int | None = None) -> tuple[dict[str, Any], int]:
        with self._lock:
            if self._calibrating:
                return {"ok": False, "error": "Auto sync is already running."}, 409
            selected_devs = [
                self._device_map[idx]
                for idx in sorted(self.enabled_devices)
                if idx in self._device_map
            ]
            if len(selected_devs) < 2:
                return {
                    "ok": False,
                    "error": "Select at least two output devices before running Auto sync.",
                }, 400

            mics = list_input_devices(prefer_best_hostapi=True)
            chosen_mic: InputDevice | None = None
            if mic_index is not None:
                chosen_mic = self._mic_map.get(mic_index)
            if chosen_mic is None and mics:
                chosen_mic = mics[0]
            if chosen_mic is None:
                return {
                    "ok": False,
                    "error": "No microphone found. Connect a laptop or USB mic to calibrate automatically.",
                }, 400

            self._calibrating = True
            saved_track = self.current_track
            saved_pos = self.position
            was_playing = self.is_playing

        try:
            self.engine.stop()
            time.sleep(0.18)
            with self._lock:
                self.status = "Calibrating delays using microphone"
                self.error = ""

            report = calibrate_devices(selected_devs, chosen_mic)
            if report.get("ok"):
                for item in report.get("results", []):
                    if item.get("ok") and "delay_ms" in item:
                        self.set_device_delay(int(item["index"]), float(item["delay_ms"]))
                with self._lock:
                    self.status = "Auto sync applied and saved"
            else:
                with self._lock:
                    self.status = "Auto sync incomplete"

            if was_playing and saved_track is not None:
                with self._lock:
                    self.current_track = saved_track
                    self.position = saved_pos
                    self.is_active = True
                    self.is_playing = True
                self.engine.play_track(saved_track, start_sec=saved_pos)
            elif saved_track is not None:
                with self._lock:
                    self.current_track = saved_track
                    self.position = saved_pos

            report["state"] = self.get_state()
            return report, 200 if report.get("ok") else 422
        finally:
            with self._lock:
                self._calibrating = False

    # ---------- Playback & Queue Actions ----------

    def play_from_search(self, track: Track) -> None:
        with self._lock:
            self._radio_gen += 1
            radio_gen = self._radio_gen
            self.error = ""
            self.is_active = True
            self.is_playing = True
            self.current_track = track
            self.current_index = 0
            self.position = 0.0
            self.duration = float(track.duration_seconds or 0)

        self.engine.set_queue_and_play([track], start_index=0)

        def fetch_radio() -> None:
            try:
                related = self.yt.get_radio_queue(track.video_id)
                with self._lock:
                    if radio_gen != self._radio_gen:
                        return
                self.engine.append_to_queue(related)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=fetch_radio, daemon=True).start()

    def play_queue_index(self, index: int) -> bool:
        queue_tracks, _ = self.engine.get_queue()
        if not (0 <= index < len(queue_tracks)):
            return False
        self.engine.set_queue_and_play(queue_tracks, start_index=index)
        return True

    def toggle_pause(self) -> bool:
        playing = self.engine.toggle_pause()
        with self._lock:
            self.is_playing = playing
        return playing

    def seek(self, seconds: float) -> None:
        with self._lock:
            if self.current_track is None:
                return
            target = max(0.0, float(seconds))
            if self.duration > 0:
                target = min(target, self.duration)
            self.position = target
            self.is_active = True
            self.is_playing = True
        self.engine.seek(target)

    def stop(self) -> None:
        self.engine.stop()
        with self._lock:
            self.is_active = False
            self.is_playing = False
            self.current_track = None
            self.position = 0.0
            self.duration = 0.0
            self.status = "Stopped"

    def set_master_volume(self, volume: float) -> float:
        vol = max(0.0, min(1.2, float(volume)))
        with self._lock:
            self.master_volume = vol
        self.engine.set_master_volume(vol)
        self._save_presets()
        return vol

    def get_state(self) -> dict[str, Any]:
        queue_tracks, current_idx = self.engine.get_queue()
        with self._lock:
            return {
                "status": self.status,
                "error": self.error,
                "is_active": self.is_active,
                "is_playing": self.is_playing,
                "calibrating": self._calibrating,
                "current_track": _track_to_dict(self.current_track),
                "current_index": current_idx,
                "queue": [_track_to_dict(t) for t in queue_tracks],
                "position": self.position,
                "duration": self.duration,
                "master_volume": self.master_volume,
                "enabled_devices": sorted(self.enabled_devices),
                "device_errors": {str(k): v for k, v in self.device_errors.items()},
                "max_delay_ms": MAX_DELAY_MS,
            }

    def shutdown(self) -> None:
        self.engine.stop()


def create_app() -> tuple[Flask, PlaybackBridge]:
    app = Flask(__name__)

    @app.after_request
    def disable_static_cache(response):
        if request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    bridge = PlaybackBridge()

    @app.get("/")
    def index():
        return render_template("index.html", max_delay_ms=MAX_DELAY_MS)

    @app.get("/api/state")
    def api_state():
        return jsonify(bridge.get_state())

    @app.get("/api/search")
    def api_search():
        query = (request.args.get("q") or "").strip()
        if not query:
            return jsonify({"tracks": []})
        try:
            tracks = bridge.yt.search_songs(query)
            return jsonify({"tracks": [_track_to_dict(t) for t in tracks]})
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"Search failed: {exc}"}), 502

    @app.post("/api/play")
    def api_play():
        body = request.get_json(silent=True) or {}
        track = _dict_to_track(body.get("track") or {})
        if track is None:
            return jsonify({"error": "Missing valid track payload"}), 400
        bridge.play_from_search(track)
        return jsonify(bridge.get_state())

    @app.post("/api/queue/play")
    def api_queue_play():
        body = request.get_json(silent=True) or {}
        try:
            idx = int(body.get("index", -1))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid queue index"}), 400
        if not bridge.play_queue_index(idx):
            return jsonify({"error": "Queue index out of range"}), 404
        return jsonify(bridge.get_state())

    @app.post("/api/playback/toggle")
    def api_toggle():
        bridge.toggle_pause()
        return jsonify(bridge.get_state())

    @app.post("/api/playback/stop")
    def api_stop():
        bridge.stop()
        return jsonify(bridge.get_state())

    @app.post("/api/playback/next")
    def api_next():
        bridge.engine.next_track()
        return jsonify(bridge.get_state())

    @app.post("/api/playback/prev")
    def api_prev():
        bridge.engine.prev_track()
        return jsonify(bridge.get_state())

    @app.post("/api/playback/seek")
    def api_seek():
        body = request.get_json(silent=True) or {}
        try:
            seconds = float(body.get("seconds", 0.0))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid seek value"}), 400
        bridge.seek(seconds)
        return jsonify(bridge.get_state())

    @app.post("/api/playback/master-volume")
    def api_master_volume():
        body = request.get_json(silent=True) or {}
        try:
            volume = float(body.get("volume", 0.85))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid volume value"}), 400
        applied = bridge.set_master_volume(volume)
        return jsonify({"master_volume": applied})

    @app.get("/api/devices")
    def api_devices():
        show_all = request.args.get("all") == "1"
        return jsonify({"devices": bridge.list_devices(show_all=show_all)})

    @app.get("/api/microphones")
    def api_microphones():
        return jsonify({"microphones": bridge.list_microphones()})

    @app.post("/api/devices/refresh")
    def api_devices_refresh():
        body = request.get_json(silent=True) or {}
        show_all = bool(body.get("all", False))
        devices = bridge.refresh_devices(show_all=show_all)
        return jsonify(
            {
                "devices": devices,
                "microphones": bridge.list_microphones(),
                "state": bridge.get_state(),
            }
        )

    @app.post("/api/devices/resync")
    def api_devices_resync():
        bridge.engine.resync_all()
        return jsonify(bridge.get_state())

    @app.post("/api/devices/auto-sync")
    def api_devices_auto_sync():
        body = request.get_json(silent=True) or {}
        raw_mic = body.get("mic_index")
        mic_index: int | None = None
        if raw_mic is not None and raw_mic != "":
            try:
                mic_index = int(raw_mic)
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Invalid microphone selection."}), 400
        payload, status_code = bridge.run_auto_sync(mic_index=mic_index)
        return jsonify(payload), status_code

    @app.post("/api/devices/<int:device_index>/toggle")
    def api_device_toggle(device_index: int):
        body = request.get_json(silent=True) or {}
        enabled = bool(body.get("enabled", False))
        if not bridge.set_device_enabled(device_index, enabled):
            return jsonify({"error": "Output device not found"}), 404
        return jsonify(bridge.get_state())

    @app.post("/api/devices/<int:device_index>/volume")
    def api_device_volume(device_index: int):
        body = request.get_json(silent=True) or {}
        try:
            volume = float(body.get("volume", 1.0))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid volume value"}), 400
        applied = bridge.set_device_volume(device_index, volume)
        return jsonify({"volume": applied})

    @app.post("/api/devices/<int:device_index>/delay")
    def api_device_delay(device_index: int):
        body = request.get_json(silent=True) or {}
        try:
            delay_ms = float(body.get("delay_ms", 0.0))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid delay value"}), 400
        applied = bridge.set_device_delay(device_index, delay_ms)
        return jsonify({"delay_ms": applied})

    return app, bridge