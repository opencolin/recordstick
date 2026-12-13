"""DJ4EVA library MCP server: lets Claude, ChatGPT or Codex search a DJ's own library and build themed playlists.

Runs locally over stdio. Library tools read export.pdb read-only and write playlist files to
~/DJ4EVA/playlists. The stick tools can back up a stick, check it, add a playlist to it and restore a
backup; the two that change the stick need confirm=true and back the stick up first.
"""
from __future__ import annotations

import os
from typing import Annotated

import functools

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import stick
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
Never claim a track fits a theme because of how it sounds: this server only sees text metadata.

USB stick tools: check_stick and backup_stick are safe any time. put_playlist_on_stick and
restore_stick_backup change the stick: first tell the DJ exactly what will change (stick, playlist name,
track count, or which backup), get a clear yes, then call with confirm=true. Every write backs up the
stick's database first and puts it back automatically if a check fails."""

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


def _plain_errors(fn):
    """Show stick and writer errors to the AI as a plain message, not a traceback."""
    @functools.wraps(fn)
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except (stick.StickError, stick.PdbWriteError, ValueError, OSError) as e:
            raise ToolError(str(e)) from e
    return wrap


def _stick_root(root: str | None) -> str:
    return str(stick.resolve_root(root))


@mcp.tool()
@_plain_errors
def list_sticks() -> dict:
    """Mounted USB sticks that hold a rekordbox library, with free space, plus the default stick (DJ4EVA_ROOT)."""
    return {"sticks": stick.find_sticks(), "default": os.environ.get("DJ4EVA_ROOT", "")}


@mcp.tool()
@_plain_errors
def check_stick(root: Annotated[str | None, Field(description="Stick mount point; default DJ4EVA_ROOT or the only stick mounted")] = None) -> dict:
    """Health check, read-only: tracks whose audio or analysis file is missing, playlist entries pointing at
    tracks that don't exist, orphan playlists, free space."""
    return stick.check(_stick_root(root))


@mcp.tool()
@_plain_errors
def backup_stick(
    root: Annotated[str | None, Field(description="Stick mount point; default DJ4EVA_ROOT or the only stick mounted")] = None,
    full: Annotated[bool, Field(description="Copy all of PIONEER/ (analysis files and artwork too, can be GBs) instead of just the database folder")] = False,
    note: str = "",
) -> dict:
    """Back up the stick to this computer (~/DJ4EVA/backups) with a checksum for every file. Never writes to the stick."""
    return stick.backup(_stick_root(root), full=full, note=note)


@mcp.tool()
@_plain_errors
def list_stick_backups() -> list[dict]:
    """Backups made by this server, newest first."""
    return stick.list_backups()


@mcp.tool()
@_plain_errors
def put_playlist_on_stick(
    name: Annotated[str, Field(description="Playlist name as it will show on the player")],
    ids: Annotated[list[int], Field(description="Track ids in play order (from this library)")],
    confirm: Annotated[bool, Field(description="true only after the DJ said yes to this exact change")] = False,
    root: Annotated[str | None, Field(description="Stick mount point; default DJ4EVA_ROOT or the only stick mounted")] = None,
) -> dict:
    """Add a playlist to the USB stick's rekordbox database so it shows up on CDJs and XDJs. Tracks must
    already be on the stick. Backs up the database first, verifies the new file, reads it back, and restores
    the backup if anything fails. Ask the DJ before calling; pass confirm=true only after they agree."""
    r = _stick_root(root)
    tracks = lib().get(ids)
    if len(tracks) != len(ids):
        raise ValueError("some ids are not in the library")
    if not confirm:
        return {"needs_confirmation": True, "stick": r, "playlist": name, "tracks": len(ids),
                "message": "Ask the DJ to confirm, then call again with confirm=true."}
    out = stick.put_playlist(r, name, [t["path"] for t in tracks])
    if os.path.abspath(lib().pdb_path).startswith(os.path.abspath(r)):
        lib().reload()
    return out


@mcp.tool()
@_plain_errors
def restore_stick_backup(
    backup: Annotated[str, Field(description="Backup folder name or path from list_stick_backups (must be in ~/DJ4EVA/backups)")],
    confirm: Annotated[bool, Field(description="true only after the DJ said yes")] = False,
    root: Annotated[str | None, Field(description="Stick mount point; default DJ4EVA_ROOT or the only stick mounted")] = None,
) -> dict:
    """Put a backup back on the stick, overwriting those files. Ask the DJ first; confirm=true only after they agree."""
    r = _stick_root(root)
    if not confirm:
        return {"needs_confirmation": True, "stick": r, "backup": backup,
                "message": "This overwrites the stick's files with the backup. Ask the DJ, then call with confirm=true."}
    return stick.restore(backup, r)


def main():
    """stdio by default (Claude Desktop, Claude Code, Codex, Cursor).

    --http [port] serves streamable HTTP for clients such as ChatGPT that need a URL. The endpoint path carries a
    random secret (printed at startup; set DJ4EVA_HTTP_SECRET to keep one across restarts), so a tunnel address
    alone is not enough to reach it. save_playlist is off over HTTP unless --allow-save is given; the tools that
change a USB stick are off unless --allow-stick-writes is given.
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
    if "--allow-stick-writes" not in sys.argv:
        mcp.remove_tool("put_playlist_on_stick")
        mcp.remove_tool("restore_stick_backup")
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
