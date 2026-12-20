"""Bundle the Python package for the web app (site/py-bundle.json), which loads it into Pyodide.

Run after changing anything in src/dj4eva:  python3 scripts/build_web.py
tests/test_web.py fails while the bundle is out of date.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "dj4eva"
OUT = ROOT / "site" / "py-bundle.json"
SKIP = {"server.py", "addtracks.py", "cloud.py"}  # local programs (MCP SDK, downloads, R2 uploader); the web app has its own tool loop


def bundle() -> dict:
    files = {}
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(SRC.parent).as_posix()
        if p.name in SKIP or "__pycache__" in rel:
            continue
        files[rel] = p.read_text(encoding="utf-8")
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:16]
    return {"version": digest, "files": files}


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    b = bundle()
    OUT.write_text(json.dumps(b, ensure_ascii=False, sort_keys=True))
    print(f"wrote {OUT.relative_to(ROOT)}: {len(b['files'])} files, version {b['version']}")
