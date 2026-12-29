from dataclasses import dataclass
import re
import sys
import threading
import time
from typing import Any

import numpy as np
import sounddevice as sd

from audio.devices import AudioDevice
from config import MAX_DELAY_MS

CAL_SAMPLE_RATE = 48000
SWEEP_DURATION_SEC = 0.35
SWEEP_F0_HZ = 700.0
SWEEP_F1_HZ = 4200.0
SWEEP_AMPLITUDE = 0.45
BT_WAKE_SILENCE_SEC = 0.22
PRE_ROLL_SEC = 0.15
POST_ROLL_SEC = 1.25
MIN_SNR = 4.0
TRIALS_PER_DEVICE = 2

_HFP_TAGS = (
    "hands-free",
    "hfp",
    "ag audio",
    "headset",
    "bluetooth",
    "bt ",
    "airpods",
    "buds",
    "earbuds",
)


@dataclass
class InputDevice:
    index: int
    name: str
    hostapi: str
    max_input_channels: int
    default_samplerate: int
    is_default: bool
    is_handsfree: bool


def _preferred_hostapi_keywords() -> list[str]:
    if sys.platform == "win32":
        return ["wasapi"]
    if sys.platform == "darwin":
        return ["core audio"]
    return ["pipewire", "pulseaudio", "alsa"]


def _extract_hw_tag(name: str) -> str:
    """Extract parenthesized hardware name, e.g. 'Headphones (Rockerz 245)' -> 'rockerz 245'."""
    match = re.search(r"\(([^()]+)\)", name)
    return match.group(1).strip().lower() if match else name.strip().lower()


def _friendly_audio_error(exc: Exception) -> str:
    msg = str(exc)
    if "AUDCLNT_E_DEVICE_INVALIDATED" in msg or "-2004287484" in msg:
        return (
            "Device disconnected or switched to Headset mode. "
            "Make sure it is powered on, connected, and your laptop/USB mic is selected."
        )
    if "AUDCLNT_E_DEVICE_IN_USE" in msg:
        return "Device is in exclusive use by another app."
    return msg


def list_input_devices(prefer_best_hostapi: bool = True) -> list[InputDevice]:
    hostapis = sd.query_hostapis()
    raw_devices = sd.query_devices()

    try:
        default_in = int(sd.default.device[0])
    except (TypeError, IndexError, ValueError):
        default_in = -1

    all_inputs: list[InputDevice] = []
    for idx, dev in enumerate(raw_devices):
        max_in = int(dev.get("max_input_channels", 0))
        if max_in <= 0:
            continue
        api_idx = int(dev.get("hostapi", 0))
        api_info = hostapis[api_idx] if 0 <= api_idx < len(hostapis) else {}
        api_name = str(api_info.get("name", "Unknown"))
        api_default_in = int(api_info.get("default_input_device", -1))

        name = str(dev.get("name", f"Mic {idx}"))
        lower_name = name.lower()
        is_hfp = any(tag in lower_name for tag in _HFP_TAGS)

        all_inputs.append(
            InputDevice(
                index=idx,
                name=name,
                hostapi=api_name,
                max_input_channels=max_in,
                default_samplerate=int(round(dev.get("default_samplerate", 48000))),
                is_default=(idx == default_in or idx == api_default_in),
                is_handsfree=is_hfp,
            )
        )

    if not prefer_best_hostapi or not all_inputs:
        return all_inputs

    for keyword in _preferred_hostapi_keywords():
        matched = [d for d in all_inputs if keyword in d.hostapi.lower()]
        if matched:
            matched.sort(key=lambda d: (d.is_handsfree, not d.is_default, d.name.lower()))
            return matched

    all_inputs.sort(key=lambda d: (d.is_handsfree, not d.is_default, d.name.lower()))
    return all_inputs


def _find_fallback_output_index(dev: AudioDevice) -> tuple[int, int, int] | None:
    """Find a DirectSound/MME fallback endpoint with the same name if WASAPI invalidates."""
    hostapis = sd.query_hostapis()
    raw_devices = sd.query_devices()
    target_name = dev.name.strip().lower()
    fallback_order = ("directsound", "mme")

    for api_kw in fallback_order:
        for idx, raw in enumerate(raw_devices):
            if idx == dev.index or int(raw.get("max_output_channels", 0)) <= 0:
                continue
            api_idx = int(raw.get("hostapi", 0))
            api_name = hostapis[api_idx]["name"].lower() if 0 <= api_idx < len(hostapis) else ""
            if api_kw not in api_name:
                continue
            cand_name = str(raw.get("name", "")).strip().lower()
            if cand_name == target_name or target_name.startswith(cand_name) or cand_name.startswith(target_name):
                sr = int(round(raw.get("default_samplerate", 48000)))
                ch = min(2, max(1, int(raw.get("max_output_channels", 2))))
                return idx, sr, ch
    return None


def _make_log_chirp(sr: int) -> np.ndarray:
    n = int(round(sr * SWEEP_DURATION_SEC))
    t = np.arange(n, dtype=np.float64) / sr
    k = np.log(SWEEP_F1_HZ / SWEEP_F0_HZ) / SWEEP_DURATION_SEC
    phase = 2.0 * np.pi * SWEEP_F0_HZ * (np.exp(k * t) - 1.0) / k
    sig = np.sin(phase)
    fade = min(int(0.015 * sr), n // 4)
    if fade > 0:
        win = np.hanning(fade * 2)
        sig[:fade] *= win[:fade]
        sig[-fade:] *= win[fade:]
    return (sig * SWEEP_AMPLITUDE).astype(np.float32)


def _resample_1d(sig: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or sig.size == 0:
        return sig.astype(np.float32, copy=False)
    dst_len = int(round(sig.size * dst_rate / src_rate))
    if dst_len <= 0:
        return np.empty(0, dtype=np.float32)
    x_old = np.linspace(0.0, 1.0, sig.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False)
    return np.interp(x_new, x_old, sig).astype(np.float32)


def _pick_rate(device_index: int, channels: int, is_input: bool, native_rate: int) -> int:
    """Prefer the device's native WASAPI mix rate first to avoid AUDCLNT_E_DEVICE_INVALIDATED."""
    check_fn = sd.check_input_settings if is_input else sd.check_output_settings
    candidates = [r for r in (native_rate, CAL_SAMPLE_RATE, 44100) if r and r > 0]
    for rate in dict.fromkeys(candidates):
        try:
            check_fn(device=device_index, channels=channels, samplerate=rate, dtype="float32")
            return int(rate)
        except sd.PortAudioError:
            continue
    return int(native_rate or CAL_SAMPLE_RATE)


def _detect_sweep_delay(
    rec_48k: np.ndarray, ref_chirp_48k: np.ndarray, play_offset_ms: float
) -> tuple[float | None, float]:
    rec64 = rec_48k.astype(np.float64) - np.mean(rec_48k)
    ref64 = ref_chirp_48k.astype(np.float64) - np.mean(ref_chirp_48k)
    n_fft = 1 << int(np.ceil(np.log2(len(rec64) + len(ref64))))

    # Band-limit correlation to sweep range so room/fan/AC hum is rejected
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / CAL_SAMPLE_RATE)
    band = (freqs >= 550.0) & (freqs <= 4600.0)
    corr = np.fft.irfft(
        (np.fft.rfft(rec64, n_fft) * band) * np.conj(np.fft.rfft(ref64, n_fft) * band),
        n_fft,
    )

    lo = max(0, int(round(play_offset_ms * CAL_SAMPLE_RATE / 1000.0)))
    hi = min(
        len(rec64) - 1,
        int(round((play_offset_ms + MAX_DELAY_MS + 250.0) * CAL_SAMPLE_RATE / 1000.0)),
    )
    if hi <= lo:
        return None, 0.0

    window = np.abs(corr[lo:hi])
    peak_idx = int(np.argmax(window))
    peak_val = float(window[peak_idx])
    median_val = float(np.median(window)) + 1e-12
    snr = peak_val / median_val

    if snr < MIN_SNR:
        return None, snr

    detected_ms = ((lo + peak_idx) * 1000.0) / CAL_SAMPLE_RATE - play_offset_ms
    return max(0.0, detected_ms), snr


def _measure_device_trials(
    out_index: int,
    out_native_rate: int,
    out_channels: int,
    mic: InputDevice,
    ref_chirp_48k: np.ndarray,
) -> tuple[list[float], float]:
    mic_rate = _pick_rate(mic.index, 1, is_input=True, native_rate=mic.default_samplerate)
    out_rate = _pick_rate(out_index, out_channels, is_input=False, native_rate=out_native_rate)

    out_chirp = _make_log_chirp(out_rate)
    out_stereo = np.repeat(out_chirp[:, None], out_channels, axis=1)
    wake_silence = np.zeros((int(round(out_rate * BT_WAKE_SILENCE_SEC)), out_channels), dtype=np.float32)

    samples_ms: list[float] = []
    best_snr = 0.0

    # Open OutputStream ONCE per device so Bluetooth A2DP stays awake and stable across trials
    with sd.OutputStream(
        device=out_index,
        samplerate=out_rate,
        channels=out_channels,
        dtype="float32",
    ) as out_stream:
        out_stream.write(wake_silence)
        time.sleep(0.10)

        for _ in range(TRIALS_PER_DEVICE):
            recorded_chunks: list[np.ndarray] = []
            rec_start_ts: list[float] = []
            rec_lock = threading.Lock()

            def in_callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
                if not rec_start_ts:
                    rec_start_ts.append(time.perf_counter())
                with rec_lock:
                    recorded_chunks.append(indata[:, 0].copy())

            with sd.InputStream(
                device=mic.index,
                samplerate=mic_rate,
                channels=1,
                dtype="float32",
                callback=in_callback,
            ):
                deadline = time.perf_counter() + 0.5
                while not rec_start_ts and time.perf_counter() < deadline:
                    time.sleep(0.005)
                time.sleep(PRE_ROLL_SEC)
                play_ts = time.perf_counter()
                out_stream.write(out_stereo)
                time.sleep(POST_ROLL_SEC)

            if recorded_chunks and rec_start_ts:
                with rec_lock:
                    raw_rec = np.concatenate(recorded_chunks)
                rec_48k = _resample_1d(raw_rec, mic_rate, CAL_SAMPLE_RATE)
                play_offset_ms = max(0.0, (play_ts - rec_start_ts[0]) * 1000.0)
                measured_ms, snr = _detect_sweep_delay(rec_48k, ref_chirp_48k, play_offset_ms)
                best_snr = max(best_snr, snr)
                if measured_ms is not None:
                    samples_ms.append(measured_ms)

            time.sleep(0.12)

    return samples_ms, best_snr


def calibrate_devices(devices: list[AudioDevice], mic: InputDevice) -> dict[str, Any]:
    # Guard against choosing a Bluetooth headset mic that belongs to one of the outputs
    mic_tag = _extract_hw_tag(mic.name)
    for dev in devices:
        dev_tag = _extract_hw_tag(dev.name)
        if dev_tag and (dev_tag in mic_tag or mic_tag in dev_tag):
            return {
                "ok": False,
                "error": (
                    f"Selected mic '{mic.name}' belongs to Bluetooth output '{dev.name}'. "
                    "Switch the Mic dropdown to your laptop or USB microphone first."
                ),
                "results": [],
            }

    ref_chirp_48k = _make_log_chirp(CAL_SAMPLE_RATE)
    results: list[dict[str, Any]] = []

    for dev in devices:
        out_ch = min(2, max(1, dev.max_output_channels))
        samples_ms: list[float] = []
        best_snr = 0.0
        last_err = ""

        # Attempt 1 & 2 on the selected device; if WASAPI invalidates, fall back to DirectSound/MME
        attempts: list[tuple[int, int, int]] = [
            (dev.index, dev.default_samplerate, out_ch),
            (dev.index, dev.default_samplerate, out_ch),
        ]
        fallback = _find_fallback_output_index(dev)
        if fallback is not None:
            attempts.append(fallback)

        for attempt_idx, (idx, sr, ch) in enumerate(attempts):
            if attempt_idx > 0:
                time.sleep(0.35)
            try:
                samples_ms, best_snr = _measure_device_trials(idx, sr, ch, mic, ref_chirp_48k)
                last_err = ""
                break
            except Exception as exc:  # noqa: BLE001
                last_err = _friendly_audio_error(exc)
                if "AUDCLNT_E_DEVICE_INVALIDATED" not in str(exc) and "-2004287484" not in str(exc):
                    break

        if samples_ms:
            raw_ms = float(np.median(samples_ms))
            results.append(
                {
                    "index": dev.index,
                    "name": dev.name,
                    "ok": True,
                    "raw_ms": round(raw_ms, 1),
                    "snr": round(best_snr, 1),
                }
            )
        else:
            results.append(
                {
                    "index": dev.index,
                    "name": dev.name,
                    "ok": False,
                    "snr": round(best_snr, 1),
                    "error": last_err or "No sweep detected (raise volume or move closer to mic)",
                }
            )

    ok_items = [r for r in results if r["ok"]]
    if len(ok_items) < 2:
        return {
            "ok": False,
            "error": "Could not detect sweeps from at least two outputs. Check that your laptop mic is selected, raise speaker/earbud volume, and hold earbuds near the mic.",
            "results": results,
        }

    max_raw = max(float(r["raw_ms"]) for r in ok_items)
    for item in ok_items:
        delay = max(0.0, min(float(MAX_DELAY_MS), max_raw - float(item["raw_ms"])))
        item["delay_ms"] = round(delay, 1)

    return {"ok": True, "results": results}