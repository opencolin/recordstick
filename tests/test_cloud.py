"""The R2 uploader, on a small fake stick and a fake S3 (no network, no boto3 needed)."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

from dj4eva import cloud

sys.path.insert(0, str(Path(__file__).parent))
from test_stick import make_pdb


class FakeS3:
    """Just enough of the S3 API for the uploader. Records write order so 'manifest last' can be checked."""
    def __init__(self):
        self.objects = {}
        self.writes = []

    def list_objects_v2(self, Bucket, MaxKeys=1000, **kw):
        return {"Contents": [{"Key": k, "Size": len(v)} for k, v in sorted(self.objects.items())],
                "IsTruncated": False}

    def upload_file(self, filename, bucket, key):
        self.writes.append(key)
        self.objects[key] = Path(filename).read_bytes()

    def put_object(self, Bucket, Key, Body, **kw):
        self.writes.append(Key)
        self.objects[Key] = Body

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Exception("NoSuchKey")
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, Bucket, Key):
        class Body:
            def __init__(self, b): self.b = b
            def read(self): return self.b
        if Key not in self.objects:
            e = Exception("NoSuchKey")
            e.response = {"Error": {"Code": "NoSuchKey"}}
            raise e
        return {"Body": Body(self.objects[Key])}


@pytest.fixture
def stick(tmp_path):
    root = tmp_path / "SANDISK USB"
    (root / "PIONEER" / "rekordbox").mkdir(parents=True)
    (root / "PIONEER" / "rekordbox" / "export.pdb").write_bytes(b"pdb")
    (root / "PIONEER" / "USBANLZ" / "1").mkdir(parents=True)
    (root / "PIONEER" / "USBANLZ" / "1" / "ANLZ0000.DAT").write_bytes(b"anlz")
    (root / "Contents" / "A" / "B").mkdir(parents=True)
    (root / "Contents" / "A" / "song #1.mp3").write_bytes(b"same")
    (root / "Contents" / "A" / "B" / "copy of song 1.mp3").write_bytes(b"same")   # a duplicate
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
    assert cloud.key_for(pio, sha) == "pioneer/PIONEER/rekordbox/export.pdb"


def test_upload_dedups_and_writes_manifest_last(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    manifest = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    same_sha = hashlib.sha256(b"same").hexdigest()
    audio_keys = [k for k in s3.objects if k.startswith("audio/")]
    assert f"audio/{same_sha}.mp3" in s3.objects or f"audio/{same_sha}.wav" in s3.objects or len(audio_keys) == 2
    # two identical mp3s share one key; the wav is its own
    assert sorted(audio_keys) == sorted({e["key"] for p, e in manifest["files"].items() if p.startswith("/Contents")})
    assert len(audio_keys) == 2
    assert manifest["files"]["/Contents/A/song #1.mp3"]["key"] == manifest["files"]["/Contents/A/B/copy of song 1.mp3"]["key"]
    assert manifest["files"]["/PIONEER/rekordbox/export.pdb"]["key"] == "pioneer/PIONEER/rekordbox/export.pdb"
    assert s3.writes[-1] == "manifest.json"                      # never a half-finished copy
    saved = json.loads(s3.objects["manifest.json"])
    assert saved["files"] == manifest["files"]


def test_upload_resumes(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    first = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    writes = len(s3.writes)
    again = cloud.upload(cloud.stick_items(stick), cfg, stick.name)
    assert len(s3.writes) == writes + 1                          # only the manifest is written again
    assert again["files"] == first["files"]


def test_upload_pilot_filters(stick, cfg, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(cloud, "r2_client", lambda c: s3)
    only = {"/Contents/other.wav", "/PIONEER/USBANLZ/1/ANLZ0000.DAT"}
    manifest = cloud.upload(cloud.stick_items(stick, only), cfg, stick.name)
    assert "/Contents/A/song #1.mp3" not in manifest["files"]
    assert "/Contents/other.wav" in manifest["files"]
    assert manifest["files"]["/PIONEER/USBANLZ/1/ANLZ0000.DAT"]["key"].startswith("pioneer/PIONEER/")
    assert manifest["files"]["/PIONEER/rekordbox/export.pdb"]   # databases always come along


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
