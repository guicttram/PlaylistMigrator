"""CLI: playlists | export | migrate | retry-missing | status | missing."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .db import Database
from .filters import select_playlists

load_dotenv()
app = typer.Typer(no_args_is_help=True, help="Migrate Spotify playlists to YouTube Music.")
console = Console()

DbOpt = Annotated[
    Path,
    typer.Option("--db", envvar="MIGRATION_DB", help="DuckDB file."),
]
NamesOpt = Annotated[
    Optional[list[str]],
    typer.Option("--name", "--names", "-n", help="Playlist name (repeat the flag for several)."),
]
IdsOpt = Annotated[
    Optional[list[str]],
    typer.Option("--id", "--ids", "-i", help="Spotify playlist ID (repeat for several)."),
]
VideoOpt = Annotated[
    bool,
    typer.Option(
        "--allow-video-audio/--no-video-audio",
        help="Fall back to video audio (filter=videos) when there is no match in songs.",
    ),
]
BatchOpt = Annotated[int, typer.Option(min=1, max=100, help="Items per YT Music call.")]
PrivacyOpt = Annotated[str, typer.Option(help="PRIVATE, UNLISTED or PUBLIC.")]
DEFAULT_DB = "data/migration.duckdb"


def _db(path: Path | None) -> Database:
    return Database(path or DEFAULT_DB)


def _print_summary(rows: list[dict]) -> None:
    table = Table(title="Migration summary")
    table.add_column("Playlist")
    for col in ("Total", "SONG", "VIDEO_AUDIO", "ADDED", "NOT_FOUND", "PENDING"):
        table.add_column(col, justify="right")
    keys = ("total", "song", "video_audio", "added", "not_found", "pending")
    for r in rows:
        table.add_row(r["name"], *(str(r[k]) for k in keys))
    if len(rows) > 1:
        table.add_section()
        table.add_row("TOTAL", *(str(sum(r[k] for r in rows)) for k in keys))
    console.print(table)


@app.command()
def playlists() -> None:
    """List your Spotify playlists (name, ID, track count)."""
    from .providers.spotify import SpotifySource

    items = sorted(SpotifySource().iter_playlists(), key=lambda p: p["name"].lower())
    table = Table(title=f"Spotify playlists ({len(items)})")
    table.add_column("Name")
    table.add_column("ID")
    table.add_column("Tracks", justify="right")
    for p in items:
        total = p.get("tracks_total")
        table.add_row(p["name"], p["id"], "" if total is None else str(total))
    console.print(table)


@app.command()
def export(
    db: DbOpt = Path(DEFAULT_DB),
    names: NamesOpt = None,
    ids: IdsOpt = None,
    reprocess: Annotated[
        bool, typer.Option(help="Reopen MATCHED/NOT_FOUND tracks as PENDING (ADDED is preserved).")
    ] = False,
) -> None:
    """Extract playlists and tracks from Spotify into DuckDB (idempotent)."""
    from .providers.spotify import SpotifySource

    database = _db(db)
    source = SpotifySource()
    selected = select_playlists(source.iter_playlists(), names or [], ids or [], id_key="id")
    if not selected:
        console.print("[yellow]No playlist matches the given filters.[/yellow]")
        raise typer.Exit(1)
    for pl in selected:
        try:
            tracks = list(source.iter_tracks(pl["id"]))
            database.upsert_playlist_with_tracks(pl, tracks)
            reopened = database.reprocess(pl["id"]) if reprocess else 0
            extra = f", {reopened} reopened" if reprocess else ""
            console.print(f"✓ {pl['name']}: {len(tracks)} tracks{extra}")
        except Exception as e:  # one bad playlist must not abort the others
            console.print(f"[red]✗ {pl['name']}: {e}[/red]")
    _print_summary(database.summary())


def _run(db, names, ids, allow_video_audio, batch_size, privacy, retry) -> None:
    from .service import process_playlist
    from .providers.ytmusic import YTMusicClient, YTMusicDestination

    database = _db(db)
    selected = select_playlists(database.list_playlists(), names or [], ids or [])
    if not selected:
        console.print("[yellow]No playlist in the database matches the filters (run `export` first).[/yellow]")
        raise typer.Exit(1)
    client = YTMusicClient(os.getenv("YTMUSIC_AUTH_FILE", "browser.json"))
    dest = YTMusicDestination(client, allow_video_audio=allow_video_audio)
    for pl in selected:
        console.print(f"[bold]{pl['name']}[/bold]")
        try:
            process_playlist(
                database, dest, pl, retry_not_found=retry,
                batch_size=batch_size, privacy=privacy.upper(),
                log=lambda msg: console.print(escape(msg), highlight=False),
            )
        except Exception as e:
            console.print(f"[red]✗ playlist error: {e}[/red]")
    _print_summary(database.summary())


@app.command()
def migrate(
    db: DbOpt = Path(DEFAULT_DB),
    names: NamesOpt = None,
    ids: IdsOpt = None,
    allow_video_audio: VideoOpt = False,
    batch_size: BatchOpt = 50,
    privacy: PrivacyOpt = "PRIVATE",
) -> None:
    """Search PENDING tracks on YT Music, create the playlist (if needed) and add in batches."""
    _run(db, names, ids, allow_video_audio, batch_size, privacy, retry=False)


@app.command("retry-missing")
def retry_missing(
    db: DbOpt = Path(DEFAULT_DB),
    names: NamesOpt = None,
    ids: IdsOpt = None,
    allow_video_audio: VideoOpt = False,
    batch_size: BatchOpt = 50,
    privacy: PrivacyOpt = "PRIVATE",
) -> None:
    """Re-evaluate NOT_FOUND/PENDING tracks and add the newly found ones."""
    _run(db, names, ids, allow_video_audio, batch_size, privacy, retry=True)


@app.command()
def status(db: DbOpt = Path(DEFAULT_DB), names: NamesOpt = None, ids: IdsOpt = None) -> None:
    """Show the per-playlist summary."""
    database = _db(db)
    keep = {p["spotify_playlist_id"] for p in select_playlists(database.list_playlists(), names or [], ids or [])}
    _print_summary([r for r in database.summary() if r["spotify_playlist_id"] in keep])


@app.command()
def missing(
    db: DbOpt = Path(DEFAULT_DB),
    names: NamesOpt = None,
    ids: IdsOpt = None,
    errors: Annotated[
        bool, typer.Option("--errors", help="Also list tracks with a recorded error (still PENDING).")
    ] = False,
) -> None:
    """List tracks that were not found on YT Music (NOT_FOUND)."""
    database = _db(db)
    selected = select_playlists(database.list_playlists(), names or [], ids or [])
    table = Table(title="Missing tracks")
    for col in ("Playlist", "#", "Track", "Artists", "Album", "Reason"):
        table.add_column(col)
    count = 0
    for pl in selected:
        for t in database.get_tracks(pl["spotify_playlist_id"], ["NOT_FOUND", "PENDING"]):
            if t["status"] == "NOT_FOUND":
                reason = "NOT_FOUND"
            elif errors and t["error_message"]:
                reason = f"error: {t['error_message']}"
            else:
                continue
            count += 1
            table.add_row(
                pl["name"], str(t["track_order"] + 1), t["track_name"],
                ", ".join(t["artists"]), t["album_name"] or "", reason,
            )
    if count == 0:
        console.print("[green]No missing tracks.[/green]")
        return
    console.print(table)
    console.print(f"{count} track(s). Retry with: cli-migrator retry-missing --allow-video-audio")
