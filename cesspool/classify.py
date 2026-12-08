"""Name what a transaction carries.

The verdicts (would Core, Knots or Plumb relay it, and how many data bytes
Plumb counts where) come from plumb-check, which runs the shipped policy code.
This module only names the protocol and finds the shapes Plumb does not count
yet, so a miss is shown as a miss. It never decodes or keeps the payload
itself beyond the few bytes needed to recognize a protocol.
"""
import hashlib, re

OP_0, OP_PUSHDATA1, OP_PUSHDATA2, OP_PUSHDATA4 = 0x00, 0x4C, 0x4D, 0x4E
OP_1, OP_16, OP_IF, OP_RETURN, OP_13 = 0x51, 0x60, 0x63, 0x6A, 0x5D
OP_CHECKMULTISIG, OP_CHECKSIG = 0xAE, 0xAC
OP_RESERVED, OP_DROP, OP_2DROP = 0x50, 0x75, 0x6D
OP_NOTIF, OP_ENDIF, OP_TOALTSTACK, OP_FROMALTSTACK, OP_EQUAL, OP_SIZE = 0x64, 0x68, 0x6B, 0x6C, 0x87, 0x82

SECP_P = 2**256 - 2**32 - 977

# Reasons from the policy code that mean "this carries data", as opposed to
# dust, sizes or versions.
DATA_REASONS = re.compile(r"^(txn-datacarrier-|tokens-|parasite-|bare-datacarrier|multi-op-return|bare-multisig|bad-txns-input-.*datacarrier|bad-witness-.*datacarrier)")

SWAP_MEMO = re.compile(rb"^(=\||=|s|swap|SWAP|\+|a|add|ADD|-|wd|WITHDRAW|withdraw|OUT|REFUND|LOAN\+|LOAN-|\$\+|\$-|n|trade\+|TRADE\+|~|BOND|UNBOND|LEAVE)[:|]")
# A swap service's order: an optional short order id, then "to:ASSET(CHAIN):address", such as
# "0Z2:to:USDT(BSC):0x4F5c...". 36,461 in blocks 961640 to 977731, the first at 961642.
SWAP_ORDER = re.compile(rb"^(?:[A-Za-z0-9]{1,4}:)?to:[A-Z0-9]+(\([A-Z0-9]+\))?:")

# The Lightning anchor script from BOLT 3, as hex, and the keyless pay-to-anchor output script.
H = "[0-9a-f]"
LN_ANCHOR = re.compile(rf"^21{H}{{66}}ac736460b268$")
P2A = "51024e73"

# The one script every Rootstock PowPeg spend since the fork reveals, after the 32-byte Flyover prefix when
# there is one: OP_NOTIF 5-of-9 OP_ELSE <timelock> OP_CSV OP_DROP 3-of-4 OP_ENDIF, 457 bytes, by sha256.
# 39 inputs spend it, all signed by 5 of the 9 keys, 6 of them behind a Flyover prefix. Pinning the whole
# script, not only its keys, means only the keys in it can spend a match. A new federation needs
# its script added here after its first plain spends.
POWPEG_SCRIPTS = {"2f03c5cf40f834d0662838848744295f4999fdb828cd606b1704d4d12d8f032d"}

# The most padding a sweep may carry: a one-input transaction whose only output is an empty OP_RETURN
# is 61 non-witness bytes, and a 3-byte push brings it to the 65 that relay requires; 4 allows the
# 4-byte fillers sweepers use, such as "burn".
SWEEP_PAD = 4

# The other Lightning scripts from BOLT 3: the funding 2-of-2, to_remote with anchors, to_local, and
# the start shared by offered and received HTLCs.
LN_FUNDING = re.compile(rf"^5221{H}{{66}}21{H}{{66}}52ae$")
LN_TO_REMOTE = re.compile(rf"^21{H}{{66}}ad51b2$")
LN_TO_LOCAL = re.compile(rf"^6321{H}{{66}}67{H}{{2,8}}b27521{H}{{66}}68ac$")
LN_HTLC = re.compile(rf"^76a914{H}{{40}}8763ac6721{H}{{66}}7c82012087")


def ops(hexstr):
    """(opcode, data or None) pairs; stops quietly on a truncated push."""
    b = bytes.fromhex(hexstr)
    i, out = 0, []
    while i < len(b):
        op = b[i]
        i += 1
        if 0 < op < OP_PUSHDATA1:
            n = op
        elif op == OP_PUSHDATA1 and i + 1 <= len(b):
            n, i = b[i], i + 1
        elif op == OP_PUSHDATA2 and i + 2 <= len(b):
            n, i = int.from_bytes(b[i:i + 2], "little"), i + 2
        elif op == OP_PUSHDATA4 and i + 4 <= len(b):
            n, i = int.from_bytes(b[i:i + 4], "little"), i + 4
        else:
            out.append((op, b"" if op == OP_0 else None))
            continue
        out.append((op, b[i:i + n]))
        i += n
    return out


def printable(b):
    return len(b) > 0 and sum(32 <= c < 127 or c in (9, 10, 13) for c in b) / len(b) >= 0.9


def on_curve(x):
    return x < SECP_P and pow((x**3 + 7) % SECP_P, (SECP_P - 1) // 2, SECP_P) == 1


def rc4(key, data):
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for c in data:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(c ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def multisig(script_hex):
    """(m, n) for a plain m-of-n CHECKMULTISIG script, else None."""
    return multisig_ops(ops(script_hex))


def multisig_ops(o):
    """multisig() on a script already split into (opcode, data) pairs."""
    if len(o) < 4 or o[-1][0] != OP_CHECKMULTISIG:
        return None
    m, n = o[0][0], o[-2][0]
    if not (OP_1 <= m <= OP_16 and OP_1 <= n <= OP_16):
        return None
    keys = o[1:-2]
    m, n = m - 0x50, n - 0x50
    if len(keys) != n or any(d is None or len(d) not in (33, 65) for _, d in keys):
        return None
    return m, n


def nulldata(tx, spk_hex, token=False):
    """Name an OP_RETURN output. `token`: the policy code read the transaction's OP_RETURN as a
    JSON token message (reason tokens-json), so a payload that opens a JSON object is one."""
    o = ops(spk_hex)
    rest = o[1:]
    if rest and rest[0][0] == OP_13:
        if len(rest) == 1:
            return "runes-empty", "Empty runestone (moves runes, carries no bytes)"
        return "runes", "Runestone (OP_RETURN OP_13)"
    payload = b"".join(d or b"" for _, d in rest)
    if not payload:
        return "opreturn-empty", "Empty OP_RETURN"
    if payload.startswith(b"omni"):
        return "omni", "Omni Layer token message"
    if payload.startswith(b"bbn1"):
        return "babylon", "Babylon staking tag"
    if payload.startswith(b"SAT+"):
        return "coredao", "Core DAO staking tag"
    if len(payload) == 80 and payload[0] in (1, 2, 3) and payload[2] in (2, 3) and payload[67:] == bytes(13):
        return "bip47", "BIP47 payment code notification"
    if token and payload[:1] == b"{":
        return "token-json", "JSON token message (BRC-20 format)"
    if payload[:2] in (b"X2", b"id") and len(payload) > 2 and payload[2:3] in (b"[", b"^", b"$", b"p", b"x", b"#"):
        return "stacks", "Stacks commitment"
    if payload.startswith(b"CNTRPRTY"):
        return "counterparty", "Counterparty message"
    if tx["vin"] and "txid" in tx["vin"][0]:
        if rc4(bytes.fromhex(tx["vin"][0]["txid"]), payload[:8]) == b"CNTRPRTY":
            return "counterparty", "Counterparty message (RC4 under the first input's txid)"
    if SWAP_MEMO.match(payload) or SWAP_ORDER.match(payload):
        return "swap-memo", "Cross-chain swap memo"
    if len(payload) == 32 and not printable(payload):
        return "commitment", "32-byte commitment"
    if printable(payload):
        return "opreturn-text", f"Text note, {len(payload)} bytes"
    return "opreturn-data", f"Binary note, {len(payload)} bytes"


def olga_tag(tx):
    """The tag of the OLGA header among the P2WSH outputs: b"stamp:" (the Stamps form Knots
    checks for, in either case) or b"ACME" (the variant that changed it); None without one."""
    for o in tx["vout"]:
        spk = o["scriptPubKey"]
        if spk.get("type") != "witness_v0_scripthash":
            continue
        prog = bytes.fromhex(spk["hex"])[2:]
        if prog[2:8].lower() == b"stamp:":
            return b"stamp:"
        if prog[2:6] == b"ACME":
            return b"ACME"
    return None


# Plumb's dust run (knots#389, policy.h): DATA_OUTPUT_DUST_RUN or more distinct P2WSH programs sharing one value
# of at most DATA_OUTPUT_RUN_MAX_VALUE count as data. 353 since plumb11, 546 before.
P2WSH_RUN_MIN, P2WSH_RUN_MAX_VALUE = 3, 353
# And since plumb17 (policy.h DATA_OUTPUT_SMALL_RUN, DATA_OUTPUT_SMALL_MAX_VALUE): SMALL_RUN_MIN or more distinct P2WSH or
# P2SH scripts paid at most SMALL_RUN_MAX_VALUE each, at any values, count as data. BPUB files are funded this way.
# Since plumb18 not in a transaction laid out as a Lightning commitment (policy.cpp IsLightningCommitmentShape). There
# plumb-check counts a P2WSH output only in a run at one value of P2WSH_RUN_MAX_VALUE or less, which fake_output names
# first, and no P2SH output, so in_small_run needs no layout test of its own.
SMALL_RUN_MIN, SMALL_RUN_MAX_VALUE = 105, 900


def p2wsh_programs(tx):
    """(value in sats, program) for each P2WSH output, in output order."""
    return [(round(o["value"] * 1e8), bytes.fromhex(o["scriptPubKey"]["hex"])[2:]) for o in tx["vout"]
            if o["scriptPubKey"].get("type") == "witness_v0_scripthash"]


def small_programs(tx):
    """The distinct programs of the P2WSH and P2SH outputs paid SMALL_RUN_MAX_VALUE sats or less."""
    out = set()
    for o in tx["vout"]:
        spk = o["scriptPubKey"]
        t = spk.get("type")
        if t in ("witness_v0_scripthash", "scripthash") and round(o["value"] * 1e8) <= SMALL_RUN_MAX_VALUE:
            out.add(bytes.fromhex(spk["hex"])[2:] if t == "witness_v0_scripthash" else bytes.fromhex(spk["hex"])[2:22])
    return out


def in_small_run(tx, vout):
    """True when vout is a P2WSH or P2SH output of SMALL_RUN_MAX_VALUE sats or less in a transaction that pays
    SMALL_RUN_MIN or more distinct such scripts."""
    if vout["scriptPubKey"].get("type") not in ("witness_v0_scripthash", "scripthash") or round(vout["value"] * 1e8) > SMALL_RUN_MAX_VALUE:
        return False
    return len(small_programs(tx)) >= SMALL_RUN_MIN


def untagged_olga(tx):
    """True when the P2WSH hashes, concatenated in output order, are OLGA framing with no tag: a 2-byte
    big-endian length first, the bytes it covers ending inside the last P2WSH output, and every byte after
    them to the end of that output zero, at least one. Random hashes match about once in 16.7 million
    transactions: the length lands in the 31 places that leave 1 to 31 bytes after it with chance 31 in 65,536,
    and k given bytes are all zero with chance 256 to the minus k."""
    data = b"".join(p for _, p in p2wsh_programs(tx))
    if len(data) < 32:
        return False
    end = 2 + int.from_bytes(data[:2], "big")
    return len(data) - 32 < end < len(data) and not any(data[end:])


def in_p2wsh_run(tx, vout):
    """True when vout is one of three or more distinct P2WSH programs sharing its value, at 353 sats or less."""
    value = round(vout["value"] * 1e8)
    if value > P2WSH_RUN_MAX_VALUE:
        return False
    return len({p for v, p in p2wsh_programs(tx) if v == value}) >= P2WSH_RUN_MIN


def fake_output(tx, idx, vout):
    """Name an output whose hash or key plumb-check counted as data."""
    spk = vout["scriptPubKey"]
    t = spk.get("type", "")
    prog = bytes.fromhex(spk["hex"])[2:]
    if t == "witness_v0_scripthash":
        # The header output names the payload; the P2WSH outputs after it carry the rest of it.
        tag = olga_tag(tx)
        if tag == b"stamp:":
            return "olga", "OLGA payload in P2WSH hashes (Stamps framing)"
        if tag == b"ACME":
            return "olga-acme", "ACME payload in P2WSH hashes (OLGA framing, changed tag)"
        if untagged_olga(tx):
            return "olga-untagged", "Payload in P2WSH hashes (OLGA framing, no tag)"
        # Only a real run stands for scripts a later spend may reveal; anything else Plumb counts in a
        # P2WSH hash is data in the hash itself.
        if in_p2wsh_run(tx, vout):
            return "p2wsh-run", "Run of dust P2WSH outputs set up for a script reveal"
        if in_small_run(tx, vout):
            return "small-output-run", "Run of small P2WSH or P2SH outputs set up for a script reveal"
        return "p2wsh-data", "Data inside P2WSH hashes"
    if t == "witness_v0_keyhash":
        if printable(prog):
            return "swap-memo-hash", "Swap memo continued as text inside P2WPKH hashes"
        return "fake-hash", "Data inside P2WPKH hashes"
    if t == "witness_v1_taproot":
        if printable(prog):
            return "taproot-text", "Text inside taproot output keys"
        if not on_curve(int.from_bytes(prog, "big")):
            return "taproot-offcurve", "Taproot output keys that are not points (data)"
        return "taproot-data", "Data inside taproot output keys"
    if in_small_run(tx, vout):
        return "small-output-run", "Run of small P2WSH or P2SH outputs set up for a script reveal"
    return "fake-output", "Data in an output script"


def witness_script(vin):
    """(kind, script hex) for the script a witness input reveals, if any."""
    w = vin.get("txinwitness") or []
    t = vin.get("prevout", {}).get("scriptPubKey", {}).get("type", "")
    if t == "witness_v0_scripthash" and w:
        return "p2wsh", w[-1]
    if t == "witness_v1_taproot" and len(w) >= 2:
        items = w[:-1] if w[-1].startswith("50") and len(w) >= 3 else w
        if len(items) >= 2:
            return "tapscript", items[-2]
    if t == "scripthash":
        o = ops(vin.get("scriptSig", {}).get("hex", ""))
        if o and o[-1][1]:
            return "p2sh", o[-1][1].hex()
    return None, None


def bare_envelope(o):
    """The first push of a run of pushes ended by OP_DROP or OP_2DROP, the shape
    -rejectbareenvelopes counts; None if the script has no such run."""
    run = []
    for op, data in o:
        if op <= OP_16 and op != OP_RESERVED:
            run.append(data or b"")
        elif (op == OP_2DROP and run) or (op == OP_DROP and len(run) >= 2):
            # one push then OP_DROP is the shape Knots already counts
            return run[0]
        else:
            run = []
    return None


def data_input(vin):
    """Name a witness input that plumb-check counted as data."""
    kind, script = witness_script(vin)
    if script:
        o = ops(script)
        for k in range(len(o) - 2):
            if o[k][0] == OP_0 and o[k + 1][0] == OP_IF:
                tag = o[k + 2][1] or b""
                if tag == b"ord":
                    return "inscription", "Ordinals inscription envelope"
                return "envelope", "OP_FALSE OP_IF envelope"
        tag = bare_envelope(o)
        if tag is not None:
            if tag == b"ord":
                return "bare-inscription", "Ordinals inscription in a bare envelope (OP_2DROP, no OP_IF)"
            return "bare-envelope", "Run of data pushes dropped again with OP_DROP or OP_2DROP"
        if kind == "tapscript":
            return "dead-branch", "Data in a script branch that can never run"
    return "witness-data", "Data in an input's witness or script"


def padded_multisig(script_hex):
    """(m, n) for a multisig padded with signature checks behind a size guard: a plain m-of-n OP_CHECKMULTISIG over
    33-byte keys, then OP_TOALTSTACK OP_SIZE <64> OP_EQUAL OP_NOTIF, one or more OP_CHECKSIG, OP_ENDIF, one or more
    OP_2DROP or OP_DROP and OP_FROMALTSTACK last. A 64-byte item on top skips the OP_NOTIF branch and the drops remove
    the items: the padded fake-key reveals since block 981910. None for any other script."""
    o = ops(script_hex)
    i = next((k for k, (op, _) in enumerate(o) if op == OP_CHECKMULTISIG), None)
    ms = multisig_ops(o[:i + 1]) if i is not None else None
    if ms and any(len(d) != 33 for _, d in o[1:i - 1]):
        # Knots counts a 65-byte push in a witness script as data, not a key, and gives such a multisig no credit
        ms = None
    tail = [op for op, _ in o[i + 1:]] if ms else []
    if tail[:2] != [OP_TOALTSTACK, OP_SIZE] or len(tail) < 9 or o[i + 3][1] != b"\x40" or tail[3:5] != [OP_EQUAL, OP_NOTIF]:
        return None
    k = 5
    while k < len(tail) and tail[k] == OP_CHECKSIG:
        k += 1
    if k == 5 or k >= len(tail) or tail[k] != OP_ENDIF:
        return None
    j = k + 1
    while j < len(tail) and tail[j] in (OP_2DROP, OP_DROP):
        j += 1
    return ms if j > k + 1 and j == len(tail) - 1 and tail[j] == OP_FROMALTSTACK else None


def padded_fake_multisig(tx):
    """fake_multisig() for P2WSH inputs whose script padded_multisig() reads: those with eight or more keys no
    signature needs."""
    per_input = []
    for vin in tx["vin"]:
        kind, script = witness_script(vin)
        ms = padded_multisig(script) if kind == "p2wsh" else None
        per_input.append((ms[1] - ms[0]) * 33 if ms and ms[1] - ms[0] >= 8 else 0)
    return sum(1 for b in per_input if b), sum(per_input), per_input


def equal_multisig(script_hex):
    """(m, n) for a plain m-of-n OP_CHECKMULTISIG over 33-byte keys followed by OP_1 OP_EQUAL and nothing else, which
    leaves the multisig's result as it was: the BPUB reveals since block 983314. Knots 29.5.1 reads a BPUB multisig only
    where it ends the script; knots#525 reads it anywhere. None for any other script."""
    o = ops(script_hex)
    if len(o) < 6 or [op for op, _ in o[-2:]] != [OP_1, OP_EQUAL]:
        return None
    ms = multisig_ops(o[:-2])
    return ms if ms and all(len(d) == 33 for _, d in o[1:-4]) else None


def equal_fake_multisig(tx):
    """fake_multisig() for P2WSH inputs whose script equal_multisig() reads: those with eight or more keys no
    signature needs."""
    per_input = []
    for vin in tx["vin"]:
        kind, script = witness_script(vin)
        ms = equal_multisig(script) if kind == "p2wsh" else None
        per_input.append((ms[1] - ms[0]) * 33 if ms and ms[1] - ms[0] >= 8 else 0)
    return sum(1 for b in per_input if b), sum(per_input), per_input


def sorted_keys(script_hex):
    """True when a multisig script's keys are in BIP67 order, the way sortedmulti wallets write them."""
    keys = [d for _, d in ops(script_hex)[1:-2]]
    return keys == sorted(keys)


def fake_multisig(tx):
    """Inputs revealing m-of-n scripts with eight or more unneeded keys.

    Plumb counts these past ten unsigned keys a script (knots#422). The threshold keeps
    real vaults out: no 1-of-3 or 2-of-5 spend comes near it. A script that asks for two
    or more signatures over BIP67-sorted keys, with no more unneeded keys than the ten Plumb
    allows, is a wallet's, such as a 4-of-12 sortedmulti.
    """
    per_input = []
    for vin in tx["vin"]:
        kind, script = witness_script(vin)
        ms = multisig(script) if kind in ("p2wsh", "p2sh") else None
        if ms and ms[0] >= 2 and ms[1] - ms[0] <= 10 and sorted_keys(script):
            ms = None
        per_input.append((ms[1] - ms[0]) * 33 if ms and ms[1] - ms[0] >= 8 else 0)
    return sum(1 for b in per_input if b), sum(per_input), per_input


def revealed(vin):
    """(kind, script hex) like witness_script, but a P2SH-wrapped P2WSH input gives its witness script."""
    w = vin.get("txinwitness") or []
    if vin.get("prevout", {}).get("scriptPubKey", {}).get("type") == "scripthash" and len(w) >= 2:
        return "p2sh-p2wsh", w[-1]
    return witness_script(vin)


def liquid_layout(o):
    """<m> keys <n> CHECKMULTISIG IFDUP NOTIF <t> CSV VERIFY <m2> keys <n2> CHECKMULTISIG ENDIF, the Liquid federation script."""
    i = next((k for k, (op, _) in enumerate(o) if op == OP_CHECKMULTISIG), None)
    return (i is not None and i + 5 < len(o) and OP_1 <= o[0][0] <= OP_16 and o[i + 1][0] == 0x73 and o[i + 2][0] == 0x64
            and o[i + 4][0] == 0xB2 and o[i + 5][0] == 0x69 and o[-2][0] == OP_CHECKMULTISIG and o[-1][0] == 0x68)


def powpeg(script_hex):
    """'flyover' or 'plain' for the Rootstock PowPeg script itself, behind a Flyover prefix or not, else None."""
    raw = bytes.fromhex(script_hex)
    flyover = len(raw) > 34 and raw[0] == 0x20 and raw[33] == OP_DROP
    if hashlib.sha256(raw[34:] if flyover else raw).hexdigest() not in POWPEG_SCRIPTS:
        return None
    return "flyover" if flyover else "plain"


def nulldata_payload(tx):
    return b"".join(d or b"" for o in tx["vout"] if o["scriptPubKey"].get("type") == "nulldata"
                    for _, d in ops(o["scriptPubKey"]["hex"])[1:])


def sweep_kind(tx):
    """For a transaction whose only outputs are OP_RETURNs carrying SWEEP_PAD bytes or less: what it sweeps."""
    if not tx["vout"] or any(o["scriptPubKey"].get("type") != "nulldata" for o in tx["vout"]):
        return None
    if len(nulldata_payload(tx)) > SWEEP_PAD:
        return None
    kinds = set()
    for v in tx["vin"]:
        k, s = revealed(v)
        w = v.get("txinwitness") or []
        if k == "p2wsh" and LN_ANCHOR.match(s or "") and w and not w[0]:
            kinds.add("ln-anchor-sweep")
        elif v.get("prevout", {}).get("scriptPubKey", {}).get("hex") == P2A:
            kinds.add("p2a-sweep")
        else:
            kinds.add("dust-sweep")
    return kinds.pop() if len(kinds) == 1 else "dust-sweep"


def babylon_covenant(script_hex):
    """A tapscript leaf with the staker's key, then a covenant committee threshold: Babylon's unbonding and slashing paths."""
    o = ops(script_hex)
    return len(o) > 2 and o[1][0] == 0xAD and o[-1][0] == 0x9C and sum(1 for op, _ in o if op == 0xBA) >= 4


def known(tx):
    """The protocol a transaction belongs to when its scripts match one exactly, else None. Labels only:
    the verdicts never depend on it. Ids are KNOWN entries in types.py."""
    s = sweep_kind(tx)
    if s:
        return s
    found = []
    for v in tx["vin"]:
        k, s = revealed(v)
        if not s:
            continue
        w = v.get("txinwitness") or []
        if k == "p2wsh":
            if LN_FUNDING.match(s):
                commit = len(tx["vin"]) == 1 and tx["locktime"] >> 24 == 0x20 and v.get("sequence", 0) >> 24 == 0x80
                found.append("ln-commitment" if commit else "two-of-two")
            elif LN_TO_LOCAL.match(s):
                found.append("ln-penalty" if len(w) >= 2 and w[-2] == "01" else "ln-to-local")
            elif LN_HTLC.match(s):
                found.append("ln-htlc")
            elif LN_ANCHOR.match(s):
                found.append("ln-anchor")
            elif LN_TO_REMOTE.match(s):
                found.append("ln-to-remote")
        if k in ("p2wsh", "p2sh", "p2sh-p2wsh"):
            p = powpeg(s)
            if p:
                found.append("powpeg-flyover" if p == "flyover" else "powpeg")
            elif liquid_layout(ops(s)):
                found.append("liquid-emergency" if len(w) > 3 and not w[-2] else "liquid")
        if k == "tapscript" and babylon_covenant(s):
            found.append("babylon-covenant")
    for t in ("ln-penalty", "ln-commitment", "ln-htlc", "powpeg-flyover", "powpeg", "liquid-emergency", "liquid",
              "babylon-covenant", "ln-to-local", "ln-anchor", "ln-to-remote", "two-of-two"):
        if t in found:
            return t
    for o in tx["vout"]:
        if o["scriptPubKey"].get("type") == "nulldata":
            t = nulldata(tx, o["scriptPubKey"]["hex"])[0]
            if t in ("babylon", "coredao", "stacks", "bip47", "commitment", "swap-memo"):
                return t
    return None


DATACARRIER_REASONS = {"txn-datacarrier-nonstandard", "txn-datacarrier-exceeded"}


def exemption(tx, verdict, data_reasons):
    """(type, label, payload) when everything Plumb refused the transaction for is not payload, else None.

    Three cases, each kept narrow: a sweep's OP_RETURN holds at most SWEEP_PAD bytes and its inputs
    nothing Plumb counts; a PowPeg Flyover input holds a 32-byte commitment in front of the pinned
    federation script, which only its own keys can spend; an output
    that pays the script of a coin the transaction spends cannot hold chosen bytes, since matching
    that script takes at least 2**128 tries (a taproot key's discrete log).
    """
    if not data_reasons:
        return None
    reasons = set(data_reasons)
    if reasons == {"bare-datacarrier"}:
        # bytes Plumb counted in the inputs, under its limit, are payload whatever the outputs are
        kind = None if any(verdict.get("data_in", [])) else sweep_kind(tx)
        if kind:
            return kind, info_label(kind, tx), len(nulldata_payload(tx))
        return None
    if not reasons <= DATACARRIER_REASONS:
        return None
    data_in, data_out = verdict.get("data_in", []), verdict.get("data_out", [])
    counted_in = [i for i, n in enumerate(data_in) if n]
    counted_out = [i for i, n in enumerate(data_out) if n]
    if counted_in and not counted_out:
        if all(data_in[i] <= 34 and powpeg(revealed(tx["vin"][i])[1] or "") == "flyover" for i in counted_in):
            n = len(counted_in)
            return "powpeg-flyover", f"Rootstock PowPeg spend of {n} Flyover deposit{'s' if n != 1 else ''}", 32 * n
    if counted_out and not counted_in:
        spent = {v.get("prevout", {}).get("scriptPubKey", {}).get("hex") for v in tx["vin"]}
        if all(tx["vout"][i]["scriptPubKey"].get("type") != "nulldata" and tx["vout"][i]["scriptPubKey"]["hex"] in spent
               for i in counted_out):
            return "self-pay", "Payment back to the address it spends from", 0
    return None


def info_label(kind, tx):
    n = len(tx["vin"])
    what = {"ln-anchor-sweep": "Lightning anchor", "p2a-sweep": "pay-to-anchor output", "dust-sweep": "dust output"}[kind]
    return f"Sweep of {n} {what}{'s' if n != 1 else ''} into fees"


def classify(tx, verdict):
    """Findings for one REST transaction and its plumb-check row.

    Returns dict: tier ('clean' | 'gray' | 'sewage'), types (list of type ids,
    first is primary), labels, data_bytes (Plumb's count, or our estimate for
    a shape Plumb misses), missed (True when Plumb relays a known spam type).
    """
    v = verdict["v"]
    plumb_reasons = v["plumb"]["reasons"]
    data_reasons = [r for r in plumb_reasons if DATA_REASONS.match(r)]
    types, labels = [], []

    def add(t, label):
        if t not in types:
            types.append(t)
            labels.append(label)

    for vout in tx["vout"]:
        if vout["scriptPubKey"].get("type") == "nulldata":
            add(*nulldata(tx, vout["scriptPubKey"]["hex"], token="tokens-json" in plumb_reasons))
    run_bytes = 0
    for i, n in enumerate(verdict.get("data_out", [])):
        if n and tx["vout"][i]["scriptPubKey"].get("type") != "nulldata":
            t, label = fake_output(tx, i, tx["vout"][i])
            add(t, label)
            if t in ("p2wsh-run", "small-output-run"):
                run_bytes += n
    # The part of an input's count that is witness items no verified signature check used
    # (-rejectunverifiedwitness, data_uw) is named apart from what its script holds.
    uw = verdict.get("data_uw", [])
    pm_inputs, pm_bytes, pm_per_input = padded_fake_multisig(tx)
    em_inputs, em_bytes, em_per_input = equal_fake_multisig(tx)
    for i, n in enumerate(verdict.get("data_in", [])):
        items = uw[i] if i < len(uw) else 0
        # an input padded_fake_multisig() or equal_fake_multisig() names is not unnamed witness data
        if n - items and not pm_per_input[i] and not em_per_input[i]:
            add(*data_input(tx["vin"][i]))
        if items and data_reasons:
            add("witness-items", "Witness items no verified signature check used")
    if any(r.startswith("parasite-cat21") for r in plumb_reasons):
        add("cat21", "CAT-21 mint (nLockTime 21)")
    if "bare-multisig" in plumb_reasons:
        add("bare-multisig", "Bare multisig outputs holding data keys")

    # A run's outputs commit to scripts, and a spend of them may reveal data, which is counted in the
    # spending transaction; the policy code's bytes for the run itself are not payload. Nor are the bytes
    # -rejectunprovenkeys counts ("data_uk", Plumb's own since plumb17): 33 for each unproven multisig key past
    # its allowance, keys the revealed scripts hold, which the other counts and the unused keys below take in.
    data_bytes = v["plumb"]["data"] + v["plumb"]["data_nonstd"] - run_bytes - verdict.get("data_uk", 0)
    if not data_reasons:
        # Witness items no signature verified can be a hash preimage or a key the script checks by hash,
        # which pass the bar, and nothing here tells those from bytes a script drops. A transaction
        # Plumb relays is not gray water for them alone.
        data_bytes -= sum(uw)
    fm_inputs, fm_bytes, fm_per_input = fake_multisig(tx)
    missed = False
    if fm_inputs:
        add("fake-multisig", f"Fake multisig keys in {fm_inputs} input{'s' if fm_inputs != 1 else ''}")
    if pm_inputs:
        # The same finding behind an OP_SIZE 64 guard, a type of its own: Knots' rule credits its checks as signatures
        add("fake-multisig-padded", f"Padded fake multisig keys in {pm_inputs} input{'s' if pm_inputs != 1 else ''}")
    if em_inputs:
        # The same finding with OP_1 OP_EQUAL after the multisig, a type of its own: only knots#525 reads it
        add("fake-multisig-equal", f"Fake multisig keys with OP_1 OP_EQUAL in {em_inputs} input{'s' if em_inputs != 1 else ''}")
    if fm_inputs or pm_inputs or em_inputs:
        fm_per_input = [a + b + c for a, b, c in zip(fm_per_input, pm_per_input, em_per_input)]
        # Plumb counts only the keys past its allowance; the payload is every unused key
        data_bytes = max(data_bytes, fm_bytes + pm_bytes + em_bytes)
        if not data_reasons:
            missed = True

    for t in ("fake-multisig-equal", "fake-multisig-padded", "fake-multisig"):
        if t in types:
            # The witness-data label for the same inputs is the generic name; the fake keys are the finding.
            k = types.index(t)
            types.insert(0, types.pop(k))
            labels.insert(0, labels.pop(k))

    # Fake multisig keys Plumb tolerates are cesspool's own finding; no exemption may clear them.
    ex = None if missed or fm_inputs or pm_inputs or em_inputs else exemption(tx, verdict, data_reasons)
    if ex:
        # Everything Plumb refused it for is padding, a commitment or a payment: name the protocol, not the bytes.
        types, labels, data_bytes = [ex[0]], [ex[1]], ex[2]
    elif "witness-data" in types and any(n and liquid_layout(ops(revealed(tx["vin"][i])[1] or ""))
                                         for i, n in enumerate(verdict.get("data_in", []))):
        # Plumb counts the federation keys the emergency branch leaves unsigned. The layout cannot prove
        # those keys are real (every peg-in tweaks them), so it stays sewage, under its own name.
        k = types.index("witness-data")
        types[k], labels[k] = "liquid-emergency", "Liquid-layout emergency spend"
        types.insert(0, types.pop(k))
        labels.insert(0, labels.pop(k))

    if ex:
        tier = "gray"
    elif data_reasons or missed:
        tier = "sewage"
    elif data_bytes or types:
        tier = "gray"
    else:
        tier = "clean"
    return {"tier": tier, "types": types, "labels": labels, "data_bytes": data_bytes,
            "missed": missed, "reasons": v, "fm_in": fm_per_input}
