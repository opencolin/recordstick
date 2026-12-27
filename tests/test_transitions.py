"""Transition plans: on the bar, on phrase lines, the right kind for tempo and key, and explained."""
from dj4eva import transitions as tr


def track(i, bpm=124.0, key="Am", minutes=6.0, first=100, cues=(), hot=()):
    beat = 60000 / bpm
    n = int(minutes * 60000 / beat)
    beats = [[k % 4 + 1, round(first + k * beat)] for k in range(n)]
    return {"id": i, "title": f"T{i}", "artist": "A", "bpm": bpm, "key": key, "duration_ms": int(minutes * 60000),
            "beats": beats, "memory_cues": [{"ms": c} for c in cues], "hot_cues": [{"ms": c} for c in hot]}


def downbeats(t):
    return [ms for num, ms in t["beats"] if num == 1]


def test_bass_swap_on_phrase_lines():
    a, b = track(1, 124, "Am"), track(2, 125, "Em", hot=[9000])
    p = tr.plan(a, b)
    assert p["type"] == "bass_swap" and p["bars"] == 32       # 0.8 % apart, compatible keys: long blend
    dbs = downbeats(a)
    assert p["out_start_ms"] in dbs and p["out_end_ms"] in dbs
    assert dbs.index(p["out_end_ms"]) % 8 == 0                  # ends on a phrase line
    assert dbs.index(p["out_end_ms"]) - dbs.index(p["out_start_ms"]) == 32
    assert p["out_end_ms"] <= a["duration_ms"] - 2000
    assert p["in_start_ms"] in downbeats(b)                     # hot cue snapped to the bar
    assert abs(p["in_start_ms"] - 9000) < 60000 / 125 * 2
    assert abs(p["in_rate"] - 124 / 125) < 1e-4 and p["beat_sync"]
    lows = [m for m in p["moves"] if m["control"] == "low"]
    assert {m["at"] for m in lows if m["to"] == tr.CUT} == {0, 16}  # incoming low cut from the start, swap mid-way
    assert p["reasons"]


def test_key_clash_is_a_short_eq_blend():
    p = tr.plan(track(1, 124, "Am"), track(2, 124, "Ebm"))
    assert p["type"] == "eq_blend" and p["bars"] == 8


def test_far_tempos_echo_out_without_sync():
    p = tr.plan(track(1, 124), track(2, 140))
    assert p["type"] == "echo_out" and not p["beat_sync"] and p["in_starts_at_bar"] == 1


def test_half_time_counts_as_close():
    p = tr.plan(track(1, 87, "Am"), track(2, 174, "Am"))
    assert p["type"] == "bass_swap" and abs(p["in_rate"] - 1.0) < 1e-6


def test_late_memory_cue_sets_the_start():
    a = track(1, cues=[5 * 60000])
    p = tr.plan(a, track(2))
    assert abs(p["out_start_ms"] - 5 * 60000) < 60000 / 124 * 2
    assert "memory cue" in " ".join(p["reasons"])


def test_no_grid_falls_back_to_crossfade():
    b = track(2)
    b["beats"] = []
    assert tr.plan(track(1), b)["type"] == "crossfade"


def test_overrides():
    p = tr.plan(track(1), track(2), bars=8, kind="eq_blend")
    assert p["type"] == "eq_blend" and p["bars"] == 8


def test_every_move_is_inside_the_blend():
    for kind in ("bass_swap", "eq_blend", "echo_out"):
        p = tr.plan(track(1), track(2), kind=kind)
        for m in p["moves"]:
            assert 0 <= m["at"] and m["at"] + m["over"] <= p["bars"]
            assert m["control"] in ("crossfader", "low", "mid", "high", "echo")


def test_vocal_track_rides_in_on_its_mid_range():
    a, b = track(1, 124, "Am"), track(2, 125, "Em", hot=[9000])
    b.update(genre="Vocal House", title="Sunrise feat. M", album="", remixer="")
    p = tr.plan(a, b)
    assert p["type"] == "vocal_blend" and p["bars"] == 16
    ins = [m for m in p["moves"] if m.get("deck") == "in"]
    assert {m["control"]: m["to"] for m in ins if m["at"] == 0} == {"low": tr.CUT, "high": tr.CUT}   # the vocal band only
    assert any(m["control"] == "high" and m["to"] == 0 and m["at"] == 8 for m in ins)               # tops open half-way
    lows = {m["at"]: m["to"] for m in ins if m["control"] == "low"}
    assert lows[0] == tr.CUT and lows[12] == 0                                                      # bass swaps on the third quarter


def test_instrumental_keeps_the_bass_swap():
    incoming = track(2, 125, "Em", hot=[9000])
    incoming.update(genre="Deep House", title="Feather Trap")
    p = tr.plan(track(1, 124, "Am"), incoming)
    assert p["type"] == "bass_swap"


def test_long_blends_scale_with_the_requested_bars():
    a, b = track(1, 124, "Am"), track(2, 125, "Em", hot=[9000])
    b.update(genre="Vocal House", title="Sunrise feat. M", album="", remixer="")
    p = tr.plan(a, b, bars=48)
    assert p["type"] == "vocal_blend" and p["bars"] == 48
    ins_low = {m["at"]: m["to"] for m in p["moves"] if m.get("deck") == "in" and m["control"] == "low"}
    assert ins_low[36] == 0                            # the bass swap lands on the third quarter of 48 bars
    assert tr.plan(a, b, bars=90)["bars"] == 64        # clamped to the longest staged blend


def test_echo_out_stays_a_one_bar_drop():
    p = tr.plan(track(1, 124), track(2, 140), bars=48)
    assert p["type"] == "echo_out" and p["bars"] == 1
