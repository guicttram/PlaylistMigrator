import pytest
import spotipy
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.oauth2 import SpotifyOauthError
from typer.testing import CliRunner

from cli_migrator.cli import _route, app
from cli_migrator.db import Database
from cli_migrator.matching import Track
from cli_migrator.providers.base import RateLimitError
from cli_migrator.providers.spotify import (
    SpotifyDestination,
    _ReauthorizingOAuth,
    score_spotify,
    to_candidate,
)
from cli_migrator.providers.ytmusic import OFFICIAL_SONG, YTMusicSource, parse_item
from cli_migrator.service import process_playlist


def spotify_item(name="Song", artist="X", ms=200_000, tid="sp1", album="Alb"):
    return {"id": tid, "name": name, "artists": [{"name": artist}], "duration_ms": ms,
            "album": {"name": album}}


class FakeSp:
    def __init__(self, items=()):
        self.items, self.queries, self.added, self.created = list(items), [], [], []

    def search(self, q, type, limit):
        assert type == "track" and limit <= 10
        self.queries.append(q)
        return {"tracks": {"items": self.items}}

    def current_user_playlist_create(self, name, public, description):
        self.created.append((name, public, description))
        return {"id": "SPL"}

    def playlist_add_items(self, playlist_id, ids):
        self.added.append(list(ids))


def yt_item(title, kind=OFFICIAL_SONG, vid="v1"):
    return {"videoId": vid, "title": title, "artists": [{"name": "X"}], "album": None,
            "duration_seconds": 200, "videoType": kind}


def run(db, dest, pid="p"):
    process_playlist(db, dest, db.get_playlist(pid), retry_not_found=False, batch_size=50,
                     privacy="PRIVATE", log=lambda m: None, searchable=YTMusicSource.is_searchable)


def yt_db(*items, path=":memory:"):
    db = Database(path, "ytmusic", "spotify")
    db.upsert_playlist_with_tracks({"id": "p", "name": "P", "description": "a\nb"},
                                   [parse_item(i) for i in items])
    return db


def test_parse_item_keeps_the_video_type():
    track = parse_item(yt_item("Song"))
    assert (track["id"], track["duration_ms"], track["kind"]) == ("v1", 200_000, OFFICIAL_SONG)
    assert parse_item({"title": None}) is None


def test_official_songs_are_migrated_and_videos_are_left_manual():
    db = yt_db(yt_item("Song"), yt_item("Fan video", "MUSIC_VIDEO_TYPE_UGC", "v2"),
               yt_item("Clip", "MUSIC_VIDEO_TYPE_OMV", "v3"), yt_item("Unknown", None, "v4"))
    sp = FakeSp([spotify_item()])
    run(db, SpotifyDestination(sp))
    s = db.summary()[0]
    assert (s["added"], s["manual"], s["pending"]) == (1, 3, 0)
    assert sp.added == [["sp1"]] and sp.created == [("P", False, "a b")]
    assert all("Fan video" not in q for q in sp.queries)


def test_earlier_migration_is_reused_without_searching(tmp_path):
    path = tmp_path / "t.duckdb"
    first = Database(path)  # Spotify -> YT Music, via the video fallback
    first.upsert_playlist_with_tracks(
        {"id": "o", "name": "O", "description": None},
        [{"id": "orig", "name": "Song", "artists": ["X"], "album": None, "duration_ms": 1}],
    )
    first.set_match("o", 0, "ADDED", "VIDEO_AUDIO", "v2")
    first.close()

    db = yt_db(yt_item("Fan video", "MUSIC_VIDEO_TYPE_UGC", "v2"), path=path)
    sp = FakeSp()
    run(db, SpotifyDestination(sp))
    assert sp.added == [["orig"]] and sp.queries == []
    db.close()


def test_suffixes_are_ignored_only_when_they_name_the_same_recording():
    track = Track("Hero", ["X"], None, 200_000)
    film = to_candidate(spotify_item('Hero - From "Footloose"'))
    exact = to_candidate(spotify_item("Hero"))
    assert 0 < score_spotify(track, film) < score_spotify(track, exact)
    for suffix in ("Live", "Ao Vivo", "Some Remix", "Acoustic"):
        assert score_spotify(track, to_candidate(spotify_item(f"Hero - {suffix}"))) is None


def test_a_recording_the_source_did_not_ask_for_ranks_lower():
    plain = to_candidate(spotify_item("Hero"))
    again = to_candidate(spotify_item("Hero (Re-Recorded)"))
    assert score_spotify(Track("Hero", ["X"], None, 200_000), again) < score_spotify(
        Track("Hero", ["X"], None, 200_000), plain)
    live = Track("Hero (Live)", ["X"], None, 200_000)
    assert score_spotify(live, to_candidate(spotify_item("Hero - Live"))) == pytest.approx(1.0, abs=0.01)


def test_rate_limit_stops_without_marking_tracks():
    class Limited(FakeSp):
        def search(self, q, type, limit):
            raise spotipy.SpotifyException(429, -1, "slow down", headers={"Retry-After": "3600"})

    db = yt_db(yt_item("Song"))
    with pytest.raises(RateLimitError, match="3600"):
        run(db, SpotifyDestination(Limited()))
    [track] = db.get_tracks("p", ["PENDING"])
    assert track["error_message"] is None


def test_expired_refresh_token_asks_for_a_new_authorization(monkeypatch):
    def refresh(self, token):
        raise SpotifyOauthError("expired", error=error)

    monkeypatch.setattr(spotipy.oauth2.SpotifyOAuth, "refresh_access_token", refresh)
    auth = _ReauthorizingOAuth(client_id="id", client_secret="secret", scope="a",
                               redirect_uri="http://127.0.0.1:8888/callback",
                               cache_handler=MemoryCacheHandler())
    token = {"scope": "a", "expires_at": 0, "refresh_token": "r"}
    error = "invalid_grant"
    assert auth.validate_token(token) is None
    error = "invalid_client"  # wrong credentials: authorizing again would not help
    with pytest.raises(SpotifyOauthError):
        auth.validate_token(token)


def test_route_defaults_and_validation():
    assert _route(None, None) == ("spotify", "ytmusic")
    assert _route("ytmusic") == ("ytmusic", "spotify")
    assert _route(None, "spotify") == ("ytmusic", "spotify")
    result = CliRunner().invoke(app, ["status", "--from", "spotify", "--to", "spotify"])
    assert result.exit_code != 0


def test_missing_lists_manual_videos_with_a_link(tmp_path):
    path = tmp_path / "t.duckdb"
    db = yt_db(yt_item("Fan [video]", "MUSIC_VIDEO_TYPE_UGC", "vid123"), path=path)
    run(db, SpotifyDestination(FakeSp()))
    db.close()
    out = CliRunner().invoke(app, ["missing", "--db", str(path), "--to", "spotify"],
                             env={"COLUMNS": "200"}).output
    assert "MANUAL" in out and "watch?v=vid123" in out and "Fan [video]" in out
