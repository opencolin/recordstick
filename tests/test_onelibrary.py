"""exportLibrary.db (SQLCipher) is changed together with export.pdb, or not at all."""
import pytest

from dj4eva import onelibrary, stick
from test_stick import fake_stick  # noqa: F401  (fixture)


def make_onelib(root, tracks=5):
    lib = root / "PIONEER" / "rekordbox" / "exportLibrary.db"
    c = onelibrary.connect(lib)
    c.execute("PRAGMA journal_mode = WAL")
    c.execute("CREATE TABLE content (content_id INTEGER PRIMARY KEY, title TEXT, path TEXT)")
    c.execute("CREATE TABLE playlist (playlist_id INTEGER PRIMARY KEY, sequenceNo INTEGER, name TEXT, "
              "image_id INTEGER, attribute INTEGER, playlist_id_parent INTEGER)")
    c.execute("CREATE TABLE playlist_content (playlist_id INTEGER, content_id INTEGER, sequenceNo INTEGER)")
    c.executemany("INSERT INTO content VALUES (?, ?, ?)",
                  [(i, f"Track {i}", f"/Contents/t{i}.mp3") for i in range(1, tracks + 1)])
    c.close()
    return lib


def state(lib):
    c = onelibrary.connect(lib)
    try:
        return onelibrary.state(c)
    finally:
        c.close()


def test_both_databases_change_together(fake_stick):
    lib = make_onelib(fake_stick)
    out = stick.change_playlists(fake_stick, [
        {"op": "create_folder", "name": "Gigs"},
        {"op": "create", "name": "Fri", "folder": "Gigs", "tracks": ["/Contents/t2.mp3", "/Contents/t1.mp3"]},
        {"op": "create", "name": "Sat", "tracks": ["/Contents/t3.mp3"]},
        {"op": "rename", "target": "Sat", "name": "Saturday"},
        {"op": "add_tracks", "target": "Gigs/Fri", "tracks": ["/Contents/t5.mp3"], "position": 0},
        {"op": "move", "target": "Saturday", "folder": "Gigs", "position": 0},
    ])
    assert out["exportLibrary_db"] == {"updated": True, "skipped": []}
    m = state(lib)
    assert m.nodes == {("Gigs",): True, ("Gigs", "Fri"): False, ("Gigs", "Saturday"): False}
    assert m.order[("Gigs",)] == ["Saturday", "Fri"]
    assert m.lists[("Gigs", "Fri")] == ["/Contents/t5.mp3", "/Contents/t2.mp3", "/Contents/t1.mp3"]
    assert not lib.with_name("exportLibrary.db-wal").exists()

    stick.change_playlists(fake_stick, [{"op": "delete", "target": "Gigs", "recursive": True}])
    assert state(lib).nodes == {}


def test_tracks_missing_from_exportlibrary_are_reported(fake_stick):
    lib = make_onelib(fake_stick, tracks=4)
    out = stick.change_playlists(fake_stick, [{"op": "create", "name": "All", "tracks": ["/Contents/t5.mp3"]}])
    assert out["exportLibrary_db"]["skipped"] and "not in exportLibrary.db" in out["exportLibrary_db"]["skipped"][0]
    assert state(lib).nodes == {}


def test_failed_exportlibrary_write_restores_both(fake_stick, monkeypatch):
    lib = make_onelib(fake_stick)
    pdb_before, lib_before = stick.pdb_path(fake_stick).read_bytes(), lib.read_bytes()

    real = onelibrary.connect
    calls = []

    def connect(path, plain=False):
        calls.append(path)
        if len(calls) > 1:  # the first opens the copy; the second is the read-back on the stick
            raise RuntimeError("simulated read-back failure")
        return real(path, plain)
    monkeypatch.setattr(onelibrary, "connect", connect)
    with pytest.raises(stick.StickError, match="backup was put back"):
        stick.change_playlists(fake_stick, [{"op": "create", "name": "X", "tracks": ["/Contents/t1.mp3"]}])
    assert stick.pdb_path(fake_stick).read_bytes() == pdb_before
    assert lib.read_bytes() == lib_before


def test_stick_without_exportlibrary(fake_stick):
    out = stick.change_playlists(fake_stick, [{"op": "create", "name": "X", "tracks": ["/Contents/t1.mp3"]}])
    assert out["exportLibrary_db"]["updated"] is False
