"""Playlists in exportLibrary.db (rekordbox "OneLibrary"), read by newer players such as the CDJ-3000X,
XDJ-AZ and Opus Quad. Older players, the XDJ-XZ among them, read export.pdb instead.

The database is SQLite encrypted with SQLCipher, using one key shared by every rekordbox stick
(third_party/djsync/_key.py). The playlist SQL is adapted from DJSync's djsync/db/library/playlists.py,
Copyright (C) 2026 Pikkol0, GPL-3.0 (see third_party/djsync/).

Changes are mirrored from the export.pdb operations by name path ("Gigs/Friday"), because the two databases
number their playlists differently. Every change is first applied to a plain-Python model of the expected
result; the SQL runs on a copy off the stick, and the copy must match the model before it is written back.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from .third_party.djsync._key import get_default_key

PLAYLIST, FOLDER = 0, 1


def connect(path: str | Path, plain: bool = False):
    """Open exportLibrary.db. plain=True: a copy already decrypted (the web app decrypts it in the browser)."""
    if plain:
        import sqlite3
        return sqlite3.connect(str(path), timeout=10, isolation_level=None)
    from sqlcipher3 import dbapi2 as sqlcipher
    conn = sqlcipher.connect(str(path), timeout=10, isolation_level=None)
    conn.execute(f"PRAGMA key = '{get_default_key()}'")
    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # fails here if the key is wrong
    return conn


class Model:
    """Playlist tree keyed by name path: what the database should look like."""

    def __init__(self, nodes: dict, lists: dict, order: dict, known_tracks: set):
        self.nodes = nodes          # {path tuple: is_folder}
        self.lists = lists          # {path tuple: [track file paths]}
        self.order = order          # {parent path tuple: [child names in player order]}
        self.known = known_tracks   # track file paths the database has
        self.skipped: list[str] = []

    def copy(self) -> "Model":
        return Model(dict(self.nodes), {k: list(v) for k, v in self.lists.items()},
                     {k: list(v) for k, v in self.order.items()}, self.known)

    def _skip(self, why: str) -> bool:
        self.skipped.append(why)
        return False

    def _tracks_ok(self, tracks) -> bool:
        missing = [t for t in tracks if t not in self.known]
        return not missing or self._skip(f"{len(missing)} track(s) are not in exportLibrary.db, e.g. {missing[0]}")

    def create(self, parent: tuple, name: str, folder: bool, tracks: list, position=None) -> bool:
        if parent and not self.nodes.get(parent):
            return self._skip(f"folder {'/'.join(parent)!r} is not in exportLibrary.db")
        if parent + (name,) in self.nodes:
            return self._skip(f"{'/'.join(parent + (name,))!r} already exists in exportLibrary.db")
        if not self._tracks_ok(tracks):
            return False
        self.nodes[parent + (name,)] = folder
        if tracks:
            self.lists[parent + (name,)] = list(tracks)
        kids = self.order.setdefault(parent, [])
        kids.insert(len(kids) if position is None else max(0, min(position, len(kids))), name)
        return True

    def _exists(self, path: tuple) -> bool:
        return path in self.nodes or self._skip(f"{'/'.join(path)!r} is not in exportLibrary.db")

    def rename(self, path: tuple, name: str) -> bool:
        if not self._exists(path):
            return False
        new = path[:-1] + (name,)
        if new in self.nodes:
            return self._skip(f"{'/'.join(new)!r} already exists in exportLibrary.db")
        self._repath(path, new)
        kids = self.order[path[:-1]]
        kids[kids.index(path[-1])] = name
        return True

    def _repath(self, old: tuple, new: tuple) -> None:
        n = len(old)
        for d in (self.nodes, self.lists, self.order):
            for k in [k for k in d if k[:n] == old]:
                d[new + k[n:]] = d.pop(k)

    def delete(self, path: tuple) -> bool:
        if not self._exists(path):
            return False
        n = len(path)
        for d in (self.nodes, self.lists, self.order):
            for k in [k for k in d if k[:n] == path]:
                d.pop(k)
        self.order[path[:-1]].remove(path[-1])
        return True

    def set_tracks(self, path: tuple, tracks: list) -> bool:
        if not self._exists(path) or not self._tracks_ok(tracks):
            return False
        if self.nodes[path]:
            return self._skip(f"{'/'.join(path)!r} is a folder in exportLibrary.db")
        self.lists[path] = list(tracks)
        if not tracks:
            self.lists.pop(path)
        return True

    def move(self, path: tuple, parent: tuple, position=None) -> bool:
        if not self._exists(path):
            return False
        if parent and not self.nodes.get(parent):
            return self._skip(f"folder {'/'.join(parent)!r} is not in exportLibrary.db")
        new = parent + (path[-1],)
        if new != path and new in self.nodes:
            return self._skip(f"{'/'.join(new)!r} already exists in exportLibrary.db")
        self.order[path[:-1]].remove(path[-1])
        self._repath(path, new)
        kids = self.order.setdefault(parent, [])
        kids.insert(len(kids) if position is None else max(0, min(position, len(kids))), path[-1])
        return True


def state(conn) -> Model:
    rows = conn.execute("SELECT playlist_id, name, attribute, COALESCE(playlist_id_parent, 0), sequenceNo "
                        "FROM playlist").fetchall()
    by_id = {r[0]: r for r in rows}

    def path(pid: int) -> tuple:
        out, seen = [], set()
        while pid and pid in by_id and pid not in seen:
            seen.add(pid)
            out.append(by_id[pid][1])
            pid = by_id[pid][3]
        return tuple(reversed(out))

    nodes = {path(r[0]): r[2] == FOLDER for r in rows if r[2] in (PLAYLIST, FOLDER)}
    order: dict = {}
    for r in sorted(rows, key=lambda r: (r[4], r[0])):
        if r[2] in (PLAYLIST, FOLDER):
            order.setdefault(path(r[3]), []).append(r[1])
    lists: dict = {}
    for pid, p in conn.execute("SELECT pc.playlist_id, c.path FROM playlist_content pc "
                               "JOIN content c ON c.content_id = pc.content_id "
                               "ORDER BY pc.playlist_id, pc.sequenceNo, pc.rowid"):
        if pid in by_id:
            lists.setdefault(path(pid), []).append(p)
    known = {r[0] for r in conn.execute("SELECT path FROM content")}
    return Model(nodes, lists, order, known)


class Writer:
    """Runs the SQL for one Model step (only called after the model accepted it)."""

    def __init__(self, conn):
        self.c = conn

    def _id(self, path: tuple) -> int:
        pid = 0
        for name in path:
            row = self.c.execute("SELECT playlist_id FROM playlist WHERE name = ? AND COALESCE(playlist_id_parent,0) = ? "
                                 "AND attribute IN (0, 1)", (name, pid)).fetchall()
            if len(row) != 1:
                raise ValueError(f"cannot find {'/'.join(path)!r} in exportLibrary.db")
            pid = row[0][0]
        return pid

    def _cids(self, tracks: list) -> list[int]:
        out = []
        for t in tracks:
            row = self.c.execute("SELECT content_id FROM content WHERE path = ? ORDER BY content_id LIMIT 1", (t,)).fetchone()
            out.append(row[0])
        return out

    def _place(self, pid: int, parent: int, position) -> None:
        kids = [r[0] for r in self.c.execute(
            "SELECT playlist_id FROM playlist WHERE COALESCE(playlist_id_parent,0) = ? AND playlist_id != ? "
            "AND attribute IN (0, 1) ORDER BY sequenceNo, playlist_id", (parent, pid))]
        kids.insert(len(kids) if position is None else max(0, min(position, len(kids))), pid)
        for n, k in enumerate(kids):
            self.c.execute("UPDATE playlist SET sequenceNo = ? WHERE playlist_id = ?", (n, k))

    def create(self, parent: tuple, name: str, folder: bool, tracks: list, position=None) -> None:
        par = self._id(parent)
        seq = self.c.execute("SELECT COALESCE(MAX(sequenceNo), 0) + 1 FROM playlist "
                             "WHERE COALESCE(playlist_id_parent,0) = ?", (par,)).fetchone()[0]
        pid = self.c.execute("INSERT INTO playlist (sequenceNo, name, image_id, attribute, playlist_id_parent) "
                             "VALUES (?, ?, NULL, ?, ?)", (seq, name, FOLDER if folder else PLAYLIST, par)).lastrowid
        self.set_tracks(parent + (name,), tracks, pid=pid)
        if position is not None:
            self._place(pid, par, position)

    def rename(self, path: tuple, name: str) -> None:
        self.c.execute("UPDATE playlist SET name = ? WHERE playlist_id = ?", (name, self._id(path)))

    def delete(self, path: tuple) -> None:
        doomed = frontier = [self._id(path)]
        while frontier:
            marks = ",".join("?" * len(frontier))
            frontier = [r[0] for r in self.c.execute(
                f"SELECT playlist_id FROM playlist WHERE playlist_id_parent IN ({marks})", frontier)]
            doomed = doomed + frontier
        marks = ",".join("?" * len(doomed))
        self.c.execute(f"DELETE FROM playlist_content WHERE playlist_id IN ({marks})", doomed)
        self.c.execute(f"DELETE FROM playlist WHERE playlist_id IN ({marks})", doomed)

    def set_tracks(self, path: tuple, tracks: list, pid: int | None = None) -> None:
        pid = pid or self._id(path)
        self.c.execute("DELETE FROM playlist_content WHERE playlist_id = ?", (pid,))
        self.c.executemany("INSERT INTO playlist_content (playlist_id, content_id, sequenceNo) VALUES (?, ?, ?)",
                           [(pid, cid, n) for n, cid in enumerate(self._cids(tracks), 1)])

    def move(self, path: tuple, parent: tuple, position=None) -> None:
        pid, par = self._id(path), self._id(parent)
        self.c.execute("UPDATE playlist SET playlist_id_parent = ? WHERE playlist_id = ?", (par, pid))
        self._place(pid, par, position)


def same(a: Model, b: Model) -> bool:
    return a.nodes == b.nodes and a.lists == b.lists and \
        {k: v for k, v in a.order.items() if v} == {k: v for k, v in b.order.items() if v}


def apply(db_dir: Path, steps: list[tuple], workdir: Path) -> tuple[bytes, list[str], list[str]] | None:
    """Apply (method, args) steps to a copy of exportLibrary.db (with its -wal) in workdir.

    Returns (new database bytes, done, skipped), or None when the stick has no exportLibrary.db."""
    src = db_dir / "exportLibrary.db"
    if not src.is_file():
        return None
    tmp = workdir / "exportLibrary.db"
    shutil.copy2(src, tmp)
    for ext in ("-wal",):
        if (db_dir / f"exportLibrary.db{ext}").is_file():
            shutil.copy2(db_dir / f"exportLibrary.db{ext}", workdir / f"exportLibrary.db{ext}")
    done, skipped = apply_file(tmp, steps)
    for ext in ("-wal", "-shm"):
        p = workdir / f"exportLibrary.db{ext}"
        if p.exists() and p.stat().st_size:
            raise ValueError("exportLibrary.db did not fold its journal back in")
        p.unlink(missing_ok=True)
    return tmp.read_bytes(), done, skipped


def apply_file(path: Path, steps: list[tuple], plain: bool = False) -> tuple[list[str], list[str]]:
    """Apply (method, args) steps to the database file at path, in place, and check the result."""
    conn = connect(path, plain)
    try:
        before = state(conn)
        model, done = before.copy(), []
        sql = Writer(conn)
        conn.execute("BEGIN IMMEDIATE")
        for method, args in steps:
            if getattr(model, method)(*args):
                getattr(sql, method)(*args)
                done.append(method)
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after = state(conn)
        if not same(after, model):
            raise ValueError("exportLibrary.db does not match the expected playlists after the change")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"exportLibrary.db integrity check failed: {integrity}")
    finally:
        conn.close()
    return done, model.skipped


def pdb_playlists(pdb_bytes: bytes) -> tuple[dict, dict, dict]:
    """export.pdb's playlist tree in this module's terms: (nodes, lists, order) keyed by name path, tracks as file paths."""
    from .pdb import Pdb
    from .pdbwrite import playlist_state
    tree, by_pid, kids = playlist_state(pdb_bytes)
    file_of = {t.id: t.file_path for t in Pdb(pdb_bytes).tracks()}

    def path(pid: int) -> tuple:
        out = []
        while pid:
            out.append(tree[pid][0])
            pid = tree[pid][1]
        return tuple(reversed(out))
    nodes = {path(p): bool(tree[p][2]) for p in tree}
    lists = {path(p): [file_of[t] for t in tids if t in file_of] for p, tids in by_pid.items() if p in tree}
    order = {path(par): [tree[c][0] for c in cs] for par, cs in kids.items() if par == 0 or par in tree}
    return nodes, {k: v for k, v in lists.items() if v}, order


def sync_steps(have: Model, nodes: dict, lists: dict, order: dict) -> tuple[list[tuple], list[str]]:
    """Steps that make exportLibrary.db's playlists match export.pdb's (nodes, lists, order), and what they do.

    Worked out on a scratch copy of the model, so each step's position is right when it runs."""
    m, steps, said = have.copy(), [], []

    def step(method, *args):
        if getattr(m, method)(*args):
            steps.append((method, args))
            return True
        return False
    gone = sorted((p for p in m.nodes if p not in nodes), key=len)
    for p in gone:                                   # outermost first; deleting a folder takes its contents
        if p in m.nodes and m.nodes[p] is not None and step("delete", p):
            said.append(f"removed {'/'.join(p)!r}")
    for p in sorted(nodes, key=len):                 # parents before children
        if p in m.nodes and m.nodes[p] != nodes[p]:
            if step("delete", p):
                said.append(f"removed {'/'.join(p)!r} (folder/playlist mismatch)")
        if p not in m.nodes:
            if step("create", p[:-1], p[-1], nodes[p], [] if nodes[p] else lists.get(p, [])):
                said.append(f"added {'/'.join(p)!r}")
        elif not nodes[p] and m.lists.get(p, []) != lists.get(p, []):
            if step("set_tracks", p, lists.get(p, [])):
                said.append(f"updated the tracks in {'/'.join(p)!r}")
    for parent, names in order.items():              # then the order the player shows
        want = [n for n in names if parent + (n,) in m.nodes]
        if [n for n in m.order.get(parent, []) if n in want] != want:
            for i, n in enumerate(want):
                if m.order[parent].index(n) != i:
                    step("move", parent + (n,), parent, i)
            said.append(f"reordered {'/'.join(parent) or 'the top level'}")
    return steps, said


def workdir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix="dj4eva-onelib-")
