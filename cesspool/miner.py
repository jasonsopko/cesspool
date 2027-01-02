"""Name the pool behind a block with reorg-watch's own rules, so both sites agree."""
import functools, importlib.util, json, os, re

RW_PATH = os.environ.get("REORG_WATCH", os.path.expanduser("~/src/pr359-review/reorg-watch.py"))
CACHE = os.path.join(os.environ.get("CESSPOOL_HOME", os.path.expanduser("~/.cesspool")), "pools-v2.json")
SURVEY = os.environ.get("POOL_SURVEY", os.path.expanduser("~/.reorg-watch/pool-survey.json"))

_rw = None
_pools = None


def _load():
    global _rw, _pools
    if _rw is None:
        spec = importlib.util.spec_from_file_location("reorg_watch", RW_PATH)
        _rw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_rw)
        _pools = _rw.Pools(CACHE)
    return _rw, _pools


def rw():
    """The reorg-watch module, for the rules both sites share."""
    return _load()[0]


def paid_addresses(coinbase_tx):
    return [v["scriptPubKey"]["address"] for v in coinbase_tx["vout"]
            if v["scriptPubKey"].get("address") and v.get("value", 0) > 0]


def identify(coinbase_tx):
    """(pool label, coinbase tag) for a REST coinbase transaction."""
    rw, pools = _load()
    tag = rw.coinbase_tag(coinbase_tx["vin"][0].get("coinbase", ""))
    addrs = paid_addresses(coinbase_tx)
    pool = pools.identify(addrs, tag)
    claimed, gateway_tag = borrowed(coinbase_tx)
    if claimed and pool not in pools.names_by_addr.get(addrs[0], ()):   # a name on file for the address stands
        pool = solo_name(gateway_tag, addrs[0])
    return pool, tag


PLAIN_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}")


def borrowed(coinbase_tx):
    """(pool, gateway tag) when a solo miner's coinbase carries the name of a pool that had no part in
    the block, else ("", "").

    A gateway writes the first tag its pool sent only while that pool is connected. Standalone, it writes
    the one in its owner's config. So the name is borrowed when all of these hold: a standalone gateway
    built the block, its first tag holds a listed tag of a pool or marketplace in the survey, its one paid
    output is not an address on file for that pool, and its second tag is set and is not that pool's own
    name. Without a second tag, or with the pool's name there too (CONVOYMining/CONVOYMining), the block
    could be the pool's own gateway paying an address the list lacks, so it is left alone. This says
    nothing about why the name is there: it can be a setting left over from mining on the pool."""
    rw, pools = _load()
    addrs = paid_addresses(coinbase_tx)
    if len(addrs) != 1:
        return "", ""
    sig = bytes.fromhex(coinbase_tx["vin"][0].get("coinbase", ""))
    vouts = [(round(v.get("value", 0) * 1e8), bytes.fromhex(v["scriptPubKey"]["hex"])) for v in coinbase_tx["vout"]]
    cls, primary, secondary = rw.classify_coinbase(sig, vouts)
    primary, secondary = (x.encode("latin1").decode("utf-8", "replace").strip() for x in (primary, secondary))
    if cls != "G" or not secondary:
        return "", ""
    pool = next((n for t, n in pools.tags if t in primary and survey_kinds().get(n) in ("pool", "marketplace")), "")
    if not pool or pool in pools.names_by_addr.get(addrs[0], ()) or names_pool(secondary, pool, pools):
        return "", ""
    return pool, secondary


def solo_name(tag, addr):
    """A name for the miner behind a borrowed pool name: the gateway's own tag. Anyone can write any tag and
    this one becomes a name on the site, so one with unusual characters, the gateway's default, or a name
    already on the pools list gives "Solo <start of the address>", as the list names a miner without a tag."""
    _, pools = _load()
    taken = {slug(x) for t, n in pools.tags for x in (t, n)} | {slug(n) for ns in pools.names_by_addr.values() for n in ns}
    if PLAIN_TAG.fullmatch(tag) and slug(tag) not in taken and not re.match(r"(datum|solo|unknown)\b", tag, re.I):
        return tag
    return "Solo " + addr[:8]


def builder(coinbase_tx, pool):
    """(class, miner tag, via, own) for whoever built the template, by reorg-watch's reading of the coinbase
    layout the DATUM gateway writes. D: a gateway with a DATUM pool upstream, so the gateway's node
    chose the transactions, normally the miner's own. G: a gateway running standalone, so the payout
    owner's node built it. O: other software, such as a pool's own stratum server. The miner tag is
    the gateway's second coinbase tag, empty when its owner set none; a G block has one only when
    borrowed() finds a pool's name on it. via is true for a D block charged
    to the DATUM miners of the pool it is named for: the name is a pool or marketplace in reorg-watch's
    pool survey, or, for a name the survey does not cover, the pool the block's first tag names. A D block
    whose name the survey calls an individual or a category, or that another pool's tag names, keeps
    its name: that name already points at the miner.

    own names a D block the pool's own gateway built, which counts toward the pool like any other
    block of its node: "port" when the gateway's coinbase identity is one sv1-jobs.py learned from a
    job the pool's public stratum port handed out, "tag" when the gateway's own tag is the pool's name."""
    rw, pools = _load()
    sig = bytes.fromhex(coinbase_tx["vin"][0].get("coinbase", ""))
    vouts = [(round(v.get("value", 0) * 1e8), bytes.fromhex(v["scriptPubKey"]["hex"])) for v in coinbase_tx["vout"]]
    cls, primary, secondary = rw.classify_coinbase(sig, vouts)
    if cls != "D":
        return cls, borrowed(coinbase_tx)[1], False, ""
    # classify_coinbase reads the tags as latin1; gateways write UTF-8
    primary, secondary = (x.encode("latin1").decode("utf-8", "replace") for x in (primary, secondary))
    pushes = rw.script_pushes(sig)
    uid = pushes[2][1:].hex() if len(pushes) > 2 and pushes[2] else ""   # after the hasher's difficulty byte
    if (pool, primary, secondary, uid) in port_identities():
        return cls, secondary, False, "port"
    if names_pool(secondary, pool, pools):
        return cls, secondary, False, "tag"
    kind = survey_kinds().get(pool)
    if kind in ("pool", "marketplace"):
        via = True
    elif kind in ("individual", "category"):
        via = False
    else:
        named = {n for t, n in pools.tags if t in primary and t.lower() != "datum"}
        via = pool in named or (len(pool) >= 3 and pool.lower() in primary.lower())
    return cls, secondary, via, ""


def names_pool(tag, pool, pools):
    """True when a gateway's own tag is the pool's name or one of the pool's listed tags, or carries
    the name (four letters or more) inside it, as "Lazarus-GW-57-251" does. Anyone can write any tag,
    so a miner who signs templates with a pool's name is read as that pool."""
    t = tag.strip().lower()
    if not t:
        return False
    if t == pool.lower() or t in {x.lower() for x, n in pools.tags if n == pool}:
        return True
    return len(pool) >= 4 and pool.lower() in t


IDENTITIES = os.environ.get("SV1_PORT_IDENTITIES", os.path.expanduser("~/.reorg-watch/sv1-port-identities.json"))
_identities = (None, frozenset())


def port_identities():
    """{(pool, first tag, gateway tag, unique-id bytes)} of the gateways behind public stratum ports, as
    reorg-watch's sv1-jobs.py learned them: each from a block whose job the port handed to its client.
    Read again whenever the file changes; empty without it."""
    global _identities
    try:
        m = os.path.getmtime(IDENTITIES)
    except OSError:
        return frozenset()
    if m != _identities[0]:
        try:
            with open(IDENTITIES) as f:
                rows = json.load(f).get("identities", [])
            _identities = (m, frozenset((r["label"], r["primary"], r["secondary"], r["uid"]) for r in rows))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return _identities[1]
    return _identities[1]


@functools.lru_cache(maxsize=None)
def survey_kinds():
    """What reorg-watch's pool survey calls each name it covers: pool, individual, category or marketplace."""
    try:
        with open(SURVEY) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    rows = data.get("pools") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {}
    return {r["label"]: r.get("kind") for r in rows if isinstance(r, dict) and isinstance(r.get("label"), str)}


DATUM_PREFIX = "DATUM miners via "


def who(pool, via):
    """The name a block's contents are charged to: the pool, or the DATUM miners building templates through it."""
    return DATUM_PREFIX + pool if via else pool


def slug(label):
    s = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    return s or "unknown"
