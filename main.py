#!/usr/bin/env python3
"""One wordless picture: Santa's reindeer caught napping on the job.

Pure stdlib. Draws a cartoon scene with a tiny scanline rasterizer at
2x supersampling, box-downsamples to 1024x1024 and writes a PNG with a
hand-rolled encoder (zlib + struct) to /output/entry.png.
"""
import math
import os
import random
import struct
import sys
import zlib

W = 1024          # final image size
SS = 2            # supersampling factor
DW = W * SS       # device (drawing) size
buf = bytearray(DW * DW * 3)


def C(hexstr):
    """'#rrggbb' -> (r, g, b) tuple."""
    h = hexstr.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def blend(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def span(y, x0, x1, color):
    """Fill device row y from x0 to x1 inclusive with color bytes."""
    if y < 0 or y >= DW:
        return
    x0 = max(0, x0)
    x1 = min(DW - 1, x1)
    if x1 < x0:
        return
    i = (y * DW + x0) * 3
    buf[i:i + (x1 - x0 + 1) * 3] = bytes(color) * (x1 - x0 + 1)


def rect(x, y, w, h, color):
    for yy in range(round(y * SS), round((y + h) * SS)):
        span(yy, round(x * SS), round((x + w) * SS) - 1, color)


def ellipse(cx, cy, rx, ry, color):
    y0 = round((cy - ry) * SS)
    y1 = round((cy + ry) * SS)
    for yy in range(y0, y1 + 1):
        t = ((yy / SS) - cy) / ry
        if abs(t) >= 1.0:
            continue
        dx = rx * math.sqrt(1.0 - t * t)
        span(yy, round((cx - dx) * SS), round((cx + dx) * SS), color)


def ellipse_rot(cx, cy, rx, ry, deg, color):
    """Rotated filled ellipse, tested per pixel inside its bounding box."""
    a = math.radians(deg)
    ca, sa = math.cos(a), math.sin(a)
    ext = math.sqrt((rx * ca) ** 2 + (ry * sa) ** 2) + 2
    exty = math.sqrt((rx * sa) ** 2 + (ry * ca) ** 2) + 2
    col = bytes(color)
    for yy in range(round((cy - exty) * SS), round((cy + exty) * SS) + 1):
        if yy < 0 or yy >= DW:
            continue
        py = yy / SS - cy
        row = yy * DW * 3
        for xx in range(round((cx - ext) * SS), round((cx + ext) * SS) + 1):
            if xx < 0 or xx >= DW:
                continue
            px = xx / SS - cx
            u = (px * ca + py * sa) / rx
            v = (-px * sa + py * ca) / ry
            if u * u + v * v <= 1.0:
                i = row + xx * 3
                buf[i:i + 3] = col


def polygon(points, color):
    """Scanline even-odd polygon fill; points in image coordinates."""
    ys = [p[1] for p in points]
    y0 = round(min(ys) * SS)
    y1 = round(max(ys) * SS)
    n = len(points)
    for yy in range(y0, y1 + 1):
        py = yy / SS
        nodes = []
        for i in range(n):
            x1, yy1 = points[i]
            x2, yy2 = points[(i + 1) % n]
            if (yy1 <= py < yy2) or (yy2 <= py < yy1):
                nodes.append(x1 + (py - yy1) * (x2 - x1) / (yy2 - yy1))
        nodes.sort()
        for i in range(0, len(nodes) - 1, 2):
            span(yy, round(nodes[i] * SS), round(nodes[i + 1] * SS), color)


def capsule(x1, y1, x2, y2, w, color):
    """Thick line segment with round caps."""
    r = w / 2.0
    minx = round((min(x1, x2) - r - 1) * SS)
    maxx = round((max(x1, x2) + r + 1) * SS)
    miny = round((min(y1, y2) - r - 1) * SS)
    maxy = round((max(y1, y2) + r + 1) * SS)
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy or 1.0
    col = bytes(color)
    for yy in range(miny, maxy + 1):
        if yy < 0 or yy >= DW:
            continue
        py = yy / SS
        row = yy * DW * 3
        for xx in range(minx, maxx + 1):
            if xx < 0 or xx >= DW:
                continue
            px = xx / SS
            t = ((px - x1) * dx + (py - y1) * dy) / length2
            t = max(0.0, min(1.0, t))
            qx, qy = x1 + t * dx, y1 + t * dy
            if (px - qx) ** 2 + (py - qy) ** 2 <= r * r:
                i = row + xx * 3
                buf[i:i + 3] = col


def polyline(points, w, color):
    for i in range(len(points) - 1):
        capsule(points[i][0], points[i][1],
                points[i + 1][0], points[i + 1][1], w, color)


def bezier(p0, p1, p2, p3, w, color, steps=48):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1.0 - t
        x = (u ** 3 * p0[0] + 3 * u * u * t * p1[0]
             + 3 * u * t * t * p2[0] + t ** 3 * p3[0])
        y = (u ** 3 * p0[1] + 3 * u * u * t * p1[1]
             + 3 * u * t * t * p2[1] + t ** 3 * p3[1])
        pts.append((x, y))
    polyline(pts, w, color)
    return pts


def arc(cx, cy, r, a0, a1, w, color):
    """Arc from angle a0 to a1 in degrees (0 = east, CCW positive up)."""
    steps = max(8, int(abs(a1 - a0) / 4))
    pts = []
    for i in range(steps + 1):
        a = math.radians(a0 + (a1 - a0) * i / steps)
        pts.append((cx + r * math.cos(a), cy - r * math.sin(a)))
    polyline(pts, w, color)


def ring(cx, cy, rx, ry, w, color):
    steps = 72
    pts = []
    for i in range(steps + 1):
        a = 2 * math.pi * i / steps
        pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    polyline(pts, w, color)


def sparkle(cx, cy, r, color):
    pts = []
    for i in range(8):
        a = math.pi / 4 * i
        rad = r if i % 2 == 0 else r * 0.32
        pts.append((cx + rad * math.cos(a), cy + rad * math.sin(a)))
    polygon(pts, color)


def heart(cx, cy, s, color):
    ellipse(cx - s * 0.42, cy - s * 0.25, s * 0.48, s * 0.48, color)
    ellipse(cx + s * 0.42, cy - s * 0.25, s * 0.48, s * 0.48, color)
    polygon([(cx - s * 0.85, cy - s * 0.05), (cx + s * 0.85, cy - s * 0.05),
             (cx, cy + s * 0.95)], color)


# ---------------------------------------------------------------- palette
SKY_TOP = C("#101f42")
SKY_BOT = C("#3a5a8c")
SNOW = C("#eaf2fb")
SNOW_SH = C("#c3d6ee")
SNOW_DK = C("#9db9dd")
PINE = C("#16463f")
PINE_LT = C("#1e5c4e")
BROWN = C("#9a5b33")
BROWN_DK = C("#6f3f22")
OUTLINE = C("#4a2a16")
TAN = C("#d9a066")
MUZZLE = C("#eec39a")
ANTLER = C("#caa06a")
RED = C("#c92a32")
RED_DK = C("#9c1f28")
GOLD = C("#f2b544")
GOLD_DK = C("#c98a26")
TEAL = C("#1f7a6d")
CREAM = C("#fff6e8")
SKIN = C("#f2b183")
PINK = C("#f29bb4")
MOON = C("#f7ead0")
NAVY = C("#22355c")


def pine(cx, base, h, color=PINE):
    """Snowy pine tree centred on cx, trunk bottom at base, height h."""
    rect(cx - h * 0.035, base - h * 0.16, h * 0.07, h * 0.16, C("#5a3a22"))
    layers = [(0.34, 0.52), (0.27, 0.74), (0.19, 0.97)]
    for half_w, top_frac in layers:
        top = base - h * top_frac
        bot = base - h * (top_frac - 0.34)
        polygon([(cx - h * half_w, bot), (cx + h * half_w, bot),
                  (cx, top)], color)
        # snow cap on the tip of each layer
        polygon([(cx - h * half_w * 0.42, top + h * 0.13),
                 (cx + h * half_w * 0.42, top + h * 0.13),
                 (cx, top)], SNOW)


def gift(x, y, w, h, box, ribbon):
    rect(x, y, w, h, box)
    rect(x - 4, y - 10, w + 8, 16, blend(box, C("#ffffff"), 0.18))
    rect(x + w / 2 - 7, y - 10, 14, h + 10, ribbon)
    rect(x, y + h / 2 - 6, w, 12, ribbon)
    ellipse(x + w / 2 - 14, y - 18, 15, 9, ribbon)
    ellipse(x + w / 2 + 14, y - 18, 15, 9, ribbon)


def bell(cx, cy, r):
    ellipse(cx, cy, r, r, GOLD)
    ellipse(cx - r * 0.35, cy - r * 0.35, r * 0.32, r * 0.32, C("#ffe3a1"))
    capsule(cx - r * 0.5, cy + r * 0.55, cx + r * 0.5, cy + r * 0.55,
            3.5, GOLD_DK)


def draw_background():
    # sky gradient
    for yy in range(DW):
        t = min(1.0, (yy / SS) / 720.0)
        span(yy, 0, DW - 1, blend(SKY_TOP, SKY_BOT, t))
    rng = random.Random(20261220)
    for _ in range(110):
        x, y = rng.uniform(8, 1016), rng.uniform(8, 600)
        r = rng.uniform(1.2, 3.0)
        ellipse(x, y, r, r, blend(C("#ffffff"), SKY_BOT, rng.uniform(0, 0.5)))
    for x, y, r in [(150, 120, 13), (430, 80, 11), (660, 150, 12),
                    (300, 250, 9), (760, 70, 9)]:
        sparkle(x, y, r, C("#ffe9b8"))
    # moon with a soft halo
    ellipse(862, 148, 112, 112, blend(SKY_BOT, MOON, 0.16))
    ellipse(862, 148, 92, 92, blend(SKY_BOT, MOON, 0.30))
    ellipse(862, 148, 78, 78, MOON)
    for x, y, r in [(835, 120, 13), (888, 172, 10), (855, 185, 7),
                    (900, 118, 6)]:
        ellipse(x, y, r, r, C("#e8d5ae"))
    # distant snowy hills
    polygon([(0, 640), (180, 585), (390, 630), (600, 590), (820, 635),
             (1024, 600), (1024, 1024), (0, 1024)], C("#a9c2e2"))
    pine(58, 745, 470)
    pine(478, 712, 270, PINE_LT)
    pine(992, 750, 400)
    pine(905, 715, 250, PINE_LT)
    # foreground snowfield
    polygon([(0, 716), (210, 690), (460, 708), (710, 686), (1024, 710),
             (1024, 1024), (0, 1024)], SNOW)
    ellipse(180, 955, 230, 46, SNOW_SH)
    ellipse(830, 965, 260, 50, SNOW_SH)
    ellipse(520, 1010, 300, 44, blend(SNOW, SNOW_SH, 0.55))


def string_lights():
    pts = bezier((16, 196), (330, 322), (700, 322), (1008, 178), 3.5,
                 C("#1c2c4e"), steps=72)
    colors = [RED, GOLD, TEAL, PINK, C("#7ec8f7")]
    for i in range(4, len(pts) - 3, 5):
        x, y = pts[i]
        col = colors[(i // 5) % len(colors)]
        ellipse(x, y + 15, 17, 17, blend(SKY_BOT, col, 0.35))
        capsule(x, y, x, y + 8, 4, C("#1c2c4e"))
        ellipse(x, y + 17, 9, 11, col)
        ellipse(x - 3, y + 13, 3, 4, C("#ffffff"))


def draw_sleigh():
    # soft shadow
    ellipse(810, 815, 185, 30, SNOW_SH)
    # gift sack behind the boxes
    ellipse(918, 540, 72, 88, C("#2e7d4f"))
    polygon([(888, 478), (948, 478), (928, 440), (908, 440)], C("#256b42"))
    capsule(892, 482, 944, 482, 10, GOLD)
    gift(722, 505, 96, 84, TEAL, GOLD)
    gift(820, 488, 84, 100, C("#7a4fa3"), PINK)
    gift(876, 540, 74, 58, RED, CREAM)
    # runners and struts
    polyline([(655, 798), (905, 798), (958, 772), (968, 720)], 15, GOLD_DK)
    polyline([(655, 798), (905, 798), (958, 772), (968, 720)], 9, GOLD)
    for x in (710, 800, 895):
        capsule(x, 742, x, 796, 11, GOLD_DK)
    # body
    body = [(662, 648), (700, 586), (878, 580), (950, 606), (936, 700),
            (878, 748), (722, 748), (668, 706)]
    polygon(body, RED_DK)
    inner = [(676, 648), (708, 600), (872, 594), (934, 614), (922, 694),
             (870, 734), (728, 734), (682, 698)]
    polygon(inner, RED)
    polyline([(700, 592), (878, 586), (946, 610)], 12, GOLD)
    # decorative gold swirl + garland with berries
    arc(800, 672, 34, 200, 520, 8, GOLD)
    arc(800, 672, 16, 200, 520, 7, GOLD)
    garland = bezier((690, 622), (780, 668), (880, 668), (938, 626),
                     9, C("#2e7d4f"), steps=40)
    for i in range(2, len(garland) - 2, 6):
        x, y = garland[i]
        ellipse(x, y + 6, 7, 7, RED if (i // 6) % 2 else GOLD)
    # front scroll the reins tie to
    ring(664, 632, 30, 30, 13, GOLD_DK)
    ring(664, 632, 30, 30, 8, GOLD)
    ellipse(664, 632, 9, 9, GOLD_DK)
    # lantern hanging at the front corner, warm glow
    ellipse(716, 618, 50, 50, blend(RED, C("#ffd98a"), 0.45))
    capsule(700, 612, 716, 580, 6, GOLD_DK)
    rect(699, 580, 34, 52, GOLD_DK)
    rect(705, 588, 22, 36, C("#ffe6a8"))
    ellipse(716, 608, 7, 12, C("#ff9d3c"))
    polygon([(693, 582), (739, 582), (716, 562)], RED_DK)


def draw_santa():
    ellipse(608, 812, 82, 20, SNOW_SH)
    # legs and boots (one foot tapping, toe down)
    rect(566, 700, 34, 78, RED_DK)
    rect(616, 700, 34, 62, RED_DK)
    polygon([(558, 772), (606, 772), (612, 798), (556, 798)], C("#33231a"))
    polygon([(610, 756), (652, 742), (664, 768), (622, 786)], C("#33231a"))
    # coat
    polygon([(558, 560), (652, 560), (668, 724), (544, 724)], RED_DK)
    polygon([(566, 566), (644, 566), (658, 716), (554, 716)], RED)
    rect(598, 566, 15, 150, CREAM)                    # fur trim
    rect(552, 646, 108, 28, C("#33231a"))             # belt
    rect(594, 650, 26, 20, GOLD)                      # buckle
    rect(601, 655, 12, 10, C("#33231a"))
    polygon([(554, 700), (658, 700), (662, 724), (550, 724)], CREAM)
    # arm stretched toward the reindeer, pocket watch dangling
    capsule(572, 590, 516, 606, 40, RED_DK)
    capsule(572, 590, 516, 606, 32, RED)
    ellipse(508, 608, 17, 17, SKIN)
    polyline([(506, 620), (500, 644)], 4, GOLD_DK)
    ellipse(499, 672, 31, 31, GOLD_DK)
    ellipse(499, 672, 26, 26, GOLD)
    ellipse(499, 672, 21, 21, CREAM)
    for a in (0, 90, 180, 270):
        rad = math.radians(a)
        ellipse(499 + 16 * math.cos(rad), 672 + 16 * math.sin(rad),
                2.6, 2.6, NAVY)
    capsule(499, 672, 499, 657, 4.5, NAVY)            # both hands: midnight
    capsule(499, 672, 510, 662, 4.5, NAVY)
    ellipse(499, 672, 3.5, 3.5, RED)
    # head, beard, exasperated face
    ellipse(606, 520, 44, 44, SKIN)
    ellipse(606, 568, 50, 56, CREAM)                  # beard
    ellipse(584, 542, 24, 13, CREAM)                  # moustache
    ellipse(628, 542, 24, 13, CREAM)
    ellipse(606, 532, 11, 10, PINK)                   # nose
    ellipse(588, 526, 5, 7, NAVY)                     # eyes, looking left
    ellipse(620, 526, 5, 7, NAVY)
    capsule(576, 513, 596, 519, 6, CREAM)             # raised brows
    capsule(616, 519, 636, 513, 6, CREAM)
    ellipse(572, 534, 11, 8, blend(SKIN, PINK, 0.55))
    ellipse(640, 534, 11, 8, blend(SKIN, PINK, 0.55))
    # hat flopping sideways
    polygon([(564, 500), (648, 494), (688, 462), (694, 512), (652, 518),
             (570, 518)], RED)
    ellipse_rot(606, 504, 52, 17, -4, CREAM)
    ellipse(692, 516, 19, 19, CREAM)
    # other arm: hand pressed to his forehead
    capsule(644, 592, 680, 646, 40, RED_DK)
    capsule(644, 592, 680, 646, 32, RED)
    capsule(680, 646, 652, 532, 36, RED_DK)
    capsule(680, 646, 652, 532, 28, RED)
    ellipse_rot(644, 520, 16, 23, 24, SKIN)


def draw_reindeer():
    ellipse(330, 852, 272, 40, SNOW_SH)
    # the other rein, coiled uselessly on the snow
    ring(512, 884, 56, 19, 13, OUTLINE)
    ring(512, 884, 56, 19, 8, C("#7a2e35"))
    ring(512, 884, 34, 11, 8, C("#7a2e35"))
    # pillow: a gift box under the head
    gift(52, 742, 168, 104, TEAL, GOLD)
    # tail
    ellipse_rot(548, 656, 34, 22, -30, CREAM)
    # body, belly
    ellipse_rot(338, 724, 232, 122, -5, OUTLINE)
    ellipse_rot(338, 724, 224, 114, -5, BROWN)
    ellipse_rot(330, 772, 172, 70, -5, TAN)
    # folded hind leg + hoof
    ellipse_rot(492, 792, 98, 56, -12, OUTLINE)
    ellipse_rot(492, 792, 90, 49, -12, BROWN_DK)
    ellipse_rot(578, 834, 30, 19, 18, C("#33231a"))
    # front legs stretched out in front, hooves up
    capsule(248, 806, 128, 858, 54, OUTLINE)
    capsule(248, 806, 128, 858, 45, BROWN)
    capsule(268, 830, 162, 884, 50, OUTLINE)
    capsule(268, 830, 162, 884, 41, BROWN_DK)
    ellipse_rot(112, 862, 27, 18, -24, C("#33231a"))
    ellipse_rot(148, 888, 27, 18, -24, C("#33231a"))
    # cosy blanket draped over the rear half, slipping off
    polygon([(414, 636), (478, 618), (540, 652), (558, 742), (520, 798),
             (462, 812), (416, 748), (404, 688)], C("#17685c"))
    polygon([(422, 644), (480, 628), (532, 658), (548, 738), (514, 788),
             (466, 800), (426, 742), (414, 690)], TEAL)
    for i in range(3):                                # stripes follow drape
        y = 676 + i * 38
        bezier((424, y), (470, y + 16), (512, y + 14), (544, y - 4),
               11, RED if i % 2 else GOLD, steps=24)
    for i in range(6):                                # fringe
        x = 452 + i * 18
        capsule(x, 800 - i * 5, x - 4, 826 - i * 5, 6, GOLD)
    # neck up to the resting head
    capsule(232, 700, 172, 676, 122, OUTLINE)
    capsule(232, 700, 172, 676, 112, BROWN)
    # harness strap that IS on: across the neck, with bells
    bezier((262, 612), (300, 692), (292, 776), (268, 830), 40, OUTLINE)
    bezier((262, 612), (300, 692), (292, 776), (268, 830), 31, RED)
    for x, y in [(282, 660), (292, 716), (284, 772)]:
        bell(x, y, 14)
    rect(276, 700, 30, 24, GOLD)
    rect(284, 706, 14, 12, RED_DK)
    # harness strap that is NOT on: hanging loose off the belly to the snow
    bezier((392, 812), (440, 868), (486, 884), (540, 872), 34, OUTLINE)
    bezier((392, 812), (440, 868), (486, 884), (540, 872), 26, RED)
    polygon([(536, 852), (574, 860), (568, 892), (532, 884)], GOLD)
    polygon([(544, 862), (564, 866), (561, 882), (542, 878)], SNOW)
    bell(452, 866, 13)
    # ---- head, fast asleep on the pillow
    # far antler (darker, behind)
    polyline([(248, 612), (268, 528), (262, 452)], 17, BROWN_DK)
    polyline([(266, 540), (306, 500)], 13, BROWN_DK)
    polyline([(262, 478), (300, 452)], 12, BROWN_DK)
    # flopped ear
    ellipse_rot(248, 634, 46, 21, 38, OUTLINE)
    ellipse_rot(248, 634, 39, 16, 38, BROWN_DK)
    ellipse_rot(250, 636, 26, 9, 38, PINK)
    # skull and muzzle
    ellipse_rot(176, 678, 102, 78, -16, OUTLINE)
    ellipse_rot(176, 678, 95, 71, -16, BROWN)
    ellipse_rot(96, 718, 60, 43, -16, MUZZLE)
    ellipse(140, 706, 21, 13, blend(MUZZLE, PINK, 0.6))   # cheek
    # glowing red nose
    ellipse(46, 730, 34, 34, blend(SNOW, RED, 0.35))
    ellipse(46, 730, 24, 24, RED)
    ellipse(38, 721, 8, 8, C("#ffb3ab"))
    # closed, contented eye + relaxed brow
    bezier((142, 656), (160, 672), (182, 672), (198, 654), 8, OUTLINE)
    capsule(146, 636, 192, 630, 7, BROWN_DK)
    # small smile, tongue poking out
    bezier((84, 742), (98, 754), (116, 754), (126, 744), 6, OUTLINE)
    ellipse_rot(92, 762, 17, 10, 24, PINK)
    # near antler
    polyline([(212, 606), (224, 512), (210, 428)], 20, OUTLINE)
    polyline([(212, 606), (224, 512), (210, 428)], 14, ANTLER)
    polyline([(222, 528), (268, 486)], 16, OUTLINE)
    polyline([(222, 528), (268, 486)], 11, ANTLER)
    polyline([(216, 462), (258, 428)], 15, OUTLINE)
    polyline([(216, 462), (258, 428)], 10, ANTLER)
    polyline([(224, 556), (182, 516)], 15, OUTLINE)
    polyline([(224, 556), (182, 516)], 10, ANTLER)
    # striped nightcap drooping over one ear
    polygon([(176, 618), (240, 600), (288, 640), (312, 700), (276, 712),
             (232, 656), (190, 646)], RED)
    capsule(212, 612, 256, 662, 11, CREAM)
    capsule(240, 610, 282, 678, 11, CREAM)
    ellipse_rot(208, 620, 40, 15, -14, CREAM)
    ellipse(308, 710, 19, 19, CREAM)
    # slack rein from the neck strap, drooping through the snow to the
    # sleigh's front scroll: drawn last so it reads over the body
    bezier((292, 700), (420, 902), (570, 896), (664, 646), 13, OUTLINE)
    bezier((292, 700), (420, 902), (570, 896), (664, 646), 8, C("#7a2e35"))


def draw_dream():
    # thought bubbles rising from the sleeper, cloud kept clear of antlers
    ellipse(282, 552, 14, 14, C("#f4f8ff"))
    ellipse(258, 502, 20, 20, C("#f4f8ff"))
    # cloud
    for cx, cy, rx, ry in [(176, 392, 118, 78), (108, 418, 60, 48),
                           (248, 418, 56, 46), (176, 346, 78, 52)]:
        ellipse(cx, cy, rx + 6, ry + 6, C("#b9cfe8"))
    for cx, cy, rx, ry in [(176, 392, 118, 78), (108, 418, 60, 48),
                           (248, 418, 56, 46), (176, 346, 78, 52)]:
        ellipse(cx, cy, rx, ry, C("#f4f8ff"))
    # the carrot of his dreams
    for dx, dy in [(-32, -50), (0, -60), (32, -48)]:
        capsule(192, 344, 192 + dx, 344 + dy, 13, C("#2e9e4f"))
    polygon([(152, 334), (236, 358), (164, 448)], C("#f07f24"))
    polygon([(152, 334), (236, 358), (206, 376), (160, 364)], C("#f79c4a"))
    for x1, y1, x2, y2 in [(178, 376, 204, 386), (172, 404, 194, 412)]:
        capsule(x1, y1, x2, y2, 7, C("#c95f14"))
    heart(256, 330, 21, PINK)
    sparkle(102, 356, 14, GOLD)
    sparkle(272, 424, 12, GOLD)
    sparkle(112, 444, 11, GOLD)


def draw_foreground():
    # alarm clock ringing away, ignored
    cx, cy = 352, 916
    arc(cx - 62, cy - 6, 30, 110, 250, 7, NAVY)
    arc(cx + 62, cy - 6, 30, -70, 70, 7, NAVY)
    capsule(cx - 30, cy + 40, cx - 44, cy + 66, 9, GOLD_DK)
    capsule(cx + 30, cy + 40, cx + 44, cy + 66, 9, GOLD_DK)
    ellipse(cx - 38, cy - 46, 22, 16, GOLD)
    ellipse(cx + 38, cy - 46, 22, 16, GOLD)
    ellipse(cx, cy, 50, 50, RED_DK)
    ellipse(cx, cy, 44, 44, RED)
    ellipse(cx, cy, 36, 36, CREAM)
    for a in range(0, 360, 90):
        rad = math.radians(a)
        ellipse(cx + 29 * math.cos(rad), cy + 29 * math.sin(rad),
                3.4, 3.4, NAVY)
    capsule(cx, cy, cx, cy - 27, 6, NAVY)
    capsule(cx, cy, cx + 19, cy - 14, 6, NAVY)
    ellipse(cx, cy, 5, 5, RED)
    # presents waiting in the snow, candy cane stuck beside them
    gift(66, 918, 84, 66, RED, GOLD)
    gift(884, 910, 92, 72, C("#7a4fa3"), GOLD)
    capsule(636, 972, 636, 896, 17, CREAM)
    arc(662, 896, 26, 0, 180, 17, CREAM)
    for y in (922, 948):
        capsule(626, y, 646, y - 12, 9, RED)
    capsule(646, 876, 664, 864, 9, RED)
    # footprints trailing off
    for x, y in [(700, 884), (742, 906), (700, 928), (748, 950)]:
        ellipse_rot(x, y, 15, 8, 24, SNOW_DK)
    # falling snow, foreground
    rng = random.Random(99)
    for _ in range(130):
        x, y = rng.uniform(4, 1020), rng.uniform(4, 1010)
        r = rng.uniform(2.0, 5.0)
        ellipse(x, y, r, r, C("#ffffff"))


def save_png(path):
    # box-downsample 2x2 -> 1024x1024
    raw = bytearray()
    for y in range(W):
        raw.append(0)
        r0 = (2 * y) * DW * 3
        r1 = (2 * y + 1) * DW * 3
        for x in range(W):
            i0 = r0 + 6 * x
            i1 = r1 + 6 * x
            raw.append((buf[i0] + buf[i0 + 3] + buf[i1] + buf[i1 + 3]) // 4)
            raw.append((buf[i0 + 1] + buf[i0 + 4]
                        + buf[i1 + 1] + buf[i1 + 4]) // 4)
            raw.append((buf[i0 + 2] + buf[i0 + 5]
                        + buf[i1 + 2] + buf[i1 + 5]) // 4)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", W, W, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(png)


def main():
    draw_background()
    string_lights()
    draw_sleigh()
    draw_reindeer()
    draw_santa()
    draw_dream()
    draw_foreground()
    if len(sys.argv) > 1:
        out = sys.argv[1]
    elif os.path.isdir("/output"):
        out = "/output/entry.png"
    else:
        out = "entry.png"
    save_png(out)


if __name__ == "__main__":
    main()
