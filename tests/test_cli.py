from typer.testing import CliRunner

from cli_migrator.cli import app
from cli_migrator.db import Database

runner = CliRunner()


def _seed(path):
    db = Database(path)
    db.upsert_playlist_with_tracks(
        {"id": "p", "name": "Rock", "description": None},
        [
            {"id": "1", "name": "Found", "artists": ["X"], "album": None, "duration_ms": 1},
            {"id": "2", "name": "Lost Song", "artists": ["Y", "Z"], "album": "Alb", "duration_ms": 1},
            {"id": "3", "name": "Flaky", "artists": ["W"], "album": None, "duration_ms": 1},
        ],
    )
    db.set_match("p", 0, "ADDED", "SONG", "v")
    db.set_match("p", 1, "NOT_FOUND")
    db.set_error("p", 2, "search: boom")
    db.close()


def test_missing_lists_only_not_found(tmp_path):
    path = tmp_path / "t.duckdb"
    _seed(path)
    out = runner.invoke(app, ["missing", "--db", str(path)]).output
    assert "Lost Song" in out and "Flaky" not in out and "Found" not in out


def test_missing_with_errors_and_filter(tmp_path):
    path = tmp_path / "t.duckdb"
    _seed(path)
    out = runner.invoke(app, ["missing", "--db", str(path), "--errors", "-n", "rock"]).output
    assert "Lost Song" in out and "Flaky" in out
    assert "No missing" in runner.invoke(app, ["missing", "--db", str(path), "-n", "other"]).output
