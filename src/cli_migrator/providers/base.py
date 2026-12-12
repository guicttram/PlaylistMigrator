"""Interfaces every music app adapter implements."""
from __future__ import annotations

from typing import Iterator, Protocol

from ..matching import Match, Track


class DuplicateTrackError(RuntimeError):
    """The destination refused the add because the track is already in the playlist."""


class RateLimitError(RuntimeError):
    """The app asked to wait longer than is worth blocking for. Progress is kept."""


class Source(Protocol):
    """An app playlists are read from."""

    label: str  # human-readable app name, used in messages

    @staticmethod
    def is_searchable(track: dict) -> bool:
        """False for items whose metadata is too unreliable to match automatically."""
        ...

    def iter_playlists(self) -> Iterator[dict]:
        """Dicts with id, name, description and tracks_total."""
        ...

    def iter_tracks(self, playlist_id: str) -> Iterator[dict]:
        """Dicts with id (None for local files), name, artists, album, duration_ms and,
        optionally, isrc and kind."""
        ...


class Destination(Protocol):
    """An app playlists are written to."""

    label: str

    def find_match(self, track: Track) -> Match | None: ...

    def create_playlist(self, name: str, description: str | None, privacy: str) -> str: ...

    def playlist_track_ids(self, playlist_id: str) -> set[str]: ...

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> None:
        """Adds in one call. Raises DuplicateTrackError if a track is already there."""
        ...
