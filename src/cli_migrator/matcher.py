"""Matching Spotify tracks against YouTube Music results (pure functions + orchestration)."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Protocol

SONG_DURATION_TOLERANCE_S = 5.0
VIDEO_MAX_DURATION_DIFF_S = 15.0
TITLE_MIN = 0.75
ARTIST_MIN = 0.70
SCORE_MIN = 0.75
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

_BRACKETS = re.compile(r"[\(\[\{].*?[\)\]\}]")
_FEAT = re.compile(r"\b(feat|ft|featuring)\b\.?.*$", re.I)
_SUFFIX = re.compile(
    r"\s-\s(?:\d{4}\s)?(?:remaster|mono|stereo|radio edit|single|deluxe|bonus|version).*$", re.I
)


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize(s: str | None) -> str:
    """Lowercase, no accents, no special characters, words joined by a single space.
    Apostrophes are dropped (don't -> dont); any other symbol separates words."""
    s = strip_accents((s or "").lower())
    s = re.sub(r"['\u2019`]", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def clean_title(s: str | None) -> str:
    s = _BRACKETS.sub(" ", s or "")
    s = _SUFFIX.sub("", s)
    s = _FEAT.sub("", s)
    return normalize(s)


def clean_track_name(s: str | None) -> str:
    """Spotify titles carry ' - Ao Vivo' / ' - From "X" Soundtrack' / ' - 50th Anniversary' tails
    that YT Music titles lack, so drop everything after the first ' - ' (Spotify side only)."""
    s = s or ""
    head = s.split(" - ", 1)[0]
    return clean_title(head if clean_title(head) else s)


def title_similarity(spotify_name: str | None, candidate_title: str | None) -> float:
    """Name-part similarity on normalized word strings.

    Compares the full normalized words and the cleaned ones (brackets, feat., ' - suffix'
    removed) on both sides, and takes the best pairing. Identical word strings score 1.0."""
    a_variants = {normalize(spotify_name), clean_track_name(spotify_name)} - {""}
    b_variants = {normalize(candidate_title), clean_title(candidate_title)} - {""}
    if a_variants & b_variants:
        return 1.0
    return max((ratio(a, b) for a in a_variants for b in b_variants), default=0.0)


def ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def _contains(hay: str, needle: str) -> bool:
    return bool(needle) and f" {needle} " in f" {hay} "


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


@dataclass
class Track:
    name: str
    artists: list[str]
    album: str | None = None
    duration_ms: int | None = None

    @property
    def seconds(self) -> float | None:
        return self.duration_ms / 1000 if self.duration_ms else None

    @property
    def query(self) -> str:
        return " ".join([self.artists[0] if self.artists else "", self.title_words]).strip()

    @property
    def queries(self) -> list[str]:
        """Song-search variants, best first. YT Music ranks differently per phrasing, so a
        miss on one variant is retried with the others: artist + name words, name words only,
        and the raw Spotify text."""
        raw = " ".join([self.artists[0] if self.artists else "", self.name]).strip()
        out: list[str] = []
        for q in (self.query, self.title_words if self.artists else "", raw):
            if q and q not in out:
                out.append(q)
        return out

    @property
    def title_words(self) -> str:
        """Track name as plain words: no special characters, single spaces."""
        return normalize(self.name) or self.name


@dataclass
class Match:
    video_id: str
    source: str  # "SONG" | "VIDEO_AUDIO"
    score: float
    title: str


def _artist_names(item: dict) -> list[str]:
    return [a["name"] for a in item.get("artists") or [] if a and a.get("name")]


def score_song(track: Track, item: dict) -> float | None:
    """None = rejected. Otherwise a score in [0, 1]."""
    if not item.get("videoId"):
        return None
    t = title_similarity(track.name, item.get("title"))
    cand_artists = [normalize(a) for a in _artist_names(item)]
    a = max(
        (ratio(normalize(x), y) for x in track.artists for y in cand_artists), default=0.0
    )
    if t < TITLE_MIN or a < ARTIST_MIN:
        return None
    d_score = 0.5  # unknown duration: neutral
    cand_d, want_d = duration_s(item), track.seconds
    if cand_d and want_d:
        diff = abs(cand_d - want_d)
        if diff > SONG_DURATION_TOLERANCE_S:
            return None
        d_score = 1 - diff / (SONG_DURATION_TOLERANCE_S * 2)
    score = 0.5 * t + 0.3 * a + 0.2 * d_score
    return score if score >= SCORE_MIN else None


def score_video(track: Track, item: dict) -> float | None:
    if not item.get("videoId"):
        return None
    raw_title = item.get("title") or ""
    original = f"{track.name} {track.album or ''}"
    for _, rx in _BAD_RES:
        if rx.search(raw_title) and not rx.search(original):
            return None
    cand_d, want_d = duration_s(item), track.seconds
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
    channel = normalize(re.sub(r"\s*-\s*topic$", "", " ".join(_artist_names(item)), flags=re.I))
    a = 0.0
    for art in track.artists:
        an = normalize(art)
        if _contains(channel, an) or _contains(cand_n, an) or (an and an in channel):
            a = 1.0
            break
        a = max(a, ratio(an, channel))
    if t < TITLE_MIN or a < ARTIST_MIN:
        return None
    is_topic = "topic" in " ".join(_artist_names(item)).lower()
    bonus = 1.0 if (is_topic or _AUDIO_BONUS.search(raw_title)) else 0.0
    score = 0.45 * t + 0.25 * a + 0.2 * d_score + 0.1 * bonus
    return score if score >= SCORE_MIN else None


class SearchBackend(Protocol):
    def search(self, query: str, filter: str, limit: int = 10) -> list[dict]: ...
    def get_album(self, browse_id: str) -> dict: ...


def _best(track: Track, results: list[dict], scorer, source: str) -> Match | None:
    best: Match | None = None
    for item in results or []:
        s = scorer(track, item)
        if s is not None and (best is None or s > best.score):
            best = Match(item["videoId"], source, s, item.get("title", ""))
    return best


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
        found = _best(track, tracks, score_song, "SONG")
        if found and (best is None or found.score > best.score):
            best = found
    return best


def find_match(
    yt: SearchBackend, track: Track, *, audio_only_from_video: bool = False
) -> Match | None:
    """Step 1: filter='songs' with each query variant of Track.queries. Step 2: album lookup.
    Step 3 (only if enabled): filter='videos'."""
    for q in track.queries:
        m = _best(track, yt.search(q, filter="songs", limit=10), score_song, "SONG")
        if m:
            return m
    m = find_in_album(yt, track)
    if m or not audio_only_from_video:
        return m
    return _best(track, yt.search(track.query, filter="videos", limit=10), score_video, "VIDEO_AUDIO")
