(function () {
  "use strict";

  // Relative times: <time data-t="unix">
  function ago(t) {
    var s = Math.max(0, Date.now() / 1000 - t);
    if (s < 90) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400 * 2) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " days ago";
  }
  document.querySelectorAll("time[data-t]").forEach(function (el) {
    var t = +el.getAttribute("data-t");
    el.title = new Date(t * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC";
    if (el.hasAttribute("data-ago")) el.textContent = ago(t);
  });

  // Header box: a height opens the block, a txid the transaction, an address Address Lookup, anything else Your Blocks.
  document.querySelectorAll(".jump").forEach(function (jump) {
    var jin = jump.querySelector("input");
    jin.addEventListener("input", function () { jin.setCustomValidity(""); });
    jump.addEventListener("submit", function (e) {
      e.preventDefault();
      var v = jin.value.trim(), msg = "";
      if (/^\d+$/.test(v)) {
        if (parseInt(v, 10) >= 961640) { location.href = "/block/" + parseInt(v, 10) + "/"; return; }
        msg = "cesspool covers blocks from 961640 on.";
      } else if (/^[0-9a-fA-F]{64}$/.test(v)) { location.href = "/tx/" + v.toLowerCase(); return; }
      else if (isAddress(v)) { location.href = "/address/#" + encodeURIComponent(v); return; }
      else if (v) { location.href = "/found/#" + encodeURIComponent(v); return; }
      else msg = "Enter a block height, a transaction id, an address, a pool name or a coinbase tag.";
      jin.setCustomValidity(msg);
      jin.reportValidity();
    });
  });

  // Tabs: <div class="tabs" data-group="x"><button data-pane="id">
  document.querySelectorAll(".tabs").forEach(function (tabs) {
    tabs.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-pane]");
      if (!b) return;
      tabs.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); });
      var group = tabs.getAttribute("data-group");
      document.querySelectorAll('.tabpane[data-group="' + group + '"]').forEach(function (p) {
        p.classList.toggle("on", p.id === b.getAttribute("data-pane"));
      });
      try { localStorage.setItem("tab-" + group, b.getAttribute("data-pane")); } catch (err) {}
    });
    try {
      var saved = localStorage.getItem("tab-" + tabs.getAttribute("data-group"));
      var sb = saved && tabs.querySelector('button[data-pane="' + saved + '"]');
      if (sb) sb.click();
    } catch (err) {}
  });

  // Summary pages carry the tip they were built at; when the site has a newer block, reload.
  // The build writes /tip.json last, so the reload finds pages that already show it.
  var tipHave = Number(document.body.getAttribute("data-tip") || 0);
  if (tipHave) {
    var checkTip = function () {
      if (document.hidden) return;
      fetch("/tip.json?m=" + Math.floor(Date.now() / 10000), { cache: "no-store" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (j) {
          if (!j || !(j.h > tipHave)) return;
          // Once per tip: a page the build no longer refreshes would otherwise reload on every check.
          var key = "tip-reload:" + location.pathname;
          try { if (sessionStorage.getItem(key) === String(j.h)) return; sessionStorage.setItem(key, String(j.h)); } catch (e) {}
          location.reload();
        })
        .catch(function () {});
    };
    setInterval(checkTip, 10000);
    document.addEventListener("visibilitychange", checkTip);
  }

  // Header nav: a fade at the right edge while there is more of it to scroll to.
  var mainNav = document.querySelector("nav.main");
  if (mainNav) {
    var navCue = function () { mainNav.classList.toggle("more", mainNav.scrollWidth - mainNav.clientWidth - mainNav.scrollLeft > 2); };
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(navCue); else navCue();
    mainNav.addEventListener("scroll", navCue);
    window.addEventListener("resize", navCue);
    window.addEventListener("load", navCue);  // the web font changes the widths, so not before it loads
  }

  // Copy buttons
  document.querySelectorAll("button.copy[data-copy]").forEach(function (b) {
    b.addEventListener("click", function () {
      var text = b.getAttribute("data-copy");
      var done = function () { var o = b.textContent; b.textContent = "Copied"; setTimeout(function () { b.textContent = o; }, 1400); };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, function () {});
    });
  });

  // Transaction page: /tx/<txid>, /tx/?<txid> or /tx/?<height>:<index>. Everything is built with
  // createElement, text nodes and attributes; no transaction data is ever parsed as HTML.
  var txapp = document.getElementById("txapp");
  if (txapp) txPage(txapp);
  var foundapp = document.getElementById("foundapp");
  if (foundapp) foundPage(foundapp);
  var addrapp = document.getElementById("addrapp");
  if (addrapp) addressPage(addrapp);

  function el(tag, attrs) {
    var e = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === "text") e.textContent = attrs[k];
      else if (k === "cls") e.className = attrs[k];
      else e.setAttribute(k, attrs[k]);
    });
    for (var i = 2; i < arguments.length; i++) {
      var c = arguments[i];
      if (c == null || c === false) continue;
      e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return e;
  }
  // Prose with `code` spans, from the catalog (our own text, still never parsed as HTML).
  function prose(text) {
    var f = document.createDocumentFragment();
    String(text || "").split("`").forEach(function (part, i) { f.appendChild(i % 2 ? el("code", { text: part }) : document.createTextNode(part)); });
    return f;
  }
  function num(x) { return Number(x).toLocaleString("en-US"); }
  function plural(k, word) { return num(k) + " " + word + (k === 1 ? "" : "s"); }
  var SHORT = { witness_v1_taproot: "P2TR", witness_v0_keyhash: "P2WPKH", witness_v0_scripthash: "P2WSH", scripthash: "P2SH",
    pubkeyhash: "P2PKH", nulldata: "OP_RETURN", multisig: "Bare multisig", pubkey: "P2PK", anchor: "Anchor",
    witness_unknown: "Unknown witness", nonstandard: "Nonstandard" };
  function short(t) { return SHORT[t] || t || "?"; }
  function getJSON(url) {
    return fetch(url).then(function (r) { if (r.status === 404) return null; if (!r.ok) throw new Error(r.status); return r.json(); });
  }
  function isAddress(s) { return /^bc1[02-9ac-hj-np-z]{6,87}$/i.test(s) || /^[13][1-9A-HJ-NP-Za-km-z]{25,34}$/.test(s); }
  // The same function as found.shard: the low byte of the 32-bit FNV-1a hash, as two hex characters.
  function shard(s) {
    var h = 0x811c9dc5;
    for (var i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 0x01000193);
    return ((h & 255) + 256).toString(16).slice(1);
  }
  function when(t) { return new Date(t * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC"; }

  function txPage(app) {
    var out = app.querySelector(".txout"), form = app.querySelector(".txform"), input = form.querySelector("input");
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var v = input.value.trim().toLowerCase();
      if (/^[0-9a-f]{64}$/.test(v)) location.href = "/tx/" + v;
      else { out.textContent = ""; out.appendChild(el("p", { cls: "muted", text: "A transaction id is 64 hexadecimal characters." })); }
    });
    var q = "", pm = /^\/tx\/([0-9a-fA-F]{64})\/?$/.exec(location.pathname);
    if (pm) q = pm[1].toLowerCase();
    else try { q = decodeURIComponent((location.search || "").slice(1).split("&")[0]).trim().toLowerCase(); } catch (e) { q = "?"; }
    var m = /^(\d+):(\d+)$/.exec(q);
    if (!m && !/^[0-9a-f]{64}$/.test(q)) {
      if (q) out.appendChild(el("p", { cls: "muted", text: "A transaction id is 64 hexadecimal characters." }));
      return;
    }
    if (!m) input.value = q;
    out.textContent = "Loading…";
    var cat;
    getJSON("/d/catalog.json").then(function (c) {
      cat = c;
      if (m) return { h: +m[1], idx: +m[2] };
      return getJSON("/d/i/" + q.slice(0, 3) + ".json").then(function (shard) {
        var h = shard && shard[q.slice(3, 16)];
        return h ? { h: h } : null;
      });
    }).then(function (where) {
      if (!where) return notFound(out, q);
      return getJSON("/d/b/" + where.h + ".json").then(function (b) {
        if (!b && m) { out.textContent = ""; out.appendChild(el("p", { text: "There is no block " + where.h + " since the fork." })); return; }
        if (!b) return notFound(out, q);
        var tx = null;
        if (where.idx !== undefined) tx = where.idx === 0 ? b.cb : b.tx[where.idx - 1];
        else if (b.cb.id === q) tx = b.cb;
        else tx = b.tx.filter(function (t) { return t.id === q; })[0];
        if (!tx) {
          out.textContent = "";
          out.appendChild(el("p", { text: where.idx !== undefined ? "Block " + where.h + " has no transaction at position " + where.idx + "."
            : "Block " + where.h + " does not hold this transaction. Either the txid is mistyped after its first 16 characters, or a reorg replaced the block it was in." }));
          return;
        }
        if (where.idx !== undefined) input.value = tx.id;
        if (location.pathname + location.search !== "/tx/" + tx.id) history.replaceState(null, "", "/tx/" + tx.id);
        document.title = "Transaction " + tx.id.slice(0, 16) + "… · cesspool.lol";
        var hero = app.querySelector(".hero");
        if (hero) { hero.querySelector("h1").textContent = "Transaction"; var lede = hero.querySelector(".lede"); if (lede) lede.remove(); }
        render(out, tx, b, cat, app.getAttribute("data-plumb"));
      });
    }).catch(function () { out.textContent = "Could not load the transaction. Try again in a minute."; });
  }

  function notFound(out, q) {
    out.textContent = "";
    out.appendChild(el("p", {}, "No transaction ", el("code", { text: q }), " in any block since the fork. ",
      "cesspool covers every block from 961640 on. A transaction still waiting in the mempool, one in a block from before 961640, or one in a block from the last few minutes is not here."));
  }

  // Your Blocks: /found/#<payout address, pool name or coinbase text>. The query lives in the fragment,
  // which the browser never sends. A text lookup downloads the whole name index; an address lookup one
  // of 256 shards picked by a hash of the address. Everything is built with createElement and text nodes.
  function foundPage(app) {
    var out = app.querySelector(".foundout"), form = app.querySelector(".foundform"), input = form.querySelector("input");
    var FORK = +app.getAttribute("data-fork"), PAGE = 100;
    var namesP = null, chunks = {};
    // A failed or missing file is an error, not an empty result; the failure is not kept, so the next try refetches.
    function names() {
      return namesP || (namesP = getJSON("/d/found.json").then(function (d) {
        if (!d) throw new Error("no index");
        d.byName = {};
        d.pools.forEach(function (p) { d.byName[p[0]] = p; });
        return d;
      }).catch(function (e) { namesP = null; throw e; }));
    }
    function chunk(k) {
      return chunks[k] || (chunks[k] = getJSON("/d/s/" + k + ".json").then(function (c) {
        if (!c) throw new Error("no chunk");
        return c;
      }).catch(function (e) { delete chunks[k]; throw e; }));
    }
    // A pool the chunk names but the cached name index does not know yet: link it the way site.py slugs it.
    function poolOf(d, name) { return d.byName[name] || [name, name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "unknown", "", []]; }
    function summaries(hs) {
      var ks = {};
      hs.forEach(function (h) { ks[Math.floor(h / 1000)] = 1; });
      return Promise.all(Object.keys(ks).map(chunk)).then(function (cs) {
        var m = {};
        cs.forEach(function (c) { Object.keys(c).forEach(function (h) { m[h] = c[h]; }); });
        return m;
      });
    }
    function undelta(d) { var acc = 0; return d.map(function (x) { acc += x; return acc; }); }
    function desc(a, b) { return b - a; }
    function current() { try { return decodeURIComponent(location.hash.slice(1)).trim(); } catch (e) { return ""; } }
    function say(text) { out.textContent = ""; out.appendChild(el("p", { cls: "muted", text: text })); }
    function go(v) {
      if (!v) return;
      if (/^\d+$/.test(v)) {
        if (+v >= FORK) location.href = "/block/" + (+v) + "/";
        else say("cesspool covers blocks from " + FORK + " on.");
        return;
      }
      if (/^[0-9a-fA-F]{64}$/.test(v)) { location.href = "/tx/" + v.toLowerCase(); return; }
      if (current() === v) run(v); else location.hash = "#" + encodeURIComponent(v);
    }
    form.addEventListener("submit", function (e) { e.preventDefault(); go(input.value.trim()); });
    window.addEventListener("hashchange", function () { run(current()); });
    run(current());

    function run(q) {
      input.value = q;
      if (!q) { out.textContent = ""; document.title = "Your blocks · cesspool.lol"; return; }
      if (/^\d+$/.test(q) || /^[0-9a-fA-F]{64}$/.test(q)) { go(q); return; }
      out.textContent = "Looking…";
      document.title = q + " · Your blocks · cesspool.lol";
      var p = isAddress(q) ? byAddress(/^bc1/i.test(q) ? q.toLowerCase() : q) : byText(q);
      p.catch(function () { say("Could not load the index. Try again in a minute."); });
    }

    function byText(q) {
      return names().then(function (d) {
        var ql = q.toLowerCase(), pools = [], texts = [], partPools = [], partTexts = [];
        d.pools.forEach(function (p) {
          var nl = p[0].toLowerCase(), e = { kind: "pool", name: p[0], pool: p, hs: undelta(p[3]) };
          if (nl === ql) pools.push(e); else if (nl.indexOf(ql) >= 0) partPools.push(e);
        });
        function text(kind, t) {
          var nl = t[0].toLowerCase(), e = { kind: kind, name: t[0], hs: undelta(t[1]) };
          // A whole tag, or one run of it: the gateway's second tag is the run after the pool's.
          if (nl === ql || nl.split("/").indexOf(ql) >= 0) texts.push(e); else if (nl.indexOf(ql) >= 0) partTexts.push(e);
        }
        d.tags.forEach(function (t) { text("tag", t); });
        d.dtags.forEach(function (t) { text("dtag", t); });
        // A pool's name wins: nearly every pool writes its own name in its coinbases too.
        if (pools.length) return show(pools[0], d);
        if (texts.length) return show(merged(q, texts), d);
        var part = partPools.concat(partTexts);
        if (part.length === 1) return show(part[0], d);
        if (!part.length) {
          say("Nothing is named " + q + ". Pool names are the ones the site shows, from Kilombino's pools list; coinbase text is matched on what the miner or pool wrote in the coinbase; an address has to be complete.");
          return null;
        }
        return choices(q, part, d);
      });
    }
    // Every tag and gateway tag that carries the text, as one result: a miner's tag turns up under
    // more than one pool's tag.
    function merged(q, texts) {
      var seen = {}, hs = [];
      texts.forEach(function (e) { e.hs.forEach(function (h) { if (!seen[h]) { seen[h] = 1; hs.push(h); } }); });
      return { kind: "text", name: q, hs: hs, parts: texts };
    }
    function choices(q, hits, d) {
      out.textContent = "";
      out.appendChild(el("p", { text: plural(hits.length, "name") + " contain " + q + ". Pick one:" }));
      var ul = el("ul", { cls: "choices" });
      hits.slice(0, 60).forEach(function (e) {
        var last = Math.max.apply(null, e.hs);
        ul.appendChild(el("li", {}, el("span", { cls: "muted small", text: KIND[e.kind] + " " }),
          el("a", { href: "#" + encodeURIComponent(e.name), text: e.name }),
          el("span", { cls: "muted", text: ": " + plural(e.hs.length, "block") + ", last " + last })));
      });
      out.appendChild(ul);
      if (hits.length > 60) out.appendChild(el("p", { cls: "muted small", text: "The first 60 of " + num(hits.length) + ". Type more of the name." }));
    }
    var KIND = { pool: "Pool", tag: "Coinbase text", dtag: "Gateway tag", text: "Coinbase text" };
    function addressLink(a) {
      return el("p", { cls: "small" }, "Sewage this address sent or got: ", el("a", { href: "/address/#" + encodeURIComponent(a), text: "Address Lookup" }), ".");
    }

    function byAddress(a) {
      return Promise.all([names(), getJSON("/d/a/" + shard(a) + ".json")]).then(function (r) {
        var d = r[0], rows = r[1] && r[1][a];
        if (!r[1]) throw new Error("no shard");
        if (!rows) {
          say("No coinbase since the fork pays " + a + ". A pool that holds rewards and pays later never puts your address in a coinbase: look the pool up by name instead. If you run a DATUM gateway, your second coinbase tag finds your blocks.");
          out.appendChild(addressLink(a));
          return null;
        }
        var paid = {};
        rows.forEach(function (x) { paid[x[0]] = x[1]; });
        return show({ kind: "addr", name: a, hs: rows.map(function (x) { return x[0]; }), paid: paid }, d);
      });
    }

    function show(e, d) {
      var hs = e.hs.slice().sort(desc);
      return summaries(hs).then(function (m) { render(e, hs.filter(function (h) { return m[h]; }), m, d); });
    }

    function pctOf(x) {
      if (!x) return "0%";
      if (x < 0.001) return "<0.1%";
      var s = (x * 100).toFixed(1) + "%";
      return x < 1 && s.indexOf("100") === 0 ? "99.9%" : s;
    }
    function btc(sats) { return (sats / 1e8).toFixed(8).replace(/(\.\d\d\d\d\d*?)0+$/, "$1"); }
    function letterOf(share, letters) {
      for (var i = 0; i < letters.length; i++) if (letters[i][0] === null || share < letters[i][0]) return letters[i];
      return letters[letters.length - 1];
    }
    function poolLink(p, via) {
      var f = document.createDocumentFragment();
      f.appendChild(el("a", { href: "/pool/" + p[1] + "/", text: p[0] }));
      if (via) f.appendChild(el("span", { cls: "muted small", text: " · DATUM miner" }));
      return f;
    }
    // What a block paying this address means, by how its pool pays: reorg.watch's reading of the
    // pool's last 20 coinbases, plus the count of the pool's blocks this address is in.
    function paidNote(g) {
      var p = g.pool, name = p[0], cls = p[2], all = p[3].length;
      if (name.indexOf("Unknown (") === 0) return "No pool is known for these blocks; the site names them by one of their payout addresses.";
      if (!all) return "";  // a name the cached index does not know yet
      var of = " This address is in " + num(g.n) + " of the " + plural(all, "block") + " under that name since the fork.";
      if (cls === "coinbase") return name + " pays its miners in the coinbase, so these blocks paid this address a share, whoever found them." + of;
      if (cls === "finder") return "Each of these blocks pays whoever found it." + of;
      if (cls === "own") return "Solo blocks, paid to the miner's own address." + of;
      if (cls === "none") return of.slice(1);
      return "A typical " + name + " block pays one or two addresses." + of;
    }

    function render(e, hs, m, d) {
      out.textContent = "";
      if (!hs.length) { say("The summaries for the blocks of " + e.name + " are not published yet. Try again in a minute."); return; }
      var w = 0, sw = 0, dirty = 0, pristine = 0, sats = 0, byPool = {}, order = [];
      hs.forEach(function (h) {
        var s = m[h], p = poolOf(d, s[5]);
        w += s[3]; sw += s[4]; if (s[2]) dirty++; if (s[1] === "pristine") pristine++;
        var g = byPool[p[0]];
        if (!g) { g = byPool[p[0]] = { pool: p, n: 0, via: 0, sats: 0 }; order.push(g); }
        g.n++; if (s[6]) g.via++;
        if (e.paid) { g.sats += e.paid[h] || 0; sats += e.paid[h] || 0; }
      });
      order.sort(function (a, b) { return b.n - a.n; });
      var share = w ? sw / w : 0, L = letterOf(share, d.letters), last = hs[0];
      var head = el("div", { cls: "found" });
      var title = { pool: "Mined through ", text: "Coinbase text ", addr: "Paid to " }[e.kind];
      head.appendChild(el("h2", { cls: e.kind === "addr" ? "addr" : "" }, title, el(e.kind === "pool" ? "span" : "code", { text: e.name })));
      var lede = el("p", { cls: "muted" });
      if (e.kind === "pool") {
        lede.appendChild(document.createTextNode(plural(hs.length, "block") + " since the fork, the last " + last + ", " + when(m[last][0]) + ". "));
        var via = order.length ? order[0].via : 0;
        if (via) lede.appendChild(document.createTextNode(num(via) + " of them " + (via === 1 ? "was built by a DATUM miner's own gateway" : "were built by DATUM miners' own gateways") + " with the pool upstream, so the Hall of Shame counts " + (via === 1 ? "it" : "them") + " under DATUM miners via " + e.name + ". "));
        lede.appendChild(el("a", { href: "/pool/" + e.pool[1] + "/", text: "Inspection report for " + e.name }));
      } else if (e.kind === "text") {
        lede.appendChild(document.createTextNode(plural(hs.length, "block") + " since the fork carry it in the coinbase, the last " + last + ", " + when(m[last][0]) + ". Anyone can write any text in a coinbase, so a tag is a claim, not proof."));
      } else {
        lede.appendChild(document.createTextNode(plural(hs.length, "block") + " since the fork pay this address in the coinbase, " + btc(sats) + " BTC in all, the last " + last + ", " + when(m[last][0]) + "."));
      }
      head.appendChild(lede);
      var tiles = el("div", { cls: "tiles" });
      tiles.appendChild(el("div", { cls: "tile" }, el("div", { cls: "v" }, el("span", { cls: "letter sm gr-" + L[1], text: L[1] })), el("div", { cls: "l", text: L[2] }), el("div", { cls: "s", text: "graded like a pool, over these blocks" })));
      tiles.appendChild(el("div", { cls: "tile" }, el("div", { cls: "v" + (sw ? " g-raw" : ""), text: pctOf(share) }), el("div", { cls: "l", text: "of their block space is sewage" })));
      tiles.appendChild(el("div", { cls: "tile" }, el("div", { cls: "v", text: num(hs.length) }), el("div", { cls: "l", text: "blocks since the fork" }), el("div", { cls: "s", text: num(dirty) + " with sewage, " + num(pristine) + " pristine" })));
      if (e.kind === "addr") tiles.appendChild(el("div", { cls: "tile" }, el("div", { cls: "v", text: btc(sats) }), el("div", { cls: "l", text: "BTC paid to it in coinbases" })));
      head.appendChild(tiles);
      var counted = hs.length === 1 ? "the one block" + (pristine ? ", a pristine one" : "")
        : "all " + plural(hs.length, "block") + (pristine === hs.length ? ", all of them pristine"
          : pristine ? ", the " + num(pristine) + " pristine " + (pristine === 1 ? "one" : "ones") + " included" : ", none of them pristine");
      head.appendChild(el("p", { cls: "small muted" }, pctOf(share) + " is the weight of the sewage in these blocks divided by the weight of " + counted + ". ",
        el("a", { href: "/about/#pools", text: "How pool grades work" }), "."));
      if (e.kind !== "pool") {
        var pt = el("table"), tr = el("tr", {}, el("th", { text: "Pool" }), el("th", { cls: "r", text: "Blocks" }));
        if (e.kind === "addr") { tr.appendChild(el("th", { cls: "r", text: "BTC" })); tr.appendChild(el("th", { text: "What a block here means" })); }
        pt.appendChild(tr);
        order.forEach(function (g) {
          var row = el("tr", {}, el("td", {}, poolLink(g.pool, g.via === g.n)), el("td", { cls: "r num", text: num(g.n) }));
          if (e.kind === "addr") { row.appendChild(el("td", { cls: "r num", text: btc(g.sats) })); row.appendChild(el("td", { cls: "small", text: paidNote(g) })); }
          pt.appendChild(row);
        });
        head.appendChild(el("h3", { text: e.kind === "addr" ? "By pool" : "Mined through" }));
        head.appendChild(el("div", { cls: "tw" }, pt));
      }
      var copy = el("button", { cls: "copy", text: "Copy share link" });
      copy.addEventListener("click", function () {
        if (!navigator.clipboard) return;
        navigator.clipboard.writeText(location.href).then(function () { copy.textContent = "Copied"; setTimeout(function () { copy.textContent = "Copy share link"; }, 1400); }, function () {});
      });
      head.appendChild(el("p", { cls: "small" }, copy));
      if (e.kind === "addr") head.appendChild(addressLink(e.name));
      out.appendChild(head);
      // The blocks, newest first, PAGE at a time.
      var t = el("table"), th = el("tr", {}, el("th", { text: "Block" }), el("th", { text: "Time" }), el("th", { text: "Pool" }), el("th", { text: "Grade" }),
        el("th", { cls: "r", text: "Sewage" }), el("th", { cls: "r", text: "Sewage txs" }));
      if (e.paid) th.appendChild(el("th", { cls: "r", text: "Paid BTC" }));
      t.appendChild(th);
      var shown = 0, more = el("button", { cls: "btn ghost", text: "" });
      function page() {
        hs.slice(shown, shown + PAGE).forEach(function (h) {
          var s = m[h], p = poolOf(d, s[5]), sh = s[3] ? s[4] / s[3] : 0;
          var row = el("tr", {}, el("td", {}, el("a", { href: "/block/" + h + "/", text: String(h) })), el("td", { text: when(s[0]) }), el("td", {}, poolLink(p, s[6])),
            el("td", {}, el("span", { cls: "stamp sm g-" + s[1], text: d.grades[s[1]] || s[1] })),
            el("td", { cls: "r num", text: s[2] ? pctOf(sh) : "" }), el("td", { cls: "r num", text: s[2] ? num(s[2]) : "" }));
          if (e.paid) row.appendChild(el("td", { cls: "r num", text: btc(e.paid[h] || 0) }));
          t.appendChild(row);
        });
        shown = Math.min(hs.length, shown + PAGE);
        more.textContent = "Show " + num(Math.min(PAGE, hs.length - shown)) + " more";
        more.hidden = shown >= hs.length;
      }
      more.addEventListener("click", page);
      page();
      out.appendChild(el("h3", { text: "Blocks" }));
      out.appendChild(el("div", { cls: "tw" }, t));
      out.appendChild(el("p", { style: "margin-top:12px" }, more));
    }
  }

  // Address Lookup (/address/#<address>): the rows address.py writes to /d/w/<shard>.json, one per sewage
  // transaction the address took part in: [height, time, txid, roles, type]. Roles is a bit field.
  function addressPage(app) {
    var out = app.querySelector(".addrout"), form = app.querySelector("form"), input = form.querySelector("input");
    var FORK = +app.getAttribute("data-fork"), PAGE = 100, TYPES = JSON.parse(app.getAttribute("data-types") || "{}");
    var SENT = 1, RUNES = 2, BTC = 4, XCP = 8;
    var ROLES = [[SENT, "Sent", "n"], [RUNES, "Runes sent here", "p"], [XCP, "Counterparty receiver", "p"], [BTC, "Got bitcoin", "a"]];
    function current() { try { return decodeURIComponent(location.hash.slice(1)).trim(); } catch (e) { return ""; } }
    function say(text) { out.textContent = ""; out.appendChild(el("p", { cls: "muted", text: text })); }
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var v = input.value.trim();
      if (!v) return;
      if (current() === v) run(v); else location.hash = "#" + encodeURIComponent(v);
    });
    window.addEventListener("hashchange", function () { run(current()); });
    run(current());

    function run(q) {
      input.value = q;
      if (!q) { out.textContent = ""; document.title = "Address lookup · cesspool.lol"; return; }
      if (!isAddress(q)) {
        out.textContent = "";
        out.appendChild(el("p", { cls: "muted" }, "That is not a Bitcoin address. Your Blocks finds block heights, transaction ids, pool names and coinbase tags: ",
          el("a", { href: "/found/#" + encodeURIComponent(q), text: "look it up there" }), "."));
        return;
      }
      var a = /^bc1/i.test(q) ? q.toLowerCase() : q;
      out.textContent = "Looking…";
      document.title = a + " · Address lookup · cesspool.lol";
      checksum(a).then(function (ok) {
        if (!ok) { say("That address does not check out: a character is wrong, missing or extra somewhere."); return; }
        return Promise.all([getJSON("/d/w/" + shard(a) + ".json"), getJSON("/d/a/" + shard(a) + ".json")]).then(function (r) {
          if (!r[0] || !r[1]) throw new Error("no shard");
          render(a, r[0][a] || [], r[1][a] || []);
        });
      }).catch(function () { say("Could not load the index. Try again in a minute."); });
    }
    // True when the address's own checksum holds: bech32 for version 0, bech32m after it (BIP173, BIP350),
    // or base58check's double SHA-256. A browser without crypto.subtle skips the base58 check.
    function checksum(a) {
      var i, j, b;
      if (/^bc1/.test(a)) {
        var C = "qpzry9x8gf2tvdw0s3jn54khce6mua7l", G = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3];
        var v = [3, 3, 0, 2, 3], chk = 1;  // "bc", expanded
        for (i = 3; i < a.length; i++) v.push(C.indexOf(a[i]));
        for (i = 0; i < v.length; i++) {
          b = chk >>> 25;
          chk = ((chk & 0x1ffffff) << 5) ^ v[i];
          for (j = 0; j < 5; j++) if ((b >>> j) & 1) chk ^= G[j];
        }
        return Promise.resolve((chk >>> 0) === (v[5] === 0 ? 1 : 0x2bc830a3));
      }
      var A = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz", n = [];  // little-endian bytes
      for (i = 0; i < a.length; i++) {
        var carry = A.indexOf(a[i]);
        for (j = 0; j < n.length; j++) { carry += n[j] * 58; n[j] = carry & 255; carry >>= 8; }
        while (carry) { n.push(carry & 255); carry >>= 8; }
      }
      for (i = 0; i < a.length && a[i] === "1"; i++) n.push(0);
      n.reverse();
      if (n.length !== 25) return Promise.resolve(false);
      if (!(window.crypto && crypto.subtle)) return Promise.resolve(true);
      return crypto.subtle.digest("SHA-256", new Uint8Array(n.slice(0, 21))).then(function (h) { return crypto.subtle.digest("SHA-256", h); }).then(function (h) {
        h = new Uint8Array(h);
        for (var k = 0; k < 4; k++) if (h[k] !== n[21 + k]) return false;
        return true;
      });
    }
    function chips(r) {
      var f = document.createDocumentFragment();
      ROLES.forEach(function (x) { if (r & x[0]) f.appendChild(el("span", { cls: "chip " + x[2], text: x[1] })); });
      return f;
    }
    function render(a, rows, paid) {
      out.textContent = "";
      rows = rows.slice().sort(function (x, y) { return y[0] - x[0] || (x[2] < y[2] ? -1 : 1); });
      var count = {}, all = 0;
      ROLES.forEach(function (x) { count[x[0]] = 0; });
      rows.forEach(function (x) { all |= x[3]; ROLES.forEach(function (y) { if (x[3] & y[0]) count[y[0]]++; }); });
      var head = el("div", { cls: "found" });
      head.appendChild(el("h2", { cls: "addr" }, "Address ", el("code", { text: a })));
      if (!rows.length) {
        if (a === "bc1pfeessrawgf") head.appendChild(el("p", {}, "This is the pay-to-anchor address, which anyone can spend, so this page leaves it out."));
        else head.appendChild(el("p", {}, "No sewage transaction since block " + FORK + " spent from this address, paid it, or pointed runes or a Counterparty enhanced send at it, " +
          "apart from outputs that carry the data itself and pay-to-anchor outputs, which this page leaves out."));
      } else {
        var tiles = el("div", { cls: "tiles" });
        ROLES.forEach(function (x) {
          if (count[x[0]]) tiles.appendChild(el("div", { cls: "tile" }, el("div", { cls: "v", text: num(count[x[0]]) }), el("div", { cls: "l", text: x[1] }),
            el("div", { cls: "s", text: (count[x[0]] === 1 ? "sewage transaction" : "sewage transactions") + " since the fork" })));
        });
        head.appendChild(tiles);
        var why;
        if (all & SENT) why = "Its owner took part in " + plural(count[SENT], "sewage transaction") + (count[SENT] === 1 ? ": it spent a coin from this address." : ": each one spent a coin from this address.");
        else if (all & (RUNES | XCP)) why = "This address spent from none of these transactions: other addresses made them.";
        else why = "The site found no runes or Counterparty token sent to this address in these transactions, only payments. A payment alone says nothing about the owner: swap services, exchanges and anyone being paid end up here.";
        head.appendChild(el("p", {}, why));
      }
      if (paid.length) {
        var sats = 0;
        paid.forEach(function (x) { sats += x[1]; });
        head.appendChild(el("p", {}, "Coinbases pay this address in " + plural(paid.length, "block") + " since the fork, " + (sats / 1e8).toFixed(8).replace(/(\.\d\d\d\d\d*?)0+$/, "$1") + " BTC in all. ",
          el("a", { href: "/found/#" + encodeURIComponent(a), text: "Those blocks on Your Blocks" }), "."));
      }
      var copy = el("button", { cls: "copy", text: "Copy share link" });
      copy.addEventListener("click", function () {
        if (!navigator.clipboard) return;
        navigator.clipboard.writeText(location.href).then(function () { copy.textContent = "Copied"; setTimeout(function () { copy.textContent = "Copy share link"; }, 1400); }, function () {});
      });
      head.appendChild(el("p", { cls: "small" }, copy));
      out.appendChild(head);
      if (!rows.length) return;
      // The transactions, newest first, PAGE at a time.
      var t = el("table");
      t.appendChild(el("tr", {}, el("th", { text: "Block" }), el("th", { text: "Time" }), el("th", { text: "This address" }), el("th", { text: "Kind" }), el("th", { text: "Transaction" })));
      var shown = 0, more = el("button", { cls: "btn ghost", text: "" });
      function page() {
        rows.slice(shown, shown + PAGE).forEach(function (x) {
          t.appendChild(el("tr", {}, el("td", {}, el("a", { href: "/block/" + x[0] + "/", text: String(x[0]) })), el("td", { text: when(x[1]) }),
            el("td", {}, chips(x[3])), el("td", { text: TYPES[x[4]] || x[4] }),
            el("td", { cls: "mono small" }, el("a", { href: "/tx/" + x[2], text: x[2].slice(0, 16) + "…" }))));
        });
        shown = Math.min(rows.length, shown + PAGE);
        more.textContent = "Show " + num(Math.min(PAGE, rows.length - shown)) + " more";
        more.hidden = shown >= rows.length;
      }
      more.addEventListener("click", page);
      page();
      out.appendChild(el("h3", { text: "Sewage transactions" }));
      out.appendChild(el("div", { cls: "tw" }, t));
      out.appendChild(el("p", { style: "margin-top:12px" }, more));
    }
  }

  function shape(tx) {
    var nIn = tx.i.length, pays = tx.o.filter(function (o) { return o.t !== "nulldata"; }), nOut = pays.length;
    var hasNote = tx.o.length !== nOut;
    if (!hasNote && ((nIn >= 3 && nOut === 1) || (nIn >= 10 && nOut === 2))) {
      var dust = tx.i.filter(function (i) { return i.a <= 1000; }).length;
      var s = "Spends " + num(nIn) + " outputs into " + num(nOut) + (nOut === 1 ? ". Wallets do this to merge coins; it" : ". It") + " leaves the UTXO set " + num(nIn - nOut) + " entries smaller.";
      if (dust * 2 >= nIn) s += " " + num(dust) + " of the inputs hold 1,000 sat or less, small coins that would otherwise stay in every node's UTXO set.";
      return ["Consolidation", s];
    }
    if (nOut >= 5 && nIn <= Math.max(2, nOut / 2)) return ["Batch payment", "Pays " + plural(nOut, "output") + " from " + plural(nIn, "input") + " in one transaction."];
    return ["Payment", "Spends " + plural(nIn, "input") + " into " + plural(nOut, "output") + "."];
  }

  function stamp(text, color) { var s = el("span", { cls: "stamp sm", text: text }); if (color) s.style.color = color; return s; }

  // The same regular expression as classify.DATA_REASONS: the reasons that mean "carries data".
  var DATA_REASON = /^(txn-datacarrier-|tokens-|parasite-|bare-datacarrier|multi-op-return|bare-multisig|bad-txns-input-.*datacarrier|bad-witness-.*datacarrier)/;
  function sourceLink(cat, o) {
    var s = cat.sources && cat.sources[o];
    if (!s) return null;
    var f = document.createDocumentFragment();
    f.appendChild(document.createTextNode(" ("));
    f.appendChild(el("a", { href: s[1], text: s[0] }));
    f.appendChild(document.createTextNode(")"));
    return f;
  }
  // One line per reason: the code, what it means, the option behind it. dc is the policy's
  // [OP_RETURN bytes, other bytes] count, shown on the data-carrier reasons.
  function ruleList(cat, rs, dc, k) {
    var ul = el("ul", { cls: "rules" });
    rs.forEach(function (r) {
      var rule = (cat.rules && cat.rules[r]) || ["", null];
      // The size reason names the profile's own -datacarriersize default: Knots 83, Plumb 42
      if (r === "txn-datacarrier-exceeded" && cat.dcsize && cat.dcsize[k])
        rule = ["data counted, over the " + cat.dcsize[k] + "-byte allowance", "-datacarriersize=" + cat.dcsize[k]];
      var words = rule[0];
      if (dc && r === "txn-datacarrier-nonstandard") words = num(dc[1]) + " B of " + words;
      else if (dc && r === "txn-datacarrier-exceeded") words = num(dc[0] + dc[1]) + " B of " + words;
      var li = el("li", {}, el("code", { text: r }));
      if (words) { li.appendChild(document.createTextNode(" ")); li.appendChild(prose(words)); }
      if (rule[1]) { li.appendChild(document.createTextNode(" ")); li.appendChild(el("span", { cls: "opt", text: rule[1] })); }
      ul.appendChild(li);
    });
    return ul;
  }
  // Plumb's own filters behind a refusal, most bytes first: those measured in fc, plus any a reason names.
  // Knots 29.5.1 applies the other measured rules itself (cat.knots_rules), knots#470's recount (cat.recount)
  // included, as part of its unproven-key rule, so they are not Plumb's own.
  function plumbOwn(cat, tx, dataRs) {
    var fc = tx.fc || {}, options = cat.plumb_own || cat.plumb_options || [];
    var own = Object.keys(fc).filter(function (o) { return options.indexOf(o) >= 0 && fc[o]; });
    dataRs.forEach(function (r) {
      var rule = cat.rules && cat.rules[r];
      if (rule && rule[1] && options.indexOf(rule[1]) >= 0 && own.indexOf(rule[1]) < 0) own.push(rule[1]);
    });
    own.sort(function (a, b) { return (fc[b] || 0) - (fc[a] || 0); });
    return own;
  }
  // How a refusal sentence names one of Plumb's own filters.
  function ownName(cat, o) {
    var f = document.createDocumentFragment();
    f.appendChild(el("code", { text: o }));
    return f;
  }
  // The bytes Knots' rule o counts, as Plumb measured it. Plumb's -rejectfakemultisig count holds its recount
  // from verified keys too, and Knots counts the same keys since 29.5.1 (knots#470).
  // Plumb's count for a rule in cat.knots_ahead holds what that pull request adds, which Knots does not count.
  function knotsBytes(cat, fc, o) {
    var a = cat.knots_ahead || {};
    return (fc[o] || 0) - Object.keys(a).filter(function (pr) { return a[pr][0] === o; })
      .reduce(function (t, pr) { return t + (fc[pr] || 0); }, 0);
  }
  // [rule, pull request, url, bytes] for each pull request Plumb carries ahead of Knots that adds bytes to this count
  // (site.py ahead), and its sentence for a by-line (site.py ahead_sentence)
  function ahead(cat, fc) {
    var a = cat.knots_ahead || {};
    return Object.keys(a).filter(function (pr) { return (fc[pr] || 0) > 0; })
      .map(function (pr) { return [a[pr][0], pr, a[pr][1], fc[pr]]; });
  }
  function aheadSentences(cat, fc, also, box) {
    ahead(cat, fc).forEach(function (x) {
      box.appendChild(text(" " + cat.plumb + (also ? " also" : "") + " carries "));
      box.appendChild(el("a", { href: x[2], text: x[1] }));
      box.appendChild(text(", which " + cat.knots_name + " does not: it makes "));
      box.appendChild(el("code", { text: x[0] }));
      box.appendChild(text(" count " + num(x[3]) + " B more here."));
    });
  }
  // The bytes -rejectbpub and -rejectunprovenkeys count between them (site.py group_bytes, cat.bpub_group), and how a
  // by-line names the two (group_name) and says what they count (group_sentence)
  function groupBytes(cat, fc) {
    var g = cat.bpub_group;
    return g && fc[g[0]] > 0 ? fc[g[0]] : 0;
  }
  function groupName(cat, box) {
    var g = cat.bpub_group;
    box.appendChild(el("code", { text: "-rejectbpub" }));
    var s = sourceLink(cat, "-rejectbpub"); if (s) box.appendChild(s);
    box.appendChild(text(", which " + cat.plumb + " carries with "));
    box.appendChild(el("a", { href: g[2], text: g[1] }));
    box.appendChild(text(", and Plumb's own "));
    box.appendChild(el("code", { text: "-rejectunprovenkeys" }));
  }
  function groupSentence(cat, fc, box) {
    var b = groupBytes(cat, fc);
    if (!b) return;
    box.appendChild(text(" "));
    groupName(cat, box);
    box.appendChild(text(" count " + num(b) + " B here between them."));
  }
  // The source link of Knots' rule o, with knots#470 beside knots#422 where the recount counted bytes
  // (site.py knots_source).
  function knotsSource(cat, fc, o) {
    var s = cat.knots_source && cat.knots_source[o];
    if (!(o === "-rejectfakemultisig" && cat.recount && fc[cat.recount[0]] && s)) return sourceLink(cat, o);
    var f = document.createDocumentFragment();
    f.appendChild(text(" ("));
    f.appendChild(el("a", { href: s[1], text: s[0] }));
    f.appendChild(text(", "));
    f.appendChild(el("a", { href: cat.recount[1], text: cat.recount[0] }));
    f.appendChild(text(")"));
    return f;
  }
  // Knots' own data-counting rules behind a refusal, most bytes first, as the engine measured them.
  function knotsMeasured(cat, tx) {
    var fc = tx.fc || {};
    return (cat.knots_rules || []).filter(function (o) { return knotsBytes(cat, fc, o); })
      .sort(function (a, b) { return knotsBytes(cat, fc, b) - knotsBytes(cat, fc, a); });
  }
  function text(s) { return document.createTextNode(s); }
  // Whether a transaction's record has Knots counting data in it (site.py knots_counts).
  function knotsCounts(tx) {
    var dc = tx.dc && tx.dc.knots;
    return !!(dc && dc[0] + dc[1] > 0);
  }
  // Whether a transaction's record has Knots counting data in it or giving a reason (site.py knots_acts).
  function knotsActs(tx) {
    return !!((tx.x && tx.x.knots && tx.x.knots.length) || knotsCounts(tx));
  }
  // For a transaction this software relays: the settings whose value would refuse it. The engine found
  // each value by rerunning the policy checks with that one setting changed (tx.fx); a setting no value
  // of refuses it is left out.
  function refuseWith(cat, tx, k, counted) {
    var fix = tx.fx && tx.fx[k];
    if (!fix) return null;
    var lim = cat.limits || {}, box = el("div", { cls: "by" }), parts = [];
    var conf = function (r) { return "0." + ("00000000" + r).slice(-8); };
    if ("dcs" in fix) {
      var f = document.createDocumentFragment();
      if (fix.dcs === 0) f.appendChild(el("code", { text: "datacarrier=0" }));
      else { f.appendChild(el("code", { text: "datacarriersize=" + fix.dcs })); f.appendChild(text(" or lower")); }
      f.appendChild(text(" (counts " + num(counted) + " B; default " + (lim.dcsize || {})[k] + ")"));
      parts.push(f);
    }
    if ("mss" in fix) {
      var g = document.createDocumentFragment();
      g.appendChild(el("code", { text: "maxscriptsize=" + fix.mss }));
      g.appendChild(text(" or lower (default " + num(lim.mss) + "; it also refuses every ordinary multisig spend bigger than that, "));
      g.appendChild(el("a", { href: "/check/#fake-multisig", text: "see why" }));
      g.appendChild(text(")"));
      parts.push(g);
    }
    if ("bpss" in fix) {
      var b = document.createDocumentFragment();
      b.appendChild(el("code", { text: "bytespersigopstrict=" + fix.bpss }));
      b.appendChild(text((fix.bpss < lim.bpss_max ? " or higher" : "") + " (default " + lim.bpss + "; it can refuse some wide multisig too)"));
      parts.push(b);
    }
    if ("dust" in fix) {
      // The dust line depends on the output type, so name the output the engine saw fall under it
      var h = document.createDocumentFragment(), o = (fix.dusti !== undefined && tx.o && tx.o[fix.dusti]) || null;
      var kind = o ? (SHORT[o.t] || o.t) : null, which = o ? "a " + kind + " output of " + num(o.a) + " sat" : "one of its outputs";
      if (fix.dust === lim.dust + 1) {
        h.appendChild(text("any ")); h.appendChild(el("code", { text: "dustrelayfee" }));
        h.appendChild(text(" above the default " + conf(lim.dust) + " (" + which + " sits on the dust line)"));
      } else {
        h.appendChild(el("code", { text: "dustrelayfee=" + conf(fix.dust) }));
        h.appendChild(text(" or higher (default " + conf(lim.dust) + "), which makes " + which + " dust" + (kind ? ", and every " + kind + " output that small with it" : "")));
      }
      parts.push(h);
    }
    if (parts.length) {
      box.appendChild(text("Would refuse it with: "));
      parts.forEach(function (p, i) { if (i) box.appendChild(text("; ")); box.appendChild(p); });
      box.appendChild(text("."));
      return box;
    }
    // Name Plumb's filter only when Plumb refuses the transaction; fc alone measures bytes
    var plumbAll = (tx.x && tx.x.plumb) || [], plumbRs = plumbAll.filter(function (r) { return DATA_REASON.test(r); });
    var own = k === "knots" && plumbAll.length ? plumbOwn(cat, tx, plumbRs) : [];
    var ah = k === "knots" && plumbAll.length ? ahead(cat, tx.fc || {}) : [];
    // the two rules of cat.bpub_group count as two for the verb (site.py refuse_with)
    var group = k === "knots" && plumbAll.length && groupBytes(cat, tx.fc || {}) > 0;
    box.appendChild(text("No ")); box.appendChild(el("code", { text: "datacarriersize" }));
    box.appendChild(text(", no ")); box.appendChild(el("code", { text: "maxscriptsize" }));
    box.appendChild(text(" of " + lim.mss_floor + " or more, no ")); box.appendChild(el("code", { text: "bytespersigopstrict" }));
    box.appendChild(text(" up to " + lim.bpss_max + " and no ")); box.appendChild(el("code", { text: "dustrelayfee" }));
    box.appendChild(text(" up to " + conf(lim.dust_max) + " refuses it."));
    if (own.length || ah.length || group) {
      box.appendChild(text(" " + cat.plumb + "'s "));
      own.forEach(function (o, i) { if (i) box.appendChild(text(", ")); box.appendChild(ownName(cat, o)); });
      ah.forEach(function (x, i) {
        if (own.length || i) box.appendChild(text(", "));
        box.appendChild(el("code", { text: x[0] })); box.appendChild(text(" with ")); box.appendChild(el("a", { href: x[2], text: x[1] }));
      });
      if (group) {
        if (own.length || ah.length) box.appendChild(text(", "));
        var g = cat.bpub_group;
        box.appendChild(el("code", { text: "-rejectbpub" })); box.appendChild(text(" with ")); box.appendChild(el("a", { href: g[2], text: g[1] }));
        box.appendChild(text(" and ")); box.appendChild(el("code", { text: "-rejectunprovenkeys" }));
      }
      box.appendChild(text(own.length + ah.length + (group ? 2 : 0) > 1 ? " do." : " does."));
    }
    return box;
  }
  // What a Plumb refusal rests on: its own filters, each measured with that filter alone off, or Knots' rules.
  function plumbBy(cat, tx, dataRs) {
    var knots = (tx.x && tx.x.knots) || [], fc = tx.fc || {}, dc = tx.dc || {};
    var sum = function (a) { return (a || [0, 0]).reduce(function (x, y) { return x + y; }, 0); };
    // p83: Plumb's reasons at Knots' 83-byte -datacarriersize, there when its 42-byte default changes them
    var by42 = Array.isArray(tx.p83), dcs = cat.dcsize || {};
    var size42 = function (box) {
      box.appendChild(document.createTextNode(cat.plumb + "'s default "));
      box.appendChild(el("code", { text: "datacarriersize=" + dcs.plumb }));
    };
    if (by42) {
      dataRs = dataRs.filter(function (r) { return r !== "txn-datacarrier-exceeded"; });
      if (!dataRs.length) {
        var only = el("div", { cls: "by" }, "Refused by ");
        size42(only);
        only.appendChild(document.createTextNode(": it counts " + num(sum(dc.plumb)) + " B. Knots' default is " + dcs.knots + (knots.length ? "." : ", so stock Knots relays it.")));
        return only;
      }
    }
    var also = function (box) {
      if (!by42) return;
      box.appendChild(document.createTextNode(" It is also over "));
      size42(box);
      box.appendChild(document.createTextNode("; Knots' is " + dcs.knots + "."));
    };
    var added = sum(dc.plumb) - sum(dc.knots);
    var own = plumbOwn(cat, tx, dataRs);
    var parts = own.map(function (o) {
      var f = document.createDocumentFragment();
      f.appendChild(ownName(cat, o));
      if (fc[o]) f.appendChild(document.createTextNode(" counts " + num(fc[o]) + " B"));
      var s = sourceLink(cat, o); if (s) f.appendChild(s);
      return f;
    });
    // Two filters covering the same bytes: neither changes the count alone, together they do.
    var ownMeasured = Object.keys(fc).some(function (o) { return (cat.plumb_own || []).indexOf(o) >= 0; });
    if (added > 0 && !ownMeasured && !ahead(cat, fc).length && !groupBytes(cat, fc)) parts.push(document.createTextNode("its filters together count " + num(added) + " B that Knots does not"));
    var box = el("div", { cls: "by" }), knotsRefuses = knots.some(function (r) { return DATA_REASON.test(r); });
    // Knots' own rules, with the bytes each one counts where the engine measured them
    var krules = function (b) {
      var ks = knotsMeasured(cat, tx);
      b.appendChild(document.createTextNode(ks.length ? "Knots' rules refuse it: " : "Knots' rules refuse it."));
      ks.forEach(function (o, i) {
        if (i) b.appendChild(document.createTextNode("; "));
        // a rule Knots applies with no switch goes by its name: the switch is Plumb's (site.py plumb_by)
        var nm = (cat.knots_no_switch || []).indexOf(o) >= 0 && (cat.knots_rule_names || {})[o];
        b.appendChild(nm ? document.createTextNode(nm) : el("code", { text: o })); b.appendChild(document.createTextNode(" counts " + num(knotsBytes(cat, fc, o)) + " B"));
        var s = knotsSource(cat, fc, o); if (s) b.appendChild(s);
      });
      if (ks.length) b.appendChild(document.createTextNode("."));
    };
    if (!parts.length) {
      if (knotsRefuses) { krules(box); aheadSentences(cat, fc, true, box); groupSentence(cat, fc, box); box.appendChild(document.createTextNode(" None of Plumb's own filters is needed here.")); also(box); return box; }
      if (ahead(cat, fc).length || groupBytes(cat, fc)) { box.appendChild(text(cat.knots_name + " relays it.")); aheadSentences(cat, fc, false, box); groupSentence(cat, fc, box); also(box); return box; }
      box.appendChild(document.createTextNode("Knots relays it; the refusal comes from rules Knots does not have: "));
      dataRs.filter(function (r) { return knots.indexOf(r) < 0; }).forEach(function (r, i) { if (i) box.appendChild(document.createTextNode(", ")); box.appendChild(el("code", { text: r })); });
      box.appendChild(document.createTextNode("."));
      also(box);
      return box;
    }
    if (knotsRefuses) { krules(box); aheadSentences(cat, fc, true, box); groupSentence(cat, fc, box); box.appendChild(document.createTextNode(" Plumb's own filters add: ")); }
    else box.appendChild(document.createTextNode("Refused by Plumb's own filters: "));
    parts.forEach(function (p, i) { if (i) box.appendChild(document.createTextNode("; ")); box.appendChild(p); });
    box.appendChild(document.createTextNode("."));
    if (!knotsRefuses) { aheadSentences(cat, fc, true, box); groupSentence(cat, fc, box); }
    also(box);
    return box;
  }
  function verdicts(tx, cat, plumb, mode) {
    // On spam, relaying is the failure; on a normal transaction or a refusal that is not spam, refusing is.
    // On a small note neither is ("neutral"): it is data, inside the room the defaults leave.
    if (tx.e) return el("p", { cls: "note", text: "No verdicts: the policy check did not run on this transaction." });
    var box = el("div", { cls: "verd" + (mode ? " " + mode : "") });
    cat.verdicts.forEach(function (v) {
      var k = v[0], name = v[1];
      var rs = (tx.x && tx.x[k]) || [], dc = tx.dc && tx.dc[k], total = dc ? dc[0] + dc[1] : 0;
      var cell = el("div", { cls: k === "plumb" ? "plumb" : "" }, el("div", { cls: "who", text: name }));
      if (rs.length) {
        var dataRs = rs.filter(function (r) { return DATA_REASON.test(r); });
        cell.appendChild(el("span", { cls: "stop", text: "Refuses it" }));
        cell.appendChild(ruleList(cat, rs, dc, k));
        if (!dataRs.length) cell.appendChild(el("div", { cls: "by", text: "Not a data rule." }));
        else if (k === "plumb") cell.appendChild(plumbBy(cat, tx, dataRs));
      } else {
        cell.appendChild(el("span", { cls: "pass", text: "Relays and mines it" }));
        var text = k === "plumb" && tx.m ? "this one gets past its filters" : "no rule matches";
        text += total ? "; counts " + num(total) + " B of data" + (cat.dcsize && cat.dcsize[k] ? ", inside the " + cat.dcsize[k] + "-byte allowance" : "") : ", no data counted";
        cell.appendChild(el("div", { cls: "why", text: text }));
        var rw = refuseWith(cat, tx, k, total);
        if (rw) cell.appendChild(rw);
      }
      box.appendChild(cell);
    });
    return box;
  }

  function wsText(ws) {
    if (!ws || !ws.length) return "none";
    var sum = ws.reduce(function (a, b) { return a + b; }, 0);
    return plural(ws.length, "item") + ", " + num(sum) + " B";
  }

  var COMPACT = 10;
  function ioTable(rows, kind, full) {
    var t = el("table", { cls: "iot" });
    var head = kind === "in" ? ["", "Amount", "Type", "Address", "Spent by", "Witness", "Data"] : ["", "Amount", "Type", "Address or note", "Data"];
    t.appendChild(el("tr", {}, ...head.map(function (h, i) { return el("th", { cls: i === 1 || i === head.length - 1 ? "r" : "", text: h }); })));
    var groups = [];
    if (full) groups = rows.map(function (r, i) { return { r: r, n: 1, idx: i, ads: {} }; });
    else {
      // Rows that differ only in address collapse into one, with the number of addresses.
      var seen = {};
      rows.forEach(function (r, i) {
        var key = [r.a, r.t, r.sp, (r.ws || []).join(","), r.d || 0, r.l || "", r.hid || 0].join("|");
        if (!seen[key]) { seen[key] = { r: r, n: 0, idx: i, ads: {} }; groups.push(seen[key]); }
        seen[key].n++;
        if (r.ad) seen[key].ads[r.ad] = 1;
      });
    }
    var shown = full ? groups : groups.slice(0, COMPACT);
    shown.forEach(function (g) {
      var r = g.r, data = r.d ? el("span", { cls: "db", text: num(r.d) + " B" + (g.n > 1 ? " each" : "") }) : el("span", { cls: "x", text: r.t === "nulldata" ? num(r.n) + " B note" : r.hid ? "not counted" : "none" });
      var where;
      if (r.t === "nulldata") where = el("span", { text: r.l || "OP_RETURN" });
      else if (r.hid === 1) where = el("span", { cls: "x", text: "address hidden: counted as data" });
      else if (r.hid) where = el("span", { cls: "x", text: "address hidden: other " + short(r.t) + " outputs in this transaction carry data" });
      else if (Object.keys(g.ads).length > 1) where = el("span", { cls: "x", text: num(Object.keys(g.ads).length) + " different addresses" });
      else if (r.ad) where = el("span", { cls: "mono ad", text: r.ad });
      else where = el("span", { cls: "x", text: "no address" });
      if (kind === "in" && full && r.p) {
        var pv = r.p.split(":");
        where = el("span", {}, where, el("br"), el("span", { cls: "x" }, "from ", el("a", { href: "/tx/" + pv[0], cls: "mono", text: pv[0].slice(0, 12) + "…:" + pv[1] })));
      }
      var cells = [el("td", { cls: "x", text: g.n > 1 ? "×" + num(g.n) : "#" + g.idx }), el("td", { cls: "r num", text: num(r.a) + " sat" }),
        el("td", { text: short(r.t) }), el("td", {}, where)];
      if (kind === "in") cells.push(el("td", { text: r.sp || "" }), el("td", { cls: "x", text: wsText(r.ws) }));
      cells.push(el("td", { cls: "r" }, data));
      t.appendChild(el("tr", { cls: r.d ? "d" : "" }, ...cells));
    });
    if (shown.length < groups.length) {
      var rest = groups.slice(shown.length), restN = rest.reduce(function (a, g) { return a + g.n; }, 0), byType = {};
      rest.forEach(function (g) { var k = short(g.r.t); byType[k] = (byType[k] || 0) + g.n; });
      var summary = Object.keys(byType).map(function (k) { return k + " ×" + num(byType[k]); }).join(", ");
      t.appendChild(el("tr", {}, el("td", { cls: "x", text: "" }), el("td", { cls: "x", colspan: String(head.length - 1), text: num(restN) + " more: " + summary })));
    }
    return el("div", { cls: "tw" }, t);
  }

  function ioSection(title, rows, kind) {
    var box = el("div", {}, el("h4", { text: title + " (" + num(rows.length) + ")" }));
    var holder = el("div", {}, ioTable(rows, kind, rows.length <= 12));
    box.appendChild(holder);
    if (rows.length > 12) {
      var b = el("button", { cls: "btn ghost", type: "button", text: kind === "in" ? "Show every input" : "Show every output" });
      b.addEventListener("click", function () { holder.textContent = ""; holder.appendChild(ioTable(rows, kind, true)); b.remove(); });
      box.appendChild(b);
    }
    return box;
  }

  function render(out, tx, b, cat, plumb) {
    out.textContent = "";
    // a sewage transaction of no known kind is "unknown", as site.py's dissection names it
    var tier = tx.cb ? "coinbase" : (tx.k || "clean"), types = tx.ty || [], info = types.length ? (cat.types[types[0]] || { name: types[0] })
      : tier === "sewage" ? { name: "unknown", what: "", how: "" } : null;
    var title, st, sec = el("section", { cls: "dis" + (tier === "gray" ? " gray" : tier === "clean" ? " normal" : tier === "coinbase" ? " coinbase" : "") + (tx.m ? " missed" : "") }), what = [];
    if (tier === "coinbase") {
      title = "Coinbase"; st = [stamp("Block reward", "var(--water)")];
      what.push(el("p", { text: "Pays out the block subsidy and the fees of every transaction in block " + b.h + ", across " + plural(tx.o.filter(function (o) { return o.t !== "nulldata"; }).length, "paying output") + ". " + ((b.ws && b.ws !== b.ps) ? "A DATUM miner built the block through " + b.pool + "." : b.pool + " mined the block.") }));
    } else if (tier === "sewage") {
      title = info.name; st = [stamp("Sewage", "var(--sewage)")];
      if (tx.m) st.push(stamp(plumb + " miss", "var(--miss)"));
      what.push(el("p", {}, prose(info.what), " ", el("span", { cls: "muted" }, prose(info.how))));
      types.slice(1).forEach(function (k) {
        // classify files fake multisig inputs as witness data too, the same finding by its generic name;
        // name it only when an input outside the multisig spends carries data
        if (k === "witness-data" && types[0] === "fake-multisig" && tx.i.every(function (r) { return !r.d || /multisig/.test(r.sp || ""); })) return;
        var more = cat.types[k];
        if (more) what.push(el("p", {}, el("b", { text: "Also found: " + more.name + ". " }), prose(more.what)));
      });
      if (info.staged) what.push(el("p", {}, "Counted as data: ", el("b", { text: num(tx.i.concat(tx.o).reduce(function (a, r) { return a + (r.d || 0); }, 0)) + " bytes" }), " of a " + num(tx.s) + "-byte transaction, in the rows marked below. ",
        "If a spend of those outputs reveals data, cesspool counts it in the spending transaction. This page shows sizes, never the bytes."));
      else what.push(el("p", {}, "Payload: ", el("b", { text: num(tx.dt || 0) + " bytes" }), " of a " + num(tx.s) + "-byte transaction. ",
        "The rows marked below are where it sits. This page shows sizes, never the bytes."));
      if (info.option && info.option.indexOf("-datacarriersize") === 0) {
        // the verdict below says it already when the 42-byte limit made the difference (p83)
        if (!Array.isArray(tx.p83)) {
          var dcs = cat.dcsize || {};
          what.push(el("p", { cls: "small" }, plumb + "'s default ", el("code", { text: "datacarriersize=" + dcs.plumb }), " refuses this kind once it counts more than " + dcs.plumb + " bytes; Knots' default is " + dcs.knots + "."));
        }
      } else if (info.line) {
        // a type that names its own filters (the padded fake multisig), shown as site.py shows it: not on a miss, and
        // its line_knots, which says Knots counts it as data, only where this record has Knots counting data in it
        if (!tx.m) what.push(el("p", { cls: "small" }, prose(info.line_knots && knotsCounts(tx) ? info.line_knots : info.line)));
      } else if (info.option && info.filter === cat.filters.knots && info.knots_since && (cat.knots_no_switch || []).indexOf(info.option) >= 0) {
        // a rule Knots took in with no switch, the option Plumb's: the block page's line (site.py filter_line), shown
        // only where this transaction's record has Knots counting data in it
        if (knotsCounts(tx)) {
          var nl = el("p", { cls: "small" }, "Knots counts it as data by default since " + info.knots_since);
          if ((info.prs || []).length) {
            nl.appendChild(text(" ("));
            info.prs.forEach(function (p, i) { if (i) nl.appendChild(text(" ")); nl.appendChild(el("a", { href: p[1], text: p[0] })); });
            nl.appendChild(text(")"));
          }
          nl.appendChild(text("; Plumb keeps a switch, ")); nl.appendChild(el("code", { text: info.option })); nl.appendChild(text("."));
          what.push(nl);
        }
      } else if (info.option && (info.filter === cat.filters.plumb || (info.filter === cat.filters.knots && knotsActs(tx)))) {
        // a rule Knots ships, named only where this transaction's record has Knots counting data or refusing it
        var line = el("p", { cls: "small" }, (info.filter === cat.filters.plumb ? "Plumb ships " : "Knots ships "), el("code", { text: info.option }));
        (info.prs || []).forEach(function (p) { line.appendChild(document.createTextNode(" ")); line.appendChild(el("a", { href: p[1], text: p[0] })); });
        what.push(line);
      }
      if (tx.m && info.note) what.push(el("div", { cls: "note" }, el("b", { text: plumb + " relays this. " }), prose(info.note)));
      if (info.case) what.push(el("p", { cls: "small" }, el("b", { text: "The case for it. " }), prose(info.case), " ", el("a", { href: "/about/#bar", text: "The bar" }), "."));
    } else if (tier === "gray" && info && (info.filter === cat.filters.notspam || info.case || types[0] === "commitment")) {
      // a refusal that passes the bar, or a protocol the guide names: say what it is rather than "small note"
      title = info.name; st = [stamp("Gray water", "var(--gray)")];
      if (info.filter === cat.filters.notspam) st.push(stamp("Not spam", "var(--ok)"));
      if (tx.lb && tx.lb[0] && tx.lb[0] !== info.name) what.push(el("p", {}, el("b", { text: tx.lb[0] + ". " })));
      what.push(el("p", {}, prose(info.what), " ", el("span", { cls: "muted" }, prose(info.how))));
      if (info.case) what.push(el("p", { cls: "small" }, el("b", { text: "The case for it. " }), prose(info.case), " ", el("a", { href: "/about/#bar", text: "The bar" }), "."));
    } else if (tier === "gray") {
      title = (tx.lb && tx.lb[0]) || "Small note"; st = [stamp("Gray water", "var(--gray)")];
      what.push(el("p", { text: tx.dt ? "Carries data inside " + plumb + "'s default " + (cat.dcsize || {}).plumb + "-byte allowance, the room it leaves for notes such as 32-byte commitments. cesspool does not count it as sewage, and it does not touch the block's grade."
        : "Carries an OP_RETURN with no data in it. cesspool does not count it as sewage." }));
    } else {
      var sh = shape(tx), kn = tx.kp && cat.known && cat.known[tx.kp];
      title = kn ? kn.name : sh[0]; st = [stamp("Normal", "var(--ok)")];
      what.push(el("p", { text: kn ? kn.what : sh[1] }));
      var anyRefusal = tx.x && ["knots", "plumb"].some(function (k) { return tx.x[k].length; });
      // bytes -rejectunverifiedwitness counts in a transaction Plumb relays: not listed for those alone (classify.py)
      var uwb = (tx.fc || {})["-rejectunverifiedwitness"] || 0;
      what.push(el("p", {}, el("b", { text: "Not spam. " }), uwb
        ? plumb + " counts " + num(uwb) + " B of witness items no verified signature check used, inside its data allowance. Such an item can be a hash preimage or a key the script checks by hash, which pass the bar, so cesspool does not list a transaction for them alone." + (anyRefusal ? " One of the policies below refuses it for a reason that is not a data rule." : "")
        : anyRefusal
        ? "No input or output carries data that the policy code counts. One of the policies below refuses it for a reason that is not a data rule."
        : "No input or output carries data that Knots or " + plumb + " counts, and both relay it."));
    }
    // A transaction that matches a protocol and carries something else is graded on the something else.
    if (!tx.cb && tier !== "clean" && tx.kp && cat.known && cat.known[tx.kp] && tx.kp !== types[0])
      what.push(el("p", { cls: "small muted" }, el("b", { text: "Also matches: " + cat.known[tx.kp].name + ". " }),
        cat.known[tx.kp].what + " The grade is for what else it carries. ", el("a", { href: "/about/#known", text: "How protocols are recognized" }), "."));
    var hd = el("div", { cls: "hd" }, ...st, el("h3", { text: title }));
    sec.appendChild(hd);
    var copy = el("button", { cls: "copy", type: "button", text: "Copy link" });
    copy.addEventListener("click", function () { if (navigator.clipboard) navigator.clipboard.writeText(location.origin + "/tx/" + tx.id).then(function () { copy.textContent = "Copied"; setTimeout(function () { copy.textContent = "Copy link"; }, 1400); }, function () {}); });
    sec.appendChild(el("div", { cls: "txid", text: tx.id }));
    var t = new Date(b.t * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC";
    var meta = el("div", { cls: "meta small" }, el("span", {}, "Block ", el("a", { href: "/block/" + b.h + "/", text: String(b.h) })), el("span", { text: t }),
      (b.ws && b.ws !== b.ps)
        ? el("span", {}, "Built by ", el("a", { href: "/pool/" + b.ws + "/", text: "a DATUM miner" }), " via ", el("a", { href: "/pool/" + b.ps + "/", text: b.pool }))
        : el("span", {}, "Mined by ", el("a", { href: "/pool/" + b.ps + "/", text: b.pool })));
    if (!tx.cb) meta.appendChild(el("span", { text: "Fee " + num(tx.f) + " sat (" + (tx.f / tx.vs).toFixed(1) + " sat/vB)" }));
    meta.appendChild(el("span", { text: num(tx.s) + " B, " + num(tx.vs) + " vB" }));
    meta.appendChild(copy);
    sec.appendChild(meta);
    what.forEach(function (w) { sec.appendChild(w); });
    if (!tx.cb) sec.appendChild(verdicts(tx, cat, plumb, tier === "sewage" ? "" : tier === "gray" && !(info && info.filter === cat.filters.notspam) ? "neutral" : "normal"));
    if (!tx.cb && !tx.e && tx.x && ["knots", "plumb"].some(function (k) { return tx.x[k] && tx.x[k].length; })) {
      var policy = "Refusing is policy, not a consensus rule: a node that refuses it does not relay it or put it in a block it builds, but it still accepts a block that has it.";
      var notSpam = info && info.filter === cat.filters.notspam, kr = tx.x.knots && tx.x.knots.length, pr = tx.x.plumb && tx.x.plumb.length;
      var who = kr && pr ? "Knots and " + plumb + " refuse it at their" : (kr ? "Knots" : plumb) + " refuses it at its";
      var pol = notSpam
        ? el("p", { cls: "small muted" }, who + " default settings, but every byte counted is padding, a commitment or a payment, so cesspool does not count it against the block. ",
            el("a", { href: "/about/#bar", text: "The bar" }), ". " + policy)
        : tx.x.knots && tx.x.knots.length
        ? el("p", { cls: "small muted" }, el("b", { text: "Past the defaults. " }), "Knots and Plumb refuse it at their default settings; a node at those defaults takes it only when its operator overrides the refusal. ",
            el("a", { href: "/past-defaults/", text: "Every block like this" }), ". ",
            el("a", { href: "/check/", text: "Settings that keep it out" }), ". " + policy)
        : el("p", { cls: "small muted", text: policy });
      pol.style.marginTop = "10px"; sec.appendChild(pol);
      // As on the block page: say when only the coinbase text ties the block to the name it carries.
      if (!notSpam && tx.x.knots && tx.x.knots.length && b.pool && b.pool.indexOf("Unknown (") !== 0 && b.cb && b.cb.o) {
        var pays = b.cb.o.filter(function (o) { return o.ad && o.a > 0; }).map(function (o) { return o.ad; });
        fetch("/d/pools.json?m=" + Math.floor(Date.now() / 600000))
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (m) {
            if (!m) return;
            var on = m[b.pool] || [];
            if (pays.some(function (a) { return on.indexOf(a) >= 0; })) return;
            pol.appendChild(document.createTextNode(" The name " + b.pool + " comes from this block's coinbase text alone, which anyone can write."));
          })
          .catch(function () {});
      }
      if (!notSpam && tx.x.knots && tx.x.knots.length && (b.ws && b.ws !== b.ps))
        pol.appendChild(document.createTextNode(" A DATUM gateway with " + b.pool + " upstream built this block's template, so the node behind that gateway chose this transaction, normally the miner's own, not " + b.pool + "."));
    }
    var anat = el("div", { cls: "anat" });
    if (!tx.cb) anat.appendChild(ioSection("Inputs", tx.i, "in"));
    anat.appendChild(ioSection("Outputs", tx.o, "out"));
    if (!tx.cb) {
      var sumIn = tx.i.reduce(function (a, r) { return a + r.a; }, 0), sumOut = tx.o.reduce(function (a, r) { return a + r.a; }, 0);
      anat.appendChild(el("p", { cls: "small muted", text: "In " + num(sumIn) + " sat, out " + num(sumOut) + " sat, fee " + num(tx.f) + " sat." }));
    }
    sec.appendChild(anat);
    out.appendChild(sec);
  }

  // Block map: squarified treemap of every transaction, sized by vsize. An entry of data.map is
  // [vsize, fee, tier, index into data.spam or -1]; they stand in block order from the block's second
  // transaction on, and the coinbase's entry comes last, with -2 for the index.
  var canvas = document.getElementById("map");
  var src = document.getElementById("mapdata");
  if (!canvas || !src) return;
  var data = JSON.parse(src.textContent);
  var tip = document.querySelector(".tip");
  var css = getComputedStyle(document.documentElement);
  function col(n) { return css.getPropertyValue(n).trim(); }
  var rects = [];

  function worst(row, w) {
    var s = 0, mx = 0, mn = Infinity;
    row.forEach(function (r) { s += r.a; if (r.a > mx) mx = r.a; if (r.a < mn) mn = r.a; });
    return Math.max(w * w * mx / (s * s), (s * s) / (w * w * mn));
  }
  function layout(items, x, y, w, h) {
    var out = [];
    var rest = items.slice();
    while (rest.length) {
      var side = Math.min(w, h), row = [rest[0]], i = 1;
      while (i < rest.length && worst(row.concat([rest[i]]), side) <= worst(row, side)) { row.push(rest[i]); i++; }
      rest = rest.slice(i);
      var s = row.reduce(function (a, r) { return a + r.a; }, 0);
      if (w >= h) {
        var cw = s / h, cy = y;
        row.forEach(function (r) { var rh = r.a / cw; out.push([r, x, cy, cw, rh]); cy += rh; });
        x += cw; w -= cw;
      } else {
        var rh2 = s / w, cx = x;
        row.forEach(function (r) { var rw = r.a / rh2; out.push([r, cx, y, rw, rh2]); cx += rw; });
        y += rh2; h -= rh2;
      }
    }
    return out;
  }

  function draw() {
    var dpr = window.devicePixelRatio || 1;
    var W = canvas.clientWidth, H = canvas.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    var ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, W, H);
    var total = data.map.reduce(function (a, t) { return a + t[0]; }, 0) || 1;
    var items = data.map.map(function (t, i) { return { a: t[0] / total * W * H, t: t, i: i }; })
      .sort(function (a, b) { return b.a - a.a; });
    rects = layout(items, 0, 0, W, H);
    var c = { 0: col("--water"), 1: col("--gray"), 2: col("--sewage") };
    var miss = col("--miss"), bg = col("--panel");
    rects.forEach(function (q) {
      var r = q[0], x = q[1], y = q[2], w = q[3], h = q[4];
      var t = r.t, s = t[3] >= 0 ? data.spam[t[3]] : null;
      ctx.fillStyle = c[t[2]];
      ctx.globalAlpha = t[2] === 0 ? 0.55 : 0.95;
      ctx.fillRect(x + 0.5, y + 0.5, Math.max(0, w - 1), Math.max(0, h - 1));
      ctx.globalAlpha = 1;
      if (s && s.m) {
        ctx.strokeStyle = miss; ctx.lineWidth = 2;
        ctx.strokeRect(x + 1.5, y + 1.5, Math.max(0, w - 3), Math.max(0, h - 3));
      }
      ctx.strokeStyle = bg; ctx.lineWidth = 1;
      ctx.strokeRect(x, y, w, h);
    });
  }

  function hit(ev) {
    var b = canvas.getBoundingClientRect(), x = ev.clientX - b.left, y = ev.clientY - b.top;
    for (var i = 0; i < rects.length; i++) {
      var q = rects[i];
      if (x >= q[1] && x < q[1] + q[3] && y >= q[2] && y < q[2] + q[4]) return { q: q, x: x, y: y };
    }
    return null;
  }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  canvas.addEventListener("mousemove", function (ev) {
    var h = hit(ev);
    if (!h) { tip.style.display = "none"; return; }
    var t = h.q[0].t, s = t[3] >= 0 ? data.spam[t[3]] : null;
    var rate = t[0] ? (t[1] / t[0]).toFixed(1) : "0";
    var cbase = t[3] === -2;   // the coinbase: named, and with no fee rate, since it pays no fee
    var html = "<b>" + (s ? esc(s.n) : cbase ? "Coinbase" : "Payment") + "</b><br>" + t[0].toLocaleString() + " vB" + (cbase ? "" : " &middot; " + rate + " sat/vB");
    if (s) html += (s.d ? "<br>" + s.d.toLocaleString() + " bytes of payload" : "") + (s.m ? "<br><span style=\"color:var(--miss)\">" + esc(data.pn) + " relays this</span>" : "");
    html += "<br><span style=\"opacity:.7\">Click for the details</span>";
    tip.innerHTML = html;
    tip.style.display = "block";
    var bx = canvas.parentNode.getBoundingClientRect(), cb = canvas.getBoundingClientRect();
    var left = h.x + (cb.left - bx.left) + 14, top = h.y + (cb.top - bx.top) + 14;
    if (left + 280 > bx.width) left -= 300;
    tip.style.left = left + "px"; tip.style.top = top + "px";
  });
  canvas.addEventListener("mouseleave", function () { tip.style.display = "none"; });
  canvas.addEventListener("click", function (ev) {
    var h = hit(ev);
    if (!h) return;
    location.href = "/tx/?" + data.h + ":" + (h.q[0].t[3] === -2 ? 0 : h.q[0].i + 1);   // the coinbase is transaction 0
  });
  draw();
  var rt;
  window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(draw, 120); });
  if (window.matchMedia) window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () { css = getComputedStyle(document.documentElement); draw(); });
})();
