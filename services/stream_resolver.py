from dataclasses import dataclass
from yt_dlp import YoutubeDL


@dataclass
class StreamInfo:
    url: str
    http_headers: dict[str, str]
    is_hls: bool
    duration_seconds: int


def resolve_audio_stream(video_id: str) -> StreamInfo:
    """Resolve a YouTube Music videoId to a direct playable audio URL."""
    watch_url = f"https://music.youtube.com/watch?v={video_id}"
    ydl_opts = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extract_flat": False,
        "skip_download": True,
    }
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(watch_url, download=False)

    url = info.get("url")
    headers = dict(info.get("http_headers") or {})
    protocol = (info.get("protocol") or "").lower()

    if not url:
        # Fallback: pick highest-bitrate audio-only format
        formats = [
            f for f in (info.get("formats") or [])
            if f.get("url") and f.get("acodec") not in (None, "none")
        ]
        if not formats:
            raise RuntimeError(f"No playable audio format found for videoId={video_id}")
        audio_only = [f for f in formats if f.get("vcodec") in (None, "none")]
        pool = audio_only if audio_only else formats
        best = max(pool, key=lambda f: f.get("abr") or f.get("tbr") or 0)
        url = best["url"]
        headers = dict(best.get("http_headers") or headers)
        protocol = (best.get("protocol") or protocol).lower()

    is_hls = "m3u8" in protocol or ".m3u8" in url.lower()
    duration = int(info.get("duration") or 0)
    return StreamInfo(
        url=url,
        http_headers=headers,
        is_hls=is_hls,
        duration_seconds=duration,
    )