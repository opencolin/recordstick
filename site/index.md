# You're never gonna believe it by DJ4EVA

Ask Claude for a Christmas set. It digs it out of your USB stick.

An MCP server that reads your rekordbox USB library and lets Claude, ChatGPT or any MCP client search it and build themed playlists, ordered for mixing. Free and open source: https://github.com/opencolin/dj4eva-library

- 15,617 tracks read in 0.1 s; about 0.3 s per theme search (measured on one real library)
- Read-only: it never writes to your stick

## Example: a Christmas playlist

Asked for "a Christmas playlist for a house party, about an hour", Claude called `find_theme_tracks` (119 matches: 8 strong, 6 album only, 105 maybe), kept the 8 real Christmas tracks plus 4 festive house cuts, dropped compilation-only and false hits such as "Santa Monica" and Santana, then saved 12 tracks, 64 minutes, ordered from 112 to 155 BPM.

## Things to ask before your next gig

- Build me 45 minutes for sunrise on the boat, 118 to 122 BPM, warm and melodic.
- Spooky titles only for the first hour of a Halloween night. Nothing over 124 BPM.
- I'm playing Paul Johnson's Santa Claus. What can come next without a key clash?
- Give me a rundown of my stick: biggest genres, BPM spread, and where I'm thin.
- Disco night: anything with boogie, funk or disco in the title or genre. Order it for mixing.
- I'm playing in Brooklyn on Friday. Pull every track about New York.
- Every Daft Punk track and remix I have between 120 and 130 BPM.
- It's pouring outside. Make a rainy-day deep house playlist, about an hour.
- Take these tracks and give me an order that climbs from 120 to 128 with smooth key changes.

## How a themed playlist gets made

1. You name a theme. Twelve themes have built-in word lists; for anything else, the AI writes the list.
2. It searches titles, albums, genres, comments and folders across every genre, with false friends filtered out. Each match says why it matched.
3. The AI judges the doubtful ones and tells you what it dropped and why.
4. You approve; it orders tracks by tempo and Camelot key and saves .m3u8, a USB-ready path list and .json.

## Tools

| Tool | What it does |
|---|---|
| library_overview | Track count, hours, BPM range, genres, keys, playlists on the stick |
| find_theme_tracks | Theme matching with a tier and a reason for each pick |
| search_tracks | Words plus filters: artist, genre, BPM range, Camelot keys |
| order_for_mixing | Mixable order with every transition explained |
| save_playlist | Writes the playlist files, after you approve |
| get_tracks | Full details for any track |
| reload_library | Re-reads export.pdb after a new export |

## Install

Needs uv. Set DJ4EVA_PDB to your stick's PIONEER/rekordbox/export.pdb (or a backup copy).

Claude Desktop (Settings, Developer, Edit Config):

```json
{"mcpServers":{"dj4eva":{"command":"uvx","args":["--from","git+https://github.com/opencolin/dj4eva-library","dj4eva-mcp"],"env":{"DJ4EVA_PDB":"/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb","DJ4EVA_ROOT":"/Volumes/SANDISK USB"}}}}
```

Claude Code:

```bash
claude mcp add dj4eva -e DJ4EVA_PDB="/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb" -e DJ4EVA_ROOT="/Volumes/SANDISK USB" -- uvx --from git+https://github.com/opencolin/dj4eva-library dj4eva-mcp
```

Codex (~/.codex/config.toml):

```toml
[mcp_servers.dj4eva]
command = "uvx"
args = ["--from", "git+https://github.com/opencolin/dj4eva-library", "dj4eva-mcp"]
env = { DJ4EVA_PDB = "/Volumes/SANDISK USB/PIONEER/rekordbox/export.pdb", DJ4EVA_ROOT = "/Volumes/SANDISK USB" }
```

ChatGPT: run `dj4eva-mcp --http` (prints a private /mcp/<secret> path), expose it with `cloudflared tunnel --url http://127.0.0.1:8765`, then add the tunnel URL plus the path as a connector in ChatGPT developer mode with no authentication. Saving is off over HTTP unless started with --allow-save.

## FAQ

- Does it change my USB stick? No. It opens export.pdb read-only and only writes playlist files to its own folder.
- Does my music leave my computer? The server runs locally and never uploads audio. Track names it returns go to the AI client you connect.
- Which sticks work? Sticks exported in the classic rekordbox device format (export.pdb). OneLibrary-only sticks are not supported yet.
- Can it hear tracks? No, metadata only.

More: [llms.txt](https://yourenevergonnabelieveit.com/llms.txt) · [agent instructions](https://yourenevergonnabelieveit.com/agents.md) · [about](https://yourenevergonnabelieveit.com/about) · [privacy](https://yourenevergonnabelieveit.com/privacy)
