"""The stick screen's categories."""
import json

from dj4eva import web
from test_web import loaded  # noqa: F401  (fixture)


def b(**req):
    return json.loads(web.browse(json.dumps(req)))


def test_top_level_lists_the_categories(loaded):
    assert [r["label"] for r in b()["rows"]] == ["PLAYLIST", "TRACK", "ARTIST", "ALBUM", "GENRE", "KEY", "BPM", "FOLDER"]


def test_track_lists_every_track_by_title(loaded):
    rows = b(cat="track")["rows"]
    assert len(rows) == len(json.loads(web.track_files()))
    titles = [r["title"].casefold() for r in rows]
    assert titles == sorted(titles) and all(r["t"] == "track" for r in rows)


def test_groups_step_into_their_tracks(loaded):
    for cat in ("artist", "album", "genre", "key", "bpm"):
        groups = b(cat=cat)["rows"]
        assert sum(g["count"] for g in groups) == len(b(cat="track")["rows"]), cat
        g = groups[0]
        assert len(b(**g["go"])["rows"]) == g["count"], cat


def test_folder_tree_covers_every_file(loaded):
    def walk(go):
        n = 0
        for r in b(**go)["rows"]:
            n += 1 if r["t"] == "track" else walk(r["go"])
        return n
    assert walk({"cat": "folder"}) == len(b(cat="track")["rows"])


def test_playlist_steps_in_and_keeps_play_order(loaded):
    files = json.loads(web.track_files())
    ids = [f["id"] for f in files][:3][::-1]
    root, _ = loaded
    web.plan_change(json.dumps([{"op": "create_folder", "name": "Gigs"}, {"op": "create", "name": "Fri", "folder": "Gigs", "ids": ids}]))
    (root / "PIONEER/rekordbox/export.pdb").write_bytes((root / web.PENDING).read_bytes())
    web.load(str(root))
    gigs = next(r for r in b(cat="playlist")["rows"] if r["label"] == "Gigs")
    assert gigs["t"] == "folder"
    fri = b(**gigs["go"])["rows"][0]
    assert (fri["t"], fri["label"], fri["count"]) == ("playlist", "Fri", 3)
    assert [r["id"] for r in b(**fri["go"])["rows"]] == ids
    s = json.loads(web.summary())
    assert s["playlists"] >= 1 and s["folders"] >= 1 and s["tracks"] == len(files)
