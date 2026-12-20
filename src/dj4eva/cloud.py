"""Upload the stick to Cloudflare R2, so recordstick can open the library with no stick plugged in.

Reads only: this never writes to the stick or to ~/Music. Keys live in
~/.config/recordstick/cloud.env (R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY),
put there by hand. Audio files are stored under their checksum (audio/<sha256>.<ext>), which
sidesteps paths with #, ? or decomposed accents and stores duplicates once; PIONEER/ keeps its
own paths (pioneer/PIONEER/...) so a rebuilt stick can be checked. The manifest (every stick path,
its key, size and checksum) is uploaded last, so a half-finished upload is never visible, and
running upload again skips what is already there.

  python -m dj4eva.cloud upload "/Volumes/SANDISK USB"                  # everything on the stick
  python -m dj4eva.cloud upload "/Volumes/SANDISK USB" --playlist "Tkit Test"   # a pilot
  python -m dj4eva.cloud upload --source ~/Music/Music/Media.localized  # without the stick
  python -m dj4eva.cloud verify "/Volumes/SANDISK USB" --sample 100     # spot-check the copy
  python -m dj4eva.cloud status                                       # what's in the bucket

With --source, audio comes from the source folder (same relative path under Contents/ or Music/)
and PIONEER/ from the newest ~/dj-usb-backups/PIONEER-* snapshot (or --pioneer DIR). Whatever the
pdb names but the source doesn't hold is listed in cloud-missing.txt; a later run with the stick
fills it in.

Needs the cloud extra:  pip install "dj4eva-library[cloud]"  (or: uv sync --extra cloud)
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

CONFIG = Path("~/.config/recordstick/cloud.env").expanduser()
MANIFEST_KEY = "manifest.json"
# Folders macOS and Windows leave on drives: never music, never wanted in the copy.
SKIP_DIRS = {".Spotlight-V100", ".Trashes", ".fseventsd", ".TemporaryItems",
             "System Volume Information", "$RECYCLE.BIN", "RECYCLER"}
SKIP_FILES = {".DS_Store", "desktop.ini", "Thumbs.db"}


@dataclass
class Item:
    rel: str            # stick path, e.g. /Contents/Artist/Album/x.mp3
    abs: Path
    size: int


def load_config(env_file: Path = CONFIG) -> dict:
    """R2 settings: the env file, with real environment variables winning."""
    out = {}
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("R2_ACCOUNT_ID", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        out[k] = os.environ.get(k) or out.get(k)
    missing = [k for k in ("R2_ACCOUNT_ID", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY") if not out.get(k)]
    if missing:
        raise SystemExit(f"Missing {', '.join(missing)}. Put the read-write R2 keys in {env_file} (see CLOUD-PLAN.md phase 0).")
    return out


def r2_client(cfg: dict):
    import boto3  # optional dependency (dj4eva-library[cloud])
    return boto3.client("s3", endpoint_url=f"https://{cfg['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
                        aws_access_key_id=cfg["R2_ACCESS_KEY_ID"], aws_secret_access_key=cfg["R2_SECRET_ACCESS_KEY"],
                        region_name="auto")


def iter_files(root: Path):
    """Every real file on the stick, skipping OS litter."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name in SKIP_FILES or name.startswith("._"):
                continue
            p = Path(dirpath) / name
            yield Item("/" + p.relative_to(root).as_posix(), p, p.stat().st_size)


def stick_items(root: Path, only: set[str] | None = None) -> list[Item]:
    """The upload set read straight from the stick (only = pilot paths, keeps PIONEER/rekordbox)."""
    only_lower = {p.lower() for p in only} if only is not None else None   # FAT32 case can differ from the pdb's
    return [f for f in iter_files(root)
            if only_lower is None or f.rel.lower() in only_lower or f.rel.startswith("/PIONEER/rekordbox/")]


AUDIO_EXTS = {".mp3", ".wav", ".aif", ".aiff", ".flac", ".m4a", ".aac", ".ogg"}


def _tokens(path: str) -> set[str]:
    """Loose word set of a filename, for judging fuzzy matches."""
    import re, unicodedata
    n = unicodedata.normalize("NFC", PurePosixPath(path).stem).lower()
    n = re.sub(r"^\d+[_\- ]+", "", n)                      # track numbers, download ids
    return set(re.sub(r"[^a-z0-9]+", " ", n).split())


def size_fallback(source: Path, missing: list[str], tkit_db: Path, usb_mount: str):
    """Match leftover stick paths to local files of the same byte size, using the sizes Tkit
    recorded in backend.db. Name overlap disambiguates; zero overlap means no guess."""
    import sqlite3
    db = sqlite3.connect(f"file:{tkit_db}?mode=ro", uri=True)
    bysize: dict[int, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
        for n in filenames:
            if n.startswith("._") or n in SKIP_FILES or PurePosixPath(n).suffix.lower() not in AUDIO_EXTS:
                continue
            p = Path(dirpath) / n
            bysize.setdefault(p.stat().st_size, []).append(p)
    found, still = {}, []
    for m in missing:
        ext = PurePosixPath(m).suffix.lower()
        row = db.execute("select file_size_bytes from tracks where file_path=?",
                         (usb_mount + m,)).fetchone()
        cands = [p for p in bysize.get(row[0], []) if p.suffix.lower() == ext] if row and row[0] else []
        if not cands:
            still.append(m)
            continue
        want = _tokens(m)
        scored = sorted(cands, key=lambda p: len(want & _tokens(p.name)), reverse=True)
        best = scored[0]
        if want & _tokens(best.name) or len(cands) == 1:
            found[m] = best
        else:
            still.append(m)
    return found, still


def source_items(source: Path, pioneer: Path, tkit_db: Path | None = None,
                 usb_mount: str = "/Volumes/SANDISK USB") -> tuple[list[Item], list[str]]:
    """The upload set without the stick: library audio found under <source> (Contents/, then Music/,
    by the same relative path — falling back to same-size files via the Tkit db), and PIONEER/
    taken from a backup folder. Returns (items, paths not found)."""
    items: list[Item] = []
    for f in iter_files(pioneer):
        items.append(Item("/PIONEER/" + f.rel.lstrip("/"), f.abs, f.size))
    from .library import Library
    lib = Library(str(pioneer / "rekordbox" / "export.pdb"), str(pioneer.parent))
    missing = []
    seen = {i.rel for i in items}
    for t in lib.tracks.values():
        if not t.file_path or t.file_path in seen:
            continue
        rel = t.file_path.lstrip("/")
        short = rel[len("Contents/"):] if rel.startswith("Contents/") else rel
        for cand in (source / "Contents" / short, source / "Music" / short, source / rel):
            if cand.exists():
                items.append(Item(t.file_path, cand, cand.stat().st_size))
                seen.add(t.file_path)
                break
        else:
            missing.append(t.file_path)
    if missing and tkit_db and Path(tkit_db).exists():
        found, missing = size_fallback(source, missing, Path(tkit_db), usb_mount)
        for m, p in found.items():
            items.append(Item(m, p, p.stat().st_size))
            seen.add(m)
        print(f"  {len(found)} of the leftovers matched a local file by size via {tkit_db.name}")
    return items, missing


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def key_for(item: Item, sha: str) -> str:
    """Where this file lives in the bucket."""
    if item.rel.startswith("/PIONEER/"):
        return "pioneer" + item.rel
    ext = PurePosixPath(item.rel).suffix.lower()
    return f"audio/{sha}{ext}"


def existing_keys(s3, bucket: str) -> dict:
    """key -> size for everything already in the bucket (the resume check)."""
    out, token = {}, None
    while True:
        kw = {"Bucket": bucket, "MaxKeys": 1000}
        if token:
            kw["ContinuationToken"] = token
        r = s3.list_objects_v2(**kw)
        for o in r.get("Contents", []):
            out[o["Key"]] = o["Size"]
        if not r.get("IsTruncated"):
            return out
        token = r.get("NextContinuationToken")


def playlist_paths(pdb: Path, name: str) -> set[str]:
    """The files one playlist needs end to end: its tracks' audio and analysis files."""
    from .library import Library
    from . import stick as _stick
    tree, lists, _order = _stick.playlist_state(pdb.read_bytes())
    matches = [pid for pid, (n, _p, folder) in tree.items() if not folder and n.lower() == name.lower()]
    if not matches:
        names = sorted(n for n, _p, folder in tree.values() if not folder)
        raise SystemExit(f'No playlist called "{name}". Playlists on the stick: {", ".join(names)}')
    lib = Library(str(pdb), str(pdb.parent))
    ids = [i for pid in matches for i in lists.get(pid, [])]
    paths = set()
    for i in ids:
        t = lib.tracks.get(i)
        if not t:
            continue
        if t.file_path:
            paths.add(t.file_path)
        if t.analyze_path:
            paths.add(t.analyze_path)
            paths.add(t.analyze_path[:-4] + ".EXT" if t.analyze_path.upper().endswith(".DAT") else t.analyze_path)
    return paths


def upload(files: list[Item], cfg: dict, stick_name: str, dry_run: bool = False, workers: int = 12) -> dict:
    """Copy files to the bucket and write the manifest last. Returns the manifest.
    Checksums run one at a time (the disk reads are sequential anyway); the PUTs go out
    on a small pool, because most of the files are tiny and latency-bound."""
    s3 = r2_client(cfg) if not dry_run else None
    have = existing_keys(s3, cfg["R2_BUCKET"]) if not dry_run else {}
    total = sum(f.size for f in files)
    manifest = {"version": 1, "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stick": stick_name, "files": {}}
    done = skipped = 0
    by_sha: dict[str, str] = {}     # sha -> key, so duplicate files upload once
    t0 = time.time()
    pending = []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers) if s3 else None
    for f in files:
        try:
            sha = sha256_file(f.abs)
        except OSError as e:
            print(f"  !! unreadable, left out: {f.rel} ({e})", file=sys.stderr)
            continue
        key = key_for(f, sha) if f.rel.startswith("/PIONEER/") else by_sha.setdefault(sha, key_for(f, sha))
        manifest["files"][f.rel] = {"key": key, "size": f.size, "sha256": sha}
        if have.get(key) == f.size:
            skipped += 1
            continue
        if not dry_run:
            pending.append(pool.submit(s3.upload_file, str(f.abs), cfg["R2_BUCKET"], key))
            have[key] = f.size
        done += 1
        gb = sum(e["size"] for e in manifest["files"].values()) / 1e9
        rate = gb / max(1, time.time() - t0)
        print(f"  {done + skipped}/{len(files)}  {f.rel}  ({gb:.1f} GB read, {rate * 60:.1f} GB/min)", flush=True)
    if pool:
        pool.shutdown()           # finish the in-flight PUTs before the manifest
        for p in pending:
            if p.exception():
                raise SystemExit(f"an upload failed — rerun to resume ({p.exception()})")
    manifest["bytes"] = sum(e["size"] for e in manifest["files"].values())
    verb = "would upload" if dry_run else "uploaded"
    print(f"{verb} {done} files, skipped {skipped} already there, manifest covers {len(manifest['files'])} paths "
          f"({manifest['bytes'] / 1e9:.1f} GB of {total / 1e9:.1f} GB walked)", flush=True)
    if not dry_run:
        s3.put_object(Bucket=cfg["R2_BUCKET"], Key=MANIFEST_KEY,
                      Body=json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode(),
                      ContentType="application/json")
        print("manifest.json written last: the copy is now visible.", flush=True)
    return manifest


def fetch_manifest(cfg: dict) -> dict:
    s3 = r2_client(cfg)
    try:
        return json.loads(s3.get_object(Bucket=cfg["R2_BUCKET"], Key=MANIFEST_KEY)["Body"].read())
    except Exception as e:
        if getattr(e, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            raise SystemExit("No manifest.json in the bucket: nothing has been fully uploaded yet.")
        raise


def verify(root: Path, cfg: dict, sample: int = 100) -> int:
    """Re-checksum random files on the stick and compare with the manifest + bucket."""
    import random
    s3 = r2_client(cfg)
    manifest = fetch_manifest(cfg)
    files = manifest["files"]
    pick = random.Random().sample(sorted(files), min(sample, len(files)))
    bad = 0
    for rel in pick:
        e = files[rel]
        p = root / rel.lstrip("/")
        try:
            head = s3.head_object(Bucket=cfg["R2_BUCKET"], Key=e["key"])
        except Exception:
            print(f"  MISSING {rel}"); bad += 1; continue
        local = sha256_file(p) if p.exists() else None
        ok = head["ContentLength"] == e["size"] and local == e["sha256"]
        if not ok:
            bad += 1
            print(f"  MISMATCH {rel}: bucket {head['ContentLength']}B, manifest {e['size']}B, sha {'ok' if local == e['sha256'] else 'DIFFERS'}")
    print(f"verify: {len(pick) - bad}/{len(pick)} match")
    return 1 if bad else 0


def status(cfg: dict):
    manifest = fetch_manifest(cfg)
    files = manifest["files"]
    print(f"copy made {manifest.get('made', '?')} of stick \"{manifest.get('stick', '?')}\": "
          f"{len(files):,} paths, {manifest.get('bytes', 0) / 1e9:.1f} GB")


def newest_pioneer_backup() -> Path | None:
    """The latest PIONEER-* folder under ~/dj-usb-backups (names sort by date)."""
    cands = sorted(Path("~/dj-usb-backups").expanduser().glob("PIONEER-*"))
    return cands[-1] if cands else None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dj4eva.cloud", description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["upload", "verify", "status"])
    ap.add_argument("stick", nargs="?", help="the mounted stick, e.g. /Volumes/SANDISK USB")
    ap.add_argument("--playlist", help="upload only this playlist's files (a pilot run)")
    ap.add_argument("--source", help="upload without the stick: find audio under this folder "
                                     "(e.g. ~/Music/Music/Media.localized); needs --pioneer too")
    ap.add_argument("--pioneer", help="a PIONEER backup folder for --source (default: newest in ~/dj-usb-backups)")
    ap.add_argument("--tkit-db", default="~/Code/dj4eva/tkit-data/backend.db",
                    help="Tkit backend.db, used to match leftover paths to local files by size (--source only)")
    ap.add_argument("--usb-mount", default="/Volumes/SANDISK USB", help="the stick's mount path, for tkit-db lookups")
    ap.add_argument("--sample", type=int, default=100, help="how many files verify re-checks")
    ap.add_argument("--dry-run", action="store_true", help="walk and checksum only; upload nothing")
    args = ap.parse_args(argv)

    cfg = load_config()
    if args.command == "status":
        return status(cfg)
    if args.source:
        if args.command != "upload":
            ap.error("--source only works with upload")
        source = Path(args.source).expanduser()
        pioneer = Path(args.pioneer).expanduser() if args.pioneer else newest_pioneer_backup()
        if not source.is_dir():
            ap.error(f"{source} is not a folder")
        if not pioneer or not (pioneer / "rekordbox" / "export.pdb").exists():
            ap.error(f"{pioneer} has no rekordbox/export.pdb — pass --pioneer to a PIONEER-* backup")
        files, missing = source_items(source, pioneer, Path(args.tkit_db).expanduser(), args.usb_mount)
        only = playlist_paths(pioneer / "rekordbox" / "export.pdb", args.playlist) if args.playlist else None
        if only is not None:
            only_lower = {p.lower() for p in only}
            files = [f for f in files if f.rel.lower() in only_lower or f.rel.startswith("/PIONEER/rekordbox/")]
            missing = [p for p in missing if p.lower() in only_lower]
            print(f"pilot run: playlist \"{args.playlist}\"")
        if missing:
            miss_file = Path("cloud-missing.txt")
            miss_file.write_text("\n".join(missing) + "\n")
            print(f"note: {len(missing)} library paths aren't under {source} (Tkit-renamed copies and "
                  f"stick-only files) — listed in {miss_file}; a later upload with the stick fills them in")
        print(f"{len(files)} files to consider ({sum(f.size for f in files) / 1e9:.1f} GB)")
        upload(files, cfg, "SANDISK USB", args.dry_run)
        return
    if not args.stick:
        ap.error(f"{args.command} needs the stick path")
    root = Path(args.stick)
    if not (root / "PIONEER" / "rekordbox" / "export.pdb").exists():
        ap.error(f"{root} has no PIONEER/rekordbox/export.pdb — is that the stick?")
    if args.command == "verify":
        return verify(root, cfg, args.sample)
    only = playlist_paths(root / "PIONEER" / "rekordbox" / "export.pdb", args.playlist) if args.playlist else None
    if only is not None:
        print(f"pilot run: playlist \"{args.playlist}\" needs {len(only)} files + PIONEER/rekordbox")
    upload(stick_items(root, only), cfg, root.name, args.dry_run)


if __name__ == "__main__":
    sys.exit(main() or 0)
