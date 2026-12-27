"""Upload the stick to Cloudflare R2, so recordstick can open the library with no stick plugged in.

Reads only: this never writes to the stick or to ~/Music. Keys live in
~/.config/recordstick/cloud.env (R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY),
put there by hand. Audio and PIONEER files are stored under their checksum, which
sidesteps paths with #, ? or decomposed accents and stores duplicates once. The manifest (every stick path,
its key, size and checksum) is uploaded last, so a half-finished upload is never visible, and
running upload again skips what is already there.

  python -m dj4eva.cloud upload "/Volumes/SANDISK USB"                  # rekordbox tracks and PIONEER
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
import re
import sys
import time
import unicodedata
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


def normal(path: str) -> str:
    return unicodedata.normalize("NFC", path).lower()


def stick_items(root: Path, only: set[str] | None = None) -> list[Item]:
    """The upload set read straight from the stick (only = pilot paths, keeps PIONEER/rekordbox)."""
    from .library import Library
    if only is None:
        lib = Library(str(root / "PIONEER" / "rekordbox" / "export.pdb"), str(root))
        wanted = {normal(t.file_path) for t in lib.tracks.values() if t.file_path}
        keep = "/pioneer/"
    else:
        wanted = {normal(p) for p in only}
        keep = "/pioneer/rekordbox/"
    return [f for f in iter_files(root) if normal(f.rel) in wanted or normal(f.rel).startswith(keep)]


AUDIO_EXTS = {".mp3", ".wav", ".aif", ".aiff", ".flac", ".m4a", ".aac", ".ogg"}


def _tokens(path: str) -> set[str]:
    """Loose word set of a filename, for judging fuzzy matches."""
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
    scope = "pioneer" if normal(item.rel).startswith("/pioneer/") else "audio"
    ext = PurePosixPath(item.rel).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
        ext = ".bin"
    return f"{scope}/{sha}{ext}"


def existing_keys(s3, bucket: str) -> dict:
    """key -> size for this library only (the resume check)."""
    out = {}
    for prefix in ("audio/", "pioneer/", "manifests/"):
        kw = {"Bucket": bucket, "MaxKeys": 1000, "Prefix": prefix}
        while True:
            r = s3.list_objects_v2(**kw)
            for o in r.get("Contents", []):
                out[o["Key"]] = o["Size"]
            if not r.get("IsTruncated"):
                break
            kw["ContinuationToken"] = r["NextContinuationToken"]
    return out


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


def read_manifest(s3, bucket: str):
    try:
        r = s3.get_object(Bucket=bucket, Key=MANIFEST_KEY)
    except Exception as e:
        if getattr(e, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None, None
        raise
    return r["Body"].read(), r["ETag"]


def upload(files: list[Item], cfg: dict, stick_name: str, dry_run: bool = False, workers: int = 12,
           replace: bool = False) -> dict:
    """Copy files to the bucket and write the manifest last. Returns the manifest.
    Checksums run one at a time (the disk reads are sequential anyway); the PUTs go out
    on a small pool, because most of the files are tiny and latency-bound."""
    s3 = r2_client(cfg) if not dry_run else None
    bucket = cfg["R2_BUCKET"]
    old, etag = read_manifest(s3, bucket) if s3 else (None, None)
    if old is not None and not replace:
        current = json.loads(old)
        songs = {normal(p) for p in current["files"] if not normal(p).startswith("/pioneer/")}
        missing = len(songs.difference(normal(f.rel) for f in files))
        if missing and (current.get("stick") != stick_name or missing > len(songs) / 4):
            raise SystemExit(f"This upload leaves out {missing} of {len(songs)} cloud songs. "
                             "Use --replace to replace the cloud library.")
    have = existing_keys(s3, bucket) if s3 else {}
    total = sum(f.size for f in files)
    manifest = {"version": 1, "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stick": stick_name, "files": {}}
    done = skipped = read = 0
    t0 = time.time()
    pending = []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers) if s3 else None
    for f in files:
        try:
            sha = sha256_file(f.abs)
        except OSError as e:
            if dry_run:
                print(f"  !! unreadable, left out: {f.rel} ({e})", file=sys.stderr)
                continue
            raise SystemExit(f"Unreadable file: {f.rel} ({e}). Cloud library unchanged.") from e
        read += f.size
        key = key_for(f, sha)
        manifest["files"][f.rel] = {"key": key, "size": f.size, "sha256": sha}
        if have.get(key) == f.size:
            skipped += 1
            continue
        if not dry_run:
            pending.append(pool.submit(s3.upload_file, str(f.abs), cfg["R2_BUCKET"], key))
            have[key] = f.size
        done += 1
        gb = read / 1e9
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
        body = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode()
        for data in (old, body):
            if data is not None:
                key = f"manifests/{hashlib.sha256(data).hexdigest()}.json"
                if have.get(key) != len(data):
                    s3.put_object(Bucket=bucket, Key=key, Body=data, ContentType="application/json")
        try:
            s3.put_object(Bucket=bucket, Key=MANIFEST_KEY, Body=body, ContentType="application/json",
                          **({"IfMatch": etag} if etag else {"IfNoneMatch": "*"}))
        except Exception as e:
            if getattr(e, "response", {}).get("Error", {}).get("Code") in ("PreconditionFailed", "412"):
                raise SystemExit("The cloud library changed while uploading. Start again.") from e
            raise
        print("manifest.json written last: the copy is now visible.", flush=True)
    return manifest


def fetch_manifest(cfg: dict) -> dict:
    data, _ = read_manifest(r2_client(cfg), cfg["R2_BUCKET"])
    if data is None:
        raise SystemExit("No manifest.json in the bucket: nothing has been fully uploaded yet.")
    return json.loads(data)


def verify(root: Path, cfg: dict, sample: int = 100) -> int:
    """Re-checksum random files on the stick and compare with the manifest + bucket."""
    import random
    s3 = r2_client(cfg)
    manifest = fetch_manifest(cfg)
    files = manifest["files"]
    pick = set(random.Random().sample(sorted(files), min(sample, len(files))))
    pick.update(p for p in files if normal(p).startswith("/pioneer/rekordbox/"))
    bad = 0
    for rel in pick:
        e = files[rel]
        p = root / rel.lstrip("/")
        try:
            args = {"Bucket": cfg["R2_BUCKET"], "Key": e["key"]}
            remote = e["sha256"]
            if remote not in e["key"]:
                head = s3.get_object(**args)
                remote = hashlib.file_digest(head["Body"], "sha256").hexdigest()
            else:
                head = s3.head_object(**args)
        except Exception:
            print(f"  MISSING {rel}"); bad += 1; continue
        local = sha256_file(p) if p.exists() else None
        ok = head["ContentLength"] == e["size"] and local == e["sha256"] == remote
        if not ok:
            bad += 1
            print(f"  MISMATCH {rel}: bucket {head['ContentLength']}B, manifest {e['size']}B, sha {'ok' if local == e['sha256'] == remote else 'DIFFERS'}")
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
    ap.add_argument("--replace", action="store_true", help="allow replacing a cloud library that contains other songs")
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
        upload(files, cfg, Path(args.usb_mount).name, args.dry_run, replace=args.replace)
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
    upload(stick_items(root, only), cfg, root.name, args.dry_run, replace=args.replace)


if __name__ == "__main__":
    sys.exit(main() or 0)
