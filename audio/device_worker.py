import threading
import time
from typing import Callable
import numpy as np
import sounddevice as sd

from config import CHUNK_FRAMES, MASTER_CHANNELS, MASTER_SAMPLE_RATE, MAX_DELAY_MS
from audio.devices import AudioDevice
from audio.pcm_buffer import SharedPCMBuffer
from audio.resampler import StreamResampler

CHUNK_DURATION_SEC = CHUNK_FRAMES / MASTER_SAMPLE_RATE
MAX_RATE_TRIM = 0.002  # +/-2000 ppm (~3.5 cents max)


class _SampleDelayLine:
    """Sample-accurate FIFO delay line backed by a circular float32 buffer."""

    def __init__(self, max_delay_samples: int, channels: int) -> None:
        self._channels = channels
        self._cap = max(8192, max_delay_samples + 8192)
        self._buf = np.zeros((self._cap, channels), dtype=np.float32)
        self._head = 0
        self._size = 0

    def _grow_if_needed(self, extra: int) -> None:
        if self._size + extra <= self._cap:
            return
        new_cap = max(self._cap * 2, self._size + extra + 4096)
        new_buf = np.zeros((new_cap, self._channels), dtype=np.float32)
        if self._size > 0:
            first = min(self._size, self._cap - self._head)
            new_buf[:first] = self._buf[self._head : self._head + first]
            if self._size > first:
                new_buf[first : self._size] = self._buf[: self._size - first]
        self._buf = new_buf
        self._cap = new_cap
        self._head = 0

    def _push_tail(self, data: np.ndarray) -> None:
        n = data.shape[0]
        if n == 0:
            return
        self._grow_if_needed(n)
        tail = (self._head + self._size) % self._cap
        first = min(n, self._cap - tail)
        self._buf[tail : tail + first] = data[:first]
        if n > first:
            self._buf[: n - first] = data[first:]
        self._size += n

    def _prepend_silence(self, n: int) -> None:
        if n <= 0:
            return
        self._grow_if_needed(n)
        self._head = (self._head - n) % self._cap
        first = min(n, self._cap - self._head)
        self._buf[self._head : self._head + first] = 0.0
        if n > first:
            self._buf[: n - first] = 0.0
        self._size += n

    def _drop_head(self, n: int) -> None:
        drop = min(max(0, n), self._size)
        self._head = (self._head + drop) % self._cap
        self._size -= drop

    def _pop_head(self, n: int) -> np.ndarray:
        take = min(max(0, n), self._size)
        if take == 0:
            return np.empty((0, self._channels), dtype=np.float32)
        out = np.empty((take, self._channels), dtype=np.float32)
        first = min(take, self._cap - self._head)
        out[:first] = self._buf[self._head : self._head + first]
        if take > first:
            out[first:] = self._buf[: take - first]
        self._head = (self._head + take) % self._cap
        self._size -= take
        return out

    def process(self, data: np.ndarray, target_delay_samples: int) -> np.ndarray:
        n = data.shape[0]
        if n == 0:
            return data
        target = max(0, target_delay_samples)
        self._push_tail(data)
        desired = target + n
        if self._size < desired:
            self._prepend_silence(desired - self._size)
        elif self._size > desired:
            self._drop_head(self._size - desired)
        return self._pop_head(n)

    def flush(self) -> np.ndarray:
        return self._pop_head(self._size)

    def clear(self) -> None:
        self._head = 0
        self._size = 0


class DeviceOutputWorker(threading.Thread):
    def __init__(
        self,
        device: AudioDevice,
        buffer: SharedPCMBuffer,
        playing_event: threading.Event,
        worker_stop: threading.Event,
        session_stop: threading.Event,
        get_master_volume: Callable[[], float],
        on_error: Callable[[int, str], None],
        initial_volume: float = 1.0,
        initial_delay_ms: float = 0.0,
        initial_cursor: int | None = None,
        ready_event: threading.Event | None = None,
        start_gate: threading.Event | None = None,
        get_ref_state: Callable[[int], tuple[int, int, float] | None] | None = None,
        on_need_resync: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(daemon=True, name=f"OutWorker-{device.index}")
        self.device = device
        self.buffer = buffer
        self.playing_event = playing_event
        self.worker_stop = worker_stop
        self.session_stop = session_stop
        self.get_master_volume = get_master_volume
        self.on_error = on_error
        self._get_ref_state = get_ref_state
        self._on_need_resync = on_need_resync

        self.volume = initial_volume
        self.delay_ms = initial_delay_ms
        self._initial_cursor = initial_cursor
        self._ready_event = ready_event
        self._start_gate = start_gate

        self._resync_requested = False
        self._resync_anchor: int | None = None
        self._resync_gate: threading.Event | None = None

        start_cur = max(0, initial_cursor or 0)
        self.cursor = start_cur
        self.last_tick = time.monotonic()
        self.clock_state: tuple[int, float] = (start_cur * CHUNK_FRAMES, self.last_tick)
        self.reported_latency_ms = 0.0

    def request_resync(
        self, anchor_cursor: int | None = None, gate: threading.Event | None = None
    ) -> None:
        self._resync_anchor = anchor_cursor
        self._resync_gate = gate
        self._resync_requested = True

    def _stopped(self) -> bool:
        return self.worker_stop.is_set() or self.session_stop.is_set()

    def _select_stream_format(self) -> tuple[int, int]:
        out_channels = min(MASTER_CHANNELS, max(1, self.device.max_output_channels))
        for rate in dict.fromkeys((self.device.default_samplerate, MASTER_SAMPLE_RATE, 44100)):
            if not rate or rate <= 0:
                continue
            try:
                sd.check_output_settings(
                    device=self.device.index,
                    channels=out_channels,
                    samplerate=rate,
                    dtype="float32",
                )
                return int(rate), out_channels
            except sd.PortAudioError:
                continue
        return self.device.default_samplerate or MASTER_SAMPLE_RATE, out_channels

    def run(self) -> None:
        out_rate, out_channels = self._select_stream_format()
        resampler = StreamResampler(MASTER_SAMPLE_RATE, out_rate, out_channels)
        delay_line = _SampleDelayLine(
            max_delay_samples=int(round((MAX_DELAY_MS / 1000.0) * out_rate)),
            channels=out_channels,
        )
        silence_frames = max(1, int(round(CHUNK_FRAMES * out_rate / MASTER_SAMPLE_RATE)))
        silence_block = np.zeros((silence_frames, out_channels), dtype=np.float32)

        expected_gen = self.buffer.generation
        cursor = (
            max(0, self._initial_cursor)
            if self._initial_cursor is not None
            else max(0, self.buffer.latest_id())
        )
        in_frames_consumed = cursor * CHUNK_FRAMES
        self.cursor = cursor
        self.last_tick = time.monotonic()
        self.clock_state = (in_frames_consumed, self.last_tick)

        # Adaptive clock-drift PI controller state
        err_filt = 0.0
        integral = 0.0
        last_ref_id: int | None = None
        warmup_chunks = 0
        high_drift_chunks = 0
        was_paused = False
        last_sync_log = time.monotonic()

        try:
            with sd.OutputStream(
                device=self.device.index,
                samplerate=out_rate,
                channels=out_channels,
                dtype="float32",
                blocksize=0,
            ) as stream:
                self.reported_latency_ms = float(stream.latency) * 1000.0
                print(
                    f"[audio] Opened '{self.device.name}' | {out_rate} Hz | "
                    f"{out_channels} ch | driver latency ~{self.reported_latency_ms:.1f} ms"
                )

                if self._ready_event is not None:
                    self._ready_event.set()
                if self._start_gate is not None:
                    while not self._start_gate.wait(timeout=0.05):
                        if self._stopped():
                            return

                now = time.monotonic()
                self.last_tick = now
                self.clock_state = (in_frames_consumed, now)

                while not self._stopped():
                    self.last_tick = time.monotonic()

                    if not self.playing_event.is_set():
                        was_paused = True
                        stream.write(silence_block)
                        continue

                    if was_paused:
                        was_paused = False
                        warmup_chunks = 0
                        high_drift_chunks = 0
                        err_filt = 0.0
                        self.clock_state = (in_frames_consumed, time.monotonic())

                    if self._resync_requested:
                        self._resync_requested = False
                        anchor = (
                            self._resync_anchor
                            if self._resync_anchor is not None
                            else self.buffer.latest_id()
                        )
                        gate = self._resync_gate
                        self._resync_gate = None
                        delay_line.clear()
                        resampler.reset()
                        cursor = max(0, anchor)
                        in_frames_consumed = cursor * CHUNK_FRAMES
                        self.cursor = cursor
                        err_filt = 0.0
                        integral = 0.0
                        warmup_chunks = 0
                        high_drift_chunks = 0
                        if gate is not None:
                            gate.wait(timeout=0.15)
                        self.clock_state = (in_frames_consumed, time.monotonic())

                    status, chunk, info = self.buffer.read(cursor, expected_gen, timeout=0.05)

                    if status == "OK" and chunk is not None:
                        rate_trim = 1.0
                        ref = (
                            self._get_ref_state(self.device.index)
                            if self._get_ref_state is not None
                            else None
                        )
                        if ref is None:
                            last_ref_id = None
                            err_filt = 0.0
                            integral = 0.0
                            high_drift_chunks = 0
                        elif warmup_chunks >= 25:
                            ref_id, ref_frames, ref_time = ref
                            if ref_id != last_ref_id:
                                last_ref_id = ref_id
                                err_filt = 0.0
                                integral = 0.0
                                high_drift_chunks = 0
                            now = time.monotonic()
                            age = now - ref_time
                            if 0.0 <= age <= 0.25:
                                est_ref_frames = ref_frames + age * MASTER_SAMPLE_RATE
                                err_sec = (est_ref_frames - in_frames_consumed) / MASTER_SAMPLE_RATE
                                if abs(err_sec) >= 0.120:
                                    high_drift_chunks += 1
                                    if high_drift_chunks >= 40 and self._on_need_resync is not None:
                                        high_drift_chunks = 0
                                        self._on_need_resync()
                                else:
                                    high_drift_chunks = 0

                                if abs(err_sec) < 0.200:
                                    err_filt = 0.96 * err_filt + 0.04 * err_sec
                                    integral = max(
                                        -0.375,
                                        min(0.375, integral + err_filt * CHUNK_DURATION_SEC),
                                    )
                                    u = 0.15 * err_filt + 0.004 * integral
                                else:
                                    u = MAX_RATE_TRIM if err_sec > 0 else -MAX_RATE_TRIM
                                rate_trim = 1.0 + max(-MAX_RATE_TRIM, min(MAX_RATE_TRIM, u))
                                if now - last_sync_log >= 10.0:
                                    ppm = (rate_trim - 1.0) * 1_000_000.0
                                    print(
                                        f"[sync] '{self.device.name}' | "
                                        f"drift={err_filt * 1000.0:+.2f} ms | "
                                        f"trim={ppm:+.0f} ppm"
                                    )
                                    last_sync_log = now

                        out = resampler.process(chunk, rate_trim=rate_trim)
                        if out.shape[0] > 0:
                            gain = max(0.0, self.volume * self.get_master_volume())
                            out = np.clip(out * gain, -1.0, 1.0)
                            target_samples = int(round((float(self.delay_ms) / 1000.0) * out_rate))
                            delayed = delay_line.process(out, target_samples)
                            stream.write(np.ascontiguousarray(delayed, dtype=np.float32))
                        cursor += 1
                        in_frames_consumed += chunk.shape[0]
                        warmup_chunks += 1
                        self.cursor = cursor
                        self.clock_state = (in_frames_consumed, time.monotonic())
                    elif status == "TOO_OLD":
                        print(f"[audio] Device #{self.device.index} fell behind (re-anchoring)")
                        delay_line.clear()
                        resampler.reset()
                        cursor = max(info, self.buffer.latest_id())
                        in_frames_consumed = cursor * CHUNK_FRAMES
                        self.cursor = cursor
                        err_filt = 0.0
                        integral = 0.0
                        warmup_chunks = 0
                        high_drift_chunks = 0
                        self.clock_state = (in_frames_consumed, time.monotonic())
                        if self._on_need_resync is not None:
                            self._on_need_resync()
                    elif status == "RESET":
                        expected_gen = info
                        delay_line.clear()
                        resampler.reset()
                        cursor = max(0, self.buffer.latest_id())
                        in_frames_consumed = cursor * CHUNK_FRAMES
                        self.cursor = cursor
                        err_filt = 0.0
                        integral = 0.0
                        warmup_chunks = 0
                        high_drift_chunks = 0
                        self.clock_state = (in_frames_consumed, time.monotonic())
                    elif status == "EOF":
                        tail = delay_line.flush()
                        if tail.shape[0] > 0:
                            stream.write(np.ascontiguousarray(tail, dtype=np.float32))
                        break
        except sd.PortAudioError as exc:
            if not self._stopped():
                msg = str(exc)
                if "AUDCLNT_E_DEVICE_INVALIDATED" in msg or "-2004287484" in msg:
                    msg = "Device disconnected or switched audio mode (click Refresh to reconnect)"
                self.on_error(self.device.index, msg)
        except Exception as exc:  # noqa: BLE001
            if not self._stopped():
                self.on_error(self.device.index, str(exc))
        finally:
            if self._ready_event is not None:
                self._ready_event.set()