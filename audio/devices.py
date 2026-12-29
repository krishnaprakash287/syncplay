import sys
from dataclasses import dataclass
import sounddevice as sd


@dataclass
class AudioDevice:
    index: int
    name: str
    hostapi: str
    max_output_channels: int
    default_samplerate: int
    is_default: bool
    is_handsfree: bool


def _preferred_hostapi_keywords() -> list[str]:
    if sys.platform == "win32":
        return ["wasapi"]
    if sys.platform == "darwin":
        return ["core audio"]
    return ["pipewire", "pulseaudio", "alsa"]


def list_output_devices(prefer_best_hostapi: bool = True) -> list[AudioDevice]:
    hostapis = sd.query_hostapis()
    raw_devices = sd.query_devices()

    try:
        default_out = int(sd.default.device[1])
    except (TypeError, IndexError, ValueError):
        default_out = -1

    all_outputs: list[AudioDevice] = []
    for idx, dev in enumerate(raw_devices):
        max_out = int(dev.get("max_output_channels", 0))
        if max_out <= 0:
            continue
        api_idx = int(dev.get("hostapi", 0))
        api_info = hostapis[api_idx] if 0 <= api_idx < len(hostapis) else {}
        api_name = str(api_info.get("name", "Unknown"))
        api_default_out = int(api_info.get("default_output_device", -1))

        name = str(dev.get("name", f"Device {idx}"))
        lower_name = name.lower()
        is_hfp = any(tag in lower_name for tag in ("hands-free", "hfp", "ag audio"))

        all_outputs.append(
            AudioDevice(
                index=idx,
                name=name,
                hostapi=api_name,
                max_output_channels=max_out,
                default_samplerate=int(round(dev.get("default_samplerate", 48000))),
                is_default=(idx == default_out or idx == api_default_out),
                is_handsfree=is_hfp,
            )
        )

    if not prefer_best_hostapi or not all_outputs:
        return all_outputs

    for keyword in _preferred_hostapi_keywords():
        matched = [d for d in all_outputs if keyword in d.hostapi.lower()]
        if matched:
            matched.sort(key=lambda d: (not d.is_default, d.is_handsfree, d.name.lower()))
            return matched

    all_outputs.sort(key=lambda d: (not d.is_default, d.is_handsfree, d.name.lower()))
    return all_outputs


def refresh_audio_devices() -> None:
    """Re-initialize PortAudio to discover newly plugged-in Bluetooth/wired gear.
    IMPORTANT: Call only when NO audio streams are open.
    """
    sd._terminate()
    sd._initialize()