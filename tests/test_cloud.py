"""The R2 uploader, on a small fake stick and a fake S3 (no network, no boto3 needed)."""
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

from dj4eva import cloud
from dj4eva.pdbwrite import PdbWriter

sys.path.insert(0, str(Path(__file__).parent))
from test_stick import make_pdb


class FakeS3:
    """Just enough of the S3 API for the uploader. Records write order so 'manifest last' can be checked."""
    def __init__(self):
        self.objects = {}
        self.writes = []

    def list_objects_v2(self, Bucket, MaxKeys=1000, **kw):
        return {"Contents": [{"Key": k, "Size": len(v)} for k, v in sorted(self.objects.items())
                             if k.startswith(kw.get("Prefix", ""))],
                "IsTruncated": False}

    def upload_file(self, filename, bucket, key):
        self.writes.append(key)
        self.objects[key] = Path(filename).read_bytes()

    def put_object(self, Bucket, Key, Body, **kw):
        if Key == "manifest.json":
            if Key in self.objects:
                assert kw.get("IfMatch") == self.get_object(Bucket, Key)["ETag"]
            else:
                assert kw.get("IfNoneMatch") == "*"
        self.writes.append(Key)
        self.objects[Key] = Body

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Exception("NoSuchKey")
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            e = Exception("NoSuchKey")
            e.response = {"Error": {"Code": "NoSuchKey"}}
            raise e
        data = self.objects[Key]
        return {"Body": io.BytesIO(data), "ContentLength": len(data), "ETag": f'"{hashlib.sha256(data).hexdigest()}"'}


@pytest.fixture
def stick(tmp_path):
    root = tmp_path / "SANDISK USB"
    (root / "PIONEER" / "rekordbox").mkdir(parents=True)
    (root / "PIONEER" / "rekordbox" / "export.pdb").write_bytes(make_pdb())
    (root / "PIONEER" / "USBANLZ" / "1").mkdir(parents=True)
    (root / "PIONEER" / "USBANLZ" / "1" / "ANLZ0000.DAT").write_bytes(b"anlz")
    (root / "Contents" / "A" / "B").mkdir(parents=True)
    (root / "Contents" / "A" / "song #1.mp3").write_bytes(b"same")
    for i in (1, 2, 3):
        (root / "Contents" / f"t{i}.mp3").write_bytes(b"same" if i < 3 else b"other")
    (root / "Contents" / "other.wav").write_bytes(b"other")
    (root / ".Spotlight-V100").mkdir()
    (root / ".Spotlight-V100" / "x").write_bytes(b"junk")
    (root / ".DS_Store").write_bytes(b"junk")
    return root


@pytest.fixture
def cfg(tmp_path):
    return {"R2_ACCOUNT_ID": "acc", "R2_BUCKET": "bkt", "R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s"}


def test_iter_files_skips_os_litter(stick):
    rels = {f.rel for f in cloud.iter_files(stick)}
    assert "/Contents/A/song #1.mp3" in rels
    assert "/PIONEER/rekordbox/export.pdb" in rels
    assert not any(".Spotlight" in r or r.endswith(".DS_Store") for r in rels)


def test_key_for():
    item = cloud.Item("/Contents/x.MP3", Path("/x"), 3)
    sha = "ab" * 32
    assert cloud.key_for(item, sha) == f"audio/{sha}.mp3"
    pio = cloud.Item("/PIONEER/rekordbox/export.pdb", Path("/x"), 3)
    assert cloud.key_for(pio, sha) == f"pioneer/{sha}.pdb"


def test_upload_dedups_and_writes_manifest_last(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    manifest = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    same_sha = hashlib.sha256(b"same").hexdigest()
    audio_keys = [k for k in s3.objects if k.startswith("audio/")]
    assert f"audio/{same_sha}.mp3" in s3.objects
    assert sorted(audio_keys) == sorted({e["key"] for p, e in manifest["files"].items() if p.startswith("/Contents")})
    assert len(audio_keys) == 2
    assert manifest["files"]["/Contents/t1.mp3"]["key"] == manifest["files"]["/Contents/t2.mp3"]["key"]
    assert "/Contents/A/song #1.mp3" not in manifest["files"]
    assert "/Contents/other.wav" not in manifest["files"]
    db = manifest["files"]["/PIONEER/rekordbox/export.pdb"]
    assert db["key"] == f'pioneer/{db["sha256"]}.pdb'
    assert s3.writes[-1] == "manifest.json"                      # never a half-finished copy
    saved = json.loads(s3.objects["manifest.json"])
    assert saved["files"] == manifest["files"]


def test_upload_resumes(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    first = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    writes = len(s3.writes)
    again = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    assert all(k.startswith("manifests/") or k == "manifest.json" for k in s3.writes[writes:])
    assert again["files"] == first["files"]


def test_dry_run_skips_unreadable_track(stick, cfg, capsys):
    files = cloud.stick_items(stick)
    (stick / "Contents/t1.mp3").unlink()
    manifest = cloud.upload(files, cfg, stick.name, dry_run=True)
    assert "!! unreadable, left out: /Contents/t1.mp3" in capsys.readouterr().err
    assert "/Contents/t1.mp3" not in manifest["files"]
    assert "/Contents/t2.mp3" in manifest["files"]


def test_upload_pilot_filters(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    only = {"/Contents/other.wav", "/PIONEER/USBANLZ/1/ANLZ0000.DAT"}
    manifest = cloud.upload(cloud.stick_items(stick, only), cfg, stick.name)
    assert "/Contents/A/song #1.mp3" not in manifest["files"]
    assert "/Contents/other.wav" in manifest["files"]
    assert manifest["files"]["/PIONEER/USBANLZ/1/ANLZ0000.DAT"]["key"] == f'pioneer/{hashlib.sha256(b"anlz").hexdigest()}.dat'
    assert manifest["files"]["/PIONEER/rekordbox/export.pdb"]   # databases always come along


def test_replacing_library_requires_consent_before_any_writes(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    before = dict(s3.objects)
    pilot = cloud.stick_items(stick, {"/Contents/t1.mp3"})
    with pytest.raises(SystemExit, match="--replace"):
        cloud.upload(pilot, cfg, stick.name)
    assert before == s3.objects
    cloud.upload(pilot, cfg, stick.name, replace=True)
    assert s3.objects["manifest.json"] != before["manifest.json"]
    assert before["manifest.json"] in [v for k, v in s3.objects.items() if k.startswith("manifests/")]


def test_guard_same_name_quarter_and_normalisation(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    items = cloud.stick_items(stick)
    items.append(cloud.Item("/Contents/CAFÉ.mp3", stick / "Contents/t1.mp3", 4))
    cloud.upload(items, cfg, stick.name)
    items[-1].rel = "/contents/cafe\u0301.mp3"
    items = [f for f in items if f.rel != "/Contents/t3.mp3"]
    with pytest.raises(SystemExit, match="1 of 4"):
        cloud.upload(items, cfg, "OTHER")
    cloud.upload(items, cfg, stick.name)


def test_same_size_edit_and_legacy_verification(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    rel = "/PIONEER/rekordbox/export.pdb"
    db = stick / rel.lstrip("/")
    old = db.read_bytes()
    first = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    writer = PdbWriter(old)
    writer.add_playlist("New", [1, 2])
    db.write_bytes(writer.to_bytes())
    assert db.stat().st_size == len(old)
    second = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    assert s3.objects[first["files"][rel]["key"]] == old
    assert s3.objects[second["files"][rel]["key"]] == db.read_bytes()
    assert cloud.verify(stick, cfg, sample=0) == 0
    second["files"][rel]["key"] = "pioneer" + rel
    s3.objects["pioneer" + rel] = old
    s3.objects["manifest.json"] = json.dumps(second).encode()
    assert cloud.verify(stick, cfg, sample=0) == 1


def test_source_items(tmp_path):
    """Without the stick: audio resolves under <source>/Music/ (or Contents/), PIONEER comes from a backup."""
    pioneer = tmp_path / "PIONEER-20261211-000000"
    (pioneer / "rekordbox").mkdir(parents=True)
    (pioneer / "rekordbox" / "export.pdb").write_bytes(make_pdb())
    (pioneer / "USBANLZ" / "1").mkdir(parents=True)
    (pioneer / "USBANLZ" / "1" / "ANLZ0000.DAT").write_bytes(b"a")
    source = tmp_path / "Media.localized"
    (source / "Music").mkdir(parents=True)
    (source / "Contents").mkdir(parents=True)
    (source / "Music" / "t1.mp3").write_bytes(b"one")
    (source / "Contents" / "t2.mp3").write_bytes(b"two")
    # the tkit db knows the stick copies' sizes; a same-size local file elsewhere wins
    (source / "Elsewhere").mkdir()
    (source / "Elsewhere" / "t3 renamed.mp3").write_bytes(b"three")
    db_path = tmp_path / "backend.db"
    import sqlite3
    db = sqlite3.connect(db_path)
    db.execute("create table tracks (file_path text, file_size_bytes integer)")
    db.execute("insert into tracks values ('/fake/Contents/t3.mp3', 5)")
    db.execute("insert into tracks values ('/fake/Contents/t4.mp3', 6)")
    db.commit(); db.close()
    items, missing = cloud.source_items(source, pioneer, db_path, "/fake")
    by_rel = {i.rel: i for i in items}
    assert by_rel["/Contents/t1.mp3"].abs == source / "Music" / "t1.mp3"
    assert by_rel["/Contents/t2.mp3"].abs == source / "Contents" / "t2.mp3"
    assert by_rel["/Contents/t3.mp3"].abs == source / "Elsewhere" / "t3 renamed.mp3"  # size fallback
    assert by_rel["/PIONEER/USBANLZ/1/ANLZ0000.DAT"].abs == pioneer / "USBANLZ" / "1" / "ANLZ0000.DAT"
    assert by_rel["/PIONEER/rekordbox/export.pdb"].abs == pioneer / "rekordbox" / "export.pdb"
    assert sorted(missing) == ["/Contents/t4.mp3", "/Contents/t5.mp3"]              # no local file that size


def test_load_config(tmp_path, monkeypatch):
    env = tmp_path / "cloud.env"
    env.write_text("R2_ACCOUNT_ID=a\nR2_BUCKET=b\nR2_ACCESS_KEY_ID=k\nR2_SECRET_ACCESS_KEY=s\n")
    for k in ("R2_ACCOUNT_ID", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert cloud.load_config(env)["R2_BUCKET"] == "b"
    monkeypatch.setenv("R2_BUCKET", "override")
    assert cloud.load_config(env)["R2_BUCKET"] == "override"
    env.write_text("")
    monkeypatch.delenv("R2_BUCKET")
    with pytest.raises(SystemExit):
        cloud.load_config(env)
