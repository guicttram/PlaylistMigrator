"""Playlist filtering by name and/or ID (union)."""
from __future__ import annotations

from typing import Iterable, Sequence


def norm_name(value: str | None) -> str:
    return (value or "").strip().lower()


def select_playlists(
    playlists: Iterable[dict],
    names: Sequence[str] = (),
    ids: Sequence[str] = (),
    *,
    id_key: str = "spotify_playlist_id",
    name_key: str = "name",
) -> list[dict]:
    """No filters -> all playlists. With filters -> those matching ANY id OR name."""
    playlists = list(playlists)
    wanted_names = {norm_name(n) for n in names if n and n.strip()}
    wanted_ids = {i.strip() for i in ids if i and i.strip()}
    if not wanted_names and not wanted_ids:
        return playlists
    return [
        p
        for p in playlists
        if p[id_key] in wanted_ids or norm_name(p[name_key]) in wanted_names
    ]
