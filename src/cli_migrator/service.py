"""Orchestration: YT Music search and batch upload, never aborting on a per-track error."""
from __future__ import annotations

from typing import Callable, Iterator, Sequence

from .db import Database
from .matcher import Track, find_match
from .ytmusic_client import YTDuplicateError

Log = Callable[[str], None]


def batched(seq: Sequence, n: int) -> Iterator[Sequence]:
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def search_tracks(
    db: Database, yt, pid: str, statuses: Sequence[str], allow_video_audio: bool, log: Log
) -> None:
    rows = db.get_tracks(pid, statuses)
    if rows:
        log(f"  Searching {len(rows)} track(s) on YT Music...")
    for i, row in enumerate(rows, 1):
        order = row["track_order"]
        label = f"[{i}/{len(rows)}] #{order + 1} {', '.join(row['artists'])} - {row['track_name']}"
        track = Track(row["track_name"], row["artists"], row["album_name"], row["duration_ms"])
        try:
            m = find_match(yt, track, audio_only_from_video=allow_video_audio)
        except Exception as e:  # per-track error: record it and move on
            db.set_error(pid, order, f"search: {e}")
            log(f"  ! {label}  ERROR: {e}")
            continue
        if m:
            db.set_match(pid, order, "MATCHED", m.source, m.video_id)
            log(f"  ✓ {label}  ->  {m.title} ({m.source}, {m.score:.2f})")
        else:
            db.set_match(pid, order, "NOT_FOUND")
            log(f"  ✗ {label}  ->  NOT FOUND")


def push_playlist(
    db: Database, yt, pl: dict, batch_size: int, privacy: str, log: Log
) -> None:
    pid = pl["spotify_playlist_id"]
    tracks = db.get_tracks(pid, ["MATCHED"])
    if not tracks:
        return
    yt_id = pl["yt_playlist_id"]
    if yt_id is None:  # only create if it does not exist yet
        try:
            yt_id = yt.create_playlist(pl["name"], pl["description"], privacy)
        except Exception as e:
            log(f"  ! failed to create playlist '{pl['name']}': {e}")
            for t in tracks:
                db.set_error(pid, t["track_order"], f"create playlist: {e}")
            return
        db.set_yt_playlist(pid, yt_id)
        log(f"  YT Music playlist created: {yt_id}")

    # YT Music rejects a whole batch if any video is already in the playlist, so skip those.
    present = {t["yt_video_id"] for t in db.get_tracks(pid, ["ADDED"])}
    if pl["yt_playlist_id"] is not None:  # existing playlist: also trust what is really there
        try:
            present |= yt.playlist_video_ids(yt_id)
        except Exception as e:
            log(f"  ! could not read the YT Music playlist ({e}); using local state only")

    for n, chunk in enumerate(batched(tracks, batch_size), 1):
        todo, dupes = [], []
        for t in chunk:
            vid = t["yt_video_id"]
            if vid in present or any(vid == x["yt_video_id"] for x in todo):
                dupes.append(t)  # same video already in the playlist (e.g. repeated Spotify track)
            else:
                todo.append(t)
        if dupes:
            _mark_duplicates(db, pid, dupes)
            for t in dupes:
                log(f"  = #{t['track_order'] + 1} {t['track_name']}  (already in the playlist, skipped)")
        if not todo:
            continue
        log(f"  Adding batch {n} ({len(todo)} track(s)) to YT Music...")
        try:
            yt.add_videos(yt_id, [t["yt_video_id"] for t in todo])
            db.mark_added(pid, [t["track_order"] for t in todo])
            present.update(t["yt_video_id"] for t in todo)
            for t in todo:
                log(f"  + #{t['track_order'] + 1} {', '.join(t['artists'])} - {t['track_name']}")
        except Exception as batch_err:
            log(f"  ! batch failed ({batch_err}); retrying track by track")
            for t in todo:
                try:
                    yt.add_videos(yt_id, [t["yt_video_id"]])
                    db.mark_added(pid, [t["track_order"]])
                    present.add(t["yt_video_id"])
                    log(f"  + #{t['track_order'] + 1} {', '.join(t['artists'])} - {t['track_name']}")
                except YTDuplicateError:  # same song already there under another video ID
                    _mark_duplicates(db, pid, [t])
                    log(f"  = #{t['track_order'] + 1} {t['track_name']}  (same song already in the playlist)")
                except Exception as e:
                    db.set_error(pid, t["track_order"], f"add: {e}")
                    log(f"  ! #{t['track_order'] + 1} {t['track_name']}  ADD ERROR: {e}")


def _mark_duplicates(db: Database, pid: str, dupes: Sequence[dict]) -> None:
    db.mark_added(pid, [t["track_order"] for t in dupes])
    for t in dupes:
        db.set_error(pid, t["track_order"], "duplicate: song already in the YT Music playlist")


def process_playlist(
    db: Database, yt, pl: dict, *, retry_not_found: bool, allow_video_audio: bool,
    batch_size: int, privacy: str, log: Log,
) -> None:
    statuses = ["PENDING", "NOT_FOUND"] if retry_not_found else ["PENDING"]
    search_tracks(db, yt, pl["spotify_playlist_id"], statuses, allow_video_audio, log)
    push_playlist(db, yt, db.get_playlist(pl["spotify_playlist_id"]), batch_size, privacy, log)
