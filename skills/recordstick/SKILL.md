---
name: recordstick
description: Set up and use recordstick, the MCP server that reads a DJ's rekordbox USB stick (PIONEER/rekordbox/export.pdb). Use when the user wants to connect their USB stick or rekordbox library to Claude, Claude Code, ChatGPT, Codex or Cursor; when they ask for a themed set, playlist, cue check, duplicate check or pre-gig check on their stick; or when a recordstick tool fails to start or can't find the stick.
license: AGPL-3.0-or-later
metadata:
  homepage: https://recordstick.com
  source: https://github.com/opencolin/recordstick
---

# recordstick

recordstick is an MCP server for DJs. It reads the rekordbox database on a Pioneer/AlphaTheta USB stick
(`PIONEER/rekordbox/export.pdb`) directly, with no rekordbox needed, and gives you tools to search the music,
build themed playlists ordered for mixing, read cues and beat grids, find duplicates, check the stick before a
gig, back it up, and edit the playlists on it.

Two jobs live here: **getting it connected** and **using it well**. If the recordstick tools (such as
`library_overview`) are already available to you, skip to "Using it".

## Setting it up

Work through this with the user. Run the commands yourself when you have a shell (Claude Code, Codex);
otherwise give them one at a time and wait for the result.

### 1. Find the stick

Ask the user to plug in the stick, then find the folder that contains `PIONEER/rekordbox/export.pdb`:

- macOS: `ls /Volumes/*/PIONEER/rekordbox/export.pdb`
- Linux: `ls /media/$USER/*/PIONEER/rekordbox/export.pdb /run/media/$USER/*/PIONEER/rekordbox/export.pdb`
- Windows (PowerShell): `Get-PSDrive -PSProvider FileSystem | % { Join-Path $_.Root 'PIONEER\rekordbox\export.pdb' } | ? { Test-Path $_ }`

That gives two values:

- `PDB`: the full path to `export.pdb`, for example `/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb`.
- `ROOT`: the stick itself, for example `/Volumes/SANDISK USB` (Windows: `E:\`).

No `export.pdb`? The stick has not been exported from rekordbox (or another export tool) yet. recordstick
reads an exported stick; it does not build one from loose audio files. A copy of `export.pdb` on the computer
works too, for browsing without the stick.

### 2. Make sure uv is installed

recordstick runs through `uvx`, which fetches Python and everything else on first run. Check with `uvx --version`.
If it is missing:

- macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
- Windows: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`

Desktop apps often don't see the shell's PATH. If the client later says `uvx` was not found, use the full path
from `which uvx` (Windows: `where uvx`) as the command.

### 3. Connect the client

**Claude Desktop, easiest:** download https://recordstick.com/recordstick.mcpb, open it, click Install and
pick the stick when asked. Claude Desktop brings its own Python, so step 2 isn't needed.

**Claude Desktop, by hand:** Settings → Developer → Edit Config (the file is
`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS,
`%APPDATA%\Claude\claude_desktop_config.json` on Windows). Merge this into `mcpServers`, keeping anything
already there, then quit and reopen Claude:

```json
{
  "mcpServers": {
    "recordstick": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/opencolin/recordstick", "recordstick-mcp"],
      "env": {
        "RECORDSTICK_PDB": "<PDB>",
        "RECORDSTICK_ROOT": "<ROOT>"
      }
    }
  }
}
```

On Windows, write the paths with doubled backslashes in JSON (`"E:\\PIONEER\\rekordbox\\export.pdb"`).

**Claude Code:**

```bash
claude mcp add recordstick -e RECORDSTICK_PDB="<PDB>" -e RECORDSTICK_ROOT="<ROOT>" \
  -- uvx --from git+https://github.com/opencolin/recordstick recordstick-mcp
```

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.recordstick]
command = "uvx"
args = ["--from", "git+https://github.com/opencolin/recordstick", "recordstick-mcp"]
env = { RECORDSTICK_PDB = "<PDB>", RECORDSTICK_ROOT = "<ROOT>" }
```

**Cursor, Windsurf, LM Studio and most other clients** take the same `mcpServers` entry as Claude Desktop.

**ChatGPT** can only reach servers on the internet, so the server runs on the user's computer in HTTP mode
behind a temporary tunnel:

1. Terminal 1, keep it open:
   `RECORDSTICK_PDB="<PDB>" RECORDSTICK_ROOT="<ROOT>" uvx --from git+https://github.com/opencolin/recordstick recordstick-mcp --http`
   It prints a private path like `/mcp/Xy7…`.
2. Terminal 2: `cloudflared tunnel --url http://127.0.0.1:8765` (install cloudflared first if needed). It prints
   an `https://….trycloudflare.com` address.
3. In ChatGPT: Settings → Apps & Connectors → Advanced settings → turn on Developer mode. Create a connector
   named recordstick, with the tunnel address followed by the private path as its URL
   (`https://something.trycloudflare.com/mcp/Xy7…`), and No authentication: the private path is the key.
4. In a new chat, add recordstick from the + menu.

Tell the user: the full URL works like a password while both terminals run (anyone with it can read the track
list, never the audio); close both terminals when done. Over HTTP, saving playlists is off unless they add
`--allow-save`, and changing the stick is off unless they add `--allow-stick-writes`. Suggest leaving stick
writes off over HTTP.

### 4. Check it works

Call `library_overview`. A track count, BPM range and the stick's playlists mean it's working. Then suggest a
first request, such as "give me the rundown on my stick" or "build me an hour of deep house around 122 BPM".

### When something goes wrong

- **`RECORDSTICK_PDB` missing or file not found:** the stick isn't mounted, or its name changed (a renamed stick
  mounts at a new path). Redo step 1 and update the config.
- **`uvx` not found:** use the full path to `uvx` (step 2).
- **Tools don't show up in Claude Desktop:** the config has a JSON error, or Claude wasn't fully quit and
  reopened. Check the file parses and restart.
- **First start is slow:** uvx is downloading Python and dependencies; later starts are quick.
- **ChatGPT can't connect:** both terminals must still be running, and the URL must include the private path.
  Every restart gives a new tunnel address and path unless `RECORDSTICK_HTTP_SECRET` is set.
- **New music exported to the stick:** call `reload_library`.

Optional settings: `RECORDSTICK_PLAYLISTS` (where playlist files are saved, default `~/recordstick/playlists`),
`RECORDSTICK_BACKUPS` (stick backups, default `~/recordstick/backups`). Older `DJ4EVA_*` names and the
`dj4eva-mcp` command still work.

## Using it

### Themed sets and playlists

1. `find_theme_tracks` with the theme. Built-in themes: christmas, halloween, new-year, summer, sunset,
   sunrise, night, new-york, love, space, africa, rain. For anything else, write the word lists yourself
   (`extra_terms`, `weak_terms`, `exclude_terms`).
2. Each match has a tier. Keep **strong** matches; look at **album_only** (often label compilations) and
   **maybe** matches yourself and say what you kept and dropped, and why.
3. Narrow with `search_tracks` (artist, genre, BPM range, Camelot keys) when the user wants a tempo or mood.
4. Show the list and get the user's OK before `save_playlist`, which orders the tracks for mixing and writes
   `.m3u8`, `.paths.txt` and `.json` files on the computer. Saving never touches the stick.

recordstick only sees text: titles, artists, genres, BPM, keys, comments. It does not listen to the audio, so
don't claim a track sounds a certain way.

### Gig prep

- `ready_for_set`, for the whole stick or just tonight's playlists: what would fail at the venue (missing
  audio, formats the player can't read) and what's worth a look (no analysis, no BPM, free space, filesystem).
- `find_tracks_without_cues` and `get_track_cues`: hot cues, memory cues, loops and beat grids.
- `plan_transition`: how to mix one track into the next (where to start on a phrase line, bass swap, EQ blend
  or echo out, the moves bar by bar, and why). It explains a mix; it doesn't play one.
- `find_duplicates`: the same song stored twice, with which copy to keep and why.
- `check_stick`: a read-only health check.

### Changing the stick

`put_playlist_on_stick`, `change_stick_playlists` and `restore_stick_backup` change the stick. For each one:

1. Say exactly what will change: which stick, which playlists, how many tracks, or which backup.
2. Wait for a clear yes from the user, then call it with `confirm=true`. Never set `confirm=true` on your own.
3. Put related edits (create, rename, move, add tracks) into one `change_stick_playlists` call.

Every write backs up the stick's database first, checks the result and puts the backup back if a check fails.
Changes go into `export.pdb` and, if the stick has one, `exportLibrary.db`, so older players (such as the XDJ-XZ)
and newer ones (such as the CDJ-3000X) see the same playlists. These tools work with tracks already on the
stick; to put new music on, use `add_tracks_to_stick`.

### Adding music to the stick

`add_tracks_to_stick` copies music files from this computer (mp3, m4a/aac, wav, aiff, flac) onto the stick as a
new playlist, with analysis files (BPM, beat grid, key, waveforms) so players treat them like a rekordbox export.
It only adds: everything already on the stick is checked afterwards and must be unchanged.

1. Call it without `confirm` first: it checks the files and the free space. Tell the user how many files, how
   many MB and the playlist name. OGG, Opus and WMA files are refused (players can't read them).
2. After a clear yes, call it with `confirm=true`. It backs up all of `PIONEER/`, then runs in the background
   and returns a `job_id`.
3. Call `add_tracks_status` every 20-30 seconds and tell the user the step. When it ends, report the tracks
   added or the error. A failed job puts the backup back by itself.

It needs the `tkit-driver` program (set `RECORDSTICK_TKIT_DRIVER`); if it is missing the tool says so.
Use only music the user already has on this computer. This server never downloads audio.

### Cleaning up track info

1. `find_messy_tracks` lists tracks with HTML codes (`&#39;`), "Artist - Title" in the title, "(Official Video)",
   missing artists or genres, and file-name titles, with fixes worked out from the text. It changes nothing.
2. `suggest_track_info` looks up to 50 tracks at a time in Deezer and YouTube Music (text metadata only, never
   audio) and proposes title, artist, album and genre, with a match score.
3. Show the user a short table of current and proposed values. Let them pick.
4. Call `fix_track_info` with only the approved edits (`{id, title?, artist?, album?, genre?}`) and
   `confirm=true`. It writes both databases in one verified write and puts the backup back if a check fails.

`backup_stick` is safe any time. Call `eject_stick` only when the user asks to eject, and tell them it's safe to
unplug only after it succeeds.
