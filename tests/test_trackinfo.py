"""Track info cleanup and adding music, on synthetic sticks (no network, no real library, no Tkit)."""
import hashlib
import struct

import pytest

from dj4eva import addtracks, onelibrary, stick, trackinfo as ti
from dj4eva.pdb import Pdb, T_ALBUMS, T_ARTISTS, T_GENRES
from dj4eva.pdbwrite import PAGE, PdbWriter, encode_string, pad4

TITLES = ["Sweet Moment (Extended Mix)", "Disco Fever - Around the World", "Rock &amp; Roll (Official Video)",
          "07 Plantigrade", "Zero"]
ARTISTS = {1: "Disco Fever", 2: "Tapetenwechsel"}
TRACK_ARTIST = [2, 0, 2, 0, 1]


def _row(tid, title, artist_id):
    head = bytearray(0x88)
    struct.pack_into("<H", head, 0, 0x24)
    struct.pack_into("<I", head, 0x44, artist_id)
    struct.pack_into("<I", head, 0x48, tid)
    struct.pack_into("<H", head, 0x54, 200)
    strings, offs = b"", []
    for i in range(21):
        s = {17: title, 20: f"/Contents/t{tid}.mp3", 14: f"/PIONEER/USBANLZ/{tid}/ANLZ0000.DAT"}.get(i, "")
        offs.append(0x88 + len(strings))
        strings += encode_string(s)
    struct.pack_into("<21H", head, 0x5E, *offs)
    return bytes(head) + strings


def make_pdb():
    types = [0, 1, 2, 3, 7, 8]
    n = len(types)
    d = bytearray(PAGE * (1 + 2 * n))
    struct.pack_into("<6I", d, 0, 0, PAGE, n, 1 + 3 * n, 0, 5)
    for slot, t in enumerate(types):
        ix, dp, empty = 1 + 2 * slot, 2 + 2 * slot, 1 + 2 * n + slot
        struct.pack_into("<4I", d, 0x1C + 16 * slot, t, empty, ix, dp)
        for p, nxt, flags in ((ix, dp, 0x64), (dp, empty, 0x24)):
            struct.pack_into("<4I", d, p * PAGE + 4, p, t, nxt, 1)
            d[p * PAGE + 0x1B] = flags
        struct.pack_into("<2H", d, dp * PAGE + 0x1C, PAGE - 0x28, 0)
    w = PdbWriter(bytes(d))
    w._begin()
    page = {t: 2 + 2 * s for s, t in enumerate(types)}
    for aid, name in ARTISTS.items():
        w._append(page[T_ARTISTS], pad4(struct.pack("<HHIBB", 0x60, 0, aid, 3, 0x0A) + encode_string(name)))
    w._append(page[T_GENRES], pad4(struct.pack("<I", 1) + encode_string("House")))
    w._append(page[T_ALBUMS], pad4(struct.pack("<HHIIIIBB", 0x80, 0, 0, 0, 1, 0, 3, 0x16) + encode_string("Vol. 4")))
    for i, (title, a) in enumerate(zip(TITLES, TRACK_ARTIST), 1):
        w._append(page[0], pad4(_row(i, title, a)))
    return w.to_bytes()


@pytest.fixture
def tstick(tmp_path, monkeypatch):
    root = tmp_path / "STICK"
    db = root / "PIONEER" / "rekordbox"
    db.mkdir(parents=True)
    (db / "export.pdb").write_bytes(make_pdb())
    (root / "Contents").mkdir()
    monkeypatch.setenv("RECORDSTICK_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.delenv("RECORDSTICK_REKORDCRATE", raising=False)
    monkeypatch.delenv("DJ4EVA_REKORDCRATE", raising=False)
    monkeypatch.setattr(stick.shutil, "which", lambda _: None)
    return root


def make_onelib(root):
    c = onelibrary.connect(root / "PIONEER" / "rekordbox" / "exportLibrary.db")
    c.execute("CREATE TABLE content (content_id INTEGER PRIMARY KEY, title TEXT, path TEXT, "
              "artist_id_artist INTEGER, album_id INTEGER, genre_id INTEGER)")
    c.execute("CREATE TABLE artist (artist_id INTEGER PRIMARY KEY, name TEXT, nameForSearch TEXT)")
    c.execute("CREATE TABLE album (album_id INTEGER PRIMARY KEY, name TEXT, artist_id INTEGER)")
    c.execute("CREATE TABLE genre (genre_id INTEGER PRIMARY KEY, name TEXT)")
    c.executemany("INSERT INTO artist (artist_id, name) VALUES (?, ?)", ARTISTS.items())
    c.executemany("INSERT INTO content (content_id, title, path, artist_id_artist) VALUES (?, ?, ?, ?)",
                  [(i, t, f"/Contents/t{i}.mp3", a) for i, (t, a) in enumerate(zip(TITLES, TRACK_ARTIST), 1)])
    c.commit()
    c.close()


def tracks(root):
    return {t.id: t for t in Pdb(str(stick.pdb_path(root))).tracks()}


def test_find_messy_and_local_fixes(tstick):
    r = ti.find_messy(tstick)
    fixes = {t["id"]: t["local_fix"] for t in r["tracks"]}
    assert fixes[2] == {"artist": "Disco Fever", "title": "Around the World"}
    assert fixes[3] == {"title": "Rock & Roll"}
    assert fixes[4] == {"title": "Plantigrade"}
    assert r["by_problem"]["no genre"] == 5


def test_apply_edits_both_databases(tstick):
    make_onelib(tstick)
    before = tracks(tstick)
    out = ti.apply(tstick, [
        {"id": 2, "title": "Around the World", "artist": "Disco Fever", "genre": "House"},
        {"id": 4, "title": "Plantigrade", "artist": "Patchworks", "album": "Time EP", "genre": "Electro"},
        {"id": 5, "title": "Zéro – ünïcode"},
        {"id": 1, "album": "Vol. 4"},
    ])
    assert out["changed"] == 4 and out["exportLibrary_db"] == {"updated": True}
    assert sorted(out["new_names"]) == ["album 'Time EP'", "artist 'Patchworks'", "genre 'Electro'"]
    after = tracks(tstick)
    assert (after[4].title, after[4].artist, after[4].album, after[4].genre) == ("Plantigrade", "Patchworks", "Time EP", "Electro")
    assert (after[2].title, after[2].artist, after[2].genre) == ("Around the World", "Disco Fever", "House")
    assert after[5].title == "Zéro – ünïcode" and after[1].album == "Vol. 4"
    assert after[3] == before[3]
    assert after[4].file_path == before[4].file_path and after[4].analyze_path == before[4].analyze_path
    c = onelibrary.connect(tstick / "PIONEER" / "rekordbox" / "exportLibrary.db")
    row = c.execute("SELECT c.title, ar.name, al.name, g.name FROM content c LEFT JOIN artist ar ON ar.artist_id = "
                    "c.artist_id_artist LEFT JOIN album al ON al.album_id = c.album_id LEFT JOIN genre g ON "
                    "g.genre_id = c.genre_id WHERE c.content_id = 4").fetchone()
    c.close()
    assert row == ("Plantigrade", "Patchworks", "Time EP", "Electro")


def test_many_title_edits_grow_the_table(tstick):
    long = "x" * 120
    for _ in range(12):  # each round re-inserts every row: the track table needs more pages
        ti.apply(tstick, [{"id": i, "title": f"{long} {i} {_}"} for i in range(1, 6)])
    assert {t.title for t in tracks(tstick).values()} == {f"{long} {i} 11" for i in range(1, 6)}


def test_bad_edits_refused_and_failure_restores(tstick, monkeypatch):
    for bad in ([{"id": 99, "title": "x"}], [{"id": 1, "artist": " "}], [{"id": 1, "bpm": 3}],
                [{"id": 1, "title": "a"}, {"id": 1, "genre": "b"}]):
        with pytest.raises(ti.TrackInfoError):
            ti.apply(tstick, bad)
    pdb = stick.pdb_path(tstick)
    digest = hashlib.sha256(pdb.read_bytes()).hexdigest()
    monkeypatch.setattr(stick, "_rekordcrate_check", lambda *a: (_ for _ in ()).throw(stick.StickError("nope")))
    with pytest.raises(stick.StickError, match="backup was put back"):
        ti.apply(tstick, [{"id": 1, "title": "Changed"}])
    assert hashlib.sha256(pdb.read_bytes()).hexdigest() == digest


def test_suggest_scores_and_proposes_without_network(tstick):
    def fake_deezer(title, artist):
        return [{"source": "deezer", "title": "Plantigrade", "artist": "Patchworks", "album": "Time EP",
                 "album_id": 7, "duration_s": 201},
                {"source": "deezer", "title": "Something Else", "artist": "Nobody", "album": "X", "duration_s": 90}]
    r = ti.suggest(tstick, [4], sources=["deezer"],
                   lookups={"deezer": fake_deezer, "deezer_album": lambda _: {"genres": ["Electro"], "year": "2012"}})
    t = r["tracks"][0]
    assert t["proposed"] == {"title": "Plantigrade", "artist": "Patchworks", "album": "Time EP", "genre": "Electro"}
    assert t["candidates"][0]["score"] > 0.75 > t["candidates"][1]["score"]
    assert tracks(tstick)[4].title == "07 Plantigrade"  # nothing applied


def test_add_tracks_plan_refuses_bad_input(tstick, tmp_path):
    song = tmp_path / "a.mp3"
    song.write_bytes(b"x" * 10)
    ogg = tmp_path / "b.ogg"
    ogg.write_bytes(b"x")
    p = addtracks.plan(tstick, [str(song)], "New")
    assert p["tracks"] == 1 and p["playlist"] == "New"
    for files, name, msg in (([str(ogg)], "New", "don't play"), ([str(tmp_path / "nope.mp3")], "New", "not found"),
                             ([str(song)], " ", "name"), ([], "New", "no files")):
        with pytest.raises(addtracks.AddTracksError, match=msg):
            addtracks.plan(tstick, files, name)


def test_add_tracks_needs_the_driver(monkeypatch):
    monkeypatch.delenv("RECORDSTICK_TKIT_DRIVER", raising=False)
    monkeypatch.setattr(addtracks.shutil, "which", lambda _: None)
    with pytest.raises(addtracks.AddTracksError, match="tkit-driver"):
        addtracks.driver_path()
