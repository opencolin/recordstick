# You’re never gonna believe it by DJ4EVA

An MCP server (package `dj4eva-library`) for DJs.

Ask Claude (or any MCP client) about the music on your rekordbox USB stick, and have it build themed playlists:
"make me an hour of Christmas house", "songs about New York", "a spooky set for Halloween around 124 BPM".

It reads `PIONEER/rekordbox/export.pdb` directly (no rekordbox needed) and never writes to the stick.
The only files it writes are playlists, in `~/DJ4EVA/playlists` by default.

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
| `reload_library` | Re-reads export.pdb after a new export |

## Install

You need [uv](https://docs.astral.sh/uv/). Everything else is fetched on first run.
Landing page with copy-paste setup for each client: https://yourenevergonnabelieveit.com

**Claude Desktop**: Settings → Developer → Edit Config, then add:

```json
{
  "mcpServers": {
    "dj4eva": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/opencolin/dj4eva-library", "dj4eva-mcp"],
      "env": {
        "DJ4EVA_PDB": "/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb",
        "DJ4EVA_ROOT": "/Volumes/SANDISK USB"
      }
    }
  }
}
```

**Claude Code**:

```bash
claude mcp add dj4eva -e DJ4EVA_PDB="/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb" \
  -e DJ4EVA_ROOT="/Volumes/SANDISK USB" -- uvx --from git+https://github.com/opencolin/dj4eva-library dj4eva-mcp
```

**ChatGPT** needs a URL, so run the server in HTTP mode (`dj4eva-mcp --http`). It listens on `127.0.0.1:8765`
at a path with a random secret, `/mcp/<secret>`, printed at startup (set `DJ4EVA_HTTP_SECRET` to keep the same one).
Put a tunnel in front (`cloudflared tunnel --url http://127.0.0.1:8765`), then add the tunnel URL + that path as a
connector in ChatGPT's developer mode. Requests without the secret get a 404. Over HTTP, `save_playlist` is off
unless you pass `--allow-save`. Treat the full URL like a password while it runs.

Settings:
- `DJ4EVA_PDB` (required): the stick's export.pdb, or a backup copy of it so you can browse without the stick.
- `DJ4EVA_ROOT`: where the stick mounts, so playlist paths point at the real audio files.
- `DJ4EVA_PLAYLISTS`: where playlists are saved (default `~/DJ4EVA/playlists`).

## Putting a playlist on the stick

The `.paths.txt` file lists one track path per line, the usual input for USB export tools.
The tracks are already on the stick, so adding the playlist copies no audio. Back up `PIONEER/` first.

## Development

```bash
uv sync
```

## Tests

```bash
uv run pytest
```
