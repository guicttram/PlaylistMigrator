"""DuckDB: idempotent schema, state-preserving upserts and control queries."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Sequence

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS playlists (
    spotify_playlist_id VARCHAR PRIMARY KEY,
    name                VARCHAR NOT NULL,
    description         VARCHAR,
    yt_playlist_id      VARCHAR,
    exported_at         TIMESTAMP,
    migrated_at         TIMESTAMP,
    created_at          TIMESTAMP DEFAULT current_timestamp,
    updated_at          TIMESTAMP DEFAULT current_timestamp
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    spotify_playlist_id VARCHAR NOT NULL,
    track_order         INTEGER NOT NULL,
    spotify_track_id    VARCHAR,            -- NULL for local files
    track_name          VARCHAR NOT NULL,
    artists_json        VARCHAR NOT NULL,   -- JSON array of names
    album_name          VARCHAR,
    duration_ms         INTEGER,
    yt_video_id         VARCHAR,
    match_source        VARCHAR NOT NULL DEFAULT 'NONE'
        CHECK (match_source IN ('NONE', 'SONG', 'VIDEO_AUDIO')),
    status              VARCHAR NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'MATCHED', 'NOT_FOUND', 'ADDED')),
    error_message       VARCHAR,
    updated_at          TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (spotify_playlist_id, track_order)
);
"""

# Same track at the same position => keep migration state.
# Different track at that position (playlist changed on Spotify) => back to PENDING.
_SAME = (
    "(playlist_tracks.spotify_track_id IS NOT DISTINCT FROM excluded.spotify_track_id"
    " AND playlist_tracks.track_name = excluded.track_name)"
)
_UPSERT_TRACK = f"""
INSERT INTO playlist_tracks
    (spotify_playlist_id, track_order, spotify_track_id, track_name,
     artists_json, album_name, duration_ms)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (spotify_playlist_id, track_order) DO UPDATE SET
    yt_video_id   = CASE WHEN {_SAME} THEN playlist_tracks.yt_video_id END,
    match_source  = CASE WHEN {_SAME} THEN playlist_tracks.match_source ELSE 'NONE' END,
    status        = CASE WHEN {_SAME} THEN playlist_tracks.status ELSE 'PENDING' END,
    error_message = CASE WHEN {_SAME} THEN playlist_tracks.error_message END,
    spotify_track_id = excluded.spotify_track_id,
    track_name    = excluded.track_name,
    artists_json  = excluded.artists_json,
    album_name    = excluded.album_name,
    duration_ms   = excluded.duration_ms,
    updated_at    = now()
"""


class Database:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.con.execute(SCHEMA)
        self._upgrade()

    def _upgrade(self) -> None:
        """Idempotent upgrades for databases created by older versions."""
        # migration_result existed briefly; `status` is the single source of truth
        self.con.execute("ALTER TABLE playlist_tracks DROP COLUMN IF EXISTS migration_result")

    def close(self) -> None:
        self.con.close()

    def _rows(self, sql: str, params: Sequence = ()) -> list[dict]:
        cur = self.con.execute(sql, list(params))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    # ---------------------------------------------------------------- export
    def upsert_playlist_with_tracks(self, playlist: dict, tracks: list[dict]) -> None:
        """Atomic upsert. Never touches yt_playlist_id/yt_video_id/match_source of unchanged tracks."""
        pid = playlist["id"]
        self.con.execute("BEGIN")
        try:
            self.con.execute(
                """
                INSERT INTO playlists (spotify_playlist_id, name, description, exported_at)
                VALUES (?, ?, ?, now())
                ON CONFLICT (spotify_playlist_id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    exported_at = now(),
                    updated_at = now()
                """,
                [pid, playlist["name"], playlist.get("description")],
            )
            for order, t in enumerate(tracks):
                self.con.execute(
                    _UPSERT_TRACK,
                    [
                        pid,
                        order,
                        t.get("id"),
                        t["name"],
                        json.dumps(t.get("artists", []), ensure_ascii=False),
                        t.get("album"),
                        t.get("duration_ms"),
                    ],
                )
            # tracks removed from the end of the playlist on Spotify (ADDED ones are kept)
            self.con.execute(
                "DELETE FROM playlist_tracks WHERE spotify_playlist_id = ?"
                " AND track_order >= ? AND status <> 'ADDED'",
                [pid, len(tracks)],
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def reprocess(self, pid: str) -> int:
        """Reopens MATCHED/NOT_FOUND as PENDING. ADDED tracks are never touched."""
        n = self.con.execute(
            "SELECT count(*) FROM playlist_tracks WHERE spotify_playlist_id = ?"
            " AND status IN ('MATCHED', 'NOT_FOUND')",
            [pid],
        ).fetchone()[0]
        self.con.execute(
            "UPDATE playlist_tracks SET status='PENDING', match_source='NONE',"
            " yt_video_id=NULL, error_message=NULL, updated_at=current_timestamp"
            " WHERE spotify_playlist_id = ? AND status IN ('MATCHED', 'NOT_FOUND')",
            [pid],
        )
        return n

    # ----------------------------------------------------------------- reads
    def list_playlists(self) -> list[dict]:
        return self._rows("SELECT * FROM playlists ORDER BY name")

    def get_tracks(self, pid: str, statuses: Iterable[str]) -> list[dict]:
        statuses = list(statuses)
        marks = ",".join("?" * len(statuses))
        rows = self._rows(
            f"SELECT * FROM playlist_tracks WHERE spotify_playlist_id = ?"
            f" AND status IN ({marks}) ORDER BY track_order",
            [pid, *statuses],
        )
        for r in rows:
            r["artists"] = json.loads(r["artists_json"])
        return rows

    def summary(self, pid: str | None = None) -> list[dict]:
        where, params = ("WHERE p.spotify_playlist_id = ?", [pid]) if pid else ("", [])
        return self._rows(
            f"""
            SELECT p.spotify_playlist_id, p.name, p.yt_playlist_id,
                   count(t.track_order)                                   AS total,
                   count(*) FILTER (WHERE t.match_source = 'SONG')        AS song,
                   count(*) FILTER (WHERE t.match_source = 'VIDEO_AUDIO') AS video_audio,
                   count(*) FILTER (WHERE t.status = 'ADDED')             AS added,
                   count(*) FILTER (WHERE t.status = 'NOT_FOUND')         AS not_found,
                   count(*) FILTER (WHERE t.status = 'PENDING')           AS pending
            FROM playlists p LEFT JOIN playlist_tracks t USING (spotify_playlist_id)
            {where}
            GROUP BY ALL ORDER BY p.name
            """,
            params,
        )

    # ---------------------------------------------------------------- writes
    def set_match(
        self, pid: str, order: int, status: str, source: str = "NONE",
        video_id: str | None = None, error: str | None = None,
    ) -> None:
        self.con.execute(
            "UPDATE playlist_tracks SET status=?, match_source=?, yt_video_id=?,"
            " error_message=?, updated_at=current_timestamp"
            " WHERE spotify_playlist_id=? AND track_order=?",
            [status, source, video_id, error, pid, order],
        )

    def set_error(self, pid: str, order: int, message: str) -> None:
        """Records an error without changing status (the track stays eligible for retry)."""
        self.con.execute(
            "UPDATE playlist_tracks SET error_message=?, updated_at=current_timestamp"
            " WHERE spotify_playlist_id=? AND track_order=?",
            [message[:1000], pid, order],
        )

    def mark_added(self, pid: str, orders: Sequence[int]) -> None:
        marks = ",".join("?" * len(orders))
        self.con.execute(
            f"UPDATE playlist_tracks SET status='ADDED', error_message=NULL,"
            f" updated_at=current_timestamp"
            f" WHERE spotify_playlist_id=? AND track_order IN ({marks})",
            [pid, *orders],
        )
        self.con.execute(
            "UPDATE playlists SET migrated_at=current_timestamp, updated_at=current_timestamp"
            " WHERE spotify_playlist_id=?",
            [pid],
        )

    def set_yt_playlist(self, pid: str, yt_playlist_id: str) -> None:
        self.con.execute(
            "UPDATE playlists SET yt_playlist_id=?, updated_at=current_timestamp"
            " WHERE spotify_playlist_id=? AND yt_playlist_id IS NULL",
            [yt_playlist_id, pid],
        )

    def get_playlist(self, pid: str) -> dict:
        return self._rows("SELECT * FROM playlists WHERE spotify_playlist_id=?", [pid])[0]
