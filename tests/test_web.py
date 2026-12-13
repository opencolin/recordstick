"""The web app's Python glue (run here under CPython; in the browser it runs under Pyodide)."""
import json
import sys
from pathlib import Path

import pytest

from dj4eva import web
from dj4eva.pdbwrite import playlist_state
from test_stick import make_pdb

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def loaded(tmp_path):
    d = tmp_path / "stick" / "PIONEER" / "rekordbox"
    d.mkdir(parents=True)
    (d / "export.pdb").write_bytes(make_pdb())
    overview = json.loads(web.load(str(tmp_path / "stick")))
    return tmp_path / "stick", overview


def test_load_and_read_only_tools(loaded):
    root, overview = loaded
    assert overview["tracks"] == 5 and overview["stick_mounted"]
    ids = [t["id"] for t in json.loads(web.call("search_tracks", "{}"))["tracks"]]
    assert len(ids) == 5
    assert json.loads(web.call("order_for_mixing", json.dumps({"ids": ids[:3]})))
    assert "tree" in json.loads(web.call("list_stick_playlists"))
    assert "error" in json.loads(web.call("get_tracks", "{}"))  # missing argument comes back as an error
    assert "error" in json.loads(web.call("no_such_tool"))


def test_plan_then_check_written(loaded, tmp_path):
    root, _ = loaded
    ids = [t["id"] for t in json.loads(web.call("search_tracks", "{}"))["tracks"]][:3]
    out = json.loads(web.plan_change(json.dumps([{"op": "create", "name": "Web Test", "ids": ids}])))
    assert out["changed"] and out["changes"]
    new = (root / web.PENDING).read_bytes()
    tree, lists, _ = playlist_state(new)
    pid = next(k for k, v in tree.items() if v[0] == "Web Test")
    assert lists[pid] == ids
    readback = tmp_path / "readback.pdb"
    readback.write_bytes(new)
    assert json.loads(web.check_written(str(readback)))["ok"]
    readback.write_bytes(new[:-1] + b"\x01")
    with pytest.raises(Exception):
        web.check_written(str(readback))


def test_plan_rejects_unknown_ids(loaded):
    with pytest.raises(ValueError):
        web.plan_change(json.dumps([{"op": "create", "name": "X", "ids": [999999]}]))


def test_track_files(loaded):
    files = json.loads(web.track_files())
    assert len(files) == 5 and all(f["file"].startswith("/Contents/") for f in files)


def test_web_bundle_is_up_to_date():
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_web
    built = json.loads((ROOT / "site" / "py-bundle.json").read_text())
    assert built["version"] == build_web.bundle()["version"], "run: python3 scripts/build_web.py"


def _plain_onelib(path, tracks):
    import sqlite3
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE content (content_id INTEGER PRIMARY KEY, title TEXT, path TEXT)")
    c.execute("CREATE TABLE playlist (playlist_id INTEGER PRIMARY KEY, sequenceNo INTEGER, name TEXT, "
              "image_id INTEGER, attribute INTEGER, playlist_id_parent INTEGER)")
    c.execute("CREATE TABLE playlist_content (playlist_id INTEGER, content_id INTEGER, sequenceNo INTEGER)")
    c.executemany("INSERT INTO content VALUES (?, ?, ?)", [(i, f"T{i}", p) for i, p in enumerate(tracks, 1)])
    c.execute("INSERT INTO playlist VALUES (1, 1, 'Only In OneLibrary', NULL, 0, 0)")
    c.commit(); c.close()


def test_sync_onelib_adds_and_never_removes(loaded, tmp_path):
    from dj4eva import onelibrary
    files = json.loads(web.track_files())
    plain = tmp_path / "plain.db"
    _plain_onelib(plain, [f["file"] for f in files])          # has "Only In OneLibrary", which export.pdb lacks
    ids = [f["id"] for f in files]
    web.plan_change(json.dumps([{"op": "create_folder", "name": "Gigs"},
                                {"op": "create", "name": "Fri", "folder": "Gigs", "ids": ids[:3]}]))
    out = json.loads(web.sync_onelib(str(plain)))
    assert out["changed"] and not out["skipped"]
    c = onelibrary.connect(plain, plain=True)
    m = onelibrary.state(c); c.close()
    assert ("Only In OneLibrary",) in m.nodes                    # left alone
    assert m.lists[("Gigs", "Fri")] == [f["file"] for f in files[:3]]


def test_playlist_tracks_in_play_order(loaded):
    files = json.loads(web.track_files())
    ids = [f["id"] for f in files][:3][::-1]
    web.plan_change(json.dumps([{"op": "create", "name": "Play", "ids": ids}]))
    root, _ = loaded
    (root / "PIONEER/rekordbox/export.pdb").write_bytes((root / web.PENDING).read_bytes())
    web.load(str(root))
    pid = next(n["id"] for n in json.loads(web.call("list_stick_playlists", "{}"))["tree"] if n.get("playlist") == "Play")
    assert [t["id"] for t in json.loads(web.playlist_tracks(pid))] == ids


def test_claude_extension_is_up_to_date():
    """site/recordstick.mcpb carries a copy of src/dj4eva: rebuild it after changing the server."""
    import zipfile
    root = Path(__file__).resolve().parents[1]
    with zipfile.ZipFile(root / "site" / "recordstick.mcpb") as z:
        bundled = {n[len("src/"):]: z.read(n) for n in z.namelist() if n.startswith("src/")}
        manifest = json.loads(z.read("manifest.json"))
    src = root / "src"
    current = {p.relative_to(src).as_posix(): p.read_bytes() for p in (src / "dj4eva").rglob("*")
               if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}
    assert bundled == current, "run: .venv/bin/python scripts/build_mcpb.py"
    assert manifest["server"]["mcp_config"]["env"] == {"RECORDSTICK_ROOT": "${user_config.stick}"}
