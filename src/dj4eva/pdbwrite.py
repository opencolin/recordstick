"""Add playlists to a rekordbox device library (PIONEER/rekordbox/export.pdb).

Standard library only. Written from the public format description (Deep
Symmetry's crate-digger analysis) and checked against real exports.

The writer is deliberately narrow: it appends rows to the playlist tree and
playlist entry tables of an existing export and changes nothing else. Every
assumption about the file is checked before a byte changes; anything
unexpected raises PdbWriteError and the original bytes are left alone.
`verify_added_playlist` then proves the result: the file still parses, only
the touched pages differ, and the new playlist reads back exactly.
"""
from __future__ import annotations

import struct

from .pdb import T_PLAYLIST_ENTRIES, T_PLAYLIST_TREE, Pdb

PAGE = 4096
HEADER = 0x28          # row heap starts here in a data page
GROUP = 0x24           # 16 row offsets + present flags + transaction flags
MAX_SLOTS = 255        # rows we let a page hold (row count byte at 0x18)
TABLES_AT = 0x1C       # table pointers in page 0
FLAG_INDEX = 0x40      # page flag: index page, no rows
DATA_FLAGS = (0x24, 0x34)  # data page; 0x34 = also holds deleted rows


class PdbWriteError(Exception):
    """The file does not match what the writer expects; nothing was changed."""


def index_size(rows: int) -> int:
    full, rest = divmod(rows, 16)
    return GROUP * full + (4 + 2 * rest if rest else 0)


def encode_string(text: str) -> bytes:
    text = text.replace("\x00", "")
    if text.isascii() and len(text) <= 126:
        return bytes([((len(text) + 1) << 1) | 1]) + text.encode("ascii")
    if text.isascii():
        raw, flag = text.encode("ascii"), 0x40
    else:
        raw, flag = text.encode("utf-16-le"), 0x90
    if len(raw) + 4 > 0xFFFF:
        raise PdbWriteError("name too long")
    return bytes([flag]) + struct.pack("<H", len(raw) + 4) + b"\x00" + raw


def pad4(b: bytes) -> bytes:
    return b + b"\x00" * (-len(b) % 4)


class PdbWriter:
    def __init__(self, data: bytes):
        if len(data) < 2 * PAGE or len(data) % PAGE:
            raise PdbWriteError("file size is not a whole number of 4 KiB pages")
        self.d = bytearray(data)
        if self.u32(0, 0) != 0 or self.u32(0, 4) != PAGE:
            raise PdbWriteError("unexpected page size")
        self.n_pages = len(data) // PAGE
        count = self.u32(0, 8)
        if not 1 <= count <= 64:
            raise PdbWriteError("implausible table count")
        self.next_unused = self.u32(0, 0x0C)
        if not 2 <= self.next_unused <= self.n_pages + 64:
            raise PdbWriteError("next free page outside the file")
        self.file_seq = self.u32(0, 0x14)
        self.tables: dict[int, list[int]] = {}  # type -> [slot, empty_candidate, first, last]
        for slot in range(count):
            t, empty, first, last = struct.unpack_from("<4I", self.d, TABLES_AT + 16 * slot)
            if t in self.tables:
                raise PdbWriteError(f"table {t} declared twice")
            self.tables[t] = [slot, empty, first, last]
        self.touched: set[int] = set()
        self.seq: int | None = None

    # ---- raw access
    def u16(self, page: int, off: int) -> int:
        return struct.unpack_from("<H", self.d, page * PAGE + off)[0]

    def u32(self, page: int, off: int) -> int:
        return struct.unpack_from("<I", self.d, page * PAGE + off)[0]

    def set16(self, page: int, off: int, v: int) -> None:
        struct.pack_into("<H", self.d, page * PAGE + off, v)

    def set32(self, page: int, off: int, v: int) -> None:
        struct.pack_into("<I", self.d, page * PAGE + off, v)

    def flags(self, p: int) -> int:
        return self.d[p * PAGE + 0x1B]

    def counts(self, p: int) -> tuple[int, int]:
        packed = int.from_bytes(self.d[p * PAGE + 0x18:p * PAGE + 0x1B], "little")
        return packed & 0x1FFF, packed >> 13

    def set_counts(self, p: int, slots: int, valid: int) -> None:
        self.d[p * PAGE + 0x18:p * PAGE + 0x1B] = (slots | valid << 13).to_bytes(3, "little")

    @staticmethod
    def slot_pos(i: int) -> int:
        g, k = divmod(i, 16)
        return PAGE - g * GROUP - 6 - 2 * k

    @staticmethod
    def flags_pos(g: int) -> int:
        return PAGE - g * GROUP - 4

    # ---- structure
    def chain(self, t: int) -> list[int]:
        if t not in self.tables:
            raise PdbWriteError(f"table {t} missing")
        _, _, p, last = self.tables[t]
        out: list[int] = []
        while True:
            if p in out or not 1 <= p < self.n_pages:
                raise PdbWriteError(f"table {t}: broken page chain at {p}")
            if self.u32(p, 4) != p or self.u32(p, 8) != t:
                raise PdbWriteError(f"table {t}: page {p} does not belong to it")
            out.append(p)
            if p == last:
                return out
            p = self.u32(p, 0x0C)

    def data_pages(self, t: int) -> list[int]:
        return [p for p in self.chain(t) if not self.flags(p) & FLAG_INDEX]

    def check_page(self, p: int) -> None:
        slots, valid = self.counts(p)
        if self.flags(p) not in DATA_FLAGS:
            raise PdbWriteError(f"page {p}: unknown flags {self.flags(p):#x}")
        used, free = self.u16(p, 0x1E), self.u16(p, 0x1C)
        if HEADER + used + free + index_size(slots) != PAGE or used % 4:
            raise PdbWriteError(f"page {p}: free/used sizes do not add up")
        present = 0
        for i in range(slots):
            g, k = divmod(i, 16)
            if self.u16(p, self.flags_pos(g)) >> k & 1:
                present += 1
                off = self.u16(p, self.slot_pos(i))
                if off % 4 or off >= used:
                    raise PdbWriteError(f"page {p}: row {i} outside the heap")
        if present != valid:
            raise PdbWriteError(f"page {p}: valid row count is wrong")

    def page_seqs(self) -> dict[int, int]:
        return {i: self.u32(i, 0x10) for i in range(1, self.n_pages) if self.u32(i, 4) == i}

    def _begin(self) -> None:
        """Modified pages carry the file's current transaction number; the file's moves one past it."""
        if self.seq is None:
            self.seq = max([self.file_seq, *self.page_seqs().values()])
            struct.pack_into("<I", self.d, 0x14, self.seq + 1)

    # ---- writing
    def _can_fit(self, p: int, n: int) -> bool:
        slots, _ = self.counts(p)
        return slots + 1 <= MAX_SLOTS and HEADER + self.u16(p, 0x1E) + n <= PAGE - index_size(slots + 1)

    def _append(self, p: int, row: bytes) -> int:
        slots, valid = self.counts(p)
        used = self.u16(p, 0x1E)
        start = p * PAGE + HEADER + used
        self.d[start:start + len(row)] = row
        g, k = divmod(slots, 16)
        if k == 0:  # first row of a new index group
            self.set16(p, self.flags_pos(g), 0)
            self.set16(p, self.flags_pos(g) + 2, 0)
        self.set16(p, self.slot_pos(slots), used)
        self.set16(p, self.flags_pos(g), self.u16(p, self.flags_pos(g)) | 1 << k)
        self.set_counts(p, slots + 1, valid + 1)
        self.set16(p, 0x1E, used + len(row))
        self.set16(p, 0x1C, PAGE - HEADER - used - len(row) - index_size(slots + 1))
        # "last row written" marker, as rekordbox leaves it
        self.set16(p, 0x20, 1)
        self.set16(p, 0x22, slots)
        for gg in range((slots + 1 + 15) // 16):
            self.set16(p, self.flags_pos(gg) + 2, 1 << k if gg == g else 0)
        self.set32(p, 0x10, self.seq)
        self.touched.add(p)
        return slots

    def _grow(self, t: int) -> int:
        """Give table t one more data page: its empty candidate page becomes the last page."""
        slot, empty, first, last = self.tables[t]
        chain = self.chain(t)
        if self.u32(last, 0x0C) != empty:
            raise PdbWriteError(f"table {t}: last page does not point at the empty candidate")
        indexes = [p for p in chain if self.flags(p) & FLAG_INDEX]
        if indexes != chain[:1]:
            raise PdbWriteError(f"table {t}: unknown index page layout")
        new, spare = empty, max(self.next_unused, empty + 1)
        in_use = {p for tt in self.tables for p in self.chain(tt)}
        others = {v[1] for tt, v in self.tables.items() if tt != t}
        for p in (new, spare):
            if p in in_use or (p == spare and p in others):
                raise PdbWriteError(f"page {p} is already in use")
            if p < self.n_pages and any(self.d[p * PAGE:(p + 1) * PAGE]):
                raise PdbWriteError(f"page {p} should be empty but is not")
        if new > self.n_pages + 64:
            raise PdbWriteError("empty candidate page is far past the end of the file")
        while self.n_pages <= new:
            self.d.extend(bytes(PAGE))
            self.n_pages += 1
        self.next_unused = spare + 1
        struct.pack_into("<I", self.d, 0x0C, self.next_unused)
        self.set32(new, 0x04, new)
        self.set32(new, 0x08, t)
        self.set32(new, 0x0C, spare)
        self.set32(new, 0x10, self.seq)
        self.d[new * PAGE + 0x1B] = 0x24
        self.set16(new, 0x1C, PAGE - HEADER)
        self.set16(new, 0x1E, 0)
        self.set16(new, 0x20, 0x1FFF)
        self.set16(new, 0x22, 0x1FFF)
        self.set32(last, 0x10, self.seq)
        self.tables[t] = [slot, spare, first, new]
        struct.pack_into("<4I", self.d, TABLES_AT + 16 * slot, t, spare, first, new)
        self.touched.update((new, last))
        return new

    def insert(self, t: int, row: bytes) -> tuple[int, int]:
        row = pad4(row)
        if len(row) > PAGE - HEADER - GROUP:
            raise PdbWriteError("row larger than a page")
        self._begin()
        pages = self.data_pages(t)
        if not pages:
            raise PdbWriteError(f"table {t} has no data pages yet (an export with no playlists): not supported")
        last = pages[-1]
        self.check_page(last)
        if not self._can_fit(last, len(row)):
            last = self._grow(t)
        return last, self._append(last, row)

    def add_playlist(self, name: str, track_ids: list[int], parent: int = 0) -> int:
        """Append a playlist (and its entries, in order). Returns the new playlist id."""
        if not name.strip():
            raise PdbWriteError("playlist name is empty")
        r = Pdb(bytes(self.d))
        tree, _ = r.playlists()
        if parent and (parent not in tree or not tree[parent][2]):
            raise PdbWriteError(f"parent {parent} is not a folder")
        if any(n == name and par == parent for n, par, _ in tree.values()):
            raise PdbWriteError(f"a playlist called {name!r} already exists there")
        pid = max(tree, default=0) + 1
        sort = 1 + max((self._sort_of(r, i) for i, v in tree.items() if v[1] == parent), default=-1)
        self.insert(T_PLAYLIST_TREE, struct.pack("<5I", parent, 0, sort, pid, 0) + encode_string(name))
        for i, tid in enumerate(track_ids, 1):
            self.insert(T_PLAYLIST_ENTRIES, struct.pack("<3I", i, tid, pid))
        return pid

    @staticmethod
    def _sort_of(r: Pdb, pid: int) -> int:
        for p in r.rows(T_PLAYLIST_TREE):
            if struct.unpack_from("<I", r.d, p + 12)[0] == pid:
                return struct.unpack_from("<I", r.d, p + 8)[0]
        return 0

    def to_bytes(self) -> bytes:
        return bytes(self.d)


def verify_added_playlist(old: bytes, new: bytes, touched: set[int], pid: int, name: str,
                          parent: int, track_ids: list[int]) -> None:
    """Raise PdbWriteError unless `new` is `old` plus exactly this playlist."""
    w = PdbWriter(new)
    for t in w.tables:
        for p in w.data_pages(t):
            w.check_page(p)
    head = w.u32(0, 0x14)
    if any(s >= head for s in w.page_seqs().values()):
        raise PdbWriteError("a page's transaction number is not below the file's")
    for i in range(1, len(old) // PAGE):
        if i not in touched and old[i * PAGE:(i + 1) * PAGE] != new[i * PAGE:(i + 1) * PAGE]:
            raise PdbWriteError(f"page {i} changed but should not have")
    a, b = Pdb(old), Pdb(new)
    if [(t.id, t.title, t.file_path) for t in a.tracks()] != [(t.id, t.title, t.file_path) for t in b.tracks()]:
        raise PdbWriteError("track table changed")
    for get in ("artists", "albums"):
        if getattr(a, get)() != getattr(b, get)():
            raise PdbWriteError(f"{get} changed")
    (ta, ea), (tb, eb) = a.playlists(), b.playlists()
    if {k: v for k, v in tb.items() if k != pid} != ta or tb.get(pid) != (name, parent, False):
        raise PdbWriteError("playlist tree is not the old tree plus the new playlist")
    if {k: sorted(v) for k, v in eb.items() if k != pid} != {k: sorted(v) for k, v in ea.items()}:
        raise PdbWriteError("other playlists' entries changed")
    if sorted(eb.get(pid, [])) != list(enumerate(track_ids, 1)):
        raise PdbWriteError("new playlist does not read back with the right tracks")
