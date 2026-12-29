from dataclasses import dataclass
from ytmusicapi import YTMusic
from config import QUEUE_LIMIT, SEARCH_LIMIT


@dataclass
class Track:
    video_id: str
    title: str
    artists: str
    album: str
    duration: str
    duration_seconds: int


def _parse_duration(text: str | None) -> int:
    if not text:
        return 0
    parts = text.strip().split(":")
    try:
        total = 0
        for p in parts:
            total = total * 60 + int(p)
        return total
    except ValueError:
        return 0


def _extract_artists(item: dict) -> str:
    artists = item.get("artists") or []
    names = [a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name")]
    return ", ".join(names) if names else "Unknown Artist"


class YTMusicService:
    def __init__(self) -> None:
        # Unauthenticated mode works for public catalog search & radio queues
        self._client = YTMusic()

    def search_songs(self, query: str, limit: int = SEARCH_LIMIT) -> list[Track]:
        if not query.strip():
            return []
        results = self._client.search(query, filter="songs", limit=limit)
        tracks: list[Track] = []
        for item in results:
            video_id = item.get("videoId")
            if not video_id:
                continue
            album_obj = item.get("album")
            album_name = album_obj.get("name", "") if isinstance(album_obj, dict) else ""
            duration_str = item.get("duration") or ""
            duration_sec = item.get("duration_seconds")
            if not isinstance(duration_sec, int):
                duration_sec = _parse_duration(duration_str)

            tracks.append(
                Track(
                    video_id=video_id,
                    title=item.get("title") or "Untitled",
                    artists=_extract_artists(item),
                    album=album_name,
                    duration=duration_str or "--:--",
                    duration_seconds=duration_sec,
                )
            )
        return tracks

    def get_radio_queue(self, video_id: str, limit: int = QUEUE_LIMIT) -> list[Track]:
        data = self._client.get_watch_playlist(videoId=video_id, limit=limit)
        raw_tracks = data.get("tracks") or []
        queue: list[Track] = []
        for item in raw_tracks:
            vid = item.get("videoId")
            if not vid or vid == video_id:
                continue
            album_obj = item.get("album")
            album_name = album_obj.get("name", "") if isinstance(album_obj, dict) else ""
            duration_str = item.get("length") or item.get("duration") or ""
            queue.append(
                Track(
                    video_id=vid,
                    title=item.get("title") or "Untitled",
                    artists=_extract_artists(item),
                    album=album_name,
                    duration=duration_str or "--:--",
                    duration_seconds=_parse_duration(duration_str),
                )
            )
        return queue