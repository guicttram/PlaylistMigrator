from cli_migrator.db import Database
from cli_migrator.filters import select_playlists

PL = {"id": "p1", "name": "Rock", "description": "d"}
TR = [
    {"id": "a", "name": "A", "artists": ["X"], "album": "Al", "duration_ms": 1000},
    {"id": None, "name": "Local", "artists": [], "album": None, "duration_ms": None},
]


def test_export_is_idempotent_and_preserves_state():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_yt_playlist("p1", "YT1")
    db.set_match("p1", 0, "MATCHED", "SONG", "vid")
    db.mark_added("p1", [0])
    db.upsert_playlist_with_tracks({**PL, "name": "Rock 2"}, TR)
    row = db.get_tracks("p1", ["ADDED"])[0]
    assert row["yt_video_id"] == "vid" and row["match_source"] == "SONG"
    assert db.get_playlist("p1")["yt_playlist_id"] == "YT1"
    assert db.get_playlist("p1")["name"] == "Rock 2"


def test_changed_track_resets_and_reprocess_keeps_added():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_match("p1", 0, "MATCHED", "SONG", "vid")
    db.set_match("p1", 1, "NOT_FOUND")
    changed = [{**TR[0], "id": "zzz", "name": "B"}, TR[1]]
    db.upsert_playlist_with_tracks(PL, changed)
    assert db.get_tracks("p1", ["PENDING"])[0]["yt_video_id"] is None
    assert db.reprocess("p1") == 1  # only the NOT_FOUND one


def test_set_yt_playlist_only_once():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_yt_playlist("p1", "A")
    db.set_yt_playlist("p1", "B")
    assert db.get_playlist("p1")["yt_playlist_id"] == "A"


def test_filters_union():
    pls = [{"spotify_playlist_id": "1", "name": " Rock "}, {"spotify_playlist_id": "2", "name": "Pop"},
           {"spotify_playlist_id": "3", "name": "Jazz"}]
    got = select_playlists(pls, ["rock"], ["2"])
    assert [p["spotify_playlist_id"] for p in got] == ["1", "2"]
    assert len(select_playlists(pls)) == 3


def test_obsolete_migration_result_column_is_dropped(tmp_path):
    import duckdb
    path = tmp_path / "old.duckdb"
    Database(path).close()
    con = duckdb.connect(str(path))
    con.execute("ALTER TABLE playlist_tracks ADD COLUMN migration_result VARCHAR")
    con.close()
    db = Database(path)
    cols = [r[0] for r in db.con.execute("SELECT column_name FROM information_schema.columns WHERE table_name='playlist_tracks'").fetchall()]
    assert "migration_result" not in cols and "status" in cols
    db.close()
