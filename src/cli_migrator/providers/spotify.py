"""Spotify as source and destination, via the official Web API (spotipy + OAuth)."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from typing import Iterator

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth, SpotifyOauthError

from ..matching import Candidate, Match, Track, best_match, normalize, ratio, score_song
from .base import RateLimitError

SCOPES = "playlist-read-private playlist-read-collaborative"
# asking for more than the cached token has makes spotipy open the browser to authorize again
WRITE_SCOPES = f"{SCOPES} playlist-modify-private playlist-modify-public"
SEARCH_LIMIT = 10  # API maximum
MAX_WAIT_S = 60
# words naming a different recording of a song
_OTHER_RECORDING = re.compile(
    r"\b(remix|mix|live|ao vivo|acoustic|acustico|karaoke|instrumental|demo|sped up|slowed|re recorded|rerecorded)\b"
)
PAGE_PLAYLISTS = 50
PAGE_TRACKS = 100


class _ReauthorizingOAuth(SpotifyOAuth):
    """Spotify expires refresh tokens after 6 months; spotipy would fail with invalid_grant.
    Treating that token as absent makes it open the browser to authorize again."""

    def validate_token(self, token_info):
        try:
            return super().validate_token(token_info)
        except SpotifyOauthError as e:
            if e.error != "invalid_grant":
                raise
            return None


def _auth(scope: str) -> SpotifyOAuth:
    # Reads SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET / SPOTIPY_REDIRECT_URI from the environment.
    return _ReauthorizingOAuth(scope=scope, cache_path=".cache-spotify")


def make_client() -> spotipy.Spotify:
    return spotipy.Spotify(
        auth_manager=_auth(SCOPES),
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

    @staticmethod
    def is_searchable(track: dict) -> bool:
        return True

    def __init__(self) -> None:
        self._sp = make_client()

    def iter_playlists(self) -> Iterator[dict]:
        return iter_playlists(self._sp)

    def iter_tracks(self, playlist_id: str) -> Iterator[dict]:
        return iter_tracks(self._sp, playlist_id)


def to_candidate(item: dict) -> Candidate:
    ms = item.get("duration_ms")
    return Candidate(
        item["id"],
        item.get("name") or "",
        [a["name"] for a in item.get("artists") or [] if a and a.get("name")],
        ms / 1000 if ms else None,
    )


def score_spotify(track: Track, item: Candidate) -> float | None:
    """score_song, also accepting titles such as 'Name - From "Film"' for plain 'Name'.

    Recordings the source did not ask for (live, re-recorded...) rank below the others."""
    wanted = set(_OTHER_RECORDING.findall(normalize(f"{track.name} {track.album or ''}")))
    unwanted = set(_OTHER_RECORDING.findall(normalize(item.title))) - wanted
    score = score_song(track, item)
    if score is None:
        head, sep, tail = item.title.partition(" - ")
        if not sep or _OTHER_RECORDING.search(normalize(tail)):
            return None
        score = score_song(track, replace(item, title=head))
        if score is None:
            return None
        score *= 0.99  # an exact title wins
    return score * 0.9 if unwanted else score


def search_queries(track: Track) -> list[str]:
    """Best first: field filters, then free text."""
    artist = track.artists[0] if track.artists else ""
    name = track.name.split(" - ", 1)[0].split(" (", 1)[0].strip() or track.name
    fielded = f"track:{name} artist:{artist}" if artist else f"track:{name}"
    return list(dict.fromkeys([fielded, *track.queries]))


class SpotifyDestination:
    label = "Spotify"

    def __init__(self, client: spotipy.Spotify | None = None):
        # a plain session: spotipy's own retries would sleep for any Retry-After, silently
        self._sp = client or spotipy.Spotify(
            auth_manager=_auth(WRITE_SCOPES),
            requests_session=requests.Session(),
            requests_timeout=20,
        )

    def _call(self, fn, *args, **kwargs):
        for attempt in range(3):
            try:
                return fn(*args, **kwargs)
            except spotipy.SpotifyException as e:
                if e.http_status != 429:
                    raise
                wait = int((e.headers or {}).get("Retry-After") or 0)
                if attempt == 2 or not 0 < wait <= MAX_WAIT_S:
                    hint = f"retry in {wait} s" if wait else "retry later"
                    raise RateLimitError(f"Spotify rate limit reached ({hint})") from e
                time.sleep(wait)

    def find_match(self, track: Track) -> Match | None:
        for query in search_queries(track):
            page = self._call(self._sp.search, q=query, type="track", limit=SEARCH_LIMIT)
            items = [i for i in page["tracks"]["items"] if i and i.get("id")]
            if track.album:  # among equal scores, prefer the release the source had
                want = normalize(track.album)
                items.sort(
                    key=lambda i: ratio(want, normalize((i.get("album") or {}).get("name"))),
                    reverse=True,
                )
            match = best_match(track, map(to_candidate, items), score_spotify)
            if match:
                return match
        return None

    def create_playlist(self, name: str, description: str | None, privacy: str) -> str:
        text = " ".join((description or "Migrated from YT Music").split())[:300]
        created = self._call(  # Spotify has no "unlisted": only PUBLIC is public
            self._sp.current_user_playlist_create,
            name, public=privacy == "PUBLIC", description=text,
        )
        return created["id"]

    def playlist_track_ids(self, playlist_id: str) -> set[str]:
        page = self._call(self._sp.playlist_items, playlist_id, limit=PAGE_TRACKS,
                          additional_types=("track",))
        ids: set[str] = set()
        while page:
            tracks = map(parse_entry, page.get("items") or [])
            ids |= {t["id"] for t in tracks if t and t["id"]}
            page = self._call(self._sp.next, page) if page.get("next") else None
        return ids

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> None:
        self._call(self._sp.playlist_add_items, playlist_id, track_ids)
