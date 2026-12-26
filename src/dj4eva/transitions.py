"""Plan a DJ transition from one track into the next, from rekordbox's own analysis.

Everything here is deterministic and explainable: a plan says where the blend starts in the outgoing track, where
the incoming track starts, how long it runs in bars, which mixer moves happen on which bar, and why. The app's two
decks perform it live; nothing renders audio here.

The approach follows open-source auto-DJ work: transitions measured in bars and placed on phrase lines
(pyCrossfade, MIT, https://github.com/oguzhan-yilmaz/pyCrossfade), an inspectable plan kept apart from playback,
and a small library of named transitions (jaack4/autodj, MIT, https://github.com/jaack4/autodj). Unlike those, it
needs no beat tracking: the stick already holds rekordbox's beat grids and cue points.

Mixer values in a plan:
- "crossfader": 0 = all outgoing, 0.5 = both at full (constant power), 1 = all incoming.
- "low", "mid", "high": EQ gain in dB for deck "out" or "in" (0 = flat, -26 = cut).
- "echo": on (True) or off for the outgoing deck.
A move ramps from the previous value to "to" between bar "at" and bar "at" + "over" ("over" 0 = a step).
"""
from __future__ import annotations

import re

from .library import bpm_gap, camelot, keys_compatible

PHRASE = 16          # bars in a phrase: EDM, house and techno are built in 8- and 16-bar blocks
CUT = -26.0          # dB, the deck EQ's minimum
MAX_SYNC_GAP = 8.0   # percent: past this, beat-matching sounds forced, so echo out instead
VOCAL_GENRES = ("vocal", "disco", "pop", "r&b", "rnb", "soul", "funk", "gospel", "hip hop",
                "rap", "reggae", "dancehall", "afrobeat")
_VOCAL_RE = re.compile(r"\b(?:feat|featuring|ft|%s)\b" % "|".join(re.escape(g) for g in VOCAL_GENRES))


def _vocalish(t: dict) -> bool:
    """The incoming track probably has vocals worth bringing in early over the outgoing groove."""
    text = " ".join(str(t.get(k) or "") for k in ("genre", "title", "artist", "album", "remixer")).lower()
    return bool(_VOCAL_RE.search(text))


def _downbeats(beats: list) -> list[int]:
    """Times (ms) of the first beat of each bar. beats: [[beat_in_bar, ms], ...] as rekordbox stores them."""
    return [int(ms) for num, ms in beats if num == 1]


def _snap(ms: float, downbeats: list[int]) -> int:
    return min(downbeats, key=lambda d: abs(d - ms))


def _rate(bpm_out: float, bpm_in: float) -> float:
    """Playing speed for the incoming deck so its tempo matches the outgoing one (half or double time allowed)."""
    r = bpm_out / bpm_in
    while r > 1.5:
        r /= 2
    while r < 0.75:
        r *= 2
    return r


def _bar_ms(downbeats: list[int], at: int) -> float:
    i = max(1, min(len(downbeats) - 1, downbeats.index(at) if at in downbeats else 1))
    return downbeats[i] - downbeats[i - 1]


def _out_point(t: dict, bars: int, why: list[str]) -> tuple[int, int, int] | None:
    """(start, end, bars) of the blend in the outgoing track, on downbeats, the end on a phrase line.

    A late memory cue marks where the DJ starts mixing out; the blend is shortened (to no less than 8 bars) if the
    cue leaves less room than planned."""
    dbs = _downbeats(t.get("beats") or [])
    if len(dbs) < bars + 4:
        return None
    dur = t.get("duration_ms") or dbs[-1]
    last_ok = dur - 2000                          # leave the last couple of seconds (often a tail or silence)
    late = [c["ms"] for c in t.get("memory_cues") or [] if c["ms"] >= 0.55 * dur]
    if late:                                      # a memory cue late in the track: DJs mark where to start mixing out
        start = _snap(late[0], dbs)
        i = dbs.index(start)
        room = max((k for k in range(1, bars + 1) if i + k < len(dbs) and dbs[i + k] <= last_ok), default=0)
        fit = bars if room >= bars else room // 8 * 8
        if fit >= min(8, bars):
            why.append(f"starts at the outgoing track's memory cue ({_clock(start)}), snapped to the bar"
                       + (f"; shortened to {fit} bars to fit before the end" if fit < bars else ""))
            return start, dbs[i + fit], fit
    ends = [dbs[k] for k in range(PHRASE, len(dbs), PHRASE // 2) if k >= bars and dbs[k] <= last_ok]
    if not ends:
        return None
    end = ends[-1]
    k = dbs.index(end)
    why.append(f"ends on the last phrase line of the outgoing track ({_clock(end)}), so the incoming one takes over on a phrase")
    return dbs[k - bars], end, bars


def _in_point(t: dict, why: list[str]) -> int | None:
    dbs = _downbeats(t.get("beats") or [])
    if not dbs:
        return None
    dur = t.get("duration_ms") or dbs[-1]
    early = [c["ms"] for c in (t.get("memory_cues") or []) + (t.get("hot_cues") or []) if c["ms"] <= 0.35 * dur]
    if early:
        p = _snap(min(early), dbs)
        why.append(f"the incoming track starts at its first cue ({_clock(p)}), snapped to the bar")
        return p
    why.append(f"the incoming track starts on its first downbeat ({_clock(dbs[0])})")
    return dbs[0]


def _clock(ms: float) -> str:
    s = int(ms // 1000)
    return f"{s // 60}:{s % 60:02d}"


def _moves(kind: str, bars: int) -> list[dict]:
    if kind == "bass_swap":                       # both basslines never play at once: swap them on the middle bar
        half = bars // 2
        return [
            {"at": 0, "over": 0, "deck": "in", "control": "low", "to": CUT},
            {"at": 0, "over": max(2, bars // 4), "control": "crossfader", "to": 0.5},
            {"at": half, "over": 0, "deck": "out", "control": "low", "to": CUT},
            {"at": half, "over": 0, "deck": "in", "control": "low", "to": 0},
            {"at": half, "over": bars - half, "deck": "out", "control": "high", "to": -12},
            {"at": bars - max(2, bars // 4), "over": max(2, bars // 4), "control": "crossfader", "to": 1},
        ]
    if kind == "eq_blend":                        # keys don't sit well together: short, and keep the mids apart
        half = bars // 2
        return [
            {"at": 0, "over": 0, "deck": "in", "control": "low", "to": CUT},
            {"at": 0, "over": 0, "deck": "in", "control": "mid", "to": -12},
            {"at": 0, "over": half, "control": "crossfader", "to": 0.5},
            {"at": half, "over": 0, "deck": "out", "control": "low", "to": CUT},
            {"at": half, "over": 0, "deck": "in", "control": "low", "to": 0},
            {"at": half, "over": half, "deck": "out", "control": "mid", "to": CUT},
            {"at": half, "over": half, "deck": "in", "control": "mid", "to": 0},
            {"at": half, "over": half, "control": "crossfader", "to": 1},
        ]
    if kind == "vocal_blend":                     # the incoming vocal rides over the groove, then the track takes over
        half, q3 = bars // 2, bars * 3 // 4
        return [
            {"at": 0, "over": 0, "deck": "in", "control": "low", "to": CUT},
            {"at": 0, "over": 0, "deck": "in", "control": "high", "to": CUT},      # mid band only: the vocal
            {"at": 0, "over": half, "control": "crossfader", "to": 0.35},
            {"at": half, "over": 0, "deck": "in", "control": "high", "to": 0},     # open the tops
            {"at": half, "over": bars - half, "deck": "out", "control": "high", "to": -12},
            {"at": q3, "over": 0, "deck": "out", "control": "low", "to": CUT},     # bass swap on the third quarter
            {"at": q3, "over": 0, "deck": "in", "control": "low", "to": 0},
            {"at": q3, "over": bars - q3, "deck": "out", "control": "mid", "to": CUT},
            {"at": bars - max(2, bars // 4), "over": max(2, bars // 4), "control": "crossfader", "to": 1},
        ]
    if kind == "echo_out":                        # tempos too far apart: echo the last bar away, drop the next track in
        return [
            {"at": 0, "over": 0, "deck": "out", "control": "echo", "to": True},
            {"at": 0, "over": 1, "deck": "out", "control": "low", "to": CUT},
            {"at": 1, "over": 0, "control": "crossfader", "to": 1},
            {"at": 1, "over": 0, "deck": "out", "control": "echo", "to": False},
        ]
    raise ValueError(kind)


def plan(out_t: dict, in_t: dict, bars: int | None = None, kind: str | None = None) -> dict:
    """A transition from out_t into in_t.

    Each track dict: id, title, artist, bpm, key, duration_ms, beats ([[beat_in_bar, ms], ...]),
    memory_cues and hot_cues (each with "ms"). bars and kind override the automatic choices.
    """
    why: list[str] = []
    bo, bi = out_t.get("bpm") or 0, in_t.get("bpm") or 0
    gap = bpm_gap(bo, bi) if bo and bi else None
    keys_ok = keys_compatible(out_t.get("key", ""), in_t.get("key", ""))
    grids = bool(_downbeats(out_t.get("beats") or [])) and bool(_downbeats(in_t.get("beats") or []))

    if kind is None:
        if not grids or gap is None:
            kind = "crossfade"
        elif gap > MAX_SYNC_GAP:
            kind = "echo_out"
        elif keys_ok:
            kind = "vocal_blend" if _vocalish(in_t) else "bass_swap"
        else:
            kind = "eq_blend"
    if kind == "crossfade" or not grids:
        why.append("no beat grid for one of the tracks, so a plain timed crossfade at the end" if not grids
                   else "a plain timed crossfade at the end")
        return {"from": _brief(out_t), "to": _brief(in_t), "type": "crossfade", "seconds": 16,
                "summary": "16-second crossfade at the end of the outgoing track", "reasons": why}

    if bars is None:
        bars = {"bass_swap": 32 if gap is not None and gap <= 2 else 16, "vocal_blend": 16,
                "eq_blend": 8, "echo_out": 1}[kind]
    bars = max(1, min(64, int(bars)))
    if kind == "echo_out":
        bars = 1                             # a drop, not a blend: always one bar
    if gap is not None:
        why.append(f"tempo {bo:g} → {bi:g} BPM ({gap:.1f}% apart)" + (
            "; too far to beat-match smoothly, so the outgoing track echoes out and the next drops in on the bar"
            if kind == "echo_out" else "; the incoming deck is beat-synced to the outgoing one"))
    ko, ki = camelot(out_t.get("key", "")) or "?", camelot(in_t.get("key", "")) or "?"
    why.append(f"keys {ko} → {ki}: " + (
        "compatible, and the incoming track looks vocal, so its mid range — the vocal — rides over the "
        "outgoing groove first, the tops open half-way and the bass swaps on the third quarter"
        if kind == "vocal_blend"
        else "compatible, so a long blend with a bass swap on the middle bar"
        if keys_ok else "they clash, so a short blend that keeps the mids apart"
        if kind == "eq_blend" else "noted"))

    span = _out_point(out_t, bars, why)
    start_in = _in_point(in_t, why)
    if span is None or start_in is None:
        why.append("the beat grid is too short to place a phrase-aligned blend, so a plain timed crossfade")
        return {"from": _brief(out_t), "to": _brief(in_t), "type": "crossfade", "seconds": 16,
                "summary": "16-second crossfade at the end of the outgoing track", "reasons": why}
    a_start, a_end, bars = span
    dbs = _downbeats(out_t["beats"])
    rate = _rate(bo, bi) if kind != "echo_out" else 1.0
    names = {"bass_swap": "bass swap", "vocal_blend": "vocal blend", "eq_blend": "EQ blend", "echo_out": "echo out"}
    return {
        "from": _brief(out_t), "to": _brief(in_t), "type": kind, "bars": bars,
        "out_start_ms": a_start, "out_end_ms": a_end, "bar_ms": round(_bar_ms(dbs, a_start), 1),
        "in_start_ms": start_in,                          # where in the incoming track it starts playing
        "in_starts_at_bar": 1 if kind == "echo_out" else 0,  # ...on this bar of the blend
        "in_rate": round(rate, 5), "beat_sync": kind != "echo_out",
        "moves": _moves(kind, bars),
        "summary": f"{bars}-bar {names[kind]} from {_clock(a_start)} in the outgoing track",
        "reasons": why,
    }


def _brief(t: dict) -> dict:
    return {k: t.get(k) for k in ("id", "artist", "title", "bpm", "key")}
