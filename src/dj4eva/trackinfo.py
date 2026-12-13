"""Clean up track info (title, artist, album, genre) on a stick, with suggestions from Deezer and YouTube Music.

Three steps, the DJ approves before the last one:
1. find_messy: read-only scan for HTML leftovers (&#39;), "Artist - Title" in the title, "(Official Video)"
   and similar junk, missing artists, filename-like titles, missing genres. Local fixes are proposed.
2. suggest: look tracks up by text in Deezer's public catalogue API and, if ytmusicapi is installed,
   YouTube Music search. Only metadata is fetched (titles, artists, albums, genres, durations), never audio.
   Candidates are scored on title, artist and duration and nothing is applied.
3. apply: write the approved edits to export.pdb and exportLibrary.db as one verified write. The stick's
   database folder is backed up first and put back if any check fails.
"""
from __future__ import annotations

import difflib
import html
import json
import re
import shutil
import sqlite3
import struct
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

from . import onelibrary, stick
from .pdb import Pdb, T_ALBUMS, T_ARTISTS, T_GENRES, T_TRACKS, dstr
from .pdbwrite import HEADER, PAGE, PdbWriter, PdbWriteError, encode_string

FIELDS = ("title", "artist", "album", "genre")
TITLE = 17  # index of the title among a track row's 21 strings
STRINGS_AT, STRINGS_END = 0x5E, 0x88
JUNK = re.compile(
    r"\s*[\(\[]\s*(?:official\s+)?(?:music\s+video|video|audio|lyric\s+video|lyrics?|visuali[sz]er|"
    r"hd|hq|4k|free\s+download|out\s+now)\s*[\)\]]", re.I)
UNKNOWN = {"", "unknown", "unknown artist", "various", "various artists", "artist", "<unknown>"}
UA = "recordstick (track info lookup)"


class TrackInfoError(Exception):
    pass


# ---------------------------------------------------------------- 1. find what's messy

def _clean(s: str) -> str:
    s = html.unescape(s)
    s = JUNK.sub("", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def issues_for(t) -> tuple[list[str], dict]:
    """(problems, proposed local fix) for one track."""
    problems, fix = [], {}
    for f in ("title", "artist", "album"):
        v = getattr(t, f)
        if html.unescape(v) != v:
            problems.append(f"HTML codes in the {f} ({v!r})")
            fix[f] = html.unescape(v).strip()
    title = fix.get("title", t.title)
    artist = fix.get("artist", t.artist)
    if JUNK.search(title):
        problems.append("video or upload junk in the title")
        title = fix["title"] = _clean(title)
    if artist.strip().lower() in UNKNOWN:
        if " - " in title:
            a, b = title.split(" - ", 1)
            problems.append("no artist; the title looks like 'Artist - Title'")
            fix["artist"], title = a.strip(), b.strip()
            fix["title"] = title
        else:
            problems.append("no artist")
    elif title.lower().startswith(artist.lower() + " - "):
        problems.append("the artist is repeated in the title")
        title = fix["title"] = title[len(artist) + 3:].strip()
    m = re.match(r"^(?:\d{1,2}|[A-D]\d)[ .\-_]+(?=\D)", title)
    if m and len(title) > m.end() + 2:
        problems.append("the title starts with a track number")
        title = fix["title"] = title[m.end():].strip()
    if re.search(r"\.(mp3|m4a|wav|aiff?|flac)$", title, re.I) or re.match(r"^\d{5,}_", title) \
            or ("_" in title and " " not in title):
        problems.append("the title looks like a file name")
    if not t.genre.strip():
        problems.append("no genre")
    fix = {k: v for k, v in fix.items() if v and v != getattr(t, k)}
    return problems, fix


def find_messy(root: str | Path, limit: int = 50, ids: list[int] | None = None) -> dict:
    tracks = Pdb(str(stick.pdb_path(Path(root)))).tracks()
    want = set(ids or [])
    out, counts = [], {}
    for t in tracks:
        if want and t.id not in want:
            continue
        problems, fix = issues_for(t)
        if not problems:
            continue
        for p in problems:
            key = p.split(" (")[0]
            counts[key] = counts.get(key, 0) + 1
        if len(out) < limit:
            out.append({"id": t.id, "title": t.title, "artist": t.artist, "album": t.album, "genre": t.genre,
                        "problems": problems, "local_fix": fix})
    n = sum(1 for t in tracks if (not want or t.id in want) and issues_for(t)[0])
    return {"tracks_checked": len(want) or len(tracks), "messy": n, "by_problem": counts, "tracks": out,
            "note": "local_fix is worked out from the text alone. Use suggest_track_info for missing artists, "
                    "albums and genres. Nothing has been changed."}


# ---------------------------------------------------------------- 2. suggestions (metadata only)

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", _clean(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(feat|ft|featuring)\b\.?.*?(?=[\(\[]|$)", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _sim(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def score(want: dict, cand: dict) -> float:
    s_title = _sim(want["title"], cand["title"])
    s_artist = _sim(want["artist"], cand["artist"]) if want["artist"].strip().lower() not in UNKNOWN else 0.5
    d1, d2 = want.get("duration_s") or 0, cand.get("duration_s") or 0
    s_dur = 0.5 if not d1 or not d2 else max(0.0, 1 - abs(d1 - d2) / 30)
    return round(0.5 * s_title + 0.3 * s_artist + 0.2 * s_dur, 3)


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


_album_cache: dict[int, dict] = {}


def deezer(title: str, artist: str, limit: int = 5, get=_get_json) -> list[dict]:
    """Search Deezer's public catalogue (api.deezer.com, no key). Metadata only."""
    queries = []
    if artist.strip().lower() not in UNKNOWN:
        queries.append(f'artist:"{artist}" track:"{title}"')
    queries.append(f"{artist} {title}".strip())
    seen, out = set(), []
    for q in queries:
        data = get("https://api.deezer.com/search?" + urllib.parse.urlencode({"q": q, "limit": limit}))
        for d in data.get("data", []):
            if d.get("type", "track") != "track" or d["id"] in seen:
                continue
            seen.add(d["id"])
            out.append({"source": "deezer", "title": d.get("title", ""), "artist": d.get("artist", {}).get("name", ""),
                        "album": d.get("album", {}).get("title", ""), "album_id": d.get("album", {}).get("id"),
                        "duration_s": d.get("duration") or 0, "link": d.get("link", "")})
        if out:
            break
        time.sleep(0.1)  # Deezer allows 50 requests per 5 s
    return out


def deezer_album(album_id: int, get=_get_json) -> dict:
    if album_id not in _album_cache:
        a = get(f"https://api.deezer.com/album/{int(album_id)}")
        _album_cache[album_id] = {"genres": [g["name"] for g in a.get("genres", {}).get("data", [])],
                                  "year": (a.get("release_date") or "")[:4], "label": a.get("label", "")}
    return _album_cache[album_id]


def ytmusic(title: str, artist: str, limit: int = 5) -> list[dict]:
    """YouTube Music search through ytmusicapi (optional, MIT). Song metadata only; nothing is downloaded."""
    try:
        from ytmusicapi import YTMusic
    except ImportError:
        raise TrackInfoError("YouTube Music suggestions need ytmusicapi: install the metadata extra (pip install 'dj4eva-library[metadata]')")
    res = YTMusic().search(f"{artist} {title}".strip(), filter="songs", limit=limit)
    return [{"source": "ytmusic", "title": r.get("title", ""),
             "artist": ", ".join(a["name"] for a in r.get("artists") or []),
             "album": (r.get("album") or {}).get("name", ""), "duration_s": r.get("duration_seconds") or 0,
             "link": f"https://music.youtube.com/watch?v={r['videoId']}" if r.get("videoId") else ""}
            for r in res[:limit]]


def suggest(root: str | Path, ids: list[int], sources: list[str] | None = None, threshold: float = 0.75,
            lookups: dict | None = None) -> dict:
    """Candidates from each source for each track, best first, with the fields that would change."""
    sources = sources or ["deezer", "ytmusic"]
    bad = set(sources) - {"deezer", "ytmusic"}
    if bad:
        raise TrackInfoError(f"unknown source {sorted(bad)}: use 'deezer' and/or 'ytmusic'")
    if len(ids) > 50:
        raise TrackInfoError("ask about 50 tracks at a time at most")
    lookups = lookups or {"deezer": deezer, "ytmusic": ytmusic, "deezer_album": deezer_album}
    by_id = {t.id: t for t in Pdb(str(stick.pdb_path(Path(root)))).tracks()}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise TrackInfoError(f"not on the stick: {missing[:10]}")
    out, errors = [], []
    for i in ids:
        t = by_id[i]
        _, local = issues_for(t)
        want = {"title": local.get("title", t.title), "artist": local.get("artist", t.artist),
                "duration_s": t.duration_s}
        cands = []
        for src in sources:
            try:
                cands += lookups[src](_clean(want["title"]), want["artist"])
            except TrackInfoError as e:
                errors.append(str(e))
            except Exception as e:  # noqa: BLE001: one source failing shouldn't stop the others
                errors.append(f"{src}: {type(e).__name__}: {e}"[:200])
        for c in cands:
            c["score"] = score(want, c)
        cands.sort(key=lambda c: -c["score"])
        best = cands[0] if cands and cands[0]["score"] >= threshold else None
        proposed = {}
        if best:
            if best["source"] == "deezer" and best.get("album_id"):
                try:
                    extra = lookups["deezer_album"](best["album_id"])
                    best.update({k: v for k, v in extra.items() if v})
                except Exception as e:  # noqa: BLE001
                    errors.append(f"deezer album: {e}"[:200])
            for f in FIELDS:
                v = (best.get("genres") or [""])[0] if f == "genre" else best.get(f, "")
                if v and v != getattr(t, f):
                    proposed[f] = v
        out.append({"id": i, "now": {f: getattr(t, f) for f in FIELDS}, "local_fix": local,
                    "best": best, "proposed": proposed,
                    "candidates": [{k: c.get(k) for k in ("source", "score", "title", "artist", "album", "duration_s", "link")}
                                   for c in cands[:4]]})
    errors = sorted(set(errors))
    return {"tracks": out, "errors": errors,
            "note": "Nothing has been changed. Show the DJ the proposed edits; apply only the ones they approve "
                    "with fix_track_info. Matches under the threshold have no proposal."}


# ---------------------------------------------------------------- 3. apply (export.pdb + exportLibrary.db)

def _raw_len(buf, pos: int) -> int:
    b = buf[pos]
    return b >> 1 if b & 1 else struct.unpack_from("<H", buf, pos + 1)[0]


def _check_edits(edits: list[dict], tracks: dict) -> list[dict]:
    clean = []
    for e in edits:
        if "id" not in e:
            raise TrackInfoError("every edit needs the track id")
        tid = int(e["id"])
        if tid not in tracks:
            raise TrackInfoError(f"track {tid} is not on the stick")
        extra = set(e) - {"id", *FIELDS}
        if extra:
            raise TrackInfoError(f"only {', '.join(FIELDS)} can be changed (got {sorted(extra)})")
        fields = {}
        for f in FIELDS:
            if f in e:
                v = re.sub(r"\s+", " ", str(e[f])).strip()
                if not v and f in ("title", "artist"):
                    raise TrackInfoError(f"track {tid}: the {f} can't be empty")
                if len(v) > 250:
                    raise TrackInfoError(f"track {tid}: the {f} is too long")
                if v != getattr(tracks[tid], f):
                    fields[f] = v
        if fields:
            clean.append({"id": tid, **fields})
    if len({e["id"] for e in clean}) != len(clean):
        raise TrackInfoError("a track appears twice in the edits: merge them")
    return clean


class _Names:
    """Artist, album and genre rows by name, adding new rows when a name is new."""

    def __init__(self, w: PdbWriter):
        r = Pdb(bytes(w.d))
        self.w = w
        self.maps = {T_ARTISTS: r.artists(), T_ALBUMS: r.albums(), T_GENRES: r.id_name(T_GENRES)}
        self.added: list[str] = []

    def _set_shift(self, page: int, slot: int, at: int = 2) -> None:
        pos = page * PAGE + HEADER + self.w.u16(page, self.w.slot_pos(slot))
        struct.pack_into("<H", self.w.d, pos + at, slot * 0x20)

    def id_for(self, t: int, name: str) -> int:
        if not name:
            return 0
        m = self.maps[t]
        for i, n in sorted(m.items()):
            if n == name:
                return i
        new = max(m, default=0) + 1
        if t == T_ARTISTS:
            row = struct.pack("<HHIBB", 0x60, 0, new, 3, 0x0A) + encode_string(name)
        elif t == T_ALBUMS:
            row = struct.pack("<HHIIIIBB", 0x80, 0, 0, 0, new, 0, 3, 0x16) + encode_string(name)
        else:
            row = struct.pack("<I", new) + encode_string(name)
        page, slot = self.w.insert(t, row)
        if t != T_GENRES:
            self._set_shift(page, slot)
        m[new] = name
        self.added.append({T_ARTISTS: "artist", T_ALBUMS: "album", T_GENRES: "genre"}[t] + f" {name!r}")
        return new


def plan_edits(old: bytes, edits: list[dict]) -> tuple[bytes, list[dict], list[str]]:
    """New export.pdb bytes with the edits applied, proven: edited tracks read back as asked, the rest unchanged."""
    before = {t.id: t for t in Pdb(old).tracks()}
    edits = _check_edits(edits, before)
    if not edits:
        return old, [], []
    w = PdbWriter(old)
    names = _Names(w)
    rows = {struct.unpack_from("<I", w.d, at + 0x48)[0]: (p, i, at) for p, i, at in w.rows(T_TRACKS)}
    for e in edits:
        p, slot, at = rows[e["id"]]
        ids = {}
        if "artist" in e:
            ids[0x44] = names.id_for(T_ARTISTS, e["artist"])
        if "album" in e:
            ids[0x40] = names.id_for(T_ALBUMS, e["album"])
        if "genre" in e:
            ids[0x3C] = names.id_for(T_GENRES, e["genre"])
        if "title" not in e:
            for field, v in ids.items():
                w.set_u32_in_row(p, slot, at, field, v)
            continue
        # A title lives inside the track row: rebuild the row with the new string and put it in again
        offs = struct.unpack_from("<21H", w.d, at + STRINGS_AT)
        if min(offs) < STRINGS_END:
            raise PdbWriteError(f"track {e['id']}: unexpected string layout; not changing its title")
        head = bytearray(w.d[at:at + STRINGS_END])
        for field, v in ids.items():
            struct.pack_into("<I", head, field, v)
        body, new_offs = b"", []
        for k, o in enumerate(offs):
            raw = encode_string(e["title"]) if k == TITLE else bytes(w.d[at + o:at + o + _raw_len(w.d, at + o)])
            new_offs.append(STRINGS_END + len(body))
            body += raw
        struct.pack_into("<21H", head, STRINGS_AT, *new_offs)
        w.delete_row(p, slot)
        page, new_slot = w.insert(T_TRACKS, bytes(head) + body)
        names._set_shift(page, new_slot)
        rows[e["id"]] = (page, new_slot, page * PAGE + HEADER + w.u16(page, w.slot_pos(new_slot)))
    new = w.to_bytes()
    after = {t.id: t for t in Pdb(new).tracks()}
    if set(after) != set(before):
        raise PdbWriteError("the set of tracks changed")
    wanted = {e["id"]: e for e in edits}
    for tid, t in after.items():
        exp = before[tid]
        if tid in wanted:
            for f in FIELDS:
                if getattr(t, f) != wanted[tid].get(f, getattr(exp, f)):
                    raise PdbWriteError(f"track {tid}: {f} reads back as {getattr(t, f)!r}")
            rest = [f for f in exp.__dataclass_fields__ if f not in FIELDS]
            if any(getattr(t, f) != getattr(exp, f) for f in rest):
                raise PdbWriteError(f"track {tid}: something other than its info changed")
        elif t != exp:
            raise PdbWriteError(f"track {tid} changed but was not edited")
    return new, edits, names.added


def _mirror(db_dir: Path, edits: list[dict], paths: dict[int, str], work: Path) -> bytes | None:
    """Apply the same edits to exportLibrary.db (newer players). None when the stick has none."""
    src = db_dir / "exportLibrary.db"
    if not src.is_file():
        return None
    tmp = work / "exportLibrary.db"
    shutil.copy2(src, tmp)
    if (db_dir / "exportLibrary.db-wal").is_file():
        shutil.copy2(db_dir / "exportLibrary.db-wal", work / "exportLibrary.db-wal")
    conn = onelibrary.connect(tmp)
    try:
        def ident(table: str, name: str) -> int | None:
            if not name:
                return None
            row = conn.execute(f"SELECT {table}_id FROM {table} WHERE name = ? ORDER BY {table}_id LIMIT 1",
                               (name,)).fetchone()
            return row[0] if row else conn.execute(f"INSERT INTO {table} (name) VALUES (?)", (name,)).lastrowid

        conn.execute("BEGIN IMMEDIATE")
        for e in edits:
            cid = conn.execute("SELECT content_id FROM content WHERE path = ?", (paths[e["id"]],)).fetchall()
            if len(cid) != 1:
                raise TrackInfoError(f"exportLibrary.db has {len(cid)} rows for {paths[e['id']]}")
            sets = {}
            if "title" in e:
                sets["title"] = e["title"]
            for f, col in (("artist", "artist_id_artist"), ("album", "album_id"), ("genre", "genre_id")):
                if f in e:
                    sets[col] = ident(f, e[f])
            conn.execute(f"UPDATE content SET {', '.join(k + ' = ?' for k in sets)} WHERE content_id = ?",
                         (*sets.values(), cid[0][0]))
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for e in edits:
            got = conn.execute(
                "SELECT c.title, ar.name, al.name, g.name FROM content c LEFT JOIN artist ar ON ar.artist_id = c.artist_id_artist "
                "LEFT JOIN album al ON al.album_id = c.album_id LEFT JOIN genre g ON g.genre_id = c.genre_id "
                "WHERE c.path = ?", (paths[e["id"]],)).fetchone()
            for f, v in zip(FIELDS, got):
                if f in e and (v or "") != e[f]:
                    raise TrackInfoError(f"exportLibrary.db: track {e['id']} {f} reads back as {v!r}")
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise TrackInfoError("exportLibrary.db failed its integrity check")
    except sqlite3.Error as e:
        raise TrackInfoError(f"exportLibrary.db: {e}") from e
    finally:
        conn.close()
    for ext in ("-wal", "-shm"):
        p = work / f"exportLibrary.db{ext}"
        if p.exists() and p.stat().st_size:
            raise TrackInfoError("exportLibrary.db did not fold its journal back in")
        p.unlink(missing_ok=True)
    return tmp.read_bytes()


def apply(root: str | Path, edits: list[dict]) -> dict:
    root = Path(root)
    old = stick.pdb_path(root).read_bytes()
    new, done, added = plan_edits(old, edits)
    if not done:
        return {"stick": str(root), "changed": 0, "note": "nothing to change"}
    paths = {t.id: t.file_path for t in Pdb(old).tracks() if t.id in {d["id"] for d in done}}
    with onelibrary.workdir() as tmp:
        one = _mirror(root / stick.DB, done, paths, Path(tmp))
        out = stick._commit(root, new, f"before editing info of {len(done)} tracks", onelib=one)
    return {"stick": str(root), "changed": len(done), "edits": done, "new_names": added, **out,
            "exportLibrary_db": {"updated": one is not None}}
