# You're never gonna believe it by DJ4EVA

> A free, open-source MCP server for DJs. It reads a rekordbox USB stick's library (PIONEER/rekordbox/export.pdb) and lets Claude, ChatGPT, Codex or any MCP client search it and build themed playlists ordered for mixing. Runs locally; never writes to the stick.

## When to use it

- A DJ asks you to find tracks in *their own* library: by theme (Christmas, Halloween, sunrise, songs about New York, or any theme you describe), by BPM range, Camelot key, genre or artist.
- A DJ wants a set ordered for mixing (small tempo steps, compatible keys) or a quick readout of what is on their stick.
- Not for: streaming catalogues, buying music, or judging how tracks sound. It reads text metadata only.

## Install

- Requires [uv](https://docs.astral.sh/uv/). Package is installed from GitHub: `uvx --from git+https://github.com/opencolin/dj4eva-library dj4eva-mcp`
- Required env: `DJ4EVA_PDB` = path to export.pdb (on the stick or a backup). Optional: `DJ4EVA_ROOT` (stick mount point), `DJ4EVA_PLAYLISTS` (output folder, default ~/DJ4EVA/playlists).
- Claude Code: `claude mcp add dj4eva -e DJ4EVA_PDB="/Volumes/USB/PIONEER/rekordbox/export.pdb" -- uvx --from git+https://github.com/opencolin/dj4eva-library dj4eva-mcp`
- ChatGPT and other URL-only clients: run `dj4eva-mcp --http` (serves 127.0.0.1:8765 at a secret path) behind a tunnel.

## Tools

- library_overview: track count, hours, BPM range, genres, keys, playlists on the stick, built-in themes. Call first.
- find_theme_tracks(theme, extra_terms, weak_terms, exclude_terms, genres, bpm_min, bpm_max): theme matches with a tier (strong, album_only, maybe) and a reason. Built-in themes: christmas, halloween, new-year, summer, sunset, sunrise, night, new-york, love, space, africa, rain. For other themes pass extra_terms.
- search_tracks(query, artist, genres, bpm_min, bpm_max, keys): plain search with filters.
- order_for_mixing(ids): mixable order with each transition explained.
- save_playlist(name, ids): writes .m3u8, a USB-ready .paths.txt and .json. Only after the user approves the list.
- get_tracks(ids), reload_library().

## Docs

- [Home page (markdown)](https://yourenevergonnabelieveit.com/index.md): what it does, examples, install for every client
- [Full docs for agents](https://yourenevergonnabelieveit.com/llms-full.txt)
- [Agent instructions](https://yourenevergonnabelieveit.com/agents.md)
- [Source code and README](https://github.com/opencolin/dj4eva-library)
- [MCP server card](https://yourenevergonnabelieveit.com/.well-known/mcp/server-card.json)
- [About and contact](https://yourenevergonnabelieveit.com/about)
- [Privacy](https://yourenevergonnabelieveit.com/privacy)
