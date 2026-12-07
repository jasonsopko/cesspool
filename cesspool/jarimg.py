"""The latest sample's glass jar, rendered on the server to a PNG: no WebGL in the visitor's browser.

This is the fragment shader of static/glass.js's jar worked through with numpy, one array element per pixel, for
one still moment: the jar at rest, turned the way the page turned it, waves at their resting height. The camera,
the light, the colors and the constants are the shader's; the bubbles are placed here (see Jar). Rendered at twice
the size the page shows it (400 x 360 CSS pixels), once for the dark theme and once for the light, since the two
differ in the edge color, the floor's shadow, the glow under the jar and the ground behind it. site.strip_jars draws
the home page strip's jars with it too: part of the canvas at a smaller scale, over the page's own ground.

The shader wrote premultiplied color over a transparent canvas, and some of it adds light (C can exceed 1 - T: the
glass sheen, the glow on the floor), which a browser adds to whatever is behind the canvas. A PNG holds straight
alpha, which cannot add light to every ground at once, so each pixel's alpha and color are set to give, over the
theme's ground, what the shader drew over it, to within a level of 255 (see the end of render). Over the sample
box's gradient on a desktop page the two differ by at most 3 of 255.
"""
import struct
import zlib

import numpy as np

F = np.float32
CSS_W, CSS_H = 400, 360          # the canvas glass.js drew, in CSS pixels
SCALE = 2                         # pixels per CSS pixel in the PNG
PITCH = 0.50
YAW = np.pi / 4                   # the turn the jar rests at
TIME = 2.0                        # the moment the waves and the light are drawn at
LIGHT = (-0.55, 0.78, 0.30)       # fixed to the view, turned into the jar's frame below
# The edge color is site.css's --faint. The ground is the sample box's gradient behind the jar, averaged over the
# jar: it runs from #0e1a1e to #172a30 in the dark theme and from #f3f6f4 to #f6f8f7 in the light.
THEMES = {"dark": {"edge": "#5d757b", "dark": 1.0, "ground": "#122227"},
          "light": {"edge": "#8a9a9c", "dark": 0.0, "ground": "#f4f7f5"}}


def rgb(h):
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)], F)


def fract(x):
    return x - np.floor(x)


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def dot3(a, b):
    return a[..., 0] * b[..., 0] + a[..., 1] * b[..., 1] + a[..., 2] * b[..., 2]


def norm3(a):
    return a / np.sqrt(dot3(a, a))[..., None]


def hash3(p):
    p = fract(p * F(0.3183099) + F(0.1)) * F(17.0)
    return fract(p[..., 0] * p[..., 1] * p[..., 2] * (p[..., 0] + p[..., 1] + p[..., 2]))


def noise(x):
    i = np.floor(x)
    f = fract(x)
    f = f * f * (F(3.0) - F(2.0) * f)
    def h(dx, dy, dz):
        return hash3(i + np.array([dx, dy, dz], F))
    mix = lambda a, b, t: a + (b - a) * t
    fx, fy, fz = f[..., 0], f[..., 1], f[..., 2]
    return mix(mix(mix(h(0, 0, 0), h(1, 0, 0), fx), mix(h(0, 1, 0), h(1, 1, 0), fx), fy),
               mix(mix(h(0, 0, 1), h(1, 0, 1), fx), mix(h(0, 1, 1), h(1, 1, 1), fx), fy), fz)


class Jar:
    """One block's uniforms, as glass.js set them for a jar at rest."""

    def __init__(self, fill, sew, clean, sludge, lid, theme, height):
        self.level = F(-1 + 2 * min(fill, 0.998))
        self.blue = F(self.level - 2 * sew)
        room = min(self.level + 1, 1 - self.level, max(0.0, self.level - self.blue) + (fill - sew) * 2) * 0.45
        self.amp = F(min(0.012, room * 0.5))          # the waves' resting height
        self.tilt = np.array([0.0, 0.0], F)
        self.time = F(TIME)
        self.clean, self.sludge, self.lid = rgb(clean), rgb(sludge), rgb(lid)
        th = THEMES[theme]
        self.edge, self.dark, self.ground = rgb(th["edge"]), th["dark"], rgb(th["ground"])
        ll = float(np.sqrt(sum(c * c for c in LIGHT)))
        cy, sy = np.cos(YAW), np.sin(YAW)
        lx = (LIGHT[0] * cy + LIGHT[2] * sy) / ll
        lz = (-LIGHT[0] * sy + LIGHT[2] * cy) / ll
        self.light = np.array([lx, LIGHT[1] / ll, lz], F)
        self.light2 = np.array([-lx * 0.55, -lz * 0.55], F)
        # Ten bubbles in the clean water, the same for a block every time it is drawn (seeded by its height).
        # Their radii, 0.05 to 0.085 of the jar's half width, are larger than glass.js's 0.03 to 0.065 because its
        # sphere test (see render) drew bubbles larger than their radius in SwiftShader, the WebGL the look was chosen
        # in. Measured by area there, glass.js's came out 0.066 to 0.086 in radius; these come out 0.046 to 0.079.
        self.bub = np.zeros((10, 4), F)
        clean_top = float(self.blue) - 0.06
        if clean_top + 1 >= 0.25:
            rnd = np.random.default_rng(height)
            for k in range(10):
                r = 0.05 + rnd.random() * 0.035
                lo, hi = -0.95 + r, clean_top - r
                if hi > lo:
                    self.bub[k] = (rnd.uniform(-0.78, 0.78), rnd.uniform(lo, hi), rnd.uniform(-0.78, 0.78), r)

    def surf(self, xz):
        x, z, t = xz[..., 0], xz[..., 1], self.time
        w = (F(0.50) * np.sin(F(3.1) * x + F(1.9) * t) * np.cos(F(2.6) * z - F(1.4) * t)
             + F(0.30) * np.sin(F(5.3) * (F(0.8) * x + F(0.6) * z) + F(2.7) * t) * np.cos(F(1.7) * z)
             + F(0.20) * np.sin(F(7.1) * (F(0.9) * z - F(0.4) * x) - F(3.3) * t) * np.cos(F(2.3) * x))
        return self.level + self.tilt[0] * x + self.tilt[1] * z + self.amp * w

    def iface(self, xz):
        return self.surf(xz) - (self.level - self.blue)


def ridge(p, t, d, fi):
    e = np.array([-d[1], d[0]], F)
    a = (p[..., 0] * d[0] + p[..., 1] * d[1]) * F(4.6 + 1.1 * fi) + t * F(0.8 + 0.25 * fi) \
        + F(1.4) * np.sin((p[..., 0] * e[0] + p[..., 1] * e[1]) * F(2.9 + fi) - F(0.6) * t)
    return (F(1.0) - np.abs(np.sin(a))) ** 7


DIRS = [(0.921061, 0.389418), (-0.795119, 0.606454), (-0.132003, -0.991249)]


def caust(p, t):
    return (ridge(p, t, DIRS[0], 0.0) + ridge(p, t, DIRS[1], 1.0) + ridge(p, t, DIRS[2], 2.0)) / F(3.0)


def edge_at(p, w):
    a = F(1.0) - np.abs(p)
    lo = a.min(axis=-1)
    mid = a.sum(axis=-1) - lo - a.max(axis=-1)
    return F(1.0) - smoothstep(F(0.0), w, mid)


def face_n(p):
    a = np.abs(p)
    n = np.zeros_like(p)
    x = (a[:, 0] > a[:, 1]) & (a[:, 0] > a[:, 2])
    y = ~x & (a[:, 1] > a[:, 2])
    z = ~x & ~y
    n[x, 0] = np.sign(p[x, 0]); n[y, 1] = np.sign(p[y, 1]); n[z, 2] = np.sign(p[z, 2])
    return n


def render(fill, sew, clean, sludge, lid, theme, height, scale=SCALE, ground=None, box=None):
    """RGBA bytes (straight alpha), CSS_W * scale wide, CSS_H * scale high, top row first. With `box`, (x, y, w, h)
    in whole pixels of that canvas, only that part of it, w wide and h high. With `ground`, a color, the alpha is
    set for that ground in place of the theme's (see the end)."""
    J = Jar(fill, sew, clean, sludge, lid, theme, height)
    if ground:
        J.ground = rgb(ground)
    W, H = CSS_W * scale, CSS_H * scale
    x0, y0, BW, BH = box or (0, 0, round(W), round(H))
    px = F(4.3 / H)
    ys, xs = np.mgrid[y0:y0 + BH, x0:x0 + BW].astype(F)
    fx = (xs + F(0.5) - F(0.5 * W)) * px                   # gl_FragCoord.x, from the left
    fy = ((F(H) - ys - F(0.5)) - F(0.5 * H)) * px          # gl_FragCoord.y, from the bottom
    fx, fy = fx.ravel(), fy.ravel()
    N = fx.size
    cy, sy, cp, sp = np.cos(YAW), np.sin(YAW), np.cos(PITCH), np.sin(PITCH)
    back = np.array([cp * sy, sp, cp * cy], F)
    fwd = -back
    right = np.cross(fwd, [0.0, 1.0, 0.0]).astype(F); right /= np.linalg.norm(right)
    up = np.cross(right, fwd).astype(F)
    ro = back * F(8.0) + right * fx[:, None] + up * (fy[:, None] + F(0.18))
    rd = fwd
    C = np.zeros((N, 3), F)
    T = np.ones(N, F)
    w = F(1.3) * px

    inv = F(1.0) / rd
    t0 = (F(-1.0) - ro) * inv
    t1 = (F(1.0) - ro) * inv
    tN = np.minimum(t0, t1).max(axis=1)
    tF = np.maximum(t0, t1).min(axis=1)
    inside = (tF > tN) & (tF > 0)
    I = np.nonzero(inside)[0]
    ro_i, tN_i, tF_i = ro[I], tN[I], tF[I]
    Ci, Ti = C[I], T[I]
    pN = ro_i + rd * tN_i[:, None]
    pF = ro_i + rd * tF_i[:, None]
    nN = face_n(pN)
    fres = (F(1.0) - np.abs(nN @ rd)) ** 3
    lit = np.maximum(nN @ J.light, 0)
    top_face = nN[:, 1] != 0
    shade = np.where(top_face, F(1.0), F(0.78) + F(0.3) * lit)
    tang = np.where(top_face[:, None], np.array([1.0, 0.0, 0.0], F), np.stack([nN[:, 2], np.zeros_like(lit), -nN[:, 0]], 1))
    u = (pN * tang).sum(1)
    streak = (smoothstep(F(0.10), F(0.0), np.abs(u + F(0.62))) * F(0.9) + smoothstep(F(0.035), F(0.0), np.abs(u + F(0.38))) * F(0.7)) \
        * (lit >= F(0.01)) * (F(1.0) - np.abs(nN[:, 1]))
    film = F(0.045) + F(0.16) * fres
    Ci += Ti[:, None] * np.array([0.85, 0.95, 1.0], F) * (film + F(0.22) * streak * lit)[:, None]
    Ti *= F(1.0) - film * F(0.6)
    eN = edge_at(pN, w)
    Ci += Ti[:, None] * J.edge * (eN * F(0.9))[:, None]
    Ti *= F(1.0) - eN * F(0.9)

    at = lambda t: ro_i + rd * t[:, None]
    thick = F(max(float(J.level - J.blue), 0.0))
    n = I.size
    tS = np.full(n, -1.0, F)
    tI = np.full(n, -1.0, F)
    if J.level > -0.999:
        ds = (tF_i - tN_i) / F(32.0)
        s0, i0 = tN_i.copy(), tN_i.copy()
        pe = at(tN_i)
        se = J.surf(pe[:, [0, 2]])
        s1 = np.where(pe[:, 1] < se, tN_i, F(-1.0))
        i1 = np.where(pe[:, 1] < se - thick, tN_i, F(-1.0))
        for i in range(1, 33):
            a = tN_i + ds * F(i)
            pa = at(a)
            sa = J.surf(pa[:, [0, 2]])
            ns, ni = s1 < 0, i1 < 0
            under, under_i = pa[:, 1] < sa, pa[:, 1] < sa - thick
            s1 = np.where(ns & under, a, s1); s0 = np.where(ns & ~under, a, s0)
            i1 = np.where(ni & under_i, a, i1); i0 = np.where(ni & ~under_i, a, i0)
        for lo, hi, fn in ((s0, s1, J.surf), (i0, i1, J.iface)):
            m = hi > tN_i
            for _ in range(8):
                mid = F(0.5) * (lo + hi)
                pm = at(mid)
                above = pm[:, 1] - fn(pm[:, [0, 2]]) > 0
                lo[:] = np.where(m & above, mid, lo)
                hi[:] = np.where(m & ~above, mid, hi)
        tS = s1
        tI = i1 if thick > 0 else s1
        L = np.nonzero(tS > tN_i)[0]          # came down through the surface: light it in the grade's color
        if L.size:
            ps = at(tS)[L]
            e = F(0.02)
            h0 = J.surf(ps[:, [0, 2]])
            nx = -(J.surf(ps[:, [0, 2]] + np.array([e, 0], F)) - h0) / e
            nz = -(J.surf(ps[:, [0, 2]] + np.array([0, e], F)) - h0) / e
            nn = norm3(np.stack([nx, np.ones_like(nx), nz], 1))
            fr = F(0.03) + F(0.97) * (F(1.0) - np.maximum(nn @ (-rd), 0)) ** 5
            hv = (J.light - rd); hv = hv / np.linalg.norm(hv)
            nh = np.maximum(nn @ hv, 0)
            spec, glint = nh ** 90, nh ** 14
            top = J.lid * (F(0.78) + F(0.22) * nn[:, 1])[:, None] + (F(1.6) * spec + F(0.18) * glint + F(0.35) * fr)[:, None]
            Ci[L] += Ti[L, None] * F(0.62) * top
            Ti[L] *= F(0.38)

    def seg(a, b, sel, sludge):
        """One stretch from a to b, for the pixels in sel (indexes into the inside set)."""
        k = sel[(b[sel] > a[sel])]
        if not k.size:
            return
        aa, bb = a[k], b[k]
        if sludge:
            p = ro_i[k] + rd * (aa + np.minimum(F(0.5) * (bb - aa), F(0.05)))[:, None]
            m = noise(p * F(3.1) + np.array([0.0, J.time * 0.06, J.time * 0.04], F))
            g = noise(p * F(17.0) + J.time * F(0.03))
            c = J.sludge * ((F(0.78) + F(0.55) * m) * (F(0.82) + F(0.3) * g) * shade[k])[:, None]
            al = F(1.0) - np.exp(-(F(6.5) + F(5.0) * m) * (bb - aa))
        else:
            Lg = np.minimum(bb - aa, F(0.32))
            p = ro_i[k] + rd * (aa + F(0.5) * Lg)[:, None]
            p1 = ro_i[k] + rd * (aa + F(0.2) * Lg)[:, None]
            p2 = ro_i[k] + rd * (aa + F(0.8) * Lg)[:, None]
            depth = np.maximum(J.surf(p[:, [0, 2]]) - p[:, 1], 0)
            ca = F(0.5) * (caust(p1[:, [0, 2]] * F(0.85) + (p1[:, 1] * F(0.35))[:, None], J.time)
                           + caust(p2[:, [0, 2]] * F(0.85) + (p2[:, 1] * F(0.35))[:, None], J.time))
            c = J.clean * ((F(0.80) + F(0.14) * (F(1.0) - np.clip(depth * F(0.5), 0, 1))) * shade[k])[:, None] \
                + np.array([0.9, 1.0, 1.0], F) * (ca * F(0.5) * np.exp(-depth * F(0.8)))[:, None]
            al = F(1.0) - np.exp(F(-3.2) * (bb - aa))
        Ci[k] += (Ti[k] * al)[:, None] * c
        Ti[k] *= F(1.0) - al

    S = np.nonzero(tS >= 0)[0]
    if S.size:
        tC = np.where(tI >= 0, np.maximum(tI, tS), tF_i)
        sm = np.minimum(tS + F(0.10), tC)
        seg(tS, sm, S, True)
        seg(sm, tC, S, True)
        tb = np.full(n, 1e9, F)
        bc = np.zeros((n, 3), F)
        for b in J.bub:
            if b[3] <= 0:
                continue
            # Where the ray meets the bubble, from the distance between the bubble's center and the ray. The shader
            # takes it as pb * pb - q, two numbers near 64 (the ray starts 8 out) subtracted, and in SwiftShader that
            # draws a bubble larger than its radius, by more the smaller it is (see Jar). Written this way, the same
            # shader in SwiftShader draws each bubble at its radius, as this does.
            oc = ro_i - b[:3]
            pb = oc @ rd
            perp = oc - pb[:, None] * rd
            hh = b[3] * b[3] - (perp * perp).sum(1)
            ok = hh > 0
            tk = np.where(ok, -pb - np.sqrt(np.maximum(hh, 0)), F(-1.0))
            bp = at(tk)
            ok &= (tk >= tC) & (tk < tF_i) & (tk < tb) & (tS >= 0) & (bp[:, 1] < J.iface(bp[:, [0, 2]]) - b[3])
            tb = np.where(ok, tk, tb)
            bc[ok] = b[:3]
        fEnd = np.minimum(tb, tF_i)
        e1 = np.minimum(tC + F(0.12), fEnd)
        e2 = np.minimum(tC + F(0.45), fEnd)
        seg(tC, e1, S, False)
        seg(e1, e2, S, False)
        seg(e2, fEnd, S, False)
        B = S[tb[S] < tF_i[S]]
        if B.size:
            bp = at(tb)[B]
            bn = norm3(bp - bc[B])
            rim = (F(1.0) - np.abs(bn @ rd)) ** 2
            hv = (J.light - rd); hv = hv / np.linalg.norm(hv)
            hl = np.maximum(bn @ hv, 0) ** 30
            Ci[B] += Ti[B, None] * (np.array([0.92, 1.0, 1.0], F) * (F(0.15) + F(0.8) * rim)[:, None] + (hl * F(1.2))[:, None]) * F(0.85)
            Ti[B] *= F(0.55)
            seg(tb, tF_i, B, False)

    eF = edge_at(pF, w)
    Ci += Ti[:, None] * J.edge * (eF * F(0.55))[:, None]
    Ti *= F(1.0) - eF * F(0.55)
    filmB = F(0.035)
    Ci += Ti[:, None] * np.array([0.85, 0.95, 1.0], F) * filmB
    Ti *= F(1.0) - filmB * F(0.6)
    C[I], T[I] = Ci, Ti

    if rd[1] < 0:                                         # the floor under the jar: its shadow, and the glow
        tf = (F(-1.0) - ro[:, 1]) / rd[1]
        pf = ro + rd * tf[:, None]
        q = pf[:, [0, 2]] - J.light2
        dq = np.abs(q) - F(1.0)
        d = np.sqrt((np.maximum(dq, 0) ** 2).sum(1)) + np.minimum(dq.max(1), 0)
        sh = smoothstep(F(0.55), F(-0.25), d)
        full = np.clip((J.level + 1) * 0.5, 0, 1)
        sew_ = np.clip((J.level - J.blue) * 0.5, 0, 1)
        dark = sh * F((0.16 + 0.22 * full + 0.45 * sew_) * (1.0 if J.dark > 0.5 else 0.75))
        if J.dark > 0.5:
            glow = sh * smoothstep(F(0.2), F(-0.6), d) * caust(q * F(0.9), J.time * F(0.8)) \
                * F(np.clip((J.blue + 1) * 0.5, 0, 1) * (1 - 0.9 * sew_ / max(full, 0.001)))
            C += (T * glow * F(0.42))[:, None] * J.clean
        T *= F(1.0) - dark

    # Straight alpha. want is what the shader drew over the theme's ground g; the alpha is the shader's own (1 - T),
    # raised where a color in 0..1 at that alpha cannot reach want: brightening g to want takes at least
    # (want - g) / (1 - g), darkening it at least (g - want) / g. The color is then the one that gives want over g.
    g = J.ground
    want = np.clip(C + T[:, None] * g, 0, 1)
    need = np.maximum((want - g) / (F(1.0) - g), (g - want) / g).max(1)
    a = np.clip(np.maximum(F(1.0) - T, need), 0, 1)
    col = np.where(a[:, None] > 0, g + (want - g) / np.maximum(a, F(1e-6))[:, None], 0)
    out = np.empty((N, 4), np.uint8)
    out[:, :3] = np.clip(col * 255 + 0.5, 0, 255).astype(np.uint8)
    out[:, 3] = np.clip(a * 255 + 0.5, 0, 255).astype(np.uint8)
    return BW, BH, out.reshape(BH, BW, 4)


def png(W, H, rgba):
    """A PNG file's bytes: 8-bit RGBA, every row filtered by its left neighbor (type 1), zlib at level 9."""
    rows = rgba.astype(np.int16)
    sub = rows.copy()
    sub[:, 1:] -= rows[:, :-1]
    raw = b"".join(b"\x01" + (sub[y] & 0xFF).astype(np.uint8).tobytes() for y in range(H))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
