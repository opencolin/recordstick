# Agent instructions: DJ4EVA library MCP server

Use these tools when the user wants to explore or build playlists from music they already own on a rekordbox USB stick.

## Building a themed playlist

1. Call `library_overview` once to learn the library's size, genres and BPM range.
2. Call `find_theme_tracks` with the theme. If the theme has no built-in lexicon, or results are thin, pass `extra_terms` (20-60 words and phrases that signal the theme in titles, album names and genres, in several languages), `weak_terms` for words that only sometimes fit, and `exclude_terms` for false friends (for example "santa monica" for Christmas).
3. Keep every `strong` track. Judge each `album_only` and `maybe` track yourself from its title, artist, album and reasons. Album-only hits are often label compilations whose tracks have nothing to do with the theme.
4. Tell the user what you kept, what you dropped and why, and the total length. If it falls short of what they asked for, say so instead of padding silently.
5. Only after the user agrees, call `save_playlist`. It orders tracks for mixing by default.

## Rules

- Never claim a track fits because of how it sounds: the server sees text metadata only.
- The server never writes to the USB stick. Putting a playlist on the stick is a separate export step using the saved .paths.txt file; tell the user to back up PIONEER/ first.
- Over HTTP, `save_playlist` is disabled unless the server was started with `--allow-save`.
