# cli-migrator — Spotify ↔ YouTube Music

Command-line tool that copies playlists between Spotify and YouTube Music. Spotify → YouTube Music is the default; see [the other direction](#youtube-music--spotify).

- Uses the **official Spotify API** (no scraping) to read and write playlists.
- To YouTube Music: finds each track among official songs first, then the album page, then (optionally) video audio.
- To Spotify: searches official YouTube Music songs; videos are listed for you to add by hand.
- Creates the playlist at the destination and adds the tracks in batches.
- Stores the full state of every track in a local **DuckDB** file, so every command is **safe to re-run** and you can see exactly what was added, what is missing and why.

```
source app ──export──▶ DuckDB (PENDING) ──migrate──▶ destination playlist
                            │                              ▲
                            └── NOT_FOUND ──retry-missing──┘
```

## Requirements

- Python 3.11+ and [uv](https://docs.astral.sh/uv/) (or plain `pip`).
- A **Spotify Premium** account and a Spotify developer app (client ID and secret). Spotify [requires the owner of the app to have Premium](https://developer.spotify.com/documentation/web-api/concepts/access-tiers), in both migration directions.
- A YouTube Music account, logged in on a desktop browser (Chrome, Edge or Firefox).
- Works on Windows, Linux and WSL. Examples use PowerShell-friendly commands; on Linux/macOS replace `copy` with `cp`.

## Installation

```bash
git clone https://github.com/guicttram/PlaylistMigrator.git
cd PlaylistMigrator
uv sync
```

No `uv`? Use `python -m venv .venv`, activate it, then `pip install -e . pytest`, and run `cli-migrator ...` instead of `uv run cli-migrator ...`.

## First-time setup

You do this once. It takes about 10 minutes.

### 1. Create a Spotify app

1. Open the [Spotify developer dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
2. Give it any name and description.
3. In **Redirect URIs**, add exactly `http://127.0.0.1:8888/callback` and save. (Use `127.0.0.1`, not `localhost`.)
4. Open the app's **Settings** and copy the **Client ID** and **Client secret**.

### 2. Create your `.env`

```powershell
copy .env.example .env      # Linux/macOS: cp .env.example .env
```

Edit `.env`:

```
SPOTIPY_CLIENT_ID=<your client id>
SPOTIPY_CLIENT_SECRET=<your client secret>
SPOTIPY_REDIRECT_URI=http://127.0.0.1:8888/callback
YTMUSIC_AUTH_FILE=browser.json
MIGRATION_DB=data/migration.duckdb
```

The redirect URI must match the one registered in the dashboard character for character.

### 3. Authenticate with YouTube Music

YouTube Music has no public login flow for this, so the tool reuses your browser session through the headers of one request.

1. In your browser, open <https://music.youtube.com> and make sure you are **logged in**.
2. Press **F12** to open DevTools and go to the **Network** tab.
3. Click around the site (for example **Library**) so requests appear. In the filter box type `browse`, or `youtubei` if nothing shows up.
4. Click a request whose method is **POST**, open its **Headers** tab and copy all **Request Headers**.
   - Firefox: right-click the request → **Copy → Copy Request Headers**.
5. Run the command and paste the headers as they are:
   ```powershell
   uv run cli-migrator browser-auth-setup
   ```
   Finish the paste with **Enter, Ctrl+Z, Enter** (Windows) or **Ctrl+D** (Linux/WSL).

The command removes the headers that break requests, checks that the login works and only then writes `browser.json` (or `YTMUSIC_AUTH_FILE`). If pasting into your terminal is a problem, save the headers to a text file, use `browser-auth-setup --file headers.txt` and delete that file afterwards.

> When the session expires (errors asking you to log in again), repeat these steps.

### 4. Check that everything works

```powershell
uv run python -c "from ytmusicapi import YTMusic; print(YTMusic('browser.json').search('Blinding Lights', filter='songs', limit=1)[0]['title'])"
uv run cli-migrator playlists
```

- The first command should print a song title. If not, redo step 3.
- The second opens your browser once so you can **authorize Spotify**, then lists your playlists. The login is cached in `.cache-spotify`. Spotify [expires it after 6 months](https://developer.spotify.com/documentation/web-api/concepts/refresh-tokens); the browser then opens again.

> **Never commit or share** `.env`, `browser.json` or `.cache-spotify`: they contain your credentials and session cookies. They are already in `.gitignore`.

## Your first migration

Start with a small playlist (10–30 tracks).

```powershell
# 1. Copy the exact name of the playlist from the list
uv run cli-migrator playlists

# 2. Spotify -> DuckDB (nothing is sent to YouTube Music yet)
uv run cli-migrator export -n "Playlist Name"
uv run cli-migrator status -n "Playlist Name"        # every track should be PENDING

# 3. Search on YouTube Music, create the playlist (private) and add the tracks
uv run cli-migrator migrate -n "Playlist Name"

# 4. See the result and what was not found
uv run cli-migrator status -n "Playlist Name"
uv run cli-migrator missing -n "Playlist Name"

# 5. Optional: try again, now also accepting video audio
uv run cli-migrator retry-missing -n "Playlist Name" --allow-video-audio
```

While `migrate` runs, one line per track is printed:

```
  ✓ [3/40] #3 Luan Santana - Promete  ->  Promete (Ao Vivo) (SONG, 0.99)
  ✗ [4/40] #4 Some Artist - Some Song  ->  NOT FOUND
  + #3 Luan Santana - Promete
  = #132 Paradise City  (already in the playlist, skipped)
```

- `✓` / `✗`: search result (`[position in this run]`, `#` = position in the Spotify playlist), with the YouTube Music title, how it was matched (`SONG` or `VIDEO_AUDIO`) and the confidence score.
- `+`: track added to the YouTube Music playlist.
- `=`: the same song was already in the playlist, so it was skipped.
- `?`: a YouTube Music video, left as `MANUAL` (only when YouTube Music is the source).
- `!`: an error on one track; the run continues with the others.

Then open YouTube Music → **Library → Playlists** and check the new (private) playlist. Expect about 1–2 seconds per track.

Migrating more playlists later is just steps 1–5 again; the setup is not repeated. Running a command twice is harmless: tracks already `ADDED` are never sent again and the YouTube Music playlist is not created twice.

## YouTube Music → Spotify

The same commands, with `--from ytmusic` to read and `--to spotify` to write:

```powershell
uv run cli-migrator playlists --from ytmusic
uv run cli-migrator export --from ytmusic -n "Playlist Name"
uv run cli-migrator migrate --to spotify -n "Playlist Name"
uv run cli-migrator status --to spotify -n "Playlist Name"
uv run cli-migrator missing --to spotify -n "Playlist Name"
uv run cli-migrator retry-missing --to spotify -n "Playlist Name"   # optional second pass
```

The first `migrate --to spotify` opens your browser again: writing playlists needs extra Spotify permissions (`playlist-modify-private`, `playlist-modify-public`).

Only **official YouTube Music songs** are searched on Spotify. Videos (user uploads and music videos) have channel names as artists and free-form titles, so they are marked `MANUAL` and listed by `missing` with a link, for you to add by hand. One exception: a track that this tool previously copied from Spotify goes back to its original Spotify track, even if it was matched to a video.

If Spotify's rate limit is reached, the run stops with a message and keeps its progress; run the same command again later.

## Commands

| Command | What it does |
|---|---|
| `browser-auth-setup` | Logs in to YouTube Music from headers copied from your browser (setup step 3). |
| `playlists` | Lists your playlists on Spotify, or on the app given by `--from` (name, ID, track count). Use it to copy the exact name for `-n`. |
| `export` | Reads the source app and upserts playlists and tracks into DuckDB. `--reprocess` reopens MATCHED/NOT_FOUND tracks as PENDING (ADDED is never touched). |
| `migrate` | Searches PENDING tracks, creates the playlist if it does not exist yet, adds tracks in batches of 50. |
| `retry-missing` | Re-evaluates NOT_FOUND and PENDING tracks (optionally with the video fallback) and adds the new matches. |
| `status` | Table: total, SONG, VIDEO_AUDIO, ADDED, NOT_FOUND, PENDING (and MANUAL, when there are any). |
| `missing` | Lists the NOT_FOUND and MANUAL tracks (name, artists, album, and a link for YouTube Music sources). `--errors` also lists tracks with a recorded error. |

Run them as `uv run cli-migrator <command> [options]`, or add `--help` to a command to see its options.

### Options

| Option | Commands | Meaning |
|---|---|---|
| `--from spotify\|ytmusic` | all but `browser-auth-setup` | App to read from. Default: `spotify`, or the other app when only `--to` is given. |
| `--to ytmusic\|spotify` | `migrate`, `retry-missing`, `status`, `missing` | App to write to. Default: the app that is not `--from`. |
| `-n`, `--name`, `--names` | `export`, `migrate`, `retry-missing`, `status`, `missing` | Playlist name; repeat for several. |
| `-i`, `--id`, `--ids` | same as `--name` | Playlist ID at the source app; repeat for several. |
| `--db PATH` | `export`, `migrate`, `retry-missing`, `status`, `missing` | Database file. Default `data/migration.duckdb`, or `MIGRATION_DB`. |
| `--reprocess` | `export` | Reopen MATCHED/NOT_FOUND tracks as PENDING. |
| `--allow-video-audio` / `--no-video-audio` | `migrate`, `retry-missing` | To YouTube Music only: accept video audio when no song or album match exists. Off by default. |
| `--batch-size N` | `migrate`, `retry-missing` | Tracks per add call, 1–100. Default 50. |
| `--privacy PRIVATE\|UNLISTED\|PUBLIC` | `migrate`, `retry-missing` | Privacy of a new playlist. Default `PRIVATE`; Spotify treats `UNLISTED` as private. |
| `--errors` | `missing` | Also list tracks with a recorded error. |
| `--file PATH` | `browser-auth-setup` | Read the copied headers from a file instead of pasting them. |

`--name` and `--id` together are a union. With neither, every playlist is included, so **`export` without them exports every playlist in your account.**

**Track statuses:** `PENDING` (exported, not searched) → `MATCHED` (found, not yet added) or `NOT_FOUND` → `ADDED`, or `MANUAL` (a video to add by hand). `match_source` tells how it was found: `SONG` or `VIDEO_AUDIO`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Expecting value: line 1 column 1 (char 0)` | Invalid or expired `browser.json` (YouTube answers HTTP 400/HTML). Run `browser-auth-setup` again (setup step 3). |
| "No playlist matches the given filters" | The name differs from the one at the source app (accents and typos matter; case and surrounding spaces do not). Run `playlists`, or use `--id`. |
| "YT Music refused the request" or `Auth file 'browser.json' not found` | Run `browser-auth-setup` (setup step 3). |
| "Spotify rate limit reached" | Progress is saved. Run the same command again later. |
| `INVALID_CLIENT` / redirect URI error from Spotify | The redirect URI in `.env` and in the dashboard must be identical (`http://127.0.0.1:8888/callback`). |
| "File is already open in …" (DuckDB) | Another process (a running command, DB client or the DuckDB CLI) holds the database. Close it. |
| Tracks with `error_message` and status `PENDING` | Temporary error; run `migrate` again. |
| Tracks `NOT_FOUND` | Run `retry-missing --allow-video-audio`. YouTube Music search results vary between calls, so a second pass often finds more. What remains had no confident match: add it by hand on YouTube Music. |
| Spotify opens no browser (WSL/headless) | Copy the URL printed in the terminal into any browser; after authorizing, paste the redirect URL back into the terminal. |

## Tests
`uv run pytest` (matcher, DuckDB/idempotency and an end-to-end flow with fake clients — no network).

## Design decisions
- **Video fallback is off by default.** It only runs with `--allow-video-audio`, and only when both `songs` and the album lookup found nothing. It rejects duration differences above 15 s and terms such as live/mix/karaoke/full album/"N hours" (unless already in the original title), requires the artist in the channel/title, and favors "audio" and "- Topic" channels.
- **Songs:** title similarity (≥ 0.75), artist similarity (≥ 0.70) and duration within ±5 s.
- **Name normalization:** track names are reduced to plain words (lowercase, no accents, apostrophes dropped, every other special character becomes a space, single spaces between words), e.g. `Wouldn't Change a Thing - From "Camp Rock 2"` → `wouldnt change a thing from camp rock 2`. The same normalization is applied to YT Music titles, and the name part matches when the word strings are equal (also after dropping `(...)`, `feat.` and ` - suffix` parts).
- **Query variants:** YT Music ranks differently per phrasing, so `songs` is searched with up to three queries before giving up: `artist + name words`, `name words only`, and the raw source text.
- **Album lookup:** if `songs` finds nothing, the album is searched (`filter=albums`, title similarity ≥ 0.85 and matching artist), opened, and its tracks are scored with the same rules. YT Music search sometimes never returns a track that its album page lists. Results count as `SONG`. Costs 2 extra calls per unmatched track (cached per album).
- **Spotify as destination:** searches with `track:`/`artist:` filters first, then free text. Suffixes such as `- From "Film"` are ignored; recordings the source did not ask for (live, remix, re-recorded…) are rejected or ranked lower, and among equal scores the release from the same album wins.
- **Videos are not guessed:** from YouTube Music only official songs (`MUSIC_VIDEO_TYPE_ATV`) are searched.
- **Reuse:** a track copied earlier in the opposite direction goes back to the original track without a new search.
- **Latin script only:** name comparison keeps letters a–z and digits, so titles written entirely in other scripts (Japanese, Cyrillic…) are not matched.
- **Idempotency:** upsert by `(source, playlist, track_order)`. If the track at a position changed at the source its state goes back to PENDING; if it is the same track, its match and status are preserved.
- **Errors** are stored per track in `error_message`; a failed batch is retried track by track.
- Local files are stored (no `track_id`) and searched by name/artist; null items and episodes are skipped.

## Project layout

```
src/cli_migrator/
  cli.py               commands
  service.py           search and upload, against the destination interface
  matching.py          normalization and scoring, independent of any app
  db.py                DuckDB schema, conversion of old databases, queries
  filters.py           --name / --id selection
  providers/
    base.py            Source and Destination interfaces
    spotify.py         Spotify, as source and destination
    ytmusic.py         YouTube Music, as source and destination
    ytmusic_search.py  songs -> album -> video search
    ytmusic_auth.py    browser-auth-setup
```

To support another app, add a module in `providers/` implementing `Source` and/or `Destination`, then register it in `cli.py`.

## Querying DuckDB

The database is the file `data/migration.duckdb` (or `MIGRATION_DB`). Close other processes using the file first: DuckDB allows only one writing process at a time.

### Tables

What was read from the source (`playlists`, `tracks`) is kept apart from the state per destination (`targets`, `matches`). `source` and `destination` are `spotify` or `ytmusic`.

**`playlists`**, key `(source, playlist_id)`: `name`, `description`, `exported_at`, `created_at`, `updated_at`.

**`tracks`**, key `(source, playlist_id, track_order)`.

| Column | Meaning |
|---|---|
| `track_order` | Position in the playlist (0-based) |
| `track_id` | Track ID at the source (`NULL` for local files) |
| `track_name`, `artists_json`, `album_name`, `duration_ms` | Source metadata (`artists_json` is a JSON array) |
| `isrc` | Recording code, when the source provides it |
| `kind` | Source item type, for sources that have several |
| `removed` | No longer in the source playlist, kept because it was already added |

**`targets`**, key `(source, playlist_id, destination)`: `dest_playlist_id` (`NULL` until created), `migrated_at` (last successful add).

**`matches`**, key `(source, playlist_id, track_order, destination)`. A track with no row here is `PENDING`.

| Column | Meaning |
|---|---|
| `dest_track_id` | Track chosen at the destination |
| `match_source` | `NONE`, `SONG` or `VIDEO_AUDIO` |
| `status` | `PENDING` → `MATCHED` / `NOT_FOUND` → `ADDED` (`MANUAL`: a video to add by hand) |
| `error_message` | Last error for the track, if any |

A database created by an earlier version is converted automatically the first time it is opened. A copy of the old file is saved next to it (`*.bak`); older versions of the tool cannot read the converted database.

### How to query

With the project's Python (nothing to install beyond `uv sync`):

```powershell
uv run python -c "import duckdb; duckdb.connect('data/migration.duckdb', read_only=True).sql('SELECT status, count(*) FROM matches GROUP BY 1').show()"
```

Or with the DuckDB CLI, if installed (https://duckdb.org/docs/installation): `duckdb data/migration.duckdb -readonly`, then type SQL.

### Useful queries

```sql
-- playlists and whether they were created at the destination
SELECT p.name, g.destination, g.dest_playlist_id, p.exported_at, g.migrated_at
FROM playlists p LEFT JOIN targets g USING (source, playlist_id);

-- count by status
SELECT status, match_source, count(*) AS n FROM matches GROUP BY ALL ORDER BY n DESC;

-- NOT_FOUND tracks of one playlist
SELECT t.track_order, t.track_name, t.artists_json, t.album_name
FROM matches m
JOIN tracks t USING (source, playlist_id, track_order)
JOIN playlists p USING (source, playlist_id)
WHERE p.name = 'Playlist Name' AND m.status = 'NOT_FOUND'
ORDER BY t.track_order;

-- tracks with a recorded error
SELECT t.track_name, m.status, m.error_message
FROM matches m JOIN tracks t USING (source, playlist_id, track_order)
WHERE m.error_message IS NOT NULL;

-- tracks accepted via the video fallback (worth a manual check)
SELECT t.track_name, t.artists_json, 'https://music.youtube.com/watch?v=' || m.dest_track_id AS link
FROM matches m JOIN tracks t USING (source, playlist_id, track_order)
WHERE m.match_source = 'VIDEO_AUDIO';

-- artists (expanding the JSON)
SELECT track_name, unnest(from_json(artists_json, '["VARCHAR"]')) AS artist FROM tracks LIMIT 20;

-- export to CSV
COPY (SELECT * FROM tracks LEFT JOIN matches USING (source, playlist_id, track_order)) TO 'tracks.csv' (HEADER, DELIMITER ',');
```

To fix a state by hand, e.g. reopen one track for a new search (with the database closed to other commands):

```sql
DELETE FROM matches
WHERE playlist_id = '<id>' AND track_order = 12 AND status <> 'ADDED';
```

## Changelog

### 2026-12-12

**Added**
- YouTube Music → Spotify migration, with `--from` and `--to` to choose the direction.
- `MANUAL` status for YouTube Music videos, listed by `missing` with a link.
- Reuse of the original track when going back over an earlier migration.
- `browser-auth-setup` command: paste the browser headers as they are; the login is checked before `browser.json` is written.
- ISRC is stored when Spotify provides it (not used for matching yet).

**Changed**
- Each app is a provider behind a common interface.
- New database layout (`playlists`, `tracks`, `targets`, `matches`). Old databases are converted on first open, after a `*.bak` copy; **earlier versions cannot read the converted file**.
- Spotify Premium is documented as a requirement for the app owner.
- Requires `spotipy` 2.26 or newer.

**Fixed**
- An expired Spotify login opens the browser again instead of failing with `invalid_grant`.
- A refused YouTube Music session points to `browser-auth-setup`.
- Spotify rate limits stop the run with a message instead of waiting silently.

### 2026-12-11

- First release: Spotify → YouTube Music with `export`, `migrate`, `retry-missing`, `status`, `missing` and `playlists`.

## License

[PolyForm Noncommercial 1.0.0](LICENSE). You may use, study, modify and share this software for **noncommercial purposes** (personal use, hobby projects, research, education). **You may not sell it, or use it to build or run something that is sold or used commercially.** For any commercial use, contact the author for a separate license.

This is a source-available license, not an OSI-approved open-source one.
