#!/usr/bin/env python3
"""Export sprites from an original Tropico (2001) installation to PNG files.

Usage:
    python tools/export_tropico_assets.py "D:/SteamLibrary/steamapps/common/Tropico" TropicoGameData/export

Requirements: Python 3.8+, standard library only (no Pillow / numpy).

What it does
  * finds px*.PK2 archives (and loose .imb/.pal files) anywhere under the game folder,
  * decodes every .IMB sprite bank with its .PAL palette,
  * writes RGBA PNGs plus a manifest.json (size + anchor of every PNG).

Nothing is written to the game folder, and no original asset is shipped with this
repository: you must own a legitimate copy of Tropico. Do NOT commit or redistribute
the output.

Format notes (reverse engineered by the tropico-remake Godot project):
  PK2  : u32 ?, u32 count, count * 13B entries (u32 hash, u32 size, u32 rel_offset, 1B),
         data starts at 8 + count*13. Entries are addressed by a hash of the file name.
  PAL  : +0x27 u32 sub-palette count, +0x48 default (daylight) sub-palette index,
         +0x121 count * 512B (256 x RGB555 little endian).
  IMB  : 63B header (magic 0x27D8), n_images * 26B image headers, then mip blocks.
"""
import argparse
import json
import os
import struct
import sys
import time
import zlib
from pathlib import Path

IMB_MAGIC = 0x27D8
FILE_HEADER_SIZE = 0x3F
IMAGE_HEADER_SIZE = 26
PAL_HEADER_SIZE = 0x121
PAL_DAYLIGHT_TBL_OFF = 0x2B + 0x1D
SHADOW_RGBA = (0, 0, 0, 110)
UNIT_ACTIONS = ["wlk", "run", "car", "fid", "fd2", "fd3", "rio", "wrk", "wk2", "wk3", "die", "boat"]


# --------------------------------------------------------------------------- helpers
def u16(b, o):
    return b[o] | (b[o + 1] << 8)


def s16(b, o):
    v = u16(b, o)
    return v - 0x10000 if v & 0x8000 else v


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def hash_name(name):
    h = 7
    for c in name.upper():
        h = (ord(c) + h * 0x41C64E6E + 0x3039) & 0xFFFFFFFF
    return h


def write_png(path, w, h, rgba):
    """Minimal RGBA8 PNG writer."""
    stride = w * 4
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw += rgba[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)


# --------------------------------------------------------------------------- PK2
class Archive:
    """Name-hash indexed view over PK2 packs plus loose files."""

    PACK_ORDER = ["px.pk2", "px2.pk2", "px3.pk2", "px4.pk2"]

    def __init__(self):
        self.entries = {}  # hash -> (path, offset, size)
        self._handles = {}

    def open_game_dir(self, game_dir):
        packs = [p for p in Path(game_dir).rglob("*") if p.is_file() and p.suffix.lower() == ".pk2"]
        packs.sort(key=lambda p: (self.PACK_ORDER.index(p.name.lower()) if p.name.lower() in self.PACK_ORDER else 99, str(p)))
        n = 0
        for p in packs:
            if self.open_pack(p):
                n += 1
        # loose files (the Steam build keeps a few .imb/.pal next to the packs)
        for p in Path(game_dir).rglob("*"):
            if p.is_file() and p.suffix.lower() in (".imb", ".pal"):
                self.entries.setdefault(hash_name(p.name), (str(p), 0, p.stat().st_size))
        return n

    def open_pack(self, path):
        try:
            with open(path, "rb") as f:
                head = f.read(8)
                if len(head) < 8:
                    return False
                count = struct.unpack_from("<I", head, 4)[0]
                table = f.read(count * 13)
        except OSError:
            return False
        if len(table) < count * 13:
            return False
        base = 8 + count * 13
        for i in range(count):
            h, size, rel = struct.unpack_from("<III", table, i * 13)
            self.entries.setdefault(h, (str(path), base + rel, size))
        return True

    def read_hash(self, h):
        e = self.entries.get(h)
        if e is None:
            return b""
        path, off, size = e
        fh = self._handles.get(path)
        if fh is None:
            fh = open(path, "rb")
            self._handles[path] = fh
        fh.seek(off)
        return fh.read(size)

    def read(self, name):
        return self.read_hash(hash_name(name))

    def has(self, name):
        return hash_name(name) in self.entries

    def peek(self, h, n):
        e = self.entries.get(h)
        if e is None:
            return b""
        path, off, size = e
        fh = self._handles.get(path)
        if fh is None:
            fh = open(path, "rb")
            self._handles[path] = fh
        fh.seek(off)
        return fh.read(min(n, size))


# --------------------------------------------------------------------------- palette
def default_sub_palette(pal, override=-1):
    if len(pal) < PAL_HEADER_SIZE + 512:
        return -1
    count = u32(pal, 0x27)
    if count <= 0 or PAL_HEADER_SIZE + count * 512 > len(pal):
        count = max(1, (len(pal) - PAL_HEADER_SIZE) // 512)
    if override >= 0:
        return min(override, count - 1)
    idx = pal[PAL_DAYLIGHT_TBL_OFF]
    return idx if idx < count else 0


def build_rgba_palette(pal, sub):
    out = bytearray(256 * 4)
    if sub < 0 or PAL_HEADER_SIZE + (sub + 1) * 512 > len(pal):
        for i in range(256):
            out[i * 4:i * 4 + 4] = bytes((i, i, i, 255))
        return out
    off = PAL_HEADER_SIZE + sub * 512
    for i in range(256):
        v = u16(pal, off + i * 2)
        out[i * 4] = ((v >> 10) & 0x1F) * 255 // 31
        out[i * 4 + 1] = ((v >> 5) & 0x1F) * 255 // 31
        out[i * 4 + 2] = (v & 0x1F) * 255 // 31
        out[i * 4 + 3] = 255
    return out


def resolve_palette(pal):
    sub = default_sub_palette(pal)
    return sub, build_rgba_palette(pal, sub)


# --------------------------------------------------------------------------- surface decoding
class Surface:
    __slots__ = ("w", "h", "buf")

    def __init__(self, w, h, buf=None):
        self.w = w
        self.h = h
        self.buf = buf if buf is not None else bytearray(w * h * 4)


def decode_raw(data, w, h, pal, buf):
    n = min(w * h, len(data) - 1)
    for p in range(n):
        idx = data[1 + p]
        if idx == 0:
            continue
        d = p * 4
        s = idx * 4
        buf[d:d + 3] = pal[s:s + 3]
        buf[d + 3] = 255


def _put(buf, d, pal, idx, alpha):
    s = idx * 4
    buf[d:d + 3] = pal[s:s + 3]
    buf[d + 3] = alpha


def decode_rle(data, w, h, pal, buf):
    n = len(data)
    i = 1
    if i < n:
        i += 1 if (data[i] & 0x80) == 0 else 2
    x = y = 0
    guard = 0
    while i < n and y < h:
        guard += 1
        if guard > 4_000_000:
            break
        b = data[i]
        i += 1
        if b == 0x00:
            if i < n:
                i += 1 if (data[i] & 0x80) == 0 else 2
            y += 1
            x = 0
        elif b < 0x80:
            for _ in range(b):
                if i < n and x < w and y < h:
                    _put(buf, (y * w + x) * 4, pal, data[i], 255)
                x += 1
                i += 1
        elif b >= 0xC1:
            x += b & 0x3F
        elif b == 0xC0:
            break
        elif b >= 0xB0:
            cnt = b & 0x0F
            if cnt == 0 and i < n:
                cnt = data[i]
                i += 1
            for _ in range(cnt):
                if i + 1 < n:
                    if x < w and y < h:
                        _put(buf, (y * w + x) * 4, pal, data[i], data[i + 1])
                    x += 1
                    i += 2
        elif b >= 0xA0:
            cnt = b & 0x0F
            if cnt == 0 and i < n:
                cnt = data[i]
                i += 1
            for _ in range(cnt):
                if i < n and x < w and y < h:
                    d = (y * w + x) * 4
                    buf[d:d + 3] = b"\xff\xff\xff"
                    buf[d + 3] = data[i]
                x += 1
                i += 1
        else:
            cnt = b & 0x07
            if cnt == 0 and i < n:
                cnt = data[i]
                i += 1
            for _ in range(cnt):
                if x < w and y < h:
                    d = (y * w + x) * 4
                    buf[d:d + 4] = bytes(SHADOW_RGBA)
                x += 1


def decode_surface(data, w, h, fmt, pal):
    s = Surface(w, h)
    if w > 0 and h > 0:
        (decode_raw if fmt == 2 else decode_rle)(data, w, h, pal, s.buf)
    return s


def blend_over(dst, src, ox, oy):
    """Alpha-composite src onto dst at (ox, oy)."""
    for y in range(src.h):
        dy = y + oy
        if dy < 0 or dy >= dst.h:
            continue
        for x in range(src.w):
            dx = x + ox
            if dx < 0 or dx >= dst.w:
                continue
            si = (y * src.w + x) * 4
            sa = src.buf[si + 3]
            if sa == 0:
                continue
            di = (dy * dst.w + dx) * 4
            da = dst.buf[di + 3]
            if sa == 255 or da == 0:
                dst.buf[di:di + 4] = src.buf[si:si + 4]
                continue
            oa = sa + da * (255 - sa) // 255
            for c in range(3):
                dst.buf[di + c] = (src.buf[si + c] * sa + dst.buf[di + c] * da * (255 - sa) // 255) // oa
            dst.buf[di + 3] = oa


def blit_copy(dst, src, ox, oy):
    for y in range(src.h):
        dy = y + oy
        if dy < 0 or dy >= dst.h:
            continue
        row = src.buf[y * src.w * 4:(y + 1) * src.w * 4]
        x0 = max(0, -ox)
        x1 = min(src.w, dst.w - ox)
        if x1 <= x0:
            continue
        di = (dy * dst.w + ox + x0) * 4
        dst.buf[di:di + (x1 - x0) * 4] = row[x0 * 4:x1 * 4]


# --------------------------------------------------------------------------- IMB parsing
class Level:
    def __init__(self, surf, anchor, image_index, frame_index, zoom):
        self.surf = surf
        self.anchor = anchor
        self.image_index = image_index
        self.frame_index = frame_index
        self.zoom = zoom


def imb_palette_ids(imb):
    out = []
    if len(imb) < FILE_HEADER_SIZE or u16(imb, 0) != IMB_MAGIC:
        return out
    off = FILE_HEADER_SIZE
    for _ in range(u16(imb, 2)):
        if off + IMAGE_HEADER_SIZE > len(imb):
            break
        pid = u32(imb, off)
        if pid and pid not in out:
            out.append(pid)
        nf = u32(imb, off + 19)
        off += IMAGE_HEADER_SIZE
        if nf >= 2:
            off += nf * 2
    return out


def read_image_headers(imb, want_luts=False):
    n_img = u16(imb, 2)
    off = FILE_HEADER_SIZE
    imgs = []
    for _ in range(n_img):
        if off + IMAGE_HEADER_SIZE > len(imb):
            return None, off
        nf = u32(imb, off + 19)
        info = {
            "pal_id": u32(imb, off),
            "zmap": imb[off + 4:off + 11],
            "zshift": imb[off + 11:off + 18],
            "n_frames": nf,
            "fmt": imb[off + 23],
            "n_lo": imb[off + 25],
            "lut1": b"",
            "lut2": b"",
        }
        off += IMAGE_HEADER_SIZE
        if nf >= 2:
            if off + nf * 2 > len(imb):
                return None, off
            info["lut1"] = imb[off:off + nf]
            info["lut2"] = imb[off + nf:off + nf * 2]
            off += nf * 2
        imgs.append(info)
    return imgs, off


def active_images(imgs, z):
    act = []
    for idx, im in enumerate(imgs):
        zm, zs = im["zmap"], im["zshift"]
        if zs[z] == 0 and (z == 6 or zm[z] != zm[z + 1] or zs[z + 1] != 0):
            act.append(idx)
    return act


def read_sub_records(imb, off, fmt, count, out):
    for _ in range(count):
        if off + 12 > len(imb):
            return -1
        ln = u32(imb, off)
        stride = ln + 1
        po = off + 12
        if po + stride > len(imb):
            return -1
        out.append({"ln": ln, "ax": s16(imb, off + 4), "ay": s16(imb, off + 6),
                    "w": u16(imb, off + 8), "h": u16(imb, off + 10), "data": imb[po:po + stride]})
        off = po + stride
    return off


def is_dummy(s):
    return s["w"] <= 1 and s["h"] <= 1 and s["ln"] <= 2


def composite(slices, fmt, pal):
    act = [s for s in slices if not is_dummy(s)]
    if not act:
        return None
    min_x = min(s["ax"] for s in act)
    min_y = min(s["ay"] for s in act)
    max_x = max(s["ax"] + s["w"] for s in act)
    max_y = max(s["ay"] + s["h"] for s in act)
    canvas = Surface(max_x - min_x, max_y - min_y)
    for s in act:
        blend_over(canvas, decode_surface(s["data"], s["w"], s["h"], fmt, pal), s["ax"] - min_x, s["ay"] - min_y)
    return canvas, (min_x, min_y)


def emit_levels(levels, slices, fmt, n_frames, img_idx, zoom, pal, lut2):
    if n_frames == 1 and len(slices) > 1:
        res = composite(slices, fmt, pal)
        if res:
            levels.append(Level(res[0], res[1], img_idx, 0, zoom))
        return
    if n_frames >= 2 and len(lut2) == n_frames and len(slices) > 1:
        for f in range(n_frames):
            si = lut2[f]
            if si >= len(slices):
                continue
            s = slices[si]
            if is_dummy(s):
                continue
            levels.append(Level(decode_surface(s["data"], s["w"], s["h"], fmt, pal), (s["ax"], s["ay"]), img_idx, f, zoom))
        return
    for si, s in enumerate(slices):
        if is_dummy(s):
            continue
        levels.append(Level(decode_surface(s["data"], s["w"], s["h"], fmt, pal), (s["ax"], s["ay"]), img_idx, si, zoom))


def parse_imb(imb, pals):
    """Decode an IMB. pals: pal_id -> raw .pal bytes. Returns a list of Level."""
    if len(imb) < FILE_HEADER_SIZE or u16(imb, 0) != IMB_MAGIC:
        return []
    imgs, off = read_image_headers(imb)
    if imgs is None:
        return []
    first_pal = next((p for p in pals.values() if p), b"")
    default_pal = resolve_palette(first_pal)[1]
    pal_cache = {pid: resolve_palette(p)[1] for pid, p in pals.items() if p}

    levels = []
    for z in range(6, -1, -1):
        act = active_images(imgs, z)
        if not act:
            continue
        pass0 = []
        for idx in act:
            if off + 15 > len(imb):
                return levels
            split_flag = imb[off + 1]
            n_draw = imb[off + 5]
            n_total = imb[off + 6]
            off += 15
            if n_draw >= 2:
                if off + n_draw * 4 > len(imb):
                    return levels
                off += n_draw * 4
            n_lo = imgs[idx]["n_lo"]
            is_split = imgs[idx]["n_frames"] >= 2 and split_flag != 0 and 0 < n_lo < n_total
            pass0.append({"idx": idx, "n_total": n_total, "n_lo": n_lo, "is_split": is_split, "slices": []})
        for p in pass0:
            cnt = p["n_lo"] if p["is_split"] else p["n_total"]
            off = read_sub_records(imb, off, imgs[p["idx"]]["fmt"], cnt, p["slices"])
            if off < 0:
                return levels
        for p in pass0:
            if not p["is_split"]:
                continue
            off = read_sub_records(imb, off, imgs[p["idx"]]["fmt"], p["n_total"] - p["n_lo"], p["slices"])
            if off < 0:
                return levels
        for p in pass0:
            im = imgs[p["idx"]]
            pal = pal_cache.get(im["pal_id"], default_pal)
            emit_levels(levels, p["slices"], im["fmt"], im["n_frames"], p["idx"], z, pal, im["lut2"])
    levels.sort(key=lambda l: (l.image_index, l.frame_index, l.surf.w))
    return levels


def directional_zoom_levels(imb):
    if len(imb) < FILE_HEADER_SIZE + IMAGE_HEADER_SIZE or u16(imb, 0) != IMB_MAGIC or u16(imb, 2) != 8:
        return []
    imgs, _ = read_image_headers(imb)
    if imgs is None:
        return []
    return [z for z in range(7) if len(active_images(imgs, z)) == 8]


def compose_action_frame(filler, sl):
    """Own slice wherever it has a pixel, base slice elsewhere (both as stored)."""
    if filler is None:
        return sl["img"], (sl["ax"], sl["ay"])
    min_x = min(filler["ax"], sl["ax"])
    min_y = min(filler["ay"], sl["ay"])
    max_x = max(filler["ax"] + filler["w"], sl["ax"] + sl["w"])
    max_y = max(filler["ay"] + filler["h"], sl["ay"] + sl["h"])
    cw, ch = max(1, max_x - min_x), max(1, max_y - min_y)
    canvas = Surface(cw, ch)
    bx, by = filler["ax"] - min_x, filler["ay"] - min_y
    ox, oy = sl["ax"] - min_x, sl["ay"] - min_y
    blit_copy(canvas, filler["img"], bx, by)
    blit_copy(canvas, sl["img"], ox, oy)
    x0, x1 = max(ox, bx), min(ox + sl["w"], bx + filler["w"])
    y0, y1 = max(oy, by), min(oy + sl["h"], by + filler["h"])
    for y in range(y0, y1):
        for x in range(x0, x1):
            if sl["img"].buf[((y - oy) * sl["w"] + (x - ox)) * 4 + 3] != 0:
                continue
            bi = ((y - by) * filler["w"] + (x - bx)) * 4
            if filler["img"].buf[bi + 3] == 0:
                continue
            ci = (y * cw + x) * 4
            canvas.buf[ci:ci + 4] = filler["img"].buf[bi:bi + 4]
    return canvas, (min_x, min_y)


def parse_directional(imb, pal_bytes, target_zoom):
    """8-direction animated unit bank -> list[8] of list of Level (frames), or []."""
    if len(imb) < FILE_HEADER_SIZE or u16(imb, 0) != IMB_MAGIC or u16(imb, 2) != 8:
        return []
    sub, pal = resolve_palette(pal_bytes)
    imgs, off = read_image_headers(imb)
    if imgs is None:
        return []
    nt_at_zoom = 0
    raw = []
    for z in range(6, -1, -1):
        act = active_images(imgs, z)
        if not act:
            continue
        pass0 = []
        for idx in act:
            if off + 15 > len(imb):
                return []
            n_draw = imb[off + 5]
            n_total = imb[off + 6]
            off += 15
            if n_draw >= 2:
                off += n_draw * 4
            pass0.append((idx, n_total))
        if z == target_zoom and pass0:
            nt_at_zoom = pass0[0][1]
        for idx, n_total in pass0:
            fmt = imgs[idx]["fmt"]
            for _ in range(n_total):
                if off + 12 > len(imb):
                    return []
                ln = u32(imb, off)
                ax, ay = s16(imb, off + 4), s16(imb, off + 6)
                w, h = u16(imb, off + 8), u16(imb, off + 10)
                po = off + 12
                stride = ln + 1
                if po + stride > len(imb):
                    return []
                if z == target_zoom:
                    raw.append({"img": decode_surface(imb[po:po + stride], w, h, fmt, pal),
                                "ax": ax, "ay": ay, "w": w, "h": h, "ln": ln})
                off = po + stride
    lut1, lut2, n_frames = imgs[0]["lut1"], imgs[0]["lut2"], imgs[0]["n_frames"]
    if not lut2 or nt_at_zoom <= 1 or len(raw) != 8 * nt_at_zoom:
        return []
    k_even = max(lut1) if lut1 else 0
    k_odd = nt_at_zoom - 1 - k_even
    if k_even <= 0 or k_odd < 0:
        return []
    dirs = []
    for d in range(8):
        even_base = d * (k_even + 1)
        odd_base = 8 * (k_even + 1) + d * k_odd
        filler = raw[even_base]
        if not (filler["w"] > 1 and filler["h"] > 1):
            filler = None
        frames = []
        for f in range(n_frames):
            sv = lut2[f]
            si = even_base + sv if sv <= k_even else odd_base + (sv - k_even - 1)
            if si < 0 or si >= len(raw):
                continue
            surf, anchor = compose_action_frame(filler, raw[si])
            frames.append(Level(surf, anchor, d, f, target_zoom))
        dirs.append(frames)
    return dirs


# --------------------------------------------------------------------------- naming
def read_cstr(raw, off, maxlen):
    end = 0
    while end < maxlen and off + end < len(raw) and raw[off + end] != 0:
        end += 1
    return raw[off:off + end].decode("ascii", "replace")


def find_file(game_dir, archive, name):
    for p in Path(game_dir).rglob("*"):
        if p.is_file() and p.name.lower() == name.lower():
            return p.read_bytes()
    return archive.read(name)


def collect_name_candidates(game_dir, archive, extra_names):
    names = set(extra_names)
    # buildings: bl<stage><id>[E|N|S|W].imb
    raw = find_file(game_dir, archive, "bldgtype.dat")
    ids = set()
    if raw:
        # Every building id appears as a NUL-padded 20B string; harvest all printable runs that
        # can be an id (<=20 chars of [A-Za-z0-9_]) -- cheap, and unmatched candidates cost nothing.
        cur = bytearray()
        for b in raw + b"\0":
            if 48 <= b <= 57 or 65 <= b <= 90 or 97 <= b <= 122 or b == 95:
                cur.append(b)
            else:
                if 2 <= len(cur) <= 20:
                    ids.add(cur.decode("ascii"))
                cur = bytearray()
    for i in ids:
        stems = {i}
        if i[-1:] in "ENSW":
            stems.add(i[:-1])
        for s in stems:
            names.add(s + ".imb")
            for stage in range(1, 5):
                for suffix in ("", "E", "N", "S", "W"):
                    names.add("bl%d%s%s.imb" % (stage, s, suffix))
                    names.add("bl%d%s%s.imb" % (stage, s[:4], suffix))
    # units: <prefix><action><0..9>.imb, prefixes from unittype.dat
    raw = find_file(game_dir, archive, "unittype.dat")
    prefixes = set()
    if raw and len(raw) >= 4:
        count = u32(raw, 0)
        for r in range(count):
            base = 4 + r * 125
            if base + 28 > len(raw):
                break
            for o in (20, 24):
                p = read_cstr(raw, base + o, 4)
                if p:
                    prefixes.add(p)
    for p in prefixes:
        for a in UNIT_ACTIONS:
            for d in range(10):
                names.add("%s%s%d.imb" % (p, a, d))
    return names


# --------------------------------------------------------------------------- export
def main():
    ap = argparse.ArgumentParser(description="Export Tropico (2001) sprites to PNG.")
    ap.add_argument("game_dir", help="path to the original Tropico installation folder")
    ap.add_argument("out_dir", help="output folder (created if needed, e.g. TropicoGameData/export)")
    ap.add_argument("--all-units", action="store_true", help="export every frame of unit animations (default: frame 0 of 8 directions)")
    ap.add_argument("--best-zoom-only", action="store_true", help="export only the largest zoom level of each sprite")
    ap.add_argument("--names", help="optional text file with extra .imb names (one per line)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N banks (testing)")
    args = ap.parse_args()

    game_dir = Path(args.game_dir)
    out_dir = Path(args.out_dir)
    if not game_dir.is_dir():
        sys.exit("game_dir not found: %s" % game_dir)
    arc = Archive()
    n_packs = arc.open_game_dir(game_dir)
    if not arc.entries:
        sys.exit("no px*.PK2 / .imb files found under %s -- is this a Tropico folder?" % game_dir)
    print("indexed %d PK2 packs, %d entries" % (n_packs, len(arc.entries)))

    extra = []
    if args.names:
        extra = [l.strip() for l in Path(args.names).read_text(encoding="utf-8").splitlines() if l.strip()]
    candidates = collect_name_candidates(game_dir, arc, extra)
    by_hash = {}
    for n in candidates:
        by_hash.setdefault(hash_name(n), n)

    imbs = []
    for h in arc.entries:
        head = arc.peek(h, 4)
        if len(head) >= 4 and u16(head, 0) == IMB_MAGIC:
            imbs.append(h)
    named = sum(1 for h in imbs if h in by_hash)
    print("found %d .imb banks, %d with known names (others are exported as imb_<hash>)" % (len(imbs), named))

    manifest = []
    pal_cache = {}
    skipped = 0
    t0 = time.time()

    def get_pal(pid):
        if pid not in pal_cache:
            pal_cache[pid] = arc.read("%08x.pal" % pid)
        return pal_cache[pid]

    for n, h in enumerate(sorted(imbs)):
        if args.limit and n >= args.limit:
            break
        imb = arc.read_hash(h)
        name = by_hash.get(h)
        base = Path(name).stem if name else "imb_%08x" % h
        n_img = u16(imb, 2)
        if name and name.startswith("bl") and n_img != 8:
            cat = "buildings"
        elif n_img == 8:
            cat = "units"
        elif n_img in (9, 18):
            cat = "terrain"
        elif name:
            cat = "named_other"
        else:
            cat = "other"
        pals = {pid: get_pal(pid) for pid in imb_palette_ids(imb)}
        try:
            outs = []  # (suffix, Level)
            zooms = directional_zoom_levels(imb)
            if n_img == 8 and zooms:
                z = min(zooms)
                dirs = parse_directional(imb, next(iter(pals.values()), b""), z)
                for d, frames in enumerate(dirs):
                    for fr in (frames if args.all_units else frames[:1]):
                        outs.append(("_D%d_F%02d_L%d" % (d, fr.frame_index, z), fr))
            if not outs:
                levels = parse_imb(imb, pals)
                if args.best_zoom_only and levels:
                    zmin = min(l.zoom for l in levels)
                    levels = [l for l in levels if l.zoom == zmin]
                multi_img = any(l.image_index > 0 for l in levels)
                multi_frame = any(l.frame_index > 0 for l in levels)
                for l in levels:
                    suf = ("_I%d" % l.image_index if multi_img else "") + ("_F%02d" % l.frame_index if multi_frame else "") + "_L%d" % l.zoom
                    outs.append((suf, l))
        except Exception as exc:  # keep going on odd banks
            print("  ! %s failed: %s" % (base, exc))
            skipped += 1
            continue
        for suf, l in outs:
            if l.surf.w <= 0 or l.surf.h <= 0:
                continue
            rel = "%s/%s%s.png" % (cat, base, suf)
            write_png(out_dir / rel, l.surf.w, l.surf.h, l.surf.buf)
            manifest.append({"file": rel, "w": l.surf.w, "h": l.surf.h, "anchor_x": l.anchor[0], "anchor_y": l.anchor[1],
                             "bank": base, "image": l.image_index, "frame": l.frame_index, "zoom": l.zoom})
        if (n + 1) % 100 == 0:
            print("  %d/%d banks, %d PNGs, %.0fs" % (n + 1, len(imbs), len(manifest), time.time() - t0))

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print("done: %d PNGs, %d banks failed, %.0fs -> %s" % (len(manifest), skipped, time.time() - t0, out_dir))


if __name__ == "__main__":
    main()
