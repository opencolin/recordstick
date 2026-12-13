"""Read a rekordbox device library (PIONEER/rekordbox/export.pdb) without rekordbox.

Standard library only, read-only. Layout follows Deep Symmetry's crate-digger
rekordbox_pdb.ksy (https://github.com/Deep-Symmetry/crate-digger) and was
checked against rekordcrate on real exports.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

T_TRACKS, T_GENRES, T_ARTISTS, T_ALBUMS, T_LABELS, T_KEYS = 0, 1, 2, 3, 4, 5
T_PLAYLIST_TREE, T_PLAYLIST_ENTRIES, T_HIST_PL, T_HIST_ENT = 7, 8, 11, 12


def dstr(buf: bytes, pos: int) -> str:
    """Decode a DeviceSQL string at pos."""
    b = buf[pos]
    if b & 1:  # short ASCII: length in the header byte
        n = (b >> 1) - 1
        return buf[pos + 1:pos + 1 + n].decode("ascii", "replace")
    n = struct.unpack_from("<H", buf, pos + 1)[0] - 4
    raw = buf[pos + 4:pos + 4 + n]
    if b == 0x40:
        return raw.decode("ascii", "replace")
    if b == 0x90:
        if raw[:1] == b"\x03":  # ISRC quirk: ASCII after a 0x03 marker
            return raw[1:].split(b"\0")[0].decode("ascii", "replace")
        return raw.decode("utf-16-le", "replace")
    return ""


@dataclass
class Track:
    id: int
    title: str
    artist: str
    album: str
    genre: str
    label: str
    key: str
    bpm: float
    duration_s: int
    year: int
    rating: int
    play_count: int
    comment: str
    file_path: str  # relative to the stick root, e.g. /Contents/Artist/Album/x.mp3
    isrc: str = ""
    remixer: str = ""
    analyze_path: str = ""  # ANLZ file, relative to the stick root
    playlists: list[str] = field(default_factory=list)


class Pdb:
    def __init__(self, source: "str | bytes"):
        if isinstance(source, (bytes, bytearray)):
            self.d = bytes(source)
        else:
            with open(source, "rb") as f:
                self.d = f.read()
        self.page_size, self.ntables = struct.unpack_from("<II", self.d, 4)
        self.tables: dict[int, tuple[int, int]] = {}
        for i in range(self.ntables):
            typ, _empty, first, last = struct.unpack_from("<4I", self.d, 0x1C + 16 * i)
            self.tables[typ] = (first, last)

    def rows(self, typ: int):
        """Yield the absolute offset of every present row in a table's page chain."""
        if typ not in self.tables:
            return
        page, last = self.tables[typ]
        seen = set()
        while page not in seen and (page + 1) * self.page_size <= len(self.d):
            seen.add(page)
            base = page * self.page_size
            ptype, nxt = struct.unpack_from("<II", self.d, base + 8)
            small = self.d[base + 0x18]
            flags = self.d[base + 0x1B]
            large = struct.unpack_from("<H", self.d, base + 0x22)[0]
            nrows = large if (large > small and large != 0x1FFF) else small
            if ptype == typ and not (flags & 0x40):  # data page
                heap = base + 0x28
                end = base + self.page_size
                for g in range((nrows + 15) // 16):
                    gb = end - g * 0x24
                    present = struct.unpack_from("<H", self.d, gb - 4)[0]
                    for r in range(16):
                        if present & (1 << r):
                            ofs = struct.unpack_from("<H", self.d, gb - 6 - 2 * r)[0]
                            yield heap + ofs
            if page == last:
                break
            page = nxt

    def _u32(self, p: int) -> int:
        return struct.unpack_from("<I", self.d, p)[0]

    def id_name(self, typ: int, name_at: int = 4, id_at: int = 0) -> dict[int, str]:
        return {self._u32(p + id_at): dstr(self.d, p + name_at) for p in self.rows(typ)}

    def _near_far(self, typ: int, id_at: int, near_at: int, far_at: int, far_subtype: int) -> dict[int, str]:
        out = {}
        for p in self.rows(typ):
            sub = struct.unpack_from("<H", self.d, p)[0]
            ofs = struct.unpack_from("<H", self.d, p + far_at)[0] if sub == far_subtype else self.d[p + near_at]
            out[self._u32(p + id_at)] = dstr(self.d, p + ofs)
        return out

    def artists(self) -> dict[int, str]:
        return self._near_far(T_ARTISTS, id_at=4, near_at=9, far_at=0xA, far_subtype=0x64)

    def albums(self) -> dict[int, str]:
        return self._near_far(T_ALBUMS, id_at=0xC, near_at=0x15, far_at=0x16, far_subtype=0x84)

    def playlists(self) -> tuple[dict[int, tuple[str, int, bool]], dict[int, list[tuple[int, int]]]]:
        """Return ({id: (name, parent_id, is_folder)}, {playlist_id: [(index, track_id)]})."""
        tree = {}
        for p in self.rows(T_PLAYLIST_TREE):
            parent, _u, _sort, pid, raw_folder = struct.unpack_from("<5I", self.d, p)
            tree[pid] = (dstr(self.d, p + 0x14), parent, raw_folder != 0)
        entries: dict[int, list[tuple[int, int]]] = {}
        for p in self.rows(T_PLAYLIST_ENTRIES):
            idx, tid, pid = struct.unpack_from("<3I", self.d, p)
            entries.setdefault(pid, []).append((idx, tid))
        return tree, entries

    def tracks(self) -> list[Track]:
        genres, labels = self.id_name(T_GENRES), self.id_name(T_LABELS)
        keys = self.id_name(T_KEYS, name_at=8)
        artists, albums = self.artists(), self.albums()
        tree, entries = self.playlists()
        in_lists: dict[int, list[str]] = {}
        for pid, es in entries.items():
            name = tree.get(pid, ("",))[0]
            if name:
                for _, tid in es:
                    in_lists.setdefault(tid, []).append(name)
        out = []
        for p in self.rows(T_TRACKS):
            g = lambda o: self._u32(p + o)
            h = lambda o: struct.unpack_from("<H", self.d, p + o)[0]
            strs = struct.unpack_from("<21H", self.d, p + 0x5E)
            s = lambda i: dstr(self.d, p + strs[i]) if strs[i] else ""
            tid = g(0x48)
            out.append(Track(
                id=tid,
                title=s(17),
                artist=artists.get(g(0x44), ""),
                album=albums.get(g(0x40), ""),
                genre=genres.get(g(0x3C), ""),
                label=labels.get(g(0x28), ""),
                key=keys.get(g(0x20), ""),
                bpm=g(0x38) / 100,
                duration_s=h(0x54),
                year=h(0x50),
                rating=self.d[p + 0x59],
                play_count=h(0x4E),
                comment=s(16),
                file_path=s(20),
                isrc=s(0),
                remixer=artists.get(g(0x2C), ""),
                analyze_path=s(14),
                playlists=sorted(set(in_lists.get(tid, []))),
            ))
        return out
