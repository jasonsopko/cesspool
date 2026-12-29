// The home page's pool: life on the waterline (a ripple, flecks in the sewage, bubbles in the water), what a day held
// when it is pointed at, and the float that says how deep the page is scrolled. Plain 2D canvas over the SVG the
// build drew, which is the whole chart by itself: with no script, or reduced motion, nothing is missing.
(function () {
  "use strict";
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var REST = 15000;   // ms after the last scroll, key or pointer move that the water keeps moving
  function hex(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  var surf = document.querySelector(".surf");
  if (surf) {
    var pts = surf.dataset.flow.split(" ").map(function (p) { var a = p.split(","); return [+a[0] / 10, +a[1] / 10]; });
    var t0 = +surf.dataset.t0, t1 = +surf.dataset.t1, step = +surf.dataset.step, n = pts.length;
    var cv = surf.querySelector("canvas"), g = cv.getContext("2d"), W = 0, H = 0, B = 0, k = 3;
    var timeAt = function (i) { return i === n - 1 ? t1 : t0 + i * step; };
    var xs = pts.map(function (_, i) { return (timeAt(i) - t0) / (t1 - t0); });
    var at = function (x) {   // the point under a fraction of the width, between the two around it
      var i = Math.min(n - 2, Math.max(0, Math.floor(x * (t1 - t0) / step))), a = xs[i], b = xs[i + 1], f = Math.min(1, Math.max(0, (x - a) / (b - a)));
      return [pts[i][0] + (pts[i + 1][0] - pts[i][0]) * f, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * f];
    };
    var size = function () {
      var r = surf.getBoundingClientRect(); W = Math.round(r.width); H = Math.round(r.height);
      k = parseFloat(getComputedStyle(surf.querySelector("svg")).height) / parseFloat(surf.querySelector("svg").style.getPropertyValue("--top"));
      // One canvas pixel to a CSS pixel, and only the band the water moves in (74 MB a day, over every day but the
      // first few): this is drawn without a GPU, and what a frame costs goes with its area.
      B = Math.min(H, Math.ceil(74 * k)); cv.width = W; cv.height = B; cv.style.height = B + "px";
    };
    size(); addEventListener("resize", size);
    var foam = hex("--foam"), bits = [], bubs = [], i;
    var fleck = function (b) {   // somewhere in the sewage, more often where there is more of it
      for (var t = 0; t < 30; t++) { b.x = Math.random(); var p = at(b.x); if (p[1] > 3 + Math.random() * 26) break; }
      b.d = Math.random(); b.r = .8 + Math.random() * 1.7; b.p = Math.random() * 7; b.l = Math.random() < .4;
      return b;
    };
    var rise = function (b, fresh) { b.x = Math.random(); var p = at(b.x), top = p[0] - p[1]; b.y = fresh ? Math.random() * top : 0; b.v = 5 + Math.random() * 9; b.r = .8 + Math.random() * 1.8; return b; };
    for (i = 0; i < 44; i++) bits.push(fleck({}));
    for (i = 0; i < 46; i++) bubs.push(rise({}, true));
    var last = 0, seen = true, raf = 0, slow = 0, touched = performance.now();
    var draw = function (now) {
      raf = 0;
      if (now - last < 95) { kick(); return; }          // 10 frames a second
      var dt = Math.min(.1, (now - last) / 1000), s = now / 1000, began = performance.now(), j, b, p, y; last = now;
      g.setTransform(1, 0, 0, 1, 0, B - H); g.clearRect(0, H - B, W, B);
      g.strokeStyle = foam; g.lineWidth = 2; g.lineJoin = "round"; g.beginPath();
      for (j = 0; j < n; j++) { y = H - pts[j][0] * k + Math.sin(j * .55 + s * 1.7) * 1.2 + Math.sin(j * .21 - s * 1.1) * 1.1; if (j) g.lineTo(xs[j] * W, y); else g.moveTo(0, y); }
      g.stroke();
      for (j = 0; j < bits.length; j++) {
        b = bits[j]; p = at(b.x); if (p[1] * k < 5) { fleck(b); continue; }
        y = H - (p[0] - p[1] * (.12 + .76 * b.d)) * k + Math.sin(s * 1.3 + b.p) * 1.5;
        g.fillStyle = b.l ? "rgba(255,226,170,.5)" : "rgba(58,34,4,.5)"; g.beginPath(); g.ellipse(b.x * W, y, b.r * 1.5, b.r, b.p, 0, 6.3); g.fill();
        b.x += dt * .0022; if (b.x > 1) fleck(b);
      }
      g.strokeStyle = "rgba(235,250,255,.6)"; g.lineWidth = 1;
      for (j = 0; j < bubs.length; j++) {
        b = bubs[j]; p = at(b.x); b.y += b.v * dt / k; if (b.y > p[0] - p[1] - .6) { rise(b, false); continue; }
        g.beginPath(); g.arc(b.x * W + Math.sin(s * 2 + b.r * 9) * 2, H - b.y * k, b.r, 0, 6.3); g.stroke();
      }
      // On a machine where a frame takes long, stop: the still picture is the same chart.
      if (performance.now() - began > 14 && ++slow > 20) { g.clearRect(0, H - B, W, B); return; }
      if (now - touched < REST) kick();               // still water once nobody has moved for a while
    };
    var kick = function () { if (!raf && seen && !document.hidden && !reduce) raf = requestAnimationFrame(draw); };
    if ("IntersectionObserver" in window) new IntersectionObserver(function (e) { seen = e[0].isIntersecting; kick(); }).observe(surf);
    document.addEventListener("visibilitychange", kick); kick();
    ["pointermove", "scroll", "keydown"].forEach(function (t) { addEventListener(t, function () { touched = performance.now(); kick(); }, { passive: true }); });

    var cross = surf.querySelector(".cross"), tip = surf.querySelector(".ctip"), sky = surf.parentNode;
    var hide = function () { cross.hidden = tip.hidden = true; };
    var point = function (e) {
      var r = surf.getBoundingClientRect(), x = e.clientX - r.left, y = r.bottom - e.clientY, f = x / r.width;
      if (e.target.closest("a, form") || y < 0 || y > at(f)[0] * k + 34) { hide(); return; }
      var i = Math.min(n - 1, Math.max(0, Math.round(f * (t1 - t0) / step))), p = pts[i], d = new Date(timeAt(i) * 1000);
      tip.textContent = "";
      [["th", d.toLocaleString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })], ["", p[1].toFixed(1) + " MB of sewage"], ["", "in " + p[0].toFixed(1) + " MB of blocks"], ["faint", "the 24 hours to " + d.toISOString().slice(11, 16) + " UTC"]]
        .forEach(function (l) { var el = document.createElement("div"); el.className = l[0]; el.textContent = l[1]; tip.appendChild(el); });
      cross.hidden = tip.hidden = false; cross.style.left = xs[i] * W + "px"; cross.style.top = Math.max(0, H - p[0] * k) + "px";
      tip.style.left = Math.max(6, Math.min(W - tip.offsetWidth - 6, xs[i] * W - tip.offsetWidth / 2)) + "px";
      tip.style.top = Math.max(6, H - p[0] * k - tip.offsetHeight - 12) + "px";
    };
    sky.addEventListener("pointermove", point); sky.addEventListener("pointerdown", point); sky.addEventListener("pointerleave", hide);
  }

  // The rivers, falls and pipes: the dashes the build drew on the water (.run down, .flow along) are drawn again on one
  // canvas over the picture, a few pixels further on six times a second. Moving them in the SVG itself makes a browser
  // with no GPU paint the whole picture again each time, at ten times the cost.
  [].forEach.call(document.querySelectorAll(".shed, .podium"), function (el) {
    if (reduce || !("IntersectionObserver" in window)) return;
    var c = document.createElement("canvas"), q = c.getContext("2d"), lines = [], timer = 0, tick = 0, near = false, moved = 0, wide = 0;
    c.className = "wet"; c.setAttribute("aria-hidden", "true");
    var lay = function () {
      var r;
      if (!c.parentNode) el.appendChild(c);
      el.classList.remove("live"); r = c.getBoundingClientRect(); wide = innerWidth; c.width = Math.round(r.width); c.height = Math.round(r.height);
      lines = [].slice.call(el.querySelectorAll(".run, .flow")).filter(function (n) { return n.getClientRects().length; }).map(function (n) {
        var m = n.getScreenCTM(), st = getComputedStyle(n), path = n.tagName === "g" ? n.firstElementChild : n;
        return { m: [m.a, m.b, m.c, m.d, m.e - r.left, m.f - r.top], d: new Path2D(path.getAttribute("d")), dash: st.strokeDasharray.split(/[ ,]+/).map(parseFloat),
          color: st.stroke, w: parseFloat(st.strokeWidth), a: parseFloat(st.strokeOpacity) * parseFloat(st.opacity), v: n.classList.contains("flow") ? (n.classList.contains("back") ? 3 : -3) : -8 };
      });
      el.classList.add("live");
    };
    var step = function () {
      if (document.hidden || !near || performance.now() - moved > REST) { clearInterval(timer); timer = 0; return; }
      if (wide !== innerWidth) lay();
      tick++; q.setTransform(1, 0, 0, 1, 0, 0); q.clearRect(0, 0, c.width, c.height); q.lineCap = "round";
      lines.forEach(function (l) { q.setTransform.apply(q, l.m); q.strokeStyle = l.color; q.globalAlpha = l.a; q.lineWidth = l.w; q.setLineDash(l.dash); q.lineDashOffset = tick * l.v; q.stroke(l.d); });
    };
    var wake = function () { moved = performance.now(); if (!timer && near) { if (!lines.length) lay(); step(); timer = setInterval(step, 160); } };
    new IntersectionObserver(function (e) { near = e[e.length - 1].isIntersecting; if (near) wake(); }).observe(el);
    ["pointermove", "scroll", "keydown", "visibilitychange"].forEach(function (t) { document.addEventListener(t, wake, { passive: true }); });
  });

  var rail = document.querySelector(".depth"), links = rail ? [].slice.call(rail.querySelectorAll("a")) : [];
  var stops = links.map(function (a) { return document.querySelector(a.getAttribute("href")); }), ball = rail && rail.querySelector("i");
  function depth() {
    var mid = innerHeight * .5, on = 0;
    stops.forEach(function (s, i) { if (s && s.getBoundingClientRect().top < mid) on = i; });
    document.body.classList.toggle("dived", scrollY > 420);
    links.forEach(function (a, i) { a.classList.toggle("on", i === on); if (i === on) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current"); });
    if (ball) ball.style.transform = "translateY(" + (links[on].offsetTop + 1) + "px)";
    if (rail) rail.classList.toggle("dry", stops[stops.length - 1].getBoundingClientRect().top < mid);
  }
  if (rail) { addEventListener("scroll", depth, { passive: true }); addEventListener("resize", depth); depth(); }
})();
