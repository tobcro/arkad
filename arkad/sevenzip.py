"""A minimal 7-Zip reader: just enough to read cheat.7z without external tools.

Supports Copy, LZMA and LZMA2 coders and compressed ("encoded") headers, which is
what cheat archives use. Not a general-purpose implementation (no BCJ, no encryption).
"""

from __future__ import annotations

import lzma
import struct
from pathlib import Path

SIGNATURE = b"7z\xbc\xaf\x27\x1c"

K_END, K_HEADER, K_ARCHIVE_PROPS, K_ADD_STREAMS, K_MAIN_STREAMS, K_FILES = 0, 1, 2, 3, 4, 5
K_PACK_INFO, K_UNPACK_INFO, K_SUBSTREAMS, K_SIZE, K_CRC, K_FOLDER = 6, 7, 8, 9, 10, 11
K_UNPACK_SIZE, K_NUM_UNPACK, K_EMPTY_STREAM, K_EMPTY_FILE, K_NAME = 12, 13, 14, 15, 17
K_ENCODED_HEADER, K_DUMMY = 23, 25


class SevenZipError(Exception):
    pass


class _Buf:
    def __init__(self, data: bytes):
        self.d = data
        self.p = 0

    def byte(self) -> int:
        b = self.d[self.p]
        self.p += 1
        return b

    def take(self, n: int) -> bytes:
        b = self.d[self.p : self.p + n]
        self.p += n
        return b

    def num(self) -> int:
        first = self.byte()
        mask = 0x80
        value = 0
        for i in range(8):
            if not first & mask:
                high = first & (mask - 1)
                return value | (high << (8 * i))
            value |= self.byte() << (8 * i)
            mask >>= 1
        return value

    def bits(self, n: int) -> list[bool]:
        out, mask, cur = [], 0, 0
        for _ in range(n):
            if mask == 0:
                cur, mask = self.byte(), 0x80
            out.append(bool(cur & mask))
            mask >>= 1
        return out

    def digests(self, n: int):
        defined = [True] * n if self.byte() else self.bits(n)
        for d in defined:
            if d:
                self.take(4)


def _read_folder(b: _Buf) -> dict:
    coders = []
    total_in = total_out = 0
    for _ in range(b.num()):
        flags = b.byte()
        cid = b.take(flags & 0x0F)
        n_in, n_out = (b.num(), b.num()) if flags & 0x10 else (1, 1)
        props = b.take(b.num()) if flags & 0x20 else b""
        if flags & 0x80:
            raise SevenZipError("alternative coder methods are not supported")
        coders.append({"id": cid, "props": props, "in": n_in, "out": n_out})
        total_in += n_in
        total_out += n_out
    bind_pairs = [(b.num(), b.num()) for _ in range(total_out - 1)]
    n_packed = total_in - len(bind_pairs)
    if n_packed > 1:
        for _ in range(n_packed):
            b.num()
    return {"coders": coders, "binds": bind_pairs, "total_out": total_out, "unpack_sizes": []}


def _read_streams_info(b: _Buf) -> dict:
    info = {"pack_pos": 0, "pack_sizes": [], "folders": [], "substreams": None}
    while True:
        prop = b.byte()
        if prop == K_END:
            break
        if prop == K_PACK_INFO:
            info["pack_pos"] = b.num()
            n = b.num()
            while (p := b.byte()) != K_END:
                if p == K_SIZE:
                    info["pack_sizes"] = [b.num() for _ in range(n)]
                elif p == K_CRC:
                    b.digests(n)
        elif prop == K_UNPACK_INFO:
            if b.byte() != K_FOLDER:
                raise SevenZipError("bad unpack info")
            n = b.num()
            if b.byte():
                raise SevenZipError("external folders not supported")
            info["folders"] = [_read_folder(b) for _ in range(n)]
            if b.byte() != K_UNPACK_SIZE:
                raise SevenZipError("missing unpack sizes")
            for f in info["folders"]:
                f["unpack_sizes"] = [b.num() for _ in range(f["total_out"])]
            while (p := b.byte()) != K_END:
                if p == K_CRC:
                    b.digests(n)
        elif prop == K_SUBSTREAMS:
            folders = info["folders"]
            counts = [1] * len(folders)
            sizes: list[int] = []
            p = b.byte()
            if p == K_NUM_UNPACK:
                counts = [b.num() for _ in folders]
                p = b.byte()
            have_sizes = p == K_SIZE
            for f, c in zip(folders, counts):
                if c == 0:
                    continue
                total = _folder_size(f)
                part = [b.num() for _ in range(c - 1)] if have_sizes else []
                sizes += part + [total - sum(part)]
            if have_sizes:
                p = b.byte()
            while p != K_END:
                if p == K_CRC:
                    b.digests(sum(counts))  # approximate: CRCs are skipped, not checked
                p = b.byte()
            info["substreams"] = (counts, sizes)
        else:
            raise SevenZipError(f"unexpected property {prop}")
    return info


def _folder_size(f: dict) -> int:
    bound_outs = {o for _i, o in f["binds"]}
    for i, size in enumerate(f["unpack_sizes"]):
        if i not in bound_outs:
            return size
    return f["unpack_sizes"][-1]


def _decode_folder(raw: bytes, f: dict) -> bytes:
    if len(f["coders"]) != 1:
        raise SevenZipError("chained coders are not supported")
    c = f["coders"][0]
    size = _folder_size(f)
    if c["id"] == b"\x00":
        return raw[:size]
    if c["id"] == b"\x03\x01\x01":  # LZMA
        props = c["props"]
        d = props[0]
        filt = {"id": lzma.FILTER_LZMA1, "lc": d % 9, "lp": (d // 9) % 5, "pb": d // 45,
                "dict_size": struct.unpack("<I", props[1:5])[0]}
    elif c["id"] == b"\x21":  # LZMA2
        p = c["props"][0]
        dict_size = 0xFFFFFFFF if p == 40 else (2 | (p & 1)) << (p // 2 + 11)
        filt = {"id": lzma.FILTER_LZMA2, "dict_size": dict_size}
    else:
        raise SevenZipError(f"unsupported coder {c['id'].hex()}")
    dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[filt])
    return dec.decompress(raw, max_length=size)


def _unpack_folders(data: bytes, info: dict) -> list[bytes]:
    pos = 32 + info["pack_pos"]
    out = []
    for f, psize in zip(info["folders"], info["pack_sizes"]):
        out.append(_decode_folder(data[pos : pos + psize], f))
        pos += psize
    return out


def read_all(path: str | Path) -> dict[str, bytes]:
    """Return {filename: contents} for every file in the archive."""
    data = Path(path).read_bytes()
    if data[:6] != SIGNATURE:
        raise SevenZipError("not a 7z archive")
    off, size = struct.unpack("<QQ", data[12:28])
    b = _Buf(data[32 + off : 32 + off + size])
    prop = b.byte()
    if prop == K_ENCODED_HEADER:
        info = _read_streams_info(b)
        b = _Buf(_unpack_folders(data, info)[0])
        prop = b.byte()
    if prop != K_HEADER:
        raise SevenZipError("bad header")

    main = None
    names: list[str] = []
    empty: list[bool] = []
    while (prop := b.byte()) != K_END:
        if prop == K_ARCHIVE_PROPS:
            while (t := b.byte()) != K_END:
                b.take(b.num())
        elif prop == K_ADD_STREAMS:
            _read_streams_info(b)
        elif prop == K_MAIN_STREAMS:
            main = _read_streams_info(b)
        elif prop == K_FILES:
            n = b.num()
            empty = [False] * n
            while (t := b.byte()) != K_END:
                size = b.num()
                chunk = _Buf(b.take(size))
                if t == K_EMPTY_STREAM:
                    empty = chunk.bits(n)
                elif t == K_NAME:
                    if chunk.byte():
                        raise SevenZipError("external names not supported")
                    names = chunk.d[1:].decode("utf-16-le").split("\x00")[:n]
        else:
            raise SevenZipError(f"unexpected header property {prop}")

    if main is None:
        return {}
    folders = _unpack_folders(data, main)
    counts, sizes = main["substreams"] or ([1] * len(folders), [len(f) for f in folders])
    streams: list[bytes] = []
    si = 0
    for blob, count in zip(folders, counts):
        pos = 0
        for _ in range(count):
            streams.append(blob[pos : pos + sizes[si]])
            pos += sizes[si]
            si += 1
    out: dict[str, bytes] = {}
    it = iter(streams)
    for name, is_empty in zip(names, empty):
        out[name] = b"" if is_empty else next(it, b"")
    return out
