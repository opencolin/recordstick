"""The DJ's library: load, search, find theme tracks, order for mixing, save playlists."""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict
from pathlib import Path

from .pdb import Pdb, Track
from .themes import THEMES, build_matcher, clean_terms, norm, resolve_theme
from . import names

# Camelot wheel: key name -> (number, letter)
_MINOR = ["Abm", "Ebm", "Bbm", "Fm", "Cm", "Gm", "Dm", "Am", "Em", "Bm", "F#m", "Dbm"]
_MAJOR = ["B", "F#", "Db", "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E"]
_ENH = {"G#": "Ab", "D#": "Eb", "A#": "Bb", "Gb": "F#", "C#": "Db", "Cb": "B", "Fb": "E", "E#": "F", "B#": "C"}


def camelot(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if re.fullmatch(r"(1[0-2]|[1-9])[ABab]", k):
        return k.upper()
    minor = k.endswith("m") and not k.endswith("maj")
    root = k[:-1] if minor else k.replace("maj", "")
    root = _ENH.get(root, root)
    table = _MINOR if minor else _MAJOR
    name = root + ("m" if minor else "")
    return f"{table.index(name) + 1}{'A' if minor else 'B'}" if name in table else ""


def keys_compatible(a: str, b: str) -> bool:
    ca, cb = camelot(a), camelot(b)
    if not ca or not cb:
        return True  # unknown key: don't penalise
    na, la, nb, lb = int(ca[:-1]), ca[-1], int(cb[:-1]), cb[-1]
    if na == nb:
        return True
    return la == lb and ((na - nb) % 12 in (1, 11))


def bpm_gap(a: float, b: float) -> float:
    """Percent tempo change, allowing half/double time."""
    if not a or not b:
        return 0.0
    return min(abs(a - b * f) / a * 100 for f in (0.5, 1, 2))


def _line(text: str) -> str:
    """One playlist line: no newlines or other control characters that could add entries."""
    return re.sub(r"[\x00-\x1f\x7f\u2028\u2029]+", " ", str(text)).strip()


def _folder(path: str) -> str:
    parts = [p for p in path.split("/") if p]
    return " / ".join(parts[1:-1]) if len(parts) > 2 else ""


class Library:
    def __init__(self, pdb_path: str, root: str | None = None, playlist_dir: str | None = None):
        self.pdb_path = os.path.expanduser(pdb_path)
        p = Path(self.pdb_path)
        guessed = p.parents[2] if len(p.parents) > 2 and p.parent.name == "rekordbox" else p.parent
        self.root = os.path.expanduser(root) if root else str(guessed)
        self.playlist_dir = Path(os.path.expanduser(playlist_dir)) if playlist_dir else names.home() / "playlists"
        self.loaded_at = 0.0
        self.tracks: dict[int, Track] = {}
        self.reload()

    @classmethod
    def from_env(cls) -> "Library":
        pdb = names.env("PDB")
        root = names.env("ROOT")
        if not pdb and root:   # just the stick given (the Claude Desktop extension asks only for that)
            pdb = str(Path(os.path.expanduser(root)) / "PIONEER" / "rekordbox" / "export.pdb")
        if not pdb:
            raise SystemExit("Set RECORDSTICK_PDB to the path of PIONEER/rekordbox/export.pdb, or RECORDSTICK_ROOT to the stick")
        return cls(pdb, root, names.env("PLAYLISTS"))

    def reload(self):
        self.tracks = {t.id: t for t in Pdb(self.pdb_path).tracks()}
        self.loaded_at = time.time()

    # ---- analysis files ----------------------------------------------------
    def anlz_file(self, t: Track) -> Path | None:
        """The track's ANLZ .DAT: on the stick if mounted, else next to the export.pdb copy."""
        if not t.analyze_path:
            return None
        rel = t.analyze_path.lstrip("/")
        pioneer = Path(self.pdb_path).parents[1]  # .../PIONEER (or a copy of it)
        for c in (Path(self.root) / rel, pioneer / rel.split("/", 1)[-1] if rel.startswith("PIONEER/") else None):
            if c is not None and c.is_file():
                return c
        return None

    def cues(self, ids: list[int]) -> list[dict]:
        from . import anlz
        out = []
        for i in ids:
            t = self.tracks.get(i)
            if not t:
                continue
            f = self.anlz_file(t)
            info = {"available": False, "reason": "no analysis file found"} if f is None else anlz.read(f)
            out.append(self.brief(t, **info))
        return out

    def transition(self, from_id: int, to_id: int, bars: int | None = None, kind: str | None = None) -> dict:
        """A planned transition between two tracks, from their beat grids, cues, tempos and keys."""
        from . import anlz, transitions

        def info(i):
            t = self.tracks.get(int(i))
            if not t:
                raise ValueError(f"no track with id {i}")
            f = self.anlz_file(t)
            d = {"id": t.id, "title": t.title, "artist": t.artist, "bpm": t.bpm, "key": t.key, "genre": t.genre,
                 "album": t.album, "remixer": t.remixer,
                 "duration_ms": t.duration_s * 1000, "beats": [], "memory_cues": [], "hot_cues": []}
            if f is not None:
                a = anlz.read(f)
                d.update(memory_cues=a["memory_cues"], hot_cues=a["hot_cues"], beats=anlz.waveforms(f)["beats"])
            return d
        return transitions.plan(info(from_id), info(to_id), bars, kind)

    def without_cues(self, ids: list[int] | None = None, limit: int = 100) -> dict:
        from . import anlz
        pool = [self.tracks[i] for i in ids if i in self.tracks] if ids else list(self.tracks.values())
        missing, no_file = [], 0
        for t in pool:
            f = self.anlz_file(t)
            if f is None:
                no_file += 1
            elif not anlz.has_cues(f):
                missing.append(t)
        return {"checked": len(pool), "without_cues": len(missing), "no_analysis_file": no_file,
                "with_cues": len(pool) - len(missing) - no_file,
                "tracks": [self.brief(t) for t in missing[:limit]]}

    # ---- duplicates --------------------------------------------------------
    def duplicates(self, ids: list[int] | None = None, limit: int = 50) -> dict:
        """Same song stored more than once: same artist and title (ignoring "Original Mix", case, accents,
        punctuation) and lengths within 3 seconds. Suggests which copy to keep."""
        import re
        from collections import defaultdict

        from . import anlz
        from .themes import norm
        pool = [self.tracks[i] for i in ids if i in self.tracks] if ids else list(self.tracks.values())
        strip = re.compile(r"\b(original mix|original)\b")
        groups = defaultdict(list)
        for t in pool:
            key = (norm(t.artist), strip.sub("", norm(t.title)).strip())
            if key[1]:
                groups[key].append(t)
        lossless = {".flac", ".wav", ".aif", ".aiff", ".alac"}

        def size(t):
            try:
                return os.path.getsize(os.path.join(self.root, t.file_path.lstrip("/")))
            except OSError:
                return None

        out = []
        for ts in groups.values():
            ts.sort(key=lambda t: t.duration_s)
            clusters, cur = [], [ts[0]]
            for t in ts[1:]:
                if t.duration_s - cur[-1].duration_s <= 3:
                    cur.append(t)
                else:
                    clusters.append(cur)
                    cur = [t]
            clusters.append(cur)
            for c in clusters:
                if len(c) < 2:
                    continue
                rows = []
                for t in c:
                    f = self.anlz_file(t)
                    rows.append({"id": t.id, "path": t.file_path, "format": Path(t.file_path).suffix.lower().lstrip("."),
                                 "mb": round(size(t) / 2**20, 1) if size(t) else None,
                                 "playlists": t.playlists, "has_cues": bool(f and anlz.has_cues(f)),
                                 "play_count": t.play_count, "rating": t.rating})
                best = max(rows, key=lambda r: (len(r["playlists"]) > 0, r["has_cues"],
                                                "." + r["format"] in lossless, r["mb"] or 0, r["play_count"]))
                out.append({"artist": c[0].artist, "title": c[0].title, "copies": rows, "keep": best["id"],
                            "why_keep": "in a playlist" if best["playlists"] else "has cues" if best["has_cues"]
                            else "lossless" if "." + best["format"] in lossless else "largest file"})
        out.sort(key=lambda g: (g["artist"].lower(), g["title"].lower()))
        return {"checked": len(pool), "duplicate_groups": len(out),
                "extra_copies": sum(len(g["copies"]) - 1 for g in out), "groups": out[:limit]}

    # ---- views -------------------------------------------------------------
    def brief(self, t: Track, **extra) -> dict:
        d = {"id": t.id, "artist": t.artist, "title": t.title, "album": t.album, "genre": t.genre,
             "bpm": round(t.bpm, 1), "key": t.key, "camelot": camelot(t.key),
             "length": f"{t.duration_s // 60}:{t.duration_s % 60:02d}", "year": t.year or None}
        d.update(extra)
        return d

    def overview(self) -> dict:
        from collections import Counter
        ts = list(self.tracks.values())
        bpms = sorted(t.bpm for t in ts if t.bpm)
        mounted = os.path.isdir(os.path.join(self.root, "Contents")) or os.path.isdir(os.path.join(self.root, "PIONEER"))
        return {
            "source": self.pdb_path,
            "stick_root": self.root,
            "stick_mounted": mounted,
            "tracks": len(ts),
            "hours": round(sum(t.duration_s for t in ts) / 3600, 1),
            "bpm_range": [bpms[0], bpms[-1]] if bpms else None,
            "bpm_median": bpms[len(bpms) // 2] if bpms else None,
            "top_genres": Counter(t.genre or "(none)" for t in ts).most_common(25),
            "keys": Counter(camelot(t.key) or "?" for t in ts).most_common(24),
            "playlists_on_stick": sorted({p for t in ts for p in t.playlists}),
            "built_in_themes": {n: th.description for n, th in THEMES.items()},
            "playlist_output_dir": str(self.playlist_dir),
        }

    def get(self, ids: list[int]) -> list[dict]:
        return [self.brief(self.tracks[i], path=self.tracks[i].file_path, comment=self.tracks[i].comment)
                for i in ids if i in self.tracks]

    def _filter(self, t: Track, bpm_min, bpm_max, genres, keys) -> bool:
        if bpm_min and t.bpm < bpm_min:
            return False
        if bpm_max and t.bpm > bpm_max:
            return False
        if genres and norm(t.genre) not in {norm(g) for g in genres}:
            return False
        if keys and camelot(t.key) not in {camelot(k) or k.upper() for k in keys}:
            return False
        return True

    def search(self, query: str = "", artist: str = "", genres: list[str] | None = None,
               bpm_min: float | None = None, bpm_max: float | None = None, keys: list[str] | None = None,
               limit: int = 50) -> dict:
        words = norm(query).split()
        a = norm(artist)
        hits = []
        for t in self.tracks.values():
            if not self._filter(t, bpm_min, bpm_max, genres, keys):
                continue
            if a and a not in norm(t.artist):
                continue
            hay = norm(" ".join([t.artist, t.title, t.album, t.genre, t.comment, t.remixer]))
            if all(w in hay for w in words):
                hits.append(t)
        hits.sort(key=lambda t: (t.artist.lower(), t.title.lower()))
        return {"total": len(hits), "tracks": [self.brief(t) for t in hits[:limit]]}

    def theme_tracks(self, theme: str, extra_terms: list[str] | None = None, weak_terms: list[str] | None = None,
                     exclude_terms: list[str] | None = None, use_built_in: bool = True,
                     genres: list[str] | None = None, bpm_min: float | None = None, bpm_max: float | None = None,
                     include_maybe: bool = True, limit: int = 300) -> dict:
        base = resolve_theme(theme) if use_built_in else None
        strong = list(base.strong if base else []) + clean_terms(extra_terms)
        weak = list(base.weak if base else []) + clean_terms(weak_terms)
        exclude = list(base.exclude if base else []) + clean_terms(exclude_terms)
        if not strong and not weak:
            return {"error": f'No built-in lexicon for "{theme}". Pass extra_terms (and weak_terms) with the '
                             "words and phrases that signal this theme, in several languages.",
                    "built_in_themes": sorted(THEMES)}
        match = build_matcher(strong, weak, exclude)
        found = []
        for t in self.tracks.values():
            if not self._filter(t, bpm_min, bpm_max, genres, None):
                continue
            m = match({"title": t.title, "album": t.album, "genre": t.genre, "comment": t.comment,
                       "artist": t.artist, "folder": _folder(t.file_path)})
            if m and (include_maybe or m.strength == "strong"):
                found.append((m, t))
        rank = {"strong": 0, "album": 1, "maybe": 2}
        found.sort(key=lambda mt: (rank[mt[0].strength], -mt[0].score, mt[1].artist.lower()))
        seen, unique, dupes = set(), [], 0
        for m, t in found:  # the same song can be in the library more than once
            k = (norm(t.artist), norm(t.title))
            if k in seen:
                dupes += 1
                continue
            seen.add(k)
            unique.append((m, t))
        found = unique
        count = lambda s: sum(1 for m, _ in found if m.strength == s)
        return {
            "theme": theme,
            "built_in_lexicon": base.name if base else None,
            "terms": {"strong": strong, "weak": weak, "exclude": exclude},
            "total": len(found), "strong": count("strong"), "album_only": count("album"), "maybe": count("maybe"),
            "duplicates_hidden": dupes,
            "how_to_read": "strong = the title or genre fits; album_only = only the release name fits (often a "
                           "label compilation, check it); maybe = a weak word or the artist name. Judge the "
                           "album_only and maybe tracks yourself before saving.",
            "minutes": round(sum(t.duration_s for _, t in found) / 60),
            "tracks": [self.brief(t, score=m.score, strength=m.strength, reasons=m.reasons) for m, t in found[:limit]],
        }

    def order(self, ids: list[int], start: str = "lowest_bpm") -> dict:
        pool = [self.tracks[i] for i in dict.fromkeys(ids) if i in self.tracks]
        if not pool:
            return {"tracks": []}
        pool.sort(key=lambda t: t.bpm)
        cur = pool.pop(0 if start == "lowest_bpm" else -1)
        out = [self.brief(cur, transition="start")]
        clashes = 0
        while pool:
            def cost(t):
                return bpm_gap(cur.bpm, t.bpm) + (0 if keys_compatible(cur.key, t.key) else 4) + 0.01 * t.bpm
            nxt = min(pool, key=cost)
            pool.remove(nxt)
            ok = keys_compatible(cur.key, nxt.key)
            clashes += not ok
            note = f"{bpm_gap(cur.bpm, nxt.bpm):.1f}% tempo, keys {camelot(cur.key) or '?'}→{camelot(nxt.key) or '?'}" + ("" if ok else " (key clash)")
            out.append(self.brief(nxt, transition=note))
            cur = nxt
        return {"tracks": out, "key_clashes": clashes,
                "minutes": round(sum(self.tracks[t["id"]].duration_s for t in out) / 60)}

    def save_playlist(self, name: str, ids: list[int], order_for_mix: bool = True, notes: str = "") -> dict:
        ids = [i for i in dict.fromkeys(ids) if i in self.tracks]
        if not ids:
            return {"error": "None of those track ids are in the library."}
        if order_for_mix:
            ids = [t["id"] for t in self.order(ids)["tracks"]]
        safe = re.sub(r"[^\w\- ]+", "", name).strip()[:80] or "playlist"
        self.playlist_dir.mkdir(parents=True, exist_ok=True)
        base = self.playlist_dir / safe
        tracks = [self.tracks[i] for i in ids]
        abs_path = lambda t: os.path.join(self.root, t.file_path.lstrip("/"))
        with open(f"{base}.m3u8", "w", encoding="utf-8") as f:
            f.write(f"#EXTM3U\n#PLAYLIST:{_line(name)}\n")
            for t in tracks:
                f.write(f"#EXTINF:{t.duration_s},{_line(t.artist)} - {_line(t.title)}\n{_line(abs_path(t))}\n")
        with open(f"{base}.paths.txt", "w", encoding="utf-8") as f:  # one path per line (tkit-driver playlist input)
            f.write("".join(_line(abs_path(t)) + "\n" for t in tracks))
        with open(f"{base}.json", "w", encoding="utf-8") as f:
            json.dump({"name": name, "notes": notes, "created": time.strftime("%Y-%m-%d %H:%M"),
                       "source": self.pdb_path, "tracks": [asdict(t) for t in tracks]}, f, ensure_ascii=False, indent=1)
        return {"name": name, "tracks": len(tracks), "minutes": round(sum(t.duration_s for t in tracks) / 60),
                "files": [f"{base}.m3u8", f"{base}.paths.txt", f"{base}.json"],
                "next_step": "To put it on the USB stick as a rekordbox playlist, run the stick export "
                             "with the .paths.txt file (see README)."}
