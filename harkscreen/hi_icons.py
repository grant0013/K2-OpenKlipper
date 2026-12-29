"""Line icons for the Hi's small screen (harkscreen_hi.py), drawn here at
eight times their size and scaled down once: nothing to install, and smooth
on a 2.8" panel. mask(name, size) gives an "L" mask to paste a colour through.

This file may be distributed under the terms of the GNU GPLv3 license.
"""
import math

from PIL import Image, ImageDraw

SCALE = 8
_cache = {}


class Pen:
    """Draws on a 24 x 24 grid with round line ends."""
    def __init__(self, size):
        self.n = size * SCALE
        self.im = Image.new("L", (self.n, self.n), 0)
        self.d = ImageDraw.Draw(self.im)
        self.w = max(SCALE * 2 - 2, self.n // 11)

    def at(self, v):
        return int(round(v * self.n / 24.))

    def line(self, *points):
        q = [(self.at(x), self.at(y)) for x, y in points]
        self.d.line(q, fill=255, width=self.w)
        r = self.w // 2
        for x, y in q:
            self.d.ellipse((x - r, y - r, x + r, y + r), fill=255)

    def box(self, x, y, r, grow=0):
        return (self.at(x - r) - grow, self.at(y - r) - grow,
                self.at(x + r) + grow, self.at(y + r) + grow)

    def ring(self, x, y, r):
        self.d.ellipse(self.box(x, y, r, self.w // 2), outline=255,
                       width=self.w)

    def dot(self, x, y, r):
        self.d.ellipse(self.box(x, y, r), fill=255)

    def arc(self, x, y, r, a, b):
        self.d.arc(self.box(x, y, r, self.w // 2), a, b, fill=255,
                   width=self.w)

    def slab(self, x0, y0, x1, y1, r=1.3):
        self.d.rounded_rectangle((self.at(x0), self.at(y0), self.at(x1),
                                  self.at(y1)), self.at(r), fill=255)

    def fill(self, *points):
        self.d.polygon([(self.at(x), self.at(y)) for x, y in points],
                       fill=255)


def home(p):
    p.line((3, 11), (12, 3), (21, 11))
    p.line((5.5, 9.5), (5.5, 20.5), (18.5, 20.5), (18.5, 9.5))
    p.line((12, 20), (12, 15))


def files(p):
    p.line((3, 19.5), (3, 5), (9, 5), (11.5, 8), (21, 8), (21, 19.5),
           (3, 19.5))


def spool(p):
    p.ring(12, 12, 9)
    p.ring(12, 12, 3)
    p.arc(12, 12, 6, 200, 290)
    p.arc(12, 12, 6, 20, 110)


def control(p):
    for y, x in ((5, 16), (12, 8), (19, 14)):
        p.line((3, y), (21, y))
        p.dot(x, y, 2.6)


def gear(p):
    p.ring(12, 12, 6.2)
    p.ring(12, 12, 1.7)
    for k in range(8):
        c, s = math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)
        p.line((12 + 8 * c, 12 + 8 * s), (12 + 9.6 * c, 12 + 9.6 * s))


def nozzle(p):
    p.line((6, 3), (18, 3), (18, 11), (13.5, 16), (13.5, 18), (10.5, 18),
           (10.5, 16), (6, 11), (6, 3))
    p.line((12, 21.5), (12, 21.6))


def bed(p):
    p.line((3, 19.5), (21, 19.5))
    for x in (6.5, 12, 17.5):
        p.line((x, 15), (x - 1.3, 12), (x + 1.3, 8), (x, 5))


def fan(p):
    p.dot(12, 12, 1.6)
    for k in range(3):
        c, s = math.cos(k * 2.094 - 1.57), math.sin(k * 2.094 - 1.57)
        p.line(*[(12 + u * c - v * s, 12 + u * s + v * c) for u, v in (
            (2, 0), (6, -3.5), (9.5, -1), (8.5, 3), (2, 0))])


def light(p):
    p.arc(12, 9.5, 6, 130, 410)
    p.line((8.2, 14.2), (9, 17), (15, 17), (15.8, 14.2))
    p.line((10, 20.5), (14, 20.5))


def back(p):
    p.line((19, 12), (5, 12))
    p.line((11, 5.5), (5, 12), (11, 18.5))


def pause(p):
    p.slab(5, 4, 10, 20)
    p.slab(14, 4, 19, 20)


def load(p):
    p.line((12, 3), (12, 14))
    p.line((7, 9.5), (12, 14.5), (17, 9.5))
    p.line((4, 20), (20, 20))


def unload(p):
    p.line((12, 15), (12, 4))
    p.line((7, 8.5), (12, 3.5), (17, 8.5))
    p.line((4, 20), (20, 20))


def move(p):
    p.line((12, 3), (12, 21))
    p.line((3, 12), (21, 12))
    p.line((9, 5.5), (12, 2.5), (15, 5.5))
    p.line((9, 18.5), (12, 21.5), (15, 18.5))
    p.line((5.5, 9), (2.5, 12), (5.5, 15))
    p.line((18.5, 9), (21.5, 12), (18.5, 15))


def temp(p):
    p.line((10, 13), (10, 4), (14, 4), (14, 13))
    p.arc(12, 17, 4, -60, 240)
    p.dot(12, 17, 2)
    p.line((12, 9), (12, 16))


def level(p):
    p.line((3, 17), (9, 20), (21, 16), (15, 13), (3, 17))
    p.line((12, 3), (12, 9))
    p.line((9.5, 7), (12, 9.8), (14.5, 7))


def clean(p):
    p.line((14, 3), (10, 12))
    p.line((6, 12), (15, 14.5), (12, 21.5), (4, 20), (6, 12))
    p.line((8.5, 17), (8, 20))


def motor(p):
    p.line((13, 2.5), (5, 13.5), (11.5, 13.5), (10.5, 21.5), (19, 10),
           (12.5, 10), (13, 2.5))


def gauge(p):
    p.arc(12, 14, 9, 160, 380)
    p.line((12, 14), (16.5, 8.5))
    p.dot(12, 14, 1.6)


def wifi(p):
    for r in (11, 7, 3):
        p.arc(12, 18, r, 225, 315)
    p.dot(12, 19, 1.6)


def screen(p):
    p.line((3, 5), (21, 5), (21, 17), (3, 17), (3, 5))
    p.line((8, 21), (16, 21))


def info(p):
    p.ring(12, 12, 9)
    p.line((12, 11), (12, 16.5))
    p.dot(12, 7.5, 1.3)


def msg(p):
    p.line((3, 4.5), (21, 4.5), (21, 16.5), (11, 16.5), (7, 20.5),
           (7, 16.5), (3, 16.5), (3, 4.5))


def restart(p):
    p.arc(12, 12, 8.5, -50, 230)
    p.line((17.6, 1.8), (17.6, 6.4), (13, 6.4))


def warn(p):
    p.line((12, 3), (22, 20.5), (2, 20.5), (12, 3))
    p.line((12, 9.5), (12, 14))
    p.dot(12, 17.3, 1.1)


def skip(p):
    p.line((3, 8), (12, 3.5), (21, 8), (21, 16), (12, 20.5), (3, 16), (3, 8))
    p.line((8, 9), (16, 15))
    p.line((16, 9), (8, 15))


def trash(p):
    p.line((4, 6), (20, 6))
    p.line((6, 6), (7, 21), (17, 21), (18, 6))
    p.line((9, 6), (9.5, 3), (14.5, 3), (15, 6))


def options(p):
    for y in (6, 12, 18):
        p.line((9.5, y), (21, y))
        p.dot(4.5, y, 1.7)


def cross(p):
    p.line((5, 5), (19, 19))
    p.line((19, 5), (5, 19))


ICONS = {f.__name__: f for f in (
    home, files, spool, control, gear, nozzle, bed, fan, light, back, pause,
    load, unload, move, temp, level, clean, motor, gauge, wifi, screen, info,
    msg, restart, warn, skip, trash, options, cross)}
ICONS.update({
    "next": lambda p: p.line((9, 5), (16, 12), (9, 19)),
    "up": lambda p: p.line((4, 16), (12, 8), (20, 16)),
    "down": lambda p: p.line((4, 8), (12, 16), (20, 8)),
    "left": lambda p: p.line((16, 4), (8, 12), (16, 20)),
    "right": lambda p: p.line((8, 4), (16, 12), (8, 20)),
    "play": lambda p: p.fill((6, 3.5), (20.5, 12), (6, 20.5)),
    "stop": lambda p: p.slab(5, 5, 19, 19, 2),
    "check": lambda p: p.line((4, 12.5), (9.5, 18), (20, 6)),
    "minus": lambda p: p.line((4, 12), (20, 12)),
    "plus": lambda p: (p.line((4, 12), (20, 12)), p.line((12, 4), (12, 20))),
})


def mask(name, size):
    key = (name, size)
    if key not in _cache:
        pen = Pen(size)
        ICONS[name](pen)
        _cache[key] = pen.im.resize((size, size), Image.BOX)
    return _cache[key]


_spools = {}


def spool_picture(radius, rgb, panel, edge):
    """A spool seen from the side, wound with filament of this colour (None =
    an empty one), on a panel of the given colour."""
    key = (radius, rgb, panel, edge)
    if key in _spools:
        return _spools[key]
    if len(_spools) > 24:
        _spools.clear()

    def mix(a, b, t):
        return tuple(int(x + (y - x) * t) for x, y in zip(a, b))
    n = radius * 8
    im = Image.new("RGB", (n, n), panel)
    d = ImageDraw.Draw(im)

    def disc(share, fill=None, outline=None, width=1):
        k = int(n * share)
        d.ellipse((k, k, n - 1 - k, n - 1 - k), fill=fill, outline=outline,
                  width=width)
    disc(0., edge)
    if rgb is None:
        disc(.07, mix(panel, (0, 0, 0), .35))
    else:
        disc(.07, rgb, mix(rgb, (255, 255, 255), .3), 5)
        line = mix(rgb, (0, 0, 0) if max(rgb) > 120 else (255, 255, 255), .22)
        for share in (.17, .26):
            disc(share, None, line, 5)
    disc(.34, edge)
    disc(.42, panel)
    _spools[key] = im.resize((radius * 2, radius * 2), Image.BOX)
    return _spools[key]
