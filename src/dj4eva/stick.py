"""Look after a rekordbox USB stick: find, check, back up, restore, add playlists.

Every write follows the same routine: back up first, build the new database in
memory, prove it, write it next to the old one and swap, read it back, and put
the backup back if anything at all goes wrong.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .pdb import Pdb
from . import onelibrary
from .pdbwrite import PdbWriteError, PdbWriter, playlist_state, verify_playlist_change
from . import names

DB = Path("PIONEER") / "rekordbox"


class StickError(Exception):
    pass


def default_backup_dir() -> Path:
    b = names.env("BACKUPS")
    return Path(b).expanduser() if b else names.home() / "backups"


def pdb_path(root: str | Path) -> Path:
    return Path(root) / DB / "export.pdb"


def find_sticks() -> list[dict]:
    """Mounted volumes that hold a rekordbox device library."""
    pats = ["/Volumes/*", "/media/*/*", "/run/media/*/*", "/mnt/*"]
    if os.name == "nt":
        pats = [f"{c}:\\" for c in "DEFGHIJKLMNOPQRSTUVWXYZ"]
    out = []
    for pat in pats:
        for root in glob.glob(pat):
            p = pdb_path(root)
            if p.is_file():
                u = shutil.disk_usage(root)
                out.append({"root": root, "label": Path(root).name or root,
                            "export_pdb_mb": round(p.stat().st_size / 2**20, 1),
                            "free_gb": round(u.free / 2**30, 1), "size_gb": round(u.total / 2**30, 1)})
    return out


def resolve_root(root: str | None) -> Path:
    root = root or names.env("ROOT")
    if not root:
        found = find_sticks()
        if len(found) != 1:
            raise StickError(f"{len(found)} rekordbox sticks mounted; say which one (root).")
        root = found[0]["root"]
    if not pdb_path(root).is_file():
        raise StickError(f"No rekordbox library at {root} (expected {DB / 'export.pdb'}). Is the stick mounted?")
    return Path(root)


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(base: Path):
    for p in sorted(base.rglob("*")):
        if p.is_file() and not p.is_symlink() and not p.name.startswith("._"):
            yield p


def _atomic_write(dst: Path, data: bytes) -> None:
    """Write to a fresh, uniquely named file next to dst (never an existing path or link), then swap it in."""
    fd, tmp = tempfile.mkstemp(prefix=".dj4eva-", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def backup(root: str | Path, full: bool = False, dest: Path | None = None, note: str = "") -> dict:
    """Copy the stick's database folder (or all of PIONEER/ with full=True) and checksum every file."""
    root = Path(root)
    src = root / ("PIONEER" if full else DB)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = (dest or default_backup_dir()) / f"{root.name or 'stick'}-{stamp}{'-full' if full else ''}"
    n = 1
    while out.exists():
        out = out.with_name(f"{out.name}-{n}")
        n += 1
    files, total = {}, 0
    for p in _files(src):
        rel = p.relative_to(root / "PIONEER")
        target = out / "PIONEER" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target, follow_symlinks=False)
        digest = _sha(p)
        if _sha(target) != digest:
            raise StickError(f"backup copy of {rel} does not match the stick")
        files[str(rel)] = {"sha256": digest, "bytes": p.stat().st_size}
        total += p.stat().st_size
    manifest = {"stick": str(root), "label": root.name, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "scope": "PIONEER" if full else str(DB), "note": note, "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return {"backup": str(out), "files": len(files), "mb": round(total / 2**20, 1), "scope": manifest["scope"]}


def list_backups(dest: Path | None = None) -> list[dict]:
    out = []
    for m in sorted((dest or default_backup_dir()).glob("*/manifest.json"), reverse=True):
        j = json.loads(m.read_text())
        out.append({"backup": str(m.parent), "label": j["label"], "created": j["created"], "scope": j["scope"],
                    "files": len(j["files"]), "note": j.get("note", "")})
    return out


def restore(backup_dir: str | Path, root: str | Path) -> dict:
    """Put a backup's files back on the stick (files the backup lacks are left alone), checking each."""
    base = default_backup_dir().resolve()
    backup_dir = Path(backup_dir)
    if not backup_dir.is_absolute():
        backup_dir = base / backup_dir
    backup_dir = backup_dir.resolve()
    if backup_dir.parent != base or not (backup_dir / "manifest.json").is_file():
        raise StickError(f"{backup_dir} is not a backup made by this server (expected a folder in {base})")
    root = Path(root).resolve()
    pioneer, src_base = (root / "PIONEER").resolve(), (backup_dir / "PIONEER").resolve()
    m = json.loads((backup_dir / "manifest.json").read_text())
    for rel in m["files"]:
        r = Path(rel)
        if r.is_absolute() or ".." in r.parts or r.drive \
                or not (pioneer / r).resolve().is_relative_to(pioneer) \
                or not (src_base / r).resolve().is_relative_to(src_base):
            raise StickError(f"unsafe path in backup manifest: {rel!r}; not restoring")
    for rel, info in m["files"].items():
        src = backup_dir / "PIONEER" / rel
        if _sha(src) != info["sha256"]:
            raise StickError(f"backup file {rel} is damaged; not restoring")
    for rel, info in m["files"].items():
        dst = root / "PIONEER" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or not dst.parent.resolve().is_relative_to(pioneer):
            raise StickError(f"{rel} is a link or outside PIONEER/; not restoring it")
        _atomic_write(dst, (backup_dir / "PIONEER" / rel).read_bytes())
        if _sha(dst) != info["sha256"]:
            raise StickError(f"{rel} does not match the backup after restoring")
    return {"restored": len(m["files"]), "from": str(backup_dir), "to": str(root)}


def check(root: str | Path, limit: int = 20) -> dict:
    """What a player would trip over: missing audio, missing analysis, broken playlist entries."""
    root = Path(root)
    pdb = Pdb(str(pdb_path(root)))
    tracks = pdb.tracks()
    ids = {t.id for t in tracks}
    on = lambda rel: rel and (root / rel.lstrip("/")).is_file()
    missing_audio = [{"id": t.id, "title": t.title, "path": t.file_path} for t in tracks if not on(t.file_path)]
    missing_anlz = [{"id": t.id, "title": t.title, "path": t.analyze_path} for t in tracks
                    if t.analyze_path and not on(t.analyze_path)]
    no_anlz = [t.id for t in tracks if not t.analyze_path]
    tree, entries = pdb.playlists()
    dangling = [{"playlist": tree.get(pid, ("?",))[0], "track_id": tid}
                for pid, es in entries.items() for _, tid in es if tid not in ids]
    orphans = [name for pid, (name, parent, _) in tree.items() if parent and parent not in tree]
    u = shutil.disk_usage(root)
    problems = len(missing_audio) + len(missing_anlz) + len(dangling) + len(orphans)
    return {"stick": str(root), "ok": problems == 0, "tracks": len(tracks),
            "playlists": sum(1 for v in tree.values() if not v[2]), "folders": sum(1 for v in tree.values() if v[2]),
            "free_gb": round(u.free / 2**30, 1),
            "missing_audio": len(missing_audio), "missing_analysis": len(missing_anlz),
            "not_analyzed": len(no_anlz), "dangling_playlist_entries": len(dangling),
            "orphan_playlists": orphans[:limit],
            "examples": {"missing_audio": missing_audio[:limit], "missing_analysis": missing_anlz[:limit],
                         "dangling_playlist_entries": dangling[:limit]}}


NEVER_PLAYABLE = {".ogg", ".oga", ".opus", ".wma", ".ape", ".dsf", ".dff", ".mka", ".webm"}
NEWER_PLAYERS_ONLY = {".flac": "FLAC", ".alac": "ALAC"}  # .m4a may also be ALAC; not checked


def filesystem(root: str | Path) -> dict:
    """Filesystem and partition scheme of the volume, where the OS can tell us."""
    import platform
    import plistlib
    out = {"filesystem": "unknown", "partition_scheme": "unknown"}
    try:
        if platform.system() == "Darwin":
            info = plistlib.loads(subprocess.run(["diskutil", "info", "-plist", str(root)],
                                                 capture_output=True, timeout=20).stdout)
            out["filesystem"] = info.get("FilesystemUserVisibleName") or info.get("FilesystemType", "unknown")
            whole = info.get("ParentWholeDisk")
            if whole:
                disk = plistlib.loads(subprocess.run(["diskutil", "info", "-plist", whole],
                                                     capture_output=True, timeout=20).stdout)
                out["partition_scheme"] = {"FDisk_partition_scheme": "MBR", "GUID_partition_scheme": "GPT"}.get(
                    disk.get("Content", ""), disk.get("Content") or "unknown")
        elif platform.system() == "Linux":
            r = subprocess.run(["findmnt", "-no", "FSTYPE", "--target", str(root)], capture_output=True, text=True, timeout=20)
            out["filesystem"] = r.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        pass
    return out


def ready_for_set(root: str | Path, playlists: list[str] | None = None, limit: int = 20) -> dict:
    """Everything that could go wrong at the venue, split into what blocks a track and what's worth a look.

    playlists: only check the tracks in these playlists (names); default: the whole stick."""
    root = Path(root)
    c = check(root, limit)
    pdb = Pdb(str(pdb_path(root)))
    tracks = {t.id: t for t in pdb.tracks()}
    scope = "whole stick"
    if playlists:
        tree, entries = pdb.playlists()
        want = {pid for pid, (name, _, folder) in tree.items() if name in playlists and not folder}
        unknown = set(playlists) - {tree[p][0] for p in want}
        if unknown:
            raise StickError(f"no playlist called {sorted(unknown)[0]!r} on the stick")
        ids = {tid for pid in want for _, tid in entries.get(pid, [])}
        tracks = {i: tracks[i] for i in ids if i in tracks}
        scope = ", ".join(playlists)
    on = lambda rel: rel and (root / rel.lstrip("/")).is_file()
    blocking, warnings = [], []

    def add(bucket, what, items):
        if items:
            bucket.append({"problem": what, "count": len(items),
                           "examples": [f"{t.artist} - {t.title}" for t in items[:limit]]})

    ts = list(tracks.values())
    add(blocking, "audio file missing", [t for t in ts if not on(t.file_path)])
    add(blocking, "format no Pioneer player reads (OGG, Opus, WMA, APE, DSD)",
        [t for t in ts if Path(t.file_path).suffix.lower() in NEVER_PLAYABLE])
    add(warnings, "FLAC or ALAC: newer players read it (e.g. CDJ-2000NXS2, CDJ-3000), older ones do not; check your model",
        [t for t in ts if Path(t.file_path).suffix.lower() in NEWER_PLAYERS_ONLY])
    add(warnings, "no analysis file (no waveform or beat grid on the player)",
        [t for t in ts if not t.analyze_path or not on(t.analyze_path)])
    add(warnings, "no BPM in the library", [t for t in ts if not t.bpm])
    add(warnings, "file path over 255 characters", [t for t in ts if len(t.file_path) > 255])
    if c["dangling_playlist_entries"]:
        blocking.append({"problem": "playlist entries pointing at tracks that don't exist",
                         "count": c["dangling_playlist_entries"]})
    fs = filesystem(root)
    name = fs["filesystem"].lower()
    if "fat32" not in name and "msdos" not in name and "vfat" not in name and name != "unknown":
        warnings.append({"problem": f"filesystem is {fs['filesystem']}: FAT32 is the safe choice for every Pioneer player"})
    if fs["partition_scheme"] not in ("MBR", "unknown"):
        warnings.append({"problem": f"partition scheme is {fs['partition_scheme']}: MBR is the safe choice for older players"})
    if c["free_gb"] < 1:
        warnings.append({"problem": f"only {c['free_gb']} GB free: players write history and settings to the stick"})
    return {"stick": str(root), "checked": scope, "tracks": len(ts), "ready": not blocking,
            "blocking": blocking, "warnings": warnings, **fs, "free_gb": c["free_gb"],
            "playlists_on_stick": c["playlists"]}


def eject(root: str | Path) -> dict:
    """Flush and eject the stick so it is safe to pull out."""
    import platform
    root = Path(root)
    system = platform.system()
    if system == "Darwin":
        cmd = ["diskutil", "eject", str(root)]
    elif system == "Linux":
        dev = subprocess.run(["findmnt", "-no", "SOURCE", "--target", str(root)], capture_output=True, text=True).stdout.strip()
        if not dev:
            raise StickError("could not find the device behind this mount point")
        r = subprocess.run(["udisksctl", "unmount", "-b", dev], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise StickError("unmount failed (is something still using the stick?): " + r.stderr.strip()[-200:])
        cmd = ["udisksctl", "power-off", "-b", dev]
    elif system == "Windows":
        drive = str(root)[:2]
        cmd = ["powershell", "-NoProfile", "-Command",
               f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{drive}').InvokeVerb('Eject')"]
    else:
        raise StickError(f"ejecting is not supported on {system}")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise StickError("eject failed (is something still using the stick?): " + (r.stderr or r.stdout).strip()[-200:])
    return {"stick": str(root), "ejected": True, "message": "Safe to unplug."}


def _rekordcrate_check(path: Path, name: str = "") -> str:
    exe = names.env("REKORDCRATE") or shutil.which("rekordcrate")
    if not exe:
        return "rekordcrate not installed (skipped)"
    r = subprocess.run([exe, "dump-pdb", str(path)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise StickError("rekordcrate could not read the new database: " + r.stderr.strip()[-300:])
    if name and f'DeviceSQLString("{name}")' not in r.stdout and name.isascii():
        raise StickError("rekordcrate does not see the new playlist")
    return "rekordcrate reads it"


def list_playlists(root: str | Path) -> dict:
    """The stick's playlist tree as the player shows it."""
    tree, lists, order = playlist_state(pdb_path(root).read_bytes())

    def node(pid: int) -> dict:
        name, _parent, folder = tree[pid]
        if folder:
            return {"id": pid, "folder": name, "items": [node(c) for c in order.get(pid, [])]}
        return {"id": pid, "playlist": name, "tracks": len(lists.get(pid, []))}
    return {"stick": str(root), "tree": [node(c) for c in order.get(0, [])]}


OPS = ("create", "create_folder", "rename", "delete", "set_tracks", "add_tracks", "remove_tracks", "move")


def plan_playlist_change(old: bytes, ops: list[dict]) -> dict:
    """Work out a playlist change without touching any file: the old export.pdb bytes in, the new bytes out.

    Raises StickError or PdbWriteError on anything wrong. Returns {"new": bytes or None when nothing changes,
    "changes": [...], "mirror": [...] (the same steps for exportLibrary.db), "touched": pages changed}.
    Used by change_playlists and by the web app (in the browser, through Pyodide).
    """
    by_path = {t.file_path: t.id for t in Pdb(old).tracks()}
    tree, lists, order = playlist_state(old)  # the expected result, kept apart from the writer
    w = PdbWriter(old)
    done = []
    path_by_id = {v: k for k, v in by_path.items()}
    mirror = []  # the same changes for exportLibrary.db, by name path

    def path_of(pid: int) -> tuple:
        out = []
        while pid:
            out.append(tree[pid][0])
            pid = tree[pid][1]
        return tuple(reversed(out))

    def paths(tids) -> list[str]:
        return [path_by_id[t] for t in tids]

    def ids_of(paths) -> list[int]:
        missing = [p for p in paths or [] if p not in by_path]
        if missing:
            raise StickError(f"{len(missing)} track(s) are not on this stick, e.g. {missing[:3]}. "
                             "Copying new music onto a stick is not supported yet.")
        return [by_path[p] for p in paths or []]

    def ref(r, want_folder=None) -> int:
        if r in (None, "", 0, "/"):
            if want_folder is False:
                raise StickError("say which playlist")
            return 0
        if isinstance(r, int) or (isinstance(r, str) and r.isdigit()):
            pid = int(r)
            if pid not in tree:
                raise StickError(f"no playlist or folder with id {pid}")
        else:
            parent, pid = 0, None
            parts = [x for x in str(r).split("/") if x]
            for n, part in enumerate(parts):
                hits = [c for c in order.get(parent, []) if tree[c][0] == part]
                if not hits and n == 0 and len(parts) == 1:  # a bare name anywhere, if unique
                    hits = [c for c in tree if tree[c][0] == part]
                if len(hits) != 1:
                    raise StickError(f"{'no' if not hits else 'more than one'} playlist or folder called {part!r}"
                                     + ("; use its id or full path" if hits else ""))
                pid = parent = hits[0]
        if want_folder is not None and tree[pid][2] != want_folder:
            raise StickError(f"{tree[pid][0]!r} is {'a playlist' if want_folder else 'a folder'}")
        return pid

    def place(pid: int, parent: int, position) -> None:
        for kids in order.values():
            if pid in kids:
                kids.remove(pid)
        kids = order.setdefault(parent, [])
        kids.insert(len(kids) if position is None else max(0, min(int(position), len(kids))), pid)

    for op in ops:
        kind = op.get("op")
        if kind not in OPS:
            raise StickError(f"unknown op {kind!r}; use one of {', '.join(OPS)}")
        if kind in ("create", "create_folder"):
            parent = ref(op.get("folder"), want_folder=True)
            folder = kind == "create_folder"
            tids = [] if folder else ids_of(op.get("tracks"))
            pid = w.add_playlist(op["name"], tids, parent, folder=folder)
            mirror.append(("create", (path_of(parent), op["name"], folder, paths(tids), op.get("position"))))
            tree[pid] = (op["name"], parent, folder)
            if tids:
                lists[pid] = tids
            place(pid, parent, None)
            if op.get("position") is not None:
                w.move_node(pid, parent, int(op["position"]))
                place(pid, parent, op["position"])
            done.append(f"created {'folder' if folder else 'playlist'} {op['name']!r} ({len(tids)} tracks)")
        elif kind == "rename":
            pid = ref(op["target"])
            w.rename_node(pid, op["name"])
            mirror.append(("rename", (path_of(pid), op["name"])))
            done.append(f"renamed {tree[pid][0]!r} to {op['name']!r}")
            tree[pid] = (op["name"],) + tree[pid][1:]
        elif kind == "delete":
            pid = ref(op["target"])
            gone, todo = [], [pid]
            while todo:
                n = todo.pop()
                gone.append(n)
                todo += order.get(n, [])
            if len(gone) > 1 and not op.get("recursive"):
                raise StickError(f"folder {tree[pid][0]!r} is not empty; pass recursive to delete what's in it")
            w.delete_node(pid, recursive=bool(op.get("recursive")))
            mirror.append(("delete", (path_of(pid),)))
            done.append(f"deleted {tree[pid][0]!r}" + (f" and {len(gone) - 1} item(s) in it" if len(gone) > 1 else ""))
            for n in gone:
                tree.pop(n)
                lists.pop(n, None)
                order.pop(n, None)
            for kids in order.values():
                kids[:] = [c for c in kids if c not in gone]
        elif kind in ("set_tracks", "add_tracks", "remove_tracks"):
            pid = ref(op["target"], want_folder=False)
            tids, cur = ids_of(op.get("tracks")), list(lists.get(pid, []))
            if kind == "set_tracks":
                new = tids
            elif kind == "add_tracks":
                at = len(cur) if op.get("position") is None else max(0, min(int(op["position"]), len(cur)))
                new = cur[:at] + tids + cur[at:]
            else:
                drop = set(tids)
                new = [t for t in cur if t not in drop]
            w.set_tracks(pid, new)
            mirror.append(("set_tracks", (path_of(pid), paths(new))))
            lists[pid] = new
            if not new:
                lists.pop(pid)
            done.append(f"{tree[pid][0]!r}: {len(cur)} -> {len(new)} tracks")
        elif kind == "move":
            pid = ref(op["target"])
            parent = ref(op.get("folder"), want_folder=True)
            w.move_node(pid, parent, None if op.get("position") is None else int(op["position"]))
            mirror.append(("move", (path_of(pid), path_of(parent), op.get("position"))))
            tree[pid] = (tree[pid][0], parent, tree[pid][2])
            place(pid, parent, op.get("position"))
            done.append(f"moved {tree[pid][0]!r}")
    new = w.to_bytes()
    if new == old:
        return {"new": None, "changes": done, "mirror": mirror, "touched": set()}
    verify_playlist_change(old, new, w.touched, tree, lists, order)
    return {"new": new, "changes": done, "mirror": mirror, "touched": w.touched}


def change_playlists(root: str | Path, ops: list[dict], note: str = "") -> dict:
    """Apply several playlist changes as one write: one backup, one proof, one swap.

    Each op is a dict with "op" (one of OPS). Playlists and folders are named by id, by name, or by a
    path like "Gigs/Friday". Tracks are given as paths on the stick ("tracks").
    Keys: create(name, tracks, folder?, position?), create_folder(name, folder?), rename(target, name),
    delete(target, recursive?), set_tracks(target, tracks), add_tracks(target, tracks, position?),
    remove_tracks(target, tracks), move(target, folder, position?). folder "" or None = top level.
    """
    root = Path(root)
    target = pdb_path(root)
    old = target.read_bytes()
    plan = plan_playlist_change(old, ops)
    new, done, mirror, touched = plan["new"], plan["changes"], plan["mirror"], plan["touched"]
    if new is None:
        return {"stick": str(root), "changes": done, "note": "nothing to change"}
    with onelibrary.workdir() as tmp:
        one = onelibrary.apply(root / DB, mirror, Path(tmp))
        out = _commit(root, new, note or "; ".join(done)[:200], onelib=one[0] if one else None)
    result = {"stick": str(root), "changes": done, **out, "pages_changed": sorted(touched)}
    if one:
        result["exportLibrary_db"] = {"updated": True, "skipped": one[2]}
    else:
        result["exportLibrary_db"] = {"updated": False, "why": "this stick has no exportLibrary.db (older rekordbox export)"}
    return result


def _commit(root: Path, new: bytes, note: str, onelib: bytes | None = None) -> dict:
    """Back up, swap in the new export.pdb (and exportLibrary.db), read back; put the backup back on any failure."""
    target = pdb_path(root)
    bk = backup(root, note=note)
    try:
        if target.is_symlink():
            raise StickError("export.pdb is a link; refusing to write through it")
        _atomic_write(target, new)
        if target.read_bytes() != new:
            raise StickError("the stick returned different bytes than were written")
        second = _rekordcrate_check(target)
        if onelib is not None:
            lib = root / DB / "exportLibrary.db"
            for p in (lib, lib.with_name("exportLibrary.db-wal"), lib.with_name("exportLibrary.db-shm")):
                if p.is_symlink():
                    raise StickError(f"{p.name} is a link; refusing to write through it")
            _atomic_write(lib, onelib)
            for ext in ("-wal", "-shm"):  # their contents were folded into the new file
                lib.with_name("exportLibrary.db" + ext).unlink(missing_ok=True)
            if lib.read_bytes() != onelib:
                raise StickError("the stick returned different bytes for exportLibrary.db")
            conn = onelibrary.connect(lib)
            try:
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise StickError("exportLibrary.db failed its integrity check after writing")
            finally:
                conn.close()
            for ext in ("-wal", "-shm"):  # opening it may leave empty journal files behind
                p = lib.with_name("exportLibrary.db" + ext)
                if p.exists() and not p.stat().st_size:
                    p.unlink()
            second += "; exportLibrary.db integrity ok"
    except Exception as e:
        restore(bk["backup"], root)
        raise StickError(f"write failed and the backup was put back: {e}") from e
    return {"backup": bk["backup"], "checks": ["structure and read-back verified", second]}


def put_playlist(root: str | Path, name: str, file_paths: list[str], note: str = "") -> dict:
    """Add a playlist of tracks already on the stick, identified by their path on the stick."""
    out = change_playlists(root, [{"op": "create", "name": name, "tracks": file_paths}],
                           note=note or f"before adding playlist {name!r}")
    tree, _, _ = playlist_state(pdb_path(root).read_bytes())
    pid = max(i for i, v in tree.items() if v[0] == name and v[1] == 0)
    return {"stick": out["stick"], "playlist": name, "playlist_id": pid, "tracks": len(file_paths),
            "backup": out["backup"], "checks": out["checks"], "pages_changed": out["pages_changed"]}


__all__ = ["StickError", "PdbWriteError", "find_sticks", "resolve_root", "backup", "list_backups",
           "restore", "check", "ready_for_set", "eject", "filesystem", "put_playlist", "list_playlists", "change_playlists"]
