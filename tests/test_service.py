from cli_migrator.db import Database
from cli_migrator.service import process_playlist
from cli_migrator.providers.ytmusic import YTDuplicateError, YTMusicDestination


class FakeYT:
    def __init__(self):
        self.created, self.added, self.remote = 0, [], set()

    def search(self, query, filter, limit=10):
        if filter == "songs" and "found" in query.lower():
            return [{"videoId": "v1", "title": "Found", "artists": [{"name": "X"}], "duration_seconds": 1}]
        return []

    def create_playlist(self, *a):
        self.created += 1
        return "YT1"

    def playlist_video_ids(self, pid):
        return set(self.remote)

    def add_videos(self, pid, ids):
        self.added.append(list(ids))


def run(db, yt, pid, *, retry=False, log=lambda m: None):
    process_playlist(db, YTMusicDestination(yt), db.get_playlist(pid), retry_not_found=retry,
                     batch_size=50, privacy="PRIVATE", log=log)


def test_end_to_end():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(
        {"id": "p", "name": "P", "description": None},
        [{"id": "1", "name": "Found", "artists": ["X"], "album": None, "duration_ms": 1000},
         {"id": "2", "name": "Nope", "artists": ["Y"], "album": None, "duration_ms": 1000}],
    )
    yt = FakeYT()
    run(db, yt, "p")
    s = db.summary()[0]
    assert (s["added"], s["not_found"], s["song"]) == (1, 1, 1) and yt.created == 1
    run(db, yt, "p", retry=True)
    assert yt.created == 1 and yt.added == [["v1"]]  # nothing duplicated


def test_repeated_track_and_video_already_in_playlist_do_not_fail_the_batch():
    db = Database(":memory:")
    song = {"id": "1", "name": "Found", "artists": ["X"], "album": None, "duration_ms": 1000}
    db.upsert_playlist_with_tracks({"id": "p", "name": "P", "description": None}, [song, song])
    yt = FakeYT()
    run(db, yt, "p")
    assert yt.added == [["v1"]]  # sent once, in one call
    s = db.summary()[0]
    assert s["added"] == 2 and s["pending"] == 0

    # video already on YT Music from an interrupted earlier run (playlist exists remotely)
    db.upsert_playlist_with_tracks({"id": "q", "name": "Q", "description": None}, [song])
    db.set_dest_playlist("q", "YTQ")
    yt.remote = {"v1"}
    run(db, yt, "q")
    assert yt.added == [["v1"]]  # nothing new was sent
    assert db.summary("q")[0]["added"] == 1


def test_song_already_present_under_another_video_id_is_marked_added():
    class DupYT(FakeYT):
        def add_videos(self, pid, ids):
            if "v1" in ids:
                raise YTDuplicateError("track is already in the playlist")
            super().add_videos(pid, ids)

    db = Database(":memory:")
    db.upsert_playlist_with_tracks(
        {"id": "p", "name": "P", "description": None},
        [{"id": "1", "name": "Found", "artists": ["X"], "album": None, "duration_ms": 1000}],
    )
    run(db, DupYT(), "p")
    s = db.summary()[0]
    assert s["added"] == 1 and s["pending"] == 0


def test_progress_is_logged_per_track():
    db = Database(":memory:")
    db.upsert_playlist_with_tracks(
        {"id": "p", "name": "P", "description": None},
        [{"id": "1", "name": "Found", "artists": ["X"], "album": None, "duration_ms": 1000},
         {"id": "2", "name": "Nope", "artists": ["Y"], "album": None, "duration_ms": 1000}],
    )
    lines = []
    run(db, FakeYT(), "p", log=lines.append)
    text = "\n".join(lines)
    assert "[1/2]" in text and "X - Found" in text and "NOT FOUND" in text and "+ #1 X - Found" in text
