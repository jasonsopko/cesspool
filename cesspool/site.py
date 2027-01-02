"""Render cesspool.lol as static files from the block records."""
import bisect, collections, datetime, functools, gzip, hashlib, html, json, math, os, re, shutil, subprocess, tempfile, textwrap, time, traceback

from . import address, api, classify, found, miner, txdetail, watershed
from .types import TYPES, info, KNOTS, PLUMB, NONE, ALLOWED, NOT_SPAM, KNOWN, DATACARRIER

HOME = os.environ.get("CESSPOOL_HOME", os.path.expanduser("~/.cesspool"))
BLOCKS = f"{HOME}/blocks"
TXD = f"{HOME}/txd"
INDEX = f"{HOME}/index.json"
OG_DRAWN = f"{HOME}/og.json"   # sha256 of the SVG behind each share image; delete it to draw every card again
API_PENDING = f"{HOME}/api-pending.json"  # the API thousands a build died in (api.py)
SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILTERS = os.environ.get("PLUMB_FILTERS", os.path.expanduser("~/src/plumb/plumb/filters.json"))
SITE = "https://cesspool.lol"
PLUMB_REPO = "https://github.com/plumb-node/plumb"
PLUMB_RELEASE = "https://github.com/plumb-node/plumb/releases/latest"
INSTALLER = "https://github.com/jasonsopko/knots-datum-node"
PLUMB_TAG = "v29.5.1.knots20260508.plumb18"
PLUMB_NAME = "Plumb 18"
PLUMB_VERSION = f"{PLUMB_NAME} ({PLUMB_TAG})"  # the release the verdicts come from, as a page names it
KNOTS_NAME = "Knots 29.5.1"
DATACARRIER_SIZE = {"knots": 83, "plumb": 42}  # each one's default -datacarriersize; Plumb went back to 42 in plumb7
MAXSCRIPTSIZE_DEFAULT = 1650  # the Knots and Plumb default -maxscriptsize
DUSTRELAYFEE_DEFAULT = 3000  # the default -dustrelayfee, in sat/kvB
MIN_USEFUL_SCRIPT_LIMIT = 520  # plumb-check offers no -maxscriptsize below this
BYTESPERSIGOPSTRICT_DEFAULT = 20  # the Knots and Plumb default -bytespersigopstrict
MAX_USEFUL_SIGOP_STRICT = 55  # plumb-check offers no -bytespersigopstrict above this
MAX_DUST_RATE = 100000  # plumb-check searches -dustrelayfee up to this, in sat/kvB
RUN_MAX_VALUE = 353  # knots#389's DATA_OUTPUT_RUN_MAX_VALUE since plumb11, 546 before: P2WSH outputs at one value up to this count as data when they pay three or more different scripts
FORK = 961640

GRADES = [  # key, label, css
    ("pristine", "Pristine", "g-pristine"),
    ("tainted", "Tainted", "g-tainted"),
    ("foul", "Foul", "g-foul"),
    ("raw", "Raw sewage", "g-raw"),
]
GRADE = {k: (label, cls) for k, label, cls in GRADES}
WINDOWS = [("24h", "24 hours", 86400, 3), ("7d", "7 days", 7 * 86400, 10),
           ("30d", "30 days", 30 * 86400, 20), ("all", "Since the fork", None, 30)]

esc = html.escape


def prose(text):
    """Escape, then set `backticked` spans in code."""
    parts = esc(text).split("`")
    return "".join(f"<code>{x}</code>" if i % 2 else x for i, x in enumerate(parts))


def plural(k, word):
    return f"{n(k)} {word}{'' if k == 1 else 's'}"


# ---------------------------------------------------------------- numbers

def n(x):
    return f"{x:,}"


def btc(sats, places=4):
    return f"{sats / 1e8:,.{places}f}"


def pct(x, places=1):
    if x == 0:
        return "0%"
    if x < 0.001:
        return "<0.1%"
    shown = f"{x * 100:.{places}f}%"
    if x < 1 and shown.startswith("100"):
        # anything short of all of it never reads 100%
        return f"{math.floor(x * 100 * 10**places) / 10**places:.{places}f}%"
    return shown


def size(b):
    if b >= 1e6:
        return f"{b / 1e6:.2f} MB"
    if b >= 1e3:
        return f"{b / 1e3:.1f} kB"
    return f"{b} B"


def mb(b):
    """Bytes as megabytes of 1,000,000 bytes, the unit every sewage volume is given in: two places under 10 MB, one
    from there up."""
    if not b:
        return "0 MB"
    x = b / 1e6
    return f"{x:.2f} MB" if x < 9.995 else f"{x:,.1f} MB"


def utc(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def tm(t, ago=True):
    return f'<time data-t="{t}"{" data-ago" if ago else ""}>{utc(t)}</time>'


# ---------------------------------------------------------------- grading

GRADE_VERSION = 2  # bump when grade() changes: load_index then regrades every stored summary
GRADER_VERSION = f"{PLUMB_TAG}+g{GRADE_VERSION}"  # the API's grader_version: the release and the grade() behind every grade


def grade(sn, share):
    """Pristine is a block with no sewage, what a Plumb node at its defaults builds. Small notes inside the
    data allowance are gray water: the block page counts them, the grade does not."""
    if sn == 0:
        return "pristine"
    if share < 0.01:
        return "tainted"
    if share < 0.10:
        return "foul"
    return "raw"


LETTER_STEPS = [(0.0005, "A"), (0.0025, "B"), (0.01, "C"), (0.04, "D")]  # share of block weight below which


def letter(share, blocks_with):
    """Pool grade over a window: share of block weight that is sewage."""
    for below, L in LETTER_STEPS:
        if share < below:
            return L
    return "F"


LETTER_TEXT = {"A": "Clean tap", "B": "Mostly clean", "C": "Needs work", "D": "Polluter", "F": "Open sewer"}


# ---------------------------------------------------------------- summaries

def rejected(reasons):
    return any(classify.DATA_REASONS.match(r) for r in reasons)


def summarize(rec):
    ty = {}
    sbk = {}  # sewage by kind: {kind id: weight of the block's sewage txs filed under it}, the API's sewage_by_kind
    szk = {}  # the same in bytes as a node stores them, the API's sewage_size_by_kind
    top = None
    for s in rec["spam"]:
        t = s["types"][0] if s["types"] else "unknown"
        e = ty.setdefault(t, [0, 0, 0, 0, 0, 0, 0])  # n, data, core, knots, plumb, sewage n, missed n
        e[0] += 1
        e[1] += s["data"]
        e[2] += rejected(s["v"]["core"])
        e[3] += rejected(s["v"]["knots"])
        e[4] += rejected(s["v"]["plumb"])
        e[5] += s["tier"] == "sewage"
        e[6] += bool(s["missed"])
        if s["tier"] == "sewage":
            sbk[t] = sbk.get(t, 0) + s["w"]
            szk[t] = szk.get(t, 0) + s["size"]
        if s["tier"] == "sewage" and (top is None or s["data"] > top[2]):
            top = [s["txid"], t, s["data"]]
    sw = rec["sewage"]["w"]
    share = sw / rec["w"] if rec["w"] else 0
    plumb_stops = sum(1 for s in rec["spam"] if s["tier"] == "sewage" and rejected(s["v"]["plumb"]))
    # The sewage Plumb refuses: how much of it Knots relays (gives no reason against at all), and under each rule its
    # by-line names (refused_by) how many and how many of those Knots relays
    knots_relays, by_rule = 0, {}
    for s in rec["spam"]:
        if s["tier"] == "sewage" and rejected(s["v"]["plumb"]):
            relays = not s["v"]["knots"]
            knots_relays += relays
            for k in refused_by(s):
                e = by_rule.setdefault(k, [0, 0])
                e[0] += 1
                e[1] += relays
    plumb_stops_w = sum(s["w"] for s in rec["spam"] if s["tier"] == "sewage" and rejected(s["v"]["plumb"]))
    knots_stops_w = sum(s["w"] for s in rec["spam"] if s["tier"] == "sewage" and rejected(s["v"]["knots"]))
    return {
        "h": rec["h"], "hash": rec["hash"], "t": rec["t"], "pool": rec["pool"], "ntx": rec["ntx"],
        "w": rec["w"], "fees": rec["fees"], "reward": rec["reward"],
        "sn": rec["sewage"]["n"], "sw": sw, "sf": rec["sewage"]["fee"], "sd": rec["sewage"]["data"],
        "sm": rec["sewage"]["missed"], "gn": rec["gray"]["n"], "gw": rec["gray"]["w"],
        # bytes as a node stores them: the whole block, and its sewage transactions. Weight discounts witness bytes;
        # these do not, so megabytes of sewage (mb) come from here and shares from w and sw
        "sz": rec["size"], "ssz": sum(s["size"] for s in rec["spam"] if s["tier"] == "sewage"),
        "ps": plumb_stops, "psw": plumb_stops_w, "ksw": knots_stops_w, "pk": knots_relays, "rr": by_rule,
        "sbk": dict(sorted(sbk.items())), "szk": dict(sorted(szk.items())),
        "share": share, "grade": grade(rec["sewage"]["n"], share),
        "ty": ty, "top": top, "bld": rec.get("bld", ""), "dtag": rec.get("dtag", ""), "via": rec.get("via", False), "claims": rec.get("claims", ""),
        "own": rec.get("own", ""),
        "kp": rec.get("kp", {}), "kpf": kp_flagged(rec),
    }


def kp_flagged(rec):
    """{protocol: [gray n, sewage n]} for the block's listed transactions that classify.known recognized."""
    out = {}
    for s in rec["spam"]:
        if s.get("kp"):
            out.setdefault(s["kp"], [0, 0])[s["tier"] == "sewage"] += 1
    return out


API_ONLY = ("sbk", "szk")  # summary keys only the API reads
SIZES = ("sz", "ssz")  # summary keys only the API and the summary pages read, which every build writes: no block page or share image


def load_index():
    idx = {}
    if os.path.exists(INDEX):
        with open(INDEX) as f:
            idx = {int(k): v for k, v in json.load(f).items()}
    changed = []  # heights whose summary differs: their pages get rendered again
    rewrite = False
    for name in os.listdir(BLOCKS):
        if not name.endswith(".json"):
            continue
        h = int(name[:-5])
        p = f"{BLOCKS}/{name}"
        m = os.path.getmtime(p)
        old = idx.get(h)
        stale = old is None or old.get("_m") != m  # a new or rewritten record always counts as changed
        # a summary from before "rr" (the sewage Plumb refuses, by rule), "sbk" (its weight by kind), "ssz" (its size
        # in bytes) or "szk" (that by kind) is made again once
        if stale or old.get("_g") != GRADE_VERSION or "rr" not in old or "sbk" not in old or "ssz" not in old or "szk" not in old:
            with open(p) as f:
                rec = json.load(f)
            s = summarize(rec)
            s["_m"] = m
            s["_g"] = GRADE_VERSION
            idx[h] = s
            rewrite = True
            # A regrade touches every stored summary; only the blocks it changes need their pages again.
            # sbk and szk feed only the API (api.py compares its own files), so they never count as a change. Nor do the
            # sizes: no page of the block's own shows them.
            quiet = API_ONLY + SIZES
            if stale or {k: v for k, v in old.items() if k[0] != "_" and k not in quiet} != {k: v for k, v in s.items() if k[0] != "_" and k not in quiet}:
                changed.append(h)
    for h in [h for h in idx if not os.path.exists(f"{BLOCKS}/{h}.json")]:
        del idx[h]
        changed.append(h)
    if changed or rewrite:
        tmp = INDEX + ".tmp"
        with open(tmp, "w") as f:
            json.dump(idx, f, separators=(",", ":"))
        os.replace(tmp, INDEX)
    return idx, changed


# ---------------------------------------------------------------- aggregates

def pool_stats(blocks):
    by = {}
    for b in blocks:
        k = who(b)
        p = by.setdefault(k, {"pool": k, "blocks": 0, "dirty": 0, "pristine": 0, "nodata": 0, "w": 0, "sw": 0,
                                       "sn": 0, "sf": 0, "sd": 0, "sm": 0, "fees": 0, "psw": 0, "worst": None,
                                       "ty": collections.Counter()})
        p["blocks"] += 1
        p["dirty"] += b["sn"] > 0
        p["pristine"] += b["grade"] == "pristine"
        p["nodata"] += b["sn"] == 0 and b["gn"] == 0  # not one byte of data, not even a small note
        for k in ("w", "sw", "sn", "sf", "sd", "sm", "fees", "psw"):
            p[k] += b[k]
        if b["sn"] and (p["worst"] is None or b["sw"] > p["worst"]["sw"]):
            p["worst"] = b
        for t, e in b["ty"].items():
            if e[5]:
                p["ty"][t] += e[5]
    for p in by.values():
        p["share"] = p["sw"] / p["w"] if p["w"] else 0
        p["letter"] = letter(p["share"], p["dirty"])
        p["fee_share"] = p["sf"] / p["fees"] if p["fees"] else 0
    return by


def window_blocks(idx, seconds):
    hs = sorted(idx)
    if not hs:
        return []
    tip_t = idx[hs[-1]]["t"]
    if seconds is None:
        return [idx[h] for h in hs]
    return [idx[h] for h in hs if idx[h]["t"] > tip_t - seconds]


def before_blocks(idx, seconds):
    """The blocks of the window of the same length immediately before window_blocks(idx, seconds), timed from the
    same tip. Since the fork has no window before it."""
    hs = sorted(idx)
    if not hs or seconds is None:
        return []
    tip_t = idx[hs[-1]]["t"]
    return [idx[h] for h in hs if tip_t - 2 * seconds < idx[h]["t"] <= tip_t - seconds]


TREND_BAND = 0.10  # shares closer than this fraction of the larger one read as about the same


def trend(now, then):
    """(words, CSS class) comparing a sewage share with the one before it."""
    if abs(now - then) <= TREND_BAND * max(now, then):
        return f"about the same as {pct(then, 2)}", "t-same"
    if now < then:
        return f"down from {pct(then, 2)}", "t-down"
    return f"up from {pct(then, 2)}", "t-up"


def before_line(name, now, before, min_blocks, then=""):
    """A line under a table entry comparing pool `name`'s share `now` with its stats in the window before,
    when it mined enough blocks there to be ranked. `then` names that window, for a line the table header
    does not explain."""
    q = before.get(name)
    tail = f" {then}" if then else ""
    if not q:
        words, cls = f"no blocks{tail}", "faint"
    elif q["blocks"] < min_blocks:
        words, cls = f'only {plural(q["blocks"], "block")}{tail}', "faint"
    elif not now and not q["sn"]:
        words, cls = (f"clean {then} too" if then else "clean then too"), "t-same"
    else:
        words, cls = trend(now, q["share"])
        words += tail
    return f'<div class="trend {cls}">{words}</div>'


def totals(blocks):
    t = {"blocks": len(blocks), "w": 0, "sw": 0, "sn": 0, "sf": 0, "sd": 0, "sm": 0, "fees": 0, "psw": 0, "ksw": 0,
         "clean": 0, "nodata": 0, "raw": 0, "ntx": 0, "sz": 0, "ssz": 0}
    for b in blocks:
        for k in ("w", "sw", "sn", "sf", "sd", "sm", "fees", "psw", "ksw", "ntx", "sz", "ssz"):
            t[k] += b[k]
        t["clean"] += b["sn"] == 0
        t["nodata"] += b["sn"] == 0 and b["gn"] == 0
        t["raw"] += b["grade"] == "raw"
    t["share"] = t["sw"] / t["w"] if t["w"] else 0
    return t


def volume_tile(t, before=None, label=""):
    """The megabytes tile that sits beside a window's share tile: the bytes of the window's sewage transactions, the
    part they are of the bytes of all its blocks (totals() `t`), and under them the sewage of the window of the same
    length before (`before`, its totals()) when there is one. The share beside it is by weight, so the two percentages
    differ; the tile gives its own so that nobody has to divide and wonder. TWO_SHARES says why."""
    then = f'<div class="s">{mb(before["ssz"])} of sewage the {label} before</div>' if before else ""
    return f'<div class="tile"><div class="v">{mb(t["ssz"])}</div><div class="l">of sewage, <b>{pct(t["ssz"] / t["sz"] if t["sz"] else 0, 2)} of the bytes</b></div><div class="s">in {mb(t["sz"])} of blocks</div>{then}</div>'


# Goes under every row of tiles that holds a share tile and a volume_tile().
TWO_SHARES = ('<p class="small muted" style="margin:-8px 0 26px">Why two percentages? They measure the same sewage. Bitcoin limits blocks by weight, where a witness '
              'byte counts a quarter as much as any other byte. Megabytes count every byte the same. '
              '<a href="/about/#megabytes">Weight and bytes, explained</a></p>')


def witness_part(size, weight):
    """The part of `size` bytes that is witness data, from the weight: weight = 4 x the other bytes + the witness."""
    return (4 * size - weight) / 3 / size if size else 0


def past(b):
    """How many of the block's transactions Knots refuses at its defaults. Plumb refuses every one of them too.
    Kinds that pass the bar on /about/#bar (sweeps, PowPeg Flyover spends) are refused too but not counted."""
    return sum(e[3] for t, e in b["ty"].items() if info(t)["filter"] != NOT_SPAM)


def past_kinds(b):
    return ", ".join(esc(info(t)["name"]) for t, e in sorted(b["ty"].items(), key=lambda x: -x[1][3]) if e[3] and info(t)["filter"] != NOT_SPAM)


@functools.lru_cache(maxsize=None)
def pool_addresses():
    by = collections.defaultdict(set)
    rw = miner.rw()  # outside the try, so a cache that Pools cannot parse still stops the build
    try:
        with open(miner.CACHE) as f:
            # Through reorg-watch's pool_entries(), as Pools reads the list. set() on the raw field
            # raised TypeError, stopping the build, for a list or an object as an address or a
            # nonzero number or true as the field, and a number among string addresses broke the
            # sort in build() for a pool with blocks on the site.
            for name, addrs, _ in rw.pool_entries(json.load(f)):
                by[name] |= set(addrs)
    except (OSError, ValueError):
        pass
    return by


@functools.lru_cache(maxsize=None)
def named_by_payout(h, name):
    """True when block h pays an address on file for the name it carries, False when it does not (so
    only its coinbase text ties it to that name), None for an unknown miner or a missing record."""
    if name.startswith("Unknown ("):
        return None
    try:
        with open(f"{TXD}/{h}.json") as f:
            cb = json.load(f).get("cb") or {}
    except (OSError, ValueError):
        return None
    pay = {o.get("ad") for o in cb.get("o", []) if o.get("ad") and o.get("a", 0) > 0}
    return bool(pay & pool_addresses().get(name, set()))


def named_cell(b):
    v = named_by_payout(b["h"], b["pool"])
    return "" if v is None else ("payout address" if v else "coinbase text only")


def who(b):
    """The name a block's contents are charged to: its pool, or the DATUM miners building templates through it."""
    return miner.who(b["pool"], b.get("via"))


def short_who(b):
    return f'DATUM miner via {b["pool"]}' if who(b) != b["pool"] else b["pool"]


def own_text(b):
    """For a DATUM-pool block the pool's own gateway built: how the site knows the gateway is the pool's."""
    return {"port": "built by its public stratum port", "tag": "built by its own gateway"}.get(b.get("own") or "", "")


def solo_text(b):
    """For a solo block whose coinbase carries the name of a pool that had no part in it (miner.borrowed)."""
    return f'solo, not on {b["claims"]}' if b.get("claims") else ""


def by_html(b):
    """'mined by X', or 'built by a DATUM miner via X' when a DATUM gateway with the pool upstream built the template."""
    if who(b) != b["pool"]:
        return f'built by <a href="/pool/{miner.slug(who(b))}/">a DATUM miner</a> via {pool_link(b["pool"])}'
    o = own_text(b) or esc(solo_text(b))
    return f'mined by {pool_link(b["pool"])}' + (f", {o}" if o else "")


def by_text(b):
    if who(b) != b["pool"]:
        return f'built by a DATUM miner via {b["pool"]}'
    o = own_text(b) or solo_text(b)
    return f'mined by {b["pool"]}' + (f", {o}" if o else "")


def dtm_line(rec):
    """For a block a DATUM gateway built: who chose its contents, and where the site counts it."""
    if who(rec) == rec["pool"]:
        if rec.get("claims"):
            c = pool_link(rec["claims"])
            return (f'<p style="margin-top:10px;max-width:70ch"><b style="color:var(--miss)">Carries {esc(rec["claims"])}&#39;s name, not mined on {esc(rec["claims"])}.</b> '
                    f'The coinbase text is "{esc(rec["tag"])}", but the coinbase is laid out the way a DATUM gateway with no pool connected writes it, '
                    f'and the whole {btc(rec["reward"])} BTC went to one address that is not on file for {c}. '
                    f'With no pool connected, the gateway&#39;s owner writes that text and picks the transactions. This block counts toward {pool_link(rec["pool"])}, not {esc(rec["claims"])}.</p>')
        if not rec.get("own"):
            return ""
        if rec["own"] == "port":
            how = "its public stratum port handed out the very job this block was found on, so the gateway behind that port is the pool&#39;s own"
        else:
            how = f'the gateway tags its blocks "{esc(rec.get("dtag") or "")}", the pool&#39;s own name'
        return (f'<p class="small muted" style="margin-top:10px;max-width:70ch">A DATUM gateway with {pool_link(rec["pool"])} upstream built this template, and {how}. '
                f'The pool&#39;s node chose the transactions, so this block counts toward {esc(rec["pool"])} like the rest of its blocks.</p>')
    tag = rec.get("dtag") or ""
    tagged = f', which tags its blocks "{esc(tag)}"' if tag else ", which set no tag of its own"
    return (f'<p class="small muted" style="margin-top:10px;max-width:70ch">A DATUM gateway with {pool_link(rec["pool"])} upstream built this template{tagged}. '
            f'With DATUM the gateway&#39;s node chooses the transactions, normally the miner&#39;s own; the pool sets who the coinbase pays and its first tag, not what goes in the block. '
            f'This block counts toward <a href="/pool/{miner.slug(who(rec))}/">{esc(who(rec))}</a>, not {esc(rec["pool"])}.</p>')


DATUM_NOTE = ("A block whose template came from a DATUM gateway with the pool upstream is listed under DATUM miners via that pool, "
              "apart from the pool's own blocks, because the gateway's node chose what went in, normally the miner's own. "
              "A block from a gateway with no pool connected, paying one address that is not on file for the pool its first tag names, counts toward the miner and not that pool. "
              "A block whose name is not a pool's, such as a miner known by payout address or tag, keeps that name. "
              "A pool that serves a stratum port through its own gateway looks the same from the chain, so such a block counts toward the pool "
              "only when the site knows the gateway is the pool's: reorg.watch keeps a client on every public stratum port and saw the port hand "
              "out the job the block was found on, or the gateway's own tag is the pool's name.")


def known_stats(idx):
    """{protocol: {"n", "gray", "sewage"}} summed over every block, from classify.known."""
    st = {}
    for b in idx.values():
        for k, c in b.get("kp", {}).items():
            st.setdefault(k, {"n": 0, "gray": 0, "sewage": 0})["n"] += c
        for k, (g, sw) in b.get("kpf", {}).items():
            e = st.setdefault(k, {"n": 0, "gray": 0, "sewage": 0})
            e["gray"] += g
            e["sewage"] += sw
    return st


def type_stats(idx):
    st = {}
    for h in sorted(idx):
        for t, e in idx[h]["ty"].items():
            s = st.setdefault(t, {"n": 0, "data": 0, "core": 0, "knots": 0, "plumb": 0, "sewage": 0, "missed": 0,
                                  "first": h, "last": h, "blocks": 0})
            for i, k in enumerate(("n", "data", "core", "knots", "plumb", "sewage", "missed")):
                s[k] += e[i]
            s["last"] = h
            s["blocks"] += 1
    return st


# ---------------------------------------------------------------- pieces

LOGO = ('<svg viewBox="0 0 64 64" aria-hidden="true"><defs><clipPath id="mc"><circle cx="32" cy="32" r="21"/></clipPath></defs>'
        '<circle cx="32" cy="32" r="29" fill="none" stroke="currentColor" stroke-width="4"/>'
        '<circle cx="32" cy="32" r="21" fill="none" stroke="currentColor" stroke-width="2"/>'
        '<g clip-path="url(#mc)" stroke="currentColor" stroke-width="2.4" opacity=".85">'
        + "".join(f'<line x1="{x}" y1="8" x2="{x}" y2="56"/>' for x in range(14, 54, 7))
        + "".join(f'<line x1="8" y1="{y}" x2="56" y2="{y}"/>' for y in range(14, 54, 7))
        + '</g><path d="M24 50 q8 6 16 0" fill="none" stroke="var(--water)" stroke-width="3" stroke-linecap="round"/></svg>')

# By grade: a liquid color and a lid color. cube() draws the pristine liquid color, for everything in the jar that
# is not sewage, and the lid in the lid color of the block's grade. The other three liquid colors are not drawn.
LIQUID = {"pristine": ("#8fe6ff", "#c8f4ff"), "tainted": ("#6e9a9c", "#97b7b4"),
          "foul": ("#8a7a48", "#a8986a"), "raw": ("#6b4f1d", "#8c6b30")}
SLUDGE = "#5a3f12"   # the sewage layer
# The heaviest block the rules allow while the reduced-data rules (BIP110) are active, which is every block
# since the fork: the jar's capacity, and what the block page's "% full" is measured against. The limit is
# 4,000,000 again once they expire (mainnet RdtsExpiryTime, 2027-09-01), so this needs another look then.
BLOCK_MAX_W = 800_000


def cube(b, w=128, clip=None):
    """An isometric sample jar, filled to how full the block is: its weight over BLOCK_MAX_W, at
    most 1. Two layers in fixed colors, whatever the grade: everything that is not sewage in the
    clean blue at the bottom (gray water is part of it; the block page's map and legend show it),
    and the sewage in brown floating on it, up to the fill. The sewage layer is as deep as the
    sewage's weight over BLOCK_MAX_W, at most the fill, and the blue is the rest of the fill: each
    layer is as deep as it weighs. Nothing is drawn deeper so that it shows: a sewage layer too
    thin to see stays that thin, and the lid says the block has sewage. The lid, drawn when the
    jar is more than 0.3% full, has the lid color of the block's grade: the surface is the one
    place the grade shows. A pristine jar whose blue is at least 18 of the jar's 74 units deep
    gets a shine.

    With `clip`, an id unique on the page, the liquid is drawn inside the jar's outline in a group that
    site.css can lower and raise again, so the jar fills on load to the same level, and a pristine jar
    with a shine gets three bubbles that rise to its surface. Without it the jar is drawn as before."""
    fill = min(1.0, (b.get("w") or 0) / BLOCK_MAX_W)
    brown = min(fill, (b.get("sw") or 0) / BLOCK_MAX_W)   # as deep as the sewage weighs, with no floor
    blue = fill - brown

    def band(lo, hi, color, op):
        y0, y1 = 74 * lo, 74 * hi
        return (f'<polygon points="8,{104 - y0} 64,{128 - y0} 64,{128 - y1} 8,{104 - y1}" fill="{color}" opacity="{op}"/>'
                f'<polygon points="64,{128 - y0} 120,{104 - y0} 120,{104 - y1} 64,{128 - y1}" fill="{color}" opacity="{op * 0.8:.2f}"/>')

    parts = [
        '<svg viewBox="0 0 128 132" role="img">',
        '<polygon points="8,30 64,54 64,128 8,104" fill="var(--panel2)" stroke="var(--line)" stroke-width="1"/>',
        '<polygon points="64,54 120,30 120,104 64,128" fill="var(--panel)" stroke="var(--line)" stroke-width="1"/>',
    ]
    if clip:
        parts.append(f'<defs><clipPath id="{clip}"><polygon points="64,6 120,30 120,104 64,128 8,104 8,30"/></clipPath></defs>')
    liq_open = f'<g clip-path="url(#{clip})"><g class="liq" style="--drop:{74 * fill + 2:.1f}px">' if clip else ""
    liq_close = "</g></g>" if clip else ""
    parts.append(liq_open)
    if blue > 0:
        parts.append(band(0, blue, LIQUID["pristine"][0], 0.9))    # everything that is not sewage
    if brown > 0:
        parts.append(band(blue, fill, SLUDGE, 0.95))               # the sewage, on top of it
    if fill > 0.003:
        topc = LIQUID[b["grade"]][1]                               # the surface: the grade
        y = 74 * fill
        parts.append(f'<polygon points="8,{104 - y} 64,{128 - y} 120,{104 - y} 64,{80 - y}" fill="{topc}" opacity=".95"/>')
    parts.append(liq_close)
    parts += [
        '<polygon points="64,6 120,30 64,54 8,30" fill="none" stroke="var(--line)" stroke-width="1.2"/>',
        '<polyline points="8,30 8,104 64,128 120,104 120,30" fill="none" stroke="var(--faint)" stroke-width="1.4" opacity=".7"/>',
        '<line x1="64" y1="54" x2="64" y2="128" stroke="var(--faint)" stroke-width="1" opacity=".5"/>',
    ]
    depth = 74 * blue
    if b.get("grade") == "pristine" and depth >= 18:   # a shine in clean water deep enough for one
        l1, l2 = min(22, depth - 8), min(10, depth - 14)
        parts.append(liq_open)
        parts.append(f'<path d="M20 {104 - depth + 8} l0 {l1} M28 {104 - depth + 12} l0 {l2}" stroke="#fff" stroke-width="2.5" opacity=".55" stroke-linecap="round"/>')
        if clip:   # bubbles from near the bottom of the left face to just under the surface
            for i, (x, r) in enumerate(((40, 1.6), (50, 1.1), (33, 1.3))):
                y0 = 104 + (x - 8) * 24 / 56 - 5
                parts.append(f'<circle class="bub" cx="{x}" cy="{y0:.1f}" r="{r}" style="--rise:{depth - 10:.1f}px;--d:{i * 1.3:.1f}s"/>')
        parts.append(liq_close)
    parts.append("</svg>")
    return "".join(parts)


def cube_link(b, i=None, img=None):
    """A jar and its caption, linking to the block. With `i`, its place in a strip, the jar fills on load
    after the ones before it. `img`, the markup strip_jars gives for the block, stands in for the SVG jar."""
    label, cls = GRADE[b["grade"]]
    jar = img or (cube(b) if i is None else cube(b, clip=f'j{b["h"]}'))
    delay = "" if i is None else f' style="--i:{i}"'
    return (f'<a class="cube" href="/block/{b["h"]}/"{delay}>{jar}<div class="h">{b["h"]}</div>'
            f'<div class="p">{esc(short_who(b))}</div><div class="g {cls}">{label}'
            f'{" " + pct(b["share"]) if b["sn"] else ""}</div>'
            f'<div class="p">{pct((b.get("w") or 0) / BLOCK_MAX_W)} full</div></a>')   # how full the block is


JAR_KEY = ("Each jar is as full as its block. Blue is everything that is not sewage, brown the sewage floating on it, "
           "each as deep as it weighs. The surface takes the grade&#39;s color.")


def jar_strip(blocks, imgs=None):
    """A strip of jars and, under it, the line that says how to read one. The line's top margin keeps it
    clear of the strip's scrollbar in a browser that draws one. `imgs`, from strip_jars, has glass jars by height."""
    imgs = imgs or {}
    return (f'<div class="strip pour">{"".join(cube_link(b, i, imgs.get(b["h"])) for i, b in enumerate(blocks))}</div>'
            f'<p class="small muted" style="margin:4px 0 16px">{JAR_KEY}</p>')


def stamp(g, small=False):
    label, cls = GRADE[g]
    return f'<span class="stamp{" sm" if small else ""} {cls}">{label}</span>'


def pool_link(name):
    return f'<a href="/pool/{miner.slug(name)}/">{esc(name)}</a>'


def barcell(x, mx, color="var(--sewage)"):
    w = 0 if mx <= 0 else max(2, round(90 * x / mx)) if x else 0
    return f'<span class="barbg"><span class="bar" style="width:{w}px;background:{color}"></span></span>'


def outfall(share):
    """A pipe mouth with its stream, for the podiums: the stream is the pool's block space over the window, and the
    brown of it, from the left, is the share that was sewage. Decoration beside the figure, so hidden from readers."""
    x = 108 + 84 * min(1, share)
    bolts = "".join(f'<circle cx="{150 + 64 * math.cos(math.radians(a)):.1f}" cy="{74 + 64 * math.sin(math.radians(a)):.1f}" r="3.4"/>' for a in range(0, 360, 45))
    return (f'<svg class="outfall" viewBox="0 0 300 214" aria-hidden="true"><circle class="fl" cx="150" cy="74" r="72"/><g class="bolt">{bolts}</g>'
            f'<circle class="rim" cx="150" cy="74" r="54"/><circle class="bore" cx="150" cy="74" r="47"/>'
            f'<path class="cl" d="M108 96 H192 V214 H108 Z"/><path class="br" d="M108 96 H{x:.1f} V214 H108 Z"/>'
            f'<path class="lip" d="M108 96 A47 47 0 0 0 192 96 Z"/><g class="run"><path d="M122 100V184M139 104V184M158 104V184M177 100V184"/></g></svg>')


def plumb_cta(headline="Run Plumb and this stays out of your blocks.", body=None):
    body = body or ("Plumb is Bitcoin Knots with every reviewed spam filter on by default. "
                    f"{PLUMB_NAME} is a drop-in replacement for {KNOTS_NAME}: same binaries, same config file, "
                    "same data directory. Payments pass. Data storage does not.")
    return f'''<div class="plumbcta"><img class="emblem" src="/static/plumb-emblem.svg?v={ASSET_V}" width="200" height="254" alt="Plumb emblem: a red cross with four crosslets on a white shield, over a scroll that reads Nodus Vult"><div>
<h3>{esc(headline)}</h3><p>{esc(body)}</p>
<p><a class="btn" href="{PLUMB_RELEASE}">Get Plumb</a><a class="btn ghost" href="/plumb/">What it filters</a></p></div></div>'''


def page(path, title, body, *, nav="", desc="", og=None, tip=None, scripts=(), mud=None, wide=False):
    og = og or "/og/site.png"
    nav_items = [("blocks", "/blocks/", "Blocks"), ("found", "/found/", "Your Blocks"), ("shame", "/shame/", "Hall of Shame"), ("monthly", "/monthly/", "Monthly"),
                 ("past", "/past-defaults/", "Past the Defaults"),
                 ("check", "/check/", "Check Node"), ("guide", "/guide/", "Field Guide"), ("plumb", "/plumb/", "Plumb"), ("about", "/about/", "About"),
                 ("address", "/address/", "Address Lookup")]  # last, so it does not push Plumb out of view
    navh = "".join(f'<a href="{u}"{" class=\"on\"" if k == nav else ""}>{t}</a>' for k, u, t in nav_items)
    full_title = f"{title} · cesspool.lol" if title else "cesspool.lol · Bitcoin water quality, block by block"
    foot_tip = f'Tip {tip["h"]}, {tm(tip["t"])}. ' if tip else ""
    # Summary pages reload themselves when a new block lands; block, transaction, Your Blocks, Address Lookup, about and privacy pages do not.
    live = tip and not path.startswith("/block/") and path not in ("/tx/", "/found/", "/address/", "/about/", "/privacy/", "/404")
    body_attr = f' data-tip="{tip["h"]}"' if live else ""
    # The water of a page: `mud` is the sewage share of what the page is about, and site.css mixes that much sludge
    # into the page's color. `wide` pages (the home page) lay out their own full-width layers.
    if mud is not None:
        body_attr += f' style="--m:{min(1, max(0, mud)):.4f}"'
    if wide:
        body_attr += ' class="home"'
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(full_title)}</title>
<meta name="description" content="{esc(desc)}">
<meta property="og:title" content="{esc(title or "cesspool.lol")}"><meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{SITE}{og}"><meta property="og:url" content="{SITE}{path}"><meta property="og:type" content="website">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:image" content="{SITE}{og}">
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml"><link rel="alternate" type="application/atom+xml" title="Foul and raw-sewage blocks" href="/feed.xml"><link rel="stylesheet" href="/static/site.css?v={ASSET_V}">
</head><body{body_attr}>
<header class="top"><div class="wrap"><a class="brand" href="/">{LOGO}<span>cesspool<span class="tld">.lol</span></span></a>
<nav class="main">{navh}</nav><span class="spacer"></span>
<form class="jump" role="search"><input placeholder="Height, txid, address, name" aria-label="Go to a block height or a transaction id, look up an address, or find the blocks of a pool or coinbase tag"></form></div></header>
<main{"" if wide else " class=\"wrap\""}>{body}</main>
<footer><div class="wrap"><div>Verdicts from the policy code in {PLUMB_VERSION}, run on every transaction.<br>
{foot_tip}Pool names follow <a href="https://reorg.watch">reorg.watch</a>.</div>
<div>We never display what spam carries.<br><a href="/about/">How this works</a> · <a href="/privacy/">Privacy</a> · <a href="https://github.com/jasonsopko/cesspool">Source</a></div>
<a class="discord" href="https://discord.gg/QxhQMdxrJ7"><img src="/static/beh-discord.png?v={ASSET_V}" width="28" height="28" alt=""><span>Bitcoin Education Hub on Discord: discuss Bitcoin openly, without being banned for your ideas.</span></a></div></footer>
<script src="/static/site.js?v={ASSET_V}" defer></script>{"".join(f'<script src="/static/{x}?v={ASSET_V}" defer></script>' for x in scripts)}</body></html>
'''


ASSET_V = "50"


def write(out, rel, text):
    p = os.path.join(out, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, p)


# ---------------------------------------------------------------- block page

def group_rows(rows, kind):
    """Collapse consecutive identical inputs or outputs into one line."""
    out = []
    for r in rows:
        key = (r["type"], r["data"], r["sats"] if kind == "out" else None)
        if out and out[-1][0] == key:
            out[-1][1] += 1
        else:
            out.append([key, 1, r])
    return out


TYPE_SHORT = {"witness_v0_keyhash": "P2WPKH", "witness_v0_scripthash": "P2WSH", "witness_v1_taproot": "P2TR",
              "scripthash": "P2SH", "pubkeyhash": "P2PKH", "nulldata": "OP_RETURN", "multisig": "Bare multisig",
              "pubkey": "P2PK", "anchor": "Anchor", "witness_unknown": "Unknown witness", "nonstandard": "Nonstandard"}


def io_html(rows, kind, limit=8, missed=False):
    g = group_rows(rows, kind)
    parts = []
    for (key, cnt, r) in g[:limit]:
        t = TYPE_SHORT.get(r["type"], r["type"] or "?")
        extra = f'{n(r["sats"])} sat' if kind == "out" else (f'{n(r["wbytes"])} B witness' if r["wbytes"] else "")
        d = f'<span class="db">{n(r["data"] * cnt)} B data{" (" + PLUMB_NAME + " misses)" if missed and kind == "in" else ""}</span>' if r["data"] else '<span class="x">payment</span>'
        if kind == "out" and r["type"] == "nulldata":
            d = f'<span class="db">{n(r["data"] * cnt)} B data</span>' if r["data"] else f'<span class="db">{r["len"]} B note</span>'
        parts.append(f'<div class="row{" d" if r["data"] or (kind == "out" and r["type"] == "nulldata") else ""}">'
                     f'<span>{"&times;" + n(cnt) if cnt > 1 else ""}</span><span>{t} <span class="x">{extra}</span></span>{d}</div>')
    if len(g) > limit:
        rest = sum(c for _, c, _ in g[limit:])
        parts.append(f'<div class="row"><span></span><span class="x">{n(rest)} more</span><span></span></div>')
    return "".join(parts)


# Bitcoin Core is graded too (plumb_check's core profile) but not shown: it does not accept block 961640
# or any block after it, so no Core node has these blocks.
VERDICT_NAMES = [("knots", KNOTS_NAME), ("plumb", PLUMB_NAME)]


def source_link(opt):
    s = FILTER_SOURCE.get(opt) if opt in PLUMB_OWN else KNOTS_SOURCE.get(opt) or FILTER_SOURCE.get(opt)
    return f' (<a href="{esc(s[1])}">{esc(s[0])}</a>)' if s else ""


def rule_list(rs, dc, k):
    """One line per reason: the code, what it means, the option behind it. `dc` is the policy's
    [OP_RETURN bytes, other bytes] count, shown on the data-carrier reasons; `k` the profile, whose
    -datacarriersize default the size reason names."""
    items = []
    for r in rs:
        words, opt = RULES.get(r, ("", None))
        if r == "txn-datacarrier-exceeded":
            words, opt = f"data counted, over the {DATACARRIER_SIZE[k]}-byte allowance", f"-datacarriersize={DATACARRIER_SIZE[k]}"
        if dc and r == "txn-datacarrier-nonstandard":
            words = f"{n(dc[1])} B of {words}"
        elif dc and r == "txn-datacarrier-exceeded":
            words = f"{n(dc[0] + dc[1])} B of {words}"
        items.append(f'<li><code>{esc(r)}</code>' + (f" {prose(words)}" if words else "")
                     + (f' <span class="opt">{esc(opt)}</span>' if opt else "") + "</li>")
    return f'<ul class="rules">{"".join(items)}</ul>'


def plumb_own(s, data_rs):
    """Plumb's own filters behind a refusal, most bytes first: those measured in fc, plus any a reason names.
    knots#470's recount is Knots' own since 29.5.1, part of its unproven-key rule (knots_bytes)."""
    fc = s.get("fc") or {}
    own = (set(fc) & PLUMB_OWN) | {RULES[r][1] for r in data_rs if r in RULES and RULES[r][1] in PLUMB_OWN}
    return sorted(own, key=lambda o: -fc.get(o, 0))


def own_name(o):
    """How a refusal sentence names one of Plumb's own filters."""
    return f"<code>{esc(o)}</code>"


def knots_bytes(fc, o):
    """The bytes Knots' rule o counts, as Plumb measured it. Plumb's -rejectfakemultisig count holds its recount
    from verified keys too, and Knots counts the same keys since 29.5.1 (knots#470). Plumb's count for a rule in
    KNOTS_AHEAD holds what that pull request adds, which Knots does not count."""
    return fc.get(o, 0) - sum(fc.get(pr, 0) for pr, (opt, _) in KNOTS_AHEAD.items() if opt == o)


def ahead(fc):
    """(rule, linked pull request, bytes) for each KNOTS_AHEAD pull request that adds bytes to this count."""
    return [(opt, f'<a href="{esc(url)}">{esc(pr)}</a>', fc[pr]) for pr, (opt, url) in KNOTS_AHEAD.items() if fc.get(pr, 0) > 0]


def ahead_sentence(fc, also):
    """What the KNOTS_AHEAD pull requests add, a sentence each, as a by-line says it."""
    return " ".join(f'{PLUMB_NAME} {"also " if also else ""}carries {link}, which {KNOTS_NAME} does not: it makes '
                    f'<code>{esc(o)}</code> count {n(b)} B more here.' for o, link, b in ahead(fc))


def group_bytes(fc):
    """The bytes -rejectbpub and -rejectunprovenkeys count between them (BPUB_GROUP), 0 when none."""
    return max(fc.get(BPUB_GROUP, 0), 0)


def group_name():
    """How a by-line names the two rules of BPUB_GROUP."""
    return (f'<code>-rejectbpub</code>{source_link("-rejectbpub")}, which {esc(PLUMB_NAME)} carries with '
            f'<a href="{esc(KNOTS_525[1])}">{esc(KNOTS_525[0])}</a>, and Plumb&#39;s own <code>-rejectunprovenkeys</code>')


def group_sentence(fc):
    """The by-line's sentence for the BPUB_GROUP bytes, when there are any."""
    b = group_bytes(fc)
    return f"{group_name()} count {n(b)} B here between them." if b else ""


def knots_source(fc, o):
    """The source link of Knots' rule o, with knots#470 beside knots#422 where the recount counted bytes."""
    if o == "-rejectfakemultisig" and fc.get(RECOUNT):
        a, b = KNOTS_SOURCE[o]
        return f' (<a href="{esc(b)}">{esc(a)}</a>, <a href="{esc(RECOUNT_URL)}">{esc(RECOUNT)}</a>)'
    return source_link(o)


def knots_measured(s):
    """Knots' own data-counting rules behind a refusal, most bytes first, as the engine measured them."""
    fc = s.get("fc") or {}
    return sorted((o for o in KNOTS_RULES if knots_bytes(fc, o)), key=lambda o: -knots_bytes(fc, o))


def feerate_conf(sat_per_kvb):
    """A sat/kvB rate the way bitcoin.conf takes it, in BTC/kvB."""
    return f"0.{sat_per_kvb:08d}"


def refuse_with(k, name, s, counted):
    """For a transaction `name` relays: the settings whose value would refuse it. plumb-check found each
    value by rerunning the policy checks with that one setting changed ("fix"); nothing here is reasoned
    from the transaction. A setting no value of refuses it is left out; -maxscriptsize is offered only
    at MIN_USEFUL_SCRIPT_LIMIT or more, -bytespersigopstrict only up to MAX_USEFUL_SIGOP_STRICT."""
    fix = (s.get("fix") or {}).get(k)
    if fix is None:
        return ""
    parts = []
    if "dcs" in fix:
        setting = "<code>datacarrier=0</code>" if fix["dcs"] == 0 else f'<code>datacarriersize={fix["dcs"]}</code> or lower'
        parts.append(f"{setting} (counts {n(counted)} B; default {DATACARRIER_SIZE[k]})")
    if "mss" in fix:
        parts.append(f'<code>maxscriptsize={fix["mss"]}</code> or lower (default {n(MAXSCRIPTSIZE_DEFAULT)}; it also refuses '
                     f'every ordinary multisig spend bigger than that, <a href="/check/#fake-multisig">see why</a>)')
    if "bpss" in fix:
        higher = " or higher" if fix["bpss"] < MAX_USEFUL_SIGOP_STRICT else ""
        parts.append(f'<code>bytespersigopstrict={fix["bpss"]}</code>{higher} (default {BYTESPERSIGOPSTRICT_DEFAULT}; '
                     f'it can refuse some wide multisig too)')
    if "dust" in fix:
        # The dust line depends on the output type, so name the output the engine saw fall under it
        outs = s.get("outs") or []
        o = outs[fix["dusti"]] if fix.get("dusti") is not None and fix["dusti"] < len(outs) else None
        kind = TYPE_SHORT.get(o["type"], o["type"]) if o else None
        which = f"a {kind} output of {n(o['sats'])} sat" if o else "one of its outputs"
        if fix["dust"] == DUSTRELAYFEE_DEFAULT + 1:
            parts.append(f"any <code>dustrelayfee</code> above the default {feerate_conf(DUSTRELAYFEE_DEFAULT)} ({which} sits on the dust line)")
        else:
            also = f", and every {kind} output that small with it" if kind else ""
            parts.append(f'<code>dustrelayfee={feerate_conf(fix["dust"])}</code> or higher (default {feerate_conf(DUSTRELAYFEE_DEFAULT)}), '
                         f'which makes {which} dust{also}')
    if parts:
        return f'<div class="by">Would refuse it with: {"; ".join(parts)}.</div>'
    # Name Plumb's filter only when Plumb refuses the transaction; fc alone measures bytes
    own = plumb_own(s, [r for r in s["v"]["plumb"] if classify.DATA_REASONS.match(r)]) if k == "knots" and s["v"]["plumb"] else []
    names = [own_name(o) for o in own] + ([f"<code>{esc(o)}</code> with {link}" for o, link, _ in ahead(s.get("fc") or {})]
                                         if k == "knots" and s["v"]["plumb"] else [])
    # the two rules of BPUB_GROUP count as two for the verb
    group = k == "knots" and bool(s["v"]["plumb"]) and group_bytes(s.get("fc") or {}) > 0
    if group:
        names.append(f'<code>-rejectbpub</code> with <a href="{esc(KNOTS_525[1])}">{esc(KNOTS_525[0])}</a> and <code>-rejectunprovenkeys</code>')
    does = f" {esc(PLUMB_NAME)}&#39;s {', '.join(names)} {'do' if len(names) + group > 1 else 'does'}." if names else ""
    return (f'<div class="by">No <code>datacarriersize</code>, no <code>maxscriptsize</code> of {MIN_USEFUL_SCRIPT_LIMIT} or more, no '
            f'<code>bytespersigopstrict</code> up to {MAX_USEFUL_SIGOP_STRICT} and no '
            f'<code>dustrelayfee</code> up to {feerate_conf(MAX_DUST_RATE)} refuses it.{does}</div>')


def refusal_names(s, data_rs):
    """What a Plumb refusal rests on, as plumb_by names it and refused_by counts it: whether Plumb's 42-byte
    -datacarriersize default changes its reasons ("p83": Plumb's reasons at Knots' 83), and whether that default alone
    is named (no other data reason left); else Plumb's own filters (plumb_own), Knots' measured rules (knots_measured),
    the KNOTS_AHEAD pull requests that add bytes (ahead), whether -rejectbpub and -rejectunprovenkeys count bytes between
    them ("group", BPUB_GROUP), and the bytes Plumb's filters count together when no one of them changes the count alone."""
    fc = s.get("fc") or {}
    dc = s.get("dc") or {}
    by42 = "p83" in s
    if by42:
        data_rs = [r for r in data_rs if r != "txn-datacarrier-exceeded"]
    added = sum(dc.get("plumb", [0, 0])) - sum(dc.get("knots", [0, 0]))
    return {"by42": by42, "only42": by42 and not data_rs, "data_rs": data_rs, "own": plumb_own(s, data_rs),
            "knots": knots_measured(s), "ahead": [pr for pr in KNOTS_AHEAD if fc.get(pr, 0) > 0], "group": group_bytes(fc) > 0,
            # Two filters covering the same bytes: neither changes the count alone, together they do.
            "together": added if added > 0 and not (set(fc) & PLUMB_OWN) and not ahead(fc) and not group_bytes(fc) else 0}


def refused_by(s):
    """The rules a Plumb refusal's by-line names (refusal_names), as keys: each option, each KNOTS_AHEAD pull request,
    BPUB_GROUP for -rejectbpub and -rejectunprovenkeys, "datacarriersize" for Plumb's 42-byte default, "together" for
    Plumb's filters together. Where the by-line names no
    rule ("Knots' rules refuse it", or the reasons Knots does not give), "reason " and the option behind each data reason
    of the verdict (RULES, as the verdict's list of reasons names it); "none" if even those name no option."""
    r = refusal_names(s, [x for x in s["v"]["plumb"] if classify.DATA_REASONS.match(x)])
    if r["only42"]:
        return ["datacarriersize"]
    keys = ((["datacarriersize"] if r["by42"] else []) + r["own"] + r["knots"] + r["ahead"] + ([BPUB_GROUP] if r["group"] else [])
            + (["together"] if r["together"] else []))
    return keys or [f"reason {o}" for o in sorted({RULES[x][1] for x in r["data_rs"] if x in RULES and RULES[x][1]})] or ["none"]


def plumb_by(s, data_rs):
    """What a Plumb refusal rests on: its own filters, each measured with that filter alone off, its 42-byte
    -datacarriersize default ("p83": Plumb's reasons at Knots' 83, there when 42 changes them), or Knots' rules."""
    knots_rs = set(s["v"]["knots"])
    fc = s.get("fc") or {}
    dc = s.get("dc") or {}
    rn = refusal_names(s, data_rs)
    by42, data_rs = rn["by42"], rn["data_rs"]
    size42 = f'{PLUMB_NAME}&#39;s default <code>datacarriersize={DATACARRIER_SIZE["plumb"]}</code>'
    if rn["only42"]:
        relays = ", so stock Knots relays it" if not s["v"]["knots"] else ""
        return (f'<div class="by">Refused by {size42}: it counts {n(sum(dc.get("plumb", [0, 0])))} B. '
                f'Knots&#39; default is {DATACARRIER_SIZE["knots"]}{relays}.</div>')
    own = rn["own"]
    parts = [own_name(o) + (f" counts {n(fc[o])} B" if fc.get(o) else "") + source_link(o) for o in own]
    if rn["together"]:
        parts.append(f"its filters together count {n(rn['together'])} B that Knots does not")
    knots_refuses = any(classify.DATA_REASONS.match(r) for r in knots_rs)
    # Knots' own rules, with the bytes each one counts, where the engine measured them
    # a rule Knots applies with no switch goes by its name: the switch is Plumb's
    kparts = [(KNOTS_RULE_NAMES[o] if o in KNOTS_HAS_NO_SWITCH else f"<code>{esc(o)}</code>") + f" counts {n(knots_bytes(fc, o))} B{knots_source(fc, o)}"
              for o in rn["knots"]]
    krules = f'Knots&#39; rules refuse it: {"; ".join(kparts)}.' if kparts else "Knots&#39; rules refuse it."
    also = f" It is also over {size42}; Knots&#39; is {DATACARRIER_SIZE['knots']}." if by42 else ""
    # a pull request Plumb carries ahead of Knots (KNOTS_AHEAD) gets its own sentence, and so do -rejectbpub and
    # -rejectunprovenkeys (BPUB_GROUP)
    ah = " ".join(x for x in (ahead_sentence(fc, knots_refuses or bool(parts)), group_sentence(fc)) if x)
    ah = f" {ah}" if ah else ""
    if parts:
        if knots_refuses:
            return f'<div class="by">{krules}{ah} Plumb&#39;s own filters add: {"; ".join(parts)}.{also}</div>'
        return f'<div class="by">Refused by Plumb&#39;s own filters: {"; ".join(parts)}.{ah}{also}</div>'
    if knots_refuses:
        return f'<div class="by">{krules}{ah} None of Plumb&#39;s own filters is needed here.{also}</div>'
    if ah:
        return f'<div class="by">{KNOTS_NAME} relays it.{ah}{also}</div>'
    extra = [r for r in data_rs if r not in knots_rs]
    return f'<div class="by">Knots relays it; the refusal comes from rules Knots does not have: {", ".join(f"<code>{esc(r)}</code>" for r in extra)}.{also}</div>'


def verdict_html(s):
    cells = []
    for k, name in VERDICT_NAMES:
        rs = s["v"][k]
        dc = (s.get("dc") or {}).get(k)
        total = sum(dc) if dc else 0
        data_rs = [r for r in rs if classify.DATA_REASONS.match(r)]
        if rs:
            res = '<span class="stop">Refuses it</span>'
            why = rule_list(rs, dc, k)
            if not data_rs:
                why += '<div class="by">Not a data rule.</div>'
            elif k == "plumb":
                why += plumb_by(s, data_rs)
        else:
            res = '<span class="pass">Relays and mines it</span>'
            text = "this one gets past its filters" if k == "plumb" and s["missed"] else "no rule matches"
            text += f"; counts {n(total)} B of data, inside the {DATACARRIER_SIZE[k]}-byte allowance" if total else ", no data counted"
            why = f'<div class="why">{text}</div>' + refuse_with(k, name, s, total)
        cells.append(f'<div class="{"plumb" if k == "plumb" else ""}"><div class="who">{name}</div>{res}{why}</div>')
    return f'<div class="verd">{"".join(cells)}</div>'


def knots_counts(s):
    """Whether this transaction's record has Knots counting data in it."""
    return sum((s.get("dc") or {}).get("knots", [0, 0])) > 0


def knots_acts(s):
    """Whether this transaction's record has Knots counting data in it or giving a reason."""
    return bool(s["v"]["knots"]) or knots_counts(s)


def filter_line(t, s=None):
    """The type's filter line. Given the transaction's record, a line saying Knots counts it as data shows only where
    Knots counts data in it, and a line naming a rule Knots ships only where Knots counts data or gives a reason."""
    i = info(t)
    if i.get("line"):
        # a type that names its own filters (the padded fake multisig); its line_knots, which says Knots counts it as
        # data, only where Knots counts data in it
        if i.get("line_knots") and s is not None and knots_counts(s):
            return prose(i["line_knots"])
        return prose(i["line"])
    if i.get("option") == DATACARRIER:
        return (f'{PLUMB_NAME}&#39;s default <code>datacarriersize={DATACARRIER_SIZE["plumb"]}</code> refuses this kind once it counts '
                f'more than {DATACARRIER_SIZE["plumb"]} bytes; Knots&#39; default is {DATACARRIER_SIZE["knots"]}.')
    if i.get("option") and i["filter"] in (PLUMB, KNOTS):
        prs = " ".join(f'<a href="{u}">{esc(l)}</a>' for l, u in i.get("prs", []))
        if i.get("knots_since") and i["option"] in KNOTS_HAS_NO_SWITCH:
            # Knots took the rule in without a switch; the option is Plumb's
            if s is not None and not knots_counts(s):
                return ""
            return (f'Knots counts it as data by default since {i["knots_since"]}{" (" + prs + ")" if prs else ""}; '
                    f'Plumb keeps a switch, <code>{esc(i["option"])}</code>.')
        if i["filter"] == KNOTS and s is not None and not knots_acts(s):
            return ""
        if i.get("knots_since"):
            return f'Knots ships <code>{esc(i["option"])}</code> since {i["knots_since"]}{" (" + prs + ")" if prs else ""}.'
        who = "Plumb ships" if i["filter"] == PLUMB else "Knots ships"
        return f'{who} <code>{esc(i["option"])}</code>{" (" + prs + ")" if prs else ""}.'
    if i["filter"] == NOT_SPAM:
        return f'Refused under <code>{esc(i["option"])}</code>, but <a href="/about/#bar">not spam</a>, so not counted as sewage.'
    if i["filter"] == KNOTS:
        return "" if s is not None and not knots_counts(s) else "Knots counts it as data by default."
    if i["filter"] == NONE and i.get("prs"):
        prs = ", ".join(f'<a href="{u}">{esc(l)}</a>' for l, u in i["prs"])
        return f"No shipped filter yet. In review: {prs}."
    return ""


def dissection(s, paid_to, rate_ctx):
    t = s["types"][0] if s["types"] else "unknown"
    i = info(t)
    cls = "dis" + (" gray" if s["tier"] == "gray" else "") + (" missed" if s["missed"] else "")
    tier_stamp = (f'<span class="stamp sm g-raw">Sewage</span>' if s["tier"] == "sewage" else '<span class="stamp sm" style="color:var(--gray)">Gray water</span>')
    if s["missed"]:
        tier_stamp += ' <span class="stamp sm" style="color:var(--miss)">Plumb miss</span>'
    vbytes = s["vsize"]
    # A run type's payload is counted in the reveal; show the bytes the policy code counted here.
    shown = sum(r["data"] for r in s["ins"]) + sum(r["data"] for r in s["outs"]) if i.get("staged") else s["data"]
    share = min(1, shown / max(1, s.get("size", s["w"] / 4))) if shown else 0
    feerate = s["fee"] / vbytes if vbytes else 0
    others = "".join(f'<span class="chip">{esc(l)}</span>' for l in s["labels"][1:])
    note = ""
    if s["missed"]:
        note = f'<div class="note"><b>{PLUMB_NAME} relays this.</b> {prose(i.get("note", ""))} {"" if i.get("line") else filter_line(t, s)}</div>'
    return f'''<section class="{cls}" id="tx-{s["txid"][:16]}">
<div class="hd">{tier_stamp}<h3>{esc(i["name"])}</h3><span class="muted small">{esc(s["labels"][0]) if s["labels"] else ""}</span></div>
<div class="txid"><a href="/tx/{s["txid"]}">{s["txid"]}</a></div>
<p>{prose(i["what"])} <span class="muted">{prose(i["how"])}</span></p>
{f'<p class="small">{others}</p>' if others else ""}
<div class="anat"><div><h4>Inputs ({n(len(s["ins"]))})</h4><div class="io">{io_html(s["ins"], "in", missed=s["missed"])}</div></div>
<div><h4>Outputs ({n(len(s["outs"]))})</h4><div class="io">{io_html(s["outs"], "out")}</div></div></div>
<div class="small muted">{"Counted as data" if i.get("staged") else "Payload"}: <b class="num" style="color:var(--text)">{n(shown)} bytes</b> of a {n(s.get("size", vbytes))}-byte transaction ({n(vbytes)} vB).
Fee <span class="num">{n(s["fee"])}</span> sat ({feerate:.1f} sat/vB), paid {paid_to}.</div>
<div class="fill" title="Share of the transaction that is {"counted as data" if i.get("staged") else "payload"}"><span style="width:{share * 100:.1f}%;background:var(--sewage)"></span><span style="flex:1"></span></div>
{verdict_html(s)}
{f'<p class="small" style="margin:10px 0 0">{filter_line(t, s)}</p>' if filter_line(t, s) and not s["missed"] and not (i.get("option") == DATACARRIER and "p83" in s) else ""}
{note}
</section>'''


PAYOUTS_SHOWN = 10  # coinbase outputs listed before the rest go under "The other N outputs"


def coinbase_payouts(rec):
    """Every output the coinbase pays, largest first, each address opening Address Lookup."""
    try:
        with open(f"{TXD}/{rec['h']}.json") as f:
            cb = json.load(f).get("cb") or {}
    except (OSError, ValueError):
        return ""
    outs = sorted((o for o in cb.get("o", []) if o.get("a", 0) > 0), key=lambda o: -o["a"])
    if not outs:
        return ""
    total = sum(o["a"] for o in outs)
    pool = rec["pool"]
    on_file = pool_addresses().get(pool, set())

    def row(o):
        ad = o.get("ad")
        to = (f'<code class="ad">{esc(ad)}</code> <a class="small" href="/address/#{esc(ad)}">look up</a>' if ad
              else f'<span class="muted">{esc(TYPE_SHORT.get(o["t"], o["t"]))} output, no address</span>')
        note = f"on file for {esc(pool)}" if ad in on_file else ""
        return f'<tr><td>{to}</td><td class="r num">{btc(o["a"], 8)}</td><td class="r num">{pct(o["a"] / total)}</td><td class="small muted">{note}</td></tr>'

    head = '<tr><th>Paid to</th><th class="r">BTC</th><th class="r">Share</th><th></th></tr>'
    shown, rest = outs[:PAYOUTS_SHOWN], outs[PAYOUTS_SHOWN:]
    other = "The other output" if len(rest) == 1 else f"The other {n(len(rest))} outputs"
    more = (f'<details class="more"><summary>{other}</summary>'
            f'<div class="tw"><table>{head}{"".join(row(o) for o in rest)}</table></div></details>') if rest else ""
    n_ad = sum(1 for o in outs if o.get("ad"))
    look = ("" if not n_ad else " The address has a look up link to Address Lookup." if n_ad == 1
            else " Each address has a look up link to Address Lookup.")
    return (f'<h2>Coinbase payouts</h2><p class="muted">The <a href="/tx/{esc(cb["id"])}">coinbase</a> pays {btc(total, 8)} BTC in '
            f'{plural(len(outs), "output")}.{look}</p>'
            f'<div class="tw"><table>{head}{"".join(row(o) for o in shown)}</table></div>{more}')


def gray_table(gray):
    if not gray:
        return ""
    rows = []
    for s in gray[:400]:
        t = s["types"][0] if s["types"] else "unknown"
        rows.append(f'<tr id="tx-{s["txid"][:16]}"><td><a href="/guide/#{t}">{esc(info(t)["name"])}</a></td><td class="mono small"><a href="/tx/{s["txid"]}">{s["txid"][:16]}…</a></td>'
                    f'<td class="r num">{n(s["data"])}</td><td class="r num">{n(s["vsize"])}</td><td class="r num">{n(s["fee"])}</td></tr>')
    more = f'<p class="small muted">{n(len(gray) - 400)} more not listed.</p>' if len(gray) > 400 else ""
    ns = sum(1 for s in gray if s["types"] and info(s["types"][0])["filter"] == NOT_SPAM)
    what = f"small notes inside {PLUMB_NAME}&#39;s {DATACARRIER_SIZE['plumb']}-byte default" + (", and refused transactions that are not spam" if ns else "")
    return f'''<details class="more"><summary>{n(len(gray))} gray-water transactions: {what}</summary>
<div class="tw"><table><tr><th>Kind</th><th>Transaction</th><th class="r">Data bytes</th><th class="r">vB</th><th class="r">Fee sat</th></tr>{"".join(rows)}</table></div>{more}</details>'''


HEADER_BYTES = 164   # a block's header since the fork (FORK), so in every block graded here; it was 80 before


def coinbase_vsize(rec):
    """The coinbase's virtual size, from the block record's own numbers. A block's weight is four times
    its header and the count of its transactions (a varint), plus the weight of every transaction. So
    what is left of rec["w"] after the header, the count and the other transactions (rec["txw"]) is the
    coinbase's weight, and its virtual size is a quarter of that, rounded up. The block's transaction
    file has the same figure as the node gave it (its "cb" record, "vs")."""
    count = 1 if rec["ntx"] < 253 else 3 if rec["ntx"] <= 0xFFFF else 5
    return (rec["w"] - rec["txw"] - 4 * (HEADER_BYTES + count) + 3) // 4


def block_page(rec, s, prev_h, next_h, tip):
    label, cls = GRADE[s["grade"]]
    sew = [x for x in rec["spam"] if x["tier"] == "sewage"]
    gray = [x for x in rec["spam"] if x["tier"] == "gray"]
    sew.sort(key=lambda x: (-x["missed"], -x["data"]))
    mw = sum(x["w"] for x in sew if x["missed"])                      # the sewage Plumb lets through
    pay_w = rec["w"] - rec["gray"]["w"] - rec["sewage"]["w"]           # payments, plus the coinbase that pays them
    bw = rec["w"] or 1                                                 # the legend's shares are of the block's own weight
    # The map's entries are [virtual size, fee, tier, index into "spam" or -1], one for each transaction after the
    # coinbase, in block order (the record keeps them so). The coinbase gets its entry here, last: tier 0, drawn as
    # a payment, which is where the legend counts it, with -2 in place of the index so the page can name it.
    mapdata = {"h": rec["h"], "pn": PLUMB_NAME, "map": rec["map"] + [[coinbase_vsize(rec), 0, 0, -2]],
               "spam": [{"id": x["txid"][:16], "n": info(x["types"][0])["name"] if x["types"] else "Data",
                                             "d": x["data"], "m": 1 if x["missed"] else 0} for x in rec["spam"]]}
    pool = rec["pool"]
    dtm = who(rec) != pool
    total_fees = rec["fees"]
    if s["sn"]:
        paid = "paid" if dtm else f"paid {esc(pool)}"
        verdict = (f'{n(s["sn"])} sewage transaction{"s" if s["sn"] != 1 else ""} took <b>{pct(s["share"])}</b> of this block '
                   f'and {paid} <b>{btc(s["sf"])} BTC</b>, {pct(s["sf"] / total_fees if total_fees else 0)} of its fees.')
        if s["sm"]:
            verdict += (" One of them gets" if s["sm"] == 1 else f' {n(s["sm"])} of them get') + f" past {PLUMB_NAME}'s filters."
        caught = s["ps"]
        if caught:
            verdict += f' A Plumb node refuses {n(caught)} of the {n(s["sn"])}.'
    elif s["gn"]:
        verdict = f'No sewage. {n(s["gn"])} small note{"s" if s["gn"] != 1 else ""} inside {PLUMB_NAME}&#39;s default {DATACARRIER_SIZE["plumb"]}-byte data allowance.'
    else:
        verdict = "Every transaction in this block is a payment. Not one byte of data."
    k = past(s)
    past_line = ""
    if k:
        what = "One of its transactions is one" if k == 1 else f"{n(k)} of its transactions are ones"
        them = "it" if k == 1 else "them"
        text_only = named_by_payout(rec["h"], pool) is False
        past_line = (f'<p style="margin-top:10px;max-width:70ch"><b style="color:var(--miss)">Past the defaults.</b> '
                     f'{what} Knots and Plumb refuse at their default settings. A node at those defaults does not accept {them} '
                     f'from peers or put {them} in a block unless its operator overrides the refusal.'
                     + (f' The name {esc(pool)} comes from this block&#39;s coinbase text alone, which anyone can write.' if text_only else "")
                     + f' <a href="/past-defaults/">Every block like this</a>. {SETTINGS_LINK}.</p>')
    nav = (f'<div class="navpn">{f"<a href=/block/{prev_h}/>&larr; {prev_h}</a>" if prev_h else ""}'
           f'{f"<a href=/block/{next_h}/>{next_h} &rarr;</a>" if next_h else ""}</div>')
    share_text = f"Block {rec['h']}, {by_text(rec)}: {label.lower()}" + (f", {pct(s['share'])} of the block is spam." if s["sn"] else ".")
    body = f'''<div class="bhead"><div class="t"><div class="kicker">Sample report</div>
<h1>Block {rec["h"]}</h1>
<div class="meta"><span>{by_html(rec)[0].upper() + by_html(rec)[1:]}</span><span>{tm(rec["t"])}</span><span><b class="num">{n(rec["ntx"])}</b> transactions</span>
<span><b class="num">{pct(rec["w"] / BLOCK_MAX_W)}</b> full</span><span>Fees <b class="num">{btc(total_fees)}</b> BTC</span></div>
<p style="margin-top:14px;max-width:70ch">{verdict}</p>{past_line}{dtm_line(rec)}
<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">{nav}<button class="copy" data-copy="{esc(share_text)} {SITE}/block/{rec["h"]}/">Copy share link</button></div></div>
<div class="stampbox">{stamp(s["grade"])}</div></div>
<div class="mapbox"><canvas id="map" aria-label="Map of every transaction in the block, sized by virtual size"></canvas><div class="tip"></div></div>
<div class="legend"><span><i style="background:var(--water);opacity:.55"></i>Payment {pct(pay_w / bw)}</span><span><i style="background:var(--gray)"></i>Gray water (small note) {pct(rec["gray"]["w"] / bw)}</span>
<span><i style="background:var(--sewage)"></i>Sewage {pct((rec["sewage"]["w"] - mw) / bw)}</span><span><i style="border:2px solid var(--miss)"></i>Sewage {PLUMB_NAME} misses {pct(mw / bw)}</span></div>
<script type="application/json" id="mapdata">{json.dumps(mapdata, separators=(",", ":"))}</script>
'''
    body += coinbase_payouts(rec)
    if sew:
        body += f'<h2>Dissection</h2><p class="muted">Every sewage transaction in the block, what it hides and where, and what each node policy does with it.</p>'
        body += "".join(dissection(x, "into this block&#39;s coinbase" if dtm else f"to {esc(pool)}", None) for x in sew[:200])
        if len(sew) > 200:
            body += f'<p class="muted">{n(len(sew) - 200)} more sewage transactions not shown.</p>'
        if s["ps"]:
            body += plumb_cta(f"A Plumb node refuses {n(s['ps'])} of these {n(s['sn'])}.")
    body += gray_table(gray)
    og = f"/og/block/{rec['h']}.png" if s["sn"] else None
    desc = f"{by_text(rec)[0].upper() + by_text(rec)[1:]}. " + (f"{pct(s['share'])} of the block is spam: {n(s['sn'])} transactions." if s["sn"] else f"{label}: no sewage.")
    return page(f"/block/{rec['h']}/", f"Block {rec['h']}: {label}", body, nav="blocks", desc=desc, og=og, tip=tip, mud=s["share"])


# ---------------------------------------------------------------- transaction page

# The rule behind each refusal reason: what it means and the option it comes from, at the defaults.
# A reason not listed is shown by its code alone. The options are stock Knots' unless PLUMB_OPTIONS has them.
RULES = {
    "tokens-olga": ("the OLGA `stamp:` framing in P2WSH outputs", "-rejecttokens"),
    "tokens-runes": ("a Runes message in OP_RETURN", "-rejecttokens"),
    "tokens-counterparty": ("a Counterparty message in OP_RETURN", "-rejecttokens"),
    "tokens-json": ("a JSON token message in OP_RETURN", "-rejecttokenmessages"),
    "tokens-omni": ("an Omni Layer message in OP_RETURN", "-rejecttokenmessages"),
    "parasite-cat21": ("a CAT-21 mint, nLockTime 21", "-rejectparasites"),
    "txn-datacarrier-nonstandard": ("data outside OP_RETURN", "-acceptnonstddatacarrier=0"),
    "txn-datacarrier-exceeded": ("data counted, over the allowance", "-datacarriersize"),
    "bare-datacarrier": ("an OP_RETURN with no payment output beside it", "-permitbaredatacarrier=0"),
    "bare-multisig": ("a bare multisig output", "-permitbaremultisig=0"),
    "bare-pubkey": ("a bare public key output", "-permitbarepubkey=0"),
    "multi-op-return": ("more than one OP_RETURN output", None),
    "dust": ("an output below the dust limit", "-dustrelayfee"),
    "scriptpubkey": ("an output script the policy does not relay, such as an OP_RETURN over the data size limit", None),
    "version": ("a transaction version outside 1 to 3", None),
    "tx-size": ("a transaction over the size limit", None),
    "bad-txns-too-many-sigops": ("over 16,000 signature checks, or too few weight units for each", "-bytespersigopstrict"),
}


def tx_page(tip):
    body = f'''<div id="txapp" data-plumb="{esc(PLUMB_NAME)}">
<div class="hero"><div class="kicker">Transaction</div><h1>Look up a transaction</h1>
<p class="lede">Paste a transaction id from any block, height {FORK} on. The page shows what the transaction does, what it carries, and what Knots and {esc(PLUMB_NAME)} would do with it.</p></div>
<form class="txform"><input class="mono" spellcheck="false" autocomplete="off" placeholder="Transaction id (64 hex characters)" aria-label="Transaction id"><button class="btn">Look up</button></form>
<div class="txout" aria-live="polite"></div>
<noscript><p class="muted">This page needs JavaScript to load the transaction.</p></noscript></div>'''
    return page("/tx/", "Transaction", body, desc="What a Bitcoin transaction does, what it carries, and what each node policy does with it.", tip=tip)


def write_gz(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with gzip.open(tmp, "wb", compresslevel=6) as f:
        f.write(json.dumps(obj, separators=(",", ":")).encode())
    os.replace(tmp, path)


def read_gz(path):
    try:
        with gzip.open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def shard_key(txid):
    """Index shard (first three hex characters) and the key within it (the next 13)."""
    return txid[:3], txid[3:16]


def txids_of(h):
    with open(f"{TXD}/{h}.json") as f:
        d = json.load(f)
    return [d["cb"]["id"]] + [t["id"] for t in d["tx"]]


def publish_txd(out, heights):
    """Copy the transaction files for `heights` into the site and point the index at them."""
    shards = collections.defaultdict(dict)
    heights = [h for h in heights if os.path.exists(f"{TXD}/{h}.json")]
    for h in heights:
        for txid in txids_of(h):
            s, k = shard_key(txid)
            shards[s][k] = h
    # Index first: a block file that is missing gets published again, an index entry would not.
    for s, entries in shards.items():
        p = f"{out}/d/i/{s}.json.gz"
        cur = read_gz(p)
        cur.update(entries)
        write_gz(p, cur)
    for h in heights:
        with open(f"{TXD}/{h}.json") as f:
            write_gz(f"{out}/d/b/{h}.json.gz", json.load(f))


def rebuild_tx_index(out, heights):
    """Write every index shard from scratch, through 16 temporary files to keep memory small."""
    with tempfile.TemporaryDirectory(dir=HOME) as tmp:
        files = {c: open(f"{tmp}/{c}", "w") for c in "0123456789abcdef"}
        for h in heights:
            if os.path.exists(f"{TXD}/{h}.json"):
                for txid in txids_of(h):
                    files[txid[0]].write(f"{txid} {h}\n")
        for f in files.values():
            f.close()
        for c in "0123456789abcdef":
            shards = collections.defaultdict(dict)
            with open(f"{tmp}/{c}") as f:
                for line in f:
                    txid, h = line.split()
                    s, k = shard_key(txid)
                    shards[s][k] = int(h)
            for s, entries in shards.items():
                write_gz(f"{out}/d/i/{s}.json.gz", entries)


def drop_from_tx_index(out, heights):
    """Before a reorg removes `heights`, take their transactions out of the index and the site."""
    shards = collections.defaultdict(set)
    for h in heights:
        if not os.path.exists(f"{TXD}/{h}.json"):
            continue
        for txid in txids_of(h):
            s, k = shard_key(txid)
            shards[s].add(k)
        p = f"{out}/d/b/{h}.json.gz"
        if os.path.exists(p):
            os.remove(p)
    for s, keys in shards.items():
        p = f"{out}/d/i/{s}.json.gz"
        cur = read_gz(p)
        for k in keys:
            if cur.get(k) in heights:
                del cur[k]
        write_gz(p, cur)


def tx_catalog():
    """What the transaction page needs to name and explain a finding."""
    types = {t: {k: i[k] for k in ("name", "what", "how", "filter", "option", "knots_since", "line", "line_knots", "note", "staged", "case") if k in i}
             | {"prs": i.get("prs", [])} for t, i in TYPES.items()}
    return {"plumb": PLUMB_NAME, "verdicts": VERDICT_NAMES, "rules": RULES, "sources": {**KNOTS_SOURCE, **FILTER_SOURCE},
            "plumb_options": sorted(PLUMB_OPTIONS), "plumb_own": sorted(PLUMB_OWN), "knots_rules": list(KNOTS_RULES),
            "knots_no_switch": sorted(KNOTS_HAS_NO_SWITCH), "knots_rule_names": KNOTS_RULE_NAMES, "recount": [RECOUNT, RECOUNT_URL],
            "knots_source": KNOTS_SOURCE, "knots_ahead": KNOTS_AHEAD, "bpub_group": [BPUB_GROUP, *KNOTS_525],
            "knots_name": KNOTS_NAME, "dcsize": DATACARRIER_SIZE, "types": types,
            "limits": {"dcsize": DATACARRIER_SIZE, "mss": MAXSCRIPTSIZE_DEFAULT, "dust": DUSTRELAYFEE_DEFAULT,
                       "mss_floor": MIN_USEFUL_SCRIPT_LIMIT, "dust_max": MAX_DUST_RATE,
                       "bpss": BYTESPERSIGOPSTRICT_DEFAULT, "bpss_max": MAX_USEFUL_SIGOP_STRICT},
            "filters": {"knots": KNOTS, "plumb": PLUMB, "none": NONE, "allowed": ALLOWED, "notspam": NOT_SPAM},
            "known": {k: {"name": a, "what": b} for k, (a, b) in KNOWN.items()}}


# ---------------------------------------------------------------- other pages

def shame_tables(idx, key, seconds, min_blocks):
    blocks = window_blocks(idx, seconds)
    ps = pool_stats(blocks)
    ranked = sorted([p for p in ps.values() if p["blocks"] >= min_blocks and p["sn"]], key=lambda p: -p["share"])
    honor = sorted([p for p in ps.values() if p["blocks"] >= min_blocks and not p["sn"]], key=lambda p: -p["blocks"])
    small = sorted([p for p in ps.values() if p["blocks"] < min_blocks and p["sn"]], key=lambda p: -p["sw"])
    return blocks, ps, ranked, honor, small


def shame_pane(idx, key, label, seconds, min_blocks):
    blocks, ps, ranked, honor, small = shame_tables(idx, key, seconds, min_blocks)
    tot = totals(blocks)
    # The window of the same length before this one, for the line under each pool that says which way it
    # went. Since the fork has none.
    earlier = before_blocks(idx, seconds)
    before = pool_stats(earlier)
    tot_before = totals(earlier) if earlier else None
    then = f"the {label} before"
    pod = []
    for i, p in enumerate(ranked[:3]):
        pod.append(f'''<div class="panel">{outfall(p["share"])}<div class="place">{["Worst", "Second", "Third"][i]}, {label}</div>
<div class="name">{pool_link(p["pool"])}</div><div class="big g-raw">{pct(p["share"])}</div>
<div class="small muted">of its block space went to sewage. {n(p["sn"])} transactions in {n(p["dirty"])} of {n(p["blocks"])} blocks,
{btc(p["sf"])} BTC in fees taken for them.</div><div style="margin-top:10px"><span class="letter sm gr-{p["letter"]}">{p["letter"]}</span> <span class="small muted">{LETTER_TEXT[p["letter"]]}</span></div></div>''')
    mx = max([p["share"] for p in ranked] or [0])
    rows = []
    for i, p in enumerate(ranked):
        worst = p["worst"]
        rows.append(f'''<tr class="{"rank1" if i == 0 else ""}"><td class="rank">{i + 1}</td><td>{pool_link(p["pool"])}</td>
<td><span class="letter sm gr-{p["letter"]}">{p["letter"]}</span></td>
<td>{barcell(p["share"], mx)}<span class="num">{pct(p["share"], 2)}</span>{before_line(p["pool"], p["share"], before, min_blocks) if earlier else ""}</td>
<td class="r num">{n(p["sn"])}</td><td class="r num">{n(p["dirty"])} / {n(p["blocks"])}</td>
<td class="r num">{size(p["sd"])}</td><td class="r num">{btc(p["sf"])}</td>
<td class="r num">{pct(p["fee_share"])}</td>
<td>{f'<a href="/block/{worst["h"]}/">{worst["h"]}</a> <span class="faint">({pct(worst["share"])})</span>' if worst else ""}</td></tr>''')
    table = f'''<div class="tw"><table><tr><th>#</th><th>Pool</th><th>Grade</th><th>Sewage share of block space{f'<div class="thsub">and the {label} before</div>' if earlier else ""}</th><th class="r">Sewage txs</th>
<th class="r">Dirty blocks</th><th class="r">Payload</th><th class="r">Spam fees BTC</th><th class="r">Of fee income</th><th>Worst block</th></tr>{"".join(rows)}</table></div>'''
    worst_blocks = sorted([b for b in blocks if b["sn"]], key=lambda b: -b["sd"])[:10]
    wb = "".join(f'<tr><td><a href="/block/{b["h"]}/">{b["h"]}</a></td><td>{pool_link(who(b))}</td><td>{stamp(b["grade"], True)}</td>'
                 f'<td class="r num">{pct(b["share"])}</td><td class="r num">{n(b["sn"])}</td><td class="r num">{size(b["sd"])}</td>'
                 f'<td>{esc(info(b["top"][1])["name"]) if b["top"] else ""}</td></tr>' for b in worst_blocks)
    hon = "".join(f'<tr><td>{pool_link(p["pool"])}{before_line(p["pool"], 0, before, min_blocks, then) if earlier else ""}</td>'
                  f'<td class="r num">{n(p["blocks"])}</td></tr>' for p in honor)
    sm = ""
    if small:
        sm = ('<p class="small muted" style="margin-top:12px">Also mined sewage, with too few blocks to rank: ' +
              ", ".join(f'{pool_link(p["pool"])} ({n(p["sn"])} in {n(p["blocks"])} block{"s" if p["blocks"] != 1 else ""})' for p in small[:30]) + ".</p>")
    return f'''<div class="tabpane{" on" if key == "7d" else ""}" id="w-{key}" data-group="shame">
<div class="tiles"><div class="tile"><div class="v g-raw">{pct(tot["share"], 2)}</div><div class="l">of all block space was sewage, <b>by weight</b></div>{f'<div class="s">{pct(tot_before["share"], 2)} the {label} before</div>' if earlier else ""}</div>
{volume_tile(tot, tot_before, label)}
<div class="tile"><div class="v">{n(tot["sn"])}</div><div class="l">sewage transactions mined</div></div>
<div class="tile"><div class="v">{btc(tot["sf"])}</div><div class="l">BTC paid to miners to carry it</div></div>
<div class="tile"><div class="v">{n(tot["clean"])} <span class="muted" style="font-size:1rem">/ {n(tot["blocks"])}</span></div><div class="l">blocks with no sewage</div></div></div>
{TWO_SHARES}
<div class="podium">{"".join(pod) or '<div class="panel">No pool with enough blocks mined sewage in this window.</div>'}</div>
<h3>Every pool that mined sewage <span class="muted small">(at least {min_blocks} blocks in the window)</span></h3>
<p class="small muted" style="margin-bottom:8px">Each share is the weight of a pool&#39;s sewage divided by the weight of every block it mined in the window, pristine blocks included. <a href="/about/#pools">How pool grades work</a>.</p>
{table if ranked else '<p class="muted">Nobody, in this window.</p>'}{sm}
<div class="grid2 lead" style="margin-top:26px"><div><h3>Biggest dumps</h3><div class="tw"><table><tr><th>Block</th><th>Pool</th><th>Grade</th><th class="r">Share</th><th class="r">Txs</th><th class="r">Payload</th><th>Main kind</th></tr>{wb}</table></div></div>
<div class="honor"><h3>Clean water roll</h3><p class="small muted" style="margin-bottom:8px">Pools with {min_blocks} or more blocks in the window and not one sewage transaction.</p>
<div class="tw"><table><tr><th>Pool</th><th class="r">Blocks</th></tr>{hon or '<tr><td colspan="2" class="muted">Nobody qualified.</td></tr>'}</table></div></div></div>
</div>'''


def shame_page(idx, tip):
    tabs = "".join(f'<button data-pane="w-{k}"{" class=on" if k == "7d" else ""}>{l}</button>' for k, l, _, _ in WINDOWS)
    panes = "".join(shame_pane(idx, k, l, s, m) for k, l, s, m in WINDOWS)
    body = f'''<div class="hero"><div class="kicker">Hall of Shame</div><h1>Who is mining the sewage</h1>
<p class="lede">Pools ranked by how much of their block space went to spam. A pool lands here by choosing what goes into its blocks, and it gets off the list the same way.</p>
<p class="small muted" style="margin-top:8px">Blocks holding transactions that Knots and Plumb refuse at their defaults are listed on <a href="/past-defaults/">Past the defaults</a>.</p></div>
<div class="tabs" data-group="shame">{tabs}</div>{panes}
<p class="small muted" style="margin-top:22px">Grades: A under 0.05% of block space is sewage, B under 0.25%, C under 1%, D under 4%, F above that. <a href="/about/#pools">How pool grades work</a>.
{DATUM_NOTE}</p>
{plumb_cta("Every pool on this page can leave it with one binary swap.")}'''
    return page("/shame/", "Hall of Shame", body, nav="shame", desc="Pools ranked by how much of their block space went to spam.", og="/og/shame.png", tip=tip,
                mud=totals(window_blocks(idx, 7 * 86400))["share"], scripts=("pool.js",))


# The recommended filter settings for Knots 29.5.1, written out, and Plumb's five on top. Every value is
# the default except datacarriersize, datacarriercost and bytespersigopstrict (see conf_stricter).
# rejectdeadbranches and rejectbpub came into Knots with 29.4.3 (knots#400, #463); the bare-envelope and
# unproven-key rules came in too (knots#319, #422) but with no switch, so only Plumb's files name them. They cover the filters on Knots' Spam filtering tab
# (src/qt/optionsdialog.cpp) other than its fee, dust, rate-limit, package-size, unknown-witness and
# bare-anchor settings, plus datacarrier, datacarrierfullcount and corepolicy. Tested on
# regtest: each binary starts with its file and logs every line.
SETTINGS_KNOTS = ("corepolicy=0", "acceptnonstdtxn=0", "rejecttokens=1", "rejectparasites=1", "rejectdeadbranches=1", "rejectbpub=1",
                  "subdustfeepenalty=1", "datacarrier=1", "datacarriersize=42", "datacarrierfullcount=1", "datacarriercost=2",
                  "acceptnonstddatacarrier=0", "permitbaredatacarrier=0", "permitbarepubkey=0", "permitbaremultisig=0",
                  "permitephemeral=anchor,-send,-dust", "maxscriptsize=1650", "maxtxlegacysigops=2500",
                  "bytespersigop=20", "bytespersigopstrict=51")
SETTINGS_PLUMB = ("rejectfakeoutputs=1", "rejectbareenvelopes=1", "rejectfakemultisig=1", "rejecttokenmessages=1", "rejectunverifiedwitness=1",
                  "rejectunprovenkeys=1")
# Plumb switches for rules Knots applies with no switch of its own (since 29.4.3)
KNOTS_HAS_NO_SWITCH = {"-rejectbareenvelopes", "-rejectfakemultisig"}
# What a page calls those rules where it means Knots' (the names /check/ and plumbnode.org use)
KNOTS_RULE_NAMES = {"-rejectfakemultisig": "the unproven-key rule", "-rejectbareenvelopes": "the bare-envelope rule"}
# The data-counting rules the engine measures one at a time ("fc"), split by whose they are: Knots 29.5.1
# applies the first four by default (two of them with no switch, which Plumb adds), Plumb alone the rest:
# -rejectfakeoutputs and, since plumb12, -rejectunverifiedwitness, both measured, and -rejecttokenmessages,
# which names itself in its reason.
KNOTS_RULES = ("-rejectdeadbranches", "-rejectbareenvelopes", "-rejectfakemultisig", "-rejectbpub")
PLUMB_OWN = {"-rejectfakeoutputs", "-rejecttokenmessages", "-rejectunverifiedwitness"}
# The engine also measures knots#470's recount on its own (fc "knots#470": what Plumb counts from the keys a
# signature verified against beyond the count from the script alone). Knots has the recount since 29.5.1, as part
# of its unproven-key rule, so those bytes are Knots' too: Plumb's -rejectfakemultisig count includes them, and
# so does what knots_bytes gives for Knots' rule. The fc key keeps its name, so a page can link the pull request.
RECOUNT = "knots#470"
RECOUNT_URL = "https://github.com/bitcoinknots/bitcoin/pull/470"
KNOTS_SOURCE = {"-rejectdeadbranches": ("knots#400", "https://github.com/bitcoinknots/bitcoin/pull/400"),
                "-rejectbareenvelopes": ("knots#319", "https://github.com/bitcoinknots/bitcoin/pull/319"),
                "-rejectfakemultisig": ("knots#422", "https://github.com/bitcoinknots/bitcoin/pull/422"),
                "-rejectbpub": ("knots#463", "https://github.com/bitcoinknots/bitcoin/pull/463")}
# Pull requests Plumb carries that change one of Knots' rules and that the Knots release named here does not have, with
# the rule they change. The engine measures each on its own under its name in fc (fc "knots#525": what knots#525 adds
# to -rejectbpub's count), and the Knots column counts without it, so those bytes are Plumb's alone: knots_bytes leaves
# them out of Knots' rule. Drop an entry when the Knots release named here takes the pull request in. None at the moment:
# knots#525, which Plumb carries since plumb16, goes with BPUB_GROUP.
KNOTS_AHEAD = {}
# -rejectbpub and -rejectunprovenkeys go by one name on every page, with the bytes the two count between them, which
# plumb-check measures with both turned off at once (fc BPUB_GROUP, as txdetail.site_fc keeps it). -rejectbpub is Knots'
# rule, which Plumb carries with knots#525 (Knots 29.5.1 does not have it); -rejectunprovenkeys is Plumb's own since
# plumb17.
BPUB_GROUP = txdetail.BPUB_GROUP
KNOTS_525 = ("knots#525", "https://github.com/bitcoinknots/bitcoin/pull/525")


def load_filters():
    """Plumb's filter manifest, from the Plumb checkout when it is there."""
    try:
        with open(FILTERS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


PLUMB_FILTERS = load_filters()
# Each Plumb option with its source and link: the manifest, else the field guide's PR links.
FILTER_SOURCE = ({x["option"]: (x["source"], x["url"]) for x in PLUMB_FILTERS}
                 or {i["option"]: i["prs"][0] for i in TYPES.values() if i.get("filter") == PLUMB and i.get("prs")})
PLUMB_OPTIONS = set(FILTER_SOURCE) | {"-" + x.split("=")[0] for x in SETTINGS_PLUMB}
SETTINGS_GREP = 'grep -E "Bitcoin (Knots|Core) version|Using data directory|Plumb filter|arg: (\\[[a-z0-9]+\\] )?(corepolicy|reject|datacarrier|acceptnonstd|permitbare|permitlnrevokeleaf|maxscriptsize|bytespersigopstrict)"'
SETTINGS_CHECK = SETTINGS_GREP + " ~/.bitcoin/debug.log"
UMBREL_LOG = "~/umbrel/app-data/bitcoin-knots/data/bitcoin/debug.log"
LOWER_LIMITS = f"{PLUMB_REPO}/blob/29.x-plumb/plumb/FILTERS.md#lower-data-limits"
SETTINGS_LINK = '<a href="/check/">Settings that keep them out</a>'


# The numbers the recommended files quote, counted over the per-transaction records in TXD for
# blocks 961640 to 976619 by tools/conf_facts.py, graded with Plumb's 42-byte default. Knots refuses a
# transaction when it gives a reason, and at datacarriersize=42 also when its fix.knots.dcs is 42 or
# more; "gain" is the sewage 42 adds for Knots, by the record's primary type (no transaction that is not
# sewage is added). plumb_only42: the sewage Plumb refuses only for being over 42, its p83 empty, counted
# on the block records. Fixed, so the files read the same every block. Counted again with Plumb 17's grades
# (reviews-1128/cesspool-plumb17 facts/): the 631 runs of small outputs in these blocks that Plumb 17 refuses are sewage
# now, all of them relayed by Knots at 83 and at 42, so sewage and plumb_sewage grow by 631 and nothing else moves.
# Counted again with Plumb 18's grades (reviews-1208/cesspool-plumb18 logs/facts-compare.txt): every count is the same.
# The one transaction Plumb 18 grades differently is at block 983791, past these blocks.
CONF_FACTS = {"lo": 961640, "hi": 976619, "txs": 3569710, "sewage": 109166, "knots_sewage": 25786,
              "knots42_sewage": 107654, "plumb_sewage": 109166, "plumb_only42": 80988,
              "gain": {"swap-memo": 41780, "opreturn-text": 19791, "opreturn-data": 16728, "stacks": 1458,
                       "babylon": 1158, "token-json": 859, "coredao": 83, "bip47": 11}}
# The -bytespersigopstrict and -maxscriptsize numbers, same blocks, from tools/sigop_facts.py 961640 976619,
# which counts every transaction, not only the ones the site shows. fake: sewage listed as fake multisig;
# fake_knots of them Knots 29.5.1 refuses at the defaults (knots#422 and #463), fake_plumb Plumb; fake_value
# would be refused by bytespersigopstrict=51 on its own, fake_upto55 more at 52 to 55, fake_over only above
# 55. other: what 51 refuses that is not sewage; nearest: the smallest value that refuses anything not sewage.
# knots42_relays: the sewage Knots relays at datacarriersize=42. mss_*: what maxscriptsize=590 refuses that
# Knots relays, the rest by the script they match; largest: the biggest script or witness among the
# transactions not listed as sewage. With Plumb 17's grades knots42_relays grows by the 631 runs CONF_FACTS names.
# Plumb 18's grades give the same counts (reviews-1208/cesspool-plumb18 logs/facts-compare.txt).
SIGOP_FACTS = {"value": 51, "fake": 700, "fake_knots": 700, "fake_plumb": 700, "fake_value": 675, "fake_upto55": 21, "fake_over": 4,
               "other": 0, "nearest": 56, "knots42_relays": 1512,
               "mss": 590, "mss_sewage": 0, "mss_other": 552, "mss_babylon": 386, "mss_liquid": 44, "mss_rsk": 22,
               "largest": 1609}
# What the defaults refuse that cesspool.lol does not count as sewage, same blocks, counted on the block
# records by primary type: sweeps and Flyover spends, and the one Liquid-layout emergency spend
# rejectfakemultisig refuses (it stays sewage). Plumb 7 no longer refuses the payment back to a vanity
# address that Plumb 6 did.
LEGIT_FACTS = {"sweeps": 279, "flyover": 5, "liquid": 1}
# The aggressive Knots file: the recommended one with dustrelayfee=0.00005 and bytespersigopstrict=55. Same
# blocks, from tools/aggressive_facts.py 961640 976619 5000 55, which counts every transaction against what the
# recommended Knots file relays: no filter refuses it and it pays Knots' minimum relay fee on the vsize Knots
# gives it at datacarriercost=2. sewage: the sewage that file relays, sewage_w its weight; left: what this file
# still relays; dust_sewage: what 0.00005 refuses of it, strict_sewage what 55 refuses beyond that; run: the
# p2wsh-run transactions, all of them in those blocks and all relayed by that file; other: what that file relays
# that is not sewage; dust_other: what 0.00005 refuses of that, ln of them Lightning force closes out of the ln_all
# that file relays, cap of them the transactions the plumb11 regrade moved from sewage to clean (CAP_FACTS; runs
# of P2WSH outputs at 482 to 546 sat, every one relayed by that file and refused at 0.00005, tools/aggr-changed.py
# in reviews-1114/cesspool-plumb11) that are still not sewage since Plumb 17, fewer than 105 run outputs each,
# cap_back the ones sewage again since Plumb 17, 105 or more (reviews-1128/cesspool-plumb17 tools/cap-back.py, and the
# same with Plumb 18's grades, reviews-1208/cesspool-plumb18 logs/cap-back.txt and logs/facts-compare.txt; they
# move from dust_other to dust_sewage) (dust_other_kinds in the tool's output names the outputs that make the rest dust); fees: what
# everything this file refuses beyond that file paid, in sats. fake_value: the fake multisig refused at 55, from
# tools/sigop_facts.py 961640 976619 55, which also finds the one Liquid-layout spend (liquid, under Knots' fee
# floor at 0.6 sat/vB) and nothing else. dust_exact: the lowest rate that makes a 546-sat P2WSH output dust;
# p2wsh to p2pkh: the dust threshold at 0.00005.
AGGR_FACTS = {"dust": "0.00005", "dust_exact": "0.00004964", "value": 55, "sewage": 1124, "left": 1,
              "dust_sewage": 1123, "strict_sewage": 0, "run": 1, "cap": 81, "cap_back": 631,
              "other": 3355693, "dust_other": 69255, "ln": 16043,
              "ln_all": 19197, "fees": 72198518, "fake_value": 696, "liquid": 0, "strict_other": 0,
              "p2wsh": 550, "p2tr": 550, "p2wpkh": 490, "p2sh": 900, "p2pkh": 910}
CONF_NAMES = {"knots": "Bitcoin " + KNOTS_NAME, "plumb": PLUMB_NAME}
# The Lightning files: the recommended ones with three settings changed. From tools/lightning_facts.py 961640
# 978047, which counts every transaction in the cached blocks. txs: transactions, not counting coinbases;
# p2a_under_240: those with a pay-to-anchor output under 240 sat; v3_sub_floor: version 3 transactions paying
# less than their plain vsize in sat, so under the 1 sat/vB floor on any sizing, v3_zero_fee of them paying
# nothing, v3_sub_floor_relayed those with a version 3 child in the same block paying 1 sat/vB for the pair,
# the only way such a parent gets through package relay; ln: Lightning force closes (locktime's top byte 0x20,
# every sequence's top byte 0x80), ln_anchor_pair those with two 330-sat P2WSH outputs, ln_run_hit those with
# three or more distinct P2WSH outputs sharing one value of RUN_MAX_VALUE sat or less, which -rejectfakeoutputs
# refuses (546 before plumb11; 0 at either value); ln_taproot_revoke: those spending LND's simple taproot channel revocation leaf through the script path
# (knots#487); ln_taproot_revoke_token of them carry a JSON token message that Plumb refuses as tokens-json
# (counted in the plumb9 regrade's logs/attribution.tsv, from tools/attribute.py, reviews-1029/cesspool-plumb9).
LN_FACTS = {"lo": 961640, "hi": 978047, "txs": 3878328, "p2a_under_240": 0, "v3_sub_floor": 37, "v3_zero_fee": 37,
            "v3_sub_floor_relayed": 0, "ln": 19448, "ln_anchor_pair": 6839, "ln_run_hit": 0,
            "ln_taproot_revoke": 223, "ln_taproot_revoke_token": 223}

# knots#389's vanity skip (1c75f9b382, in Plumb since plumb10): transactions whose grade it changed, from the
# plumb10 regrade of blocks lo to hi against the plumb9 grade (compare-states.py, reviews-1107/cesspool-plumb10).
VANITY_FACTS = {"lo": 961640, "hi": 980974, "changed": 0}


# knots#389's run cap (ea9c2ddc54, in Plumb since plumb11: DATA_OUTPUT_RUN_MAX_VALUE 546 -> 353): transactions whose
# grade it changed, from the plumb11 regrade of blocks lo to hi against the plumb10 grade (compare-states.py and
# tools/cap-attribute.py, reviews-1114/cesspool-plumb11); sewage_to_clean of them were sewage and grade clean now,
# reveal of those have an output a fake multisig reveal spent by block hi (tools/reveal-check.py).
# back: of those, the ones sewage again since Plumb 17, runs of 105 or more small outputs (reviews-1128/cesspool-plumb17
# tools/cap-back.py, logs/cap-back.txt; the same with Plumb 18's grades, reviews-1208/cesspool-plumb18 logs/cap-back.txt)
CAP_FACTS = {"lo": 961640, "hi": 982017, "changed": 4018, "sewage_to_clean": 4018, "reveal": 3985, "back": 3734}


def cap_line():
    c = CAP_FACTS
    if not c["changed"]:
        return f"No transaction from block {c['lo']} to {c['hi']} grades differently for it."
    line = (f"From block {c['lo']} to {c['hi']}, {plural(c['changed'], 'transaction')} "
            f"{'grades' if c['changed'] == 1 else 'grade'} differently for it")
    if c["sewage_to_clean"] == c["changed"]:
        line += (", all of them sewage before and clean after it." if c["changed"] > 1 else ", sewage before and clean after it.")
    else:
        line += f", {n(c['sewage_to_clean'])} of them sewage before and clean after it."
    if c["reveal"]:
        line += (f" {n(c['reveal'])} of them have outputs a fake multisig reveal spent by block {c['hi']}; the data they set up "
                 "is counted in those reveals, which stay sewage.")
    if c.get("back"):
        line += f" Since Plumb 17, {n(c['back'])} of them grade sewage again, as runs of 105 or more small outputs (below)."
    return line


# plumb#8's -rejectunverifiedwitness (in Plumb since plumb12): transactions whose records it changed, from the plumb12
# regrade of blocks lo to hi against the plumb11 grade (compare-states.py and tools/uw-attribute.py,
# reviews-1119/cesspool-plumb12). newly: refused now and relayed by Plumb 11, at newly_h, a tapscript dropping
# newly_dropped bytes of witness items, sewage now; reveals: padded fake-key reveals Plumb 11 already refused, from
# reveal_first on, each input carrying 13 items of 64 bytes that start as a DER signature does behind
# OP_SIZE 64 OP_EQUAL OP_NOTIF (tools/reveal-shape.py); other: the rest Plumb 11 already refused, runestone and JSON
# token transactions; relayed: those Plumb still relays, counting relayed_lo to relayed_hi bytes in each, every one
# with a witness item that hashes to a push of its script (tools/relayed-uw.py), which grade clean.
UW_FACTS = {"lo": 961640, "hi": 982707, "newly": 1, "newly_h": 981837, "newly_dropped": 555, "reveals": 275,
            "reveal_first": 981910, "other": 31, "relayed": 159, "relayed_lo": 22, "relayed_hi": 25}


def uw_line():
    u = UW_FACTS
    refuses = ("one transaction that Plumb 11 relayed" if u["newly"] == 1 else f"{n(u['newly'])} transactions that Plumb 11 relayed")
    return (f"From block {u['lo']} to {u['hi']} it refuses {refuses}: a tapscript at block {u['newly_h']} that drops "
            f"{n(u['newly_dropped'])} bytes of witness items, which is sewage now. It counts more bytes in "
            f"{n(u['reveals'] + u['other'])} transactions Plumb 11 already refused: the {n(u['reveals'])} padded fake-key "
            f"reveals since block {u['reveal_first']}, whose inputs each carry 13 items of 64 bytes, dressed as signatures, "
            f"behind <code>OP_SIZE 64 OP_EQUAL OP_NOTIF</code>, and {n(u['other'])} runestone and JSON token transactions. "
            f"It also counts {u['relayed_lo']} to {u['relayed_hi']} bytes in {n(u['relayed'])} transactions it still relays. "
            "Each of those carries a witness item that hashes to a value in its script, such as a hash preimage, which "
            "passes the bar, so they grade clean.")


# Plumb 13 (plumb13) fixes CVE-2026-117348 with bitcoin/bitcoin#35878 as Knots carries it (6814e0ae57). That fix, in
# src/net_processing.cpp, is its only change under src/ since plumb12, so no filter, option or default moves. The
# plumb13 regrade of blocks lo to hi with an engine built from its tag, against the plumb12 grade
# (compare-states.py and tools/records-compare.py, reviews-1121/cesspool-plumb13): blocks blocks and txs
# transactions, not counting coinbases, every record the same.
P13_FACTS = {"lo": 961640, "hi": 982935, "blocks": 21296, "txs": 4942714}


def p13_line():
    p = P13_FACTS
    return (f"Graded again from block {p['lo']} to {p['hi']}, all {n(p['blocks'])} blocks and {n(p['txs'])} transactions, "
            "not counting coinbases, get the same verdicts, counts and grades as with Plumb 12.")


# Plumb 14 (plumb14) is plumb13's filters on Knots 29.5.1. The plumb14 regrade of blocks lo to hi with an engine built
# from its tag, against the plumb13 grade (tools/engine-ab3.py, tools/records-attribute.py and compare-states.py,
# reviews-1122/cesspool-plumb14): blocks blocks and txs transactions, not counting coinbases, every Plumb verdict and
# count and every grade the same.
P14_FACTS = {"lo": 961640, "hi": 983078, "blocks": 21439, "txs": 4972314}
# Knots 29.5.1 merged knots#470, the recount from verified keys, which the Knots column now carries (the engine's knots
# profile). The same regrade, against the Knots 29.5 grade: changed transactions change their Knots verdict or count,
# all of them padded fake-key reveals (classify.padded_multisig) from padded_first on, each relayed by Knots 29.5 and
# refused by Knots 29.5.1, each refused by Plumb before and after (tools/ab-attribute.py).
K2951_FACTS = {"lo": 961640, "hi": 983078, "changed": 406, "padded_first": 981910}


def p14_line():
    p = P14_FACTS
    return (f"Graded again from block {p['lo']} to {p['hi']}, all {n(p['blocks'])} blocks and {n(p['txs'])} transactions, "
            "not counting coinbases, get the same Plumb verdicts and counts, and the same grades, as with Plumb 13.")


def k2951_line():
    k = K2951_FACTS
    return (f"From block {k['lo']} to {k['hi']} that changes {plural(k['changed'], 'transaction')}, all of them padded "
            f"fake-key reveals since block {k['padded_first']}, which Knots relayed and now refuses. Plumb refused them "
            "already. No other Knots verdict or count changes in those blocks.")


# Plumb 15 (plumb15) fixes 1c5a6b6206: plumb12 to plumb14 kept each verified signature in the set the unproven-key count
# looks keys up in, so a witness script that pushes a signature the size of a key had its bytes go uncounted. Plumb 15
# keeps keys and signatures apart; -rejectunverifiedwitness still looks witness items up in both. No filter, option or
# default moves. The plumb15 regrade of blocks lo to hi with an engine built from its tag (the same engine source),
# against the plumb14 grade (tools/engine-ab2.py and tools/records-compare.py, reviews-1122/cesspool-plumb15): blocks
# blocks and txs transactions, not counting coinbases, every row and every record the same.
P15_FACTS = {"lo": 961640, "hi": 983245, "blocks": 21606, "txs": 5002965}


def p15_line():
    p = P15_FACTS
    return (f"Graded again from block {p['lo']} to {p['hi']}, all {n(p['blocks'])} blocks and {n(p['txs'])} transactions, "
            "not counting coinbases, get the same verdicts, counts and grades as with Plumb 14.")


# Plumb 16 (plumb16) carries knots#525 (the merge 24380c7b12 of b2e443ab1e): -rejectbpub reads the BPUB multisigs
# anywhere in a witness script, where Knots 29.5.1 reads only a script that is one multisig and nothing else. No switch;
# no default moves. The plumb16 regrade of blocks lo to hi with an engine built from the tested tree, against the
# plumb15 grade (tools/engine-ab2.py and tools/records-ab.py, reviews-1126/cesspool-plumb16): the reveals with OP_1
# OP_EQUAL after the multisig (classify.equal_fake_multisig) go from clean to sewage, equal of them in equal_blocks
# blocks from equal_first on; Plumb counts more bytes in padded reveals that Knots and Plumb refused already, with their
# tier and type the same; no other transaction's record changes.
P16_FACTS = {"lo": 961640, "hi": 983666, "equal": 436, "equal_blocks": 253, "equal_first": 983314, "padded": 524}


def p16_line():
    p = P16_FACTS
    return (f"Graded again from block {p['lo']} to {p['hi']}, {plural(p['equal'], 'reveal')} with <code>OP_1 OP_EQUAL</code> after "
            f"the multisig, in {plural(p['equal_blocks'], 'block')} from block {p['equal_first']} on, go from clean to sewage, and Plumb "
            f"counts more bytes in {n(p['padded'])} padded fake multisig reveals that Knots and Plumb refused already. No other "
            "transaction&#39;s verdict, count or grade changes.")


# Plumb 17 (plumb17) adds two rules: -rejectfakeoutputs (knots#389, filter/rejectfakeoutputs f7db28dbf5) also counts
# DATA_OUTPUT_SMALL_RUN (105) or more distinct P2WSH or P2SH scripts paid DATA_OUTPUT_SMALL_MAX_VALUE (900) sat or less
# each, and -rejectunprovenkeys (Plumb's own, filter/rejectunprovenkeys f66540b267) adds up the multisig keys each
# input's script leaves unproven past 7 and counts those past 16 as data. The plumb17 regrade of blocks lo to hi with an
# engine built from its tag, against the plumb16 grade (tools/engine-ab2.py and tools/records-ab.py,
# reviews-1128/cesspool-plumb17): runs transactions with such outputs (classify small-output-run) go from clean to
# sewage, in run_blocks blocks; Plumb counts more bytes in more transactions it refused already, with their tier and
# type the same; no other transaction's verdict, count or grade changes.
P17_FACTS = {"lo": 961640, "hi": 983969, "runs": 4953, "run_blocks": 2452, "more": 5217}


def p17_line():
    p = P17_FACTS
    return (f"Graded again from block {p['lo']} to {p['hi']}, {plural(p['runs'], 'transaction')} paying such runs of outputs go "
            f"from clean to sewage, in {plural(p['run_blocks'], 'block')}, and Plumb counts more data in {n(p['more'])} "
            "transactions it refused already. No other transaction&#39;s verdict, data count or grade changes.")


# Plumb 18 (plumb18) narrows -rejectfakeoutputs (filter/rejectfakeoutputs at the plumb18 tag): a transaction laid out as a
# Lightning commitment (policy.cpp IsLightningCommitmentShape) gets only the curve check and the dust run, and the byte
# tells judge only outputs of DATA_OUTPUT_TELL_MAX_VALUE (1,000) sat or less. The plumb18 regrade of blocks lo to hi with
# an engine built from its tag, against the plumb17 grade (tools/engine-ab2.py and tools/records-ab.py,
# reviews-1208/cesspool-plumb18): changed, the transactions whose record changes; clean, those of them sewage under
# Plumb 17 and clean now; layout, those laid out as a commitment; burn_h and burn_sat, the block and the value of the one
# output over 1,000 sat a tell caught (txid 5f69df7c7c98884d305d15291fe1d3c08042cb2b4680e4489894454551b4af7a);
# block_moves, the blocks whose grade changes.
P18_FACTS = {"lo": 961640, "hi": 985303, "changed": 1, "clean": 1, "layout": 0, "burn_h": 983791, "burn_sat": 2750000, "block_moves": 0}


def p18_line():
    p = P18_FACTS
    if p["changed"] != 1 or p["clean"] != 1 or p["layout"]:
        # the regrade's facts are fixed; this line is written for the one burn they hold
        raise ValueError("P18_FACTS is not the one burn p18_line describes")
    return (f"Graded again from block {p['lo']} to {p['hi']}, one transaction&#39;s grade changes: the "
            f"{p['burn_sat'] / 1e8:g} BTC burn at block <a href=\"/block/{p['burn_h']}/\">{p['burn_h']}</a>, which "
            "Plumb 17 refused, grades clean"
            + (", and its block keeps its grade." if not p["block_moves"] else ", and its block changes grade.")
            + " No other transaction&#39;s verdict, data count or grade changes.")


def vanity_line():
    v = VANITY_FACTS
    if not v["changed"]:
        return f"No transaction from block {v['lo']} to {v['hi']} grades differently for it."
    return (f"From block {v['lo']} to {v['hi']}, {plural(v['changed'], 'transaction')} "
            f"{'grades' if v['changed'] == 1 else 'grade'} differently for it.")


# plumb17's -rejectunprovenkeys (Plumb's own, filter/rejectunprovenkeys f66540b267): of the transactions from block lo
# to hi that spend a multisig script and that cesspool.lol grades clean, how many it counts data in. From the plumb17
# round's survey of every multisig candidate through MemPoolAccept (reviews-1127/plumb17/logs/uk-facts.txt), as
# plumb17's notes and filters.json give it.
UK_FACTS = {"lo": 961640, "hi": 983836, "clean": 234470, "clean_counted": 0}


def ln_run_sentence():
    """What the run of small outputs means for a Lightning commitment: plumb17 counts it on any transaction (its notes),
    plumb18 not on one laid out as a commitment (policy.cpp IsLightningCommitmentShape; plumb/FILTERS.md and plumb18's
    release notes at the tag)."""
    return ("Plumb 17 refuses a commitment with that many, which needs more than 100 HTLCs that small open at once: a "
            "channel with an LND node can have that, since LND accepts 483 from its peer by default. Plumb 18 relays it. "
            "It gives a transaction laid out as a Lightning commitment, one input with nLockTime's top byte 0x20 and "
            f"that input's nSequence's top byte 0x80, only the check that a taproot key is on the curve and the "
            f"{RUN_MAX_VALUE}-sat run, since a Lightning node has to get its commitment mined before its HTLCs time out, "
            "whatever its channel holds. Operators behind a Lightning node should upgrade.")


def conf_comment(*paras):
    """Paragraphs as bitcoin.conf comment lines, 72 columns, a bare # between paragraphs."""
    out = []
    for para in paras:
        out += (["#"] if out else []) + textwrap.wrap(para, 70, break_on_hyphens=False, break_long_words=False)
    return [line if line == "#" else "# " + line for line in out]


def conf_stricter(prog):
    """The comment above each value that differs from the default, and above maxscriptsize, by option."""
    f, g, k = CONF_FACTS, SIGOP_FACTS, LEGIT_FACTS
    fake_who = (f"{KNOTS_NAME} refuses all {n(g['fake_knots'])} at the defaults, counting the keys no signature "
                "uses (knots#422) and refusing the BPUB file format outright (knots#463)" if prog == "knots"
                else f"rejectfakemultisig and Knots' own rules refuse all {n(g['fake_plumb'])} of them already")
    gain = f["gain"]
    listed = (f"From block {f['lo']} to {f['hi']} ({n(f['txs'])} transactions, not counting coinbases), "
              f"cesspool.lol lists {n(f['sewage'])} as sewage, graded at {PLUMB_NAME}'s defaults.")
    if prog == "knots":
        size = conf_comment(
            f"The default is {DATACARRIER_SIZE['knots']}; Plumb's is {DATACARRIER_SIZE['plumb']}. {listed} With the "
            f"other options at their defaults, Knots refuses {n(f['knots_sewage'])} of them at 83 and "
            f"{n(f['knots42_sewage'])} at 42. The {n(f['knots42_sewage'] - f['knots_sewage'])} that 42 adds are "
            f"{n(gain['swap-memo'])} swap memos, {n(gain['opreturn-text'] + gain['opreturn-data'])} text or binary "
            f"notes, {n(gain['stacks'])} Stacks commitments, {n(gain['babylon'])} Babylon and {n(gain['coredao'])} "
            f"Core DAO staking tags, {n(gain['token-json'])} JSON token messages and {n(gain['bip47'])} BIP47 "
            "notifications. 42 refuses nothing else in those blocks, and keeps 32-byte commitments such as "
            "OpenTimestamps.")
    else:
        size = conf_comment(
            f"Plumb's default since plumb7; Knots' is {DATACARRIER_SIZE['knots']}. Written out so that a corepolicy=1 "
            f"set elsewhere does not raise it to {DATACARRIER_SIZE['knots']}. {listed} Plumb refuses "
            f"{n(f['plumb_sewage'])} of them, and would relay {n(f['plumb_only42'])} of those at 83. 42 keeps "
            "32-byte commitments such as OpenTimestamps.")
    u, uk = UW_FACTS, UK_FACTS
    plumb_only = {} if prog == "knots" else {
        # filters.json at plumb17: its summary, and its count of the clean multisig spends
        "rejectunprovenkeys": conf_comment(
            "Plumb's own since plumb17. It adds up the multisig keys each input's script leaves unproven past 7, and "
            "counts those past 16 in a transaction as data carrier bytes, 33 per key. Plumb before plumb17 does not "
            "know the option: it logs a warning for this line and starts all the same. "
            + (f"Of the {n(uk['clean'])} transactions from block {uk['lo']} to {uk['hi']} that spend a multisig script "
               "and that cesspool.lol grades clean, it counts nothing in any." if uk["clean_counted"] == 0 else
               f"It counts data in {n(uk['clean_counted'])} of the {n(uk['clean'])} transactions from block {uk['lo']} "
               f"to {uk['hi']} that spend a multisig script and that cesspool.lol grades clean.")),
        # filters.json at plumb12: the summary, "catches" and "passes" in its own words
        "rejectunverifiedwitness": conf_comment(
            "Plumb's own since plumb12 (plumb#8). It counts the bytes of witness items no verified signature check used, "
            "past 42 per input, as data carrier bytes: data handed to a P2WSH, P2SH-P2WSH or tapscript spend as witness "
            "items that the script drops, or passes to a signature check that never runs. It leaves alone signatures and "
            "the keys they verified against, copies of those keys, and up to 42 bytes per input that no signature "
            "verified: a hash preimage or a key a script only hashes, with a selector beside it. From block "
            f"{u['lo']} to {u['hi']} "
            + (f"the only transaction it refuses that Plumb 11 relayed is a tapscript at block {u['newly_h']} that drops "
               f"{n(u['newly_dropped'])} bytes." if u["newly"] == 1 else
               f"it refuses {n(u['newly'])} transactions that Plumb 11 relayed.")),
        "rejectfakemultisig": conf_comment(
            f"In the same blocks it also refuses {n(k['liquid'])} Liquid-layout emergency spend, very likely "
            "Liquid's own recovery. The layout cannot prove that the unsigned keys are real, so cesspool.lol still "
            "counts it as sewage."),
    }
    return plumb_only | {
        "datacarriersize": size,
        "acceptnonstddatacarrier": conf_comment(
            "The default. It refuses data outside OP_RETURN, which includes a push that a script drops unused. "
            f"In the same blocks it also refuses {n(k['flyover'])} Rootstock PowPeg spends of Flyover deposits, "
            "whose scripts start with a 32-byte value dropped that way. cesspool.lol does not count those as "
            f"sewage: {SITE}/about/#bar."),
        "subdustfeepenalty": conf_comment(
            "The default. With it, a version 3 transaction that pays no fee and carries a pay-to-anchor output of at "
            "most 240 sat is refused even beside a child that pays for both: the package Lightning's zero-fee "
            "commitment channels use. It relays only with subdustfeepenalty=0 and mempooltruc=enforce, plus "
            "permitephemeral=anchor,-send,dust when the anchor holds 1 to 239 sat; the Lightning file at "
            f"{SITE}/check/#lightning sets all three. None was mined from block {LN_FACTS['lo']} to {LN_FACTS['hi']}."),
        "permitbaredatacarrier": conf_comment(
            "The default. It refuses a transaction whose only output is an OP_RETURN. In the same blocks it "
            f"also refuses {n(k['sweeps'])} sweeps of Lightning anchors and other dust into fees, whose OP_RETURN "
            "holds 4 bytes or less of padding. cesspool.lol does not count those as sewage."),
        "datacarriercost": conf_comment(
            "The default is 1. At 2, each byte of data counts as 2 vbytes instead of 1 when the node sizes a "
            "transaction for relay and for the blocks it builds, so data pays twice the fee per byte."),
        "maxscriptsize": conf_comment(
            f"The default, sized for a 15-of-15 multisig spend. A lower value would refuse the fake multisig "
            f"below, but it also refuses every ordinary multisig spend bigger than the value: at {g['mss']} it "
            f"refuses {n(g['mss_sewage'])} sewage transactions and {n(g['mss_other'])} that are not, nearly all "
            f"multisig, some as large as {n(g['largest'])} bytes."),
        "bytespersigopstrict": conf_comment(
            f"The default is 20. Knots counts signature checks in a multisig script: one for each key in segwit, "
            f"four for each key in plain P2SH, 20 for any multisig over 16 keys. It refuses a transaction with "
            f"fewer than this many weight units for each check. In segwit each signature adds about 72, so a 2-of-3 P2WSH "
            f"spend has about 139 for each check and a segwit 2-of-15 about 55. Fake multisig, one signature for "
            f"15 keys of which 14 are data, comes in at about 50. Other multisig with many keys and few "
            f"signatures can fall below 51 too, such as a segwit 2-of-17 spending many coins; none did in these "
            f"blocks. In the same blocks cesspool.lol lists {n(g['fake'])} fake multisig "
            f"transactions, and {fake_who}. 51 would refuse {n(g['fake_value'])} of them on its own and nothing "
            f"else; nothing that is not sewage is refused below {g['nearest']}. It stays as a second check beside those "
            f"rules. {SITE}/check/#fake-multisig says more."),
    }


def recommended_conf(prog):
    """The recommended bitcoin.conf for "knots" or "plumb", served at /check/<prog>.conf."""
    name = "Knots" if prog == "knots" else "Plumb"
    above = ("Three are stricter than the defaults, datacarriersize, datacarriercost and bytespersigopstrict"
             if prog == "knots" else "Two are stricter than the defaults, datacarriercost and bytespersigopstrict")
    intro = (f"{name}'s spam filter settings, written out so that a corepolicy=1 set elsewhere can no longer "
             f"reset them. {above}; the comment above each says what it does. The comments above some of the "
             "defaults say what they refuse that is not spam. ")
    if prog == "knots":
        intro = intro.replace("Knots's", "Knots'") + ("Knots' Spam filtering tab also has fee, dust, rate-limit, "
                                                       "package-size, unknown-witness and bare-anchor "
                                                       "settings; this file leaves those alone. A corepolicy=1 set elsewhere still changes settings "
                                                       "this file does not set, such as the minimum relay fee.")
        files = ("settings.json and bitcoin_rw.conf in the data directory, where the Knots GUI saves its "
                 "settings, win over this file, as does the command line.")
    else:
        intro += ("The last six are Plumb's own; the rest match the Knots file, and rejectdeadbranches and "
                  "rejectbpub are Knots' own since 29.4.3. Fee, dust, rate-limit, "
                  "package-size, unknown-witness and bare-anchor settings are left alone. A corepolicy=1 set elsewhere "
                  "still changes settings this file does not set, such as the minimum relay fee.")
        files = "settings.json and bitcoin_rw.conf in the data directory win over this file, as does the command line."
    lines = [f"# Recommended bitcoin.conf for {CONF_NAMES[prog]}", f"# {SITE}/check/", "#"] + conf_comment(
        intro,
        "If your bitcoin.conf already sets one of these options, or turns one off with a no line such as "
        "nodatacarrier=1, change or remove that line rather than adding a second one: with two lines, which "
        f"one wins depends on their order and form. A line under [main] wins over lines outside it. {files} "
        "Restart the node after editing.") + [""]
    stricter = conf_stricter(prog)
    for opt in SETTINGS_KNOTS + (SETTINGS_PLUMB if prog == "plumb" else ()):
        lines += stricter.get(opt.split("=")[0], []) + [opt]
    return "\n".join(lines) + "\n"


def aggressive_conf():
    """The aggressive Knots file, served at /check/knots-aggressive.conf: the recommended Knots file with
    dustrelayfee and bytespersigopstrict raised, and what each refuses on both sides."""
    f, g, a = CONF_FACTS, SIGOP_FACTS, AGGR_FACTS
    comments = conf_stricter("knots") | {
        "bytespersigopstrict": conf_comment(
            f"The default is 20; the recommended file sets {g['value']}. Knots counts signature checks in a multisig "
            "script: one for each key in segwit, four for each key in plain P2SH, 20 for any multisig over 16 keys. "
            "It refuses a transaction with fewer than this many weight units for each check. Fake multisig, one "
            "signature for 15 keys of which 14 are data, comes in at about 50. In the same blocks cesspool.lol "
            f"lists {n(g['fake'])} fake multisig transactions, and {KNOTS_NAME} refuses all of them at the "
            f"defaults (knots#422, #463). On its own {g['value']} would refuse {n(g['fake_value'])} of them and "
            f"{a['value']} {n(a['fake_value'])}; beyond the recommended file {a['value']} refuses "
            f"{n(a['strict_sewage'])} sewage transactions and {n(a['strict_other'])} that are not. Nothing that is "
            f"not sewage is refused below {g['nearest']}. Other multisig with many "
            f"keys and few signatures can fall between {g['value']} and {a['value']}: on the 29.4.2 release "
            f"binary, {a['value']} refused, and {g['value']} let through, a segwit 1-of-14 spend of 200 coins, a "
            "segwit 2-of-16 spend of 100 coins and plain P2SH 2-of-12, 2-of-13 and 2-of-14 spends of one coin. "
            "Where the line falls depends on the keys, signatures, coins and outputs. A segwit 2-of-15 spend still "
            "relays: "
            f"one of 200 coins comes in at about 55.2 and one of a single coin at about 69. "
            f"{SITE}/check/#fake-multisig says more."),
        "dustrelayfee": conf_comment(
            "The default is 0.00003, which is 3 sats a vbyte, and this file sets 5. Knots refuses a transaction "
            "that creates dust, an output worth less than the fee to spend it at this rate: at "
            f"{a['dust']}, an output under {a['p2wsh']} sats to a P2WSH or taproot address, under {a['p2wpkh']} "
            f"to P2WPKH, under {a['p2sh']} to P2SH and under {a['p2pkh']} to a legacy address. In the same "
            f"blocks this value refuses {n(a['dust_sewage'])} of the {n(a['sewage'])} sewage transactions the "
            f"recommended file relays. It also refuses {n(a['dust_other'])} that are not sewage. {n(a['ln'])} are "
            f"Lightning force closes. {n(a['cap'])} set up runs of three or more distinct P2WSH outputs of one value from 482 "
            "to 546 sats, fewer than 105 to a transaction: "
            f"cesspool.lol listed them as sewage until Plumb 11, which counts such a run as data only at "
            f"{RUN_MAX_VALUE} sats or less. Since Plumb 17, which counts 105 or more such outputs as data, the "
            f"{n(a['cap_back'])} longer runs are sewage again. A 546-sat P2WSH output is dust from {a['dust_exact']} up. The other "
            f"{n(a['dust_other'] - a['ln'] - a['cap'])} create small outputs, most often 546 sats to a taproot "
            "address or 294 to a P2WPKH one. A wallet that sends through this node has a payment or change output "
            "that small refused the same way."),
    }
    lines = [f"# Aggressive bitcoin.conf for {CONF_NAMES['knots']}",
             "# Not the recommended file: it refuses ordinary transactions too.", f"# {SITE}/check/#aggressive", "#"]
    lines += conf_comment(
        "This is the recommended Knots file, which already sets datacarriersize, datacarriercost and "
        f"bytespersigopstrict stricter than the defaults, with bytespersigopstrict raised from {g['value']} to "
        f"{a['value']} and dustrelayfee from 0.00003 to {a['dust']}. From block {f['lo']} to {f['hi']}, Knots "
        f"with the recommended file relays {n(a['sewage'])} of the {n(f['sewage'])} transactions cesspool.lol "
        f"lists as sewage; with this file it relays {n(a['left'])}. It also refuses {n(a['dust_other'])} "
        "transactions that the recommended file relays and that are not sewage, "
        f"{pct(a['dust_other'] / a['other'])} of them. A transaction counts as relayed here when no filter in "
        "the file refuses it and it pays Knots' minimum relay fee. The comment above each of the two values "
        "says what it refuses. A node that builds blocks leaves the same transactions out of them, and the "
        f"{a['fees'] / 1e8:.2f} BTC in fees they paid in those blocks.",
        "Do not use this file on a node that a Lightning node sends transactions through, directly or through "
        "an Electrum server. At this dustrelayfee Knots refuses a transaction that creates a 330-sat anchor "
        "output, as force closes of anchor channels do, even beside a child that pays its fee. A Lightning "
        "node behind it cannot force close an anchor channel, and a force close that misses its deadline can "
        "lose "
        f"the payments in flight in that channel. In those blocks this file refuses {n(a['ln'])} of the "
        f"{n(a['ln_all'])} Lightning force closes the recommended file relays.",
        "Knots' spam filter settings are written out so that a corepolicy=1 set elsewhere can no longer reset "
        "them. The comments above some of the defaults say what they refuse that is not spam. Knots' Spam "
        "filtering tab also has fee, dynamic dust, rate-limit, package-size, unknown-witness and bare-anchor "
        "settings; this file leaves those alone. A corepolicy=1 set elsewhere still changes settings this file "
        "does not set, such as the minimum relay fee.",
        "If your bitcoin.conf already sets one of these options, or turns one off with a no line such as "
        "nodatacarrier=1, change or remove that line rather than adding a second one: with two lines, which "
        "one wins depends on their order and form. A line under [main] wins over lines outside it. "
        "settings.json and bitcoin_rw.conf in the data directory, where the Knots GUI saves its settings, win "
        "over this file, as does the command line. Restart the node after editing.") + [""]
    settings = tuple(o if o != f"bytespersigopstrict={g['value']}" else f"bytespersigopstrict={a['value']}"
                     for o in SETTINGS_KNOTS) + (f"dustrelayfee={a['dust']}",)
    for opt in settings:
        lines += comments.get(opt.split("=")[0], []) + [opt]
    return "\n".join(lines) + "\n"


def lightning_conf(prog):
    """The Lightning file for "knots" or "plumb", served at /check/<prog>-lightning.conf: the recommended file
    with the three settings a zero-fee commitment channel needs, the dust fee settings written out at their
    defaults, and what the change lets through, from LN_FACTS."""
    l = LN_FACTS
    name = "Knots" if prog == "knots" else "Plumb"
    comments = conf_stricter(prog) | {
        "subdustfeepenalty": conf_comment(
            "The Knots default is 1, which refuses the zero-fee commitment package described above. Off, a "
            "pay-to-anchor output under its dust limit no longer counts against the fee of the transaction that "
            "creates it. It is the only dust output Knots permits at all: permitephemeral below keeps every other "
            "dust output refused, with or without this line."),
        "mempooltruc": conf_comment(
            "The Knots default is accept, which treats a version 3 transaction like any other and holds it to the "
            "relay floor on its own. enforce is the Core default: a version 3 parent may pay nothing when its child "
            "pays for both, and in return it gets at most one unconfirmed parent or child, 10,000 vbytes for the "
            "parent and 1,000 for the child."),
        "permitephemeral": conf_comment(
            "The Knots default is anchor,-send,-dust: the only dust output it permits is a pay-to-anchor worth "
            "exactly zero. dust adds a pay-to-anchor holding less than its dust limit, which a zero-fee commitment "
            "carries when the channel trimmed a small output into it. send stays off, so no other output type is "
            "relayed as dust. The transaction must still pay no fee of its own, and the child must still spend the "
            "anchor."),
        "dustrelayfee": conf_comment(
            "The defaults, written out. Anything above 0.00003 makes 330-sat anchors dust; see the note at the top."),
    }
    if prog == "plumb":
        # The Lightning sentence is Plumb's own since plumb11 (plumb db292944b3): knots#389 stops the dust run at
        # 353 sat, and it counts different scripts at each value (policy.cpp's run_programs), not outputs
        comments["rejectfakeoutputs"] = conf_comment(
            f"P2WSH outputs at one value of {RUN_MAX_VALUE} sat or less count as data when they pay three or more "
            f"different scripts in one transaction. BOLT 2 allows no channel dust limit below {RUN_MAX_VALUE + 1} sat "
            "and BOLT 3 trims balance and HTLC outputs below it, so a Lightning commitment built to them has no P2WSH "
            f"output of {RUN_MAX_VALUE} sat or less but its 330-sat anchors, two at most. Since plumb17 "
            "105 or more P2WSH or P2SH outputs of 900 sat or less each, paid to different scripts at any values, count "
            f"as data too. {ln_run_sentence()}")
    # what this file and the recommended one refuse that a Lightning node sends; nothing is said about the rest
    refused = (f"a mutual close that burns a tiny balance into an OP_RETURN over {DATACARRIER_SIZE['plumb']} bytes does not "
               "relay" + (", and neither does the penalty spend of an LND simple taproot channel" if prog == "knots" else ""))
    # knots#487: what each program does with the penalty spend of an LND simple taproot channel
    leaf_bytes = 34
    spent = (f"From block {l['lo']} to {l['hi']}, " + (plural(l["ln_taproot_revoke"], "mined transaction") + " spent"
             if l["ln_taproot_revoke"] else "no mined transaction spent") + " a leaf of that form"
             + (", every one of them carrying a JSON token message." if l["ln_taproot_revoke"] and l["ln_taproot_revoke_token"] == l["ln_taproot_revoke"] else "."))
    if prog == "knots":
        lnd = (f"With this file Knots {KNOTS_NAME.split()[-1]} refuses the penalty spend of an LND simple taproot "
               f"channel: the channel's revocation leaf pushes a 32-byte key and drops it, and Knots counts those "
               f"{leaf_bytes} bytes as non-standard data. Plumb relays it since plumb9 (knots#487). {spent}")
    else:
        lnd = (f"Plumb relays the penalty spend of an LND simple taproot channel, counting the {leaf_bytes} bytes its "
               f"revocation leaf pushes and drops toward datacarriersize (knots#487; permitlnrevokeleaf=0 turns this "
               f"off). One such input fits {DATACARRIER_SIZE['plumb']}; two in one transaction count {2 * leaf_bytes} "
               f"and are refused. Knots {KNOTS_NAME.split()[-1]} refuses the spend. {spent}")
    if prog == "knots":
        own = ("Knots' spam filter settings are written out so that a corepolicy=1 set elsewhere can no longer reset "
               "them. The comments above some of the defaults say what they refuse that is not spam. Knots' Spam "
               "filtering tab also has fee, rate-limit, package-size, unknown-witness and bare-anchor settings; this "
               "file leaves those alone. A corepolicy=1 set elsewhere still changes settings this file does not set, "
               "such as the minimum relay fee.")
        files = ("settings.json and bitcoin_rw.conf in the data directory, where the Knots GUI saves its settings, "
                 "win over this file, as does the command line.")
    else:
        own = ("Plumb's spam filter settings are written out so that a corepolicy=1 set elsewhere can no longer reset "
               "them. The comments above some of the defaults say what they refuse that is not spam. The last six "
                  "are Plumb's own and rejectdeadbranches and rejectbpub are Knots' own since 29.4.3; the rest match the Knots file. Fee, rate-limit, package-size, unknown-witness and "
               "bare-anchor settings are left alone. A corepolicy=1 set elsewhere still changes settings this file "
               "does not set, such as the minimum relay fee.")
        files = "settings.json and bitcoin_rw.conf in the data directory win over this file, as does the command line."
    lines = [f"# bitcoin.conf for {CONF_NAMES[prog]} behind a Lightning node", f"# {SITE}/check/", "#"] + conf_comment(
        f"The recommended {name} file with three lines changed, subdustfeepenalty=0, mempooltruc=enforce and "
        "permitephemeral=anchor,-send,dust, and the dust fee settings written out at their defaults. A Lightning "
        "node that opens zero-fee commitment channels needs the three lines: LDK 0.2 and later can open them "
        "between LDK peers, eclair 0.14 has them as an option that is off by default, and LND 0.21 and CLN 26.06 "
        f"show no sign of them. With this file, as with the recommended one, {refused}; the notes below say more.",
        "The commitment transaction of a zero-fee commitment channel is version 3, pays no fee itself beyond a "
        "trimmed remainder, and carries one pay-to-anchor output of at most 240 sat, zero unless a trimmed output "
        "or rounding leaves something in it; a child spends the anchor and pays for both. Knots' default "
        "subdustfeepenalty=1 takes the anchor's dust shortfall, 240 sat for an empty anchor, off the parent's fee, "
        "which must be exactly zero for a transaction with a dust output, so the parent is refused: \"dust, tx with "
        "dust output must be 0-fee\". With the penalty off, mempooltruc=accept still holds the parent to the 1 "
        "sat/vB relay floor on its own: \"min relay fee not met\". And the default permitephemeral=anchor,-send,-dust "
        "refuses an anchor holding a trimmed amount, 1 to 239 sat: \"dust-nonzero\". All three lines are needed. "
        "Core 29 relays these packages and LDK's 0.2 release notes say a path of Core 29 nodes to a miner is "
        "required; with these three lines Knots relays them too. Two Knots pull requests on the first two "
        "settings, #438 and #447, are open.",
        "What the three lines let through that the recommended file refuses: a version 3 transaction that pays "
        "less than the 1 sat/vB relay floor on its own, nothing or some fee under it, with at most one "
        "pay-to-anchor output under its dust limit, when it arrives with a version 3 child that pays the floor for "
        "both and spends the anchor if there is one. The child pays on the same sizing as any other transaction "
        "here, so data in the parent still costs 2 vbytes a byte, and every other setting in this file applies to "
        "both. TRUC enforcement also caps the parent at 10,000 vbytes and the child at 1,000, with no other "
        "unconfirmed parent or child, and refuses an unconfirmed chain that mixes version 3 with other versions, "
        f"as Core does. From block {l['lo']} to {l['hi']} ({n(l['txs'])} transactions, not counting coinbases) "
        "nothing mined is relayed by this file and refused by the recommended one: no mined transaction had a "
        f"pay-to-anchor output under 240 sat, and the {l['v3_sub_floor']} version 3 transactions mined paying less "
        "than the floor on their own, every one of them paying nothing, each lack a version 3 child paying the "
        "floor for both, so a miner took them directly.",
        "Do not raise dustrelayfee or turn on dustdynamic on this node. Anchor channels put up to two 330-sat anchors "
        "on a commitment transaction, and any dustrelayfee above the default 0.00003 makes 330 sat dust, and from "
        "there Knots refuses every anchor force close; a force close that misses its deadline can lose the "
        "payments in flight in that channel. A fee-paying child does not help; dust is not a fee failure.",
        f"The datacarriersize of {DATACARRIER_SIZE['plumb']} refuses a Lightning transaction the Knots default of "
        f"{DATACARRIER_SIZE['knots']} relays: a mutual close that burns a balance too small to pay out into an "
        f"OP_RETURN script longer than {DATACARRIER_SIZE['plumb']} bytes, which is a push of more than "
        f"{DATACARRIER_SIZE['plumb'] - 2}. The spec lets a side do that with a push of 6 to 80 bytes; raise the "
        f"value to {DATACARRIER_SIZE['knots']} if your node does.",
        lnd,
        own,
        "If your bitcoin.conf already sets one of these options, or turns one off with a no line such as "
        "nodatacarrier=1, change or remove that line rather than adding a second one: with two lines, which "
        f"one wins depends on their order and form. A line under [main] wins over lines outside it. {files} "
        "Restart the node after editing.") + [""]
    settings = []
    for o in SETTINGS_KNOTS:
        if o == "subdustfeepenalty=1":
            settings += ["subdustfeepenalty=0", "mempooltruc=enforce"]
        elif o == "permitephemeral=anchor,-send,-dust":
            settings.append("permitephemeral=anchor,-send,dust")
        else:
            settings.append(o)
    settings += ["dustrelayfee=0.00003", "dustdynamic=off"] + (list(SETTINGS_PLUMB) if prog == "plumb" else [])
    for opt in settings:
        lines += comments.get(opt.split("=")[0], []) + [opt]
    return "\n".join(lines) + "\n"


CONF_FILES = {"plumb": (lambda: recommended_conf("plumb"), f"Download the {CONF_NAMES['plumb'].split(' 29')[0]} file"),
              "knots": (lambda: recommended_conf("knots"), f"Download the {CONF_NAMES['knots'].split(' 29')[0]} file"),
              "knots-aggressive": (aggressive_conf, "Download the aggressive Knots file"),
              "plumb-lightning": (lambda: lightning_conf("plumb"), "Download the Plumb Lightning file"),
              "knots-lightning": (lambda: lightning_conf("knots"), "Download the Knots Lightning file")}


def conf_pane(key, on):
    make, label = CONF_FILES[key]
    conf = make()
    return f'''<div class="tabpane{" on" if on else ""}" id="conf-{key}" data-group="conf">
<pre class="conf">{esc(conf)}</pre>
<p><a class="btn" href="/check/{key}.conf" download="bitcoin.conf">{esc(label)}</a> <button class="copy" data-copy="{esc(conf)}">Copy it</button></p></div>'''


def aggressive_note():
    f, a = CONF_FACTS, AGGR_FACTS
    return f'''<p class="small" id="aggressive" style="max-width:75ch"><b>The aggressive Knots file is not the recommendation.</b> It is the recommended Knots file with <code>dustrelayfee={a["dust"]}</code> and <code>bytespersigopstrict={a["value"]}</code>, for operators who will refuse some ordinary transactions to refuse more spam. From block {f["lo"]} to {f["hi"]} cesspool.lol lists {n(f["sewage"])} transactions as sewage. Knots relays {n(a["sewage"])} of them with the recommended file and {n(a["left"])} with this one, which also refuses {n(a["dust_other"])} more that are not sewage, {n(a["ln"])} of them Lightning force closes and {n(a["cap"])} that set up runs of three or more distinct P2WSH outputs of one value from 482 to 546 sats, which cesspool.lol listed as sewage until Plumb 11. Do not use it on a node that a Lightning node sends transactions through: the Lightning node cannot force close an anchor channel, and a force close that misses its deadline can lose the payments in flight. Plumb with its own recommended file refuses {n(f["plumb_sewage"])} of the {n(f["sewage"])} without raising either value.</p>'''


def lightning_pane():
    """One pane for both Lightning files, Plumb first."""
    parts = []
    for key, head in (("plumb-lightning", "Plumb"), ("knots-lightning", "Knots")):
        make, label = CONF_FILES[key]
        conf = make()
        parts.append(f'<p class="small" style="margin:10px 0 4px"><b>{head}</b></p>\n<pre class="conf">{esc(conf)}</pre>\n'
                     f'<p><a class="btn" href="/check/{key}.conf" download="bitcoin.conf">{esc(label)}</a> '
                     f'<button class="copy" data-copy="{esc(conf)}">Copy it</button></p>')
    return '<div class="tabpane" id="conf-lightning" data-group="conf">\n' + "\n".join(parts) + "</div>"


def lightning_note():
    l = LN_FACTS
    return f'''<p class="small" id="lightning" style="max-width:75ch"><b>The Lightning files are for a node that a Lightning node sends transactions through.</b> With the recommended files, a mutual close that burns a tiny balance into an OP_RETURN over 42 bytes does not relay, and with the Knots file neither does the penalty spend of an LND simple taproot channel. Neither recommended file relays the commitment transaction of a zero-fee commitment channel: it is version 3, pays no fee itself beyond a trimmed remainder, and carries one pay-to-anchor output of at most 240 sat, with a child paying for both, and three Knots defaults refuse it. The Lightning files are the recommended files with those three changed, <code>subdustfeepenalty=0</code>, <code>mempooltruc=enforce</code> and <code>permitephemeral=anchor,-send,dust</code>, and the dust fee settings written out at their defaults. What the three lines let through: a version 3 transaction that pays less than the 1 sat/vB relay floor on its own, with at most one pay-to-anchor output under its dust limit, when it arrives with a version 3 child that pays the floor for both. Data in it costs what it costs anywhere else in the file. From block {l["lo"]} to {l["hi"]} nothing mined fits that description. LDK 0.2 and later can open these channels between LDK peers, eclair 0.14 has them as an option that is off by default, and LND 0.21 and CLN 26.06 show no sign of them. Do not raise <code>dustrelayfee</code> or turn on <code>dustdynamic</code> on such a node: anything above the default makes the 330-sat anchors dust, and every anchor force close is refused. Plumb&#39;s <code>rejectfakeoutputs</code> counts three or more distinct P2WSH outputs sharing one value of {RUN_MAX_VALUE} sat or less as data. BOLT 2 allows no channel dust limit below {RUN_MAX_VALUE + 1} sat and BOLT 3 trims balance and HTLC outputs below it, so a commitment built to them has no P2WSH output of {RUN_MAX_VALUE} sat or less but its 330-sat anchors, two at most. Since plumb17 it also counts 105 or more P2WSH or P2SH outputs of 900 sat or less each, paid to different scripts at any values. {ln_run_sentence()} Knots {KNOTS_NAME.split()[-1]} refuses the penalty spend of an LND simple taproot channel: its revocation leaf pushes a 32-byte key and drops it, and Knots counts those 34 bytes as non-standard data. Plumb relays it since plumb9 (knots#487), counting the 34 bytes toward <code>datacarriersize</code>, so one such input fits {DATACARRIER_SIZE["plumb"]}. In those blocks {"no" if not l["ln_taproot_revoke"] else n(l["ln_taproot_revoke"])} mined transaction{"" if l["ln_taproot_revoke"] == 1 else "s"} spent a leaf of that form{", every one of them carrying a JSON token message that Plumb refuses" if l["ln_taproot_revoke"] and l["ln_taproot_revoke_token"] == l["ln_taproot_revoke"] else ""}. The comments above each changed setting say the rest.</p>'''


def settings_section():
    return f'''<h3 id="settings" style="margin-top:22px">Recommended bitcoin.conf</h3>
<p class="small" style="max-width:75ch">The usual ways a filter gets turned off are <code>corepolicy=1</code>, a filter switched off, <code>acceptnonstdtxn=1</code>, or a setting changed in the Knots GUI. The Plumb and Knots files write their filter settings out, so a <code>corepolicy=1</code> set elsewhere can no longer reset them (it still changes settings they do not set, such as the minimum relay fee), and set three values stricter than Knots&#39; defaults: <code>datacarriersize=42</code> (Plumb&#39;s own default since plumb7), <code>datacarriercost=2</code> and <code>bytespersigopstrict=51</code>. The comment above each says what it does, and <a href="#fake-multisig">the last section</a> explains the third. If your <code>bitcoin.conf</code> already sets one of these options, or turns one off with a no line such as <code>nodatacarrier=1</code>, change or remove that line rather than adding a second one. Keep any stricter value you set on purpose, such as <code>datacarrier=0</code>. Knots does not know Plumb&#39;s six options, so use the file for the program you run. A node that a Lightning node sends transactions through takes the <a href="#lightning">Lightning</a> file for its program instead.</p>
<div class="tabs" data-group="conf"><button data-pane="conf-plumb" class=on>Plumb</button><button data-pane="conf-knots">Knots</button><button data-pane="conf-knots-aggressive">Knots, aggressive</button><button data-pane="conf-lightning">Lightning</button></div>{conf_pane("plumb", True)}{conf_pane("knots", False)}{conf_pane("knots-aggressive", False)}{lightning_pane()}
{aggressive_note()}
{lightning_note()}
<p class="small" style="max-width:75ch">The Knots GUI saves these settings to <code>settings.json</code> and <code>bitcoin_rw.conf</code> in the data directory, and both win over <code>bitcoin.conf</code>, as does anything on the command line or in a service file. Remove the matching entries there. After a restart, this shows each value and where it came from:</p>
<pre class="conf">{esc(SETTINGS_CHECK)}</pre>
<p class="small" style="max-width:75ch">When <code>bitcoin.conf</code> sets an option more than once, a line under <code>[main]</code> is the one in use, even though it is listed last. Otherwise the first plain line is, except that a no line such as <code>nodatacarrier=1</code> cancels the lines above it. <code>~/.bitcoin</code> is the default data directory on Linux; use yours if it differs. A Plumb node also logs one <code>Plumb filter</code> line per filter. Plumb&#39;s filter guide measures what <a href="{LOWER_LIMITS}">lower data limits</a> refuse.</p>'''


# What /check/ reads from a node's startup lines. Defaults and the -corepolicy values are Knots 29.5.1's, the same as 29.5's and 29.4.3's
# (src/policy/policy.h, src/init.cpp); what each filter refuses is from src/policy/policy.cpp. Knots 29.4
# has the same defaults except rejecttokens, which is off, and refuses Runes and OLGA but not Counterparty.
# Older Knots differ in more (no datacarriersize cap before 29.3.knots20260508), so the checker covers
# 29.4 and later and tells anything older to upgrade. plumbFrom: overrides for Plumb from release n on its
# Knots base and for every Plumb on a later base, read from the version (v<base>.plumb<N>); the release
# number starts again at 1 on each base. plumb7 starts datacarriersize at 42 and -corepolicy sets 83.
# rejectdeadbranches and rejectbpub exist in Knots from 29.4.3: "before" with None marks them absent on older
# Knots, plumbFrom keeps rejectdeadbranches on for Plumb on 29.4.2, which shipped it first, and plumbRow
# hides the option row where that Plumb reports it as its own filter instead. The Plumb rows name the
# switches Plumb reports at startup; "until" drops a row for Plumb from that base on, where the rule is
# Knots' own, and "from" drops it for a Plumb before that release that does not report it
# (-rejectunverifiedwitness is new in plumb12, -rejectunprovenkeys in plumb17).
# std marks the checks acceptnonstdtxn=1 turns off (IsStandardTx, AreInputsStandard, IsWitnessStandard in
# src/validation.cpp); the data byte limits in ValidateInputs/PreChecks run either way.
# permitlnrevokeleaf is Plumb's switch over knots#487, from plumb9 on, default 1. It is not a filter, so it gets a
# row only when a line sets it ("onlySet"; Knots and older Plumb ignore the unknown option and log no line for it).
# At 1 the 34 bytes LND's revocation leaf drops count toward datacarriersize like OP_RETURN data, so it lets
# nothing past the data limit; at 0 the node refuses the penalty spend of an LND simple taproot channel, as Knots
# 29.5.1 does. That is no filter turned off, so the row says what 0 refuses ("lnd") and does not count as off.
CHECK_SPEC = {
    "since": "v29.4.1",
    "oldest": "v29.4",
    "options": [
        {"name": "rejecttokens", "label": "Runes, Counterparty and OLGA", "kind": "bool", "def": True, "core": False, "good": True, "std": True,
         "before": [["v29.4.1", False]], "oldLabel": "Runes and OLGA; this Knots has no Counterparty check"},
        {"name": "rejectparasites", "label": "CAT-21 mints", "kind": "bool", "def": True, "core": False, "good": True, "std": True},
        {"name": "rejectdeadbranches", "label": "dead conditional branches", "kind": "bool", "def": True, "core": False, "good": True,
         "before": [["v29.4.3", None]], "plumbFrom": {"base": "v29.4.2.knots20260508", "n": 1, "set": {"def": True}},
         "plumbRow": "v29.4.3.knots20260508"},
        {"name": "rejectbpub", "label": "BPUB files in fake multisig keys", "kind": "bool", "def": True, "core": True, "good": True,
         "before": [["v29.4.3", None]]},
        {"name": "datacarrier", "label": "OP_RETURN data at all; 0 refuses every OP_RETURN", "kind": "bool", "def": True, "good": True, "falseIs": "stricter"},
        {"name": "datacarriersize", "label": "most data bytes allowed", "kind": "num", "def": 83, "max": 83, "over": "capped",
         "plumbFrom": {"base": "v29.4.2.knots20260508", "n": 7, "set": {"def": 42, "max": 42, "over": "looser", "core": 83}}},
        {"name": "datacarrierfullcount", "label": "count data outside OP_RETURN too", "kind": "bool", "def": True, "core": False, "good": True},
        {"name": "datacarriercost", "label": "fee weight of each data byte", "kind": "num", "def": 1, "core": 0.25, "min": 1, "under": "looser"},
        {"name": "acceptnonstddatacarrier", "label": "data outside OP_RETURN", "kind": "bool", "def": False, "core": True, "good": False},
        {"name": "permitbaredatacarrier", "label": "an OP_RETURN with no payment beside it", "kind": "bool", "def": False, "core": True, "good": False, "std": True},
        {"name": "permitbarepubkey", "label": "bare public-key outputs", "kind": "bool", "def": False, "core": True, "good": False, "std": True},
        {"name": "permitbaremultisig", "label": "bare multisig outputs", "kind": "bool", "def": False, "core": True, "good": False, "std": True},
        {"name": "maxscriptsize", "label": "largest script and witness, in bytes", "kind": "num", "def": 1650, "core": 4294967295, "max": 1650, "over": "looser", "std": True},
        {"name": "bytespersigopstrict", "label": "least weight for each signature check; 51 refuses most fake multisig", "kind": "num", "def": 20, "core": 0, "min": 20, "under": "looser"},
        {"name": "permitlnrevokeleaf", "label": "the key LND's revocation leaf drops, counted toward datacarriersize", "kind": "bool", "def": True, "good": True,
         "falseIs": "lnd", "onlySet": True},
    ],
    "plumb": [
        {"name": "rejectfakeoutputs", "label": "fake output hashes and keys"},
        {"name": "rejectdeadbranches", "label": "dead conditional branches", "until": "v29.4.3.knots20260508"},
        {"name": "rejectbareenvelopes", "label": "bare data envelopes"},
        {"name": "rejectfakemultisig", "label": "fake multisig keys"},
        {"name": "rejecttokenmessages", "label": "token messages", "std": True},
        {"name": "rejectunverifiedwitness", "label": "unverified witness items", "from": {"base": "v29.5.knots20260508", "n": 12}},
        {"name": "rejectunprovenkeys", "label": "unproven keys across inputs", "from": {"base": "v29.5.1.knots20260508", "n": 17}},
    ],
}


# Each platform's own names for the filter switches, with the recommended setting: the value in the
# recommended bitcoin.conf, which is Knots 29.5.1's default except the data size and cost and bytes per
# sigop strict. Leo Haf's Umbrel app and StartOS 0.3 package have no switch for rejectdeadbranches or rejectbpub, new in 29.4.3 and on by default; his StartOS 0.4 package has both since 29.5rc1 (Horizon-btc/knots-startos 58ea6ed0e5, b55a4ef3b2), Plumb's since plumb10. Umbrel has no switch for bytespersigopstrict (settings.meta.ts); its Advanced tab takes conf lines. Umbrel: Retropex/umbrel-bitcoin libs/settings/settings.meta.ts (Settings, Policy tab).
# StartOS 0.3: Retropex/knots-startos scripts/services/getConfig.ts (Config, Mempool). StartOS 0.4:
# startos/fileModels/bitcoin.conf.ts and actions/config/mempool.ts (Actions, Mempool Settings), where an
# unset switch writes nothing and leaves Knots' default. Plumb's package (plumb-node/plumb branch startos, the same two
# files) adds a switch for each of Plumb's own filters, Reject Unverified Witness (-rejectunverifiedwitness, 4f9c478, in
# the plumb12 package and every one since) and Reject Unproven Keys (-rejectunprovenkeys, in the plumb17 package,
# reviews-1128/start9-plumb17), and writes nothing for the other four, which Plumb turns on. Its token
# message check runs only while -rejecttokens is on (policy.cpp: reject_tokens && reject_token_messages).
PLATFORM_SWITCHES = {
    "umbrel": [("Reject tokens transactions", "on", "the app has started it off; on Knots 29.4 it does not refuse Counterparty"), ("Reject parasitic transactions", "on", ""),
               ("Relay Transactions Containing Arbitrary Data", "on", ""), ("Max Allowed Size of Arbitrary Data in Transactions", "42", "the app starts it at 83"),
               ("Datacarrier cost", "2", "the app starts it at 1"), ("Accept non standard datacarrier", "off", ""), ("Permit Bare Datacarrier", "off", ""),
               ("Permit Bare Pubkey", "off", ""), ("Relay Bare Multisig Transactions", "off", ""), ("Max script size", "1650", "")],
    "startos03": [("Reject Tokens", "on", "the package starts it off; on Knots 29.4 it does not refuse Counterparty"), ("Reject Parasites", "on", ""), ("Datacarrier", "on", ""),
                  ("Datacarrier Size", "42", "the package starts it at 83"), ("Datacarrier cost", "2", "the package starts it at 1"),
                  ("Accept non standard datacarrier", "off", ""),
                  ("Permit bare datacarrier", "off", ""), ("Permit Bare Pubkey", "off", ""), ("Permit Bare Multisig", "off", ""),
                  ("Max Script Size", "1650", ""), ("Bytes Per Sigop Strict", "51", "the package starts it at 20")],
    "startos04": [("Reject Tokens", "unset or on", ""),
                  ("Reject Parasites", "unset or on", ""), ("Reject Dead Branches", "unset or on", ""), ("Reject BPUB", "unset or on", ""),
                  ("Relay OP_RETURN Transactions", "unset or on", ""),
                  ("Max OP_RETURN Size", "42", "unset, Knots' default of 83 applies; Plumb's is 42"), ("Datacarrier Cost", "2", "the package starts it at 1"),
                  ("Accept Non-Standard Datacarrier", "unset or off", ""), ("Permit Bare Datacarrier", "unset or off", ""),
                  ("Permit Bare Pubkey", "unset or off", ""), ("Permit Bare Multisig", "unset or off", ""), ("Max Script Size", "unset or 1650", ""),
                  ("Bytes Per Sigop Strict", "51", "unset, Knots' default of 20 applies")],
}


def switch_list(key):
    items = "".join(f'<li><b>{esc(name)}</b>: {esc(value)}' + (f' <span class="flag">({esc(note)})</span>' if note else "") + "</li>"
                    for name, value, note in PLATFORM_SWITCHES[key])
    return f'<ul class="switches">{items}</ul>'


FAKE_MULTISIG_TX = "45becc4a1830e3cda7011ddbbfa819d6a0e3e1c1447d456f5b96f560f4f0fa18"


def fake_multisig_section():
    """Why the files set bytespersigopstrict=51 and keep maxscriptsize at its default, with SIGOP_FACTS."""
    f, g = CONF_FACTS, SIGOP_FACTS
    mss_rest = g["mss_other"] - g["mss_babylon"] - g["mss_liquid"] - g["mss_rsk"]
    return f'''<h2 id="fake-multisig">Fake multisig, and why bytespersigopstrict is 51</h2>
<p style="max-width:75ch">One kind of sewage got past every Knots data limit before 29.4.3: fake multisig, transactions that spend multisig coins whose extra keys carry data, nearly always 1-of-15 and most of them hundreds at once, <a href="/tx/{FAKE_MULTISIG_TX}/">like this one</a>. Each 1-of-15 script lists 15 public keys and needs one signature. One key signs. The other 14 carry data. From block {f["lo"]} to {f["hi"]} cesspool.lol lists {n(g["fake"])} of these. Knots before 29.4.3 relayed every one, even at <code>datacarriersize=42</code>; since 29.4.3 Knots refuses all {n(g["fake_knots"])} at its defaults, counting the keys no signature uses (knots#422) and refusing the BPUB file format outright (knots#463). At <code>datacarriersize=42</code> it still relays {n(g["knots42_relays"])} sewage transactions in those blocks.</p>
<p style="max-width:75ch"><b>Why the older data limits missed it.</b> Knots before 29.4.3 counted data in OP_RETURN outputs and data a script pushes only to drop it or skip over it, but it read every key in a multisig script as a key. The fake keys are real points on the curve, so nothing in their format gives them away. What gives them away is that no signature ever uses them.</p>
<p style="max-width:75ch"><b>How Knots and Plumb refuse it.</b> The unproven-key rule (knots#422, in Knots since 29.4.3, Plumb&#39;s switch <code style="white-space:nowrap">-rejectfakemultisig</code>{source_link("-rejectfakemultisig")}) counts the keys in a multisig script that no signature in the spend uses. Since 29.5.1 Knots counts a key as used only when a signature in the spend verified against it (knots#470), as Plumb has since plumb9, so a signature check that never runs proves nothing. It lets 10 unused keys a script go and counts the rest as data. In the transaction above that is 4 keys in each of 411 inputs, 54,252 bytes, far over the data allowance. The BPUB rule (knots#463, <code>-rejectbpub</code>) refuses the file format most of these reveals use whatever the key count. Together they refuse all {n(g["fake_knots"])} of the {n(g["fake"])} in those blocks, on Knots and on Plumb.</p>
<p style="max-width:75ch"><b>How bytespersigopstrict refuses it.</b> Knots counts signature checks in a multisig script: one for each key in segwit, four for each key in plain P2SH, and 20 for any multisig over 16 keys. <code>bytespersigopstrict</code> refuses a transaction with fewer weight units than its value for each check. The default is 20. In segwit each signature adds about 72 weight units, so a 2-of-3 P2WSH spend has about 139 weight units for each check and a segwit 2-of-15 about 55. A plain P2SH 15-of-15 has about 110. The fake 1-of-15 spends carry one signature for 15 keys and come in at about 50. At {g["value"]}, Knots refuses {n(g["fake_value"])} of the {n(g["fake"])} and nothing else from those blocks, and nothing that is not sewage is refused below {g["nearest"]}. The other {n(g["fake"] - g["fake_value"])} need a higher value: {n(g["fake_upto55"])} are refused at 52 to 55, and {n(g["fake_over"])} only above that. A value of 55 would add those {n(g["fake_upto55"])}, but it also refuses a segwit 2-of-16 spend of many coins, which 51 lets through.</p>
<p style="max-width:75ch"><b>What else 51 can refuse.</b> Other multisig with many keys and few signatures can fall below 51 too. On the 29.4.2 release binary it refused a segwit 2-of-17 or 3-of-17 spend of 100 coins and a plain P2SH 2-of-15 spend of one coin to one output. Where the line falls depends on the keys, signatures, coins and outputs. In those blocks 51 refuses nothing but fake 1-of-15.</p>
<p style="max-width:75ch"><b>Why not maxscriptsize.</b> Transaction pages also offer <code>maxscriptsize=589</code> or <code>590</code> for nearly all of these, since their largest witness is 590 or 591 bytes. Size does not tell a fake key from a real one, so that setting refuses every ordinary multisig spend bigger than the value as well. At {g["mss"]}, in the same blocks, it would have refused {n(g["mss_sewage"])} sewage transactions and {n(g["mss_other"])} that are not sewage: {n(g["mss_babylon"])} spends whose script matches Babylon staking, {n(g["mss_liquid"])} that match the Liquid federation, {n(g["mss_rsk"])} that match RSK&#39;s peg, and {n(mss_rest)} others, nearly all multisig, up to 15-of-15 spends of {n(g["largest"])} bytes. The default of 1,650 fits a 15-of-15 spend, and the files keep it.</p>
<p style="max-width:75ch"><b>Why both files set it.</b> 51 is a second check beside the unproven-key rule and the BPUB rule.</p>'''


def check_page(tip):
    grep_umbrel = f"{SETTINGS_GREP} {UMBREL_LOG}"
    body = f'''<div class="hero"><div class="kicker">Check your node</div><h1>Is your node filtering?</h1>
<p class="lede">Knots and Plumb refuse spam at their default settings. A setting changed anywhere, or one a node package ships with, can turn a filter off without saying so. Here is how to check.</p></div>
<h2>Recommended settings</h2>
<p style="max-width:75ch">The recommended settings are the ones in the <a href="#settings">bitcoin.conf files below</a>, with the data size at 42 bytes, the data cost at 2 and bytes per sigop strict at 51, all stricter than Knots&#39; defaults of 83, 1 and 20. Plumb&#39;s own default data size is 42 since plumb7. The last one is a second check against <a href="#fake-multisig">fake multisig</a>, which Knots refuses by default since 29.4.3, and padded fake multisig since 29.5.1. Here they are on each platform, under the names each one uses. Where a platform starts a switch somewhere else, it says so. A stricter value you chose on purpose, such as turning OP_RETURN data off altogether, is fine to keep.</p>
<h3>Umbrel</h3>
<p style="max-width:75ch">The Bitcoin Knots app in the Umbrel App Store is at version 1.2.13, which runs Knots 29.4. That Knots has no Counterparty check, does not accept block {FORK} or any block after it, and its <b>Reject tokens transactions</b> switch starts off. The app update with Knots 29.4.2, version 1.2.18, has been waiting on the App Store since 21 September (<a href="https://github.com/getumbrel/umbrel-apps/pull/6108">umbrel-apps#6108</a>).</p>
<p style="max-width:75ch">Builds of the app that run Knots 29.4.1 or later started that switch off until October, although that Knots turns it on. The app&#39;s source turned it on in version 1.2.20 (4 October), and the Knots (BLAKE2b) Companion app in the PaulsCode community store, which runs Knots 29.4.3, followed on 17 October. The app writes every setting to its settings file each time it starts, so an install made before then keeps <code>rejecttokens=0</code> after an update, and a default node there relays and mines Runes and Counterparty transactions.</p>
<p style="max-width:75ch">Open the app, go to Settings, choose the Policy tab, set these, and save. The app restarts the node with them.</p>
{switch_list("umbrel")}
<p style="max-width:75ch">The app has no switch for <code>bytespersigopstrict</code>. Under Settings, choose the Advanced tab, add the line <code>bytespersigopstrict=51</code> to <b>Custom bitcoin.conf overrides</b>, and save. The app restarts the node with it.</p>
<h3>StartOS 0.3</h3>
<p style="max-width:75ch">Bitcoin Knots for StartOS 0.3 runs Knots 29.4 at its newest, with the same limits as above, and starts Reject Tokens off. Under Config, Mempool:</p>
{switch_list("startos03")}
<h3>StartOS 0.4</h3>
<p style="max-width:75ch">Under Actions &amp; Config, Mempool Settings. A switch left unset writes nothing, so Knots&#39; own default applies, whatever the footnote under it says. Plumb&#39;s StartOS package uses the same screen. Two of Plumb&#39;s filters have a switch there, <b>Reject Unverified Witness</b> since the plumb12 package and <b>Reject Unproven Keys</b> since the plumb17 package: leave them unset or on. The four from Knots pull requests have none and are on, the token message check while Reject Tokens is on. Reject Dead Branches and Reject BPUB are in Leo Haf&#39;s Bitcoin Knots 29.5 package and Plumb&#39;s plumb10 package. Both packages need StartOS 0.4.1 or later.</p>
{switch_list("startos04")}
<h3>Knots or Plumb, anywhere else</h3>
<p style="max-width:75ch">Set them in <code>bitcoin.conf</code>: <a href="#settings">the recommended files are below</a>, with <a href="#lightning">a Lightning version</a> for a node that a Lightning node sends transactions through.</p>
<h2>Any node: read its startup lines</h2>
<p style="max-width:75ch">Each time it starts, the node writes its version and every setting it was given, with where each one came from, to <code>debug.log</code>. Run this where the node runs, paste the result, and the checker below says which filters are on and what turned any of them off.</p>
<pre class="conf">{esc(SETTINGS_CHECK)}</pre>
<p><button class="copy" data-copy="{esc(SETTINGS_CHECK)}">Copy the command</button></p>
<p class="small" style="max-width:75ch">On Umbrel, over SSH, for the App Store&#39;s Bitcoin Knots app. Other Knots apps keep their data under their own folder in <code>~/umbrel/app-data</code>.</p>
<pre class="conf">{esc(grep_umbrel)}</pre>
<p><button class="copy" data-copy="{esc(grep_umbrel)}">Copy the Umbrel command</button></p>
<div id="checkapp"><form class="checkform"><textarea class="mono" rows="8" spellcheck="false" autocomplete="off" aria-label="Startup lines from debug.log" placeholder="Paste the lines here"></textarea>
<p><button class="btn">Check</button> <span class="small muted">Nothing you paste leaves this page.</span></p></form>
<div class="checkout" aria-live="polite"></div></div>
<script type="application/json" id="checkdata">{json.dumps(CHECK_SPEC, separators=(",", ":"))}</script>
<script src="/static/check.js?v={ASSET_V}" defer></script>
{settings_section()}
{fake_multisig_section()}'''
    return page("/check/", "Check your node", body, nav="check",
                desc="Which spam filters your Knots or Plumb node is using, what turned any of them off, and the settings that put them back.", tip=tip)


def past_page(idx, tip):
    blocks = [idx[h] for h in sorted(idx)]
    pb = [b for b in blocks if past(b)]
    by = {}
    for b in blocks:
        by.setdefault(who(b), {"pool": who(b), "blocks": 0, "past": 0, "text": 0, "txs": 0, "last": None})["blocks"] += 1
    for b in pb:
        p = by[who(b)]
        p["past"] += 1
        p["text"] += named_by_payout(b["h"], b["pool"]) is False
        p["txs"] += past(b)
        p["last"] = b
    pools = sorted([p for p in by.values() if p["past"]], key=lambda p: (-p["past"], -p["txs"]))
    txs = sum(past(b) for b in pb)
    prows = "".join(f'<tr><td>{pool_link(p["pool"])}</td><td class="r num">{n(p["past"])}</td><td class="r num">{n(p["blocks"])}</td>'
                    f'<td class="r num">{pct(p["past"] / p["blocks"])}</td><td class="r num">{n(p["text"])}</td><td class="r num">{n(p["txs"])}</td>'
                    f'<td><a href="/block/{p["last"]["h"]}/">{p["last"]["h"]}</a> <span class="faint">{tm(p["last"]["t"], False)}</span></td></tr>' for p in pools)
    brows = "".join(f'<tr><td><a href="/block/{b["h"]}/">{b["h"]}</a></td><td>{tm(b["t"], False)}</td><td>{pool_link(who(b))}</td>'
                    f'<td>{named_cell(b)}</td><td class="r num">{n(past(b))}</td><td class="wrapc">{past_kinds(b)}</td></tr>' for b in reversed(pb))
    body = f'''<div class="hero"><div class="kicker">Past the defaults</div><h1>Blocks built past the default filters</h1>
<p class="lede">Knots refuses every transaction counted here at its default settings, and Plumb refuses them too. A node at those defaults does not accept them from peers or put them in a block unless its operator overrides the refusal. Each block below holds at least one: it was built on a node without those rules, on one with them turned off or overridden, or by pool software that added transactions the node's mempool did not hold. Refusing is policy, not a consensus rule, so these blocks are valid.</p>
<p class="small muted" style="margin-top:8px">Not counted: dust sweeps and Rootstock PowPeg spends. Knots refuses those at its defaults too, but they <a href="/about/#bar">are not spam</a>: the bytes it counts are padding or a 32-byte commitment.</p>
<p class="small muted" style="margin-top:8px">Pool names come from each block's coinbase text and payout addresses, by the same rules as <a href="https://reorg.watch">reorg.watch</a>. "Named by" says whether the block pays an address on file for the name it carries. Where it does not, only its coinbase text, which anyone can write, ties it to that name.</p></div>
<div class="tiles"><div class="tile"><div class="v">{n(len(pb))} <span class="muted" style="font-size:1rem">/ {n(len(blocks))}</span></div><div class="l">blocks past the defaults</div><div class="s">since the fork</div></div>
<div class="tile"><div class="v">{n(txs)}</div><div class="l">transactions the defaults refuse, mined</div></div>
<div class="tile"><div class="v">{n(len(pools))}</div><div class="l">pools and miners</div></div></div>
<h3>By pool</h3>
<div class="tw"><table><tr><th>Pool</th><th class="r">Blocks past the defaults</th><th class="r">Of its blocks</th><th class="r">Share</th><th class="r">Named by coinbase text only</th><th class="r">Refused txs</th><th>Last one</th></tr>{prows or '<tr><td colspan="7" class="muted">None.</td></tr>'}</table></div>
<h3 style="margin-top:22px">Every block, newest first</h3>
<div class="tw"><table><tr><th>Block</th><th>Time</th><th>Pool</th><th>Named by</th><th class="r">Refused txs</th><th>Kinds</th></tr>{brows or '<tr><td colspan="6" class="muted">None.</td></tr>'}</table></div>
<h3 id="settings" style="margin-top:22px">Keep your node at the defaults</h3>
<p class="small" style="max-width:75ch"><a href="/check/">Check your node</a> has the settings that keep every filter on, the steps for Umbrel and StartOS, and a checker that reads your node&#39;s own startup lines.</p>
<p class="small muted" style="margin-top:22px">{DATUM_NOTE}</p>
{plumb_cta("A Plumb node refuses every transaction on this page.")}'''
    return page("/past-defaults/", "Past the defaults", body, nav="past",
                desc=f"{n(len(pb))} blocks since the fork hold transactions that Knots and Plumb refuse at their defaults.", tip=tip)


WEEK = 7 * 86400
CHART_TOPS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0)  # the chart's scale is the first of these that holds every share


def weekly_chart(mine, everything, name):
    """One column for each 7 days since the fork, the last ending at the tip's time, so the last column is
    the Hall of Shame's 7-day window. The bar is the sewage share of the block space in `mine`, the line the
    sewage share of every block in `everything`. A week with none of `mine` has no bar."""
    if not mine or not everything:
        return ""
    tip_t = everything[-1]["t"]

    def week(b):
        # block times can run past the tip's; those count in the last 7 days, as in window_blocks
        return max(0, (tip_t - b["t"]) // WEEK)

    weeks = max(week(b) for b in everything) + 1
    net = [[0, 0] for _ in range(weeks)]      # weight, sewage weight
    own = [[0, 0, 0] for _ in range(weeks)]   # blocks, weight, sewage weight
    for b in everything:
        e = net[week(b)]
        e[0] += b["w"]
        e[1] += b["sw"]
    for b in mine:
        e = own[week(b)]
        e[0] += 1
        e[1] += b["w"]
        e[2] += b["sw"]
    hi = max([sw / w for _, w, sw in own if w] + [sw / w for w, sw in net if w] + [0])
    top = next(x for x in CHART_TOPS if x >= hi)
    cols = []
    for i in range(weeks - 1, -1, -1):
        end = tip_t - i * WEEK
        blocks, w, sw = own[i]
        nw, nsw = net[i]
        ns = nsw / nw if nw else 0
        day = datetime.datetime.fromtimestamp(end, datetime.timezone.utc)
        span = f"From the fork to {utc(end)}" if i == weeks - 1 else f"7 days to {utc(end)}"
        line = f'<div class="wk-net" style="bottom:{100 * ns / top:.1f}%"></div>' if nw else ""
        if not blocks:
            cols.append(f'<div class="wk none" title="{span}: no blocks from {esc(name)}. Every block: {pct(ns, 2)} sewage.">'
                        f'<div class="wk-v"></div><div class="wk-plot">{line}</div><div class="wk-d">{day:%b} {day.day}</div></div>')
            continue
        share = sw / w if w else 0
        bar = (f'<div class="wk-bar" style="height:{max(1.5, 100 * share / top):.1f}%"></div>' if sw
               else '<div class="wk-bar clean"></div>')
        cols.append(f'<div class="wk" title="{span}: {plural(blocks, "block")} from {esc(name)}, {pct(share, 2)} sewage. Every block: {pct(ns, 2)} sewage.">'
                    f'<div class="wk-v">{pct(share, 0 if share >= 0.01 else 1)}</div><div class="wk-plot">{bar}{line}</div>'
                    f'<div class="wk-d">{day:%b} {day.day}</div></div>')
    return (f'<div class="tw"><div class="wk-chart" role="img" aria-label="Sewage share of {esc(name)}&#39;s block space, 7 days to a column, '
            f'beside the share of every block mined, oldest first">{"".join(cols)}</div></div>'
            f'<div class="small faint wk-key"><span><i class="wk-sw"></i>{esc(name)}&#39;s sewage share</span>'
            f'<span><i class="wk-sw net"></i>every block mined</span><span>7 days to a column, the last ending at block {everything[-1]["h"]}. '
            f'The scale runs to {pct(top, 0)}. An empty column had no blocks from {esc(name)}.</span></div>')


# ---------------------------------------------------------------- month by month

RELEASES = os.path.join(SRC, "cesspool", "releases.tsv")  # the releases /monthly/ marks, one appended as each ships
MONTH_CHART_MIN = 320  # px: the chart's plot width at its CSS min-width (.mo-chart, 340 less its padding), the
                       # narrowest it draws, where its labels are placed so that none overlaps; it scrolls in its box below that
MARK_CHAR = 7          # px a character of a marker label takes at .7rem in Plex Mono, a little over


def load_releases():
    """Knots and Plumb releases from releases.tsv, oldest first: kind, name, tag, t (GitHub's published_at), url.
    Read at every build, so a line appended by the switch to a new release shows from the next render on."""
    out = []
    with open(RELEASES) as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            kind, name, tag, when, url = line.rstrip("\n").split("\t")
            t = datetime.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
            out.append({"kind": kind, "name": name, "tag": tag, "t": int(t), "url": url})
    return sorted(out, key=lambda r: r["t"])


def month_rows(blocks):
    """One entry per calendar month, by each block's own time in UTC, oldest first: the month's first day, its
    blocks, totals() over them (the share is the one the home page and the Hall of Shame use: the weight of the
    sewage over the weight of every block), the share as the page prints it, and the change from the month before
    in percentage points, taken from the printed shares so the table adds up as read; and the days of the month the
    blocks cover, from the first block's time or the month's start to the last block's time or the month's end,
    which the megabytes a day are taken over."""
    lo, hi = min(b["t"] for b in blocks), max(b["t"] for b in blocks)
    by = {}
    for b in blocks:
        d = datetime.datetime.fromtimestamp(b["t"], datetime.timezone.utc)
        by.setdefault((d.year, d.month), []).append(b)
    rows = []
    for (y, m), bs in sorted(by.items()):
        t = totals(bs)
        shown = f"{100 * t['share']:.2f}"
        change = None if not rows else float(shown) - float(rows[-1]["shown"])
        start = datetime.datetime(y, m, 1, tzinfo=datetime.timezone.utc)
        days = (min(next_month(start).timestamp(), hi) - max(start.timestamp(), lo)) / 86400
        rows.append({"start": start, "blocks": bs, "t": t, "shown": shown, "change": change, "days": days})
    return rows


def next_month(d):
    return d.replace(year=d.year + (d.month == 12), month=d.month % 12 + 1)


def place(lo, hi, rows):
    """Lane row for a label spanning fractions lo to hi of the chart at its narrowest width: the first row where it
    clears every label already placed there. `rows` holds each row's spans and is updated."""
    for row, spans in enumerate(rows):
        if all(hi + 0.01 < a or lo > b + 0.01 for a, b in spans):
            spans.append((lo, hi))
            return row
    rows.append([(lo, hi)])
    return len(rows) - 1


def centered(x, chars):
    """(lo, hi, CSS) for a label of `chars` characters centered at fraction x, pushed inside the chart at its ends."""
    half = chars * MARK_CHAR / 2 / MONTH_CHART_MIN
    if x - half < 0:
        return 0.0, 2 * half, "left:0"
    if x + half > 1:
        return 1 - 2 * half, 1.0, "right:0"
    return x - half, x + half, f"left:{100 * x:.3f}%;transform:translateX(-50%)"


def volume_top(b):
    """The scale of a megabytes chart: the first of 1, 2 or 5 times a power of ten, in bytes, that holds b."""
    return next(m * 10 ** e for e in range(4, 16) for m in (1, 2, 5) if m * 10 ** e >= b)


def scale_mb(top):
    """A megabytes chart's scale (volume_top) as its key names it: whole megabytes from 1 MB up."""
    return f"{top // 10 ** 6:,} MB" if top >= 10 ** 6 else mb(top)


def month_chart(rows, releases, lo, hi, volume=False):
    """Bars for each month's sewage share, or with `volume` the megabytes of its sewage transactions, on a time axis
    from the first block's time to the last one's, each bar as wide as the part of its month the blocks cover; Knots
    releases as labeled lines across it, Plumb releases as ticks under it, numbered in groups that sit close
    together. A release after the last block's time is left off until a block passes it."""
    span = hi - lo
    x = lambda t: min(1.0, max(0.0, (t - lo) / span))
    val = (lambda r: r["t"]["ssz"]) if volume else (lambda r: r["t"]["share"])
    lab = (lambda r: mb(r["t"]["ssz"])) if volume else (lambda r: r["shown"] + "%")
    top = volume_top(max(val(r) for r in rows)) if volume else next(c for c in CHART_TOPS if c >= max(val(r) for r in rows))
    bars, months, mrows = [], [], []
    for i, r in enumerate(rows):
        a, b = x(max(r["start"].timestamp(), lo)), x(min(next_month(r["start"]).timestamp(), hi))
        partial = i == 0 or i == len(rows) - 1
        mid = (a + b) / 2
        vpos = "left:0" if mid < 0.03 else ("right:0" if mid > 0.97 else "left:50%;transform:translateX(-50%)")
        tip = (f'{r["start"]:%B %Y}{", part of the month" if partial else ""}: {plural(len(r["blocks"]), "block")}, '
               + (f'{mb(r["t"]["ssz"])} of sewage' if volume else f'{r["shown"]}% sewage'))
        bars.append(f'<div class="mo-bar{" part" if partial else ""}" style="left:calc({100 * a:.3f}% + 1px);width:calc({100 * (b - a):.3f}% - 2px);'
                    f'height:{max(0.75, 100 * val(r) / top):.2f}%" title="{tip}"><span class="mo-v" style="{vpos}">{lab(r)}</span></div>')
        label = f'{r["start"]:%b}' + (f' {r["start"].year}' if r["start"].month == 1 else "")  # the table names each year
        lo_, hi_, lpos = centered(mid, len(label))
        row = place(lo_, hi_, mrows)
        months.append(f'<span class="mo-lab" style="{lpos};top:{1.3 * row:.1f}em">{label}</span>')
    shown = [r for r in releases if lo <= r["t"] <= hi]
    klines, klabels, krows = [], [], []
    for r in [r for r in shown if r["kind"] == "knots"]:
        k, text = x(r["t"]), r["name"].split(" ", 1)[1]
        w = (len(text) + 1) * MARK_CHAR / MONTH_CHART_MIN
        # the label starts at its line, or ends there when it would run past the chart's right edge
        lo_, hi_, pos = (k, k + w, f"left:{100 * k:.3f}%;padding-left:4px") if k + w <= 1 else (k - w, k, f"right:{100 * (1 - k):.3f}%;padding-right:4px")
        row = place(lo_, hi_, krows)
        when = utc(r["t"])
        klines.append((k, row, f'title="{esc(r["name"])}, published {when}"'))
        klabels.append(f'<span class="mo-lab" style="{pos};top:{1.3 * row:.1f}em" title="{esc(r["name"])}, published {when}">{esc(text)}</span>')
    # each line runs up to the bottom of its label's row; a row of the lane is 1.3em at .7rem
    klines = [f'<div class="mo-k" style="left:{100 * k:.3f}%;top:calc(-4px - {0.91 * (len(krows) - 1 - row):.2f}rem)" {title}></div>'
              for k, row, title in klines]
    plumb = [r for r in shown if r["kind"] == "plumb"]
    groups = []
    for r in plumb:
        if groups and x(r["t"]) - x(groups[-1][-1]["t"]) < 0.04:
            groups[-1].append(r)
        else:
            groups.append([r])
    ticks, plabels, prows = [], [], []
    for r in plumb:
        ticks.append(f'<span class="mo-t" style="left:{100 * x(r["t"]):.3f}%" title="{esc(r["name"])}, published {utc(r["t"])}"></span>')
    for g in groups:
        num = lambda r: r["name"].rsplit(" ", 1)[1]
        text = num(g[0]) if len(g) == 1 else (f"{num(g[0])}, {num(g[1])}" if len(g) == 2 else f"{num(g[0])} to {num(g[-1])}")
        lo_, hi_, pos = centered((x(g[0]["t"]) + x(g[-1]["t"])) / 2, len(text))
        row = place(lo_, hi_, prows)
        plabels.append(f'<span class="mo-lab" style="{pos};top:{1.3 * row:.1f}em">{esc(text)}</span>')
    what = "Megabytes of sewage mined" if volume else "Sewage share of the block weight mined"
    return (f'<div class="tw"><div class="mo-chart" role="img" aria-label="{what} in each month since the fork, '
            f'with Knots releases as lines and Plumb releases as ticks under the months. The table below has every number.">'
            f'<div class="mo-lane" style="height:{1.3 * max(1, len(krows)):.1f}em">{"".join(klabels)}</div>'
            f'<div class="mo-plot">{"".join(bars)}{"".join(klines)}</div>'
            f'<div class="mo-lane mo-months" style="height:{1.3 * len(mrows):.1f}em">{"".join(months)}</div>'
            f'<div class="mo-lane mo-plumb" style="height:{0.8 + 1.3 * max(1, len(prows)):.1f}em">{"".join(ticks)}'
            f'<div class="mo-pl">{"".join(plabels)}</div></div></div></div>'
            f'<div class="small faint wk-key"><span><i class="wk-sw"></i>{"megabytes of sewage in the month" if volume else "sewage share of the month"}</span>'
            f'<span><i class="wk-sw part"></i>part of a month</span><span><i class="mo-sw k"></i>Knots release</span>'
            f'<span><i class="mo-sw p"></i>Plumb release, by number</span>'
            f'<span>Months by block time, UTC. The scale runs to {scale_mb(top) if volume else pct(top, 0)}.</span></div>'), top


def week_rows(blocks):
    """One entry for each 7 days since the fork, oldest first, timed back from the last block as weekly_chart() and
    window_blocks() time them: the last entry is the Hall of Shame's 7-day window and the one before it the window
    that page compares it with. Each has the time it ends, totals() over its blocks, and whether it is the first.
    The first starts at the fork, at the oldest block's time, so it is shorter than 7 days."""
    tip_t = blocks[-1]["t"]
    by = {}
    for b in blocks:
        # block times can run past the tip's; those count in the last 7 days, as in window_blocks
        by.setdefault(max(0, (tip_t - b["t"]) // WEEK), []).append(b)
    weeks = max(by) + 1
    return [{"end": tip_t - i * WEEK, "t": totals(by.get(i, [])), "first": i == weeks - 1} for i in range(weeks - 1, -1, -1)]


def week_section(blocks):
    """Megabytes of sewage for each 7 days since the fork: a column chart, oldest first, and a table, newest first,
    that puts each 7 days' megabytes beside its share, the two numbers that can move apart."""
    rows = week_rows(blocks)
    lo, tip = min(b["t"] for b in blocks), blocks[-1]
    top = volume_top(max(r["t"]["ssz"] for r in rows))
    cols, trs = [], []
    for r in rows:
        t = r["t"]
        day = datetime.datetime.fromtimestamp(r["end"], datetime.timezone.utc)
        span = f'From the fork to {utc(r["end"])}' if r["first"] else f'7 days to {utc(r["end"])}'
        x = t["ssz"] / 1e6
        v = "0" if not t["ssz"] else f"{x:.2f}" if x < 9.995 else f"{x:.1f}" if x < 99.95 else f"{x:,.0f}"
        # the first column is shorter than 7 days, so its bar is paler
        bar = (f'<div class="wk-bar" style="height:{max(1.5, 100 * t["ssz"] / top):.1f}%{";opacity:.55" if r["first"] else ""}"></div>' if t["ssz"]
               else '<div class="wk-bar clean"></div>')
        cols.append(f'<div class="wk" title="{span}: {mb(t["ssz"])} of sewage in {mb(t["sz"])} of blocks, {pct(t["share"], 2)} of the block weight, '
                    f'{plural(t["blocks"], "block")}."><div class="wk-v">{v}</div><div class="wk-plot">{bar}</div><div class="wk-d">{day:%b} {day.day}</div></div>')
        short = f'<div class="small faint">from the fork, {(r["end"] - lo) / 86400:.1f} days</div>' if r["first"] else ""
        trs.append(f'<tr><td><span class="num">{day:%Y-%m-%d}</span>{short}</td><td class="r num">{mb(t["ssz"])}</td>'
                   f'<td class="r num on-wide">{mb(t["sz"])}</td><td class="r num">{pct(t["share"], 2)}</td>'
                   f'<td class="r num on-wide">{n(t["blocks"])}</td><td class="r num on-wide">{n(t["sn"])}</td></tr>')
    at = datetime.datetime.fromtimestamp(tip["t"], datetime.timezone.utc)
    return f'''<h3 id="weeks" style="margin-top:22px">Week by week, in megabytes</h3>
<p style="max-width:75ch">The megabytes of sewage mined in each 7 days since the fork. The last column is the 7 days up to block {tip["h"]}, the Hall of Shame&#39;s 7-day window.</p>
<div class="tw"><div class="wk-chart" role="img" aria-label="Megabytes of sewage mined in each 7 days since the fork, oldest first. The table below has every number.">{"".join(cols)}</div></div>
<div class="small faint wk-key"><span><i class="wk-sw"></i>megabytes of sewage mined in the 7 days</span>
<span>7 days to a column, the last ending at block {tip["h"]}. The first column starts at the fork and is shorter than 7 days, so its bar is paler. The scale runs to {scale_mb(top)}.</span></div>
<div class="tw"><table class="mo-tbl"><tr><th>7 days to</th><th class="r">Sewage</th><th class="r on-wide">All blocks</th><th class="r"><span class="on-wide">Sewage share</span><span class="on-narrow">Share</span></th><th class="r on-wide">Blocks</th><th class="r on-wide">Sewage txs</th></tr>{"".join(reversed(trs))}</table></div>
<p class="small muted" style="margin-top:8px">Each row ends at {at:%H:%M} UTC on its day, the time of block {tip["h"]}, newest first. The megabytes are sizes in bytes, as a node stores them; the share is by weight, as everywhere on the site. <a href="/about/#megabytes">Megabytes and shares</a>.</p>'''


def rule_row(k):
    """(rule, whose) for a refused_by key, as the by-rule table names them."""
    if k == "datacarriersize":
        return (f'<code>datacarriersize={DATACARRIER_SIZE["plumb"]}</code>',
                f'{esc(PLUMB_NAME)}&#39;s default; Knots&#39; is {DATACARRIER_SIZE["knots"]}')
    if k == BPUB_GROUP:
        return ('<code>-rejectbpub</code> and <code>-rejectunprovenkeys</code>',
                f'Knots&#39; <code>-rejectbpub</code>{source_link("-rejectbpub")}, which {esc(PLUMB_NAME)} carries with '
                f'<a href="{esc(KNOTS_525[1])}">{esc(KNOTS_525[0])}</a>, and Plumb&#39;s own <code>-rejectunprovenkeys</code>, counted together')
    if k in KNOTS_AHEAD:
        opt, url = KNOTS_AHEAD[k]
        return f'<code>{esc(opt)}</code> with <a href="{esc(url)}">{esc(k)}</a>', f'{esc(PLUMB_NAME)}&#39;s; {esc(KNOTS_NAME)} does not have it'
    if k == "together":
        return "Plumb&#39;s own filters together", "Plumb&#39;s own: no one of them changes the count alone"
    if k.startswith("reason "):
        o = k[len("reason "):]
        what = "; ".join(prose(w) for r, (w, opt) in RULES.items() if opt == o)
        return f'<code>{esc(o)}</code><div class="small faint">{what}</div>', ("Plumb&#39;s own" if o in PLUMB_OWN else "Knots&#39;") + ", by its reason"
    if k == "none":
        return "No rule or option named", "the reasons on its page"
    if k in PLUMB_OWN:
        return f'<code>{esc(k)}</code>', f'Plumb&#39;s own{source_link(k)}'
    name = KNOTS_RULE_NAMES[k] if k in KNOTS_HAS_NO_SWITCH else f'<code>{esc(k)}</code>'
    return name, f'Knots&#39;{knots_source({RECOUNT: 1}, k)}'


def rules_section(blocks):
    """What Plumb refuses among the sewage mined, in total and by the rules its refusals name (summary "rr")."""
    sn, ps, pk = (sum(b[k] for b in blocks) for k in ("sn", "ps", "pk"))
    rr = {}
    for b in blocks:
        for k, (c, r) in b["rr"].items():
            e = rr.setdefault(k, [0, 0])
            e[0] += c
            e[1] += r
    total = sum(c for c, _ in rr.values())
    lead = (f"{esc(PLUMB_NAME)} refuses every one of the {n(sn)} sewage transactions mined since the fork" if ps == sn
            else f"Of the {n(sn)} sewage transactions mined since the fork, {esc(PLUMB_NAME)} refuses {n(ps)}")
    adds = (f"so the rows add up to {n(total)}, more than {n(ps)}" if total > ps else "and here no transaction counts under two")
    rows = "".join(f'<tr><td class="wrapc">{rule_row(k)[0]}<div class="small faint on-narrow">{rule_row(k)[1]}</div></td>'
                   f'<td class="wrapc on-wide">{rule_row(k)[1]}</td><td class="r num">{n(c)}</td><td class="r num">{n(r)}</td></tr>'
                   for k, (c, r) in sorted(rr.items(), key=lambda kv: (kv[0].startswith("reason ") + 2 * (kv[0] == "none"), -kv[1][0], kv[0])))
    return f'''<h3 id="by-rule" style="margin-top:22px">What {esc(PLUMB_NAME)} refuses, by rule</h3>
<p style="max-width:75ch">{lead} at its defaults, and {esc(KNOTS_NAME)} relays {n(pk)} of those at its defaults.
These are transactions that were mined, so the counts say what each policy refuses, not what any node turned away when they were sent.</p>
<div class="tw"><table class="mo-tbl mo-rules"><tr><th>Rule</th><th class="on-wide">Whose</th><th class="r"><span class="on-wide">Refusals that name it</span><span class="on-narrow">Refusals</span></th><th class="r"><span class="on-wide">{esc(KNOTS_NAME)} relays of those</span><span class="on-narrow">Knots relays</span></th></tr>{rows}</table></div>
<p class="small muted" style="margin-top:8px">A transaction counts under every rule its page names, {adds}. A rule that counts bytes is named when it changes the count on its own, but <code>-rejectbpub</code> and <code>-rejectunprovenkeys</code> are named together, by the bytes they count between them. Rows marked by its reason hold transactions whose page names no single rule, counted under the option behind each data reason {esc(PLUMB_NAME)}&#39;s verdict gives.</p>'''


def monthly_page(idx, tip):
    blocks = window_blocks(idx, None)
    rows = month_rows(blocks)
    releases = load_releases()
    lo, hi = min(b["t"] for b in blocks), max(b["t"] for b in blocks)
    chart, _ = month_chart(rows, releases, lo, hi)
    vchart, _ = month_chart(rows, releases, lo, hi, volume=True)
    first, last = datetime.datetime.fromtimestamp(lo, datetime.timezone.utc), datetime.datetime.fromtimestamp(hi, datetime.timezone.utc)
    trs = []
    for i, r in enumerate(rows):
        # On a phone (.mo-tbl in site.css) the table drops its last column and the words after the numbers
        if i == 0:
            covers = (f'<div class="small faint">part: {first:%b} {first.day} to {(next_month(r["start"]) - datetime.timedelta(days=1)).day}'
                      f'<span class="on-wide">, from block {FORK}</span></div>')
        elif i == len(rows) - 1:
            covers = f'<div class="small faint">part: {last:%b} 1 to {last.day}<span class="on-wide">, to block {tip["h"]}</span></div>'
        else:
            covers = ""
        if r["change"] is None:
            ch = '<span class="faint">first month</span>'
        elif abs(r["change"]) < 0.005:
            ch = '<span class="t-same">no change</span>'
        else:
            ch = (f'<span class="{"t-up" if r["change"] > 0 else "t-down"}">{"up" if r["change"] > 0 else "down"} {abs(r["change"]):.2f}'
                  f'<span class="on-wide"> points</span></span>')
        ps, pk = sum(b["ps"] for b in r["blocks"]), sum(b["pk"] for b in r["blocks"])
        # megabytes a day over the days of the month the blocks cover; none for a month that has under a day so far
        aday = mb(r["t"]["ssz"] / r["days"]) if r["days"] >= 1 else ""
        counts = (f'<div class="small faint on-narrow">{mb(r["t"]["ssz"])} of sewage{f", {aday} a day" if aday else ""}</div>'
                  f'<div class="small faint on-narrow">{PLUMB_NAME} refuses {n(ps)}, {KNOTS_NAME} relays {n(pk)} of them</div>')
        trs.append(f'<tr><td><span class="on-wide">{r["start"]:%B %Y}</span><span class="on-narrow">{r["start"]:%b %Y}</span>{covers}{counts}</td>'
                   f'<td class="r num">{r["shown"]}%</td><td class="r">{ch}</td>'
                   f'<td class="r num on-wide">{mb(r["t"]["ssz"])}</td><td class="r num on-wide">{aday}</td>'
                   f'<td class="r num">{n(len(r["blocks"]))}</td><td class="r num on-wide">{n(r["t"]["sn"])}</td>'
                   f'<td class="r num on-wide">{n(ps)}</td><td class="r num on-wide">{n(pk)}</td></tr>')
    # Every release since the fork is listed, one published after the last block's time too (the chart marks it once a
    # block passes it), so a release shows here as soon as its line is in releases.tsv
    shown = [r for r in releases if r["t"] >= lo]

    def rel_table(kind, title):
        rs = "".join(f'<tr><td><a href="{esc(r["url"])}">{esc(r["name"])}</a></td><td class="num">{utc(r["t"])}</td></tr>'
                     for r in shown if r["kind"] == kind)
        none = '<tr><td colspan="2" class="muted">None since the fork.</td></tr>'
        return (f'<div><h3>{title}</h3><div class="tw"><table><tr><th>Release</th><th>Published on GitHub</th></tr>'
                f'{rs or none}</table></div></div>')
    body = f'''<div class="hero"><div class="kicker">Month by month</div><h1>Sewage by month</h1>
<p class="lede">Sewage as a share of each month&#39;s block weight and in megabytes, from the fork at height {FORK} to block {tip["h"]}, with the dates Knots and Plumb releases came out.</p></div>
<div class="tabs" data-group="mo"><button data-pane="mo-share" class="on">Share of block weight</button><button data-pane="mo-mb">Megabytes</button></div>
<div class="tabpane on" id="mo-share" data-group="mo">{chart}</div><div class="tabpane" id="mo-mb" data-group="mo">{vchart}</div>
<p style="max-width:75ch">A share bar is the weight of the sewage mined that month divided by the weight of every block mined that month.
A megabytes bar is the size of the sewage transactions mined that month. A share moves with how full the blocks are as well as with the sewage, and the megabytes do not, so the two can go opposite ways.
Every block is graded by today&#39;s rules, the policy code of {PLUMB_NAME}, and the site grades every block since the fork again whenever that changes.
A release can change a month&#39;s numbers only through the miners and relay nodes that run it, and these charts cannot tell that apart from a change in how much spam is sent.
A marker shows the day a release came out, not when anyone installed it.</p>
<h3 style="margin-top:22px">Each month</h3>
<div class="tw"><table class="mo-tbl"><tr><th>Month</th><th class="r"><span class="on-wide">Sewage share</span><span class="on-narrow">Share</span></th><th class="r"><span class="on-wide">Change from the month before</span><span class="on-narrow">Change</span></th><th class="r on-wide">Sewage</th><th class="r on-wide">A day</th><th class="r">Blocks</th><th class="r on-wide">Sewage txs</th><th class="r on-wide">{esc(PLUMB_NAME)} refuses</th><th class="r on-wide">{esc(KNOTS_NAME)} relays of those</th></tr>{"".join(trs)}</table></div>
<p class="small muted" style="margin-top:8px">The change is in percentage points, the later month&#39;s share less the earlier one&#39;s. Sewage is the size of the month&#39;s sewage transactions in megabytes, and A day is that divided by the days of the month the blocks cover. {esc(PLUMB_NAME)} refuses and {esc(KNOTS_NAME)} relays count sewage transactions, as in the table below. <a href="/about/">How blocks are graded</a>.</p>
{week_section(blocks)}
{rules_section(blocks)}
<div class="grid2" style="margin-top:22px">{rel_table("knots", "Knots releases")}{rel_table("plumb", "Plumb releases")}</div>
{plumb_cta()}'''
    return page("/monthly/", "Month by month", body, nav="monthly",
                desc="Sewage by month and by week since the fork, as a share of block weight and in megabytes, with the dates Knots and Plumb releases came out.", tip=tip,
                mud=totals(window_blocks(idx, None))["share"])


def gateway_table(blocks, pool):
    """One row per gateway tag among blocks DATUM gateways built with `pool` upstream: blocks, sewage,
    share of block space, payload, last block. Sorted by sewage transactions, then blocks."""
    by = collections.defaultdict(list)
    for b in blocks:
        by[b.get("dtag") or ""].append(b)
    rows = []
    for tag, bs in sorted(by.items(), key=lambda kv: (-sum(b["sn"] for b in kv[1]), -len(kv[1]), kv[0])):
        w, sw = sum(b["w"] for b in bs), sum(b["sw"] for b in bs)
        last = max(bs, key=lambda b: b["h"])
        rows.append(f'<tr><td>{esc(tag) if tag else "<span class=muted>no tag</span>"}</td><td class="r num">{n(len(bs))}</td>'
                    f'<td class="r num">{n(sum(b["sn"] for b in bs))}</td><td class="r num">{pct(sw / w) if w else "0%"}</td>'
                    f'<td class="r num">{size(sum(b["sd"] for b in bs))}</td><td><a href="/block/{last["h"]}/">{last["h"]}</a> {tm(last["t"], False)}</td></tr>')
    return (f'<h3 style="margin-top:22px">Gateways with {esc(pool)} upstream</h3>'
            f'<p class="small muted" style="margin:0 0 8px;max-width:75ch">One row per tag the gateways wrote. The tag is the second coinbase tag, set by whoever runs the gateway, and anyone can write any tag. '
            f'A gateway&#39;s version is not on the chain. The DATUM protocol sends it to {esc(pool)} in the handshake, where the pool operator can see it next to the connection; nothing here can.</p>'
            f'<div class="tw"><table><tr><th>Gateway tag</th><th class="r">Blocks</th><th class="r">Sewage txs</th><th class="r">Sewage share</th><th class="r">Payload</th><th>Last block</th></tr>{"".join(rows)}</table></div>')


PAYOUT_ROWS = 25  # payout addresses listed on a pool page


def payout_table(blocks, pool, fstate):
    """The addresses these blocks' coinbases paid most, from Your Blocks' state of each block's paying outputs."""
    paid = collections.defaultdict(lambda: [0, 0, 0])  # blocks, sats, last height
    for b in blocks:
        st = fstate.get(str(b["h"]))
        if not st:
            continue
        for a in {a for a, _ in st["o"]}:
            paid[a][0] += 1
            paid[a][2] = max(paid[a][2], b["h"])
        for a, s in st["o"]:
            paid[a][1] += s
    if not paid:
        return ""
    total = sum(p[1] for p in paid.values())
    on_file = pool_addresses().get(pool, set())
    top = sorted(paid.items(), key=lambda kv: (-kv[1][1], kv[0]))[:PAYOUT_ROWS]
    rows = "".join(f'<tr><td><code class="ad">{esc(a)}</code> <a class="small" href="/address/#{esc(a)}">look up</a></td><td class="r num">{n(p[0])}</td>'
                   f'<td class="r num">{btc(p[1], 8)}</td><td class="r num">{pct(p[1] / total)}</td>'
                   f'<td><a href="/block/{p[2]}/">{p[2]}</a></td><td class="small muted">{f"on file for {esc(pool)}" if a in on_file else ""}</td></tr>'
                   for a, p in top)
    nb, na = len(blocks), len(paid)
    whose = "The coinbase of its one block" if nb == 1 else f"The coinbases of its {n(nb)} blocks"
    to = "1 address" if na == 1 else f"{n(na)} addresses"
    listed = ("The address is below, with a look up link to Address Lookup." if na == 1 else
              "Every one is below, each with a look up link to Address Lookup." if na <= PAYOUT_ROWS else
              f"The {PAYOUT_ROWS} paid the most are below, each with a look up link to Address Lookup.")
    return (f'<h3 style="margin-top:22px">Payout addresses</h3><p class="small muted" style="margin-bottom:8px">{whose} since the fork '
            f'paid {btc(total, 8)} BTC to {to}. {listed} A pool that pays its miners in the coinbase shows their addresses here. '
            f'A pool that holds rewards and pays its miners later does not: their addresses never appear in a coinbase.</p>'
            f'<div class="tw"><table><tr><th>Address</th><th class="r">Blocks</th><th class="r">BTC</th><th class="r">Share</th>'
            f'<th>Last block</th><th></th></tr>{rows}</table></div>')


def claims_line(blocks, name):
    """On the page of a pool, or of the miner, the solo blocks that carry the pool's name (miner.borrowed)."""
    if not blocks:
        return ""
    one = len(blocks) == 1
    of_pool = blocks[0]["claims"] == name
    links = ", ".join(f'<a href="/block/{b["h"]}/">{b["h"]}</a> ({pool_link(b["pool"] if of_pool else b["claims"])})'
                      for b in sorted(blocks, key=lambda b: -b["h"])[:20])
    what = (f'{plural(len(blocks), "solo block")} {"carries" if one else "carry"} {esc(name)}&#39;s name but {"was" if one else "were"} not mined on {esc(name)}'
            if of_pool else f'{plural(len(blocks), "block")} here {"carries" if one else "carry"} the name of a pool {"it was" if one else "they were"} not mined on')
    more = f" and {n(len(blocks) - 20)} more" if len(blocks) > 20 else ""
    return f'<p style="margin-top:12px;max-width:70ch"><b style="color:var(--miss)">{what}:</b> {links}{more}.</p>'


def pool_page(idx, name, tip, fstate):
    everything = window_blocks(idx, None)
    allb = [b for b in everything if who(b) == name]
    dtm = name.startswith(miner.DATUM_PREFIX)
    base = name[len(miner.DATUM_PREFIX):] if dtm else name
    via = [] if dtm else [b for b in everything if b["pool"] == name and who(b) != name]
    via_link = f'<a href="/pool/{miner.slug(miner.DATUM_PREFIX + name)}/">{esc(miner.DATUM_PREFIX + name)}</a>'
    if not allb:
        if not via:
            return None
        body = f'''<div class="hero"><div class="kicker">Inspection report</div><h1>{esc(name)}</h1>
<p class="lede">{plural(len(via), "block")} mined through {esc(name)} since the fork, and a DATUM gateway with {esc(name)} upstream built {"its" if len(via) == 1 else "every"} template.
The gateway&#39;s node chooses the transactions, normally the miner&#39;s own, so {"that block is" if len(via) == 1 else "those blocks are"} counted under {via_link}.</p></div>'''
        return page(f"/pool/{miner.slug(name)}/", name, body, nav="shame", desc=f"Every block mined through {name} was built by a DATUM miner.", tip=tip), None, None, None
    p30 = pool_stats(window_blocks(idx, 30 * 86400)).get(name)
    pall = pool_stats(allb)[name]
    cur = p30 or pall
    L = cur["letter"]
    # Which way it went: the last 30 days against the 30 before, when both hold enough blocks to rank.
    vs = ""
    m30 = next(m for k, _, _, m in WINDOWS if k == "30d")
    b30 = pool_stats(before_blocks(idx, 30 * 86400)).get(name)
    if p30 and b30 and p30["blocks"] >= m30 and b30["blocks"] >= m30:
        if not p30["sn"] and not b30["sn"]:
            vs = ", and the 30 days before"
        else:
            words, cls = trend(p30["share"], b30["share"])
            vs = f', <span class="{cls}">{words}</span> the 30 days before'
    pb = sorted([b for b in allb if past(b)], key=lambda b: -b["h"])
    tiles = f'''<div class="tiles"><div class="tile"><div class="v g-raw">{pct(cur["share"], 2)}</div><div class="l">of its block space is sewage</div><div class="s">{"last 30 days" if p30 else "since the fork"}{vs}</div></div>
<div class="tile"><div class="v">{n(cur["sn"])}</div><div class="l">sewage transactions mined</div><div class="s">in {n(cur["dirty"])} of {n(cur["blocks"])} blocks</div></div>
<div class="tile"><div class="v">{btc(cur["sf"])}</div><div class="l">BTC in fees {"paid" if dtm else "taken"} for them</div><div class="s">{pct(cur["fee_share"])} of {"the fees in these blocks" if dtm else "its fee income"}</div></div>
<div class="tile"><div class="v">{n(cur["pristine"])}</div><div class="l">pristine blocks</div><div class="s">{n(cur["nodata"])} with not one byte of data</div></div>
<div class="tile"><div class="v">{n(len(pb))} <span class="muted" style="font-size:1rem">/ {n(len(allb))}</span></div><div class="l">blocks past the defaults</div><div class="s">since the fork, <a href="/past-defaults/">what this means</a></div></div></div>'''
    window = "in the last 30 days" if p30 else "since the fork"
    if cur["blocks"] == 1:
        counted = f"the one block it mined {window}{', a pristine one' if cur['pristine'] else ''}"
    elif cur["pristine"] == cur["blocks"]:
        counted = f"all {n(cur['blocks'])} blocks it mined {window}, all of them pristine"
    elif cur["pristine"]:
        counted = f"all {n(cur['blocks'])} blocks it mined {window}, the {n(cur['pristine'])} pristine {'one' if cur['pristine'] == 1 else 'ones'} included"
    else:
        counted = f"all {n(cur['blocks'])} blocks it mined {window}, none of them pristine"
    share_note = (f'<p class="small muted" style="margin-top:-2px">{pct(cur["share"], 2)} is the weight of its sewage divided by the weight of {counted}. '
                  f'<a href="/about/#pools">How pool grades work</a>.</p>')
    worst = sorted([b for b in allb if b["sn"]], key=lambda b: -b["sw"])[:15]
    wrows = "".join(f'<tr><td><a href="/block/{b["h"]}/">{b["h"]}</a></td><td>{tm(b["t"], False)}</td><td>{stamp(b["grade"], True)}</td>'
                    f'<td class="r num">{pct(b["share"])}</td><td class="r num">{n(b["sn"])}</td><td class="r num">{size(b["sd"])}</td></tr>' for b in worst)
    tys = sorted(pall["ty"].items(), key=lambda x: -x[1])
    trows = "".join(f'<tr><td><a href="/guide/#{t}">{esc(info(t)["name"])}</a></td><td class="r num">{n(c)}</td><td>{status_chip(t)}</td></tr>' for t, c in tys)
    recent = sorted(allb, key=lambda b: -b["h"])[:12]
    nb = len(allb)
    of_its = f"{n(len(pb))} of its {n(nb)} blocks" if nb != 1 else "Its one block"
    if pb:
        prows = "".join(f'<tr><td><a href="/block/{b["h"]}/">{b["h"]}</a></td><td>{tm(b["t"], False)}</td><td class="r num">{n(past(b))}</td>'
                        f'<td>{named_cell(b)}</td><td class="wrapc">{past_kinds(b)}</td></tr>' for b in pb)
        tonly = sum(1 for b in pb if named_by_payout(b["h"], b["pool"]) is False)
        if not tonly:
            basis = ""
        elif len(pb) == 1:
            basis = f" That block is named {esc(base)} by its coinbase text alone, which anyone can write."
        elif tonly == len(pb):
            basis = f" {'Both' if tonly == 2 else 'All of them'} are named {esc(base)} by their coinbase text alone, which anyone can write."
        else:
            basis = (f" {n(tonly)} of them {'is' if tonly == 1 else 'are'} named {esc(base)} by coinbase text alone, which anyone can write; "
                     f"the rest pay an address on file for it.")
        holds = ("holds a transaction" if past(pb[0]) == 1 else "holds transactions") if len(pb) == 1 else "hold transactions"
        past_part = (f'<h3 style="margin-top:22px">Past the defaults</h3><p class="small muted" style="margin-bottom:8px">{of_its} since the fork '
                     f'{holds} that Knots and Plumb refuse at their default settings.{basis} '
                     f'<a href="/past-defaults/">Every pool and block</a>. {SETTINGS_LINK}.</p>'
                     f'<div class="tw"><table><tr><th>Block</th><th>Time</th><th class="r">Refused txs</th><th>Named by</th><th>Kinds</th></tr>{prows}</table></div>')
    else:
        none = f"None of its {n(nb)} blocks since the fork holds" if nb != 1 else "Its one block since the fork does not hold"
        past_part = (f'<p class="small muted" style="margin-top:22px">{none} a transaction that Knots and Plumb '
                     f'refuse at their default settings. <a href="/past-defaults/">What this means</a>.</p>')
    plumb_part = pct(cur["psw"] / cur["sw"]) if cur["sw"] else "0%"
    gateways = ""
    own = [b for b in allb if b.get("own")]
    own_line = ""
    if own and not dtm:
        np_, nt = sum(1 for b in own if b["own"] == "port"), sum(1 for b in own if b["own"] == "tag")
        hows = [f"{n(np_)} found on a job its public stratum port handed out" if np_ else "",
                f"{n(nt)} tagged with the pool&#39;s own name" if nt else ""]
        own_line = (f' {plural(len(own), "block")} that a gateway with {esc(name)} upstream built count{"s" if len(own) == 1 else ""} here, '
                    f'because the gateway is {esc(name)}&#39;s own: {", ".join(x for x in hows if x)}.')
    if dtm:
        intro = (f'<p style="margin-top:12px;max-width:70ch">These are the blocks mined through {pool_link(base)} whose templates a DATUM gateway with the pool upstream built. '
                 f'The gateway&#39;s node chooses the transactions, normally the miner&#39;s own; the pool sets who the coinbase pays and its first tag, not what goes in the block. '
                 f'A pool serving a stratum port through its own gateway looks the same from the chain; the blocks known to be the pool&#39;s own count on <a href="/pool/{miner.slug(base)}/">its page</a>.</p>')
        gateways = gateway_table(allb, base)
    elif via:
        intro = (f'<p class="small muted" style="margin-top:12px;max-width:70ch">{plural(len(via), "more block")} mined through {esc(name)} '
                 f'{"was" if len(via) == 1 else "were"} built by DATUM gateways with {esc(name)} upstream, so {"it is" if len(via) == 1 else "they are"} counted under {via_link}.{own_line}</p>')
        gateways = gateway_table(via, name)
    elif own_line:
        intro = f'<p class="small muted" style="margin-top:12px;max-width:70ch">{own_line.strip()}</p>'
    else:
        intro = ""
    if cur["sn"] and dtm:
        operator = f'''<div class="panel" style="margin-top:22px"><h3>To the DATUM miners on {esc(base)}</h3>
<p>Your nodes built these templates. They carried {n(cur["sn"])} sewage transactions {"in the last 30 days" if p30 else "since the fork"}, which paid {btc(cur["sf"])} BTC in fees, {pct(cur["fee_share"])} of the fees in these blocks, to store {size(cur["sd"])} of other people's files and token bookkeeping on every node that will ever run.</p>
<p>A Plumb node behind your gateway would have refused {plumb_part} of that block space.{" The rest gets past Plumb's filters." if cur["psw"] < cur["sw"] else ""}</p></div>'''
    elif cur["sn"]:
        operator = f'''<div class="panel" style="margin-top:22px"><h3>To the operator of {esc(name)}</h3>
<p>Your blocks carried {n(cur["sn"])} sewage transactions {"in the last 30 days" if p30 else "since the fork"}. They paid you {btc(cur["sf"])} BTC, {pct(cur["fee_share"])} of your fee income, to store {size(cur["sd"])} of other people's files and token bookkeeping on every node that will ever run.</p>
<p>A Plumb node building your templates would have refused {plumb_part} of that block space.{" The rest gets past Plumb's filters." if cur["psw"] < cur["sw"] else ""}</p></div>'''
    else:
        operator = f'''<div class="panel" style="margin-top:22px"><h3>Clean record</h3><p>{f"No block a DATUM miner built through {esc(base)} carried" if dtm else f"{esc(name)} has not mined"} a single sewage transaction {"in the last 30 days" if p30 else "since the fork"}. That is what this page is for.</p></div>'''
    intro += claims_line([b for b in everything if b.get("claims") and name in (b["claims"], b["pool"])], name)
    body = f'''<div class="bhead"><div class="t"><div class="kicker">Inspection report</div><h1>{esc(name)}</h1>
<div class="meta"><span><b class="num">{n(pall["blocks"])}</b> blocks since the fork</span><span>last block <a href="/block/{recent[0]["h"]}/">{recent[0]["h"]}</a> {tm(recent[0]["t"])}</span></div>
{intro}<p style="margin-top:12px"><button class="copy" data-copy="{esc(name)}: grade {L} at cesspool.lol. {pct(cur["share"], 2)} of its block space is spam. {SITE}/pool/{miner.slug(name)}/">Copy share link</button></p></div>
<div class="stampbox" style="text-align:center"><span class="letter gr-{L}">{L}</span><div class="small muted" style="margin-top:10px">{LETTER_TEXT[L]}</div></div></div>
{tiles}
{share_note}
{gateways}
<h2>Since the fork</h2>{weekly_chart(allb, everything, name)}
{jar_strip(recent)}
<div class="grid2"><div><h3>Worst blocks</h3><div class="tw"><table><tr><th>Block</th><th>Time</th><th>Grade</th><th class="r">Share</th><th class="r">Txs</th><th class="r">Payload</th></tr>{wrows or '<tr><td colspan="6" class="muted">None.</td></tr>'}</table></div></div>
<div><h3>What it mined</h3><div class="tw"><table><tr><th>Kind</th><th class="r">Txs</th><th>Filter</th></tr>{trows or '<tr><td colspan="3" class="muted">Nothing.</td></tr>'}</table></div></div></div>
{payout_table(allb, base, fstate)}{past_part}{operator}{plumb_cta() if cur["sn"] else ""}'''
    desc = f"Grade {L}. {pct(cur['share'], 2)} of {name}'s block space is spam."
    og = f"/og/pool/{miner.slug(name)}.png"
    return page(f"/pool/{miner.slug(name)}/", f"{name}: grade {L}", body, nav="shame", desc=desc, og=og, tip=tip, mud=cur["share"]), cur, L, p30 is not None


def status_chip(t):
    i = info(t)
    f = i["filter"]
    if f == PLUMB:
        return f'<span class="chip p">Plumb {esc(i.get("option", ""))}</span>'
    if f == KNOTS:
        return f'<span class="chip k">Knots default</span>'
    if f == NONE:
        return f'<span class="chip n">No filter yet</span>'
    if f == NOT_SPAM:
        return f'<span class="chip ok">Not spam</span>'
    return f'<span class="chip a">Allowed</span>'


def guide_page(idx, tip):
    st = type_stats(idx)
    order = {NONE: 0, PLUMB: 1, KNOTS: 2, ALLOWED: 3, NOT_SPAM: 4}
    keys = sorted(st, key=lambda t: (order.get(info(t)["filter"], 4), -st[t]["sewage"], -st[t]["n"]))
    secs = []
    for t in keys:
        s, i = st[t], info(t)
        prs = " ".join(f'<a class="chip" href="{u}">{esc(l)}</a>' for l, u in i.get("prs", []))
        measured = []
        for k, name in VERDICT_NAMES:
            measured.append(f'<tr><td>{name}</td><td class="r num">{n(s[k])} / {n(s["n"])}</td><td class="r num">{pct(s[k] / s["n"] if s["n"] else 0)}</td></tr>')
        relays = f"<b>{PLUMB_NAME} relays these.</b> " if i["filter"] == NONE else ""
        note = f'<div class="note small">{relays}{prose(i["note"])}</div>' if i.get("note") else ""
        case = f'<p class="small"><b>The case for it.</b> {prose(i["case"])} <a href="/about/#bar">The bar</a>.</p>' if i.get("case") else ""
        secs.append(f'''<section class="panel" id="{t}" style="margin:14px 0"><div class="ftype"><div>
<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap"><h3 style="margin:0">{esc(i["name"])}</h3>{status_chip(t)}{prs}</div>
<p style="margin-top:10px">{prose(i["what"])}</p><p class="muted">{prose(i["how"])}</p>{note}{case}
<p class="small muted">Seen {plural(s["n"], "time")} in {plural(s["blocks"], "block")}, {"with any data a spend of the outputs reveals counted in the spending transaction" if i.get("staged") else size(s["data"]) + " of payload"}. First at <a href="/block/{s["first"]}/">{s["first"]}</a>, latest at <a href="/block/{s["last"]}/">{s["last"]}</a>.</p></div>
<div><div class="small muted" style="margin-bottom:4px">Refused, measured on every instance</div><div class="tw"><table class="meas">{"".join(measured)}</table></div></div></div></section>''')
    body = f'''<div class="hero"><div class="kicker">Field guide</div><h1>Every shape we have caught</h1>
<p class="lede">Each kind of spam on the chain since the fork: what it is, how it hides the bytes, and which filter refuses it. The refusal rates come from running each policy's code on every instance, so where the label and the measurement disagree, the measurement wins.</p>
<p class="small"><span class="chip n">No filter yet</span> spam no shipped release refuses &nbsp; <span class="chip p">Plumb</span> refused by a Plumb filter or its {DATACARRIER_SIZE["plumb"]}-byte data limit &nbsp;
<span class="chip k">Knots default</span> refused by stock Knots too &nbsp; <span class="chip a">Allowed</span> gray water inside Plumb&#39;s {DATACARRIER_SIZE["plumb"]}-byte default &nbsp;
<span class="chip ok">Not spam</span> refused by a filter, but every byte it counts is padding, a commitment or a payment</p>
<p class="small muted">A filter counts bytes; it cannot say why they are there. Each entry below is held to <a href="/about/#bar">one bar</a>, and where a protocol has defenders, the entry gives their case.</p></div>
{"".join(secs)}
<div class="panel"><h3>Found a new shape?</h3><p class="muted" style="margin:0">Plumb takes filter PRs directly. The bar: its own option, tests, numbers from the chain, and a false-positive check against real payments. <a href="{PLUMB_REPO}/blob/29.x-plumb/.github/CONTRIBUTING.md">How to submit a filter</a>.</p></div>'''
    return page("/guide/", "Field Guide", body, nav="guide", desc="Every kind of Bitcoin spam since the fork, and which filter refuses it.", og="/og/site.png", tip=tip)


def plumb_release(tag):
    """plumb4 for v29.4.2.knots20260508.plumb4; the tag itself when it has no Plumb number."""
    m = re.search(r"\.(plumb\d+)$", tag or "")
    return m.group(1) if m else (tag or "")


# The release in which a filter's source replaced the pull request filters.json names as "previously"; the
# manifest does not record it. plumbnode.org's filter table uses the same words.
PREVIOUSLY_UNTIL = {"plumb#2": "plumb9"}


def filter_sources(x):
    """A filters.json entry's pull requests: the source, the one it replaced ("previously"), and the ones that
    changed it since, with the Plumb release each came in ("amended_by"). The filter's own release is its
    "since", in a column of its own."""
    link = lambda src, url: f'<a href="{esc(url)}">{esc(src)}</a>'
    out = link(x["source"], x["url"])
    if x.get("previously"):
        until = PREVIOUSLY_UNTIL.get(x["previously"])
        out += f' (Plumb&#39;s own {link(x["previously"], x["previously_url"])}{" before " + esc(until) if until else ""})'
    for a in x.get("amended_by", []):
        out += f'; changed by {link(a["source"], a["url"])} in {esc(plumb_release(a.get("since")))}'
    return out


def plumb_page(idx, tip):
    allb = window_blocks(idx, None)
    tot = totals(allb)
    filters = PLUMB_FILTERS
    frows = "".join(f'<tr><td><code>{esc(x["option"])}</code></td><td class="wrapc">{esc(x["summary"])}</td><td>{filter_sources(x)}</td>'
                    f'<td>{esc(plumb_release(x.get("since")))}</td></tr>' for x in filters)
    body = f'''<div class="hero"><div class="kicker">The fix</div><h1>Plumb keeps it out of the block</h1>
<p class="lede">Plumb is Bitcoin Knots plus every spam filter that has been reviewed and tested, on by default, in every release. It changes what a node relays and puts in its block templates. It does not change consensus.</p></div>
<div class="tiles"><div class="tile"><div class="v">{size(tot["sd"])}</div><div class="l">of sewage payload mined since the fork</div></div>
<div class="tile"><div class="v">{pct(tot["psw"] / tot["sw"] if tot["sw"] else 0)}</div><div class="l">of that block space a Plumb node refuses</div></div>
<div class="tile"><div class="v">{pct(tot["ksw"] / tot["sw"] if tot["sw"] else 0)}</div><div class="l">refused by stock Knots</div></div>
<div class="tile"><div class="v">{n(tot["sm"])}</div><div class="l">sewage transaction{"" if tot["sm"] == 1 else "s"} {PLUMB_NAME} misses</div><div class="s">{"a fake multisig reveal" if tot["sm"] == 1 else "fake multisig reveals"} small enough to stay under the limit</div></div></div>
<h2>What it adds to Knots</h2><div class="tw"><table><tr><th>Option</th><th>What it counts as data</th><th>Source</th><th>In Plumb since</th></tr>{frows}</table></div>
<p class="small muted" style="margin-top:8px">It also starts <code>datacarriersize</code> at {DATACARRIER_SIZE["plumb"]} bytes where Knots starts at {DATACARRIER_SIZE["knots"]}, which refuses most swap memos, staking tags and text notes. Everything Knots already refuses stays refused: runestones, Counterparty, inscriptions, CAT-21, bare multisig.</p>
<p class="small muted"><a href="/monthly/#by-rule">What Plumb refuses among the sewage mined, rule by rule &rarr;</a></p>
<h2>Run it</h2><div class="grid2"><div class="panel"><h3>A node</h3><p class="muted">Build from the signed tag and replace <code>bitcoind</code>. Same config, same data directory and same RPC as {KNOTS_NAME}. Already on Knots or Plumb? <a href="/check/">Check your node</a>.</p>
<p><a class="btn" href="{PLUMB_RELEASE}">Latest release</a><a class="btn ghost" href="{PLUMB_REPO}">Source</a></p></div>
<div class="panel"><h3>A mining node</h3><p class="muted">If you mine through a DATUM pool, your node builds the template. Point your gateway at a Plumb node and your blocks come out clean.</p>
<p><a class="btn ghost" href="{INSTALLER}">knots-datum-node installer</a></p></div></div>
<p class="small muted" style="margin-top:20px">If your transaction is a payment, it goes through. If it isn't, it doesn't.</p>'''
    return page("/plumb/", "Plumb", body, nav="plumb", desc="Plumb: Bitcoin Knots with every reviewed spam filter on by default.", og="/og/site.png", tip=tip)


def found_page(tip):
    body = f'''<div id="foundapp" data-fork="{FORK}">
<div class="hero"><div class="kicker">Your blocks</div><h1>Find the blocks you mined</h1>
<p class="lede">Type a payout address, a pool name or the text in your coinbase. The page lists every block since the fork that matches, graded, and grades the lot the way the Hall of Shame grades a pool.</p></div>
<form class="txform foundform"><input spellcheck="false" autocomplete="off" placeholder="Payout address, pool name or coinbase tag" aria-label="Payout address, pool name or coinbase tag"><button class="btn">Find</button></form>
<div class="foundout" aria-live="polite"></div>
<div class="prose foundhelp"><h2>What finds what</h2>
<ul><li><b>Pool operators:</b> the pool's name as this site shows it, from Kilombino's pools list. The result holds every block mined through the pool, including the ones that DATUM miners' own gateways built.</li>
<li><b>DATUM miners:</b> the second coinbase tag, which you set as <code>coinbase_tag_secondary</code> in your gateway's config. Anyone can write any tag, and the default, <code>DATUM User</code>, is shared by everyone who left it.</li>
<li><b>Solo miners, and miners paid in the coinbase:</b> your payout address. A pool that pays whoever found the block puts your address in that block. A pool that pays every miner a share in the coinbase puts it in blocks you did not find, and the result says so. A pool that holds rewards and pays later never puts it in a coinbase: look that pool up by name.</li></ul>
<p class="small muted">What you type stays after the # in this page's address, which your browser never sends to the server. A height or a transaction id opens that page instead, and the server logs it like any page. <a href="/privacy/">What the server logs</a>.</p></div>
<noscript><p class="muted">This page needs JavaScript to search.</p></noscript></div>'''
    return page("/found/", "Your blocks", body, nav="found", desc="Find the blocks you mined, by payout address, pool name or coinbase tag, and see how they grade.", tip=tip)


def address_page(tip, counts):
    """counts: [addresses a token was directed to since the fork, how many of those got one in a transaction
    that also spent from them], from address.publish."""
    tok, own = counts
    held = "Nobody controls what other people send to their address, but a token stays where it was sent until the owner moves it."
    if tok:
        held += (f" Of the {n(tok)} addresses since the fork that runestones or Counterparty enhanced sends pointed to, {n(own)} ({pct(own / tok)}) "
                 "were pointed to at least once by a transaction that also spent from that address.")
    names = json.dumps({t: i["name"] for t, i in TYPES.items()}, separators=(",", ":"))
    body = f'''<div id="addrapp" data-fork="{FORK}" data-types="{esc(names)}">
<div class="hero"><div class="kicker">Address lookup</div><h1>Has this address handled sewage?</h1>
<p class="lede">Type a Bitcoin address. The page lists every sewage transaction since the fork that spent from it, paid it, or pointed runes or a Counterparty enhanced send at it.</p></div>
<form class="txform foundform"><input spellcheck="false" autocomplete="off" placeholder="Bitcoin address" aria-label="Bitcoin address"><button class="btn">Look up</button></form>
<div class="addrout" aria-live="polite"></div>
<div class="prose foundhelp"><h2>What each line means</h2>
<ul><li><b>Sent:</b> the transaction spent a coin from this address, so its owner took part in it.</li>
<li><b>Runes sent here:</b> the transaction's runestone sends runes to this address, or this address gets whatever runes are left over. Runes stay on that coin until its owner spends it. Whether any arrived depends on what the inputs held, or for a mint or a new rune on whether it succeeded, which this site does not track.</li>
<li><b>Counterparty receiver:</b> a Counterparty send in the transaction names this address as the receiver. If Counterparty accepted the send, it keeps that balance on the address until the owner sends it on. This site does not check whether it did.</li>
<li><b>Got bitcoin:</b> the transaction paid this address and none of the above applies. This site cannot tell a plain payment from a token in a protocol it does not read, and swap services, exchanges and anyone being paid end up here, so this alone says nothing about the owner.</li></ul>
<p>{esc(held)}</p>
<p class="small muted">The list covers what this site grades as sewage, from block {FORK} on. No match means none of those transactions touched the address, not that the address is clean. Outputs that are themselves the data, such as fake addresses made of data, are left out, and so are pay-to-anchor outputs, which anyone can spend. Tokens are read from runestones and from Counterparty's enhanced sends. A receiver named in any other Counterparty message is not listed as a Counterparty receiver, and payments in other token protocols show as Got bitcoin.</p>
<p class="small muted">What you type stays after the # in this page's address, which your browser never sends to the server. The page downloads two files, one of 256 sewage files and one of 256 coinbase payout files, both picked by the same hash of the address, so the server log holds those file names next to your IP address, not the address. Opening a transaction or a block from the result loads that page, and the server logs it like any other. <a href="/privacy/">What the server logs</a>.</p></div>
<noscript><p class="muted">This page needs JavaScript to search.</p></noscript></div>'''
    return page("/address/", "Address lookup", body, nav="address", desc="Look up a Bitcoin address: every sewage transaction since the fork that spent from it, paid it, or pointed runes or a Counterparty enhanced send at it.", tip=tip)


# How about_page says each protocol in KNOWN is matched; the code is classify.known.
KNOWN_RULES = [
    ("ln-commitment", "spends the funding script <code>OP_2 &lt;key&gt; &lt;key&gt; OP_2 OP_CHECKMULTISIG</code> as its only input, lock time starting 0x20, sequence starting 0x80 (BOLT 3)"),
    ("ln-htlc", "the BOLT 3 HTLC script, starting <code>OP_DUP OP_HASH160 &lt;20 bytes&gt; OP_EQUAL OP_IF OP_CHECKSIG</code>"),
    ("ln-penalty", "the BOLT 3 to_local script spent by its revocation branch"),
    ("ln-to-local", "the BOLT 3 to_local script <code>OP_IF &lt;key&gt; OP_ELSE &lt;delay&gt; OP_CSV OP_DROP &lt;key&gt; OP_ENDIF OP_CHECKSIG</code>"),
    ("ln-to-remote", "<code>&lt;key&gt; OP_CHECKSIGVERIFY 1 OP_CSV</code> (BOLT 3, anchor channels)"),
    ("ln-anchor", "the BOLT 3 anchor script <code>&lt;key&gt; OP_CHECKSIG OP_IFDUP OP_NOTIF 16 OP_CSV OP_ENDIF</code>, signed"),
    ("ln-anchor-sweep", "the anchor script with an empty signature, and nothing but an OP_RETURN of 4 bytes or less"),
    ("two-of-two", "the funding script spent any other way"),
    ("p2a-sweep", "spends <code>OP_1 &lt;4e73&gt;</code> outputs, and nothing but an OP_RETURN of 4 bytes or less"),
    ("dust-sweep", "any other spend with nothing but an OP_RETURN of 4 bytes or less"),
    ("powpeg", "the one 457-byte script every PowPeg spend since the fork reveals: <code>OP_NOTIF</code> 5-of-9 <code>OP_ELSE</code> timelock 3-of-4 <code>OP_ENDIF</code> with its 13 keys"),
    ("powpeg-flyover", "the same, behind <code>&lt;32 bytes&gt; OP_DROP</code>"),
    ("liquid", "<code>&lt;m&gt; keys &lt;n&gt; OP_CHECKMULTISIG OP_IFDUP OP_NOTIF &lt;t&gt; OP_CSV OP_VERIFY &lt;m&gt; keys &lt;n&gt; OP_CHECKMULTISIG OP_ENDIF</code>, first branch signed"),
    ("liquid-emergency", "the same, first branch left empty"),
    ("babylon-covenant", "a tapscript <code>&lt;key&gt; OP_CHECKSIGVERIFY</code>, then 4 or more <code>OP_CHECKSIGADD</code>, ending <code>OP_NUMEQUAL</code>"),
    ("babylon", "an OP_RETURN starting <code>bbn1</code>"),
    ("coredao", "an OP_RETURN starting <code>SAT+</code>"),
    ("stacks", "an OP_RETURN starting <code>X2</code> and a Stacks operation byte"),
    ("bip47", "an 80-byte OP_RETURN: version byte, sign byte 02 or 03, 13 zero bytes at the end"),
    ("commitment", "a single 32-byte OP_RETURN that is not text"),
    ("swap-memo", "an OP_RETURN starting with a THORChain-style memo prefix such as <code>=:</code> or <code>SWAP:</code>"),
]


def about_page(idx, tip):
    st, ks, tall = type_stats(idx), known_stats(idx), totals(idx.values())
    tn = lambda *ts: sum(st.get(t, {}).get("n", 0) for t in ts)
    krows = "".join(f'<tr><td class="wrapc">{esc(KNOWN[k][0])}<div class="small muted">{rule}</div></td><td class="r num">{n(ks.get(k, {}).get("n", 0))}</td>'
                    f'<td class="r num">{n(ks.get(k, {}).get("gray", 0))}</td><td class="r num">{n(ks.get(k, {}).get("sewage", 0))}</td></tr>' for k, rule in KNOWN_RULES)
    body = f'''<div class="hero prose"><div class="kicker">About</div><h1>How the water gets tested</h1>
<p class="lede">Every block since the fork at height {FORK}, every transaction in it, run through the Knots and Plumb policy checks.</p></div>
<div class="prose">
<h2>Verdicts come from the shipped code</h2>
<p>Each transaction, with the coins it spends, goes through the policy checks of {PLUMB_VERSION}: <code>IsStandardTx</code>, <code>AreInputsStandard</code>, the data-carrier count, <code>IsWitnessStandard</code> and the sigop limits, once with each software's default policy: stock {KNOTS_NAME} (Plumb's four own filters off, <code>permitlnrevokeleaf=0</code>, <code>datacarriersize</code> at Knots' {DATACARRIER_SIZE["knots"]}, and BPUB files counted with {KNOTS_NAME}'s own <code>BPUBBytes</code>, copied into the engine, since Plumb carries knots#525 and {KNOTS_NAME} does not) and Plumb (<code>datacarriersize</code> at {DATACARRIER_SIZE["plumb"]}, its default since plumb7). For both the engine also runs the policy script check, as the node does, and counts the multisig keys again, crediting only those a signature verified against (knots#470, in Plumb since plumb9 and in Knots since 29.5.1). For Plumb it also counts the witness items no verified signature check used, past 42 bytes an input (plumb#8), which {KNOTS_NAME} does not count. Bitcoin Core is not compared: it does not accept block {FORK} or any block after it, so no Core node has these blocks. Nothing here reimplements a filter, so this page and a Plumb node cannot disagree about a transaction.</p>
<p>Each refusal on a block or transaction page names the rule it comes from and the option behind it. The pages use Plumb's count taken again with each of five data-counting rules turned off alone, once with <code>-rejectbpub</code> and <code>-rejectunprovenkeys</code> turned off together, and once with knots#470's recount from verified keys left out, against the count with <code>-rejectunverifiedwitness</code> off so that the two never claim the same bytes. So the bytes a rule is responsible for come from the code too (the eighth, <code>-rejecttokenmessages</code>, names itself in its reason), and a refusal that rests on Knots' own rules says so. <code>-rejectbpub</code>, which Plumb carries with knots#525, and Plumb's own <code>-rejectunprovenkeys</code> are named together, by the bytes they count between them. So does one that rests on Plumb's {DATACARRIER_SIZE["plumb"]}-byte limit: the count is taken again with the limit at Knots' {DATACARRIER_SIZE["knots"]}.</p>
<p>Where Knots or Plumb relays a transaction shown here, the engine also tries four settings one at a time and keeps the value that would refuse it: the largest <code>datacarriersize</code>; the largest <code>maxscriptsize</code> of {MIN_USEFUL_SCRIPT_LIMIT} or more, the size of the largest push a script may hold, since a limit below that starts refusing ordinary multisig witnesses (a 3-of-5 P2WSH witness is about 395 bytes); the smallest <code>bytespersigopstrict</code> up to {MAX_USEFUL_SIGOP_STRICT}, since above that it starts refusing segwit 2-of-15 spends (a 2-of-15 P2WSH input has about 55 weight units for each of its 15 signature checks; multisig with many keys and few signatures can be refused lower); and the smallest <code>dustrelayfee</code> up to {feerate_conf(MAX_DUST_RATE)} (100 sat/vB, where a P2TR output under 11,000 sat is already dust; higher rates were not tried). Each value comes from rerunning the same checks with only that setting changed. A setting that refuses the transaction at no value in its range is left out, and a verdict that offers none names the four that were tried.</p>
<p>Not modeled: fee floors, mempool limits, replacement rules and address reuse. Those depend on the mempool at the time, not on what the transaction carries.</p>
<h2>Grades</h2>
<ul><li>{stamp("pristine", True)} no sewage. Every transaction is a payment, or carries at most a small note inside Plumb's default {DATACARRIER_SIZE["plumb"]}-byte allowance, such as a 32-byte commitment. We call those notes gray water: the block page counts them and the grade does not.</li>
<li>{stamp("tainted", True)} sewage under 1% of the block's weight.</li>
<li>{stamp("foul", True)} sewage from 1% to 10%.</li>
<li>{stamp("raw", True)} sewage over 10%.</li></ul>
<p>Sewage is any transaction a Plumb node refuses because it carries data, plus known spam shapes that get past Plumb's filters. Those are marked in red as Plumb misses, so the gaps are on the page. The refusals that pass the bar below are not sewage.</p>
<p><b>The jar.</b> A block's jar is filled to the block's weight out of {n(BLOCK_MAX_W)}, the weight limit in force. The brown layer on top is the sewage and the blue under it is everything else, each as deep as it weighs. The surface takes the grade's color.</p>
<h2 id="megabytes">Megabytes and shares</h2>
<p>A share is the weight of the sewage divided by the weight of the blocks, so it moves with the blocks as well as with the sewage: the same sewage is a larger share of light blocks than of full ones. The home page, the Hall of Shame and <a href="/monthly/">Month by month</a> give megabytes beside the share for that reason. They are the size of the sewage transactions in bytes, as a node downloads and stores them, 1,000,000 bytes to the megabyte.</p>
<p>So there are two percentages, and both are right. The share is by weight, the unit the block limit counts: a witness byte counts as 1 and any other byte as 4. On the home page and the Hall of Shame the megabytes have a percentage of their own, by bytes, where every byte counts the same. Month by month gives the share alone: divide its megabytes and you get the percentage by bytes instead.</p>
<p>Since the fork, sewage is {pct(tall["ssz"] / tall["sz"], 2)} of the bytes and {pct(tall["share"], 2)} of the weight. Witness data makes the difference: it is {pct(witness_part(tall["ssz"], tall["sw"]))} of the bytes of the sewage and {pct(witness_part(tall["sz"] - tall["ssz"], tall["w"] - tall["sw"]))} of the bytes of everything else.</p>
<p>Payload, on the pages that give it, is a third number: the bytes counted as data in those transactions.</p>
<h2 id="pools">Pool grades</h2>
<p>A pool&#39;s grade comes from the share of its block space that is sewage: the weight of the sewage in its blocks divided by the weight of every block it mined, pristine blocks included. A pristine block adds its weight and no sewage. Take a pool with three blocks, two pristine blocks of 200 kWU each and one block of 600 kWU carrying 300 kWU of sewage. Its share is 300 / (200 + 200 + 600) = 30%.</p>
<p>Blocks count by their weight, not one vote each, so the share says how much of what the pool put on the chain is sewage. One vote each would give the same pool (0% + 0% + 50%) / 3 = 16.7%, and would let a pool lower its number by mining empty blocks, which put nothing on the chain. Counted by weight, an empty block barely moves the share, since it weighs almost nothing.</p>
<p>A is under 0.05%, B under 0.25%, C under 1%, D under 4%, F 4% or more. The Hall of Shame grades each window on its own. A pool&#39;s page grades its last 30 days, or the time since the fork when it has no block in the last 30 days. Your Blocks grades the blocks it finds the same way.</p>
<p>Except since the fork, the Hall of Shame puts under each pool&#39;s share its share in the window of the same length before, when it mined enough blocks there to be ranked. A change within a tenth of the larger of the two reads as about the same. When the last 30 days and the 30 before each hold 20 or more of a pool&#39;s blocks, its page says which way it went. Its chart shows the pool&#39;s share week by week beside the share of every block mined that week.</p>
<h2 id="bar">Not everything refused is spam</h2>
<p>A filter counts bytes. It cannot say why they are there, so cesspool holds every refusal to one bar. A byte passes when it is one of two things:</p>
<ul><li><b>Script the spend needs.</b> Keys, signatures, hashes and timelocks that the locking script checks when the coins move, including the keys of a multisig branch the spend did not sign with, because the script still evaluates them.</li>
<li><b>Padding the relay rules force.</b> A transaction under 65 non-witness bytes is refused, so a sweep of one input has to carry a few bytes somewhere.</li></ul>
<p>Anything else is data. Small data inside Plumb's default {DATACARRIER_SIZE["plumb"]}-byte allowance, in a transaction that moves coins, stays gray water: it is not counted against anyone, but it does not pass either. Knots allows {DATACARRIER_SIZE["knots"]}, so a note that counts {DATACARRIER_SIZE["plumb"] + 1} to {DATACARRIER_SIZE["knots"]} bytes is sewage here even though stock Knots relays it. Data written for an indexer, a token ledger or another chain fails, however much bitcoin moves beside it. Bytes a script pushes and then drops without using fail too, whatever their size. The bar says what passes; it does not promise that every byte failing it is caught. For one, Knots counts no witness item a script drops unread, and Plumb counts them only past 42 bytes an input. cesspool cannot tell those bytes from a hash preimage or a key the script checks by hash, which pass, so a transaction Plumb relays grades clean for them.</p>
<p>Two kinds of transaction that Knots or Plumb refuses pass the bar. cesspool lists them as gray water under their own names, and their pages still show every refusal:</p>
<ul><li><a href="/guide/#ln-anchor-sweep">Sweeps</a> ({n(tn("ln-anchor-sweep", "p2a-sweep", "dust-sweep"))} since the fork): Lightning anchors, pay-to-anchor outputs and other dust spent into fees, with nothing but an OP_RETURN of {classify.SWEEP_PAD} bytes or less. Knots refuses a transaction whose only output is an OP_RETURN.</li>
<li><a href="/guide/#powpeg-flyover">Rootstock PowPeg Flyover spends</a> ({n(tn("powpeg-flyover"))}): the federation moving a deposit whose script starts with a 32-byte value that it drops unused. Knots counts that push as data.</li></ul>
<p>Each one is kept narrow. A sweep's OP_RETURN holds at most {classify.SWEEP_PAD} bytes, and a sweep whose inputs carry anything Plumb or cesspool counts stays sewage. A Flyover spend is recognized by the exact script every PowPeg spend since the fork reveals, so only the keys in that script can spend a match: 5 of its 9, or 3 of its 4 emergency keys after a long timelock.</p>
<p>Plumb 6 also refused payments back to the vanity address one of the transaction's inputs spends from, reading the zeros in its hash as data. Plumb 7&#39;s <code>-rejectfakeoutputs</code> counts nothing in an output that pays the script of a coin the transaction spends: the spend proved the key or hash in it is real, and fitting chosen data into one would take at least 2<sup>128</sup> tries. Those payments now grade clean. Plumb 10&#39;s <code>-rejectfakeoutputs</code> also skips the leading zero bytes of a hash or key, when there are seven or fewer, before it looks for repeated bytes, so a payment to an address whose hash or key starts with six or seven zero bytes is no longer refused. {vanity_line()}</p>
<p>Plumb 11&#39;s <code>-rejectfakeoutputs</code> counts three or more distinct P2WSH outputs sharing one value as data only at {RUN_MAX_VALUE} sat or less, down from 546. Plumb 10 counted them up to 546 sat, which could refuse a Lightning force close whose commitment carried three HTLC outputs of one amount from 354 to 546 sat; below {RUN_MAX_VALUE + 1} sat, the smallest dust limit BOLT 2 allows a channel, a commitment built to the spec has no P2WSH output but its 330-sat anchors, two at most. {cap_line()}</p>
<p>Plumb 12 adds <code>-rejectunverifiedwitness</code> (plumb#8). After the script check it counts the bytes of witness items that no verified signature check used, past 42 an input, as data. {uw_line()}</p>
<p>Plumb 13 fixes <a href="https://bitcoincore.org/en/2026/11/20/disclose-orphan-inv-stall/">CVE-2026-117348</a>, a node stall through duplicate orphan announcements, with bitcoin/bitcoin#35878 as Knots carries it. No filter or default changes. {p13_line()}</p>
<p>Plumb 14 is built on Knots 29.5.1 and carries its consensus rules. No filter or default changes. {p14_line()}</p>
<p>Knots 29.5.1 takes in knots#470, which Plumb has carried since plumb9: a key in a witness script counts as proven only when a signature in the spend verified against it, so a signature check that never runs proves nothing. The Knots column counts those keys too now. {k2951_line()}</p>
<p>Plumb 15 fixes a bug that Plumb 12, 13 and 14 have: they treat a verified signature as a proven key when a witness script pushes one the size of a key, so its bytes go uncounted. Plumb 15 credits keys only, as Knots does. No filter or default changes. {p15_line()}</p>
<p>Plumb 16 carries knots#525: the BPUB rule, <code>-rejectbpub</code>, reads BPUB multisigs anywhere in a witness script, not only in a script that is one multisig and nothing else. Knots 29.5.1 does not have it, so the Knots column counts BPUB files as Knots 29.5.1 does. No default changes. {p16_line()}</p>
<p>Plumb 17 adds two rules. <code>-rejectfakeoutputs</code> (knots#389) now also counts 105 or more P2WSH or P2SH outputs of 900 sat or less each, paid to different scripts, as data, which is how BPUB files are funded. A transaction Plumb refuses for them is sewage, like any other it refuses for data, but cesspool counts no payload in those outputs: the transaction that reveals the file spends them, and its data is counted there. <code>-rejectunprovenkeys</code>, a filter of Plumb&#39;s own, adds up the multisig keys each input&#39;s script leaves unproven past 7 and counts those past 16 in a transaction as data. {p17_line()}</p>
<p>Plumb 18 narrows <code>-rejectfakeoutputs</code> in two places. A transaction laid out as a Lightning commitment, one input with nLockTime&#39;s top byte 0x20 and that input&#39;s nSequence&#39;s top byte 0x80, gets only the check that a taproot key is on the curve and the {RUN_MAX_VALUE}-sat run: a Lightning node has to get its commitment mined before its HTLCs time out, whatever its channel holds, and a channel can hold hundreds of small HTLCs. And the byte tells, one byte value eight times in a hash or key or a run of six identical bytes, judge only outputs of 1,000 sat or less. They judge a hash by how it looks, so they stay off outputs that carry real value. A data output is burned, so a carrier pays it as little as relay allows. {p18_line()}</p>
<p>One kind stays sewage on purpose. A <a href="/guide/#liquid-emergency">Liquid-layout emergency spend</a> ({n(tn("liquid-emergency"))}) is very likely Liquid's own recovery, but every Liquid deposit tweaks the federation keys, so the layout cannot prove that the keys Plumb counts are real, and anyone could copy it.</p>
<p>Protocols with defenders that do not pass have their case in the <a href="/guide/">field guide</a>, next to the reason they fail: inscriptions, Runes, JSON token messages, Stamps, Counterparty, Omni, BIP47 notifications, swap memos, and the tags Babylon, Core DAO and Stacks add. Babylon and Core DAO move real bitcoin to ordinary scripts, and that part passes; the tag beside it is a record for another chain.</p>
<h2 id="known">How protocols are recognized</h2>
<p>By exact scripts and tags, never by a guess about the content. A transaction that matches one of these and also carries other data, a runestone beside a Lightning close say, is graded on the data, and its page says which protocol matched. The PowPeg is pinned to its federation's exact script; the others are matched by template or tag, so a match says what the script is, not who holds the coins.</p>
<div class="tw"><table><tr><th>Protocol, matched by</th><th class="r">Since the fork</th><th class="r">Gray</th><th class="r">Sewage</th></tr>{krows}</table></div>
<p class="small muted">Gray and Sewage count the matches the site lists under that grade. A match listed as sewage carried something the bar does not pass, such as a runestone beside it, or wrote bytes and paid nobody; the Liquid-layout emergency spend above is the one exception.</p>
<h2>What we never show</h2>
<p>The payload. No images, no text, no file names. A spam transaction gets its kind, its size and where the bytes sit. Displaying the contents is the service the spammer paid for.</p>
<h2>Who mined it</h2>
<p>Pools are named from the coinbase tag and payout addresses against Kilombino's pools-v2 list, with the same rules as <a href="https://reorg.watch">reorg.watch</a>. {esc(DATUM_NOTE)} Miners and pools can find their own blocks by payout address, pool name or coinbase tag on <a href="/found/">Your Blocks</a>.</p>
<h2>Data</h2><p>One Plumb node's REST interface, checked every 2 seconds. Blocks replaced in a reorg are reprocessed.
The foul and raw-sewage blocks are also an <a href="/feed.xml">Atom feed</a>.</p>
<h2 id="api">API</h2>
<p>For pools and sites that show a block&#39;s grade beside it. Plain JSON, read only:</p>
<ul><li><code>/api/v1/block/&lt;height&gt;.json</code>: one block.</li>
<li><code>/api/v1/blocks/&lt;n&gt;.json</code>: the blocks of one thousand, sorted by height, with <code>from</code> and <code>to</code>. <code>blocks/975.json</code> holds 975000 to 975999. The first is <code>961.json</code>, from {FORK}. Read these to backfill, or to catch up from a height.</li>
<li><code>/api/v1/tip.json</code>: the highest block graded here, as <code>height</code>, <code>hash</code> and <code>grader_version</code>.</li></ul>
<p>A block has <code>height</code>, <code>hash</code>, <code>time</code> (the block&#39;s time), <code>grade</code>, <code>grade_label</code>, <code>sewage_share</code> (the share of the block&#39;s weight that is sewage, to 6 places), <code>sewage_tx</code> and <code>gray_tx</code> (how many sewage and gray water transactions), <code>weight</code>, <code>sewage_by_kind</code> (the weight of the block&#39;s sewage transactions per kind: each key is the kind&#39;s id in the <a href="/guide/">Field Guide</a>, its anchor as in <code>/guide/#runes</code>; a transaction with more than one kind counts under its first, so the values add up to the block&#39;s sewage weight; <code>unknown</code> is a sewage transaction the guide has no name for), <code>size</code>, <code>sewage_size</code> and <code>sewage_size_by_kind</code> (the block, its sewage transactions, and those per kind, in bytes as a node stores them, the bytes behind this site&#39;s megabytes), <code>tx</code> (every transaction, the coinbase too), <code>fees</code> and <code>sewage_fees</code> (in sats), <code>pool</code> (this site&#39;s name for it), <code>datum_miner</code> (true when a DATUM miner built the block through that pool, so this site charges it to the DATUM miners and not to the pool), <code>url</code> (its page here) and <code>grader_version</code>. The grade is <code>pristine</code>, <code>tainted</code>, <code>foul</code> or <code>raw</code>, as under Grades above, and <code>grade_label</code> is the name this site shows for it. A height not graded here gets a 404.</p>
<p>A block near the tip can be replaced by a reorg, so key on the hash. Grades follow Plumb&#39;s rules, and the site can regrade. When <code>grader_version</code> changes, read the blocks files again; it is now <code>{GRADER_VERSION}</code>. If you cache, read them again about once a day as well: <code>pool</code> and <code>datum_miner</code> can change on an old block without a new <code>grader_version</code>.</p>
<p>Please keep under 30 requests a minute, and credit cesspool.lol with a link to the block&#39;s page. <code>/d/</code> is internal to this site and changes without notice.</p>
</div>'''
    return page("/about/", "About", body, nav="about", desc="How cesspool.lol grades blocks.", tip=tip)


def privacy_page(tip):
    body = '''<div class="hero prose"><div class="kicker">Privacy</div><h1>What we keep</h1>
<p class="lede">What this site records when you visit, and how long it keeps it.</p></div>
<div class="prose">
<h2>The server log</h2>
<p>Every request that reaches our server goes into its access log with:</p>
<ul><li>your IP address</li>
<li>the date and time</li>
<li>the address you asked for, including any block height or transaction id in it</li>
<li>the page that linked you here, if your browser sends it</li>
<li>your browser's user agent string</li></ul>
<p>A request that fails can also go into the error log, with your IP address, the address you asked for and the page that linked you there.</p>
<p>The access log is deleted after at most 15 days. The error log is cleared out the same way, but only on days that had errors, so its entries can stay longer. We open the logs only to look into problems with the site. We run no analytics on them, and we do not share or sell them.</p>
<h2>Looking up a transaction, your blocks or an address</h2>
<p>A transaction lookup puts the transaction id in the log next to your IP address. If you would rather not leave that link, look up your own transactions on your own node.</p>
<p>On <a href="/found/">Your Blocks</a>, what you type stays after the # in the page's address, which your browser never sends, unless it is a block height or a transaction id, which opens that page like any other. A pool name or coinbase tag lookup downloads the whole name index, so the log shows only that you opened the page. An address lookup downloads the name index as well, then one of 256 address files, picked by a hash of the address, so the log holds that file's name next to your IP address, not the address. Either way the page then fetches one summary file for each thousand-block range the result falls in, and the log shows those too.</p>
<p>On <a href="/address/">Address Lookup</a>, what you type also stays after the #. The page downloads one of 256 sewage files and one of 256 coinbase payout files, both picked by the same hash of the address, so the log holds those two file names next to your IP address, not the address. Opening a transaction or a block from the result loads that page, and the log shows it like any other.</p>
<h2>Cloudflare</h2>
<p>Requests to cesspool.lol go through Cloudflare first. Cloudflare:</p>
<ul><li>sees your IP address and what you asked for</li>
<li>adds its Web Analytics and bot-detection scripts to every page, but this site's security policy stops both from running in your browser</li>
<li>asks your browser to report requests that fail</li>
<li>can set its own cookies, for example when it checks whether a visitor is a bot</li>
<li>shows us some of what it records in its dashboard, which can include IP addresses</li></ul>
<p><a href="https://www.cloudflare.com/privacypolicy/">Cloudflare's privacy policy</a> covers what it keeps.</p>
<h2>Everything else</h2>
<ul><li>This site sets no cookies, and its own code runs no analytics. It has no accounts or ads.</li>
<li>Every script, font and image comes from cesspool.lol. Nothing loads from other sites.</li>
<li>Some pages check for a new block every 10 seconds while they are on screen, and again when you come back to the tab. Each check is logged like any other request.</li>
<li>What you paste into <a href="/check/">Check Node</a> never leaves your browser.</li>
<li>Your browser keeps two notes for this site: the tab you last picked, and the last block a page reloaded for. Neither is sent to us.</li>
<li>Links to other sites leave this one, and those sites have their own policies. Your browser tells them only that you came from cesspool.lol, not which page.</li></ul>
<h2>Questions</h2>
<p>Open an issue on <a href="https://github.com/jasonsopko/cesspool/issues">the site's GitHub repository</a>, where its source and its nginx configuration also live. If the logging changes, this page changes with it.</p>
<p class="small muted">Updated 21 October 2026.</p>
</div>'''
    return page("/privacy/", "Privacy", body, desc="What cesspool.lol records when you visit, and how long it keeps it.", tip=tip)


def blocks_page(idx, tip):
    hs = sorted(idx, reverse=True)[:288]
    rows = "".join(f'<tr><td><a href="/block/{h}/">{h}</a></td><td>{tm(idx[h]["t"])}</td><td>{pool_link(who(idx[h]))}</td>'
                   f'<td>{stamp(idx[h]["grade"], True)}</td><td class="r num">{pct(idx[h]["share"]) if idx[h]["sn"] else ""}</td>'
                   f'<td class="r num">{n(idx[h]["sn"]) if idx[h]["sn"] else ""}</td><td class="r num">{n(idx[h]["gn"])}</td><td class="r num">{n(idx[h]["ntx"])}</td></tr>' for h in hs)
    body = f'''<div class="hero"><div class="kicker">Blocks</div><h1>The last two days of samples</h1>
<p class="lede">Every block has a page. Use the box at the top to jump to any height since {FORK}, or <a href="/found/">find the blocks you mined</a> by payout address, pool name or coinbase tag.</p></div>
{jar_strip(idx[h] for h in hs[:16])}
<div class="tw"><table><tr><th>Block</th><th>Time</th><th>Pool</th><th>Grade</th><th class="r">Sewage</th><th class="r">Sewage txs</th><th class="r">Gray</th><th class="r">Txs</th></tr>{rows}</table></div>'''
    return page("/blocks/", "Blocks", body, nav="blocks", desc="Every Bitcoin block graded for spam.", tip=tip)


def chain_data(idx):
    """Every block since the fork, in height order, for the home page's chart: the first height and the steps
    between heights, the first time and the steps between times, the grade as one letter (p, t, f, r), the sewage
    share and the fill as pct() shows them, in tenths of a percent (0 for "0%", -1 for "<0.1%"), and for each
    block an entry in a list of [who(), short_who()] pairs: the name the Hall of Shame counts it under, and
    the one its caption shows."""
    hs = sorted(idx)
    pairs, at = [], {}

    def tenths(x):
        shown = pct(x)
        return 0 if shown == "0%" else -1 if shown == "<0.1%" else round(float(shown[:-1]) * 10)

    out = {"v": 1, "lo": hs[0], "dh": [], "t0": idx[hs[0]]["t"], "dt": [], "g": "", "s": [], "f": [], "p": [], "pools": pairs}
    g, prev_h, prev_t = [], hs[0], idx[hs[0]]["t"]
    for h in hs:
        b = idx[h]
        out["dh"].append(h - prev_h)
        out["dt"].append(b["t"] - prev_t)
        prev_h, prev_t = h, b["t"]
        g.append({"pristine": "p", "tainted": "t", "foul": "f", "raw": "r"}[b["grade"]])
        out["s"].append(tenths(b["share"]))
        out["f"].append(tenths((b.get("w") or 0) / BLOCK_MAX_W))   # as cube_link() shows it
        key = (who(b), short_who(b))
        if key not in at:
            at[key] = len(pairs)
            pairs.append(list(key))
        out["p"].append(at[key])
    out["g"] = "".join(g)
    return out


CHAIN_COL = 144   # blocks to a column in the home page's chart, passed to glass.js in data-col


def chain_section(idx, tip):
    counts = collections.Counter(b["grade"] for b in idx.values())
    key = "".join(f'<span><i class="k-{k}"></i>{label} <span class="num">{n(counts[k])}</span></span>' for k, label, _ in GRADES)
    return f'''<section class="chainsec" hidden><h3>All {n(len(idx))} blocks</h3>
<p class="muted chainlede">One cell for each block from {FORK} to {tip["h"]}, {CHAIN_COL} to a column, oldest at the left.
Blocks came much faster in the weeks after the fork, so September is wide. Settled, each column sorts its blocks by grade with the sewage on top,
the way it floats in a jar; in the order mined, a column fills from the bottom up. Point at a cell to see its block; the other blocks under the same name light up.</p>
<div class="chainmode" role="group" aria-label="How the blocks in each column are ordered"><button type="button" data-mode="1" class="on" aria-pressed="true">Settled by grade</button><button type="button" data-mode="0" aria-pressed="false">In the order mined</button></div>
<div class="chainbox" data-src="/d/chain.json?h={tip["h"]}" data-tip="{tip["h"]}" data-col="{CHAIN_COL}"><canvas class="chain" role="img" aria-label="Every block since the fork as a cell colored by its grade. The count of each grade is under the chart."></canvas><div class="ctip" hidden></div></div>
<div class="legend chainkey">{key}</div></section>'''


FLOW_STEP = 6 * 3600   # a point of the home page's waterline every 6 hours


def flow(idx):
    """The home page's waterline: at every FLOW_STEP since the fork, and at the tip, the bytes of all blocks and of the
    sewage transactions in them over the 24 hours up to it, in tenths of a megabyte. In the first day, when there are
    fewer hours than that, what there is counts for a day at that rate. Returns the first time, the last, the points."""
    bs = sorted((b["t"], b["sz"], b["ssz"]) for b in idx.values())
    ts, t0, t1 = [b[0] for b in bs], bs[0][0], bs[-1][0]
    at = list(range(t0 + FLOW_STEP, t1, FLOW_STEP)) + [t1]
    pts = []
    for t in at:
        w = bs[bisect.bisect_right(ts, t - 86400):bisect.bisect_right(ts, t)]
        k = 86400 / min(86400, max(FLOW_STEP, t - t0)) / 1e5
        pts.append((round(sum(b[1] for b in w) * k), round(sum(b[2] for b in w) * k)))
    return at, pts


def waterline(idx):
    """The surface of the pool: flow() as an area on the page's own water, the sewage floating on it to the same
    scale. site.css gives a megabyte its height (--k); the first days run off the top."""
    at, pts = flow(idx)
    if len(at) < 2:   # a new copy with a few hours of blocks has no line to draw yet
        return ""
    top = max(p[0] for p in pts) / 10
    span = at[-1] - at[0]
    x = [1000 * (t - at[0]) / span for t in at]
    up = "L".join(f"{a:.1f} {top - p[0] / 10:.1f}" for a, p in zip(x, pts))
    mid = [f"{a:.1f} {top - (p[0] - p[1]) / 10:.1f}" for a, p in zip(x, pts)]
    peak = max(range(len(pts)), key=lambda i: pts[i][1])
    months, d = [], datetime.datetime.fromtimestamp(at[0], datetime.timezone.utc)
    m = next_month(d.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    while m.timestamp() < at[-1]:
        px = 100 * (m.timestamp() - at[0]) / span
        if 7 < px < 93:
            months.append(f'<span style="left:{px:.2f}%">{m:%b}</span>')
        m = next_month(m)
    when = datetime.datetime.fromtimestamp(at[peak], datetime.timezone.utc)
    svg = (f'<svg viewBox="0 0 1000 {top:.1f}" preserveAspectRatio="none" style="--top:{top:.1f}" role="img" aria-label="Megabytes of blocks and of sewage mined a day since the fork">'
           f'<defs><linearGradient id="wl" x1="0" x2="0" gradientUnits="userSpaceOnUse" y1="{top - 60:.1f}" y2="{top:.1f}"><stop class="s1"/><stop class="s2" offset="1"/></linearGradient></defs>'
           f'<path class="clean" d="M0 {top:.1f}L{"L".join(mid)}L1000 {top:.1f}Z"/><path class="scum" d="M{up}L{"L".join(reversed(mid))}Z"/></svg>')
    data = " ".join(f"{a},{b}" for a, b in pts)
    return (f'<div class="surf" data-flow="{data}" data-t0="{at[0]}" data-t1="{at[-1]}" data-step="{FLOW_STEP}">{svg}<canvas aria-hidden="true"></canvas>'
            f'<div class="flood" style="left:{x[peak] / 10:.2f}%;--v:{pts[peak][0] / 10:.1f}"><b>{pts[peak][1] / 10:.1f} MB</b> of sewage<br>{when:%b} {when.day}</div>'
            f'<div class="cross" hidden></div><div class="ctip" hidden></div></div>'
            f'<div class="months"><span class="a">The fork</span>{"".join(months)}<span class="z">Now</span></div>')


def tube_rack(blocks):
    """One tube for each block of the last 24 hours, oldest first, filled as the jars are."""
    out = []
    for b in sorted(blocks, key=lambda b: b["h"]):
        f = min(1.0, (b.get("w") or 0) / BLOCK_MAX_W)
        label, cls = GRADE[b["grade"]]
        words = f'Block {b["h"]}, {short_who(b)}: {label.lower()}{", " + pct(b["share"]) + " sewage" if b["sn"] else ""}, {pct(f)} full'
        out.append(f'<a class="{cls}" href="/block/{b["h"]}/" title="{esc(words)}" aria-label="{esc(words)}" style="--f:{100 * f:.1f};--s:{100 * min(f, (b.get("sw") or 0) / BLOCK_MAX_W):.1f}"></a>')
    return f'<div class="rack" style="--n:{len(out)}">{"".join(out)}</div>'


def tiles_row(t, before=None, label=""):
    """The five figures of a window, as the Hall of Shame counts them."""
    return f"""<div class="tiles"><div class="tile"><div class="v g-raw">{pct(t["share"], 2)}</div><div class="l">of block space taken by sewage, <b>by weight</b></div></div>
{volume_tile(t, before, label)}
<div class="tile"><div class="v">{n(t["sn"])}</div><div class="l">sewage transactions mined</div></div>
<div class="tile"><div class="v">{btc(t["sf"])}</div><div class="l">BTC paid to miners to carry it</div></div>
<div class="tile"><div class="v">{n(t["clean"])} <span class="of">/ {n(t["blocks"])}</span></div><div class="l">pristine blocks</div><div class="s">{n(t["nodata"])} with not one byte of data</div></div></div>
{TWO_SHARES}"""


def index_page(idx, tip, sample=None, strip=None):
    """The home page is the pool: the waterline at the top, then down through the last day, the week and everything
    since the fork, each layer's water mixed with as much sludge as its window's sewage share, to the floor."""
    hs = sorted(idx, reverse=True)
    latest = [idx[h] for h in hs[:HOME_JARS]]
    d1 = window_blocks(idx, 86400)
    t1, t7, tall = totals(d1), totals(window_blocks(idx, 7 * 86400)), totals(window_blocks(idx, None))
    tj = totals(latest)
    _, ps7, ranked7, honor7, _ = shame_tables(idx, "7d", 7 * 86400, 10)
    pod = []
    for i, p in enumerate(ranked7[:3]):
        pod.append(f"""<div class="panel">{outfall(p["share"])}<div class="place">{["Worst", "Second", "Third"][i]}</div><div class="name">{pool_link(p["pool"])}</div>
<div class="big g-raw">{pct(p["share"])}</div><div class="small muted">of its block space went to sewage, {n(p["sn"])} transactions.</div></div>""")
    wk = sorted([b for b in window_blocks(idx, 7 * 86400) if b["sn"]], key=lambda b: -b["sd"])
    dump = ""
    if wk:
        b = wk[0]
        dump = f"""<div class="ticket"><a class="cube" href="/block/{b["h"]}/" aria-label="Block {b["h"]}">{cube(b)}</a>
<div><h3>Biggest dump this week</h3><p class="no">Block {b["h"]}</p><p>{by_html(b)[0].upper() + by_html(b)[1:]}. {pct(b["share"])} of the block is sewage: {n(b["sn"])} transactions, {size(b["sd"])} of payload{", mostly " + esc(info(b["top"][1])["name"]) if b["top"] else ""}.</p>
<p><a class="btn ghost" href="/block/{b["h"]}/">Dissect it</a></p></div>{stamp(b["grade"])}</div>"""
    honor = "".join(f"<li>{pool_link(p['pool'])} <span>{plural(p['blocks'], 'block')}</span></li>" for p in honor7[:8])
    tb = latest[0]
    # The sample is the glass jar the build drew for it (sample_jar), or the SVG jar when there is none.
    tline = (f'{pct(tb["share"])} sewage, {n(tb["sn"])} transaction{"s" if tb["sn"] != 1 else ""}.' if tb["sn"]
             else ("Not one byte of data." if not tb["gn"] else f'No sewage. {n(tb["gn"])} small note{"s" if tb["gn"] != 1 else ""}.'))
    pr, kr = (tall["psw"] / tall["sw"], tall["ksw"] / tall["sw"]) if tall["sw"] else (0, 0)
    body = f"""<section class="sky" id="now">{waterline(idx)}<div class="wrap"><div class="say">
<h1><span>Clean blocks carry payments.</span> <span>The rest is <span class="vessel" style="--s:{tall["share"]:.4f}" title="Filled to {pct(tall["share"], 2)}, the share of all block space since the fork that went to it">sewage</span>.</span></h1>
<p class="lede">Every block since the fork, every <a href="/tx/">transaction</a>, tested with the policy code a Plumb node runs. See what got mined, who mined it, and which filter would have kept it out.</p>
<form class="jump big" role="search"><input placeholder="Height, txid, address or name" aria-label="Go to a block height or a transaction id, look up an address, or find the blocks of a pool or coinbase tag"><button>Look it up</button></form></div>
<a class="dip" href="/block/{tb["h"]}/">{sample or f'<div class="bigcube">{cube(tb)}</div>'}
<div class="slip"><b>Block {tb["h"]}</b><span>{esc(short_who(tb))}</span><span>{tm(tb["t"])}</span>{stamp(tb["grade"])}<span>{tline}</span></div></a></div></section>
<section class="layer l1" style="--m:{tj["share"]:.4f}"><div class="wrap">
<p class="key">The waterline is the megabytes of blocks mined in a day, from the fork to now. The brown floating on it is the sewage, to the same scale. <a href="/monthly/">Month by month and week by week</a></p>
<h2>The {HOME_JARS - 1} blocks before {tb["h"]}</h2>{jar_strip(latest[1:], strip)}</div></section>
<section class="layer l2" id="day" style="--m:{t1["share"]:.4f}"><div class="wrap"><h2>The last 24 hours</h2>
{tiles_row(t1)}
{tube_rack(d1)}<p class="small muted">One tube for each of the {n(t1["blocks"])} blocks, oldest at the left, as full as its block. The line on top takes the grade&#39;s color.</p></div></section>
<section class="layer l3" id="week" style="--m:{t7["share"]:.4f}"><div class="wrap"><h2>The last 7 days, by who mined it</h2>
<p class="lede">Every pool hears transactions from the same network. What it puts in its blocks is its own choice.</p>
{watershed.section(list(ps7.values()), esc, pct, lambda name: f"/pool/{miner.slug(name)}/", plural)}
<h3 class="after">The worst three</h3><p class="lede">Each pipe pours a pool&#39;s block space for the week. The brown in the stream is the share that was sewage.</p>
<div class="podium">{"".join(pod) or '<div class="panel">Nobody qualified this week.</div>'}</div>
<p><a class="btn ghost" href="/shame/">Open the Hall of Shame</a></p>
<div class="grid2 lead">{dump}<div class="roll"><h3>Clean water roll</h3>{f"<ul>{honor}</ul>" if honor else "<p>Nobody with ten or more blocks went the whole week without sewage.</p>"}
<p class="small muted">Ten or more blocks this week and not one sewage transaction.</p></div></div></div></section>
<section class="layer l4" id="fork" style="--m:{tall["share"]:.4f}"><div class="wrap"><h2>Everything since the fork</h2>
{tiles_row(tall)}
{chain_section(idx, tip)}
<div class="sieve"><h3>How much of that a node refuses at its defaults</h3>
<div><span>{PLUMB_NAME}</span><i><b class="p" style="width:{100 * pr:.2f}%"></b></i><strong>{pct(pr)}</strong></div>
<div><span>{KNOTS_NAME}</span><i><b style="width:{100 * kr:.2f}%"></b></i><strong>{pct(kr)}</strong></div>
<p class="small muted">Shares of the weight of all sewage mined, which carried {size(tall["sd"])} of payload. <a href="/guide/">What it is and what refuses it</a></p></div></div></section>
<section class="floor" id="floor">{plumb_cta()}</section>
<nav class="depth" aria-label="Depth"><a href="#now">Now</a><a href="#day">24 hours</a><a href="#week">7 days</a><a href="#fork">The fork</a><a href="#floor">The floor</a><i></i></nav>"""
    return page("/", "", body, desc="Every Bitcoin block tested for spam: what got mined, who mined it, and which filter would have kept it out.", og="/og/site.png", tip=tip,
                scripts=("glass.js", "pool.js"), wide=True)


def feed(idx):
    """Atom feed of the latest foul and raw-sewage blocks."""
    bad = [idx[h] for h in sorted(idx, reverse=True) if idx[h]["grade"] in ("foul", "raw")][:50]
    def iso(t):
        return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = "".join(f'''<entry><title>Block {b["h"]}, {esc(short_who(b))}: {GRADE[b["grade"]][0].lower()}, {pct(b["share"])} spam</title>
<link href="{SITE}/block/{b["h"]}/"/><id>{SITE}/block/{b["h"]}/</id><updated>{iso(b["t"])}</updated>
<summary>{plural(b["sn"], "spam transaction")}, {size(b["sd"])} of payload, {btc(b["sf"])} BTC in fees{", mined through " if who(b) != b["pool"] else " to "}{esc(b["pool"])}.</summary></entry>''' for b in bad)
    upd = iso(bad[0]["t"]) if bad else iso(time.time())
    return (f'''<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>cesspool.lol: foul and raw-sewage blocks</title>
<link href="{SITE}/"/><link rel="self" href="{SITE}/feed.xml"/><id>{SITE}/feed.xml</id><updated>{upd}</updated>{entries}</feed>
''')


# ---------------------------------------------------------------- share images

def og_svg(kind, **k):
    """1200x630 share card."""
    bg, fg, mut = "#0a1316", "#e4edee", "#8ea4a9"
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630">'
            f'<rect width="1200" height="630" fill="{bg}"/>'
            f'<text x="70" y="92" font-family="IBM Plex Mono" font-weight="600" font-size="34" fill="{fg}">cesspool<tspan fill="{mut}">.lol</tspan></text>')
    if kind == "block":
        b = k["b"]
        label, _ = GRADE[b["grade"]]
        color = {"pristine": "#8fe6ff", "tainted": "#b5a165", "foul": "#c19243", "raw": "#b98a3c"}[b["grade"]]
        cube_svg = cube(b).replace('<svg viewBox="0 0 128 132" role="img">', '<svg x="820" y="150" width="300" height="310" viewBox="0 0 128 132">')
        cube_svg = cube_svg.replace("var(--panel2)", "#172a30").replace("var(--panel)", "#122126").replace("var(--line)", "#233a41").replace("var(--faint)", "#5d757b")
        return (head + f'<text x="70" y="210" font-family="IBM Plex Sans" font-weight="650" font-size="84" fill="{fg}">Block {b["h"]}</text>'
                f'<text x="70" y="268" font-family="IBM Plex Sans" font-size="{36 if len(by_text(b)) <= 40 else 28}" fill="{mut}">{esc(by_text(b)[:52])}</text>'
                f'<g transform="rotate(-3 300 380)"><rect x="70" y="330" width="{60 + 34 * len(label)}" height="86" fill="none" stroke="{color}" stroke-width="6"/>'
                f'<text x="100" y="391" font-family="IBM Plex Mono" font-weight="700" font-size="48" letter-spacing="6" fill="{color}">{label.upper()}</text></g>'
                f'<text x="70" y="500" font-family="IBM Plex Sans" font-size="38" fill="{fg}">{esc(pct(b["share"]))} of the block is spam: {n(b["sn"])} transaction{"s" if b["sn"] != 1 else ""}</text>'
                f'<text x="70" y="560" font-family="IBM Plex Sans" font-size="28" fill="{mut}">{size(b["sd"])} of payload. Fees taken: {btc(b["sf"])} BTC.</text>'
                + cube_svg + "</svg>")
    if kind == "pool":
        p, L = k["p"], k["L"]
        color = {"A": "#8fe6ff", "B": "#3aa8d8", "C": "#b5a165", "D": "#c19243", "F": "#e0533b"}[L]
        if p["pool"].startswith(miner.DATUM_PREFIX):
            base = p["pool"][len(miner.DATUM_PREFIX):]
            name = (f'<text x="70" y="180" font-family="IBM Plex Sans" font-weight="650" font-size="46" fill="{mut}">DATUM miners via</text>'
                    f'<text x="70" y="246" font-family="IBM Plex Sans" font-weight="650" font-size="{62 if len(base) <= 15 else 44}" fill="{fg}">{esc(base[:24])}</text>')
        else:
            name = f'<text x="70" y="230" font-family="IBM Plex Sans" font-weight="650" font-size="78" fill="{fg}">{esc(p["pool"][:22])}</text>'
        return (head + name +
                f'<text x="70" y="296" font-family="IBM Plex Sans" font-size="34" fill="{mut}">Spam inspection report, {"last 30 days" if k["recent"] else "since the fork"}</text>'
                f'<text x="70" y="400" font-family="IBM Plex Mono" font-weight="600" font-size="64" fill="{fg}">{esc(pct(p["share"], 2))}</text>'
                f'<text x="70" y="450" font-family="IBM Plex Sans" font-size="32" fill="{mut}">of its block space is spam</text>'
                f'<text x="70" y="540" font-family="IBM Plex Sans" font-size="32" fill="{fg}">{n(p["sn"])} spam transactions, {btc(p["sf"])} BTC in fees {"paid" if p["pool"].startswith(miner.DATUM_PREFIX) else "taken"}</text>'
                f'<g transform="rotate(-4 960 320)"><rect x="840" y="200" width="240" height="240" rx="18" fill="none" stroke="{color}" stroke-width="12"/>'
                f'<text x="960" y="385" text-anchor="middle" font-family="IBM Plex Mono" font-weight="700" font-size="190" fill="{color}">{L}</text></g></svg>')
    if kind == "site":
        cubes = ""
        for i, g in enumerate(["pristine", "tainted", "foul", "raw"]):
            fake = {"grade": g, "sn": 0 if g == "pristine" else 1, "gw": 0, "w": 560_000,   # 70% of BLOCK_MAX_W
                    "sw": round(560_000 * {"tainted": .005, "foul": .05, "raw": .30}.get(g, 0))}
            c = cube(fake).replace('<svg viewBox="0 0 128 132" role="img">', f'<svg x="{70 + i * 287}" y="330" width="190" height="196" viewBox="0 0 128 132">')
            c = c.replace("var(--panel2)", "#172a30").replace("var(--panel)", "#122126").replace("var(--line)", "#233a41").replace("var(--faint)", "#5d757b")
            cubes += c
        return (head + f'<text x="70" y="200" font-family="IBM Plex Sans" font-weight="650" font-size="62" fill="{fg}">Clean blocks carry payments.</text>'
                f'<text x="70" y="275" font-family="IBM Plex Sans" font-weight="650" font-size="62" fill="#b98a3c">The rest is sewage.</text>' + cubes +
                f'<text x="70" y="590" font-family="IBM Plex Sans" font-size="28" fill="{mut}">Every Bitcoin block tested for spam, and who mined it.</text></svg>')
    if kind == "shame":
        rows = ""
        for i, p in enumerate(k["ranked"][:5]):
            y = 250 + i * 70
            rows += (f'<text x="70" y="{y}" font-family="IBM Plex Mono" font-size="34" fill="{mut}">{i + 1}</text>'
                     f'<text x="130" y="{y}" font-family="IBM Plex Sans" font-weight="600" font-size="40" fill="{fg}">{esc(p["pool"][:34])}</text>'
                     f'<text x="1130" y="{y}" text-anchor="end" font-family="IBM Plex Mono" font-weight="600" font-size="40" fill="#b98a3c">{esc(pct(p["share"], 2))}</text>')
        return (head + f'<text x="70" y="175" font-family="IBM Plex Sans" font-weight="650" font-size="56" fill="{fg}">Hall of Shame, last 7 days</text>' + rows + "</svg>")
    raise ValueError(kind)


_og_drawn = None


def render_png(svg, path):
    """Draw a share card, unless this same SVG already drew the PNG at path."""
    global _og_drawn
    if _og_drawn is None:
        try:
            with open(OG_DRAWN) as f:
                _og_drawn = json.load(f)
        except (OSError, ValueError):
            _og_drawn = {}
    key = hashlib.sha256(svg.encode()).hexdigest()
    if _og_drawn.get(path) == key and os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = subprocess.run(["rsvg-convert", "-w", "1200", "-h", "630", "-o", path + ".tmp"], input=svg.encode(), capture_output=True)
    if r.returncode == 0:
        os.replace(path + ".tmp", path)
        _og_drawn[path] = key


def save_og_drawn():
    if _og_drawn is None:
        return
    with open(OG_DRAWN + ".tmp", "w") as f:
        json.dump(_og_drawn, f)
    os.replace(OG_DRAWN + ".tmp", OG_DRAWN)


# ---------------------------------------------------------------- build

JAR_V = "1"     # the glass jar's drawing (cesspool/jarimg.py); a new number draws every jar again under new names
JAR_KEEP = 24   # drawn jars kept in jar/, highest block first: hours of blocks, for pages still in a cache


def sample_jar(out, b):
    """The latest sample as a glass jar drawn here, with no WebGL in the reader's browser: jar/H-K-dark.png and
    jar/H-K-light.png for block H, drawn once each by cesspool/jarimg.py at twice the 400 x 360 they show at, and
    the markup that shows the one for the reader's theme. K is a hash of everything the drawing takes, so a block
    that changes at its height (a reorg, or a new grade and so a new lid) gets new files, and a name never stands
    for two drawings in a cache. Jars past the JAR_KEEP highest blocks go. None if the jar cannot be drawn: the
    home page then has the SVG jar, as before."""
    fill = min(1.0, (b.get("w") or 0) / BLOCK_MAX_W)    # as cube() fills it
    sew = min(fill, (b.get("sw") or 0) / BLOCK_MAX_W)
    args = (fill, sew, LIQUID["pristine"][0], SLUDGE, LIQUID[b["grade"]][1])
    key = hashlib.sha256(json.dumps([JAR_V, b["h"], *args]).encode()).hexdigest()[:12]
    rel = {theme: f"jar/{b['h']}-{key}-{theme}.png" for theme in ("dark", "light")}
    try:
        from . import jarimg
        os.makedirs(f"{out}/jar", exist_ok=True)
        for theme, r in rel.items():
            path = f"{out}/{r}"
            if not os.path.exists(path):
                W, H, px = jarimg.render(*args, theme, b["h"])
                with open(path + ".tmp", "wb") as f:
                    f.write(jarimg.png(W, H, px))
                os.replace(path + ".tmp", path)
        drawn = collections.defaultdict(list)
        for name in os.listdir(f"{out}/jar"):
            m = re.fullmatch(r"(\d+)-([0-9a-f]{12})-(dark|light)\.png", name)
            if m:
                drawn[(int(m[1]), m[2])].append(name)
            elif name.endswith(".png.tmp"):
                os.remove(f"{out}/jar/{name}")    # left by a build that stopped while it wrote; builds take the lock
        for k in sorted(drawn, reverse=True)[JAR_KEEP:]:
            if k != (b["h"], key):
                for name in drawn[k]:
                    os.remove(f"{out}/jar/{name}")
    except Exception:
        traceback.print_exc()
        return None
    return (f'<div class="bigcube jarimg"><picture><source srcset="/{rel["light"]}" media="(prefers-color-scheme: light)">'
            f'<img src="/{rel["dark"]}" width="400" height="360" alt=""></picture></div>')


HOME_JARS = 14   # jars on the home page: the latest sample, and the strip under it
# The strip's glass jars: the 400 x 360 canvas jarimg draws at STRIP_SCALE pixels to its CSS pixel, which makes the jar
# 112.5 CSS pixels wide in a PNG of twice the pixels, as the SVG jar is 112; of it only STRIP_BOX, (x, y, w, h) in
# pixels, 172 x 136 CSS pixels: the jar and the glow beside it, with the jar where the SVG jar is in its 128 x 132.
STRIP_SCALE, STRIP_BOX = 0.95, (18, 50, 344, 272)
STRIP_GROUND = {"dark": "#0e4354", "light": "#ade0ec"}   # site.css's --w1, the water behind the strip
STRIP_KEEP = 40   # strip jars kept in jar/strip/, highest block first: the 13 shown and hours more, as JAR_KEEP


def strip_jars(out, blocks):
    """The home page strip's jars as glass jars drawn here, as sample_jar draws the latest sample: for each block H
    jar/strip/H-K-dark.png and jar/strip/H-K-light.png, K a hash of what the drawing takes, and one empty jar,
    jar/strip/empty-K-*.png, that each full jar rises in over on load (site.css). Jars past the STRIP_KEEP highest
    blocks go, and an empty jar under an old name. A {height: markup} for jar_strip, or None if a jar cannot be
    drawn: the strip then has its SVG jars, as before."""
    view = [JAR_V, STRIP_SCALE, STRIP_BOX, STRIP_GROUND]
    jobs = {}    # file: the drawing's arguments

    def name(prefix, h, args):
        key = hashlib.sha256(json.dumps(view + [h, *args]).encode()).hexdigest()[:12]
        rel = {theme: f"jar/strip/{prefix}-{key}-{theme}.png" for theme in ("dark", "light")}
        for theme, r in rel.items():
            jobs[r] = (args, theme, h or 0)
        return key, rel

    def pic(rel, cls):
        return (f'<picture class="{cls}"><source srcset="/{rel["light"]}" media="(prefers-color-scheme: light)">'
                f'<img src="/{rel["dark"]}" width="172" height="136" alt=""></picture>')
    try:
        ekey, empty = name("empty", None, (0.0, 0.0, LIQUID["pristine"][0], SLUDGE, LIQUID["pristine"][1]))
        marks, keep = {}, set()
        for b in blocks:
            fill = min(1.0, (b.get("w") or 0) / BLOCK_MAX_W)    # as cube() fills it
            sew = min(fill, (b.get("sw") or 0) / BLOCK_MAX_W)
            key, rel = name(str(b["h"]), b["h"], (fill, sew, LIQUID["pristine"][0], SLUDGE, LIQUID[b["grade"]][1]))
            keep.add((str(b["h"]), key))
            # Where the full jar's rise stops (site.css), the lowest point of its line in CSS pixels from the image's
            # top: 3 past the liquid surface's back corner, and no lower than 57, past the floor's shadow, the one
            # other part that differs from the empty jar (up to about 63 for a jar nearly empty). In this view the
            # jar's front edge runs from 129.5 at the bottom to 59.7 at the top, and a level surface's back corner
            # is 53.9 above its front one. Above the line the two images are the same.
            y = min(129.5 - 69.8 * min(fill, 0.998) - 53.9, 60) - 3
            marks[b["h"]] = f'<span class="jarimg" style="--y:{y:.1f}px">{pic(empty, "e")}{pic(rel, "f")}</span>'
        from . import jarimg
        os.makedirs(f"{out}/jar/strip", exist_ok=True)
        for r, (args, theme, h) in jobs.items():
            path = f"{out}/{r}"
            if not os.path.exists(path):
                W, H, px = jarimg.render(*args, theme, h, scale=STRIP_SCALE, ground=STRIP_GROUND[theme],
                                         box=STRIP_BOX)
                with open(path + ".tmp", "wb") as f:
                    f.write(jarimg.png(W, H, px))
                os.replace(path + ".tmp", path)
        drawn = collections.defaultdict(list)
        for name_ in os.listdir(f"{out}/jar/strip"):
            m = re.fullmatch(r"(\d+|empty)-([0-9a-f]{12})-(dark|light)\.png", name_)
            if m:
                drawn[(m[1], m[2])].append(name_)
            elif name_.endswith(".png.tmp"):
                os.remove(f"{out}/jar/strip/{name_}")    # left by a build that stopped while it wrote
        full = sorted((k for k in drawn if k[0] != "empty"), key=lambda k: (int(k[0]), k[1]), reverse=True)
        for k in full[STRIP_KEEP:] + [k for k in drawn if k[0] == "empty" and k[1] != ekey]:
            if k not in keep:
                for name_ in drawn[k]:
                    os.remove(f"{out}/jar/strip/{name_}")
    except Exception:
        traceback.print_exc()
        return None
    return marks


def copy_static(out):
    sdir = os.path.join(out, "static")
    os.makedirs(f"{sdir}/fonts", exist_ok=True)
    for name in ("site.css", "site.js", "glass.js", "pool.js", "archivo.woff2", "Archivo-OFL.txt", "check.js", "favicon.svg", "beh-discord.png", "plumb-emblem.svg"):
        shutil.copy2(os.path.join(SRC, "static", name), f"{sdir}/{name}")
    fonts = os.path.expanduser("~/.local/share/fonts/plumb")
    for name in ("IBMPlexSans.ttf", "IBMPlexMono-Regular.ttf", "IBMPlexMono-Medium.ttf"):
        if not os.path.exists(f"{sdir}/fonts/{name}"):
            shutil.copy2(f"{fonts}/{name}", f"{sdir}/fonts/{name}")


def build(out, heights=None, all_blocks=False, og=True, pages=False):
    """Render the summary pages, and block pages for `heights` (or all). `pages` renders every block page
    again without republishing the transaction data, as after a change to the block page alone."""
    # A --watch run can build more than once, so nothing read for the last build carries over.
    for cached in (named_by_payout, pool_addresses, miner.survey_kinds):
        cached.cache_clear()
    global _og_drawn
    _og_drawn = None   # read og.json again, so deleting it counts from the next build
    idx, changed = load_index()
    if not idx:
        return
    hs = sorted(idx)
    tip = idx[hs[-1]]
    copy_static(out)
    todo = set(hs) if all_blocks or pages else set(heights or []) | set(changed)
    if not all_blocks:
        # A run that died partway leaves blocks with no page; the next run that renders catches them up.
        todo |= {h for h in hs if not os.path.exists(f"{out}/block/{h}/index.html")}
    # Transaction data goes up before the pages that link to it.
    unpublished = set()
    if not all_blocks:
        # Records a run wrote but never published, for example one that died partway.
        have = set(os.listdir(f"{out}/d/b")) if os.path.isdir(f"{out}/d/b") else set()
        unpublished = {int(n[:-5]) for n in os.listdir(TXD) if n.endswith(".json") and n + ".gz" not in have}
    publish = set(heights or []) | set(changed) | unpublished
    if all_blocks or len(unpublished) > 500:
        # Every block, or too many to index in memory: rebuild the index through temporary files, then
        # write each file. Index first, as in publish_txd: a missing file gets published again, a missing entry would not.
        rebuild_tx_index(out, hs)
        for h in hs:
            if (all_blocks or h in publish) and os.path.exists(f"{TXD}/{h}.json"):
                with open(f"{TXD}/{h}.json") as f:
                    write_gz(f"{out}/d/b/{h}.json.gz", json.load(f))
    else:
        publish_txd(out, sorted(publish))
    # The Your Blocks indexes and page go up before the block pages and header boxes that lead to them.
    fstate = found.publish(out, idx, pool_addresses(), {k: label for k, label, _ in GRADES},
                           [[below, L, LETTER_TEXT[L]] for below, L in LETTER_STEPS] + [[None, "F", LETTER_TEXT["F"]]])
    write(out, "found/index.html", found_page(tip))
    # neighbors' prev/next links
    pos = {h: i for i, h in enumerate(hs)}
    for h in list(todo):
        if h in pos and pos[h] > 0:
            todo.add(hs[pos[h] - 1])
    for h in sorted(todo):
        if h not in idx:
            continue
        with open(f"{BLOCKS}/{h}.json") as f:
            rec = json.load(f)
        i = pos[h]
        prev_h = hs[i - 1] if i > 0 else None
        next_h = hs[i + 1] if i + 1 < len(hs) else None
        write(out, f"block/{h}/index.html", block_page(rec, idx[h], prev_h, next_h, tip))
        if og and idx[h]["sn"]:
            pth = f"{out}/og/block/{h}.png"
            if not os.path.exists(pth) or h in changed:
                render_png(og_svg("block", b=idx[h]), pth)
    # The API after the block pages, so each block's url leads to its page. A failure in it goes to the cron
    # log and the rest of the render goes on; the next build finishes what it left (see api.py).
    try:
        api.publish(out, idx, {k: label for k, label, _ in GRADES}, GRADER_VERSION, SITE, API_PENDING)
    except Exception:
        traceback.print_exc()
    write_gz(f"{out}/d/chain.json.gz", chain_data(idx))
    strip = strip_jars(out, [idx[h] for h in hs[-HOME_JARS:-1]])    # the jars under the latest sample
    write(out, "index.html", index_page(idx, tip, sample_jar(out, tip), strip))
    write(out, "blocks/index.html", blocks_page(idx, tip))
    write(out, "shame/index.html", shame_page(idx, tip))
    write(out, "past-defaults/index.html", past_page(idx, tip))
    write(out, "monthly/index.html", monthly_page(idx, tip))
    write(out, "check/index.html", check_page(tip))
    for key, (make, _) in CONF_FILES.items():
        write(out, f"check/{key}.conf", make())
    write(out, "guide/index.html", guide_page(idx, tip))
    write(out, "plumb/index.html", plumb_page(idx, tip))
    write(out, "about/index.html", about_page(idx, tip))
    write(out, "privacy/index.html", privacy_page(tip))
    write(out, "tx/index.html", tx_page(tip))
    write_gz(f"{out}/d/catalog.json.gz", tx_catalog())
    # Payout addresses on file for each name in the index, so a transaction page can tell a block
    # named by its payout from one named by its coinbase text alone, as the block page does.
    addrs = pool_addresses()
    write_gz(f"{out}/d/pools.json.gz", {name: sorted(addrs[name]) for name in sorted({b["pool"] for b in idx.values()}) if addrs.get(name)})
    pools = sorted({who(b) for b in idx.values()} | {b["pool"] for b in idx.values()})
    for name in pools:
        r = pool_page(idx, name, tip, fstate)
        if not r:
            continue
        html_, cur, L, recent = r
        write(out, f"pool/{miner.slug(name)}/index.html", html_)
        if cur is None:
            try:
                os.remove(f"{out}/og/pool/{miner.slug(name)}.png")
            except OSError:
                pass
        if og and cur is not None:
            render_png(og_svg("pool", p=cur, L=L, recent=recent), f"{out}/og/pool/{miner.slug(name)}.png")
    # A name that left the index (a renamed pool) would leave its page behind, frozen at an old tip.
    keep = {miner.slug(name) for name in pools}
    pdir = f"{out}/pool"
    for s in (sorted(os.listdir(pdir)) if keep and os.path.isdir(pdir) else []):
        if s in keep:
            continue
        for path in (f"{pdir}/{s}/index.html", f"{out}/og/pool/{s}.png"):
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            os.rmdir(f"{pdir}/{s}")
        except OSError:
            pass
    if og:
        render_png(og_svg("site"), f"{out}/og/site.png")
        _, _, ranked, _, _ = shame_tables(idx, "7d", 7 * 86400, 10)
        render_png(og_svg("shame", ranked=ranked), f"{out}/og/shame.png")
    write(out, "feed.xml", feed(idx))
    write(out, "robots.txt", "User-agent: *\nDisallow: /api/\nAllow: /\n")
    write(out, "404.html", page("/404", "Not found", '<div class="hero"><h1>Nothing down here</h1><p class="lede">That page does not exist. <a href="/">Back to the surface</a>.</p></div>', tip=tip))
    save_og_drawn()
    # After every page that reloads itself, so a page that sees the new tip reloads into pages that already show it.
    write(out, "tip.json", json.dumps({"h": tip["h"]}) + "\n")
    # After the tip: a block of fake multisig reveals touches nearly every address file, a few seconds the
    # block pages need not wait for, and Address Lookup does not reload itself.
    write(out, "address/index.html", address_page(tip, address.publish(out, idx)))
