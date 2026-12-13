"""DJ4EVA library MCP server: lets Claude, ChatGPT or Codex search a DJ's own library and build themed playlists.

Runs locally over stdio. Reads the stick's export.pdb read-only. The only thing it writes is
playlist files in the playlist folder (default ~/DJ4EVA/playlists).
"""
from __future__ import annotations

import os
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from .library import Library

INSTRUCTIONS = """You are helping a DJ explore the music they already own (a rekordbox USB library).
To build a themed playlist:
1. Call find_theme_tracks with the theme. If there is no built-in lexicon, or the built-in one is thin,
   pass extra_terms: 20-60 words and phrases that signal the theme in titles, album names and genres,
   in several languages, plus weak_terms for words that only sometimes fit, and exclude_terms for false
   friends (e.g. "santa monica" for Christmas).
2. Read the results. "strong" tracks fit by title or genre. Judge every "album_only" and "maybe" track
   yourself from its title, artist, album and reasons; drop the ones that don't really fit.
3. Tell the DJ what you kept, what you dropped and why, and how long it runs.
4. Only when the DJ agrees, call save_playlist with the kept ids. It orders them for mixing by BPM and key.
Never claim a track fits a theme because of how it sounds: this server only sees text metadata."""

mcp = MCPServer("dj4eva-library", instructions=INSTRUCTIONS)
_lib: Library | None = None


def lib() -> Library:
    global _lib
    if _lib is None:
        _lib = Library.from_env()
    return _lib


@mcp.tool()
def library_overview() -> dict:
    """Summary of the DJ's library: track count, hours, BPM range, top genres, keys, playlists already on
    the stick, built-in themes, and where playlists are saved. Call this first."""
    return lib().overview()


@mcp.tool()
def search_tracks(
    query: Annotated[str, Field(description="Words that must all appear in artist/title/album/genre/comment")] = "",
    artist: Annotated[str, Field(description="Part of an artist name")] = "",
    genres: Annotated[list[str] | None, Field(description="Exact genre names, e.g. ['Deep House']")] = None,
    bpm_min: float | None = None,
    bpm_max: float | None = None,
    keys: Annotated[list[str] | None, Field(description="Keys as Camelot (8A) or names (Am)")] = None,
    limit: int = 50,
) -> dict:
    """Plain search of the library with optional filters."""
    return lib().search(query, artist, genres, bpm_min, bpm_max, keys, limit)


@mcp.tool()
def find_theme_tracks(
    theme: Annotated[str, Field(description="The theme, e.g. 'christmas', 'summer sunset', 'songs about New York'")],
    extra_terms: Annotated[list[str] | None, Field(description="Words/phrases that clearly signal the theme. Use * for word endings, e.g. 'christmas*'.")] = None,
    weak_terms: Annotated[list[str] | None, Field(description="Words that only sometimes signal the theme")] = None,
    exclude_terms: Annotated[list[str] | None, Field(description="False friends to ignore, e.g. 'santa monica'")] = None,
    use_built_in: Annotated[bool, Field(description="Also use the built-in lexicon if the theme has one")] = True,
    genres: Annotated[list[str] | None, Field(description="Only these genres")] = None,
    bpm_min: float | None = None,
    bpm_max: float | None = None,
    include_maybe: bool = True,
    limit: int = 150,
) -> dict:
    """Find every track in the library that fits a theme, across all genres, with the reason for each pick.
    Built-in themes: christmas, halloween, new-year, summer, sunset, sunrise, night, new-york, love, space,
    africa, rain. For anything else, pass extra_terms."""
    return lib().theme_tracks(theme, extra_terms, weak_terms, exclude_terms, use_built_in, genres,
                              bpm_min, bpm_max, include_maybe, limit)


@mcp.tool()
def get_tracks(ids: list[int]) -> list[dict]:
    """Full details for tracks by id, including file path and comment."""
    return lib().get(ids)


@mcp.tool()
def order_for_mixing(ids: list[int], start: Annotated[str, Field(description="'lowest_bpm' or 'highest_bpm'")] = "lowest_bpm") -> dict:
    """Order tracks into a mixable sequence: small tempo steps and compatible keys (Camelot). Shows each transition."""
    return lib().order(ids, start)


@mcp.tool()
def save_playlist(
    name: str,
    ids: list[int],
    order_for_mix: bool = True,
    notes: Annotated[str, Field(description="What the playlist is for, kept with the file")] = "",
) -> dict:
    """Save a playlist as .m3u8 (opens in most players), .paths.txt (for the USB stick export) and .json.
    Only call this after the DJ has agreed to the track list."""
    return lib().save_playlist(name, ids, order_for_mix, notes)


@mcp.tool()
def reload_library() -> dict:
    """Re-read export.pdb, e.g. after new music was exported to the stick."""
    lib().reload()
    return {"tracks": len(lib().tracks)}


def main():
    """stdio by default (Claude Desktop, Claude Code, Codex, Cursor).

    --http [port] serves streamable HTTP for clients such as ChatGPT that need a URL. The endpoint path carries a
    random secret (printed at startup; set DJ4EVA_HTTP_SECRET to keep one across restarts), so a tunnel address
    alone is not enough to reach it. save_playlist is off over HTTP unless --allow-save is given.
    """
    import secrets
    import sys
    if "--http" not in sys.argv:
        mcp.run()
        return
    i = sys.argv.index("--http")
    port = int(sys.argv[i + 1]) if len(sys.argv) > i + 1 and sys.argv[i + 1].isdigit() else 8765
    secret = os.environ.get("DJ4EVA_HTTP_SECRET") or secrets.token_urlsafe(24)
    if len(secret) < 16 or not secret.replace("-", "").replace("_", "").isalnum():
        raise SystemExit("DJ4EVA_HTTP_SECRET must be at least 16 letters, digits, - or _")
    if "--allow-save" not in sys.argv:
        mcp.remove_tool("save_playlist")
    lib()  # fail fast if DJ4EVA_PDB is missing
    path = f"/mcp/{secret}"
    print(f"\nDJ4EVA library over HTTP on 127.0.0.1:{port}\n"
          f"Connector URL = your tunnel address + {path}\n"
          f"Keep it private: anyone with it can read your track list while this runs.\n"
          f"Saving playlists is {'ON' if '--allow-save' in sys.argv else 'OFF (add --allow-save to turn it on)'}.\n",
          file=sys.stderr, flush=True)
    mcp.run("streamable-http", host="127.0.0.1", port=port, streamable_http_path=path)


if __name__ == "__main__":
    main()
