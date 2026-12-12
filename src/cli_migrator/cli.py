"""CLI: browser-auth-setup | playlists | export | migrate | retry-missing | status | missing."""
from __future__ import annotations

import os
import sys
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
app = typer.Typer(no_args_is_help=True, help="Migrate playlists between Spotify and YouTube Music.")
console = Console()

APPS = {"spotify": "Spotify", "ytmusic": "YT Music"}

DbOpt = Annotated[
    Path,
    typer.Option("--db", envvar="MIGRATION_DB", help="DuckDB file."),
]
FromOpt = Annotated[
    Optional[str],
    typer.Option("--from", help="App to read from: spotify (default) or ytmusic."),
]
ToOpt = Annotated[
    Optional[str],
    typer.Option("--to", help="App to write to: ytmusic or spotify (default: the other one)."),
]
NamesOpt = Annotated[
    Optional[list[str]],
    typer.Option("--name", "--names", "-n", help="Playlist name (repeat the flag for several)."),
]
IdsOpt = Annotated[
    Optional[list[str]],
    typer.Option("--id", "--ids", "-i", help="Source playlist ID (repeat for several)."),
]
VideoOpt = Annotated[
    bool,
    typer.Option(
        "--allow-video-audio/--no-video-audio",
        help="YT Music destination only: fall back to video audio when no song matches.",
    ),
]
BatchOpt = Annotated[int, typer.Option(min=1, max=100, help="Items per add call.")]
PrivacyOpt = Annotated[str, typer.Option(help="PRIVATE, UNLISTED or PUBLIC.")]
DEFAULT_DB = "data/migration.duckdb"


def _route(source: str | None, destination: str | None = None) -> tuple[str, str]:
    """Fills in the omitted side of --from/--to (Spotify -> YT Music when both are)."""
    def other(app_name: str) -> str:
        return next(a for a in APPS if a != app_name)

    source = (source or (other(destination.lower()) if destination else "spotify")).lower()
    destination = (destination or other(source)).lower()
    if source not in APPS or destination not in APPS or source == destination:
        raise typer.BadParameter(f"--from and --to must be two different apps of: {', '.join(APPS)}")
    return source, destination


def _db(path: Path | None, source: str, destination: str) -> Database:
    return Database(path or DEFAULT_DB, source, destination)


def _auth_file() -> str:
    return os.getenv("YTMUSIC_AUTH_FILE", "browser.json")


def _ytmusic_client():
    from .providers.ytmusic import YTMusicClient

    return YTMusicClient(_auth_file())


def _source_class(name: str):
    if name == "spotify":
        from .providers.spotify import SpotifySource

        return SpotifySource
    from .providers.ytmusic import YTMusicSource

    return YTMusicSource


def _source(name: str):
    cls = _source_class(name)
    return cls() if name == "spotify" else cls(_ytmusic_client())


def _destination(name: str, allow_video_audio: bool):
    if name == "spotify":
        from .providers.spotify import SpotifyDestination

        return SpotifyDestination()
    from .providers.ytmusic import YTMusicDestination

    return YTMusicDestination(_ytmusic_client(), allow_video_audio=allow_video_audio)


def _print_summary(rows: list[dict]) -> None:
    columns = [("Total", "total"), ("SONG", "song"), ("VIDEO_AUDIO", "video_audio"),
               ("ADDED", "added"), ("NOT_FOUND", "not_found"), ("PENDING", "pending")]
    if any(r["manual"] for r in rows):
        columns.append(("MANUAL", "manual"))
    table = Table(title="Migration summary")
    table.add_column("Playlist")
    for title, _ in columns:
        table.add_column(title, justify="right")
    for r in rows:
        table.add_row(r["name"], *(str(r[k]) for _, k in columns))
    if len(rows) > 1:
        table.add_section()
        table.add_row("TOTAL", *(str(sum(r[k] for r in rows)) for _, k in columns))
    console.print(table)


@app.command("browser-auth-setup")
def browser_auth_setup(
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Read the copied headers from this file instead of pasting."),
    ] = None,
) -> None:
    """Log in to YT Music with request headers copied from your browser (writes browser.json)."""
    from .providers.ytmusic_auth import write_auth_file

    target = _auth_file()
    if file:
        raw = file.read_text(encoding="utf-8-sig")
    else:
        end = "Enter, Ctrl+Z, Enter" if os.name == "nt" else "Ctrl+D"
        console.print(
            "On music.youtube.com (logged in): F12 > Network > click a POST request to 'browse' "
            f"> copy its request headers.\nPaste them here as they are, then press {end}."
        )
        raw = sys.stdin.read()
    try:
        account = write_auth_file(raw, target)
    except Exception as e:  # the library's messages may quote headers: show only the first line
        reason = (str(e).splitlines() or [type(e).__name__])[0][:200]
        console.print(f"[red]✗ Login failed: {escape(reason)}[/red]")
        console.print(f"{escape(target)} was not changed. Copy the headers again and retry.")
        raise typer.Exit(1)
    console.print(f"[green]✓ Logged in as {escape(account)}. Saved to {escape(target)}.[/green]")
    if file:
        console.print(f"[yellow]Delete {escape(str(file))}: it holds your session cookies.[/yellow]")


@app.command()
def playlists(source: FromOpt = None) -> None:
    """List your playlists (name, ID, track count)."""
    source, _ = _route(source)
    items = sorted(_source(source).iter_playlists(), key=lambda p: p["name"].lower())
    table = Table(title=f"{APPS[source]} playlists ({len(items)})")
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
    source: FromOpt = None,
    names: NamesOpt = None,
    ids: IdsOpt = None,
    reprocess: Annotated[
        bool, typer.Option(help="Reopen MATCHED/NOT_FOUND tracks as PENDING (ADDED is preserved).")
    ] = False,
) -> None:
    """Extract playlists and tracks from the source app into DuckDB (idempotent)."""
    source, destination = _route(source)
    database = _db(db, source, destination)
    reader = _source(source)
    selected = select_playlists(reader.iter_playlists(), names or [], ids or [], id_key="id")
    if not selected:
        console.print("[yellow]No playlist matches the given filters.[/yellow]")
        raise typer.Exit(1)
    for pl in selected:
        try:
            tracks = list(reader.iter_tracks(pl["id"]))
            database.upsert_playlist_with_tracks(pl, tracks)
            reopened = database.reprocess(pl["id"]) if reprocess else 0
            extra = f", {reopened} reopened" if reprocess else ""
            videos = sum(not reader.is_searchable(t) for t in tracks)
            if videos:
                extra += f", {videos} video(s) to add by hand"
            console.print(f"✓ {escape(pl['name'])}: {len(tracks)} tracks{extra}")
        except Exception as e:  # one bad playlist must not abort the others
            console.print(f"[red]✗ {escape(pl['name'])}: {escape(str(e))}[/red]")
    _print_summary(database.summary())


def _run(db, source, destination, names, ids, allow_video_audio, batch_size, privacy, retry) -> None:
    from .providers.base import RateLimitError
    from .service import process_playlist

    source, destination = _route(source, destination)
    database = _db(db, source, destination)
    selected = select_playlists(database.list_playlists(), names or [], ids or [])
    if not selected:
        console.print(
            "[yellow]No playlist in the database matches the filters "
            f"(run `export --from {source}` first).[/yellow]"
        )
        raise typer.Exit(1)
    searchable = _source_class(source).is_searchable
    writer = _destination(destination, allow_video_audio)
    limited = False
    for pl in selected:
        console.print(f"[bold]{escape(pl['name'])}[/bold]")
        try:
            process_playlist(
                database, writer, pl, retry_not_found=retry, searchable=searchable,
                batch_size=batch_size, privacy=privacy.upper(),
                log=lambda msg: console.print(escape(msg), highlight=False),
            )
        except RateLimitError as e:
            console.print(f"[yellow]{e}. Progress is saved; run the same command again.[/yellow]")
            limited = True
            break
        except Exception as e:
            console.print(f"[red]✗ playlist error: {escape(str(e))}[/red]")
    _print_summary(database.summary())
    if limited:
        raise typer.Exit(1)


@app.command()
def migrate(
    db: DbOpt = Path(DEFAULT_DB),
    source: FromOpt = None,
    destination: ToOpt = None,
    names: NamesOpt = None,
    ids: IdsOpt = None,
    allow_video_audio: VideoOpt = False,
    batch_size: BatchOpt = 50,
    privacy: PrivacyOpt = "PRIVATE",
) -> None:
    """Search PENDING tracks, create the playlist (if needed) and add in batches."""
    _run(db, source, destination, names, ids, allow_video_audio, batch_size, privacy, retry=False)


@app.command("retry-missing")
def retry_missing(
    db: DbOpt = Path(DEFAULT_DB),
    source: FromOpt = None,
    destination: ToOpt = None,
    names: NamesOpt = None,
    ids: IdsOpt = None,
    allow_video_audio: VideoOpt = False,
    batch_size: BatchOpt = 50,
    privacy: PrivacyOpt = "PRIVATE",
) -> None:
    """Re-evaluate NOT_FOUND/PENDING tracks and add the newly found ones."""
    _run(db, source, destination, names, ids, allow_video_audio, batch_size, privacy, retry=True)


@app.command()
def status(
    db: DbOpt = Path(DEFAULT_DB), source: FromOpt = None, destination: ToOpt = None,
    names: NamesOpt = None, ids: IdsOpt = None,
) -> None:
    """Show the per-playlist summary."""
    database = _db(db, *_route(source, destination))
    keep = {p["playlist_id"] for p in select_playlists(database.list_playlists(), names or [], ids or [])}
    _print_summary([r for r in database.summary() if r["playlist_id"] in keep])


@app.command()
def missing(
    db: DbOpt = Path(DEFAULT_DB),
    source: FromOpt = None,
    destination: ToOpt = None,
    names: NamesOpt = None,
    ids: IdsOpt = None,
    errors: Annotated[
        bool, typer.Option("--errors", help="Also list tracks with a recorded error (still PENDING).")
    ] = False,
) -> None:
    """List tracks to resolve by hand: NOT_FOUND and, from YT Music, videos (MANUAL)."""
    source, destination = _route(source, destination)
    database = _db(db, source, destination)
    selected = select_playlists(database.list_playlists(), names or [], ids or [])
    links = source == "ytmusic"
    table = Table(title="Missing tracks")
    for col in ("Playlist", "#", "Track", "Artists", "Album", "Reason"):
        table.add_column(col)
    if links:
        table.add_column("Link", overflow="fold")
    count = 0
    for pl in selected:
        for t in database.get_tracks(pl["playlist_id"], ["NOT_FOUND", "MANUAL", "PENDING"]):
            if t["status"] != "PENDING":
                reason = t["status"]
            elif errors and t["error_message"]:
                reason = f"error: {t['error_message']}"
            else:
                continue
            count += 1
            row = [pl["name"], str(t["track_order"] + 1), t["track_name"],
                   ", ".join(t["artists"]), t["album_name"] or "", reason]
            if links:
                row.append(f"https://music.youtube.com/watch?v={t['track_id']}" if t["track_id"] else "")
            table.add_row(*(escape(cell) for cell in row))
    if count == 0:
        console.print("[green]No missing tracks.[/green]")
        return
    console.print(table)
    hint = "--allow-video-audio" if destination == "ytmusic" else f"--to {destination}"
    console.print(f"{count} track(s). Retry with: cli-migrator retry-missing {hint}")
