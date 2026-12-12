#!/usr/bin/env python3
"""The 3 A.M. Wedding — one image: inside a fridge at 3 a.m., the ketchup
and the mustard are getting married. Cheese officiant, egg guests in carton
pews, bacon-strip carpet, onion rings on a pillow, pea string lights.

Draws with a small pure-stdlib renderer (no Pillow in the grader image)
at 2x and downscales to 1024x1024. Writes /output/entry.png
(or the path given as argv[1] for local runs). Deterministic, no network.

Scene layout (1024x1024 design space, y grows downward):
  couple     groom (ketchup) center x=408, bride (mustard) center x=616,
             both standing on the main shelf at base y=762
  officiant  cheese wedge centered x=512, base y=428, butter-dish podium
             below it reaching y~560, behind/above the couple
  guests     egg-carton pews at x=66..302 (left) and x=722..958 (right),
             egg rows at y=614 and y=700, carton fronts ending at y=762
  carpet     bacon-strip aisle trapezoid from (438,762)-(586,762) at the
             shelf edge widening to (318,980)-(706,980) in the foreground
"""
import math
import os
import struct
import sys
import zlib

# --- tiny pure-stdlib renderer -------------------------------------------
# Planar RGB canvas (one bytearray per channel) so fills and alpha blends
# are bytes-slice assignments / bytes.translate LUTs at C speed. A canvas
# with a single plane is an alpha mask: drawing an RGBA colour stores its
# alpha (replace semantics, like ImageDraw on an RGBA layer), and the mask
# is later blurred and composited over the scene in one pass.

_BYTE = [bytes((i,)) for i in range(256)]
_BLEND_LUTS = {}


def _blend_lut(src, alpha):
    key = (src, alpha)
    lut = _BLEND_LUTS.get(key)
    if lut is None:
        inv = 255 - alpha
        lut = bytes((i * inv + src * alpha + 127) // 255 for i in range(256))
        _BLEND_LUTS[key] = lut
    return lut


class Canvas:
    __slots__ = ("w", "h", "planes")

    def __init__(self, w, h, color):
        self.w = w
        self.h = h
        if isinstance(color, tuple):
            self.planes = [bytearray(_BYTE[c]) * (w * h) for c in color]
        else:
            self.planes = [bytearray(_BYTE[color]) * (w * h)]

    def paint_span(self, y, x0, x1, color):
        if y < 0 or y >= self.h:
            return
        if x0 < 0:
            x0 = 0
        if x1 >= self.w:
            x1 = self.w - 1
        if x1 < x0:
            return
        base = y * self.w
        start, end = base + x0, base + x1 + 1
        n = x1 - x0 + 1
        if len(self.planes) == 1:
            value = color[3] if isinstance(color, tuple) else color
            self.planes[0][start:end] = _BYTE[value] * n
        elif len(color) == 4 and color[3] < 255:
            alpha = color[3]
            if alpha == 0:
                return
            for plane, c in zip(self.planes, color):
                plane[start:end] = plane[start:end].translate(_blend_lut(c, alpha))
        else:
            for plane, c in zip(self.planes, color):
                plane[start:end] = _BYTE[c] * n


def _ellipse_span(x0, y0, x1, y1, y):
    """Inclusive x span of the ellipse inscribed in box [x0,y0,x1,y1] on row y."""
    cy = (y0 + y1 + 1) / 2
    ry = (y1 - y0 + 1) / 2
    dy = (y + 0.5 - cy) / ry
    if dy <= -1 or dy >= 1:
        return None
    cx = (x0 + x1 + 1) / 2
    rx = (x1 - x0 + 1) / 2
    dx = rx * math.sqrt(1 - dy * dy)
    return math.ceil(cx - dx - 0.5), math.floor(cx + dx - 0.5)


def _rounded_span(x0, y0, x1, y1, radius, y):
    py = y + 0.5
    if py < y0 or py > y1 + 1:
        return None
    r = min(radius, (x1 - x0 + 1) / 2, (y1 - y0 + 1) / 2)
    if py < y0 + r:
        dy = py - (y0 + r)
    elif py > y1 + 1 - r:
        dy = py - (y1 + 1 - r)
    else:
        dy = 0
    inset = r - math.sqrt(max(0.0, r * r - dy * dy)) if dy else 0
    return math.ceil(x0 + inset - 0.5), math.floor(x1 + 1 - inset - 0.5)


def paint_ellipse_ring(img, outer, inner, color):
    """Blend the annulus between two ellipse boxes (inner=None: filled)."""
    for y in range(math.floor(outer[1]), math.ceil(outer[3]) + 1):
        span = _ellipse_span(outer[0], outer[1], outer[2], outer[3], y)
        if not span:
            continue
        ispan = _ellipse_span(inner[0], inner[1], inner[2], inner[3], y) if inner else None
        if ispan and ispan[1] >= ispan[0]:
            img.paint_span(y, span[0], ispan[0] - 1, color)
            img.paint_span(y, ispan[1] + 1, span[1], color)
        else:
            img.paint_span(y, span[0], span[1], color)


class Draw:
    """ImageDraw-like API over a Canvas. Incoming coordinates are in the
    2048x2048 supersampled space; scale/ox/oy map them onto a (possibly
    cropped or reduced-resolution) canvas, e.g. an alpha mask."""

    def __init__(self, canvas, scale=1.0, ox=0.0, oy=0.0):
        self.canvas = canvas
        self.scale = scale
        self.ox = ox
        self.oy = oy

    def _box(self, b):
        s = self.scale
        return [(b[0] - self.ox) * s, (b[1] - self.oy) * s,
                (b[2] - self.ox) * s, (b[3] - self.oy) * s]

    def _pts(self, pts):
        s = self.scale
        return [((x - self.ox) * s, (y - self.oy) * s) for x, y in pts]

    def _len(self, v):
        return v * self.scale

    def _outline(self, outer_fn, inner_fn, y_range, color):
        for y in y_range:
            outer = outer_fn(y)
            if not outer:
                continue
            inner = inner_fn(y)
            if inner and inner[1] >= inner[0]:
                self.canvas.paint_span(y, outer[0], inner[0] - 1, color)
                self.canvas.paint_span(y, inner[1] + 1, outer[1], color)
            else:
                self.canvas.paint_span(y, outer[0], outer[1], color)

    def rectangle(self, b, fill=None, outline=None, width=1):
        x0, y0, x1, y1 = [round(v) for v in self._box(b)]
        if fill is not None:
            for y in range(y0, y1 + 1):
                self.canvas.paint_span(y, x0, x1, fill)
        if outline is not None:
            w = max(1, round(self._len(width)))
            for y in range(y0, y1 + 1):
                if y < y0 + w or y > y1 - w:
                    self.canvas.paint_span(y, x0, x1, outline)
                else:
                    self.canvas.paint_span(y, x0, x0 + w - 1, outline)
                    self.canvas.paint_span(y, x1 - w + 1, x1, outline)

    def _fill_ellipse(self, x0, y0, x1, y1, color):
        for y in range(math.floor(y0), math.ceil(y1) + 1):
            span = _ellipse_span(x0, y0, x1, y1, y)
            if span:
                self.canvas.paint_span(y, span[0], span[1], color)

    def ellipse(self, b, fill=None, outline=None, width=1):
        x0, y0, x1, y1 = self._box(b)
        if fill is not None:
            self._fill_ellipse(x0, y0, x1, y1, fill)
        if outline is not None:
            w = self._len(width)
            self._outline(lambda y: _ellipse_span(x0, y0, x1, y1, y),
                          lambda y: _ellipse_span(x0 + w, y0 + w, x1 - w, y1 - w, y),
                          range(math.floor(y0), math.ceil(y1) + 1), outline)

    def rounded_rectangle(self, b, radius=0, fill=None, outline=None, width=1):
        x0, y0, x1, y1 = self._box(b)
        r = self._len(radius)
        if fill is not None:
            for y in range(math.floor(y0), math.ceil(y1) + 1):
                span = _rounded_span(x0, y0, x1, y1, r, y)
                if span:
                    self.canvas.paint_span(y, span[0], span[1], fill)
        if outline is not None:
            w = self._len(width)
            self._outline(lambda y: _rounded_span(x0, y0, x1, y1, r, y),
                          lambda y: _rounded_span(x0 + w, y0 + w, x1 - w, y1 - w,
                                                  max(0.0, r - w), y),
                          range(math.floor(y0), math.ceil(y1) + 1), outline)

    def _fill_polygon(self, p, color):
        ys = [q[1] for q in p]
        for y in range(math.floor(min(ys)), math.ceil(max(ys)) + 1):
            py = y + 0.5
            xs = []
            for i in range(len(p)):
                xa, ya = p[i]
                xb, yb = p[(i + 1) % len(p)]
                if (ya <= py < yb) or (yb <= py < ya):
                    xs.append(xa + (py - ya) * (xb - xa) / (yb - ya))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                self.canvas.paint_span(y, math.ceil(xs[i] - 0.5),
                                       math.floor(xs[i + 1] - 0.5), color)

    def polygon(self, pts, fill=None, outline=None, width=1):
        p = self._pts(pts)
        if fill is not None:
            self._fill_polygon(p, fill)
        if outline is not None:
            for i in range(len(p)):
                self._thick_line(p[i], p[(i + 1) % len(p)], outline, self._len(width))

    def _thick_line(self, a, b, color, width):
        """Capsule: offset rectangle plus round caps."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        r = width / 2
        if length:
            nx, ny = -dy / length * r, dx / length * r
            self._fill_polygon([(a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny),
                                (b[0] - nx, b[1] - ny), (a[0] - nx, a[1] - ny)], color)
        for cx, cy in (a, b):
            self._fill_ellipse(cx - r, cy - r, cx + r - 1, cy + r - 1, color)

    def line(self, pts, fill=None, width=1, joint=None):
        p = self._pts(pts)
        w = self._len(width)
        for i in range(len(p) - 1):
            self._thick_line(p[i], p[i + 1], fill, w)

    def arc(self, b, start, end, fill=None, width=1):
        x0, y0, x1, y1 = self._box(b)
        r = self._len(width) / 2
        cx, cy = (x0 + x1 + 1) / 2, (y0 + y1 + 1) / 2
        rx, ry = (x1 - x0 + 1) / 2, (y1 - y0 + 1) / 2
        sweep = math.radians(end - start)
        steps = max(2, int(abs(sweep) * max(rx, ry) / max(1.0, r / 2)))
        for i in range(steps + 1):
            ang = math.radians(start) + sweep * i / steps
            px, py = cx + rx * math.cos(ang), cy + ry * math.sin(ang)
            self._fill_ellipse(px - r, py - r, px + r - 1, py + r - 1, fill)


def _blur_line(line, radius):
    n = len(line)
    width = 2 * radius + 1
    out = bytearray(n)
    total = sum(line[:radius + 1])
    for i in range(n):
        out[i] = (total + width // 2) // width
        if i >= radius:
            total -= line[i - radius]
        j = i + radius + 1
        if j < n:
            total += line[j]
    return out


def blur_mask(canvas, radius, passes=3):
    """Three separable box-blur passes ~= gaussian blur with sigma ~ radius.
    Returns the blurred alpha mask as a list of bytearray rows."""
    w, h = canvas.w, canvas.h
    plane = canvas.planes[0]
    rows = [bytearray(plane[y * w:(y + 1) * w]) for y in range(h)]
    for _ in range(passes):
        rows = [_blur_line(row, radius) for row in rows]
        cols = [_blur_line(bytearray(col), radius) for col in zip(*rows)]
        rows = [bytearray(row) for row in zip(*cols)]
    return rows


def composite_mask(img, rows, ox, oy, inv, color, quant=1):
    """Alpha-composite a blurred mask over img; each mask pixel covers an
    inv x inv block of canvas pixels starting at (ox, oy). Runs of equal
    (quantised) alpha blend via one LUT translate per canvas row."""
    for my, row in enumerate(rows):
        x, n = 0, len(row)
        while x < n:
            key = row[x] // quant
            end = x + 1
            while end < n and row[end] // quant == key:
                end += 1
            if key:
                alpha = min(255, key * quant + quant // 2) if quant > 1 else key
                fill = color + (alpha,)
                for dy in range(inv):
                    img.paint_span(oy + my * inv + dy, ox + x * inv,
                                   ox + end * inv - 1, fill)
            x = end


def save_png(img, out):
    """2x box downscale to 1024x1024 and PNG-encode (filter-0 rows)."""
    w, half = img.w, img.w // 2
    raw = bytearray()
    for oy in range(img.h // 2):
        row = bytearray(half * 3)
        y0 = 2 * oy * w
        y1 = y0 + w
        for ch, plane in enumerate(img.planes):
            a = plane[y0:y0 + w]
            b = plane[y1:y1 + w]
            row[ch::3] = bytes((p + q + r + s + 2) // 4
                               for p, q, r, s in zip(a[0::2], a[1::2], b[0::2], b[1::2]))
        raw.append(0)
        raw += row

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", half, img.h // 2, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    with open(out, "wb") as f:
        f.write(png)

S = 2  # supersample factor; design space is 1024x1024
W = H = 1024 * S


def sc(v):
    return v * S


def box(x0, y0, x1, y1):
    return [sc(x0), sc(y0), sc(x1), sc(y1)]


def pts(coords):
    return [(sc(x), sc(y)) for x, y in coords]


# palette
NAVY_TOP = (16, 28, 52)
NAVY_BOT = (7, 13, 28)
WALL = (26, 42, 70)
SHELF = (44, 66, 102)
SHELF_EDGE = (92, 128, 172)
GLOW = (255, 214, 140)
KETCHUP = (214, 40, 40)
KETCHUP_D = (164, 24, 28)
MUSTARD = (242, 168, 32)
MUSTARD_D = (214, 144, 26)
CREAM = (255, 244, 214)
CHEESE = (250, 197, 66)
CHEESE_D = (226, 160, 38)
EGG = (250, 240, 222)
CARTON = (168, 132, 96)
CARTON_D = (138, 104, 72)
BACON = (176, 44, 52)
BACON_FAT = (244, 205, 190)
GREEN = (74, 160, 74)
GREEN_D = (48, 120, 54)
CARROT = (240, 120, 40)
INK = (24, 20, 28)
PINK = (248, 150, 160)
HEART = (244, 90, 120)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def background(img):
    d = Draw(img)
    for y in range(0, 1024, 4):
        d.rectangle(box(0, y, 1024, y + 4), fill=lerp(NAVY_TOP, NAVY_BOT, y / 1024))
    # fridge interior: back wall panel + side walls
    d.rounded_rectangle(box(56, 44, 968, 980), radius=sc(36), fill=WALL)
    d.polygon(pts([(56, 80), (150, 150), (150, 900), (56, 944)]), fill=(20, 34, 58))
    d.polygon(pts([(968, 80), (874, 150), (874, 900), (968, 944)]), fill=(20, 34, 58))
    d.rounded_rectangle(box(56, 44, 968, 980), radius=sc(36), outline=(70, 100, 142), width=sc(5))
    # top shelf (background jars silhouettes)
    d.rectangle(box(150, 252, 874, 264), fill=SHELF)
    d.rectangle(box(150, 252, 874, 257), fill=SHELF_EDGE)
    for x, w, h, c in [(196, 52, 78, (58, 84, 118)), (268, 40, 60, (70, 96, 128)),
                       (716, 46, 70, (62, 88, 122)), (784, 56, 84, (54, 80, 114))]:
        d.rounded_rectangle(box(x, 252 - h, x + w, 252), radius=sc(9), fill=c)
        d.rectangle(box(x + 6, 252 - h - 12, x + w - 6, 252 - h), fill=(84, 112, 148))
    # main shelf surface the wedding stands on
    d.polygon(pts([(110, 768), (914, 768), (968, 980), (56, 980)]), fill=(30, 48, 78))
    d.rectangle(box(110, 756, 914, 770), fill=SHELF)
    d.rectangle(box(110, 756, 914, 761), fill=SHELF_EDGE)
    # vent slits on back wall
    for i in range(5):
        d.rounded_rectangle(box(452 + i * 26, 120, 466 + i * 26, 128), radius=sc(4), fill=(52, 76, 110))


def bulb_glow(img):
    # Stepped radial glow. The original drew nested translucent ellipses on
    # an RGBA layer where each replaced the last, so the final alpha is a
    # stepped function of radius: blend each annulus band exactly once.
    cx, cy = 512, 96
    for r in range(560, 0, -20):
        a = int(120 * (1 - r / 560) ** 2)
        outer = box(cx - r, cy - r * 0.82, cx + r, cy + r * 0.82)
        inner = (box(cx - r + 20, cy - (r - 20) * 0.82, cx + r - 20, cy + (r - 20) * 0.82)
                 if r > 20 else None)
        paint_ellipse_ring(img, outer, inner, GLOW + (a,))
    d = Draw(img)
    # bulb fixture
    d.rounded_rectangle(box(472, 44, 552, 66), radius=sc(8), fill=(120, 140, 168))
    d.ellipse(box(478, 58, 546, 126), fill=(255, 232, 170))
    d.ellipse(box(496, 70, 528, 104), fill=(255, 248, 220))

def clock(d):
    cx, cy, r = 862, 158, 54
    d.ellipse(box(cx - r, cy - r, cx + r, cy + r), fill=CREAM, outline=(90, 116, 152), width=sc(6))
    for ang in range(0, 360, 30):
        x1 = cx + (r - 12) * math.sin(math.radians(ang))
        y1 = cy - (r - 12) * math.cos(math.radians(ang))
        x2 = cx + (r - 5) * math.sin(math.radians(ang))
        y2 = cy - (r - 5) * math.cos(math.radians(ang))
        d.line(pts([(x1, y1), (x2, y2)]), fill=INK, width=sc(3))
    # 3:00 — hour hand right, minute hand up
    d.line(pts([(cx, cy), (cx + 30, cy)]), fill=INK, width=sc(7))
    d.line(pts([(cx, cy), (cx, cy - 40)]), fill=INK, width=sc(5))
    d.ellipse(box(cx - 6, cy - 6, cx + 6, cy + 6), fill=KETCHUP)


def string_lights(d):
    # peas threaded on a spaghetti strand, two swags
    for (x0, x1, sag) in [(150, 512, 74), (512, 874, 74)]:
        prev = None
        for i in range(41):
            t = i / 40
            x = x0 + (x1 - x0) * t
            y = 286 + sag * math.sin(math.pi * t)
            if prev:
                d.line(pts([prev, (x, y)]), fill=(226, 196, 130), width=sc(3))
            prev = (x, y)
        for i in range(1, 10):
            t = i / 10
            x = x0 + (x1 - x0) * t
            y = 286 + sag * math.sin(math.pi * t)
            d.ellipse(box(x - 13, y - 4, x + 13, y + 22), fill=(120, 200, 90))
            d.ellipse(box(x - 6, y + 1, x + 2, y + 9), fill=(170, 230, 140))


def shadow(d, cx, cy, rx, ry=14):
    d.ellipse(box(cx - rx, cy - ry, cx + rx, cy + ry), fill=(10, 18, 36))


def face(d, cx, cy, s=1.0, happy=True, blush=True):
    # closed happy eyes (arcs), smile, blush
    ew, eh = 15 * s, 11 * s
    for ex in (cx - 30 * s, cx + 30 * s):
        d.arc(box(ex - ew, cy - eh, ex + ew, cy + eh), start=200, end=340, fill=INK, width=max(2, sc(int(5 * s))))
    d.arc(box(cx - 17 * s, cy + 6 * s, cx + 17 * s, cy + 34 * s), start=15, end=165, fill=INK, width=max(2, sc(int(5 * s))))
    if blush:
        for bx in (cx - 52 * s, cx + 52 * s):
            d.ellipse(box(bx - 15 * s, cy + 12 * s, bx + 15 * s, cy + 28 * s), fill=PINK)


def caught_face(d, cx, cy, s=1.0):
    """Frozen mid-ceremony: wide eyes locked on the opening door, O mouth."""
    for ex in (cx - 30 * s, cx + 30 * s):
        d.ellipse(box(ex - 15 * s, cy - 17 * s, ex + 15 * s, cy + 13 * s), fill=(255, 255, 255))
        d.ellipse(box(ex + 1 * s, cy - 9 * s, ex + 15 * s, cy + 7 * s), fill=INK)
        d.ellipse(box(ex + 6 * s, cy - 6 * s, ex + 11 * s, cy - 1 * s), fill=(255, 255, 255))
    d.ellipse(box(cx - 11 * s, cy + 18 * s, cx + 13 * s, cy + 46 * s), fill=INK)
    d.ellipse(box(cx - 5 * s, cy + 32 * s, cx + 7 * s, cy + 44 * s), fill=(190, 90, 100))
    for bx in (cx - 54 * s, cx + 54 * s):
        d.ellipse(box(bx - 15 * s, cy + 14 * s, bx + 15 * s, cy + 30 * s), fill=PINK)


def heart(d, cx, cy, s, color=HEART):
    d.ellipse(box(cx - s, cy - s * 0.9, cx, cy + s * 0.1), fill=color)
    d.ellipse(box(cx, cy - s * 0.9, cx + s, cy + s * 0.1), fill=color)
    d.polygon(pts([(cx - s * 0.92, cy - s * 0.25), (cx + s * 0.92, cy - s * 0.25), (cx, cy + s)]), fill=color)


def carpet(d):
    # bacon-strip aisle carpet
    d.polygon(pts([(438, 762), (586, 762), (706, 980), (318, 980)]), fill=BACON)
    for i, t in enumerate([0.16, 0.38, 0.62, 0.86]):
        y = 762 + (980 - 762) * t
        half_width = 74 + (194 - 74) * t
        wave = [(512 - half_width + (2 * half_width) * j / 24, y + 7 * math.sin(j * 1.4 + i)) for j in range(25)]
        d.line(pts(wave), fill=BACON_FAT, width=sc(9))
    d.polygon(pts([(438, 762), (586, 762), (706, 980), (318, 980)]), outline=(140, 30, 40), width=sc(4))


def bottle(d, cx, base_y, body, body_d, cap_color, label=True):
    """Squeeze bottle centered cx, standing on base_y. Returns face center."""
    bw, bh = 186, 336  # body width/height
    top = base_y - bh
    shadow(d, cx, base_y + 8, 104)
    # body with shoulders
    d.rounded_rectangle(box(cx - bw // 2, top + 52, cx + bw // 2, base_y), radius=sc(34), fill=body)
    d.polygon(pts([(cx - bw // 2 + 8, top + 78), (cx - 34, top + 16), (cx + 34, top + 16), (cx + bw // 2 - 8, top + 78)]), fill=body)
    # side shading + highlight
    d.rounded_rectangle(box(cx + bw // 2 - 34, top + 70, cx + bw // 2 - 4, base_y - 14), radius=sc(15), fill=body_d)
    d.rounded_rectangle(box(cx - bw // 2 + 16, top + 84, cx - bw // 2 + 42, base_y - 40), radius=sc(13), fill=lerp(body, (255, 255, 255), 0.35))
    # cap + nozzle
    d.rounded_rectangle(box(cx - 36, top - 34, cx + 36, top + 20), radius=sc(10), fill=cap_color)
    d.polygon(pts([(cx - 13, top - 34), (cx + 13, top - 34), (cx + 6, top - 62), (cx - 6, top - 62)]), fill=cap_color)
    if label:
        d.rounded_rectangle(box(cx - 56, base_y - 118, cx + 56, base_y - 34), radius=sc(16), fill=CREAM)
    return cx, top + 128


def groom(d):
    cx, base = 408, 762
    fx, fy = bottle(d, cx, base, KETCHUP, KETCHUP_D, (240, 240, 240))
    # tomato on label
    d.ellipse(box(cx - 30, base - 104, cx + 30, base - 46), fill=KETCHUP)
    d.polygon(pts([(cx - 16, base - 100), (cx, base - 118), (cx + 16, base - 100), (cx, base - 92)]), fill=GREEN_D)
    caught_face(d, fx, fy, 1.0)
    # nervous sweat drop: the door is opening
    d.polygon(pts([(cx + 74, fy - 66), (cx + 58, fy - 30), (cx + 90, fy - 30)]), fill=(150, 215, 255))
    d.ellipse(box(cx + 58, fy - 44, cx + 90, fy - 12), fill=(150, 215, 255))
    # bowtie under the cap
    by = base - 336 + 62
    d.polygon(pts([(cx, by), (cx - 52, by - 26), (cx - 52, by + 26)]), fill=INK)
    d.polygon(pts([(cx, by), (cx + 52, by - 26), (cx + 52, by + 26)]), fill=INK)
    d.ellipse(box(cx - 13, by - 13, cx + 13, by + 13), fill=(52, 48, 64))
    # arm reaching to bride
    d.line(pts([(cx + 78, base - 150), (512, base - 128)]), fill=KETCHUP_D, width=sc(20))
    d.ellipse(box(498, base - 144, 530, base - 112), fill=KETCHUP)


def veil_layer():
    """Bride's veil, drawn behind her bottle: soft white fall from the cap.
    Returns (blurred alpha-mask rows, ox, oy), cropped to the veil bbox."""
    cx, base = 616, 762
    ox, oy = sc(512), sc(344)
    veil = Canvas(sc(792) - ox, sc(756) - oy, 0)
    vd = Draw(veil, ox=ox, oy=oy)
    vd.polygon(pts([(cx - 46, base - 402), (cx + 52, base - 402), (cx + 150, base - 96),
                    (cx + 104, base - 40), (cx + 44, base - 170), (cx - 36, base - 190)]),
               fill=(255, 252, 244, 218))
    vd.polygon(pts([(cx - 46, base - 402), (cx - 6, base - 402), (cx - 58, base - 150),
                    (cx - 96, base - 190)]), fill=(255, 252, 244, 150))
    for i in range(7):
        t = i / 6
        lx = cx + 150 - 46 * t
        ly = base - 96 + 56 * t
        vd.ellipse(box(lx - 17, ly - 17, lx + 17, ly + 17), fill=(255, 252, 244, 218))
    for dx, dy in [(86, -300), (104, -240), (122, -180), (70, -210), (92, -140)]:
        vd.ellipse(box(cx + dx - 6, base + dy - 6, cx + dx + 6, base + dy + 6), fill=(255, 255, 255, 235))
    return blur_mask(veil, sc(3)), ox, oy

def bride(d):
    cx, base = 616, 762
    fx, fy = bottle(d, cx, base, MUSTARD, MUSTARD_D, (240, 240, 240))
    # label heart
    heart(d, cx, base - 76, 30)
    caught_face(d, fx, fy, 1.0)
    # tiara of peas
    for i, dx in enumerate([-36, -18, 0, 18, 36]):
        d.ellipse(box(cx + dx - 10, base - 416 - (10 if i == 2 else 0), cx + dx + 10, base - 396 - (10 if i == 2 else 0)), fill=(120, 200, 90))
    # bouquet of broccoli held in front
    bx, by = cx - 84, base - 150
    d.line(pts([(cx - 80, base - 140), (bx, by + 26)]), fill=MUSTARD_D, width=sc(20))
    d.polygon(pts([(bx - 12, by + 66), (bx + 12, by + 66), (bx + 4, by + 16), (bx - 4, by + 16)]), fill=GREEN_D)
    for dx, dy, r in [(-30, 6, 30), (0, -16, 36), (30, 6, 30), (-14, 22, 26), (16, 22, 26)]:
        d.ellipse(box(bx + dx - r, by + dy - r, bx + dx + r, by + dy + r), fill=GREEN)
        d.ellipse(box(bx + dx - r // 2, by + dy - r // 2 - 6, bx + dx + r // 3, by + dy + r // 3), fill=(110, 190, 100))
    

def officiant(d):
    cx, base = 512, 428
    # cheese wedge behind butter-dish podium
    shadow(d, cx, 458, 92, 11)
    d.polygon(pts([(cx - 104, base), (cx + 104, base), (cx + 104, base - 146), (cx - 104, base - 64)]), fill=CHEESE)
    d.polygon(pts([(cx - 104, base), (cx + 104, base), (cx + 104, base - 30), (cx - 104, base - 30)]), fill=CHEESE_D)
    for hx, hy, r in [(-44, -44, 15), (38, -78, 19), (58, -34, 12)]:
        d.ellipse(box(cx + hx - r, base + hy - r, cx + hx + r, base + hy + r), fill=CHEESE_D)
    caught_face(d, cx - 6, base - 100, 0.8)
    # tiny book
    d.polygon(pts([(cx - 58, base - 6), (cx, base - 20), (cx, base + 30), (cx - 58, base + 42)]), fill=CREAM, outline=(170, 150, 120), width=sc(3))
    d.polygon(pts([(cx + 58, base - 6), (cx, base - 20), (cx, base + 30), (cx + 58, base + 42)]), fill=(255, 250, 236), outline=(170, 150, 120), width=sc(3))
    # podium (butter dish)
    d.rounded_rectangle(box(cx - 104, base + 40, cx + 104, base + 66), radius=sc(12), fill=(196, 214, 232))
    d.rectangle(box(cx - 70, base + 66, cx + 70, base + 118), fill=(150, 176, 206))
    d.rounded_rectangle(box(cx - 88, base + 112, cx + 88, base + 132), radius=sc(10), fill=(196, 214, 232))


def egg(d, cx, cy, s=1.0, mood="happy"):
    w, h = 74 * s, 94 * s
    d.ellipse(box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), fill=EGG)
    d.ellipse(box(cx - w / 2 + 8 * s, cy - h / 2 + 8 * s, cx - w / 2 + 30 * s, cy - h / 2 + 42 * s), fill=(255, 252, 244))
    if mood == "cry":  # happy tears
        face(d, cx, cy - 2 * s, 0.52 * s)
        for tx in (cx - 30 * s, cx + 30 * s):
            d.polygon(pts([(tx, cy + 8 * s), (tx - 8 * s, cy + 30 * s), (tx + 8 * s, cy + 30 * s)]), fill=(130, 200, 250))
    elif mood == "wow":
        for ex in (cx - 16 * s, cx + 16 * s):
            d.ellipse(box(ex - 6 * s, cy - 12 * s, ex + 6 * s, cy + 2 * s), fill=INK)
        d.ellipse(box(cx - 8 * s, cy + 12 * s, cx + 8 * s, cy + 30 * s), fill=INK)
        for bx in (cx - 28 * s, cx + 28 * s):
            d.ellipse(box(bx - 10 * s, cy + 8 * s, bx + 10 * s, cy + 20 * s), fill=PINK)
    else:
        face(d, cx, cy - 2 * s, 0.52 * s)


def pews(d, x0, moods):
    # carton pew with 3 eggs, two rows
    shadow(d, x0 + 118, 764, 132, 12)
    for row, (y, s) in enumerate([(614, 0.86), (700, 1.0)]):
        for i in range(3):
            egg(d, x0 + 44 + i * 76 + (38 if row == 0 else 0), y, s, moods[(row * 3 + i) % len(moods)])
    # carton front with egg cups
    d.polygon(pts([(x0, 706), (x0 + 236, 706), (x0 + 224, 762), (x0 + 12, 762)]), fill=CARTON)
    for i in range(3):
        cx = x0 + 44 + i * 76
        d.polygon(pts([(cx - 34, 712), (cx + 34, 712), (cx + 22, 758), (cx - 22, 758)]), fill=CARTON_D)
    d.rectangle(box(x0, 700, x0 + 236, 714), fill=lerp(CARTON, (255, 255, 255), 0.18))


def carrot_girl(d):
    cx, base = 306, 762
    shadow(d, cx, base + 6, 44, 10)
    d.polygon(pts([(cx - 34, base - 150), (cx + 34, base - 150), (cx + 6, base), (cx - 6, base)]), fill=CARROT)
    for yy in (base - 116, base - 82, base - 48):
        d.line(pts([(cx - 24, yy), (cx + 10, yy - 6)]), fill=(206, 92, 26), width=sc(6))
    for dx, lean in [(-18, -26), (0, 0), (18, 26)]:
        d.line(pts([(cx + dx // 2, base - 148), (cx + lean, base - 206)]), fill=GREEN_D, width=sc(11))
        d.ellipse(box(cx + lean - 15, base - 228, cx + lean + 15, base - 196), fill=GREEN)
    caught_face(d, cx, base - 118, 0.58)
    # basket + scattered peas
    d.polygon(pts([(cx + 26, base - 84), (cx + 82, base - 84), (cx + 72, base - 40), (cx + 36, base - 40)]), fill=CARTON)
    for px, py in [(cx + 40, base - 90), (cx + 56, base - 96), (cx + 70, base - 90)]:
        d.ellipse(box(px - 10, py - 10, px + 10, py + 10), fill=(120, 200, 90))
    for px, py in [(392, 800), (428, 838), (398, 884), (452, 916), (486, 862)]:
        d.ellipse(box(px - 11, py - 11, px + 11, py + 11), fill=(120, 200, 90))
        d.ellipse(box(px - 5, py - 6, px + 2, py + 1), fill=(170, 230, 140))


def ring_bearer(d):
    cx, base = 706, 762
    shadow(d, cx, base + 6, 46, 10)
    d.ellipse(box(cx - 42, base - 104, cx + 42, base), fill=(120, 200, 90))
    d.ellipse(box(cx - 26, base - 92, cx - 4, base - 64), fill=(170, 230, 140))
    caught_face(d, cx, base - 62, 0.56)
    # pillow with two onion rings
    px, py = cx - 6, base - 128
    d.rounded_rectangle(box(px - 52, py, px + 52, py + 34), radius=sc(14), fill=(150, 40, 60))
    d.rounded_rectangle(box(px - 52, py, px + 52, py + 12), radius=sc(6), fill=(186, 66, 88))
    for rx in (px - 24, px + 24):
        d.ellipse(box(rx - 20, py - 30, rx + 20, py + 10), outline=(250, 206, 84), width=sc(9))
        d.ellipse(box(rx - 20, py - 30, rx + 20, py + 10), outline=(214, 160, 40), width=sc(3))
        d.polygon(pts([(rx, py - 44), (rx - 9, py - 30), (rx + 9, py - 30)]), fill=(190, 230, 255))


def draw():
    img = Canvas(W, H, NAVY_BOT)
    background(img)
    bulb_glow(img)
    d = Draw(img)
    clock(d)
    string_lights(d)
    carpet(d)
    pews(d, 66, ["wow", "cry", "wow", "wow", "wow", "happy"])
    pews(d, 722, ["wow", "wow", "cry", "wow", "wow", "wow"])
    officiant(d)
    groom(d)
    rows, ox, oy = veil_layer()
    composite_mask(img, rows, ox, oy, 1, (255, 252, 244))
    d = Draw(img)
    bride(d)
    carrot_girl(d)
    ring_bearer(d)
    # floating hearts above the couple
    heart(d, 512, 302, 30)
    heart(d, 438, 366, 19, (248, 140, 165))
    heart(d, 590, 362, 22, (248, 140, 165))
    heart(d, 512, 404, 14, (252, 180, 198))
    # sparkles
    for sx, sy, s in [(286, 420, 13), (748, 430, 15), (356, 300, 10), (676, 296, 11), (196, 540, 11), (836, 548, 12)]:
        d.polygon(pts([(sx, sy - s), (sx + s // 3, sy - s // 3), (sx + s, sy), (sx + s // 3, sy + s // 3),
                       (sx, sy + s), (sx - s // 3, sy + s // 3), (sx - s, sy), (sx - s // 3, sy - s // 3)]),
                  fill=(255, 236, 180))
    # the fridge door cracks open: a wedge of kitchen light, everyone caught.
    # Alpha mask at quarter resolution (blur sigma 20px at 2x is very soft),
    # blurred, then composited; inner polygon replaces outer, as before.
    beam = Canvas(184, 292, 0)
    bd = Draw(beam, scale=0.25, ox=sc(656), oy=sc(268))
    bd.polygon(pts([(1024, 300), (1024, 820), (690, 700), (760, 430)]), fill=(255, 240, 200, 92))
    bd.polygon(pts([(1024, 380), (1024, 740), (800, 660), (840, 470)]), fill=(255, 246, 216, 110))
    composite_mask(img, blur_mask(beam, 5), sc(656), sc(268), 4, (255, 243, 208), quant=4)
    d = Draw(img)
    d.polygon(pts([(1024, 240), (1024, 900), (972, 860), (972, 300)]), fill=(38, 58, 92))
    d.polygon(pts([(972, 300), (986, 320), (986, 840), (972, 860)]), fill=(255, 240, 200))
    # vignette: alpha rings on a quarter-resolution mask, blurred (sigma
    # 36px at 2x), composited over the scene
    vig = Canvas(512, 512, 0)
    vd = Draw(vig, scale=0.25)
    for r in range(760, 520, -24):
        a = int(90 * (r - 520) / 240)
        vd.ellipse(box(512 - r, 512 - r, 512 + r, 512 + r), outline=(4, 8, 18, a), width=sc(26))
    composite_mask(img, blur_mask(vig, 9), 0, 0, 4, (4, 8, 18), quant=4)
    return img

def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "/output/entry.png"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    save_png(draw(), out)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
