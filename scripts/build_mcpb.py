"""Build site/recordstick.mcpb: the one-click Claude Desktop extension (an MCP Bundle, see
https://github.com/modelcontextprotocol/mcpb). Run after changing anything in src/dj4eva:

    .venv/bin/python scripts/build_mcpb.py

The bundle uses the "uv" server type: Claude Desktop installs Python and the two dependencies itself, so the DJ
needs nothing installed. It asks for one thing on install, the USB stick, and starts the server with
RECORDSTICK_ROOT pointing at it (the server finds PIONEER/rekordbox/export.pdb from there).
"""
import json
import struct
import sys
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "site" / "recordstick.mcpb"
sys.path.insert(0, str(ROOT / "src"))
from dj4eva import server  # noqa: E402  (for the tool list)

VERSION = "0.1.0"


def manifest() -> dict:
    tools = [{"name": t.name, "description": (t.description or "").strip().split("\n")[0]}
             for t in server.mcp._tool_manager.list_tools()]
    return {
        "manifest_version": "0.4",
        "name": "recordstick",
        "display_name": "recordstick",
        "version": VERSION,
        "description": "Your rekordbox USB stick in Claude: search it, build playlists, check it before a gig.",
        "long_description": (
            "recordstick reads the rekordbox library on your USB stick (export.pdb) right on this computer. "
            "Ask for a set, a themed playlist, tracks that mix with the one you're playing, or a check for "
            "missing files and cues before your next gig.\n\nIt only changes the stick when you say yes: it shows "
            "exactly what will change and backs up the stick's database to this computer first."),
        "author": {"name": "recordstick", "url": "https://recordstick.com/"},
        "homepage": "https://recordstick.com/about/",
        "repository": {"type": "git", "url": "https://github.com/opencolin/recordstick"},
        "support": "https://github.com/opencolin/recordstick/issues",
        "icon": "icon.png",
        "license": "AGPL-3.0-or-later",
        "keywords": ["rekordbox", "dj", "pioneer", "usb", "playlists"],
        "server": {
            "type": "uv",
            "entry_point": "server.py",
            "mcp_config": {
                "command": "uv",
                "args": ["run", "--directory", "${__dirname}", "server.py"],
                "env": {"RECORDSTICK_ROOT": "${user_config.stick}"},
            },
        },
        "user_config": {
            "stick": {
                "type": "directory",
                "title": "Your USB stick",
                "description": "The stick rekordbox exported to (the folder that holds PIONEER). "
                               "On a Mac it's under /Volumes, for example /Volumes/SANDISK USB.",
                "required": True,
            },
        },
        "tools": tools,
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": ">=3.11"}},
    }


PYPROJECT = f"""[project]
name = "recordstick-claude"
version = "{VERSION}"
description = "recordstick MCP server, packaged for Claude Desktop"
requires-python = ">=3.11"
dependencies = ["mcp>=1.20", "sqlcipher3-wheels>=0.5.5", "ytmusicapi>=1.10"]

[tool.uv]
package = false
"""

ENTRY = '''"""Start the recordstick MCP server from this bundle (src/ sits next to this file)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
from dj4eva.server import main  # noqa: E402

main()
'''


def icon_png(size: int = 256) -> bytes:
    """The logo (a black record with a ring and a dot) on the brand red, as a PNG."""
    red, ink = (226, 74, 51), (20, 14, 12)
    c, rows = (size - 1) / 2, []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            d = ((x - c) ** 2 + (y - c) ** 2) ** .5 / (size / 2)
            dark = d < 0.12 or 0.30 < d < 0.44 or 0.58 < d < 0.86
            row += bytes(ink if dark else red)
        rows.append(bytes(row))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def main():
    files = {"manifest.json": json.dumps(manifest(), indent=2, ensure_ascii=False) + "\n",
             "pyproject.toml": PYPROJECT, "server.py": ENTRY}
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), text)
        z.writestr(zipfile.ZipInfo("icon.png", (2026, 1, 1, 0, 0, 0)), icon_png())
        for f in ("LICENSE", "NOTICE.md"):
            z.write(ROOT / f, f)
        for p in sorted((ROOT / "src" / "dj4eva").rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                z.write(p, "src/" + p.relative_to(ROOT / "src").as_posix())
    print(f"wrote {OUT.relative_to(ROOT)}: {OUT.stat().st_size // 1024} KB, {len(manifest()['tools'])} tools")


if __name__ == "__main__":
    main()
