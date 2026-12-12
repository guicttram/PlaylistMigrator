"""Thin wrapper over ytmusicapi (search, playlist creation, batch add)."""
from __future__ import annotations

import json
import time
from pathlib import Path

from ytmusicapi import YTMusic

from ..matching import Match, Track
from .base import DuplicateTrackError
from .ytmusic_search import find_match


class YTError(RuntimeError):
    pass


class YTDuplicateError(YTError, DuplicateTrackError):
    """YT Music refused the add because the track is already in the playlist."""


class YTMusicClient:
    def __init__(self, auth_file: str | Path):
        path = Path(auth_file)
        if not path.exists():
            raise YTError(
                f"Auth file '{path}' not found. "
                "Generate it with `ytmusicapi browser` (see the README)."
            )
        self._yt = YTMusic(str(path))
        self._cache: dict[tuple, object] = {}  # tracks of one album share the same lookups

    @staticmethod
    def _retry(fn, *args, **kwargs):
        for attempt in range(3):
            try:
                return fn(*args, **kwargs)
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(1.5 * (attempt + 1))

    def search(self, query: str, filter: str, limit: int = 10) -> list[dict]:
        if filter == "albums":
            key = ("search", query, filter, limit)
            if key not in self._cache:
                self._cache[key] = self._retry(self._yt.search, query, filter=filter, limit=limit)
            return self._cache[key]
        results = self._retry(self._yt.search, query, filter=filter, limit=limit)
        if not results:  # YT Music occasionally answers with an empty list; try once more
            time.sleep(1.0)
            results = self._retry(self._yt.search, query, filter=filter, limit=limit)
        return results

    def get_album(self, browse_id: str) -> dict:
        key = ("album", browse_id)
        if key not in self._cache:
            self._cache[key] = self._retry(self._yt.get_album, browse_id)
        return self._cache[key]

    def create_playlist(self, title: str, description: str | None, privacy: str = "PRIVATE") -> str:
        res = self._yt.create_playlist(
            title, description or "Migrated from Spotify", privacy_status=privacy
        )
        if not isinstance(res, str):
            raise YTError(f"Failed to create playlist: {res}")
        return res

    def playlist_video_ids(self, playlist_id: str) -> set[str]:
        """All video IDs currently in a YT Music playlist."""
        data = self._retry(self._yt.get_playlist, playlist_id, limit=None)
        return {t["videoId"] for t in data.get("tracks") or [] if t.get("videoId")}

    def add_videos(self, playlist_id: str, video_ids: list[str]) -> None:
        res = self._yt.add_playlist_items(playlist_id, video_ids, duplicates=False)
        if isinstance(res, dict) and res.get("status") not in (None, "STATUS_SUCCEEDED"):
            # YT also treats other video IDs of the same song as duplicates; it says so in a toast
            if "already in the playlist" in json.dumps(res):
                raise YTDuplicateError("track is already in the playlist")
            raise YTError(f"add_playlist_items returned {res.get('status')}")


class YTMusicDestination:
    label = "YT Music"

    def __init__(self, client: YTMusicClient, *, allow_video_audio: bool = False):
        self._client = client
        self._allow_video_audio = allow_video_audio

    def find_match(self, track: Track) -> Match | None:
        return find_match(self._client, track, audio_only_from_video=self._allow_video_audio)

    def create_playlist(self, name: str, description: str | None, privacy: str) -> str:
        return self._client.create_playlist(name, description, privacy)

    def playlist_track_ids(self, playlist_id: str) -> set[str]:
        return self._client.playlist_video_ids(playlist_id)

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> None:
        self._client.add_videos(playlist_id, track_ids)
