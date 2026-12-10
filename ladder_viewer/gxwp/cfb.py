"""OLE 복합 파일(CFB) 읽기·쓰기 — .gxw는 CFB 안의 '_hdb' 스트림이 또 하나의 CFB다.

olefile은 스트림 크기를 바꿔 쓸 수 없어서, 디렉터리 항목(이름·트리·CLSID·시간)은 원본 그대로 두고
스트림 내용과 크기만 바꿔 파일을 새로 짠다(버전 3, 512바이트 섹터).
"""
from __future__ import annotations

import math
import struct

SIG = bytes.fromhex("D0CF11E0A1B11AE1")
FREESECT, ENDOFCHAIN, FATSECT, DIFSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFC
NOSTREAM = 0xFFFFFFFF
STORAGE, STREAM, ROOT = 1, 2, 5


class CfbError(Exception):
    pass


class Cfb:
    """entries: 128바이트 디렉터리 항목(SID 순서), streams: SID → 내용(스트림 항목만)"""

    def __init__(self, entries: list[bytes], streams: dict[int, bytes]):
        self.entries = entries
        self.streams = streams

    def name(self, sid: int) -> str:
        e = self.entries[sid]
        n = struct.unpack_from("<H", e, 64)[0]
        return e[: max(n - 2, 0)].decode("utf-16le", "replace")

    def type(self, sid: int) -> int:
        return self.entries[sid][66]

    def find(self, name: str) -> int:
        for sid in range(len(self.entries)):
            if self.type(sid) in (STREAM, STORAGE) and self.name(sid) == name:
                return sid
        raise KeyError(name)

    def get(self, name: str) -> bytes:
        return self.streams[self.find(name)]

    def set(self, name: str, data: bytes) -> None:
        sid = self.find(name)
        if self.type(sid) != STREAM:
            raise CfbError(f"{name}은(는) 스트림이 아닙니다")
        self.streams[sid] = bytes(data)


# ---------------------------------------------------------------- 읽기
def read_cfb(data: bytes) -> Cfb:
    if data[:8] != SIG:
        raise CfbError("OLE 복합 파일이 아닙니다")
    (shift, mshift) = struct.unpack_from("<HH", data, 30)
    ss, ms = 1 << shift, 1 << mshift
    (n_fat, first_dir, _, cutoff, first_mf, n_mf, first_difat, n_difat) = struct.unpack_from("<IIIIIIII", data, 44)

    def sector(sid: int) -> bytes:
        off = (sid + 1) * ss
        return data[off: off + ss]

    fat_secs = list(struct.unpack_from("<109I", data, 76))
    d = first_difat
    for _ in range(n_difat):
        if d in (ENDOFCHAIN, FREESECT):
            break
        vals = struct.unpack(f"<{ss // 4}I", sector(d))
        fat_secs += vals[:-1]
        d = vals[-1]
    fat: list[int] = []
    for s in fat_secs[:n_fat]:
        fat += struct.unpack(f"<{ss // 4}I", sector(s))

    def chain(start: int) -> list[int]:
        out, s, seen = [], start, set()
        while s not in (ENDOFCHAIN, FREESECT) and s < len(fat):
            if s in seen:
                raise CfbError("섹터 체인이 순환합니다")
            seen.add(s)
            out.append(s)
            s = fat[s]
        return out

    def read_chain(start: int) -> bytes:
        return b"".join(sector(s) for s in chain(start))

    dirdata = read_chain(first_dir)
    entries = [dirdata[k: k + 128] for k in range(0, len(dirdata), 128)]
    root_start, root_size = struct.unpack_from("<IQ", entries[0], 116)
    ministream = read_chain(root_start)[:root_size] if root_size else b""
    minifat: list[int] = []
    if n_mf and first_mf != ENDOFCHAIN:
        raw = read_chain(first_mf)
        minifat = list(struct.unpack(f"<{len(raw) // 4}I", raw))

    streams: dict[int, bytes] = {}
    for sid, e in enumerate(entries):
        if e[66] != STREAM:
            continue
        start, size = struct.unpack_from("<IQ", e, 116)
        size &= 0xFFFFFFFF if ss == 512 else size          # v3: 위 4바이트는 무시
        if size < cutoff:
            out, s = bytearray(), start
            while s not in (ENDOFCHAIN, FREESECT) and s < len(minifat) and len(out) < size:
                out += ministream[s * ms: (s + 1) * ms]
                s = minifat[s]
            streams[sid] = bytes(out[:size])
        else:
            streams[sid] = read_chain(start)[:size]
    return Cfb(entries, streams)


# ---------------------------------------------------------------- 쓰기
def write_cfb(cfb: Cfb) -> bytes:
    SS, MS, CUTOFF = 512, 64, 4096
    entries = [bytearray(e.ljust(128, b"\0")) for e in cfb.entries]
    while len(entries) % 4:                               # 디렉터리 섹터 채우기(빈 항목)
        e = bytearray(128)
        struct.pack_into("<III", e, 68, NOSTREAM, NOSTREAM, NOSTREAM)
        entries.append(e)

    # 작은 스트림 → 미니 스트림
    ministream, minifat = bytearray(), []
    big: list[tuple[int, bytes]] = []
    for sid, data in sorted(cfb.streams.items()):
        if len(data) >= CUTOFF:
            big.append((sid, data))
            continue
        if not data:
            struct.pack_into("<IQ", entries[sid], 116, ENDOFCHAIN, 0)
            continue
        start = len(ministream) // MS
        n = math.ceil(len(data) / MS)
        minifat += [start + k + 1 for k in range(n - 1)] + [ENDOFCHAIN]
        ministream += data + b"\0" * (n * MS - len(data))
        struct.pack_into("<IQ", entries[sid], 116, start, len(data))

    blobs: list[tuple[str, bytes]] = [(f"s{sid}", d) for sid, d in big]
    if ministream:
        blobs.append(("ministream", bytes(ministream)))
    mf_bytes = struct.pack(f"<{len(minifat)}I", *minifat) if minifat else b""
    if mf_bytes:
        blobs.append(("minifat", mf_bytes))
    # 디렉터리는 시작 위치를 알아야 항목을 채우므로 자리만 잡아 둔다
    dir_len = len(entries) * 128
    sizes = [math.ceil(len(b) / SS) for _, b in blobs] + [math.ceil(dir_len / SS)]
    n_data = sum(sizes)
    n_fat = 1
    while n_fat * (SS // 4) < n_data + n_fat:
        n_fat += 1
    if n_fat > 109:
        raise CfbError("파일이 너무 큽니다 (FAT 섹터 109개 초과)")

    fat = [FREESECT] * (n_fat * (SS // 4))
    starts: dict[str, int] = {}
    pos = 0
    for (name, _), n in zip(blobs + [("dir", b"")], sizes):
        starts[name] = pos if n else ENDOFCHAIN
        for k in range(n):
            fat[pos + k] = pos + k + 1 if k < n - 1 else ENDOFCHAIN
        pos += n
    fat_start = pos
    for k in range(n_fat):
        fat[fat_start + k] = FATSECT

    for sid, _ in big:
        struct.pack_into("<IQ", entries[sid], 116, starts[f"s{sid}"], len(cfb.streams[sid]))
    root = 0
    if ministream:
        struct.pack_into("<IQ", entries[root], 116, starts["ministream"], len(ministream))
    else:
        struct.pack_into("<IQ", entries[root], 116, ENDOFCHAIN, 0)

    hdr = bytearray(SS)
    hdr[0:8] = SIG
    struct.pack_into("<HHHHH", hdr, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<IIIIIIIII", hdr, 40, 0, n_fat, starts["dir"], 0, CUTOFF,
                     starts.get("minifat", ENDOFCHAIN), math.ceil(len(mf_bytes) / SS), ENDOFCHAIN, 0)
    difat = [fat_start + k for k in range(n_fat)] + [FREESECT] * (109 - n_fat)
    struct.pack_into("<109I", hdr, 76, *difat)

    out = bytearray(hdr)
    for (_, b), n in zip(blobs, sizes):
        out += b + b"\0" * (n * SS - len(b))
    dirb = b"".join(entries)
    out += dirb + b"\0" * (sizes[-1] * SS - len(dirb))
    out += struct.pack(f"<{len(fat)}I", *fat)
    return bytes(out)
