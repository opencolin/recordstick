"""Read cue points and beat grids from rekordbox analysis files (ANLZ0000.DAT / .EXT). Read-only.

Layout follows Deep Symmetry's crate-digger analysis and was checked against real files. All numbers in
these files are big-endian.
"""
from __future__ import annotations

import struct
from pathlib import Path

SLOTS = "ABCDEFGH"


def _tags(d: bytes):
    if d[:4] != b"PMAI":
        raise ValueError("not an analysis file")
    pos = struct.unpack_from(">I", d, 4)[0]
    while pos + 12 <= len(d):
        tag = d[pos:pos + 4]
        lh, lt = struct.unpack_from(">II", d, pos + 4)
        if lt < 12 or pos + lt > len(d):
            break
        yield tag, pos, lh, lt
        pos += lt


def _cue(hot: int, kind: int, ms: int, loop_ms: int, comment: str = "", color: str = "") -> dict:
    c = {"slot": SLOTS[hot - 1] if 1 <= hot <= 8 else ("memory" if hot == 0 else str(hot)),
         "type": "loop" if kind == 2 else "cue", "ms": ms, "time": f"{ms // 60000}:{ms // 1000 % 60:02d}.{ms % 1000 // 100}"}
    if kind == 2 and loop_ms not in (0, 0xFFFFFFFF) and loop_ms > ms:
        c["loop_ms"] = loop_ms - ms
    if comment:
        c["comment"] = comment
    if color:
        c["color"] = color
    return c


def _pcob(d: bytes, pos: int, lh: int, lt: int) -> list[dict]:
    out, e = [], pos + lh
    while e + 44 <= pos + lt and d[e:e + 4] == b"PCPT":
        elt = struct.unpack_from(">I", d, e + 8)[0]
        hot = struct.unpack_from(">I", d, e + 12)[0]
        kind = d[e + 28]
        ms, loop = struct.unpack_from(">II", d, e + 32)
        out.append(_cue(hot, kind, ms, loop))
        e += max(elt, 12)
    return out


def _pco2(d: bytes, pos: int, lh: int, lt: int) -> list[dict]:
    out, e = [], pos + lh
    while e + 44 <= pos + lt and d[e:e + 4] == b"PCP2":
        elt = struct.unpack_from(">I", d, e + 8)[0]
        hot = struct.unpack_from(">I", d, e + 12)[0]
        kind = d[e + 16]
        ms, loop = struct.unpack_from(">II", d, e + 20)
        n = struct.unpack_from(">I", d, e + 40)[0]
        comment = d[e + 44:e + 44 + n].decode("utf-16-be", "replace").rstrip("\x00") if 0 < n <= elt - 44 else ""
        color = ""
        if elt >= 44 + n + 4:
            r, g, b = d[e + 44 + n + 1:e + 44 + n + 4]
            if (r, g, b) != (0, 0, 0):
                color = f"#{r:02x}{g:02x}{b:02x}"
        out.append(_cue(hot, kind, ms, loop, comment, color))
        e += max(elt, 12)
    return out


def read(dat_path: str | Path) -> dict:
    """Cues and beat grid for one track, from its .DAT file (and the .EXT next to it, if there)."""
    dat_path = Path(dat_path)
    d = dat_path.read_bytes()
    beats, cues_dat = [], []
    for tag, pos, lh, lt in _tags(d):
        if tag == b"PQTZ":
            n = struct.unpack_from(">I", d, pos + 20)[0]
            for i in range(min(n, (lt - lh) // 8)):
                beats.append(struct.unpack_from(">HHI", d, pos + lh + 8 * i))
        elif tag == b"PCOB":
            cues_dat += _pcob(d, pos, lh, lt)
    cues = cues_dat
    ext = dat_path.with_suffix(".EXT")
    if ext.is_file():
        e = ext.read_bytes()
        cues_ext = [c for tag, pos, lh, lt in _tags(e) if tag == b"PCO2" for c in _pco2(e, pos, lh, lt)]
        if cues_ext:
            cues = cues_ext
    cues.sort(key=lambda c: (c["slot"] == "memory", c["slot"], c["ms"]))
    grid = {}
    if beats:
        tempos = sorted({t for _, t, _ in beats})
        grid = {"beats": len(beats), "first_beat_ms": beats[0][2],
                "first_downbeat_ms": next((ms for num, _, ms in beats if num == 1), beats[0][2]),
                "bpm": tempos[0] / 100 if len(tempos) == 1 else None,
                "bpm_range": [tempos[0] / 100, tempos[-1] / 100] if len(tempos) > 1 else None}
    return {"hot_cues": [c for c in cues if c["slot"] != "memory"],
            "memory_cues": [c for c in cues if c["slot"] == "memory"], "beat_grid": grid}


def has_cues(dat_path: str | Path) -> bool:
    """Quick check: does this track have any cue points?"""
    p = Path(dat_path)
    try:
        return b"PCPT" in p.read_bytes() or (p.with_suffix(".EXT").is_file() and b"PCP2" in p.with_suffix(".EXT").read_bytes())
    except OSError:
        return False
