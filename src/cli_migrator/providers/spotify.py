"""Playlist/track extraction via the official Spotify API (spotipy + OAuth)."""
from __future__ import annotations

from typing import Iterator

import spotipy
from spotipy.oauth2 import SpotifyOAuth

SCOPES = "playlist-read-private playlist-read-collaborative"
PAGE_PLAYLISTS = 50
PAGE_TRACKS = 100


def make_client() -> spotipy.Spotify:
    # Reads SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET / SPOTIPY_REDIRECT_URI from the environment.
    return spotipy.Spotify(
        auth_manager=SpotifyOAuth(scope=SCOPES, cache_path=".cache-spotify"),
        requests_timeout=20,
        retries=5,
    )


def iter_playlists(sp: spotipy.Spotify) -> Iterator[dict]:
    page = sp.current_user_playlists(limit=PAGE_PLAYLISTS)
    while page:
        for p in page.get("items") or []:
            if p and p.get("id"):
                yield {
                    "id": p["id"],
                    "name": p.get("name") or "",
                    "description": p.get("description") or None,
                    "tracks_total": ((p.get("tracks") or p.get("items") or {}).get("total")),
                }
        page = sp.next(page) if page.get("next") else None


def parse_entry(entry: dict | None) -> dict | None:
    """Converts a playlist item into a plain dict; None for invalid items/episodes."""
    if not entry:
        return None
    # Newer API versions may return the object under "item" instead of "track".
    t = entry.get("track") or entry.get("item")
    if not t or not t.get("name"):
        return None
    if t.get("type") not in (None, "track"):  # skip podcasts/episodes
        return None
    is_local = bool(entry.get("is_local") or t.get("is_local"))
    return {
        "id": None if is_local else t.get("id"),
        "name": t["name"],
        "artists": [a["name"] for a in t.get("artists") or [] if a and a.get("name")],
        "album": (t.get("album") or {}).get("name"),
        "duration_ms": t.get("duration_ms") or None,
        "isrc": (t.get("external_ids") or {}).get("isrc"),
        "is_local": is_local,
    }


def iter_tracks(sp: spotipy.Spotify, playlist_id: str) -> Iterator[dict]:
    page = sp.playlist_items(
        playlist_id, limit=PAGE_TRACKS, additional_types=("track",)
    )
    while page:
        for entry in page.get("items") or []:
            track = parse_entry(entry)
            if track:
                yield track
        page = sp.next(page) if page.get("next") else None


class SpotifySource:
    label = "Spotify"

    def __init__(self) -> None:
        self._sp = make_client()

    def iter_playlists(self) -> Iterator[dict]:
        return iter_playlists(self._sp)

    def iter_tracks(self, playlist_id: str) -> Iterator[dict]:
        return iter_tracks(self._sp, playlist_id)
