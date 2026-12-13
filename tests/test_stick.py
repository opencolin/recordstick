"""Stick tools on a small synthetic rekordbox export (no real library needed)."""
import struct
from pathlib import Path

import pytest

from dj4eva import stick
from dj4eva.pdb import Pdb
from dj4eva.pdbwrite import PAGE, PdbWriteError, PdbWriter, encode_string, pad4, verify_added_playlist


def _track_row(tid: int, title: str, path: str, anlz: str) -> bytes:
    head = bytearray(0x5E + 42)
    struct.pack_into("<H", head, 0, 0x24)
    struct.pack_into("<I", head, 0x48, tid)
    struct.pack_into("<I", head, 0x38, 12400)
    strings = bytearray(encode_string(""))  # shared empty string
    offs = [len(head)] * 21
    for i, s in ((17, title), (20, path), (14, anlz)):
        offs[i] = len(head) + len(strings)
        strings += encode_string(s)
    struct.pack_into("<21H", head, 0x5E, *offs)
    return bytes(head + strings)


def make_pdb(n_tracks: int = 5) -> bytes:
    tables = {0: (1, 2, 7), 7: (3, 4, 8), 8: (5, 6, 9)}  # type: (index page, data page, empty candidate)
    d = bytearray(PAGE * 7)
    struct.pack_into("<6I", d, 0, 0, PAGE, len(tables), 10, 0, 5)
    for slot, (t, (ix, dp, empty)) in enumerate(tables.items()):
        struct.pack_into("<4I", d, 0x1C + 16 * slot, t, empty, ix, dp)
        for p, nxt, flags in ((ix, dp, 0x64), (dp, empty, 0x24)):
            struct.pack_into("<4I", d, p * PAGE + 4, p, t, nxt, 1)
            d[p * PAGE + 0x1B] = flags
        struct.pack_into("<2H", d, dp * PAGE + 0x1C, PAGE - 0x28, 0)
    w = PdbWriter(bytes(d))
    w._begin()
    for i in range(1, n_tracks + 1):
        w._append(2, pad4(_track_row(i, f"Track {i}", f"/Contents/t{i}.mp3", f"/PIONEER/USBANLZ/{i}/ANLZ0000.DAT")))
    return w.to_bytes()


@pytest.fixture
def fake_stick(tmp_path, monkeypatch):
    root = tmp_path / "STICK"
    (root / "PIONEER" / "rekordbox").mkdir(parents=True)
    (root / "PIONEER" / "rekordbox" / "export.pdb").write_bytes(make_pdb())
    (root / "Contents").mkdir()
    for i in range(1, 6):
        (root / "Contents" / f"t{i}.mp3").write_bytes(b"x")
        if i != 5:
            a = root / "PIONEER" / "USBANLZ" / str(i)
            a.mkdir(parents=True)
            (a / "ANLZ0000.DAT").write_bytes(b"a")
    monkeypatch.setenv("DJ4EVA_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.delenv("DJ4EVA_REKORDCRATE", raising=False)
    monkeypatch.setattr(stick.shutil, "which", lambda _: None)
    return root


def test_synthetic_export_parses():
    tracks = Pdb(make_pdb()).tracks()
    assert [t.title for t in tracks] == [f"Track {i}" for i in range(1, 6)]
    assert tracks[0].analyze_path == "/PIONEER/USBANLZ/1/ANLZ0000.DAT"


def test_add_playlist_reads_back_and_only_touches_two_pages():
    old = make_pdb()
    w = PdbWriter(old)
    pid = w.add_playlist("Christmas", [3, 1, 2])
    new = w.to_bytes()
    verify_added_playlist(old, new, w.touched, pid, "Christmas", 0, [3, 1, 2])
    tree, entries = Pdb(new).playlists()
    assert tree[pid] == ("Christmas", 0, False)
    assert sorted(entries[pid]) == [(1, 3), (2, 1), (3, 2)]
    assert w.touched == {4, 6}
    assert struct.unpack_from("<I", new, 0x14)[0] == struct.unpack_from("<I", old, 0x14)[0] + 1


def test_table_grows_by_a_page_when_full():
    old = make_pdb()
    ids = [1 + i % 5 for i in range(600)]
    w = PdbWriter(old)
    pid = w.add_playlist("Long", ids)
    new = w.to_bytes()
    verify_added_playlist(old, new, w.touched, pid, "Long", 0, ids)
    assert len(new) > len(old)
    # and the grown file takes another playlist
    w2 = PdbWriter(new)
    pid2 = w2.add_playlist("Après-ski ❄", [2])
    verify_added_playlist(new, w2.to_bytes(), w2.touched, pid2, "Après-ski ❄", 0, [2])


def test_duplicate_name_refused():
    w = PdbWriter(make_pdb())
    w.add_playlist("A", [1])
    with pytest.raises(PdbWriteError):
        PdbWriter(w.to_bytes()).add_playlist("A", [2])


def test_verify_catches_a_stray_change():
    old = make_pdb()
    w = PdbWriter(old)
    pid = w.add_playlist("A", [1])
    new = bytearray(w.to_bytes())
    new[2 * PAGE + 0x100] ^= 0xFF  # damage the track page
    with pytest.raises(PdbWriteError):
        verify_added_playlist(old, bytes(new), w.touched, pid, "A", 0, [1])


def test_check_backup_put_restore(fake_stick):
    c = stick.check(fake_stick)
    assert c["tracks"] == 5 and c["missing_audio"] == 0 and c["missing_analysis"] == 1 and not c["ok"]
    before = (fake_stick / "PIONEER/rekordbox/export.pdb").read_bytes()
    out = stick.put_playlist(fake_stick, "Sunrise", ["/Contents/t4.mp3", "/Contents/t2.mp3"])
    tree, entries = Pdb(str(fake_stick / "PIONEER/rekordbox/export.pdb")).playlists()
    assert tree[out["playlist_id"]][0] == "Sunrise"
    assert sorted(entries[out["playlist_id"]]) == [(1, 4), (2, 2)]
    assert len(stick.list_backups()) == 1
    stick.restore(out["backup"], fake_stick)
    assert (fake_stick / "PIONEER/rekordbox/export.pdb").read_bytes() == before


def test_put_refuses_tracks_not_on_stick(fake_stick):
    with pytest.raises(stick.StickError):
        stick.put_playlist(fake_stick, "X", ["/Contents/nope.mp3"])
    assert stick.list_backups() == []  # nothing backed up, nothing written


def test_failed_write_restores_backup(fake_stick, monkeypatch):
    before = (fake_stick / "PIONEER/rekordbox/export.pdb").read_bytes()
    monkeypatch.setattr(stick, "_rekordcrate_check", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(stick.StickError, match="backup was put back"):
        stick.put_playlist(fake_stick, "Y", ["/Contents/t1.mp3"])
    assert (fake_stick / "PIONEER/rekordbox/export.pdb").read_bytes() == before


def test_restore_refuses_unsafe_backups(fake_stick, tmp_path):
    import json
    out = stick.backup(fake_stick)
    m = Path(out["backup"]) / "manifest.json"
    j = json.loads(m.read_text())
    j["files"]["../../evil.txt"] = {"sha256": "x", "bytes": 1}
    m.write_text(json.dumps(j))
    with pytest.raises(stick.StickError, match="unsafe path"):
        stick.restore(out["backup"], fake_stick)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "manifest.json").write_text('{"files": {}}')
    with pytest.raises(stick.StickError, match="not a backup"):
        stick.restore(elsewhere, fake_stick)
    assert not (tmp_path / "evil.txt").exists()
