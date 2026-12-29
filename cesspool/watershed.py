"""The home page's watershed: the week's pools as basins on the ledges of a cliff, cleanest at the top, joined by rivers.

What is to scale: a basin's area is the blocks its owner mined, and the brown on its water is the sewage share of that
area. A river is tinted by the sewage share of everything on its own ledge and the ones above it. What is not: the
rivers and falls stand for the peer network every node shares. Who peers with whom is not public, so nothing here says it.

Drawn at build time as plain SVG, once for each of three widths (LAYOUTS), so it needs no script; site.css shows the one
that fits, colors it for the theme and moves the water."""
import math
import zlib

MIN_BLOCKS = 3   # fewer than this in the week and a name is in the count under the drawing instead
VIA = "DATUM miners via "
# css class, drawing width, px a basin is wide for the square root of its blocks, narrowest slot, falls to a ledge
LAYOUTS = [("wide", 1200, 16, 108, 3), ("mid", 720, 14, 108, 3), ("slim", 350, 9.5, 104, 2)]
FAR = {"wide": 2000, "mid": 400, "slim": 320}   # how far the rock and rivers run past the drawing on both sides, for windows wider than it
NAME_PX = 14.5   # site.css's .shed .nm
# hundredths of an em each character from space to ~ takes in it: Archivo at weight 740, width 104
EM = [int(x) for x in ("21 31 47 63 59 100 82 26 37 37 41 66 32 35 32 30 63 62 63 64 63 63 64 62 64 64 34 34 66 66 66 63 104 76 76 77 78 72 66 84 80 32 63 77 62 93 80 83 72 83 77 71 68 79 74 101 75 74 69 36 30 36 66 54 25 62 64 62 64 62 36 64 63 28 28 61 28 95 63 64 64 64 40 59 38 63 58 86 61 58 54 39 26 39 66").split()]
# the color of water by how brown it is: clear, green with algae, sludge
MURK = [(0, (53, 180, 220)), (.34, (84, 141, 120)), (.62, (121, 118, 54)), (1, (122, 76, 22))]


def rnd(*key):
    """0 to 1, the same for the same key in every build, so a page that did not change is not written again."""
    return (zlib.crc32(repr(key).encode()) & 0xffff) / 0xffff


def murk(share):
    """The color of water with this share of sewage: steep at first, so 2% can be told from none, all sludge from 20%."""
    m = min(1, (share / .2) ** .45)
    for (a, c), (b, d) in zip(MURK, MURK[1:]):
        if m <= b:
            return "#%02x%02x%02x" % tuple(round(x + (y - x) * (m - a) / (b - a)) for x, y in zip(c, d))


def long(text):
    """The width of a name on the drawing, in px."""
    return sum(EM[ord(c) - 32] if 32 <= ord(c) < 127 else 100 for c in text) * NAME_PX / 100


def short(text, width):
    """A name cut to fit, with an ellipsis if it lost anything; the link's label keeps all of it."""
    if long(text) <= width:
        return text
    while text and long(text + "\u2026") > width:
        text = text[:-1]
    return text.rstrip(" -") + "\u2026"


def band(share):
    """The depth, as a fraction of a half ellipse's, above which `share` of its area lies."""
    lo, hi = 0.0, 1.0
    for _ in range(30):
        u = (lo + hi) / 2
        if (u * math.sqrt(1 - u * u) + math.asin(u)) * 2 / math.pi < share:
            lo = u
        else:
            hi = u
    return hi


def ledges(slots, width, gap):
    """The slots (widths, in order) split into as few rows as they fit in, with the slack spread evenly."""
    n = len(slots)
    fits = lambda i, j: sum(slots[i:j]) + gap * (j - i - 1) <= width
    best = [(0, 0, None)] + [None] * n   # rows, sum of squared slack, where the last row starts
    for j in range(1, n + 1):
        for i in range(j - 1, -1, -1):
            if not fits(i, j) and j - i > 1:
                break
            slack = width - sum(slots[i:j]) - gap * (j - i - 1)
            c = (best[i][0] + 1, best[i][1] + slack * slack, i)
            if best[j] is None or c[:2] < best[j][:2]:
                best[j] = c
    rows, j = [], n
    while j:
        rows.append((best[j][2], j))
        j = best[j][2]
    return rows[::-1]


def wave(y, width, far, amp=2.6, step=80):
    """The top edge of a river, from past the left end of the drawing to past the right."""
    return f"M{-far} {y:.1f}q{step / 2:.0f} {-amp * 2:.1f} {step} 0t" + " ".join([f"{step} 0"] * (math.ceil((width + 2 * far) / step) - 1))


def fall(x, y0, y1, w, color):
    """A stream w wide from y0 down to the water at y1, a little wider at its foot, with foam where it lands."""
    a, b = w / 2, w / 2 * 1.25
    foam = "".join(f'<ellipse cx="{x + dx * w:.1f}" cy="{y1 + dy:.1f}" rx="{w * r:.1f}" ry="{w * r * .55:.1f}"/>' for dx, dy, r in ((-.5, 0, .42), (.45, 1, .46), (0, 2, .5)))
    run = "".join(f"M{x + k * w:.1f} {y0 + 4 + 9 * i:.1f}V{y1 - 3:.1f}" for i, k in enumerate((-.24, .06, .3)))
    return (f'<g><path fill="{color}" d="M{x - a:.1f} {y0:.1f}C{x - a:.1f} {y0 + 16:.1f} {x - b:.1f} {y0 + 20:.1f} {x - b:.1f} {y1:.1f}H{x + b:.1f}C{x + b:.1f} {y0 + 20:.1f} {x + a:.1f} {y0 + 16:.1f} {x + a:.1f} {y0:.1f}Z"/>'
            f'<path class="run" d="{run}"/><g class="mist">{foam}</g></g>')


FISH = '<g class="fish" transform="translate({x:.1f} {y:.1f}) scale({s:.2f})"><g><path d="M-8 0C-4-6 5-6 11 0C5 6-4 6-8 0Z"/><path d="M-6 0L-14-5.5Q-11.5 0-14 5.5Z"/><circle class="eye" cx="6.4" cy="-1.2" r="1.1"/></g></g>'
BONES = '<g class="bones" transform="translate({x:.1f} {y:.1f}) scale({s:.2f}) rotate(-7)"><path d="M-12 0H4M-8-4V4M-4-5.5V5.5M0-6V6M-12 0L-16-4.5M-12 0L-16 4.5"/><path class="skull" d="M4-5C9-5 12-2 13 1L10 1.6L12 3.4C10 5 7 5.4 4 5Z"/><circle class="eye" cx="7.6" cy="-1.4" r="1.2"/></g>'


def pine(x, y, h):
    return f'<path d="M{x:.0f} {y - h:.0f}l{h * .24:.1f} {h * .42:.1f}h{-h * .1:.1f}l{h * .2:.1f} {h * .4:.1f}h{-h * .27:.1f}v{h * .22:.1f}h{-h * .14:.1f}v{-h * .22:.1f}h{-h * .27:.1f}l{h * .2:.1f} {-h * .4:.1f}h{-h * .1:.1f}Z"/>'


def reeds(x, y, cls):
    a, b = 13 + 6 * rnd(cls, "a", x), 10 + 5 * rnd(cls, "b", x)
    return f'<path class="reed" d="M{x:.1f} {y + 1:.1f}q-1-7-3-{a:.0f}M{x + 3:.1f} {y + 1:.1f}q1-6 3-{b:.0f}M{x - 3:.1f} {y + 1:.1f}q-3-4-6-7"/>'


def draw(pools, layout, esc, pct, href):
    """One layout's SVG. pools: site.pool_stats' records, those with no sewage first, then by share."""
    cls, W, scale, slot, nfalls = layout
    far, gap = FAR[cls], 18 if W > 500 else 12
    items = []
    for p in pools:
        name, via = (p["pool"][len(VIA):], True) if p["pool"].startswith(VIA) else (p["pool"], False)
        w = scale * math.sqrt(p["blocks"])
        most = 156 if W > 500 else slot
        s = max(slot, w + 10, min(most, long(name) + 4))
        items.append({"p": p, "name": name, "via": via, "w": w, "d": w * .42, "slot": s})
    clean = sum(not i["p"]["sn"] for i in items)
    rows = []
    for a, b in ((0, clean), (clean, len(items))):
        part = items[a:b]
        for k, (i, j) in enumerate(ledges([x["slot"] for x in part], W, gap)):
            rows.append((part[i:j], ("Not one sewage transaction" if a < clean else "Some sewage, the least first") if k == 0 else ""))
    y, sw, bw = 112.0, 0, 0
    rock, rivers, basins, falls = [], [], [], []
    ridge = 44
    for r, (row, head) in enumerate(rows):
        free = (W - sum(x["slot"] for x in row)) / (len(row) + 1)
        gaps, x = [], 0.0
        for it in row:
            gaps.append(x + free / 2)
            it["x"] = x + free + it["slot"] / 2
            x += free + it["slot"]
        gaps.append(x + free / 2)
        sw += sum(it["p"]["sw"] for it in row)
        bw += sum(it["p"]["w"] for it in row)
        mk = murk(sw / bw if bw else 0)
        low = max(it["d"] + 24 + (60 if it["via"] else 46) for it in row)
        after = rows[r + 1][1] if r + 1 < len(rows) else ""
        y2 = y + low + (52 if after else 34)
        # the rock face under this ledge, in the shadow of its lip, with a seam under the names
        seam = f"M{-far} {y2 - (39 if after else 25):.0f}" + "".join(f"q100 {8 * rnd(cls, r, k) - 4:.0f} 200 0" for k in range(math.ceil((W + 2 * far) / 200)))
        rock.append(f'<rect class="lip" x="{-far}" y="{y:.1f}" width="{W + 2 * far}" height="{min(64, y2 - y):.1f}" fill="url(#lip-{cls})"/><path class="seam" d="{seam}"/>')
        rivers.append(f'<g><path fill="{mk}" d="{wave(y, W, far)}V{y + 11:.1f}H{-far}Z"/><path class="top" d="{wave(y, W, far)}"/><path class="flow{" back" if r % 2 else ""}" d="M{-far} {y + 6:.1f}H{W + far}"/></g>')
        if head:
            rivers.append(f'<text class="hd" x="0" y="{y - (16 if r else 26):.1f}">{head}</text>')
        for it in row:
            p, cx, rx, d = it["p"], it["x"], it["w"] / 2, it["d"]
            x0, x1 = cx - rx, cx + rx
            brown, deep = "", 0
            if p["sn"]:
                u = max(band(min(.9999, p["share"])), min(.9, 1.6 / d))    # never thinner than can be seen
                deep, half = u * d, rx * math.sqrt(1 - u * u)
                brown = f'<path class="br" d="M{x0:.1f} {y:.1f}A{rx:.1f} {d:.1f} 0 0 0 {cx - half:.1f} {y + deep:.1f}H{cx + half:.1f}A{rx:.1f} {d:.1f} 0 0 0 {x1:.1f} {y:.1f}Z"/>'
            bowl = f"M{x0:.1f} {y:.1f}A{rx:.1f} {d:.1f} 0 0 0 {x1:.1f} {y:.1f}"
            t = min(11, d / 2)                       # the lip is open where the river runs in
            lip = rx * math.sqrt(1 - (t / d) ** 2)
            rim = f"M{cx - lip:.1f} {y + t:.1f}A{rx:.1f} {d:.1f} 0 0 0 {cx + lip:.1f} {y + t:.1f}"
            life = ""
            if not p["sn"] or p["share"] >= .04:
                life = (BONES if p["sn"] else FISH).format(x=cx, y=y + deep + (d - deep) * .46, s=min(1.7, it["w"] / 46))
                life += reeds(x0 - 7, y, cls) if not p["sn"] else "".join(f'<path class="stink" d="M{cx + k * min(24, rx * .7):.1f} {y - 7:.1f}q-5-4 0-8t0-8"/>' for k in (-1, 0, 1))
            ty, lines = y + d + 24, []
            if it["via"]:
                lines.append(f'<text class="via" x="{cx:.1f}" y="{ty - 3:.1f}">DATUM miners via</text>')
                ty += 13
            fit = short(it["name"], it["slot"] + max(0, free - 30))     # clear of a fall on either side
            lines.append(f'<text class="nm" x="{cx:.1f}" y="{ty:.1f}">{esc(fit)}</text>')
            say = pct(p["share"], 1) if p["sn"] else "No sewage"
            many = f'{p["blocks"]} blocks'
            lines.append(f'<text class="sh {"bad" if p["sn"] else "good"}" x="{cx:.1f}" y="{ty + 17:.1f}">{say}</text><text class="via" x="{cx:.1f}" y="{ty + 33:.1f}">{many}</text>')
            basins.append(f'<a href="{href(p["pool"])}" aria-label="{esc(p["pool"])}: {many}, {say if not p["sn"] else say + " sewage"}">'
                          f'<rect class="hit" x="{cx - it["slot"] / 2:.1f}" y="{y - 6:.1f}" width="{it["slot"]:.1f}" height="{ty + 40 - y:.1f}"/><path fill="{murk(p["share"])}" d="{bowl}Z"/><path fill="url(#deep-{cls})" d="{bowl}Z"/>{brown}{life}<path class="rim" d="{rim}"/>{"".join(lines)}</a>')
        # the falls to the next river, in the gaps between the basins, clear of the next ledge's heading
        ok = [g for g in gaps if not (after and g < 240 * min(1, W / 480))] or gaps[-1:]
        pick = sorted({ok[min(len(ok) - 1, int((k + (.3 if r % 2 else .7)) * len(ok) / nfalls))] for k in range(nfalls)})
        room = free if W > 500 else max(free, 10)
        for g in pick + [-90 - 170 * rnd(cls, r, "l"), W + 90 + 170 * rnd(cls, r, "r")]:
            falls.append(fall(g, y + 7, y2, min(room * .8, (15 if W > 500 else 8) + 11 * rnd(cls, r, int(g))), mk))
        y = y2
    # springs out of the rock over the first river, pines on the ridge, and the water the last falls land in
    top = [W * f + 40 * rnd(cls, "s", f) for f in {"wide": (.2, .47, .8), "mid": (.44, .8), "slim": (.74,)}[cls]] + [-190, W + 210]
    holes = "".join(f'<ellipse cx="{x:.1f}" cy="{74:.0f}" rx="13" ry="8"/>' for x in top)
    springs = "".join(fall(x, 74, 112, 13, murk(0)) for x in top)
    hill = f"M{-far} {ridge}" + "".join(f"q100 {-30 * rnd('h', k):.0f} 200 0" for k in range(math.ceil((W + 2 * far) / 200)))
    trees = "".join(pine(x, ridge - 2, 15 + 21 * rnd("t", x)) for x in range(-700, W + 700, 47) if rnd("u", x) < .5)
    bottom = y
    return (f'<svg class="{cls}" viewBox="0 0 {W} {bottom + 14:.0f}" role="group" aria-label="The week\'s pools, the cleanest at the top"><defs>'
            f'<linearGradient id="lip-{cls}" x1="0" x2="0" y1="0" y2="1"><stop class="k1"/><stop class="k2" offset="1"/></linearGradient>'
            f'<linearGradient id="deep-{cls}" x1="0" x2="0" y1="0" y2="1"><stop class="d1"/><stop class="d2" offset="1"/></linearGradient></defs>'
            f'<g class="pines">{trees}</g><path class="face" d="{hill}V{bottom + 4:.1f}H{-far}Z"/>{"".join(rock)}<g class="hole">{holes}</g>{springs}{"".join(falls)}{"".join(rivers)}{"".join(basins)}'
            f'<path class="end" d="{wave(bottom, W, far, 4)}V{bottom + 16:.1f}H{-far}Z"/><path class="top" d="{wave(bottom, W, far, 4)}"/></svg>')


def section(stats, esc, pct, href, plural):
    """The drawing in its three widths and the line under it, or nothing in a week nobody had MIN_BLOCKS."""
    big = sorted((p for p in stats if p["blocks"] >= MIN_BLOCKS), key=lambda p: (p["sn"] > 0, p["share"] if p["sn"] else -p["blocks"], -p["blocks"], p["pool"]))
    if not big:
        return ""
    few = [p for p in stats if p["blocks"] < MIN_BLOCKS]
    rest = f' {plural(len(few), "more name")} mined one or two blocks, {sum(not p["sn"] for p in few)} of them with no sewage.' if few else ""
    return (f'<div class="shed">{"".join(draw(big, l, esc, pct, href) for l in LAYOUTS)}</div>'
            f'<p class="small muted shedkey">A basin is as big as the blocks it stands for, and the brown on it is the share that was sewage. Fish where there was none, bones from 4% up. '
            f'The rivers are the peer network that joins every node, tinted by the sewage mined above them. Who peers with whom is not public, so the links are drawn, not measured.{rest}</p>')
