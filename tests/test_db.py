import duckdb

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
    db.set_dest_playlist("p1", "YT1")
    db.set_match("p1", 0, "MATCHED", "SONG", "vid")
    db.mark_added("p1", [0])
    db.upsert_playlist_with_tracks({**PL, "name": "Rock 2"}, TR)
    row = db.get_tracks("p1", ["ADDED"])[0]
    assert row["dest_track_id"] == "vid" and row["match_source"] == "SONG"
    assert db.get_playlist("p1")["dest_playlist_id"] == "YT1"
    assert db.get_playlist("p1")["name"] == "Rock 2"


def test_changed_track_resets_and_reprocess_keeps_added():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_match("p1", 0, "MATCHED", "SONG", "vid")
    db.set_match("p1", 1, "NOT_FOUND")
    changed = [{**TR[0], "id": "zzz", "name": "B"}, TR[1]]
    db.upsert_playlist_with_tracks(PL, changed)
    assert db.get_tracks("p1", ["PENDING"])[0]["dest_track_id"] is None
    assert db.reprocess("p1") == 1  # only the NOT_FOUND one


def test_set_dest_playlist_only_once():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_dest_playlist("p1", "A")
    db.set_dest_playlist("p1", "B")
    assert db.get_playlist("p1")["dest_playlist_id"] == "A"


def test_filters_union():
    pls = [{"playlist_id": "1", "name": " Rock "}, {"playlist_id": "2", "name": "Pop"},
           {"playlist_id": "3", "name": "Jazz"}]
    got = select_playlists(pls, ["rock"], ["2"])
    assert [p["playlist_id"] for p in got] == ["1", "2"]
    assert len(select_playlists(pls)) == 3


def test_each_destination_keeps_its_own_state(tmp_path):
    path = tmp_path / "t.duckdb"
    db = Database(path)
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_dest_playlist("p1", "YT1")
    db.set_match("p1", 0, "ADDED", "SONG", "vid")
    db.close()

    other = Database(path, destination="applemusic")
    assert other.get_playlist("p1")["dest_playlist_id"] is None
    assert [t["status"] for t in other.get_tracks("p1", ["PENDING", "ADDED"])] == ["PENDING"] * 2
    assert other.summary()[0]["pending"] == 2
    other.set_match("p1", 0, "MANUAL")
    assert other.summary()[0]["manual"] == 1
    other.close()

    db = Database(path)
    assert db.summary()[0]["added"] == 1
    assert Database(":memory:", source="ytmusic", destination="spotify").list_playlists() == []
    db.close()


def test_tracks_removed_at_the_source_are_dropped_unless_added():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(PL, TR)
    db.set_match("p1", 1, "ADDED", "SONG", "vid")
    db.upsert_playlist_with_tracks(PL, [])
    assert [t["track_order"] for t in db.get_tracks("p1", ["PENDING", "ADDED"])] == [1]
    assert db.summary()[0]["total"] == 1
    db.upsert_playlist_with_tracks(PL, TR)  # back again, unchanged: state is kept
    assert db.summary()[0]["total"] == 2 and db.summary()[0]["added"] == 1


LEGACY = """
CREATE TABLE playlists (spotify_playlist_id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL,
    description VARCHAR, yt_playlist_id VARCHAR, exported_at TIMESTAMP, migrated_at TIMESTAMP,
    created_at TIMESTAMP, updated_at TIMESTAMP);
CREATE TABLE playlist_tracks (spotify_playlist_id VARCHAR NOT NULL, track_order INTEGER NOT NULL,
    spotify_track_id VARCHAR, track_name VARCHAR NOT NULL, artists_json VARCHAR NOT NULL,
    album_name VARCHAR, duration_ms INTEGER, yt_video_id VARCHAR, match_source VARCHAR NOT NULL,
    status VARCHAR NOT NULL, error_message VARCHAR, migration_result VARCHAR, updated_at TIMESTAMP,
    PRIMARY KEY (spotify_playlist_id, track_order));
INSERT INTO playlists VALUES ('p1', 'Rock', 'd', 'YT1', now(), now(), now(), now());
INSERT INTO playlist_tracks VALUES
    ('p1', 0, 'a', 'A', '["X"]', 'Al', 1000, 'vid', 'SONG', 'ADDED', NULL, NULL, now()),
    ('p1', 1, 'b', 'B', '["Y"]', NULL, NULL, NULL, 'NONE', 'PENDING', 'search: boom', NULL, now());
"""


def test_legacy_database_is_backed_up_and_converted(tmp_path):
    path = tmp_path / "old.duckdb"
    con = duckdb.connect(str(path))
    con.execute(LEGACY)
    con.close()

    db = Database(path)
    assert db.get_playlist("p1")["dest_playlist_id"] == "YT1"
    added, pending = db.get_tracks("p1", ["ADDED", "PENDING"])
    assert (added["dest_track_id"], added["match_source"], added["artists"]) == ("vid", "SONG", ["X"])
    assert pending["error_message"] == "search: boom"
    db.close()
    Database(path).close()  # converting is a one-time step

    (backup,) = tmp_path.glob("old.duckdb.*.bak")
    con = duckdb.connect(str(backup), read_only=True)
    assert con.execute("SELECT count(*) FROM playlist_tracks").fetchone()[0] == 2
    con.close()
