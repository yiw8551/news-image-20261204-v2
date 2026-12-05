#!/usr/bin/env python3
"""Render the news-image-20261204 v2 broadsheet (1024x1024) with pure stdlib.

No PIL, no network. Parses DejaVu TTF files directly, rasterises glyphs
with 3x supersampling, draws the page with primitive shapes, writes PNG.
Deterministic: same input -> same bytes.
"""
import math
import os
import struct
import sys
import zlib

W, H = 1024, 1024
BASE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- fonts ----
class TTF:
    def __init__(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        d = self.data
        n = struct.unpack(">H", d[4:6])[0]
        self.tables = {}
        for i in range(n):
            off = 12 + 16 * i
            tag = d[off:off + 4].decode("latin1")
            toff, tlen = struct.unpack(">II", d[off + 8:off + 16])
            self.tables[tag] = (toff, tlen)
        head = self.tables["head"][0]
        self.upm = struct.unpack(">H", d[head + 18:head + 20])[0]
        self.loc_fmt = struct.unpack(">h", d[head + 50:head + 52])[0]
        self.num_glyphs = struct.unpack(">H", d[self.tables["maxp"][0] + 4:self.tables["maxp"][0] + 6])[0]
        hhea = self.tables["hhea"][0]
        self.num_hmetrics = struct.unpack(">H", d[hhea + 34:hhea + 36])[0]
        self.hmtx = self.tables["hmtx"][0]
        self.loca = self.tables["loca"][0]
        self.glyf = self.tables["glyf"][0]
        # cmap format 4 (and 12 fallback)
        coff = self.tables["cmap"][0]
        nsub = struct.unpack(">H", d[coff + 2:coff + 4])[0]
        self.cmap = {}
        for i in range(nsub):
            plat, enc, sub = struct.unpack(">HHI", d[coff + 4 + 8 * i:coff + 12 + 8 * i])
            sub += coff  # subtable offsets are relative to the cmap table
            fmt = struct.unpack(">H", d[sub:sub + 2])[0]
            if fmt == 4:
                self._cmap4(sub)
                break
            if fmt == 12 and not self.cmap:
                self._cmap12(sub)
        self._adv_cache = {}
        self._glyph_cache = {}

    def _cmap4(self, off):
        d = self.data
        length, lang, seg2 = struct.unpack(">HHH", d[off + 2:off + 8])
        seg = seg2 // 2
        end = off + 14
        start = end + 2 * seg + 2
        delta = start + 2 * seg
        roff = delta + 2 * seg
        ends = [struct.unpack(">H", d[end + 2 * i:end + 2 * i + 2])[0] for i in range(seg)]
        starts = [struct.unpack(">H", d[start + 2 * i:start + 2 * i + 2])[0] for i in range(seg)]
        deltas = [struct.unpack(">h", d[delta + 2 * i:delta + 2 * i + 2])[0] for i in range(seg)]
        roffs = [struct.unpack(">H", d[roff + 2 * i:roff + 2 * i + 2])[0] for i in range(seg)]
        for i in range(seg):
            for cp in range(starts[i], ends[i] + 1):
                if cp == 0xFFFF:
                    continue
                if roffs[i]:
                    gi = struct.unpack(">H", d[roff + 2 * i + roffs[i] + 2 * (cp - starts[i]):roff + 2 * i + roffs[i] + 2 * (cp - starts[i]) + 2])[0]
                    if gi:
                        self.cmap[cp] = gi
                else:
                    self.cmap[cp] = (cp + deltas[i]) % 65536

    def _cmap12(self, off):
        d = self.data
        n = struct.unpack(">I", d[off + 12:off + 16])[0]
        for i in range(n):
            s, e, g = struct.unpack(">III", d[off + 16 + 12 * i:off + 28 + 12 * i])
            for cp in range(s, e + 1):
                self.cmap[cp] = g + (cp - s)

    def glyph_id(self, ch):
        return self.cmap.get(ord(ch), 0)

    def advance(self, gid):
        if gid in self._adv_cache:
            return self._adv_cache[gid]
        d = self.data
        if gid < self.num_hmetrics:
            adv = struct.unpack(">H", d[self.hmtx + 4 * gid:self.hmtx + 4 * gid + 2])[0]
        else:
            adv = struct.unpack(">H", d[self.hmtx + 4 * (self.num_hmetrics - 1):self.hmtx + 4 * (self.num_hmetrics - 1) + 2])[0]
        self._adv_cache[gid] = adv
        return adv

    def _glyph_off(self, gid):
        d = self.data
        if self.loc_fmt == 0:
            o0 = struct.unpack(">H", d[self.loca + 2 * gid:self.loca + 2 * gid + 2])[0] * 2
            o1 = struct.unpack(">H", d[self.loca + 2 * gid + 2:self.loca + 2 * gid + 4])[0] * 2
        else:
            o0 = struct.unpack(">I", d[self.loca + 4 * gid:self.loca + 4 * gid + 4])[0]
            o1 = struct.unpack(">I", d[self.loca + 4 * gid + 4:self.loca + 4 * gid + 8])[0]
        return o0, o1

    def outline(self, gid):
        """Return list of contours; each contour is a list of (x, y, on_curve)."""
        o0, o1 = self._glyph_off(gid)
        if o1 <= o0:
            return []
        d = self.data
        base = self.glyf + o0
        ncont, x0, y0, x1, y1 = struct.unpack(">hhhhh", d[base:base + 10])
        if ncont < 0:  # composite
            return self._composite(base, ncont)
        if ncont == 0:
            return []
        ends = [struct.unpack(">H", d[base + 10 + 2 * i:base + 12 + 2 * i])[0] for i in range(ncont)]
        p = base + 10 + 2 * ncont + 2  # skip instruction length + instructions
        ilen = struct.unpack(">H", d[p - 2:p])[0]
        p += ilen
        npts = ends[-1] + 1
        flags = []
        while len(flags) < npts:
            fl = d[p]
            p += 1
            flags.append(fl)
            if fl & 8:
                rep = d[p]
                p += 1
                flags.extend([fl] * rep)
        xs = []
        x = 0
        for fl in flags:
            if fl & 2:
                v = d[p]
                p += 1
                x += v if (fl & 16) else -v
            elif not (fl & 16):
                x += struct.unpack(">h", d[p:p + 2])[0]
                p += 2
            xs.append(x)
        ys = []
        y = 0
        for fl in flags:
            if fl & 4:
                v = d[p]
                p += 1
                y += v if (fl & 32) else -v
            elif not (fl & 32):
                y += struct.unpack(">h", d[p:p + 2])[0]
                p += 2
            ys.append(y)
        contours = []
        s = 0
        for e in ends:
            contours.append([(xs[i], ys[i], bool(flags[i] & 1)) for i in range(s, e + 1)])
            s = e + 1
        return contours

    def _composite(self, base, ncont):
        d = self.data
        p = base + 10
        contours = []
        while True:
            flags, comp = struct.unpack(">HH", d[p:p + 4])
            p += 4
            if flags & 1:
                dx, dy = struct.unpack(">hh", d[p:p + 4])
                p += 4
            else:
                dx, dy = struct.unpack(">bb", d[p:p + 2])
                p += 2
            if flags & 8:
                sx = sy = struct.unpack(">h", d[p:p + 2])[0] / 16384.0
                p += 2
                m = (sx, 0.0, 0.0, sy)
            elif flags & 0x40:
                sx, s01, s10, sy = struct.unpack(">hhhh", d[p:p + 8])
                p += 8
                m = (sx / 16384.0, s01 / 16384.0, s10 / 16384.0, sy / 16384.0)
            elif flags & 0x80:
                sx, sy = struct.unpack(">hh", d[p:p + 4])
                p += 4
                m = (sx / 16384.0, 0.0, 0.0, sy / 16384.0)
            else:
                m = (1.0, 0.0, 0.0, 1.0)
            sub = self.outline(comp)
            for cont in sub:
                contours.append([(x * m[0] + y * m[2] + dx, x * m[1] + y * m[3] + dy, on) for (x, y, on) in cont])
            if not (flags & 0x20):
                break
        return contours


def flatten(contour, steps=10):
    """Quadratic outline -> polygon points (x, y)."""
    pts = [(x, y) for (x, y, on) in contour]
    n = len(contour)
    if n == 0:
        return []
    # expand off-curve runs
    out = []
    i = 0
    # find a starting on-curve point
    start = None
    for j in range(n):
        if contour[j][2]:
            start = j
            break
    if start is None:  # all off-curve: implied on-curve midpoints
        poly = []
        for j in range(n):
            x1, y1, _ = contour[j]
            x2, y2, _ = contour[(j + 1) % n]
            poly.append(((x1 + x2) / 2, (y1 + y2) / 2))
        return poly
    # walk from start
    seq = [contour[(start + k) % n] for k in range(n)]
    out.append((seq[0][0], seq[0][1]))
    k = 1
    while k < len(seq):
        x, y, on = seq[k]
        if on:
            out.append((x, y))
            k += 1
        else:
            x2, y2, on2 = seq[(k + 1) % len(seq)]
            if on2:
                cx, cy = x, y
                ex, ey = x2, y2
                k += 2
            else:
                cx, cy = x, y
                ex, ey = (x + x2) / 2, (y + y2) / 2
                k += 1
            x0, y0 = out[-1]
            for s in range(1, steps + 1):
                t = s / steps
                bx = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * ex
                by = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * ey
                out.append((bx, by))
            if on2:
                out.append((ex, ey))
    return out


class Font:
    def __init__(self, path):
        self.ttf = TTF(path)

    def _bitmap(self, gid, size, shear=0.0):
        """Rasterise glyph at 3x, return (w, h, coverage rows, bearing_x, bearing_y)."""
        key = (gid, size, shear)
        if key in self.ttf._glyph_cache:
            return self.ttf._glyph_cache[key]
        ss = 3
        upm = self.ttf.upm
        scale = size * ss / upm
        contours = self.ttf.outline(gid)
        polys = []
        minx = miny = 1e9
        maxx = maxy = -1e9
        for c in contours:
            poly = flatten(c)
            if len(poly) < 3:
                continue
            poly = [(x * scale + shear * y * scale, -y * scale) for (x, y) in poly]
            polys.append(poly)
            for (x, y) in poly:
                minx = min(minx, x)
                maxx = max(maxx, x)
                miny = min(miny, y)
                maxy = max(maxy, y)
        if not polys:
            res = (0, 0, [], 0, 0)
            self.ttf._glyph_cache[key] = res
            return res
        x0 = math.floor(minx)
        x1 = math.ceil(maxx)
        y0 = math.floor(miny)
        y1 = math.ceil(maxy)
        w = x1 - x0
        h = y1 - y0
        cov = [[0] * w for _ in range(h)]
        # one combined edge list for all contours: non-zero winding cancels holes
        edges = []
        for poly in polys:
            for i in range(len(poly)):
                ax, ay = poly[i]
                bx, by = poly[(i + 1) % len(poly)]
                if ay == by:
                    continue
                edges.append((ax, ay, bx, by))
        for row in range(h):
            yc = y0 + row + 0.5
            xs = []
            for (ax, ay, bx, by) in edges:
                if (ay <= yc < by) or (by <= yc < ay):
                    t = (yc - ay) / (by - ay)
                    xs.append((ax + t * (bx - ax), 1 if by > ay else -1))
            xs.sort()
            wind = 0
            prev = None
            for (x, wdir) in xs:
                if prev is not None and wind != 0:
                    a = max(prev, x0)
                    b = min(x, x1)
                    for px in range(int(math.floor(a)), int(math.ceil(b))):
                        if px < x0 or px >= x1:
                            continue
                        lo = max(a, px)
                        hi = min(b, px + 1)
                        if hi > lo:
                            cov[row][px - x0] += (hi - lo)
                wind += wdir
                prev = x
        # downsample 3x -> 1x coverage 0..255
        dw = (w + ss - 1) // ss
        dh = (h + ss - 1) // ss
        rows = []
        for ry in range(dh):
            row = []
            for rx in range(dw):
                s = 0
                cnt = 0
                for yy in range(ry * ss, min((ry + 1) * ss, h)):
                    for xx in range(rx * ss, min((rx + 1) * ss, w)):
                        s += cov[yy][xx]
                        cnt += 1
                row.append(min(255, int(s / cnt * 255 + 0.5)))
            rows.append(row)
        bearing_y = y0  # top of bitmap in supersampled px, relative to baseline
        res = (dw, dh, rows, int(math.floor(x0 / ss)), int(math.floor(y0 / ss)))
        self.ttf._glyph_cache[key] = res
        return res

    def text_width(self, text, size, tracking=0.0, shear=0.0):
        w = 0.0
        for ch in text:
            gid = self.ttf.glyph_id(ch)
            w += self.ttf.advance(gid) * size / self.ttf.upm + tracking
        return w - tracking if text else 0.0

    def draw(self, canvas, x, y, text, size, color, tracking=0.0, shear=0.0):
        """Draw text with baseline at y."""
        cx = x
        for ch in text:
            gid = self.ttf.glyph_id(ch)
            if gid:
                w, h, rows, bx, by = self._bitmap(gid, size, shear)
                # baseline: glyph top is at y + by (by is negative above baseline)
                top = int(round(y + by))
                left = int(round(cx + bx))
                canvas.blit_alpha(left, top, rows, color)
            cx += self.ttf.advance(gid) * size / self.ttf.upm + tracking
        return cx


# ---------------------------------------------------------------- canvas ---
class Canvas:
    def __init__(self, w, h, bg=(250, 246, 238)):
        self.w, self.h = w, h
        self.buf = bytearray(bg * (w * h))

    def _idx(self, x, y):
        return (y * self.w + x) * 3

    def set(self, x, y, color):
        if 0 <= x < self.w and 0 <= y < self.h:
            i = self._idx(x, y)
            self.buf[i:i + 3] = bytes(color)

    def blend(self, x, y, color, a):
        if 0 <= x < self.w and 0 <= y < self.h and a > 0:
            i = self._idx(x, y)
            if a >= 255:
                self.buf[i:i + 3] = bytes(color)
            else:
                self.buf[i] = (color[0] * a + self.buf[i] * (255 - a)) // 255
                self.buf[i + 1] = (color[1] * a + self.buf[i + 1] * (255 - a)) // 255
                self.buf[i + 2] = (color[2] * a + self.buf[i + 2] * (255 - a)) // 255

    def blit_alpha(self, x0, y0, rows, color):
        for ry, row in enumerate(rows):
            y = y0 + ry
            if y < 0 or y >= self.h:
                continue
            for rx, a in enumerate(row):
                if a:
                    self.blend(x0 + rx, y, color, a)

    def rect(self, x, y, w, h, color):
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(self.w, int(x + w)), min(self.h, int(y + h))
        for yy in range(y0, y1):
            i = self._idx(x0, yy)
            self.buf[i:i + (x1 - x0) * 3] = bytes(color) * (x1 - x0)

    def rect_outline(self, x, y, w, h, color, t=1):
        self.rect(x, y, w, t, color)
        self.rect(x, y + h - t, w, t, color)
        self.rect(x, y, t, h, color)
        self.rect(x + w - t, y, t, h, color)

    def hline(self, x, y, w, color, t=1):
        self.rect(x, y, w, t, color)

    def vline(self, x, y, h, color, t=1):
        self.rect(x, y, t, h, color)

    def circle(self, cx, cy, r, color):
        r2 = r * r
        for yy in range(int(cy - r - 1), int(cy + r + 2)):
            for xx in range(int(cx - r - 1), int(cx + r + 2)):
                dx, dy = xx - cx, yy - cy
                d2 = dx * dx + dy * dy
                if d2 <= r2:
                    a = 255
                    if d2 > (r - 1) * (r - 1):
                        a = int(255 * max(0.0, (r - math.sqrt(d2)) + 0.0) * 1.0)
                        a = max(0, min(255, a))
                    self.blend(xx, yy, color, a)

    def disc(self, cx, cy, r, color):
        self.circle(cx, cy, r, color)

    def poly(self, pts, color):
        """Fill polygon (list of (x,y)) with scanline even-odd."""
        if len(pts) < 3:
            return
        ys = [p[1] for p in pts]
        y0, y1 = int(min(ys)), int(max(ys)) + 1
        edges = []
        for i in range(len(pts)):
            ax, ay = pts[i]
            bx, by = pts[(i + 1) % len(pts)]
            if ay != by:
                edges.append((ax, ay, bx, by))
        for yy in range(max(0, y0), min(self.h, y1)):
            yc = yy + 0.5
            xs = []
            for (ax, ay, bx, by) in edges:
                if (ay <= yc < by) or (by <= yc < ay):
                    xs.append(ax + (yc - ay) / (by - ay) * (bx - ax))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                for xx in range(int(math.ceil(xs[i])), int(math.floor(xs[i + 1])) + 1):
                    self.set(xx, yy, color)

    def line(self, x0, y0, x1, y1, color, t=1):
        dx, dy = x1 - x0, y1 - y0
        steps = int(max(abs(dx), abs(dy))) + 1
        for s in range(steps + 1):
            x = x0 + dx * s / steps
            y = y0 + dy * s / steps
            for oy in range(t):
                for ox in range(t):
                    self.set(int(x) + ox, int(y) + oy, color)


# ------------------------------------------------------------------- png ---
def write_png(canvas, path):
    w, h = canvas.w, canvas.h
    raw = bytearray()
    prev = bytearray(w * 3)
    for y in range(h):
        row = canvas.buf[y * w * 3:(y + 1) * w * 3]
        best = None
        for f in (0, 1, 2):
            if f == 0:
                enc = bytearray(row)
            elif f == 1:
                enc = bytearray(len(row))
                for i in range(len(row)):
                    left = row[i - 3] if i >= 3 else 0
                    enc[i] = (row[i] - left) & 0xFF
            else:
                enc = bytearray(len(row))
                for i in range(len(row)):
                    enc[i] = (row[i] - prev[i]) & 0xFF
            score = sum(abs(b if b < 128 else b - 256) for b in enc)
            if best is None or score < best[0]:
                best = (score, f, enc)
        raw.append(best[1])
        raw.extend(best[2])
        prev = bytearray(row)
    comp = zlib.compress(bytes(raw), 9)

    def chunk(typ, data):
        c = struct.pack(">I", len(data)) + typ + data
        return c + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", comp)
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ------------------------------------------------------------------ text ---
SERIF = None
SERIF_B = None
SANS = None
SANS_B = None


def load_fonts():
    global SERIF, SERIF_B, SANS, SANS_B
    fd = "/usr/share/fonts/truetype/dejavu"
    SERIF = Font(os.path.join(fd, "DejaVuSerif.ttf"))
    SERIF_B = Font(os.path.join(fd, "DejaVuSerif-Bold.ttf"))
    SANS = Font(os.path.join(fd, "DejaVuSans.ttf"))
    SANS_B = Font(os.path.join(fd, "DejaVuSans-Bold.ttf"))


def wrap(font, text, size, maxw, tracking=0.0):
    words = text.split(" ")
    lines = []
    cur = ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if font.text_width(trial, size, tracking) <= maxw or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    return lines


def draw_text(canvas, font, x, y, text, size, color, maxw=None, lh=None, tracking=0.0, shear=0.0):
    """Draw (possibly wrapped) text, top-left at (x, y). Returns bottom y."""
    lh = lh or int(size * 1.28)
    lines = wrap(font, text, size, maxw, tracking) if maxw else [text]
    yy = y
    for ln in lines:
        font.draw(canvas, x, yy + size, ln, size, color, tracking, shear)
        yy += lh
    return yy

# ------------------------------------------------------------- palette -----
PAPER = (250, 246, 238)
INK = (26, 26, 34)
RED = (176, 30, 36)
NAVY = (20, 33, 61)
MUTED = (107, 101, 88)
LINE = (216, 207, 192)
CARD = (255, 255, 255)
SKY_D = (38, 48, 74)
SKY_L = (214, 226, 238)

# ---------------------------------------------------------------- scenes ---
def sky(c, x, y, w, h, top, bot):
    n = max(1, h)
    for i in range(n):
        t = i / n
        col = tuple(int(top[k] + (bot[k] - top[k]) * t) for k in range(3))
        c.hline(x, y + i, w, col)


def scene_kyiv(c, x, y, w, h):
    sky(c, x, y, w, h, (24, 30, 58), (74, 78, 110))
    c.disc(x + w * 0.82, y + h * 0.22, 9, (232, 226, 200))
    # skyline
    for bx, bw, bh in ((0.02, 0.16, 0.42), (0.20, 0.13, 0.55), (0.36, 0.18, 0.38),
                       (0.57, 0.14, 0.50), (0.74, 0.12, 0.34), (0.88, 0.11, 0.44)):
        c.rect(x + w * bx, y + h - h * bh, w * bw, h * bh, (16, 18, 34))
    # damaged mall: broken roof + smoke
    mx, mw = x + w * 0.36, w * 0.26
    c.rect(mx, y + h * 0.62, mw, h * 0.38, (52, 44, 40))
    c.poly([(mx, y + h * 0.62), (mx + mw * 0.5, y + h * 0.50), (mx + mw, y + h * 0.62)], (30, 26, 24))
    c.poly([(mx + mw * 0.30, y + h * 0.55), (mx + mw * 0.45, y + h * 0.44), (mx + mw * 0.60, y + h * 0.55)], (176, 30, 36))
    for i, (sx, sy, sr) in enumerate(((0.44, 0.42, 7), (0.48, 0.30, 9), (0.52, 0.18, 11), (0.47, 0.08, 8))):
        c.disc(x + w * sx, y + h * sy, sr, (150, 148, 146))
    # candles row
    for i in range(5):
        cx = x + w * (0.08 + i * 0.05)
        c.rect(cx, y + h * 0.88, 3, 8, (240, 236, 220))
        c.disc(cx + 1, y + h * 0.85, 2, (255, 180, 60))


def scene_hormuz(c, x, y, w, h):
    sky(c, x, y, w, h, (250, 200, 120), (214, 120, 60))
    c.disc(x + w * 0.78, y + h * 0.30, 16, (255, 236, 180))
    # sea
    c.rect(x, y + h * 0.62, w, h * 0.38, (24, 68, 104))
    for i in range(4):
        c.hline(x + w * (0.05 + i * 0.22), y + h * (0.70 + 0.07 * (i % 2)), w * 0.16, (120, 170, 205))
    # tanker
    tx, tw = x + w * 0.06, w * 0.42
    c.rect(tx, y + h * 0.52, tw, h * 0.14, (30, 30, 34))
    c.rect(tx + tw * 0.08, y + h * 0.40, tw * 0.12, h * 0.12, (30, 30, 34))
    c.rect(tx + tw * 0.55, y + h * 0.44, tw * 0.10, h * 0.08, (30, 30, 34))
    # explosion burst
    ex, ey = x + w * 0.62, y + h * 0.42
    for r, col in ((16, (255, 120, 40)), (10, (255, 190, 60)), (5, (255, 240, 160))):
        c.disc(ex, ey, r, col)
    # jet silhouette
    jx, jy = x + w * 0.55, y + h * 0.16
    c.poly([(jx, jy), (jx + 34, jy + 6), (jx + 8, jy + 8), (jx + 2, jy + 16), (jx - 2, jy + 6)], (20, 20, 26))
    c.poly([(jx + 6, jy + 6), (jx + 16, jy - 8), (jx + 20, jy + 6)], (20, 20, 26))
    # drone boat
    bx = x + w * 0.80
    c.rect(bx, y + h * 0.72, 26, 6, (200, 200, 200))
    c.rect(bx + 8, y + h * 0.66, 10, 6, (220, 220, 220))


def scene_papua(c, x, y, w, h):
    sky(c, x, y, w, h, (120, 90, 70), (210, 170, 120))
    # mountains
    c.poly([(x, y + h), (x + w * 0.25, y + h * 0.30), (x + w * 0.5, y + h), ], (70, 90, 70))
    c.poly([(x + w * 0.4, y + h), (x + w * 0.68, y + h * 0.22), (x + w * 0.95, y + h)], (58, 78, 60))
    # town + smoke
    for bx, bw, bh in ((0.05, 0.12, 0.30), (0.20, 0.10, 0.38), (0.33, 0.13, 0.26), (0.62, 0.12, 0.34), (0.78, 0.14, 0.28)):
        c.rect(x + w * bx, y + h - h * bh, w * bw, h * bh, (40, 32, 28))
    for sx, sy, sr in ((0.24, 0.42, 8), (0.28, 0.28, 10), (0.33, 0.16, 9), (0.70, 0.40, 8), (0.74, 0.26, 9)):
        c.disc(x + w * sx, y + h * sy, sr, (140, 135, 128))
    c.disc(x + w * 0.50, y + h * 0.55, 4, (255, 140, 40))
    c.disc(x + w * 0.56, y + h * 0.62, 3, (255, 180, 60))


def scene_jobs(c, x, y, w, h):
    c.rect(x, y, w, h, (238, 240, 244))
    # axes
    c.hline(x + 8, y + h - 12, w - 16, (120, 120, 125))
    c.vline(x + 8, y + 8, h - 20, (120, 120, 125))
    # bars: Sep +3k, Oct +144k, Nov -6k (scale: 144k -> 0.62h)
    base = y + h - 12
    vals = [(0.10, 3, (90, 120, 160)), (0.42, 144, (40, 90, 150)), (0.74, -6, (176, 30, 36))]
    for fx, v, col in vals:
        bh = max(2, abs(v) / 144 * h * 0.42)
        bx = x + w * fx
        if v >= 0:
            c.rect(bx, base - bh, w * 0.20, bh, col)
        else:
            c.rect(bx, base, w * 0.20, bh, col)
    SANS_B.draw(c, x + w * 0.10, base + 11, "+3k", 8, (40, 90, 150))
    SANS_B.draw(c, x + w * 0.44, base - h * 0.42 - 2, "+144k", 8, (40, 90, 150))
    SANS_B.draw(c, x + w * 0.74, base + 11, "-6k", 8, RED)


def scene_kospi(c, x, y, w, h):
    c.rect(x, y, w, h, (238, 240, 244))
    c.hline(x + 8, y + h - 12, w - 16, (120, 120, 125))
    c.vline(x + 8, y + 8, h - 20, (120, 120, 125))
    pts = [(0.08, 0.18), (0.22, 0.14), (0.36, 0.22), (0.50, 0.30), (0.62, 0.26),
           (0.72, 0.52), (0.82, 0.68), (0.92, 0.82)]
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        c.line(x + w * ax, y + h * ay, x + w * bx, y + h * by, RED, 2)
    ex, ey = pts[-1]
    c.disc(x + w * ex, y + h * ey, 4, RED)
    SANS_B.draw(c, x + w * 0.30, y + h * 0.08, "-5.01%", 13, RED)


def scene_rbi(c, x, y, w, h):
    sky(c, x, y, w, h, (214, 226, 238), (240, 238, 228))
    # bank building
    bx, bw = x + w * 0.18, w * 0.64
    c.rect(bx, y + h * 0.30, bw, h * 0.70, (60, 70, 96))
    c.poly([(bx - 8, y + h * 0.30), (bx + bw / 2, y + h * 0.08), (bx + bw + 8, y + h * 0.30)], (40, 48, 72))
    for i in range(4):
        cx = bx + bw * (0.12 + i * 0.24)
        c.rect(cx, y + h * 0.38, 6, h * 0.52, (220, 222, 226))
    c.rect(bx + bw * 0.42, y + h * 0.72, bw * 0.16, h * 0.18, (30, 34, 50))
    SERIF_B.draw(c, x + w * 0.05, y + h * 0.22, "6.00%", 13, NAVY)


def scene_yoon(c, x, y, w, h):
    sky(c, x, y, w, h, (226, 222, 210), (240, 238, 230))
    # courthouse columns
    c.rect(x + w * 0.10, y + h * 0.55, w * 0.80, h * 0.45, (96, 92, 84))
    c.poly([(x + w * 0.06, y + h * 0.55), (x + w * 0.5, y + h * 0.28), (x + w * 0.94, y + h * 0.55)], (70, 66, 60))
    for i in range(4):
        cx = x + w * (0.16 + i * 0.20)
        c.rect(cx, y + h * 0.58, 7, h * 0.34, (225, 222, 212))
    # scales of justice
    sx, sy = x + w * 0.50, y + h * 0.30
    c.vline(sx, sy - 6, 14, (40, 40, 44), 2)
    c.hline(sx - 14, sy - 6, 28, (40, 40, 44), 2)
    c.line(sx - 14, sy - 6, sx - 18, sy + 4, (40, 40, 44))
    c.line(sx + 14, sy - 6, sx + 18, sy + 4, (40, 40, 44))
    c.poly([(sx - 24, sy + 4), (sx - 12, sy + 4), (sx - 18, sy + 12)], (176, 30, 36))
    c.poly([(sx + 12, sy + 4), (sx + 24, sy + 4), (sx + 18, sy + 12)], (176, 30, 36))


def scene_bolton(c, x, y, w, h):
    c.rect(x, y, w, h, (232, 228, 218))
    # folder with papers
    fx, fy, fw, fh = x + w * 0.14, y + h * 0.14, w * 0.72, h * 0.72
    c.rect(fx, fy, fw, fh, (255, 252, 244))
    c.rect_outline(fx, fy, fw, fh, (120, 110, 95))
    for i in range(4):
        c.hline(fx + 8, fy + 12 + i * 10, fw - 16, (150, 145, 135))
    c.rect(fx + fw * 0.50, fy + fh * 0.55, fw * 0.46, 14, RED)
    SANS_B.draw(c, fx + fw * 0.52, fy + fh * 0.55 + 11, "CLASSIFIED", 7.5, (255, 255, 255))
    # gavel
    c.line(fx + fw * 0.05, fy + fh * 0.85, fx + fw * 0.45, fy + fh * 0.72, (60, 50, 40), 3)


def scene_italy(c, x, y, w, h):
    sky(c, x, y, w, h, (200, 214, 228), (238, 236, 226))
    # train
    tx, ty = x + w * 0.06, y + h * 0.42
    c.rect(tx, ty, w * 0.62, h * 0.34, (176, 30, 36))
    c.rect(tx + w * 0.62, ty + h * 0.08, w * 0.16, h * 0.26, (140, 24, 30))
    for i in range(3):
        c.rect(tx + 8 + i * w * 0.18, ty + 6, w * 0.10, h * 0.14, (220, 230, 238))
    c.hline(x, y + h * 0.82, w, (60, 60, 64), 3)
    # picket signs
    for i, sx in enumerate((0.82, 0.90)):
        c.vline(x + w * sx, y + h * 0.30, h * 0.55, (50, 50, 54), 2)
        c.rect(x + w * sx - 12, y + h * 0.30, 26, 12, (255, 255, 255))
        c.rect_outline(x + w * sx - 12, y + h * 0.30, 26, 12, (50, 50, 54))
    c.disc(x + w * 0.86, y + h * 0.62, 4, (40, 40, 44))


def scene_sydney(c, x, y, w, h):
    sky(c, x, y, w, h, (255, 190, 90), (255, 220, 150))
    c.disc(x + w * 0.78, y + h * 0.26, 15, (255, 140, 30))
    # skyline + opera house sails
    c.rect(x + w * 0.05, y + h * 0.62, w * 0.10, h * 0.38, (90, 80, 70))
    c.rect(x + w * 0.18, y + h * 0.52, w * 0.08, h * 0.48, (100, 88, 76))
    c.poly([(x + w * 0.30, y + h), (x + w * 0.36, y + h * 0.55), (x + w * 0.44, y + h)], (240, 238, 230))
    c.poly([(x + w * 0.42, y + h), (x + w * 0.50, y + h * 0.48), (x + w * 0.58, y + h)], (225, 222, 212))
    c.rect(x + w * 0.62, y + h * 0.66, w * 0.10, h * 0.34, (90, 80, 70))
    # thermometer
    tx = x + w * 0.88
    c.rect(tx, y + h * 0.45, 6, h * 0.42, (255, 255, 255))
    c.rect_outline(tx, y + h * 0.45, 6, h * 0.42, (120, 60, 40))
    c.rect(tx + 1, y + h * 0.60, 4, h * 0.27, RED)
    c.disc(tx + 3, y + h * 0.88, 6, RED)


def scene_volcano(c, x, y, w, h):
    sky(c, x, y, w, h, (120, 130, 150), (210, 205, 195))
    # cone
    c.poly([(x + w * 0.05, y + h), (x + w * 0.42, y + h * 0.42), (x + w * 0.58, y + h * 0.42), (x + w * 0.95, y + h)], (70, 66, 62))
    c.poly([(x + w * 0.42, y + h * 0.42), (x + w * 0.50, y + h * 0.30), (x + w * 0.58, y + h * 0.42)], (240, 235, 225))
    # ash column
    for i, (ax, ay, ar) in enumerate(((0.50, 0.28, 10), (0.53, 0.18, 13), (0.47, 0.10, 11), (0.55, 0.04, 8))):
        c.disc(x + w * ax, y + h * ay, ar, (150, 146, 140))
    c.disc(x + w * 0.50, y + h * 0.30, 5, (255, 120, 40))
    # lava streak
    c.line(x + w * 0.50, y + h * 0.44, x + w * 0.44, y + h * 0.75, (255, 110, 30), 2)


def scene_tunisia(c, x, y, w, h):
    sky(c, x, y, w, h, (90, 120, 160), (170, 195, 220))
    c.rect(x, y + h * 0.55, w, h * 0.45, (24, 68, 104))
    for i in range(3):
        c.hline(x + w * (0.05 + i * 0.30), y + h * (0.62 + 0.10 * (i % 2)), w * 0.20, (120, 170, 205))
    # small boat, listing
    bx, by = x + w * 0.38, y + h * 0.52
    c.poly([(bx, by), (bx + w * 0.30, by - 6), (bx + w * 0.24, by + 8), (bx + w * 0.06, by + 8)], (90, 60, 40))
    c.vline(bx + w * 0.16, by - 22, 22, (60, 50, 40), 2)
    c.poly([(bx + w * 0.16, by - 22), (bx + w * 0.16, by - 4), (bx + w * 0.28, by - 4)], (230, 225, 210))
    # life ring
    c.disc(x + w * 0.82, y + h * 0.70, 8, (255, 120, 40))
    c.disc(x + w * 0.82, y + h * 0.70, 4, (24, 68, 104))


def scene_kim(c, x, y, w, h):
    sky(c, x, y, w, h, (40, 60, 100), (120, 140, 175))
    # train crossing a bridge
    c.hline(x, y + h * 0.72, w, (50, 50, 56), 3)
    for i in range(5):
        c.vline(x + w * (0.08 + i * 0.20), y + h * 0.72, h * 0.22, (50, 50, 56), 2)
    tx, ty = x + w * 0.10, y + h * 0.46
    c.rect(tx, ty, w * 0.72, h * 0.24, (30, 80, 50))
    for i in range(4):
        c.rect(tx + 6 + i * w * 0.17, ty + 5, w * 0.10, h * 0.10, (220, 230, 238))
    # two flags
    for fx, col in ((0.14, (200, 40, 40)), (0.30, (220, 60, 50))):
        c.vline(x + w * fx, y + h * 0.14, h * 0.32, (40, 40, 44), 2)
        c.poly([(x + w * fx, y + h * 0.14), (x + w * (fx + 0.10), y + h * 0.19), (x + w * fx, y + h * 0.24)], col)


SCENES = {1: scene_kyiv, 2: scene_hormuz, 3: scene_papua, 4: scene_jobs,
          5: scene_kospi, 6: scene_rbi, 7: scene_yoon, 8: scene_bolton,
          9: scene_italy, 10: scene_sydney, 11: scene_volcano,
          12: scene_tunisia, 13: scene_kim}

# ------------------------------------------------------------------ data ---
# (num, region, theme, title, body, source, badge, why-it-matters or None)
CARDS = [
    (1, "KYIV · UKRAINE", "A City Falls Silent for 13 Dead",
     "Kyiv holds a day of mourning for 13 people killed in two days of Russian strikes. A drone hit the Oasis mall on 3 Dec, killing four shoppers.",
     "BBC · Kyiv Independent", "CONFIRMED",
     "Daytime strikes on a capital's shops and opera district put civilians at the centre of the war's third winter."),
    (2, "STRAIT OF HORMUZ", "US Jet Down Near the Strait",
     "A US F-16 went down near the Strait of Hormuz; the pilot was pulled from the sea by an uncrewed drone boat. US officials say a missile likely downed it.",
     "Reuters · CBS", "REPORTED",
     "The strait carries a fifth of the world's oil and gas; a downed jet and mined tankers put the chokepoint on edge."),
    (3, "PAPUA · INDONESIA", "62 Dead as Papua Unrest Spreads",
     "Police say at least 62 people died in two days of riots across Papua after independence-anniversary rallies, most in Wamena. 69 hurt, 11,000 displaced.",
     "AFP · Guardian", "CONFIRMED",
     "The deadliest unrest in Papua's long conflict in years — and every figure so far comes from the police alone."),
    (4, "WASHINGTON · JOBS", "America Loses 6,000 Jobs",
     "November payrolls fell 6,000 vs +90,000 expected; Sep–Oct cut by 78,000.",
     "BLS", "OFFICIAL", None),
    (5, "SEOUL · MARKETS", "The AI Sell-off Hits Seoul",
     "KOSPI plunged 5.01% as OpenAI's revenue missed its target; Samsung −6.1%.",
     "Korea JoongAng Daily", "CONFIRMED", None),
    (6, "MUMBAI · RATES", "India Hikes to 6.00%",
     "RBI raised its repo rate by 50 points to 6.00%, twice the expected move.",
     "RBI", "OFFICIAL", None),
    (7, "SEOUL · COURTS", "Yoon's Sentence Cut to 23 Years",
     "Seoul's appeals court cut ex-president Yoon's term from 30 to 23 years.",
     "Reuters", "CONFIRMED", None),
    (8, "MARYLAND · COURTS", "Bolton Gets Six Months",
     "John Bolton, 78, was jailed for six months for keeping classified notes.",
     "AP", "CONFIRMED", None),
    (9, "ROME · LABOUR", "Italy Stops for a Day",
     "A 24-hour general strike halted trains, flights and schools over pay.",
     "US Embassy · ANSA", "CONFIRMED", None),
    (10, "SYDNEY · WEATHER", "Sydney Swelters Past 41°C",
     "Sydney Airport hit 41.1°C as a heatwave gripped most mainland states.",
     "BoM · Guardian", "CONFIRMED", None),
    (11, "KAMCHATKA · RUSSIA", "A Volcano Blows 10 km High",
     "Shiveluch erupted, throwing ash 10 km high; aviation alerts went to red.",
     "KVERT · Tokyo VAAC", "OFFICIAL", None),
    (12, "TUNISIA · MIGRATION", "23 Dead Off Tunisia's Coast",
     "23 migrants, four of them children, died as their boat sank off Chebba.",
     "Reuters · AFP", "CONFIRMED", None),
    (13, "PYONGYANG", "Kim Comes Home From Beijing",
     "Kim Jong Un came home at dawn after a three-day state visit to China.",
     "KCNA · AFP", "CONFIRMED", None),
]

BRIEFS = [
    (14, "Gaza floods drown a boy, displace thousands", "BBC"),
    (15, "Billionaires' wealth hits a record near $20tn", "UBS · BBC"),
    (16, "Canada will miss its climate targets, Carney admits", "BBC"),
    (17, "Duterte trial, Day 5: second witness testifies", "ABS-CBN"),
    (18, "Botswana probes deaths of 40+ elephants", "BBC"),
    (19, "260+ animals die in California ranch floods", "Guardian"),
    (20, "Woolworths misled shoppers with fake discounts", "BBC"),
    (21, "China moves to regulate human–robot relations", "BBC"),
    (22, "Vizhinjam port passes 2.5m TEUs in two years", "India Seatrade"),
    (23, "F1 finale practice begins in Abu Dhabi", "BBC"),
    (24, "New York City to ban fast e-bikes", "BBC"),
    (25, "Trump has issued 63 pardons, White House says", "Al Jazeera"),
    (26, "Ex-NASA worker stole a moon rover wheel", "BBC"),
    (27, "Warren: Huang lied to Congress", "TechCrunch"),
    (28, "T. Rowe Price raises $880m for startups", "TechCrunch"),
    (29, "World's largest wildlife crossing opens", "BBC"),
    (30, "Trumps light the National Christmas Tree", "BBC"),
    (31, "NBA Cup quarterfinals tip off", "Guardian"),
    (32, "Charles and Elba team up for charity film", "BBC"),
    (33, "Russell Brand appeals convictions", "BBC"),
    (34, "Swift on why no wedding dress photos", "BBC"),
    (35, "Fender and Dean: Radio 1 song of the year", "BBC"),
    (36, "England flu hospitalisations at record", "Guardian"),
    (37, "Premier League: 10 things to watch", "Guardian"),
    (38, "Mercosur summit meets; EU trade up 18%", "EU Commission"),
    (39, "Can Ghana turn commodities into wealth?", "Al Jazeera"),
]

TIMELINE = [
    ("OVERNIGHT", "Kyiv falls silent for its dead"),
    ("MORNING", "India lifts rates to 6.00%"),
    ("MIDDAY", "US jobs shock: −6,000"),
    ("AFTERNOON", "KOSPI plunges 5% on AI fears"),
    ("EVENING", "F-16 down near Hormuz"),
    ("TONIGHT", "Sydney swelters past 41°C"),
]

NUMBERS = [
    ("13", "Kyiv dead mourned"),
    ("62", "killed in Papua unrest"),
    ("−6,000", "US jobs in November"),
    ("−5.01%", "KOSPI in a day"),
    ("6.00%", "India's repo rate"),
    ("41°C", "Sydney's peak heat"),
]

# world map: rough continent polygons in (lon, lat)
CONTINENTS = [
    [(-168, 66), (-140, 70), (-125, 72), (-110, 73), (-95, 80), (-80, 73), (-65, 60), (-55, 47), (-70, 42), (-75, 35), (-80, 26), (-90, 21), (-97, 16), (-105, 20), (-115, 28), (-125, 40), (-125, 49), (-140, 60), (-155, 58), (-165, 60)],
    [(-80, 10), (-72, 12), (-60, 8), (-50, 0), (-35, -8), (-40, -20), (-48, -28), (-58, -38), (-65, -45), (-70, -55), (-75, -40), (-80, -20), (-80, -5)],
    [(-17, 15), (-10, 31), (0, 36), (10, 37), (20, 32), (32, 31), (35, 28), (43, 12), (48, 11), (40, 0), (40, -15), (35, -25), (28, -33), (18, -35), (12, -18), (9, 4), (-8, 5), (-15, 12)],
    [(-10, 36), (-9, 43), (-2, 48), (0, 51), (5, 53), (8, 57), (10, 59), (18, 56), (21, 55), (24, 59), (28, 60), (30, 62), (32, 70), (40, 68), (44, 66), (40, 60), (35, 55), (30, 50), (28, 45), (23, 40), (19, 42), (12, 44), (3, 43), (-2, 37)],
    [(40, 68), (55, 72), (70, 73), (90, 75), (110, 76), (130, 72), (150, 70), (160, 65), (162, 60), (158, 52), (142, 50), (140, 40), (130, 35), (127, 33), (122, 30), (120, 25), (110, 20), (105, 10), (100, 8), (95, 15), (90, 22), (85, 20), (80, 15), (77, 8), (73, 20), (66, 25), (60, 25), (55, 26), (50, 29), (48, 30), (44, 29), (42, 38), (40, 45), (40, 55), (45, 60), (42, 66)],
    [(113, -22), (114, -30), (115, -35), (124, -33), (130, -32), (137, -35), (140, -38), (147, -39), (150, -37), (153, -27), (146, -19), (142, -11), (135, -12), (132, -11), (126, -14), (122, -17), (114, -20)],
    [(95, 5), (105, 0), (115, -5), (125, -8), (135, -5), (140, -8), (130, -2), (120, 2), (110, 5)],
    [(131, -1), (138, -4), (141, -8), (147, -9), (146, -6), (140, -3), (135, -2)],
    [(-5, 50), (-3, 53), (-1, 57), (1, 52), (0, 50)],
    [(130, 31), (132, 33), (135, 34), (138, 36), (140, 39), (141, 42), (143, 44), (140, 45), (138, 40), (135, 36), (132, 33)],
]

PINS = {1: (30.5, 50.4), 2: (56.5, 26.5), 3: (141, -4), 4: (-77, 38.9),
        5: (127, 37.5), 6: (72.8, 19.1), 7: (127, 37.5), 8: (-76.9, 39.0),
        9: (12.5, 41.9), 10: (151.2, -33.9), 11: (161.4, 56.7),
        12: (11, 35.5), 13: (125.8, 39)}
PIN_OFF = {5: (-10, 9), 7: (9, -9), 8: (-11, 9)}

DATE_CHECK = ("NOT 4 DECEMBER — READ HONESTLY: The Kyiv mall strike was 3 Dec (four killed "
              "there); 13 is the toll for 2–3 Dec, mourned on 4 Dec. The Sarov blast was the "
              "evening of 3 Dec, reported 4 Dec — five killed, no radiation. Iran's "
              "tanker-mining claim dates to Thursday night and is unverified; the F-16 "
              "shoot-down is likely, not confirmed.")
HOW_SURE = ("OFFICIAL — a government, court or central bank said it.  CONFIRMED — two or "
            "more major outlets agree.  REPORTED — one agency or source.  CLAIM — asserted, "
            "not verified.")

# ---------------------------------------------------------------- layout ----
def fit_lines(font, text, size, maxw, max_lines, min_size=8.5, lh_factor=1.28):
    """Wrap text, shrinking the font until it fits max_lines. Returns (lines, size)."""
    s = size
    while s > min_size:
        lines = wrap(font, text, s, maxw)
        if len(lines) <= max_lines:
            return lines, s
        s -= 0.5
    return wrap(font, text, s, maxw)[:max_lines], s


def badge_color(badge):
    return {"OFFICIAL": (20, 90, 50), "CONFIRMED": (20, 60, 130),
            "REPORTED": (150, 100, 10), "CLAIM": (176, 30, 36)}[badge]


def draw_card(c, x, y, w, h, num, region, title, body, source, badge, why, big):
    c.rect(x, y, w, h, CARD)
    c.rect_outline(x, y, w, h, (200, 192, 176))
    scene_h = 60 if big else 44
    SCENES[num](c, x + 1, y + 1, w - 2, scene_h)
    # number badge
    bx, by = x + 14, y + 14
    c.disc(bx, by, 11, RED)
    SANS_B.draw(c, bx - (4 if num < 10 else 7), by + 4, str(num), 11, (255, 255, 255))
    # kicker
    ky = y + scene_h + 1
    c.rect(x + 1, ky, w - 2, 15, RED)
    SANS_B.draw(c, x + 7, ky + 11, region, 8.5, (255, 255, 255))
    # badge at right of kicker
    bw = SANS_B.text_width(badge, 8.5)
    SANS_B.draw(c, x + w - 7 - bw, ky + 11, badge, 8.5, (255, 235, 200))
    ty = ky + 15 + 5
    tsize = 15 if big else 12.5
    tlines, tsize = fit_lines(SERIF_B, title, tsize, w - 14, 2)
    for ln in tlines:
        SERIF_B.draw(c, x + 7, ty + tsize, ln, tsize, INK)
        ty += int(tsize * 1.22)
    byy = ty + 1
    bsize = 10.5 if big else 9.5
    max_bl = 3 if big else 2
    blines, bsize = fit_lines(SANS, body, bsize, w - 14, max_bl)
    for ln in blines:
        SANS.draw(c, x + 7, byy + bsize, ln, bsize, (50, 48, 44))
        byy += int(bsize * 1.3)
    if why and big:
        wlines, wsize = fit_lines(SERIF, "WHY IT MATTERS: " + why, 10.5, w - 14, 2)
        wy = byy + 2
        for ln in wlines:
            SERIF.draw(c, x + 7, wy + wsize, ln, wsize, (140, 20, 26), shear=0.12)
            wy += int(wsize * 1.28)
        byy = wy
    # source line at bottom
    SANS.draw(c, x + 7, y + h - 6, "— " + source, 8.5, MUTED)
    return y + h


def draw_map(c, x, y, w, h):
    c.rect(x, y, w, h, (228, 236, 242))
    c.rect_outline(x, y, w, h, (200, 192, 176))
    SANS_B.draw(c, x + 8, y + 13, "WHERE IT HAPPENED", 9.5, NAVY)
    mx, my, mw, mh = x + 6, y + 20, w - 12, h - 26
    lon0, lon1, lat0, lat1 = -170, 190, -60, 85

    def proj(lon, lat):
        px = mx + (lon - lon0) / (lon1 - lon0) * mw
        py = my + (lat1 - lat) / (lat1 - lat0) * mh
        return px, py

    for cont in CONTINENTS:
        pts = [proj(lo, la) for (lo, la) in cont]
        c.poly(pts, (168, 178, 160))
    # graticule
    for lat in (-30, 0, 30, 60):
        _, py = proj(0, lat)
        c.hline(mx, py, mw, (200, 208, 216))
    for n, (lon, lat) in PINS.items():
        px, py = proj(lon, lat)
        ox, oy = PIN_OFF.get(n, (0, 0))
        px += ox
        py += oy
        c.disc(px, py, 8, RED)
        c.disc(px, py, 8, RED)
        SANS_B.draw(c, px - (3 if n < 10 else 6), py + 3.5, str(n), 8.5, (255, 255, 255))


def build():
    load_fonts()
    c = Canvas(W, H, PAPER)
    M = 28
    # top rule
    c.rect(0, 0, W, 6, RED)
    # eyebrow
    SANS_B.draw(c, M, 26, "FRIDAY  ·  4 DECEMBER 2026", 13, RED, tracking=1.0)
    right = "39 STORIES  ·  11 REGIONS  ·  6 CONTINENTS"
    SANS_B.draw(c, W - M - SANS_B.text_width(right, 12, tracking=0.5), 26, right, 12, INK, tracking=0.5)
    # headline
    SERIF_B.draw(c, M, 70, "Kyiv Mourns, a Jet Falls, Markets Plunge", 40, INK)
    c.hline(M, 80, W - 2 * M, INK, 2)
    # lede
    lede = ("A day of mourning in Kyiv, a US jet down near the Strait of Hormuz, 62 dead in Papua — "
            "and a jobs shock and an AI sell-off that rattled markets from Seoul to Sydney.")
    draw_text(c, SERIF, M, 86, lede, 15.5, (150, 20, 26), maxw=W - 2 * M, lh=19, shear=0.14)
    # timeline strip
    ty = 128
    c.rect(M, ty, W - 2 * M, 26, NAVY)
    seg_w = (W - 2 * M) / 6
    for i, (lab, txt) in enumerate(TIMELINE):
        sx = M + i * seg_w
        if i:
            c.vline(sx, ty + 4, 18, (120, 130, 160))
        SANS_B.draw(c, sx + 8, ty + 10, lab, 8, (255, 210, 120))
        SANS.draw(c, sx + 8, ty + 21, txt, 9.5, (255, 255, 255))
    # numbers strip
    ny = 160
    cell_w = (W - 2 * M) / 6
    for i, (num, lab) in enumerate(NUMBERS):
        cx = M + i * cell_w
        if i:
            c.vline(cx, ny + 4, 44, LINE)
        SERIF_B.draw(c, cx + 8, ny + 24, num, 22, RED)
        nlines = wrap(SANS, lab, 9, cell_w - 16)
        ly = ny + 30
        for ln in nlines[:2]:
            SANS.draw(c, cx + 8, ly + 9, ln, 9, (70, 66, 58))
            ly += 10
    c.hline(M, ny + 52, W - 2 * M, INK, 1)
    # cards
    cy = 216
    big_h, small_h = 200, 138
    bw = (W - 2 * M - 16) / 3
    for i, card in enumerate(CARDS[:3]):
        draw_card(c, M + i * (bw + 8), cy, bw, big_h, *card, big=True)
    cy += big_h + 6
    sw = (W - 2 * M - 24) / 5
    for i, card in enumerate(CARDS[3:8]):
        draw_card(c, M + i * (sw + 6), cy, sw, small_h, *card, big=False)
    cy += small_h + 6
    for i, card in enumerate(CARDS[8:13]):
        draw_card(c, M + i * (sw + 6), cy, sw, small_h, *card, big=False)
    cy += small_h + 8
    # map + AND ALSO
    map_h = 224
    draw_map(c, M, cy, 340, map_h)
    ax = M + 340 + 12
    aw = W - M - ax
    SANS_B.draw(c, ax, cy + 13, "AND ALSO", 11, RED, tracking=1.0)
    c.hline(ax, cy + 18, aw, RED, 1)
    col_w = (aw - 12) / 2
    row_h = (map_h - 24) / 13
    for i, (n, txt, src) in enumerate(BRIEFS):
        col = 0 if i < 13 else 1
        row = i % 13
        bx = ax + col * (col_w + 12)
        by = cy + 24 + row * row_h
        SANS_B.draw(c, bx, by + 10, str(n), 10, RED)
        full = txt + " — " + src
        size = 10
        while SANS.text_width(full, size) > col_w - 20 and size > 8.5:
            size -= 0.5
        SANS.draw(c, bx + 20, by + 10, full, size, INK)
    cy += map_h + 8
    # footer: DATE CHECK + HOW SURE
    fh = 58
    c.rect(M, cy, 600, fh, (255, 252, 240))
    c.rect_outline(M, cy, 600, fh, RED, 1)
    SANS_B.draw(c, M + 8, cy + 13, "DATE CHECK", 9.5, RED)
    draw_text(c, SANS, M + 8, cy + 17, DATE_CHECK, 9.5, INK, maxw=584, lh=12)
    hx = M + 600 + 12
    hw = W - M - hx
    c.rect(hx, cy, hw, fh, (255, 252, 240))
    c.rect_outline(hx, cy, hw, fh, (200, 192, 176), 1)
    SANS_B.draw(c, hx + 8, cy + 13, "HOW SURE", 9.5, NAVY)
    draw_text(c, SANS, hx + 8, cy + 17, HOW_SURE, 9.5, INK, maxw=hw - 16, lh=12)
    cy += fh + 8
    # bottom note
    note = "Scenes are hand-drawn illustrations, not photographs.  Every story names its source; figures are as reported on 4 December 2026."
    nw = SANS.text_width(note, 9.5)
    SANS.draw(c, (W - nw) / 2, cy + 9, note, 9.5, MUTED)
    return c


def main():
    c = build()
    n = write_png(c, os.path.join(BASE, "entry.png"))
    print("entry.png bytes:", n)
    return n


if __name__ == "__main__":
    main()
