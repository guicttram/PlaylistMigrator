"""Orchestration: destination search and batch upload, never aborting on a per-track error."""
from __future__ import annotations

from typing import Callable, Iterator, Sequence

from .db import Database
from .matching import Track
from .providers.base import Destination, DuplicateTrackError, RateLimitError

Log = Callable[[str], None]


def batched(seq: Sequence, n: int) -> Iterator[Sequence]:
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


Searchable = Callable[[dict], bool]


def search_tracks(
    db: Database, dest: Destination, pid: str, statuses: Sequence[str], log: Log,
    searchable: Searchable = lambda row: True,
) -> None:
    """Per track: reuse a pair from an earlier migration, else search, else leave it MANUAL."""
    rows = db.get_tracks(pid, statuses)
    if rows:
        log(f"  Searching {len(rows)} track(s) on {dest.label}...")
    known = db.known_track_ids()
    for i, row in enumerate(rows, 1):
        order = row["track_order"]
        label = f"[{i}/{len(rows)}] #{order + 1} {', '.join(row['artists'])} - {row['track_name']}"
        original = known.get(row["track_id"])
        if original:
            db.set_match(pid, order, "MATCHED", "SONG", original)
            log(f"  ✓ {label}  ->  original track from an earlier migration")
            continue
        if not searchable(row):
            db.set_match(pid, order, "MANUAL")
            log(f"  ? {label}  ->  MANUAL (video: add it by hand)")
            continue
        track = Track(row["track_name"], row["artists"], row["album_name"], row["duration_ms"])
        try:
            m = dest.find_match(track)
        except RateLimitError:
            raise  # every following call would fail too
        except Exception as e:  # per-track error: record it and move on
            db.set_error(pid, order, f"search: {e}")
            log(f"  ! {label}  ERROR: {e}")
            continue
        if m:
            db.set_match(pid, order, "MATCHED", m.kind, m.track_id)
            log(f"  ✓ {label}  ->  {m.title} ({m.kind}, {m.score:.2f})")
        else:
            db.set_match(pid, order, "NOT_FOUND")
            log(f"  ✗ {label}  ->  NOT FOUND")


def push_playlist(
    db: Database, dest: Destination, pl: dict, batch_size: int, privacy: str, log: Log
) -> None:
    pid = pl["playlist_id"]
    tracks = db.get_tracks(pid, ["MATCHED"])
    if not tracks:
        return
    dest_id = pl["dest_playlist_id"]
    if dest_id is None:  # only create if it does not exist yet
        try:
            dest_id = dest.create_playlist(pl["name"], pl["description"], privacy)
        except RateLimitError:
            raise
        except Exception as e:
            log(f"  ! failed to create playlist '{pl['name']}': {e}")
            for t in tracks:
                db.set_error(pid, t["track_order"], f"create playlist: {e}")
            return
        db.set_dest_playlist(pid, dest_id)
        log(f"  {dest.label} playlist created: {dest_id}")

    # A destination may reject a whole batch if any track is already in the playlist, so skip those.
    present = {t["dest_track_id"] for t in db.get_tracks(pid, ["ADDED"])}
    if pl["dest_playlist_id"] is not None:  # existing playlist: also trust what is really there
        try:
            present |= dest.playlist_track_ids(dest_id)
        except Exception as e:
            log(f"  ! could not read the {dest.label} playlist ({e}); using local state only")

    for n, chunk in enumerate(batched(tracks, batch_size), 1):
        todo, dupes = [], []
        for t in chunk:
            vid = t["dest_track_id"]
            if vid in present or any(vid == x["dest_track_id"] for x in todo):
                dupes.append(t)  # same ID already in the playlist (e.g. repeated source track)
            else:
                todo.append(t)
        if dupes:
            _mark_duplicates(db, dest, pid, dupes)
            for t in dupes:
                log(f"  = #{t['track_order'] + 1} {t['track_name']}  (already in the playlist, skipped)")
        if not todo:
            continue
        log(f"  Adding batch {n} ({len(todo)} track(s)) to {dest.label}...")
        try:
            dest.add_tracks(dest_id, [t["dest_track_id"] for t in todo])
            db.mark_added(pid, [t["track_order"] for t in todo])
            present.update(t["dest_track_id"] for t in todo)
            for t in todo:
                log(f"  + #{t['track_order'] + 1} {', '.join(t['artists'])} - {t['track_name']}")
        except RateLimitError:
            raise
        except Exception as batch_err:
            log(f"  ! batch failed ({batch_err}); retrying track by track")
            for t in todo:
                try:
                    dest.add_tracks(dest_id, [t["dest_track_id"]])
                    db.mark_added(pid, [t["track_order"]])
                    present.add(t["dest_track_id"])
                    log(f"  + #{t['track_order'] + 1} {', '.join(t['artists'])} - {t['track_name']}")
                except DuplicateTrackError:  # same song already there under another ID
                    _mark_duplicates(db, dest, pid, [t])
                    log(f"  = #{t['track_order'] + 1} {t['track_name']}  (same song already in the playlist)")
                except RateLimitError:
                    raise
                except Exception as e:
                    db.set_error(pid, t["track_order"], f"add: {e}")
                    log(f"  ! #{t['track_order'] + 1} {t['track_name']}  ADD ERROR: {e}")


def _mark_duplicates(db: Database, dest: Destination, pid: str, dupes: Sequence[dict]) -> None:
    db.mark_added(pid, [t["track_order"] for t in dupes])
    for t in dupes:
        db.set_error(pid, t["track_order"], f"duplicate: song already in the {dest.label} playlist")


def process_playlist(
    db: Database, dest: Destination, pl: dict, *, retry_not_found: bool,
    batch_size: int, privacy: str, log: Log, searchable: Searchable = lambda row: True,
) -> None:
    statuses = ["PENDING", "NOT_FOUND"] if retry_not_found else ["PENDING"]
    search_tracks(db, dest, pl["playlist_id"], statuses, log, searchable)
    push_playlist(db, dest, db.get_playlist(pl["playlist_id"]), batch_size, privacy, log)
