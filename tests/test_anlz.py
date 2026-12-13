import struct

from dj4eva import anlz


def tag(name: bytes, head: bytes, body: bytes) -> bytes:
    return name + struct.pack(">II", 12 + len(head), 12 + len(head) + len(body)) + head + body


def make_dat(tmp_path):
    beats = b"".join(struct.pack(">HHI", n % 4 + 1, 12400, 100 + 484 * n) for n in range(8))
    pqtz = tag(b"PQTZ", struct.pack(">III", 0, 0x80000, 8), beats)
    pcpt = lambda hot, kind, ms, loop: tag(b"PCPT", struct.pack(">IIIHHBBHII", hot, 1, 0, 0xFFFF, 0xFFFF, kind, 0, 1000, ms, loop) + bytes(16), b"")
    cues = pcpt(1, 1, 100, 0xFFFFFFFF) + pcpt(0, 2, 2036, 3972)
    pcob = tag(b"PCOB", struct.pack(">IHHI", 1, 0, 2, 0xFFFFFFFF), cues)
    body = pqtz + pcob
    d = b"PMAI" + struct.pack(">II", 28, 28 + len(body)) + bytes(16) + body
    p = tmp_path / "ANLZ0000.DAT"
    p.write_bytes(d)
    return p


def test_reads_beat_grid_and_cues(tmp_path):
    r = anlz.read(make_dat(tmp_path))
    assert r["beat_grid"]["beats"] == 8 and r["beat_grid"]["bpm"] == 124.0
    assert r["beat_grid"]["first_downbeat_ms"] == 100
    assert [c["slot"] for c in r["hot_cues"]] == ["A"]
    assert r["memory_cues"][0]["type"] == "loop" and r["memory_cues"][0]["loop_ms"] == 1936
    assert anlz.has_cues(tmp_path / "ANLZ0000.DAT")


def test_reads_waveforms_and_beats(tmp_path):
    import base64
    dat = make_dat(tmp_path)
    preview = bytes((i % 32) | ((i % 8) << 5) for i in range(400))
    d = dat.read_bytes()
    pwav = tag(b"PWAV", struct.pack(">II", 400, 0x10000), preview)
    dat.write_bytes(d[:8] + struct.pack(">I", len(d) + len(pwav)) + d[12:] + pwav)
    blue = bytes(range(150))
    color = b"".join(struct.pack(">H", (7 << 13) | (3 << 10) | (1 << 7) | (20 << 2)) for _ in range(150))
    ext = b"".join([tag(b"PWV3", struct.pack(">III", 1, 150, 0), blue), tag(b"PWV5", struct.pack(">III", 2, 150, 0), color)])
    dat.with_suffix(".EXT").write_bytes(b"PMAI" + struct.pack(">II", 28, 28 + len(ext)) + bytes(16) + ext)
    w = anlz.waveforms(dat)
    assert base64.b64decode(w["preview"]) == preview
    assert base64.b64decode(w["blue"]) == blue and base64.b64decode(w["color"]) == color
    assert w["beats"][:2] == [[1, 100], [2, 584]] and len(w["beats"]) == 8
