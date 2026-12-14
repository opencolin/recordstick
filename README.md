# recordstick

An MCP server (package `dj4eva-library`) for DJs.

Ask Claude (or any MCP client) about the music on your rekordbox USB stick, and have it build themed playlists:
"make me an hour of Christmas house", "songs about New York", "a spooky set for Halloween around 124 BPM".

It reads `PIONEER/rekordbox/export.pdb` directly (no rekordbox needed). Searching and building playlists never
touch the stick; playlist files go to `~/recordstick/playlists` by default. It can also look after the stick: check it,
back it up, put a playlist on it so it shows on CDJs and XDJs, and restore a backup. Those last two ask first.

## How a themed playlist gets made

1. You name a theme. Claude calls `find_theme_tracks`. Built-in word lists cover christmas, halloween, new-year,
   summer, sunset, sunrise, night, new-york, love, space, africa and rain. For any other theme, Claude writes the
   word list itself (`extra_terms`, `weak_terms`, `exclude_terms`).
2. Every match comes back with a reason and a tier:
   - **strong**: the title or genre fits.
   - **album_only**: only the release name fits. These are often label compilations like "Christmas Sampler".
   - **maybe**: a weak word or the artist name matched.
   False friends are excluded (Santa Monica, Santana), and the same song stored twice is shown once.
3. Claude checks the album_only and maybe tracks itself, then tells you what it kept and dropped.
4. When you agree, `save_playlist` orders the tracks for mixing (small BPM steps, compatible Camelot keys).
   It writes three files: `.m3u8`, `.paths.txt` (for the USB stick export) and `.json`.

It only sees text metadata. It does not listen to the audio.

## Tools

| Tool | What it does |
|---|---|
| `library_overview` | Track count, hours, BPM range, genres, keys, playlists on the stick, built-in themes |
| `search_tracks` | Words plus filters: artist, genre, BPM range, keys |
| `find_theme_tracks` | Theme matching with a reason for every pick |
| `get_tracks` | Full details by id |
| `order_for_mixing` | A mixable order, with each transition explained |
| `save_playlist` | Writes the playlist files (only after you approve) |
| `get_track_cues` | Hot cues A–H (with comments and colours), memory cues, loops and the beat grid |
| `plan_transition` | Plans the mix between two tracks from their beat grids and cues: a phrase-aligned bass swap, EQ blend or echo out, with every EQ and crossfader move by bar, and why. The web app's autoplay performs these live |
| `find_tracks_without_cues` | Tracks with no cues yet, for gig prep |
| `find_duplicates` | The same song stored twice, with which copy to keep and why |
| `reload_library` | Re-reads export.pdb after a new export |
| `list_sticks` | Mounted sticks with a rekordbox library, and free space |
| `check_stick` | Read-only health check: missing audio, missing analysis, broken playlist entries |
| `ready_for_set` | Pre-gig check, for the whole stick or some playlists: what would fail at the venue and what's worth a look (formats, analysis, BPM, filesystem, partition scheme, free space) |
| `eject_stick` | Safe eject (macOS, Linux, Windows) |
| `list_stick_playlists` | The stick's playlists and folders as the player shows them |
| `backup_stick` | Copies `PIONEER/rekordbox` (or all of `PIONEER/` with `full`) to `~/recordstick/backups`, checksummed |
| `list_stick_backups` | Backups made so far |
| `put_playlist_on_stick` | Adds a playlist to the stick's export.pdb. Needs `confirm=true` |
| `change_stick_playlists` | Several edits as one write: create, rename, delete, reorder, add or remove tracks, folders, move. Updates both `export.pdb` and `exportLibrary.db`. Needs `confirm=true` |
| `restore_stick_backup` | Puts a backup back on the stick. Needs `confirm=true` |

### How a write to the stick works

`put_playlist_on_stick` and `change_stick_playlists` only touch the playlist tables of `export.pdb`
(adding rows, editing them in place, or marking them deleted the way rekordbox does); nothing else changes.

Newer players (CDJ-3000X, XDJ-AZ, Opus Quad) read `exportLibrary.db` instead, an encrypted SQLite database.
When the stick has one, the same changes go into it in the same write: they run on a copy off the stick,
the copy must match the expected playlists and pass SQLite's integrity check, and then it replaces the file
on the stick. If either database fails a check, both are put back from the backup. The playlist SQL and
the database key come from [DJSync](https://github.com/Pikkol0/djsync) (GPL-3.0); see
`src/dj4eva/third_party/djsync/`.

1. The new database is built in memory and verified: every page still checks out, only the pages it meant to
   change differ, all tracks read back the same, and the playlist tree, every track list and the order inside
   each folder match a result computed separately from the requested changes.
2. The stick's `PIONEER/rekordbox` folder is copied to `~/recordstick/backups` with a SHA-256 per file.
3. The new file is written next to the old one and swapped in, then read back. If
   [rekordcrate](https://github.com/Holzhaus/rekordcrate) is installed (or `RECORDSTICK_REKORDCRATE` points at it),
   it must read the new file too.
4. If anything fails, the backup goes back on the stick and you get the reason.

Limits: an export with no playlists at all is not supported. Copying new music onto the stick
(`add_tracks_to_stick`) needs the `tkit-driver` program from tools/tkit-driver (built on DJ USB Tkit, AGPL-3.0).
YouTube Music suggestions for track info need the `metadata` extra (`ytmusicapi`); Deezer needs nothing.
Over HTTP the stick write tools and eject are off unless you start the server
with `--allow-stick-writes`.

## Install

You need [uv](https://docs.astral.sh/uv/). Everything else is fetched on first run.

**Let your AI do the setup:** [`skills/recordstick/SKILL.md`](skills/recordstick/SKILL.md) walks Claude, Claude
Code, Codex or another agent through finding the stick, installing and connecting recordstick, and then using it
safely. Read it at [recordstick.com/skill.md](https://recordstick.com/skill.md), or download it as [recordstick-skill.zip](https://recordstick.com/recordstick-skill.zip) and upload it under
Settings → Capabilities → Skills in Claude, or copy the `recordstick` folder into `~/.claude/skills/` for Claude Code.
Landing page with copy-paste setup for each client: https://recordstick.com

**Claude Desktop, one click**: download [recordstick.mcpb](https://recordstick.com/recordstick.mcpb), open it, click Install and pick your stick. Claude Desktop fetches Python and the dependencies itself.

**Claude Desktop, by hand**: Settings → Developer → Edit Config, then add:

```json
{
  "mcpServers": {
    "recordstick": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/opencolin/recordstick", "recordstick-mcp"],
      "env": {
        "RECORDSTICK_PDB": "/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb",
        "RECORDSTICK_ROOT": "/Volumes/SANDISK USB"
      }
    }
  }
}
```

**Claude Code**:

```bash
claude mcp add recordstick -e RECORDSTICK_PDB="/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb" \
  -e RECORDSTICK_ROOT="/Volumes/SANDISK USB" -- uvx --from git+https://github.com/opencolin/recordstick recordstick-mcp
```

**ChatGPT** needs a URL, so run the server in HTTP mode (`recordstick-mcp --http`). It listens on `127.0.0.1:8765`
at a path with a random secret, `/mcp/<secret>`, printed at startup (set `RECORDSTICK_HTTP_SECRET` to keep the same one).
Put a tunnel in front (`cloudflared tunnel --url http://127.0.0.1:8765`), then add the tunnel URL + that path as a
connector in ChatGPT's developer mode. Requests without the secret get a 404. Over HTTP, `save_playlist` is off
unless you pass `--allow-save`. Treat the full URL like a password while it runs.

Settings:
The server used to be called DJ4EVA: the older `DJ4EVA_*` settings, the `dj4eva-mcp` command and an existing `~/DJ4EVA` folder still work.

- `RECORDSTICK_PDB` (required): the stick's export.pdb, or a backup copy of it so you can browse without the stick.
- `RECORDSTICK_ROOT`: where the stick mounts, so playlist paths point at the real audio files.
- `RECORDSTICK_PLAYLISTS`: where playlists are saved (default `~/recordstick/playlists`).
- `RECORDSTICK_BACKUPS`: where stick backups go (default `~/recordstick/backups`).
- `RECORDSTICK_REKORDCRATE`: optional path to a rekordcrate binary, used as a second check after each stick write.

## Putting a playlist on the stick

The `.paths.txt` file lists one track path per line, the usual input for USB export tools.
The tracks are already on the stick, so adding the playlist copies no audio. Back up `PIONEER/` first.

## Development

```bash
uv sync
```

After changing anything in `src/dj4eva`, rebuild the two copies the site serves (the tests check both):

```bash
uv run python scripts/build_web.py
uv run python scripts/build_mcpb.py
```

## Tests

```bash
uv run pytest
```

## License

AGPL-3.0-or-later (see [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md)). The AGPL lets this project reuse code
from [DJ USB Tkit](https://github.com/haivala/dj-usb-tkit) (AGPL-3.0-or-later) and
[DJSync](https://github.com/Pikkol0/djsync) (GPL-3.0); reused files keep their original notices. If you run
a modified version as a network service, offer its users the source.
