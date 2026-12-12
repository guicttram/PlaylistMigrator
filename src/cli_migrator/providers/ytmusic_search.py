"""YT Music search strategy: songs, then album lookup, then optional video audio."""
from __future__ import annotations

import re
from typing import Protocol

from ..matching import (
    ARTIST_MIN,
    SCORE_MIN,
    TITLE_MIN,
    Candidate,
    Match,
    Track,
    best_match,
    clean_title,
    clean_track_name,
    normalize,
    ratio,
    title_similarity,
)

VIDEO_MAX_DURATION_DIFF_S = 15.0
ALBUM_TITLE_MIN = 0.85
ALBUM_CANDIDATES = 3

# Terms indicating a video that is not the track itself. Ignored when they already appear
# in the original title/album (e.g. a track really named "Live and Let Die").
BAD_TERMS = [
    r"full album", r"compilation", r"mix", r"remix", r"live", r"karaoke",
    r"reaction", r"tutorial", r"cover", r"playlist", r"nightcore", r"slowed",
    r"sped up", r"8d audio", r"\d+\s*(?:hours?|hrs?)", r"1 hour",
]
_BAD_RES = [(t, re.compile(rf"\b{t}\b", re.I)) for t in BAD_TERMS]
_AUDIO_BONUS = re.compile(r"\b(official audio|audio)\b", re.I)

class SearchBackend(Protocol):
    def search(self, query: str, filter: str, limit: int = 10) -> list[dict]: ...
    def get_album(self, browse_id: str) -> dict: ...


def duration_s(item: dict) -> float | None:
    if item.get("duration_seconds"):
        return float(item["duration_seconds"])
    d = item.get("duration")
    if isinstance(d, str) and re.fullmatch(r"(\d+:)?\d{1,2}:\d{2}", d):
        secs = 0
        for part in d.split(":"):
            secs = secs * 60 + int(part)
        return float(secs)
    return None


def _artist_names(item: dict) -> list[str]:
    return [a["name"] for a in item.get("artists") or [] if a and a.get("name")]


def to_candidate(item: dict) -> Candidate | None:
    """Converts a ytmusicapi result; None when it has no playable video ID."""
    if not item.get("videoId"):
        return None
    return Candidate(item["videoId"], item.get("title") or "", _artist_names(item), duration_s(item))


def _candidates(results: list[dict] | None) -> list[Candidate]:
    return [c for c in map(to_candidate, results or []) if c]


def _contains(hay: str, needle: str) -> bool:
    return bool(needle) and f" {needle} " in f" {hay} "


def score_video(track: Track, item: Candidate) -> float | None:
    raw_title = item.title
    original = f"{track.name} {track.album or ''}"
    for _, rx in _BAD_RES:
        if rx.search(raw_title) and not rx.search(original):
            return None
    cand_d, want_d = item.seconds, track.seconds
    d_score = 0.5
    if cand_d and want_d:
        diff = abs(cand_d - want_d)
        if diff > VIDEO_MAX_DURATION_DIFF_S:
            return None
        d_score = 1 - diff / (VIDEO_MAX_DURATION_DIFF_S * 2)
    elif cand_d and cand_d > 12 * 60:  # no reference duration: never accept very long videos
        return None

    title_n, cand_n = clean_track_name(track.name), clean_title(raw_title)
    t = 1.0 if _contains(cand_n, title_n) else title_similarity(track.name, raw_title)
    channel = normalize(re.sub(r"\s*-\s*topic$", "", " ".join(item.artists), flags=re.I))
    a = 0.0
    for art in track.artists:
        an = normalize(art)
        if _contains(channel, an) or _contains(cand_n, an) or (an and an in channel):
            a = 1.0
            break
        a = max(a, ratio(an, channel))
    if t < TITLE_MIN or a < ARTIST_MIN:
        return None
    is_topic = "topic" in " ".join(item.artists).lower()
    bonus = 1.0 if (is_topic or _AUDIO_BONUS.search(raw_title)) else 0.0
    score = 0.45 * t + 0.25 * a + 0.2 * d_score + 0.1 * bonus
    return score if score >= SCORE_MIN else None


def _album_matches(track: Track, album: dict) -> bool:
    if not track.album:
        return False
    want, got = normalize(track.album), normalize(album.get("title"))
    title_sim = max(ratio(want, got), ratio(clean_title(track.album), clean_title(album.get("title"))))
    if title_sim < ALBUM_TITLE_MIN:
        return False
    album_artists = [normalize(a) for a in _artist_names(album)]
    if not album_artists:
        return True
    return any(ratio(normalize(x), y) >= ARTIST_MIN for x in track.artists for y in album_artists)


def find_in_album(yt: SearchBackend, track: Track) -> Match | None:
    """Album lookup: YT Music search often misses a track that its album page lists."""
    if not track.album:
        return None
    query = f"{track.artists[0] if track.artists else ''} {track.album}".strip()
    albums = [
        a for a in yt.search(query, filter="albums", limit=10) if a.get("browseId") and _album_matches(track, a)
    ]
    best: Match | None = None
    for album in albums[:ALBUM_CANDIDATES]:
        album_artists = _artist_names(album)
        tracks = [
            {**t, "artists": t.get("artists") or [{"name": n} for n in album_artists]}
            for t in yt.get_album(album["browseId"]).get("tracks") or []
        ]
        found = best_match(track, _candidates(tracks))
        if found and (best is None or found.score > best.score):
            best = found
    return best


def find_match(
    yt: SearchBackend, track: Track, *, audio_only_from_video: bool = False
) -> Match | None:
    """Step 1: filter='songs' with each query variant of Track.queries. Step 2: album lookup.
    Step 3 (only if enabled): filter='videos'."""
    for q in track.queries:
        m = best_match(track, _candidates(yt.search(q, filter="songs", limit=10)))
        if m:
            return m
    m = find_in_album(yt, track)
    if m or not audio_only_from_video:
        return m
    videos = _candidates(yt.search(track.query, filter="videos", limit=10))
    return best_match(track, videos, score_video, "VIDEO_AUDIO")
