"""What the app's stick screen lists at each step, the way a CDJ/XDJ browse screen does: a top level of
categories (PLAYLIST, TRACK, ARTIST, ...), lists inside them, and track lists at the bottom.

Every row is a dict. A row you can step into has "go": the request for the next level. A track row has "t": "track"
and the track's details. browse() takes {"cat": ..., "value": ...} and returns {"title", "rows", "sorted"};
"sorted" says the rows are in alphabetical order, so the screen can jump by letter (else it jumps by page).
"""
from __future__ import annotations

from collections import defaultdict

from .library import Library, camelot
from .pdbwrite import playlist_state

CATEGORIES = [("PLAYLIST", "playlist"), ("TRACK", "track"), ("ARTIST", "artist"), ("ALBUM", "album"),
              ("GENRE", "genre"), ("KEY", "key"), ("BPM", "bpm"), ("FOLDER", "folder")]
NONE = "(none)"


def _fold(s: str) -> str:
    return (s or "").casefold().strip()


def track_row(t) -> dict:
    return {"t": "track", "id": t.id, "title": t.title or "", "artist": t.artist or "", "album": t.album or "",
            "genre": t.genre or "", "bpm": round(t.bpm, 2) if t.bpm else None, "key": camelot(t.key) or t.key or "",
            "time": t.duration_s or 0, "rating": t.rating or 0, "year": t.year or None, "label": t.label or "",
            "comment": (t.comment or "")[:200], "path": t.file_path}


def _tracks(ts, sort=True) -> list[dict]:
    if sort:
        ts = sorted(ts, key=lambda t: (_fold(t.title), _fold(t.artist), t.id))
    return [track_row(t) for t in ts]


def _groups(lib: Library, cat: str, field) -> list[dict]:
    counts: dict = defaultdict(int)
    for t in lib.tracks.values():
        counts[field(t)] += 1
    return [{"t": "group", "label": k if k not in ("", None) else NONE, "count": n, "go": {"cat": cat, "value": k}}
            for k, n in counts.items()]


def _key_order(k: str):
    # Camelot wheel order: 1A 1B 2A 2B ... 12B, then anything else.
    num, letter = k[:-1], k[-1:]
    return (0, int(num), letter) if num.isdigit() and letter in "AB" else (1, 0, k)


def browse(lib: Library, pdb_bytes: bytes, req: dict | None) -> dict:
    req = req or {}
    cat, value = req.get("cat"), req.get("value")
    ts = lib.tracks.values()

    if not cat:
        return {"title": "", "sorted": False,
                "rows": [{"t": "cat", "label": label, "go": {"cat": c}} for label, c in CATEGORIES]}

    if cat == "track":
        return {"title": "TRACK", "sorted": True, "rows": _tracks(ts)}

    if cat in ("artist", "album", "genre"):
        if value is None:
            rows = sorted(_groups(lib, cat, lambda t: getattr(t, cat) or ""), key=lambda r: (r["label"] == NONE, _fold(r["label"])))
            return {"title": cat.upper(), "sorted": True, "rows": rows}
        return {"title": value or NONE, "sorted": True, "rows": _tracks(t for t in ts if (getattr(t, cat) or "") == value)}

    if cat == "key":
        if value is None:
            rows = sorted(_groups(lib, "key", lambda t: camelot(t.key) or t.key or ""), key=lambda r: _key_order(r["go"]["value"]))
            return {"title": "KEY", "sorted": False, "rows": rows}
        return {"title": value or NONE, "sorted": True, "rows": _tracks(t for t in ts if (camelot(t.key) or t.key or "") == value)}

    if cat == "bpm":
        if value is None:
            rows = sorted(_groups(lib, "bpm", lambda t: int(round(t.bpm)) if t.bpm else 0), key=lambda r: r["go"]["value"])
            for r in rows:
                r["label"] = f"{r['go']['value']} BPM" if r["go"]["value"] else NONE
            return {"title": "BPM", "sorted": False, "rows": rows}
        v = int(value)
        return {"title": f"{v} BPM" if v else NONE, "sorted": True,
                "rows": _tracks(t for t in ts if (int(round(t.bpm)) if t.bpm else 0) == v)}

    if cat == "folder":
        base = (value or "/Contents").rstrip("/")
        subs: dict = defaultdict(int)
        here = []
        for t in ts:
            p = t.file_path
            if not p.startswith(base + "/"):
                continue
            rest = p[len(base) + 1:]
            if "/" in rest:
                subs[rest.split("/", 1)[0]] += 1
            else:
                here.append(t)
        rows = [{"t": "folder", "label": name, "count": n, "go": {"cat": "folder", "value": f"{base}/{name}"}}
                for name, n in sorted(subs.items(), key=lambda kv: _fold(kv[0]))]
        here.sort(key=lambda t: _fold(t.file_path))
        return {"title": base.rsplit("/", 1)[-1] or "FOLDER", "sorted": True, "rows": rows + _tracks(here, sort=False)}

    if cat == "playlist":
        tree, lists, order = playlist_state(pdb_bytes)
        pid = int(value or 0)
        if pid and not tree.get(pid, (None, None, True))[2]:          # a playlist: its tracks in play order
            ids = [i for i in lists.get(pid, []) if i in lib.tracks]
            return {"title": tree[pid][0], "sorted": False, "rows": _tracks((lib.tracks[i] for i in ids), sort=False)}
        rows = []
        for c in order.get(pid, []):
            name, _parent, folder = tree[c]
            rows.append({"t": "folder" if folder else "playlist", "label": name,
                         "count": None if folder else len(lists.get(c, [])), "go": {"cat": "playlist", "value": c}})
        return {"title": tree[pid][0] if pid else "PLAYLIST", "sorted": False, "rows": rows}

    raise ValueError(f"unknown category {cat!r}")


def summary(lib: Library, pdb_bytes: bytes) -> dict:
    """What the player shows when you press BACK at the top: the stick at a glance."""
    tree, _lists, _order = playlist_state(pdb_bytes)
    ts = list(lib.tracks.values())
    return {"tracks": len(ts), "playlists": sum(1 for v in tree.values() if not v[2]),
            "folders": sum(1 for v in tree.values() if v[2]), "hours": round(sum(t.duration_s for t in ts) / 3600, 1),
            "artists": len({t.artist for t in ts if t.artist})}
