"""Copy music from the computer onto a stick, analysed, as a new playlist.

The copying, analysis (BPM, beat grid, key, waveforms) and database rows come from DJ USB Tkit's backend
(AGPL-3.0, github.com/haivala/dj-usb-tkit), driven through our small `tkit-driver` program
(tools/tkit-driver). Tkit's export runs in additive mode: it adds tracks and a playlist and leaves
everything already on the stick alone. Around it, this module:

1. checks the files and the free space, and refuses formats players can't read;
2. backs up the whole PIONEER/ folder;
3. copies the files into a private work folder (Tkit never sees the DJ's own music folders), scans,
   analyses and exports them with a fresh Tkit library;
4. proves the result: every track and playlist that was on the stick is still there unchanged, the new
   playlist holds every new track, each new track's audio and analysis files exist, and
   exportLibrary.db (newer players) passes its integrity check;
5. puts the backup back if any step or check fails.

Analysis can take minutes, longer than a tool call may wait, so the work runs as a background job.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import names, onelibrary, stick
from .pdb import Pdb
from .pdbwrite import playlist_state

# What CDJs and XDJs (including the XDJ-XZ) play. OGG, Opus and WMA need converting first: not built yet.
PLAYABLE = {".mp3", ".m4a", ".aac", ".mp4", ".wav", ".aif", ".aiff", ".flac"}
NOT_PLAYABLE = {".ogg", ".oga", ".opus", ".wma", ".ape", ".alac"}
MARGIN = 64 * 2**20  # leave this much free on the stick on top of the files themselves

_jobs: dict[str, dict] = {}
_lock = threading.Lock()


class AddTracksError(Exception):
    pass


def driver_path() -> Path:
    """The tkit-driver program: RECORDSTICK_TKIT_DRIVER, or tkit-driver on PATH."""
    env = names.env("TKIT_DRIVER")
    found = env or shutil.which("tkit-driver")
    if not found or not Path(found).is_file() or not os.access(found, os.X_OK):
        raise AddTracksError(
            "Copying music onto a stick needs the tkit-driver program (Rust, AGPL-3.0, in tools/tkit-driver). "
            "Build it with `cargo build --release` there and set RECORDSTICK_TKIT_DRIVER to the binary.")
    return Path(found)


def _state(root: Path) -> dict:
    data = stick.pdb_path(root).read_bytes()
    tracks = {t.id: (t.file_path, t.title, t.artist, t.album, t.bpm, t.analyze_path) for t in Pdb(data).tracks()}
    tree, lists, _ = playlist_state(data)
    return {"tracks": tracks, "tree": tree, "lists": lists}


def plan(root: str | Path, files: list[str], playlist: str) -> dict:
    """Check everything that can be checked before anything is written. Raises AddTracksError."""
    root = Path(root)
    if not stick.pdb_path(root).is_file():
        raise AddTracksError(f"{root} has no PIONEER/rekordbox/export.pdb: export it from rekordbox once first")
    name = playlist.strip()
    if not name:
        raise AddTracksError("give the new playlist a name")
    tree, _, _ = playlist_state(stick.pdb_path(root).read_bytes())
    if any(n == name and parent == 0 for n, parent, _ in tree.values()):
        raise AddTracksError(f"the stick already has a playlist called {name!r}: pick another name")
    if not files:
        raise AddTracksError("no files given")
    paths, problems, total = [], [], 0
    for f in files:
        p = Path(f).expanduser()
        ext = p.suffix.lower()
        if not p.is_file():
            problems.append(f"{f}: not found")
        elif ext in NOT_PLAYABLE:
            problems.append(f"{p.name}: {ext} files don't play on CDJs or XDJs (converting them isn't built yet)")
        elif ext not in PLAYABLE:
            problems.append(f"{p.name}: not a music file players read ({ext or 'no extension'})")
        elif p.resolve().is_relative_to(root.resolve()):
            problems.append(f"{p.name}: already on the stick")
        else:
            paths.append(p.resolve())
            total += p.stat().st_size
    if problems:
        raise AddTracksError("; ".join(problems))
    if len({p.name.lower() for p in paths}) != len(paths):
        raise AddTracksError("two of the files have the same name: rename one first")
    free = shutil.disk_usage(root).free
    if total + MARGIN > free:
        raise AddTracksError(f"not enough space on the stick: {total / 2**20:.0f} MB to copy, "
                             f"{free / 2**20:.0f} MB free")
    return {"stick": str(root), "playlist": name, "files": [str(p) for p in paths],
            "tracks": len(paths), "mb": round(total / 2**20, 1), "free_mb": round(free / 2**20)}


def _run(job: dict, args: list[str], data: Path, step: str) -> str:
    job["step"] = step
    proc = subprocess.Popen([str(job["driver"]), str(data), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    err_lines: list[str] = []

    def read_err():
        for line in proc.stderr:
            err_lines.append(line.rstrip())
            if line.startswith("analyzed "):
                job["analyzed"] = int(line.split()[1])

    t = threading.Thread(target=read_err, daemon=True)
    t.start()
    out = proc.stdout.read()
    proc.wait()
    t.join(5)
    if proc.returncode != 0:
        why = next((l for l in reversed(err_lines) if "failed" in l or "error" in l.lower()), err_lines[-1:] or ["?"])
        raise AddTracksError(f"{step} failed: {why if isinstance(why, str) else why[0]}")
    return out


def verify(root: Path, before: dict, playlist: str, count: int) -> dict:
    """Prove the export only added: raises AddTracksError on anything else."""
    after = _state(root)
    changed = [tid for tid, v in before["tracks"].items() if after["tracks"].get(tid) != v]
    if changed:
        raise AddTracksError(f"{len(changed)} tracks that were already on the stick changed or disappeared")
    for pid, v in before["tree"].items():
        if after["tree"].get(pid) != v or after["lists"].get(pid, []) != before["lists"].get(pid, []):
            raise AddTracksError(f"playlist {v[0]!r} changed")
    new_ids = [pid for pid, v in after["tree"].items() if pid not in before["tree"] and v[0] == playlist]
    if len(new_ids) != 1:
        raise AddTracksError(f"expected one new playlist called {playlist!r}, found {len(new_ids)}")
    entries = after["lists"].get(new_ids[0], [])
    if len(entries) != count:
        raise AddTracksError(f"the new playlist has {len(entries)} tracks, expected {count}")
    added = []
    for tid in entries:
        path, title, artist, _album, bpm, anlz = after["tracks"][tid]
        audio = root / path.lstrip("/")
        if not audio.is_file() or not audio.stat().st_size:
            raise AddTracksError(f"{title!r}: its audio file isn't on the stick")
        if not anlz or not (root / anlz.lstrip("/")).is_file():
            raise AddTracksError(f"{title!r}: its analysis file isn't on the stick")
        added.append({"id": tid, "title": title, "artist": artist, "bpm": bpm, "path": path})
    checks = ["every track and playlist already on the stick is unchanged",
              f"the new playlist has all {count} tracks, each with its audio and analysis files"]
    lib = root / stick.DB / "exportLibrary.db"
    if lib.is_file():
        conn = onelibrary.connect(lib)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise AddTracksError("exportLibrary.db failed its integrity check")
            n = conn.execute("SELECT count(*) FROM content").fetchone()[0]
        finally:
            conn.close()
        if n != len(after["tracks"]):
            raise AddTracksError(f"exportLibrary.db has {n} tracks but export.pdb has {len(after['tracks'])}")
        checks.append("exportLibrary.db integrity ok and in step with export.pdb")
    checks.append(stick._rekordcrate_check(stick.pdb_path(root), playlist))
    return {"playlist_id": new_ids[0], "added": added, "checks": checks}


def _work(job: dict) -> None:
    root, files, name = Path(job["stick"]), job["files"], job["playlist"]
    backup = None
    try:
        job["step"] = "backing up PIONEER/"
        backup = stick.backup(root, full=True, note=f"before adding {len(files)} tracks as {name!r}")
        job["backup"] = backup["backup"]
        before = _state(root)
        contents_before = {p for p in (root / "Contents").rglob("*") if p.is_file()} if (root / "Contents").is_dir() else set()
        job["contents_before"] = contents_before
        with tempfile.TemporaryDirectory(prefix="recordstick-add-") as tmp:
            tmp = Path(tmp)
            incoming, data = tmp / "incoming", tmp / "tkit-library"
            incoming.mkdir()
            data.mkdir()
            job["step"] = "copying files into a work folder"
            copies = []
            for f in files:  # copies, so Tkit never opens the DJ's own folders
                dst = incoming / Path(f).name
                shutil.copy2(f, dst)
                copies.append(str(dst))
            listing = tmp / "list.txt"
            listing.write_text("\n".join(copies) + "\n")
            _run(job, ["scan", str(incoming)], data, "reading tags")
            out = _run(job, ["playlist", name, str(listing)], data, "building the playlist")
            if f"{len(files)} of {len(files)} tracks matched" not in out:
                raise AddTracksError(f"Tkit could not read every file: {out.strip()}")
            _run(job, ["analyze", name], data, "analysing (BPM, beat grid, key, waveforms)")
            _run(job, ["export", str(root), name], data, "copying to the stick and writing its databases")
        job["step"] = "checking the stick"
        result = verify(root, before, name, len(files))
        job.update(state="done", step="done", result={**result, "backup": backup["backup"]})
    except Exception as e:  # noqa: BLE001: every failure restores the stick
        job["state"] = "failed"
        msg = str(e)
        if backup:
            try:
                stick.restore(backup["backup"], root)
                msg += "; the stick's PIONEER/ folder was put back from the backup"
            except Exception as r:  # noqa: BLE001
                msg += f"; restoring the backup ALSO failed ({r}): restore {backup['backup']} by hand"
            before_files = job.get("contents_before", set())
            extra = sorted(str(p.relative_to(root)) for p in (root / "Contents").rglob("*")
                           if p.is_file() and p not in before_files) if (root / "Contents").is_dir() else []
            if extra:
                job["left_on_stick"] = extra
                msg += f"; {len(extra)} copied audio files were left in Contents/ (not in any playlist)"
        job["error"] = msg
    finally:
        job.pop("contents_before", None)
        job["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")


def start(root: str | Path, files: list[str], playlist: str) -> dict:
    """Check, then start the copy in the background. Returns the job; poll status(job_id)."""
    p = plan(root, files, playlist)
    driver = driver_path()
    with _lock:
        if any(j["state"] == "running" and j["stick"] == p["stick"] for j in _jobs.values()):
            raise AddTracksError("another copy onto this stick is still running")
        job = {"job_id": uuid.uuid4().hex[:8], "state": "running", "step": "starting", "analyzed": 0,
               "started": time.strftime("%Y-%m-%d %H:%M:%S"), "driver": driver, **p}
        _jobs[job["job_id"]] = job
    threading.Thread(target=_work, args=(job,), daemon=True).start()
    return status(job["job_id"])


def status(job_id: str) -> dict:
    job = _jobs.get(job_id)
    if not job:
        raise AddTracksError(f"no job {job_id!r} (jobs last until the server restarts)")
    keys = ("job_id", "state", "step", "stick", "playlist", "tracks", "mb", "analyzed", "started", "finished",
            "backup", "result", "error", "left_on_stick")
    return {k: job[k] for k in keys if k in job}


def wait(job_id: str, timeout: float = 3600) -> dict:
    end = time.time() + timeout
    while _jobs[job_id]["state"] == "running" and time.time() < end:
        time.sleep(0.2)
    return status(job_id)
