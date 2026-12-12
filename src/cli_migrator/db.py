"""DuckDB: idempotent schema, state-preserving upserts and control queries.

A source playlist is stored once and can be migrated to several destinations:
`tracks` holds what was read from the source, `targets` and `matches` hold the
state per destination. A track without a `matches` row is PENDING there.
"""
from __future__ import annotations

import json
import shutil
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, Sequence

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS playlists (
    source       VARCHAR NOT NULL,
    playlist_id  VARCHAR NOT NULL,
    name         VARCHAR NOT NULL,
    description  VARCHAR,
    exported_at  TIMESTAMP,
    created_at   TIMESTAMP DEFAULT current_timestamp,
    updated_at   TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (source, playlist_id)
);

CREATE TABLE IF NOT EXISTS tracks (
    source       VARCHAR NOT NULL,
    playlist_id  VARCHAR NOT NULL,
    track_order  INTEGER NOT NULL,
    track_id     VARCHAR,            -- NULL for local files
    track_name   VARCHAR NOT NULL,
    artists_json VARCHAR NOT NULL,   -- JSON array of names
    album_name   VARCHAR,
    duration_ms  INTEGER,
    isrc         VARCHAR,
    kind         VARCHAR,            -- source item type, when the source has several
    removed      BOOLEAN NOT NULL DEFAULT false,  -- gone from the source, kept because ADDED
    updated_at   TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (source, playlist_id, track_order)
);

CREATE TABLE IF NOT EXISTS targets (
    source           VARCHAR NOT NULL,
    playlist_id      VARCHAR NOT NULL,
    destination      VARCHAR NOT NULL,
    dest_playlist_id VARCHAR,
    migrated_at      TIMESTAMP,
    updated_at       TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (source, playlist_id, destination)
);

CREATE TABLE IF NOT EXISTS matches (
    source        VARCHAR NOT NULL,
    playlist_id   VARCHAR NOT NULL,
    track_order   INTEGER NOT NULL,
    destination   VARCHAR NOT NULL,
    dest_track_id VARCHAR,
    match_source  VARCHAR NOT NULL DEFAULT 'NONE'
        CHECK (match_source IN ('NONE', 'SONG', 'VIDEO_AUDIO')),
    status        VARCHAR NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'MATCHED', 'NOT_FOUND', 'ADDED', 'MANUAL')),
    error_message VARCHAR,
    updated_at    TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (source, playlist_id, track_order, destination)
);
"""

# Databases written before multi-provider support were always Spotify -> YT Music.
_CONVERT_LEGACY = (
    "CREATE TEMP TABLE legacy_playlists AS SELECT * FROM playlists",
    "CREATE TEMP TABLE legacy_tracks AS SELECT * FROM playlist_tracks",
    "DROP TABLE playlist_tracks",
    "DROP TABLE playlists",
    SCHEMA,
    """INSERT INTO playlists
       SELECT 'spotify', spotify_playlist_id, name, description, exported_at, created_at, updated_at
       FROM legacy_playlists""",
    """INSERT INTO tracks (source, playlist_id, track_order, track_id, track_name,
                           artists_json, album_name, duration_ms, updated_at)
       SELECT 'spotify', spotify_playlist_id, track_order, spotify_track_id, track_name,
              artists_json, album_name, duration_ms, updated_at
       FROM legacy_tracks""",
    """INSERT INTO targets
       SELECT 'spotify', spotify_playlist_id, 'ytmusic', yt_playlist_id, migrated_at, updated_at
       FROM legacy_playlists
       WHERE yt_playlist_id IS NOT NULL OR migrated_at IS NOT NULL""",
    """INSERT INTO matches
       SELECT 'spotify', spotify_playlist_id, track_order, 'ytmusic', yt_video_id,
              match_source, status, error_message, updated_at
       FROM legacy_tracks""",
    "DROP TABLE legacy_tracks",
    "DROP TABLE legacy_playlists",
)

# Same track at the same position => keep migration state.
# Different track at that position (playlist changed at the source) => back to PENDING.
_UPSERT_TRACK = """
INSERT INTO tracks
    (source, playlist_id, track_order, track_id, track_name,
     artists_json, album_name, duration_ms, isrc, kind)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (source, playlist_id, track_order) DO UPDATE SET
    track_id     = excluded.track_id,
    track_name   = excluded.track_name,
    artists_json = excluded.artists_json,
    album_name   = excluded.album_name,
    duration_ms  = excluded.duration_ms,
    isrc         = excluded.isrc,
    kind         = excluded.kind,
    removed      = false,
    updated_at   = now()
"""

# Tracks of one playlist as seen by one destination. Parameters: destination, source, playlist_id.
_TRACK_VIEW = """
SELECT t.*, m.dest_track_id, m.error_message,
       coalesce(m.match_source, 'NONE') AS match_source,
       coalesce(m.status, 'PENDING')    AS status
FROM tracks t
LEFT JOIN matches m
    ON m.source = t.source AND m.playlist_id = t.playlist_id
    AND m.track_order = t.track_order AND m.destination = ?
WHERE t.source = ? AND t.playlist_id = ?
    AND (NOT t.removed OR coalesce(m.status, 'PENDING') = 'ADDED')
"""

_PLAYLIST_VIEW = """
SELECT p.*, g.dest_playlist_id, g.migrated_at
FROM playlists p
LEFT JOIN targets g
    ON g.source = p.source AND g.playlist_id = p.playlist_id AND g.destination = ?
WHERE p.source = ?
"""


class Database:
    """The database seen through one route: a source app and a destination app."""

    def __init__(self, path: str | Path, source: str = "spotify", destination: str = "ytmusic"):
        self.source, self.destination = source, destination
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        if self._is_legacy():
            self._convert_legacy(path)
        self.con.execute(SCHEMA)

    def _is_legacy(self) -> bool:
        return bool(
            self.con.execute(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_name = 'playlists' AND column_name = 'spotify_playlist_id'"
            ).fetchone()[0]
        )

    def _convert_legacy(self, path: str | Path) -> None:
        """Backs the file up, then rewrites the old single-route tables in one transaction."""
        if str(path) != ":memory:":
            self.con.execute("CHECKPOINT")
            self.con.close()  # Windows cannot copy a file DuckDB holds open
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(path, f"{path}.{stamp}.bak")
            self.con = duckdb.connect(str(path))
        with self._transaction():
            for statement in _CONVERT_LEGACY:
                self.con.execute(statement)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self.con.execute("BEGIN")
        try:
            yield
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self.con.close()

    def _rows(self, sql: str, params: Sequence = ()) -> list[dict]:
        cur = self.con.execute(sql, list(params))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    # ---------------------------------------------------------------- export
    def upsert_playlist_with_tracks(self, playlist: dict, tracks: list[dict]) -> None:
        """Atomic upsert. Never touches the migration state of unchanged tracks."""
        key = [self.source, playlist["id"]]
        with self._transaction():
            self.con.execute(
                """
                INSERT INTO playlists (source, playlist_id, name, description, exported_at)
                VALUES (?, ?, ?, ?, now())
                ON CONFLICT (source, playlist_id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    exported_at = now(),
                    updated_at = now()
                """,
                [*key, playlist["name"], playlist.get("description")],
            )
            old = {
                order: (track_id, name)
                for order, track_id, name in self.con.execute(
                    "SELECT track_order, track_id, track_name FROM tracks"
                    " WHERE source = ? AND playlist_id = ?",
                    key,
                ).fetchall()
            }
            for order, t in enumerate(tracks):
                if order in old and old[order] != (t.get("id"), t["name"]):
                    self.con.execute(
                        "DELETE FROM matches WHERE source = ? AND playlist_id = ?"
                        " AND track_order = ?",
                        [*key, order],
                    )
                self.con.execute(
                    _UPSERT_TRACK,
                    [
                        *key,
                        order,
                        t.get("id"),
                        t["name"],
                        json.dumps(t.get("artists", []), ensure_ascii=False),
                        t.get("album"),
                        t.get("duration_ms"),
                        t.get("isrc"),
                        t.get("kind"),
                    ],
                )
            self._drop_tail(key, len(tracks))

    def _drop_tail(self, key: list, length: int) -> None:
        """Tracks removed from the end of the source playlist (ADDED ones are kept)."""
        params = [*key, length]
        self.con.execute(
            "DELETE FROM matches WHERE source = ? AND playlist_id = ? AND track_order >= ?"
            " AND status <> 'ADDED'",
            params,
        )
        self.con.execute(
            "DELETE FROM tracks t WHERE source = ? AND playlist_id = ? AND track_order >= ?"
            " AND NOT EXISTS (SELECT 1 FROM matches m WHERE m.source = t.source"
            " AND m.playlist_id = t.playlist_id AND m.track_order = t.track_order)",
            params,
        )
        self.con.execute(
            "UPDATE tracks SET removed = true"
            " WHERE source = ? AND playlist_id = ? AND track_order >= ?",
            params,
        )

    def reprocess(self, pid: str) -> int:
        """Reopens MATCHED/NOT_FOUND as PENDING. ADDED tracks are never touched."""
        where = (
            "WHERE source = ? AND playlist_id = ? AND destination = ?"
            " AND status IN ('MATCHED', 'NOT_FOUND')"
        )
        params = [self.source, pid, self.destination]
        n = self.con.execute(f"SELECT count(*) FROM matches {where}", params).fetchone()[0]
        self.con.execute(f"DELETE FROM matches {where}", params)
        return n

    # ----------------------------------------------------------------- reads
    def list_playlists(self) -> list[dict]:
        return self._rows(f"{_PLAYLIST_VIEW} ORDER BY p.name", [self.destination, self.source])

    def get_playlist(self, pid: str) -> dict:
        sql = f"{_PLAYLIST_VIEW} AND p.playlist_id = ?"
        return self._rows(sql, [self.destination, self.source, pid])[0]

    def get_tracks(self, pid: str, statuses: Iterable[str]) -> list[dict]:
        statuses = list(statuses)
        marks = ",".join("?" * len(statuses))
        rows = self._rows(
            f"SELECT * FROM ({_TRACK_VIEW}) WHERE status IN ({marks}) ORDER BY track_order",
            [self.destination, self.source, pid, *statuses],
        )
        for r in rows:
            r["artists"] = json.loads(r["artists_json"])
        return rows

    def summary(self, pid: str | None = None) -> list[dict]:
        where, params = ("AND p.playlist_id = ?", [pid]) if pid else ("", [])
        return self._rows(
            f"""
            SELECT p.playlist_id, p.name, g.dest_playlist_id,
                   count(t.track_order)                                   AS total,
                   count(*) FILTER (WHERE m.match_source = 'SONG')        AS song,
                   count(*) FILTER (WHERE m.match_source = 'VIDEO_AUDIO') AS video_audio,
                   count(*) FILTER (WHERE m.status = 'ADDED')             AS added,
                   count(*) FILTER (WHERE m.status = 'NOT_FOUND')         AS not_found,
                   count(t.track_order) FILTER (WHERE coalesce(m.status, 'PENDING') = 'PENDING')
                                                                          AS pending,
                   count(*) FILTER (WHERE m.status = 'MANUAL')            AS manual
            FROM playlists p
            LEFT JOIN targets g
                ON g.source = p.source AND g.playlist_id = p.playlist_id AND g.destination = ?
            LEFT JOIN tracks t
                ON t.source = p.source AND t.playlist_id = p.playlist_id
                AND (NOT t.removed OR EXISTS (
                    SELECT 1 FROM matches a WHERE a.source = t.source
                    AND a.playlist_id = t.playlist_id AND a.track_order = t.track_order
                    AND a.destination = ? AND a.status = 'ADDED'))
            LEFT JOIN matches m
                ON m.source = t.source AND m.playlist_id = t.playlist_id
                AND m.track_order = t.track_order AND m.destination = ?
            WHERE p.source = ? {where}
            GROUP BY ALL ORDER BY p.name
            """,
            [self.destination, self.destination, self.destination, self.source, *params],
        )

    def known_track_ids(self) -> dict[str, str]:
        """Pairs from migrations in the opposite direction: ID here -> ID at the destination."""
        return dict(
            self.con.execute(
                "SELECT m.dest_track_id, t.track_id FROM matches m"
                " JOIN tracks t USING (source, playlist_id, track_order)"
                " WHERE m.source = ? AND m.destination = ? AND m.status IN ('MATCHED', 'ADDED')"
                " AND m.dest_track_id IS NOT NULL AND t.track_id IS NOT NULL",
                [self.destination, self.source],
            ).fetchall()
        )

    # ---------------------------------------------------------------- writes
    def set_match(
        self, pid: str, order: int, status: str, source: str = "NONE",
        track_id: str | None = None, error: str | None = None,
    ) -> None:
        self.con.execute(
            """
            INSERT INTO matches (source, playlist_id, track_order, destination,
                                 status, match_source, dest_track_id, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, playlist_id, track_order, destination) DO UPDATE SET
                status = excluded.status,
                match_source = excluded.match_source,
                dest_track_id = excluded.dest_track_id,
                error_message = excluded.error_message,
                updated_at = now()
            """,
            [self.source, pid, order, self.destination, status, source, track_id, error],
        )

    def set_error(self, pid: str, order: int, message: str) -> None:
        """Records an error without changing status (the track stays eligible for retry)."""
        self.con.execute(
            """
            INSERT INTO matches (source, playlist_id, track_order, destination, error_message)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (source, playlist_id, track_order, destination) DO UPDATE SET
                error_message = excluded.error_message,
                updated_at = now()
            """,
            [self.source, pid, order, self.destination, message[:1000]],
        )

    def mark_added(self, pid: str, orders: Sequence[int]) -> None:
        marks = ",".join("?" * len(orders))
        self.con.execute(
            f"UPDATE matches SET status='ADDED', error_message=NULL, updated_at=now()"
            f" WHERE source=? AND playlist_id=? AND destination=? AND track_order IN ({marks})",
            [self.source, pid, self.destination, *orders],
        )
        self.con.execute(
            """
            INSERT INTO targets (source, playlist_id, destination, migrated_at)
            VALUES (?, ?, ?, now())
            ON CONFLICT (source, playlist_id, destination) DO UPDATE SET
                migrated_at = now(), updated_at = now()
            """,
            [self.source, pid, self.destination],
        )

    def set_dest_playlist(self, pid: str, dest_playlist_id: str) -> None:
        """Records the created playlist; an existing ID is never overwritten."""
        self.con.execute(
            """
            INSERT INTO targets (source, playlist_id, destination, dest_playlist_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (source, playlist_id, destination) DO UPDATE SET
                dest_playlist_id = coalesce(targets.dest_playlist_id, excluded.dest_playlist_id),
                updated_at = now()
            """,
            [self.source, pid, self.destination, dest_playlist_id],
        )
