"""Provider-neutral track matching: normalization and scoring (pure functions)."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, Iterable

SONG_DURATION_TOLERANCE_S = 5.0
TITLE_MIN = 0.75
ARTIST_MIN = 0.70
SCORE_MIN = 0.75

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
class Candidate:
    """A search result from any destination, in a provider-neutral shape."""

    id: str
    title: str
    artists: list[str]
    seconds: float | None = None


@dataclass
class Match:
    track_id: str
    kind: str  # "SONG" | "VIDEO_AUDIO"
    score: float
    title: str


def score_song(track: Track, item: Candidate) -> float | None:
    """None = rejected. Otherwise a score in [0, 1]."""
    t = title_similarity(track.name, item.title)
    cand_artists = [normalize(a) for a in item.artists]
    a = max(
        (ratio(normalize(x), y) for x in track.artists for y in cand_artists), default=0.0
    )
    if t < TITLE_MIN or a < ARTIST_MIN:
        return None
    d_score = 0.5  # unknown duration: neutral
    cand_d, want_d = item.seconds, track.seconds
    if cand_d and want_d:
        diff = abs(cand_d - want_d)
        if diff > SONG_DURATION_TOLERANCE_S:
            return None
        d_score = 1 - diff / (SONG_DURATION_TOLERANCE_S * 2)
    score = 0.5 * t + 0.3 * a + 0.2 * d_score
    return score if score >= SCORE_MIN else None


Scorer = Callable[[Track, Candidate], "float | None"]


def best_match(
    track: Track, candidates: Iterable[Candidate], scorer: Scorer = score_song, kind: str = "SONG"
) -> Match | None:
    """Highest-scoring candidate accepted by the scorer."""
    best: Match | None = None
    for item in candidates:
        s = scorer(track, item)
        if s is not None and (best is None or s > best.score):
            best = Match(item.id, kind, s, item.title)
    return best
