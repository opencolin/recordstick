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
    built = json.loads((ROOT / "site" / "app" / "py-bundle.json").read_text())
    assert built["version"] == build_web.bundle()["version"], "run: python3 scripts/build_web.py"
