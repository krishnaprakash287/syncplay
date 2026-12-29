from collections import deque
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from typing import Callable

import numpy as np

from config import (
    BYTES_PER_SAMPLE,
    CHUNK_BYTES,
    CHUNK_FRAMES,
    DEFAULT_PREBUFFER_CHUNKS,
    MASTER_CHANNELS,
    MASTER_SAMPLE_RATE,
    MAX_HISTORY_CHUNKS,
)
from audio.devices import AudioDevice, refresh_audio_devices
from audio.device_worker import DeviceOutputWorker
from audio.pcm_buffer import SharedPCMBuffer
from services.ytmusic_service import Track

# Keep decoding at most ~1.5 s ahead of the slowest active output device.
MAX_BUFFER_LEAD_CHUNKS = int(1.5 * MASTER_SAMPLE_RATE / CHUNK_FRAMES)


def _read_exact(stream, size: int) -> bytes:
    """Read up to `size` bytes from a subprocess pipe, handling partial reads."""
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        data = stream.read(remaining)
        if not data:
            break
        chunks.append(data)
        remaining -= len(data)
    return b"".join(chunks)


def _get_ffmpeg_executable() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def _terminate_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.5)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _drain_stderr(pipe, tag: str, sink: deque[str]) -> None:
    if pipe is None:
        return
    try:
        for line in iter(pipe.readline, b""):
            text = line.decode("utf-8", errors="replace").strip()
            if text:
                sink.append(text)
                print(f"[{tag}] {text}")
    except Exception:  # noqa: BLE001
        pass


def _build_ytdlp_cmd(ffmpeg_bin: str, watch_url: str, extra_args: list[str]) -> list[str]:
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--no-progress",
        "--no-part",
        "--no-cache-dir",
        "--ffmpeg-location", ffmpeg_bin,
    ]
    if not shutil.which("deno"):
        node_bin = shutil.which("node")
        if node_bin:
            cmd += ["--js-runtimes", f"node:{node_bin}"]
    cookies_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "cookies.txt"
    )
    if os.path.isfile(cookies_path):
        cmd += ["--cookies", cookies_path]
    cmd += extra_args
    cmd += ["-o", "-", watch_url]
    return cmd


class MusicEngine:
    def __init__(
        self,
        on_status: Callable[[str], None] | None = None,
        on_track_change: Callable[[Track | None, int], None] | None = None,
        on_device_error: Callable[[int, str], None] | None = None,
        on_progress: Callable[[float, float], None] | None = None,
    ) -> None:
        self._on_status = on_status or (lambda msg: None)
        self._on_track_change = on_track_change or (lambda track, idx: None)
        self._on_device_error = on_device_error or (lambda dev_idx, err: None)
        self._on_progress = on_progress or (lambda pos, dur: None)

        self._lock = threading.Lock()
        self._buffer = SharedPCMBuffer(max_chunks=MAX_HISTORY_CHUNKS)
        self._playing_event = threading.Event()
        self._session_stop = threading.Event()
        self._session_id = 0
        self._ytdlp_proc: subprocess.Popen | None = None
        self._ffmpeg_proc: subprocess.Popen | None = None

        self._selected_devices: dict[int, AudioDevice] = {}
        self._device_volumes: dict[int, float] = {}
        self._device_delays_ms: dict[int, float] = {}
        self._workers: dict[int, tuple[DeviceOutputWorker, threading.Event]] = {}
        self._ref_device_index: int | None = None

        self._master_volume = 0.85
        self._queue: list[Track] = []
        self._current_index = -1
        self._current_track: Track | None = None

        self._start_offset_sec = 0.0
        self._last_playback_cursor = 0
        self._is_active = False
        self._last_auto_resync = 0.0

    # ---------- Worker Cursor & Reference Clock Helpers ----------

    def _get_live_workers_unlocked(self) -> list[DeviceOutputWorker]:
        now = time.monotonic()
        return [
            w for w, _ in self._workers.values()
            if w.is_alive() and (now - w.last_tick) < 3.0
        ]

    def _get_reference_state(self, requester_index: int) -> tuple[int, int, float] | None:
        with self._lock:
            live = self._get_live_workers_unlocked()
            if len(live) < 2:
                self._ref_device_index = live[0].device.index if live else None
                return None
            live_by_id = {w.device.index: w for w in live}
            if self._ref_device_index not in live_by_id:
                # Keep the lowest-delay live output untouched as the reference clock
                ref_worker = min(live, key=lambda w: (w.delay_ms, w.device.index))
                self._ref_device_index = ref_worker.device.index
            if requester_index == self._ref_device_index:
                return None
            ref_w = live_by_id[self._ref_device_index]
            frames, ts = ref_w.clock_state
            return (ref_w.device.index, frames, ts)

    def _get_anchor_cursor_unlocked(self) -> int:
        live = self._get_live_workers_unlocked()
        if live:
            cur = max(w.cursor for w in live)
            self._last_playback_cursor = cur
            return cur
        return self._last_playback_cursor

    def _report_playback_progress(self, duration: float) -> None:
        with self._lock:
            anchor = self._get_anchor_cursor_unlocked()
            pos = self._start_offset_sec + (anchor * CHUNK_FRAMES / MASTER_SAMPLE_RATE)
        if duration > 0:
            pos = min(pos, float(duration))
        self._on_progress(pos, float(duration))

    # ---------- Synchronized Startup Helper ----------

    def _start_selected_workers_synchronized(
        self, my_session: int, session_stop: threading.Event
    ) -> None:
        ready_events: list[threading.Event] = []
        start_gate = threading.Event()
        with self._lock:
            if my_session == self._session_id and not session_stop.is_set():
                for dev in self._selected_devices.values():
                    if dev.index not in self._workers:
                        ev = threading.Event()
                        ready_events.append(ev)
                        self._spawn_worker_unlocked(
                            dev,
                            initial_cursor=0,
                            ready_event=ev,
                            start_gate=start_gate,
                        )
        deadline = time.monotonic() + 2.5
        for ev in ready_events:
            while not ev.is_set() and not session_stop.is_set() and time.monotonic() < deadline:
                ev.wait(timeout=0.05)
        start_gate.set()

    # ---------- Volume / Sync / Device Controls ----------

    def set_master_volume(self, volume: float) -> None:
        self._master_volume = max(0.0, min(1.5, volume))

    def get_master_volume(self) -> float:
        return self._master_volume

    def set_device_volume(self, device_index: int, volume: float) -> None:
        vol = max(0.0, min(1.5, volume))
        with self._lock:
            self._device_volumes[device_index] = vol
            entry = self._workers.get(device_index)
            if entry:
                entry[0].volume = vol

    def set_device_delay_ms(self, device_index: int, delay_ms: float) -> None:
        delay = max(0.0, float(delay_ms))
        with self._lock:
            self._device_delays_ms[device_index] = delay
            entry = self._workers.get(device_index)
            if entry:
                entry[0].delay_ms = delay

    def set_device_enabled(self, device: AudioDevice, enabled: bool) -> None:
        ready_ev: threading.Event | None = None
        should_auto_resync = False
        with self._lock:
            if enabled:
                self._selected_devices[device.index] = device
                self._device_volumes.setdefault(device.index, 1.0)
                self._device_delays_ms.setdefault(device.index, 0.0)
                if self._is_active and device.index not in self._workers:
                    anchor = self._get_anchor_cursor_unlocked()
                    ready_ev = threading.Event()
                    self._spawn_worker_unlocked(
                        device,
                        initial_cursor=anchor,
                        ready_event=ready_ev,
                    )
                    should_auto_resync = len(self._workers) >= 2
            else:
                self._selected_devices.pop(device.index, None)
                entry = self._workers.pop(device.index, None)
                if entry:
                    entry[1].set()
                if self._ref_device_index == device.index:
                    self._ref_device_index = None
        self._update_status_summary()

        if should_auto_resync and ready_ev is not None:
            def _sync_after_open() -> None:
                ready_ev.wait(timeout=2.0)
                if self._is_active and self._playing_event.is_set():
                    self.request_auto_resync(force=True)

            threading.Thread(target=_sync_after_open, daemon=True).start()

    def resync_all(self, silent: bool = False) -> None:
        with self._lock:
            anchor = self._get_anchor_cursor_unlocked()
            workers = [w for w, _ in self._workers.values() if w.is_alive()]
            gate = threading.Event()
            for worker in workers:
                worker.request_resync(anchor, gate)
        if workers:
            time.sleep(0.06)
        gate.set()
        if not silent:
            self._on_status("Resynced all active outputs")

    def request_auto_resync(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            if not self._is_active or not self._playing_event.is_set():
                return
            if len(self._workers) < 2:
                return
            if not force and (now - self._last_auto_resync) < 5.0:
                return
            self._last_auto_resync = now

        threading.Thread(
            target=self.resync_all,
            kwargs={"silent": True},
            daemon=True,
        ).start()

    def refresh_devices(self) -> None:
        """Stops playback safely before re-initializing PortAudio."""
        self.stop()
        time.sleep(0.08)
        with self._lock:
            self._selected_devices.clear()
        refresh_audio_devices()

    def _spawn_worker_unlocked(
        self,
        device: AudioDevice,
        initial_cursor: int | None = None,
        ready_event: threading.Event | None = None,
        start_gate: threading.Event | None = None,
    ) -> None:
        w_stop = threading.Event()
        worker = DeviceOutputWorker(
            device=device,
            buffer=self._buffer,
            playing_event=self._playing_event,
            worker_stop=w_stop,
            session_stop=self._session_stop,
            get_master_volume=self.get_master_volume,
            on_error=self._handle_worker_error,
            initial_volume=self._device_volumes.get(device.index, 1.0),
            initial_delay_ms=self._device_delays_ms.get(device.index, 0.0),
            initial_cursor=initial_cursor,
            ready_event=ready_event,
            start_gate=start_gate,
            get_ref_state=self._get_reference_state,
            on_need_resync=self.request_auto_resync,
        )
        self._workers[device.index] = (worker, w_stop)
        worker.start()

    def _handle_worker_error(self, device_index: int, message: str) -> None:
        print(f"[audio] Device #{device_index} error: {message}")
        with self._lock:
            self._workers.pop(device_index, None)
            self._selected_devices.pop(device_index, None)
            if self._ref_device_index == device_index:
                self._ref_device_index = None
        self._on_device_error(device_index, message)
        self._update_status_summary()

    def _update_status_summary(self) -> None:
        with self._lock:
            if not self._is_active or not self._current_track:
                return
            count = len(self._workers)
            state = "Playing" if self._playing_event.is_set() else "Paused"
            title = self._current_track.title
        self._on_status(f"{state} '{title}' on {count} output(s)")

    # ---------- Queue & Playback Controls ----------

    def set_queue_and_play(self, queue: list[Track], start_index: int = 0) -> None:
        if not queue or not (0 <= start_index < len(queue)):
            return
        with self._lock:
            self._queue = list(queue)
            self._current_index = start_index
            track = self._queue[start_index]
        self._on_track_change(track, start_index)
        self.play_track(track, start_sec=0.0)

    def append_to_queue(self, tracks: list[Track]) -> None:
        with self._lock:
            self._queue.extend(tracks)

    def get_queue(self) -> tuple[list[Track], int]:
        with self._lock:
            return list(self._queue), self._current_index

    def play_track(self, track: Track, start_sec: float = 0.0) -> None:
        self._stop_internal(clear_track=False)

        with self._lock:
            self._session_id += 1
            my_session = self._session_id
            self._current_track = track
            self._start_offset_sec = max(0.0, start_sec)
            self._last_playback_cursor = 0
            session_stop = threading.Event()
            self._session_stop = session_stop
            self._playing_event.set()
            self._buffer.reset()
            self._is_active = True
            has_outputs = bool(self._selected_devices)

        if not has_outputs:
            self._on_status("Select at least one output device on the right")

        threading.Thread(
            target=self._run_session,
            args=(my_session, track, start_sec, session_stop),
            daemon=True,
        ).start()

    def toggle_pause(self) -> bool:
        if not self._is_active:
            return False
        if self._playing_event.is_set():
            self._playing_event.clear()
            self._update_status_summary()
            return False
        self._playing_event.set()
        self._update_status_summary()
        self.request_auto_resync(force=True)
        return True

    def seek(self, seconds: float) -> None:
        with self._lock:
            track = self._current_track
        if not track:
            return
        self.play_track(track, start_sec=max(0.0, seconds))

    def next_track(self) -> None:
        with self._lock:
            if not self._queue or self._current_index + 1 >= len(self._queue):
                return
            self._current_index += 1
            nxt = self._queue[self._current_index]
            idx = self._current_index
        self._on_track_change(nxt, idx)
        self.play_track(nxt, start_sec=0.0)

    def prev_track(self) -> None:
        with self._lock:
            if not self._queue:
                return
            if self._current_index > 0:
                self._current_index -= 1
            prv = self._queue[self._current_index]
            idx = self._current_index
        self._on_track_change(prv, idx)
        self.play_track(prv, start_sec=0.0)

    def stop(self) -> None:
        self._stop_internal(clear_track=True)
        self._on_status("Stopped")

    def _stop_internal(self, clear_track: bool) -> None:
        with self._lock:
            self._session_id += 1
            self._session_stop.set()
            self._playing_event.set()
            ytdlp_proc = self._ytdlp_proc
            ffmpeg_proc = self._ffmpeg_proc
            self._ytdlp_proc = None
            self._ffmpeg_proc = None
            workers = list(self._workers.values())
            self._workers.clear()
            self._ref_device_index = None
            self._is_active = False
            if clear_track:
                self._current_track = None
                self._start_offset_sec = 0.0
                self._last_playback_cursor = 0

        for _, w_stop in workers:
            w_stop.set()

        for worker, _ in workers:
            if worker.is_alive() and worker is not threading.current_thread():
                worker.join(timeout=1.0)

        _terminate_process(ffmpeg_proc)
        _terminate_process(ytdlp_proc)

    # ---------- Internal yt-dlp -> ffmpeg Pipe Session ----------

    def _report_stream_error(self, my_session: int, message: str) -> None:
        with self._lock:
            if my_session != self._session_id:
                return
            self._is_active = False
        self._on_status(f"Stream error: {message}")

    def _run_session(
        self,
        my_session: int,
        track: Track,
        start_sec: float,
        session_stop: threading.Event,
    ) -> None:
        ytdlp_proc: subprocess.Popen | None = None
        ffmpeg_proc: subprocess.Popen | None = None
        try:
            ffmpeg_bin = _get_ffmpeg_executable()
            if not ffmpeg_bin:
                self._report_stream_error(
                    my_session, "ffmpeg not found. Run: pip install imageio-ffmpeg"
                )
                return

            duration = track.duration_seconds or 0
            watch_url = f"https://music.youtube.com/watch?v={track.video_id}"

            fallback_profiles: list[tuple[str, list[str]]] = [
                ("default", ["-f", "bestaudio/best"]),
                (
                    "android client",
                    ["-4", "--extractor-args", "youtube:player_client=android", "-f", "bestaudio/best"],
                ),
                (
                    "tv/web_safari client",
                    ["-4", "--extractor-args", "youtube:player_client=tv,web_safari", "-f", "bestaudio/best"],
                ),
                (
                    "m4a/hls + ipv4",
                    [
                        "-4",
                        "--hls-use-mpegts",
                        "-f",
                        "bestaudio[ext=m4a]/bestaudio[protocol*=m3u8]/bestaudio/best",
                    ],
                ),
            ]

            workers_started = False
            chunks_pushed = 0
            last_detail = ""

            for idx, (profile_name, extra_args) in enumerate(fallback_profiles):
                if session_stop.is_set() or my_session != self._session_id:
                    return

                if idx == 0:
                    self._on_status(f"Buffering '{track.title}'...")
                else:
                    self._on_status(f"Retrying '{track.title}' ({profile_name})...")
                print(
                    f"[engine] Streaming '{track.title}' ({track.video_id}) "
                    f"@ {start_sec:.1f}s [profile: {profile_name}]"
                )

                ytdlp_cmd = _build_ytdlp_cmd(ffmpeg_bin, watch_url, extra_args)
                ffmpeg_cmd = [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel", "error",
                    "-i", "pipe:0",
                ]
                if start_sec > 0:
                    ffmpeg_cmd += ["-ss", f"{start_sec:.2f}"]
                ffmpeg_cmd += [
                    "-vn",
                    "-acodec", "pcm_f32le",
                    "-ar", str(MASTER_SAMPLE_RATE),
                    "-ac", str(MASTER_CHANNELS),
                    "-f", "f32le",
                    "pipe:1",
                ]

                ytdlp_proc = subprocess.Popen(
                    ytdlp_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                ffmpeg_proc = subprocess.Popen(
                    ffmpeg_cmd,
                    stdin=ytdlp_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=CHUNK_BYTES * 4,
                )
                if ytdlp_proc.stdout is not None:
                    ytdlp_proc.stdout.close()

                ytdlp_stderr: deque[str] = deque(maxlen=25)
                ffmpeg_stderr: deque[str] = deque(maxlen=25)

                t_yt_err = threading.Thread(
                    target=_drain_stderr,
                    args=(ytdlp_proc.stderr, "yt-dlp", ytdlp_stderr),
                    daemon=True,
                )
                t_ff_err = threading.Thread(
                    target=_drain_stderr,
                    args=(ffmpeg_proc.stderr, "ffmpeg", ffmpeg_stderr),
                    daemon=True,
                )
                t_yt_err.start()
                t_ff_err.start()

                with self._lock:
                    if my_session != self._session_id or session_stop.is_set():
                        _terminate_process(ffmpeg_proc)
                        _terminate_process(ytdlp_proc)
                        return
                    self._ytdlp_proc = ytdlp_proc
                    self._ffmpeg_proc = ffmpeg_proc

                chunks_pushed = 0
                last_progress_ts = 0.0
                frame_bytes = MASTER_CHANNELS * BYTES_PER_SAMPLE

                assert ffmpeg_proc.stdout is not None
                while not session_stop.is_set():
                    if not self._playing_event.is_set():
                        time.sleep(0.05)
                        continue

                    if workers_started:
                        with self._lock:
                            live = self._get_live_workers_unlocked()
                            if not live:
                                should_wait = True
                            else:
                                slowest_cursor = min(w.cursor for w in live)
                                next_chunk_id = self._buffer.latest_id() + 1
                                should_wait = (
                                    next_chunk_id - slowest_cursor
                                ) >= MAX_BUFFER_LEAD_CHUNKS
                        if should_wait:
                            now = time.monotonic()
                            if now - last_progress_ts >= 0.25:
                                self._report_playback_progress(duration)
                                last_progress_ts = now
                            time.sleep(0.015)
                            continue

                    raw = _read_exact(ffmpeg_proc.stdout, CHUNK_BYTES)
                    if not raw:
                        break

                    if len(raw) < CHUNK_BYTES:
                        usable = (len(raw) // frame_bytes) * frame_bytes
                        if usable == 0:
                            break
                        padded = raw[:usable] + b"\x00" * (CHUNK_BYTES - usable)
                        arr = np.frombuffer(padded, dtype=np.float32).reshape(
                            CHUNK_FRAMES, MASTER_CHANNELS
                        ).copy()
                    else:
                        arr = np.frombuffer(raw, dtype=np.float32).reshape(
                            CHUNK_FRAMES, MASTER_CHANNELS
                        ).copy()

                    self._buffer.push(arr)
                    chunks_pushed += 1

                    if not workers_started and chunks_pushed >= DEFAULT_PREBUFFER_CHUNKS:
                        self._start_selected_workers_synchronized(my_session, session_stop)
                        workers_started = True
                        self._update_status_summary()

                    now = time.monotonic()
                    if now - last_progress_ts >= 0.25:
                        self._report_playback_progress(duration)
                        last_progress_ts = now

                if ffmpeg_proc.poll() is None:
                    try:
                        ffmpeg_proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
                if ytdlp_proc.poll() is None:
                    try:
                        ytdlp_proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
                t_yt_err.join(timeout=0.5)
                t_ff_err.join(timeout=0.5)
                _terminate_process(ffmpeg_proc)
                _terminate_process(ytdlp_proc)

                if chunks_pushed > 0 or session_stop.is_set():
                    break

                yt_err = next(
                    (line for line in reversed(ytdlp_stderr) if "error" in line.lower()),
                    ytdlp_stderr[-1] if ytdlp_stderr else "",
                )
                last_detail = (
                    yt_err
                    or (ffmpeg_stderr[-1] if ffmpeg_stderr else "")
                    or f"No audio decoded (yt-dlp={ytdlp_proc.poll()}, ffmpeg={ffmpeg_proc.poll()})"
                )
                lower_detail = last_detail.lower()
                print(f"[engine] Profile '{profile_name}' failed: {last_detail}")
                if any(
                    stop_phrase in lower_detail
                    for stop_phrase in ("sign in to confirm", "private video", "video unavailable")
                ):
                    break

            if not session_stop.is_set() and chunks_pushed == 0:
                print(f"[engine] No audio decoded: {last_detail}")
                self._report_stream_error(my_session, last_detail)
                return

            if not workers_started and chunks_pushed > 0 and not session_stop.is_set():
                self._start_selected_workers_synchronized(my_session, session_stop)
                self._update_status_summary()

            self._buffer.mark_eof()

            while not session_stop.is_set():
                with self._lock:
                    alive = any(w.is_alive() for w, _ in self._workers.values())
                if not alive:
                    break
                self._report_playback_progress(duration)
                time.sleep(0.1)

            if not session_stop.is_set():
                with self._lock:
                    can_auto_next = (
                        my_session == self._session_id
                        and self._current_index + 1 < len(self._queue)
                    )
                if can_auto_next:
                    self.next_track()
                elif my_session == self._session_id:
                    self._on_status("Finished queue")
        except Exception as exc:  # noqa: BLE001
            if not session_stop.is_set():
                traceback.print_exc()
                self._report_stream_error(my_session, str(exc))
        finally:
            _terminate_process(ffmpeg_proc)
            _terminate_process(ytdlp_proc)