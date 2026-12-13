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
