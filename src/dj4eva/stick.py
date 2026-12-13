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
from .pdbwrite import PdbWriteError, PdbWriter, verify_added_playlist

DB = Path("PIONEER") / "rekordbox"


class StickError(Exception):
    pass


def default_backup_dir() -> Path:
    return Path(os.environ.get("DJ4EVA_BACKUPS", "~/DJ4EVA/backups")).expanduser()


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
    root = root or os.environ.get("DJ4EVA_ROOT")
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


def _rekordcrate_check(path: Path, name: str) -> str:
    exe = os.environ.get("DJ4EVA_REKORDCRATE") or shutil.which("rekordcrate")
    if not exe:
        return "rekordcrate not installed (skipped)"
    r = subprocess.run([exe, "dump-pdb", str(path)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise StickError("rekordcrate could not read the new database: " + r.stderr.strip()[-300:])
    if f'DeviceSQLString("{name}")' not in r.stdout and name.isascii():
        raise StickError("rekordcrate does not see the new playlist")
    return "rekordcrate reads it"


def put_playlist(root: str | Path, name: str, file_paths: list[str], note: str = "") -> dict:
    """Add a playlist of tracks already on the stick, identified by their path on the stick."""
    root = Path(root)
    target = pdb_path(root)
    old = target.read_bytes()
    by_path = {t.file_path: t.id for t in Pdb(old).tracks()}
    missing = [p for p in file_paths if p not in by_path]
    if missing:
        raise StickError(f"{len(missing)} track(s) are not on this stick, e.g. {missing[:3]}. "
                         "Copying new music onto a stick is not supported yet.")
    ids = [by_path[p] for p in file_paths]
    w = PdbWriter(old)  # build and prove the new file before touching the stick
    pid = w.add_playlist(name, ids)
    new = w.to_bytes()
    verify_added_playlist(old, new, w.touched, pid, name, 0, ids)
    bk = backup(root, note=note or f"before adding playlist {name!r}")
    try:
        if target.is_symlink():
            raise StickError("export.pdb is a link; refusing to write through it")
        _atomic_write(target, new)
        if target.read_bytes() != new:
            raise StickError("the stick returned different bytes than were written")
        second = _rekordcrate_check(target, name)
    except Exception as e:
        restore(bk["backup"], root)
        raise StickError(f"write failed and the backup was put back: {e}") from e
    return {"stick": str(root), "playlist": name, "playlist_id": pid, "tracks": len(ids),
            "backup": bk["backup"], "checks": ["structure and read-back verified", second],
            "pages_changed": sorted(w.touched)}


__all__ = ["StickError", "PdbWriteError", "find_sticks", "resolve_root", "backup", "list_backups",
           "restore", "check", "put_playlist"]
