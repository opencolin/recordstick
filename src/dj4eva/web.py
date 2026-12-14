"""Glue for the web app, which runs this package in the browser under Pyodide.

The browser reads the stick with the File System Access API and copies PIONEER/rekordbox/export.pdb into
Pyodide's in-memory file system at <root>/PIONEER/rekordbox/export.pdb. Everything here works on that copy.
Results go back to JavaScript as JSON strings; new database bytes go back as a file in the same in-memory
file system (PENDING), which JavaScript reads, backs up the stick, writes and checks.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import browse as _browse, onelibrary, stick
from .library import Library
from .pdb import Pdb
from .pdbwrite import PdbWriteError

_root = Path("/stick")
_lib: Library | None = None
_mirror: list = []      # the planned change, in exportLibrary.db terms (name paths)
PENDING = "pending-export.pdb"


def _pdb() -> Path:
    return _root / "PIONEER" / "rekordbox" / "export.pdb"


def load(root: str = "/stick") -> str:
    """(Re)load the library from <root>/PIONEER/rekordbox/export.pdb. Returns the overview as JSON."""
    global _root, _lib
    _root = Path(root)
    (_root / "Contents").mkdir(parents=True, exist_ok=True)  # so the overview says the stick is there
    _lib = Library(str(_pdb()), str(_root), str(_root.parent / "dj4eva-out"))
    return json.dumps(_lib.overview(), ensure_ascii=False)


def lib() -> Library:
    if _lib is None:
        raise RuntimeError("no stick loaded")
    return _lib


def _ids_to_paths(ids) -> list[str]:
    ids = [int(i) for i in ids]
    missing = [i for i in ids if i not in lib().tracks]
    if missing:
        raise ValueError(f"some ids are not on this stick: {missing[:5]}")
    return [lib().tracks[i].file_path for i in ids]


def _changes_to_ops(changes: list[dict]) -> list[dict]:
    ops = []
    for c in changes:
        c = dict(c)
        if "ids" in c:
            c["tracks"] = _ids_to_paths(c.pop("ids"))
        ops.append(c)
    return ops


def plan_change(changes_json: str) -> str:
    """Work out a playlist change. On success the new bytes are written to <root>/PENDING."""
    global _mirror
    out = stick.plan_playlist_change(_pdb().read_bytes(), _changes_to_ops(json.loads(changes_json)))
    _mirror = out["mirror"] if out["new"] is not None else []
    pending = _root / PENDING
    if out["new"] is None:
        pending.unlink(missing_ok=True)
        return json.dumps({"changed": False, "changes": out["changes"]})
    pending.write_bytes(out["new"])
    return json.dumps({"changed": True, "changes": out["changes"], "pages_changed": sorted(out["touched"]),
                       "bytes": len(out["new"])})


def browse(req_json: str = "{}") -> str:
    """One level of the stick screen (see browse.py), as JSON."""
    return json.dumps(_browse.browse(lib(), _pdb().read_bytes(), json.loads(req_json or "{}")), ensure_ascii=False)


def summary() -> str:
    return json.dumps(_browse.summary(lib(), _pdb().read_bytes()))


def deck_data(track_id) -> str:
    """Cues, beat grid and waveforms for one track (its analysis files must be copied in first)."""
    from . import anlz
    t = lib().tracks[int(track_id)]
    f = lib().anlz_file(t)
    if f is None:
        return json.dumps({"available": False})
    return json.dumps({"available": True, **anlz.read(f), **anlz.waveforms(f)})


def playlist_tracks(pid) -> str:
    """One playlist's tracks in the order the player plays them, as JSON."""
    _tree, lists, _order = stick.playlist_state(_pdb().read_bytes())
    ids = [i for i in lists.get(int(pid), []) if i in lib().tracks]
    return json.dumps(lib().get(ids), ensure_ascii=False)


def onelib_key() -> str:
    """The passphrase every rekordbox stick uses for exportLibrary.db (the browser decrypts with it)."""
    from .third_party.djsync._key import get_default_key
    return get_default_key()


def sync_onelib(plain_path: str) -> str:
    """Bring a decrypted copy of exportLibrary.db along with the planned change, in place.

    First it adds any folders and playlists the stick's current export.pdb has and exportLibrary.db lacks; then it
    applies the planned change itself. It never deletes or rewrites anything else. Returns what changed as JSON."""
    nodes, lists, _order = onelibrary.pdb_playlists(_pdb().read_bytes())
    path = Path(plain_path)
    raw = bytearray(path.read_bytes())
    if raw[:16] != b"SQLite format 3\x00":
        raise ValueError("exportLibrary.db didn't decrypt to a SQLite database")
    wal = raw[18:20]
    raw[18:20] = b"\x01\x01"          # WAL needs shared memory the browser doesn't have; the stick has no -wal file
    path.write_bytes(bytes(raw))
    conn = onelibrary.connect(path, plain=True)
    try:
        have = onelibrary.state(conn)
    finally:
        conn.close()
    steps, said = onelibrary.catch_up_steps(have, nodes, lists)
    steps += list(_mirror)
    done, skipped = onelibrary.apply_file(path, steps, plain=True) if steps else ([], [])
    said += [onelibrary.describe(s) for s in _mirror]
    raw = bytearray(path.read_bytes())
    raw[18:20] = wal
    path.write_bytes(bytes(raw))
    return json.dumps({"changed": bool(done), "changes": said if done else [], "skipped": skipped})


def check_written(path: str) -> str:
    """After a write: the bytes read back from the stick must equal what was planned and still parse."""
    got = Path(path).read_bytes()
    want = (_root / PENDING).read_bytes()
    if got != want:
        raise stick.StickError("the stick returned different bytes than were written")
    tracks = len(Pdb(got).tracks())
    if tracks != len(lib().tracks):
        raise stick.StickError(f"track count changed from {len(lib().tracks)} to {tracks}")
    return json.dumps({"ok": True, "tracks": tracks})


def briefs(ids_json: str) -> str:
    """Title, artist, BPM, key and so on for these track ids, for results the browser works out itself."""
    tracks = lib().tracks
    return json.dumps([lib().brief(tracks[int(i)]) for i in json.loads(ids_json) if int(i) in tracks], ensure_ascii=False)


def track_files() -> str:
    """Every track's audio and analysis path, for the browser's file check."""
    return json.dumps([{"id": t.id, "title": t.title, "artist": t.artist, "file": t.file_path, "anlz": t.analyze_path}
                       for t in lib().tracks.values()], ensure_ascii=False)


TOOLS = {
    "library_overview": lambda: lib().overview(),
    "search_tracks": lambda query="", artist="", genres=None, bpm_min=None, bpm_max=None, keys=None, limit=50:
        lib().search(query, artist, genres, bpm_min, bpm_max, keys, limit),
    "find_theme_tracks": lambda theme, extra_terms=None, weak_terms=None, exclude_terms=None, use_built_in=True,
                                genres=None, bpm_min=None, bpm_max=None, include_maybe=True, limit=150:
        lib().theme_tracks(theme, extra_terms, weak_terms, exclude_terms, use_built_in, genres, bpm_min, bpm_max,
                           include_maybe, limit),
    "get_tracks": lambda ids: lib().get([int(i) for i in ids]),
    "order_for_mixing": lambda ids, start="lowest_bpm": lib().order([int(i) for i in ids], start),
    "list_stick_playlists": lambda: stick.list_playlists(_root),
    # The browser copies the tracks' analysis files into the in-memory stick before calling this.
    "get_track_cues": lambda ids: lib().cues([int(i) for i in ids]),
    "plan_transition": lambda from_id, to_id, bars=None, type=None: lib().transition(from_id, to_id, bars, type),
    "find_tracks_without_cues": lambda ids=None, limit=100: lib().without_cues([int(i) for i in ids] if ids else None, limit),
    # File sizes are unknown in the browser, so "largest file" plays no part in which copy to keep.
    "find_duplicates": lambda ids=None, limit=50: lib().duplicates([int(i) for i in ids] if ids else None, limit),
}


def call(name: str, args_json: str = "{}") -> str:
    """Run a read-only tool. Errors come back as {"error": ...} for the model to read."""
    if name not in TOOLS:
        return json.dumps({"error": f"unknown tool {name}"})
    try:
        out = TOOLS[name](**json.loads(args_json or "{}"))
    except (stick.StickError, PdbWriteError, ValueError, KeyError, TypeError, RuntimeError) as e:
        out = {"error": str(e)}
    return json.dumps(out, ensure_ascii=False, default=str)
