"""recordstick MCP server: lets Claude, ChatGPT or Codex search a DJ's own library and build themed playlists.

Runs locally over stdio. Library tools read export.pdb read-only and write playlist files to
~/recordstick/playlists. The stick tools can back up a stick, check it, add a playlist to it and restore a
backup; the two that change the stick need confirm=true and back the stick up first.
"""
from __future__ import annotations

import os
from typing import Annotated

import functools
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import addtracks, stick, trackinfo
from .library import Library
from . import names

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

USB stick tools: list_sticks, check_stick, ready_for_set, list_stick_playlists and backup_stick are safe
any time. put_playlist_on_stick, change_stick_playlists and restore_stick_backup change the stick: first
tell the DJ exactly what will change (stick, playlists, track counts, or which backup), get a clear yes,
then call with confirm=true. Batch related playlist edits into one change_stick_playlists call. Every write
backs up the stick's database first and puts it back automatically if a check fails. Only call eject_stick
when the DJ asks to eject.

Adding music: add_tracks_to_stick copies music files from this computer onto the stick as a new playlist,
analysed (BPM, beat grid, key, waveforms) so players treat it like a rekordbox export. Show the DJ the plan
(files, size, playlist name), get a yes, call with confirm=true, then poll add_tracks_status every 20-30 s
and report progress. Only music the DJ already has on this computer; this server never downloads audio.

Track info: find_messy_tracks finds tracks with broken titles, missing artists or genres. suggest_track_info
looks them up in Deezer and YouTube Music (text metadata only). Show the DJ a short table of current ->
proposed values, let them pick, then call fix_track_info with only the approved edits and confirm=true."""

mcp = MCPServer("recordstick", instructions=INSTRUCTIONS)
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
def get_track_cues(ids: list[int]) -> list[dict]:
    """Hot cues (A-H, with comments and colours), memory cues, loops and the beat grid (first beat, first
    downbeat, tempo) for these tracks, read from their rekordbox analysis files. Use it to plan transitions."""
    return lib().cues(ids)


@mcp.tool()
def plan_transition(
    from_id: Annotated[int, Field(description="The track playing now (outgoing)")],
    to_id: Annotated[int, Field(description="The next track (incoming)")],
    bars: Annotated[int | None, Field(description="Blend length in bars; default chosen from tempo and key")] = None,
    type: Annotated[str | None, Field(description="bass_swap, eq_blend, echo_out or crossfade; default chosen automatically")] = None,
) -> dict:
    """Plan a DJ transition between two tracks from their rekordbox beat grids, cues, tempos and keys: where the
    blend starts (on a phrase line), where the next track comes in, how many bars, which EQ and crossfader moves
    on which bar, and why. Read-only: it explains a mix, it doesn't play one."""
    return lib().transition(from_id, to_id, bars, type)


@mcp.tool()
def find_tracks_without_cues(
    ids: Annotated[list[int] | None, Field(description="Only check these tracks (e.g. a playlist); default: whole library")] = None,
    limit: int = 100,
) -> dict:
    """Which tracks have no hot or memory cues yet, so the DJ knows what to prepare before a gig."""
    return lib().without_cues(ids, limit)


@mcp.tool()
def find_duplicates(
    ids: Annotated[list[int] | None, Field(description="Only check these tracks; default: whole library")] = None,
    limit: int = 50,
) -> dict:
    """The same song stored more than once (same artist and title, lengths within 3 s), with which copy to
    keep and why: in a playlist, has cues, lossless, largest file. Read-only."""
    return lib().duplicates(ids, limit)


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
        except (stick.StickError, stick.PdbWriteError, addtracks.AddTracksError, trackinfo.TrackInfoError,
                ValueError, OSError) as e:
            raise ToolError(str(e)) from e
    return wrap


def _stick_root(root: str | None) -> str:
    return str(stick.resolve_root(root))


@mcp.tool()
@_plain_errors
def list_sticks() -> dict:
    """Mounted USB sticks that hold a rekordbox library, with free space, plus the default stick (RECORDSTICK_ROOT)."""
    return {"sticks": stick.find_sticks(), "default": names.env("ROOT", "")}


@mcp.tool()
@_plain_errors
def check_stick(root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None) -> dict:
    """Health check, read-only: tracks whose audio or analysis file is missing, playlist entries pointing at
    tracks that don't exist, orphan playlists, free space."""
    return stick.check(_stick_root(root))


@mcp.tool()
@_plain_errors
def ready_for_set(
    playlists: Annotated[list[str] | None, Field(description="Only check the tracks in these playlists (names); default: whole stick")] = None,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Pre-gig check, read-only: what would fail at the venue (missing audio, formats no player reads,
    broken playlists) and what's worth a look (FLAC on older players, no waveform or beat grid, no BPM,
    filesystem and partition scheme, free space)."""
    return stick.ready_for_set(_stick_root(root), playlists)


@mcp.tool()
@_plain_errors
def backup_stick(
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
    full: Annotated[bool, Field(description="Copy all of PIONEER/ (analysis files and artwork too, can be GBs) instead of just the database folder")] = False,
    note: str = "",
) -> dict:
    """Back up the stick to this computer (~/recordstick/backups) with a checksum for every file. Never writes to the stick."""
    return stick.backup(_stick_root(root), full=full, note=note)


@mcp.tool()
@_plain_errors
def eject_stick(root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None) -> dict:
    """Safely eject the stick (flushes writes) so the DJ can unplug it. Only call when the DJ asks to eject."""
    r = _stick_root(root)
    return stick.eject(r)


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
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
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
def list_stick_playlists(root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None) -> dict:
    """The playlists and folders on the stick, as the player shows them, with ids and track counts."""
    return stick.list_playlists(_stick_root(root))


@mcp.tool()
@_plain_errors
def change_stick_playlists(
    changes: Annotated[list[dict], Field(description=(
        "Changes applied in order, as one write. Each is an object with 'op' and its fields: "
        "create {name, ids, folder?, position?}; create_folder {name, folder?}; rename {target, name}; "
        "delete {target, recursive?}; set_tracks {target, ids}; add_tracks {target, ids, position?}; "
        "remove_tracks {target, ids}; move {target, folder, position?}. target and folder are an id from "
        "list_stick_playlists, a name, or a path like 'Gigs/Friday'; folder null = top level. ids are "
        "track ids from this library, in play order. position is 0-based."))],
    confirm: Annotated[bool, Field(description="true only after the DJ said yes to these exact changes")] = False,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Edit playlists on the USB stick: create, rename, delete, reorder, add or remove tracks, folders, move.
    All changes go in as one write with one backup, verified against the expected result before the stick is
    touched; if anything fails the backup goes back. Tracks must already be on the stick. Describe the changes
    to the DJ first; pass confirm=true only after they agree."""
    r = _stick_root(root)
    ops = []
    for c in changes:
        c = dict(c)
        if "ids" in c:
            ids = [int(i) for i in c.pop("ids")]
            tracks = lib().get(ids)
            if len(tracks) != len(ids):
                raise ValueError(f"some ids are not in the library: {[i for i in ids if i not in lib().tracks][:5]}")
            c["tracks"] = [t["path"] for t in tracks]
        ops.append(c)
    if not confirm:
        return {"needs_confirmation": True, "stick": r, "changes": changes,
                "message": "Tell the DJ exactly what will change, then call again with confirm=true."}
    out = stick.change_playlists(r, ops)
    if os.path.abspath(lib().pdb_path).startswith(os.path.abspath(r)):
        lib().reload()
    return out


@mcp.tool()
@_plain_errors
def restore_stick_backup(
    backup: Annotated[str, Field(description="Backup folder name or path from list_stick_backups (must be in ~/recordstick/backups)")],
    confirm: Annotated[bool, Field(description="true only after the DJ said yes")] = False,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Put a backup back on the stick, overwriting those files. Ask the DJ first; confirm=true only after they agree."""
    r = _stick_root(root)
    if not confirm:
        return {"needs_confirmation": True, "stick": r, "backup": backup,
                "message": "This overwrites the stick's files with the backup. Ask the DJ, then call with confirm=true."}
    return stick.restore(backup, r)


@mcp.tool()
@_plain_errors
def add_tracks_to_stick(
    files: Annotated[list[str], Field(description="Absolute paths of music files on this computer (mp3, m4a/aac, wav, aiff, flac)")],
    playlist: Annotated[str, Field(description="Name of the new playlist they go into on the stick")],
    confirm: Annotated[bool, Field(description="true only after the DJ said yes to this exact copy")] = False,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Copy music from this computer onto the stick as a new playlist, with analysis files (BPM, beat grid,
    key, waveforms) so CDJs and XDJs play it like a rekordbox export. Adds only: everything already on the
    stick stays as it is, and that is checked afterwards. Backs up PIONEER/ first and puts it back if
    anything fails. Runs in the background: returns a job_id for add_tracks_status. Without confirm it only
    checks the files and free space."""
    r = _stick_root(root)
    if not confirm:
        p = addtracks.plan(r, files, playlist)
        addtracks.driver_path()
        return {"needs_confirmation": True, **p,
                "message": "Tell the DJ what will be copied, then call again with confirm=true."}
    return addtracks.start(r, files, playlist)


@mcp.tool()
@_plain_errors
def add_tracks_status(job_id: str) -> dict:
    """Progress of an add_tracks_to_stick job: step, tracks analysed, and the result or error when finished."""
    out = addtracks.status(job_id)
    if out["state"] == "done" and os.path.abspath(lib().pdb_path).startswith(os.path.abspath(out["stick"])):
        lib().reload()
    return out


@mcp.tool()
@_plain_errors
def find_messy_tracks(
    limit: Annotated[int, Field(description="Most tracks to list")] = 50,
    ids: Annotated[list[int] | None, Field(description="Only check these track ids")] = None,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Read-only: tracks on the stick with messy info (HTML codes like &#39;, 'Artist - Title' in the title,
    '(Official Video)', missing artist or genre, file-name titles), with fixes worked out from the text."""
    return trackinfo.find_messy(_stick_root(root), limit, ids)


@mcp.tool()
@_plain_errors
def suggest_track_info(
    ids: Annotated[list[int], Field(description="Track ids to look up (up to 50)")],
    sources: Annotated[list[str] | None, Field(description="'deezer' and/or 'ytmusic'; default both")] = None,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Look tracks up in Deezer and YouTube Music by title and artist and propose title, artist, album and
    genre. Fetches text metadata only, never audio. Changes nothing."""
    return trackinfo.suggest(_stick_root(root), ids, sources)


@mcp.tool()
@_plain_errors
def fix_track_info(
    edits: Annotated[list[dict], Field(description="Approved edits: {id, title?, artist?, album?, genre?}")],
    confirm: Annotated[bool, Field(description="true only after the DJ approved these exact edits")] = False,
    root: Annotated[str | None, Field(description="Stick mount point; default RECORDSTICK_ROOT or the only stick mounted")] = None,
) -> dict:
    """Write approved title, artist, album and genre edits to the stick (export.pdb and exportLibrary.db) as
    one verified write. Backs up first; puts the backup back if any check fails."""
    r = _stick_root(root)
    if not confirm:
        new, done, added = trackinfo.plan_edits(stick.pdb_path(Path(r)).read_bytes(), edits)
        return {"needs_confirmation": True, "stick": r, "edits": done, "new_names": added,
                "message": "Show the DJ these edits, then call again with confirm=true."}
    out = trackinfo.apply(r, edits)
    if os.path.abspath(lib().pdb_path).startswith(os.path.abspath(r)):
        lib().reload()
    return out


def main():
    """stdio by default (Claude Desktop, Claude Code, Codex, Cursor).

    --http [port] serves streamable HTTP for clients such as ChatGPT that need a URL. The endpoint path carries a
    random secret (printed at startup; set RECORDSTICK_HTTP_SECRET to keep one across restarts), so a tunnel address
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
    secret = names.env("HTTP_SECRET") or secrets.token_urlsafe(24)
    if len(secret) < 16 or not secret.replace("-", "").replace("_", "").isalnum():
        raise SystemExit("RECORDSTICK_HTTP_SECRET must be at least 16 letters, digits, - or _")
    if "--allow-save" not in sys.argv:
        mcp.remove_tool("save_playlist")
    if "--allow-stick-writes" not in sys.argv:
        mcp.remove_tool("put_playlist_on_stick")
        mcp.remove_tool("change_stick_playlists")
        mcp.remove_tool("eject_stick")
        mcp.remove_tool("restore_stick_backup")
    lib()  # fail fast if RECORDSTICK_PDB is missing
    path = f"/mcp/{secret}"
    print(f"\nrecordstick over HTTP on 127.0.0.1:{port}\n"
          f"Connector URL = your tunnel address + {path}\n"
          f"Keep it private: anyone with it can read your track list while this runs.\n"
          f"Saving playlists is {'ON' if '--allow-save' in sys.argv else 'OFF (add --allow-save to turn it on)'}.\n",
          file=sys.stderr, flush=True)
    mcp.run("streamable-http", host="127.0.0.1", port=port, streamable_http_path=path)


if __name__ == "__main__":
    main()
