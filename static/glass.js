// The home page's moving parts, each over or beside markup that stands without this file:
// - the latest sample, a glass jar drawn with WebGL over the jar's SVG; the SVG stays when there is no WebGL
//   or the shader does not compile.
// - every block since the fork, a chart drawn from /d/chain.json; its section stays hidden unless it is drawn.
// - the Hall of Shame's gauges, which grow into place once seen and otherwise stand at their share.
//
// The jar is drawn as full as the SVG draws it. A tilt is a slope through the middle of the jar, and the waves
// have no mean over its floor when still, so the liquid's mean level is the block's fill; while the waves move,
// it wanders by at most 0.08% of the jar's height. The sewage layer is as deep as it weighs everywhere.
(function () {
  "use strict";
  var reduce = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function rgb(hex) {
    var h = String(hex || "#000").replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    return [parseInt(h.slice(0, 2), 16) / 255, parseInt(h.slice(2, 4), 16) / 255, parseInt(h.slice(4, 6), 16) / 255];
  }
  // The page's own pct(): "0%", "<0.1%", one decimal, and never 100% for anything short of all of it.
  function tenths(k) { return k === 0 ? "0%" : k < 0 ? "<0.1%" : (k / 10).toFixed(1) + "%"; }
  function num(x) { return Number(x).toLocaleString("en-US"); }
  function whenSeen(el, fn) {
    if (!("IntersectionObserver" in window)) { fn(); return; }
    var io = new IntersectionObserver(function (es) {
      if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); fn(); }
    }, { rootMargin: "0px 0px -10% 0px" });
    io.observe(el);
  }

  // ------------------------------------------------------------------ the jar

  var VERT = "attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }";
  var FRAG = [
    "precision highp float;",
    "uniform vec2 uRes;",
    "uniform float uTime, uLevel, uBlue, uAmp, uYaw, uPitch, uPx, uPour;",
    "uniform vec2 uTilt, uLight2;",
    "uniform vec3 uClean, uSludge, uLid, uEdge, uLight;",
    "uniform vec4 uBub[10];",
    "uniform float uDark;",
    "float hash(vec3 p) { p = fract(p * 0.3183099 + 0.1); p *= 17.0; return fract(p.x * p.y * p.z * (p.x + p.y + p.z)); }",
    "float noise(vec3 x) {",
    "  vec3 i = floor(x); vec3 f = fract(x); f = f * f * (3.0 - 2.0 * f);",
    "  return mix(mix(mix(hash(i), hash(i + vec3(1, 0, 0)), f.x), mix(hash(i + vec3(0, 1, 0)), hash(i + vec3(1, 1, 0)), f.x), f.y),",
    "             mix(mix(hash(i + vec3(0, 0, 1)), hash(i + vec3(1, 0, 1)), f.x), mix(hash(i + vec3(0, 1, 1)), hash(i + vec3(1, 1, 1)), f.x), f.y), f.z);",
    "}",
    // Waves with no mean over the jar's floor when still (time 0); moving, their mean stays under 0.017 of
    // their height, which at the largest height drawn is 0.08% of the jar.
    "float waves(vec2 p, float t) {",
    "  return 0.50 * sin(3.1 * p.x + 1.9 * t) * cos(2.6 * p.y - 1.4 * t)",
    "       + 0.30 * sin(5.3 * (0.8 * p.x + 0.6 * p.y) + 2.7 * t) * cos(1.7 * p.y)",
    "       + 0.20 * sin(7.1 * (0.9 * p.y - 0.4 * p.x) - 3.3 * t) * cos(2.3 * p.x);",
    "}",
    "float surf(vec2 p) { return uLevel + dot(uTilt, p) + uAmp * waves(p, uTime); }",
    "float iface(vec2 p) { return surf(p) - (uLevel - uBlue); }",
    // Light through moving water: a few crossing ridges, sharpest where they meet.
    "float caust(vec2 p, float t) {",
    "  float c = 0.0;",
    "  for (int i = 0; i < 3; i++) {",
    "    float fi = float(i);",
    "    vec2 d = vec2(cos(fi * 2.09 + 0.4), sin(fi * 2.09 + 0.4));",
    "    vec2 e = vec2(-d.y, d.x);",
    "    float a = dot(p, d) * (4.6 + 1.1 * fi) + t * (0.8 + 0.25 * fi) + 1.4 * sin(dot(p, e) * (2.9 + fi) - 0.6 * t);",
    "    c += pow(1.0 - abs(sin(a)), 7.0);",
    "  }",
    "  return c / 3.0;",
    "}",
    "float edgeAt(vec3 p, float w) {",
    "  vec3 a = 1.0 - abs(p);",
    "  float lo = min(a.x, min(a.y, a.z));",
    "  float mid = a.x + a.y + a.z - lo - max(a.x, max(a.y, a.z));",
    "  return 1.0 - smoothstep(0.0, w, mid);",
    "}",
    "vec3 faceN(vec3 p) { vec3 a = abs(p); return a.x > a.y && a.x > a.z ? vec3(sign(p.x), 0, 0) : a.y > a.z ? vec3(0, sign(p.y), 0) : vec3(0, 0, sign(p.z)); }",
    "void main() {",
    "  vec2 uv = (gl_FragCoord.xy - 0.5 * uRes) * uPx;",
    "  float cy = cos(uYaw), sy = sin(uYaw), cp = cos(uPitch), sp = sin(uPitch);",
    "  vec3 back = vec3(cp * sy, sp, cp * cy);",
    "  vec3 fwd = -back;",
    "  vec3 right = normalize(cross(fwd, vec3(0.0, 1.0, 0.0)));",
    "  vec3 up = cross(right, fwd);",
    "  vec3 ro = back * 8.0 + right * uv.x + up * (uv.y + 0.18);",
    "  vec3 rd = fwd;",
    "  vec3 C = vec3(0.0); float T = 1.0;",
    "  float w = 1.3 * uPx;",
    // the jar
    "  vec3 inv = 1.0 / rd;",
    "  vec3 t0 = (-1.0 - ro) * inv, t1 = (1.0 - ro) * inv;",
    "  vec3 tmn = min(t0, t1), tmx = max(t0, t1);",
    "  float tN = max(max(tmn.x, tmn.y), tmn.z), tF = min(min(tmx.x, tmx.y), tmx.z);",
    "  if (tF > tN && tF > 0.0) {",
    "    vec3 pN = ro + rd * tN, pF = ro + rd * tF;",
    "    vec3 nN = faceN(pN);",
    "    float fres = pow(1.0 - abs(dot(nN, rd)), 3.0);",
    // the front glass: a faint film, a fresnel sheen and two streaks of light on the faces toward the light
    "    float lit = max(dot(nN, uLight), 0.0);",
    "    float shade = nN.y != 0.0 ? 1.0 : 0.78 + 0.3 * lit;",
    "    vec3 tang = nN.y != 0.0 ? vec3(1, 0, 0) : normalize(cross(vec3(0, 1, 0), nN));",
    "    float u = dot(pN, tang);",
    "    float streak = (smoothstep(0.10, 0.0, abs(u + 0.62)) * 0.9 + smoothstep(0.035, 0.0, abs(u + 0.38)) * 0.7) * step(0.01, lit) * (1.0 - abs(nN.y));",
    "    float film = 0.045 + 0.16 * fres;",
    "    C += T * vec3(0.85, 0.95, 1.0) * (film + 0.22 * streak * lit);",
    "    T *= 1.0 - film * 0.6;",
    "    float eN = edgeAt(pN, w);",
    "    C += T * uEdge * eN * 0.9; T *= 1.0 - eN * 0.9;",
    // inside: march from the front glass to the back glass
    "    const int N = 72;",
    // Where the ray first goes under the surface: fixed steps, then halving, so the surface is found the
    // same way for every pixel; the dither below only spreads the samples inside the liquid.
    "    float tS = -1.0;",
    "    if (uLevel > -0.999) {",
    "      vec3 pe = ro + rd * tN;",
    "      if (pe.y - surf(pe.xz) < 0.0) tS = tN;",
    "      else {",
    "        float ds = (tF - tN) / 40.0, a0 = tN;",
    "        for (int i = 1; i <= 40; i++) {",
    "          float a1 = tN + ds * float(i);",
    "          vec3 pa = ro + rd * a1;",
    "          if (pa.y - surf(pa.xz) < 0.0) {",
    "            for (int r = 0; r < 8; r++) { float m = 0.5 * (a0 + a1); vec3 pm = ro + rd * m; if (pm.y - surf(pm.xz) > 0.0) a0 = m; else a1 = m; }",
    "            tS = a1;",
    // came down through the surface: light it in the grade's color
    "            vec3 ps = ro + rd * a1;",
    "            float e = 0.02; float s0 = surf(ps.xz);",
    "            vec3 n = normalize(vec3(-(surf(ps.xz + vec2(e, 0.0)) - s0) / e, 1.0, -(surf(ps.xz + vec2(0.0, e)) - s0) / e));",
    "            float fr = 0.03 + 0.97 * pow(1.0 - max(dot(n, -rd), 0.0), 5.0);",
    "            vec3 h = normalize(uLight - rd);",
    "            float spec = pow(max(dot(n, h), 0.0), 90.0);",
    "            float glint = pow(max(dot(n, h), 0.0), 14.0);",
    "            vec3 top = uLid * (0.78 + 0.22 * n.y) + vec3(1.0) * (1.6 * spec + 0.18 * glint + 0.35 * fr);",
    "            C += T * 0.62 * top; T *= 0.38;",
    "            break;",
    "          }",
    "          a0 = a1;",
    "        }",
    "      }",
    "    }",
    // bubbles: where the ray meets each one
    "    float bt[10];",
    "    for (int k = 0; k < 10; k++) {",
    "      bt[k] = -1.0;",
    "      vec4 b = uBub[k];",
    "      if (b.w > 0.0) {",
    "        vec3 oc = ro - b.xyz; float pb = dot(oc, rd); float q = dot(oc, oc) - b.w * b.w; float h = pb * pb - q;",
    "        if (h > 0.0) bt[k] = -pb - sqrt(h);",
    "      }",
    "    }",
    // inside: from the surface (or the glass, for a ray that comes in under it) to the back glass
    "    if (tS >= 0.0) {",
    "      float dt = (tF - tS) / float(N);",
    "      float j = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);",
    "      float tt = tS + dt * j, segStart = tS;",
    "      for (int i = 0; i < N; i++) {",
    "        vec3 p = ro + rd * tt;",
    // each sample stands for the stretch of the ray around it, the last one up to the back glass
    "        float segEnd = i == N - 1 ? tF : min(tt + 0.5 * dt, tF);",
    "        float s = surf(p.xz);",
    "        if (p.y < s) {",
    "          float clean = uLevel - uBlue <= 0.0 ? 1.0 : step(p.y, s - (uLevel - uBlue));",
    "          float sig; vec3 c;",
    "          if (clean > 0.5) {",
    "            float depth = s - p.y;",
    "            float ca = caust(p.xz * 0.85 + vec2(p.y * 0.35), uTime);",
    "            sig = 3.2;",
    "            c = uClean * (0.80 + 0.14 * (1.0 - clamp(depth * 0.5, 0.0, 1.0))) * shade + vec3(0.9, 1.0, 1.0) * ca * 0.5 * exp(-depth * 0.8);",
    "          } else {",
    "            float m = noise(p * 3.1 + vec3(0.0, uTime * 0.06, uTime * 0.04));",
    "            float g = noise(p * 17.0 + vec3(uTime * 0.03));",
    "            sig = 6.5 + 5.0 * m;",
    "            c = uSludge * (0.78 + 0.55 * m) * (0.82 + 0.3 * g) * shade;",
    "          }",
    "          float a = 1.0 - exp(-sig * max(segEnd - segStart, 0.0));",
    "          for (int k = 0; k < 10; k++) {",
    "            if (bt[k] >= segStart && bt[k] < segEnd && clean > 0.5) {",
    "              vec3 bp = ro + rd * bt[k];",
    "              if (bp.y < iface(bp.xz) - uBub[k].w) {",
    "                vec3 bn = normalize(bp - uBub[k].xyz);",
    "                float rim = pow(1.0 - abs(dot(bn, rd)), 2.0);",
    "                float hl = pow(max(dot(bn, normalize(uLight - rd)), 0.0), 30.0);",
    "                C += T * (vec3(0.92, 1.0, 1.0) * (0.15 + 0.8 * rim) + vec3(1.0) * hl * 1.2) * 0.85;",
    "                T *= 0.55;",
    "              }",
    "            }",
    "          }",
    "          C += T * a * c; T *= 1.0 - a;",
    "        }",
    "        segStart = segEnd;",
    "        tt += dt;",
    "        if (T < 0.004) break;",
    "      }",
    "    }",
    // the back glass, seen through whatever is in front of it
    "    float eF = edgeAt(pF, w);",
    "    C += T * uEdge * eF * 0.55; T *= 1.0 - eF * 0.55;",
    "    float filmB = 0.035;",
    "    C += T * vec3(0.85, 0.95, 1.0) * filmB; T *= 1.0 - filmB * 0.6;",
    "  }",
    // the floor under the jar: its shadow, and the light the clean water gathers into it
    "  if (rd.y < 0.0) {",
    "    float tf = (-1.0 - ro.y) / rd.y;",
    "    vec3 pf = ro + rd * tf;",
    "    vec2 q = pf.xz - uLight2;",
    "    vec2 dq = abs(q) - vec2(1.0);",
    "    float d = length(max(dq, 0.0)) + min(max(dq.x, dq.y), 0.0);",
    "    float sh = smoothstep(0.55, -0.25, d);",
    "    float full = clamp((uLevel + 1.0) * 0.5, 0.0, 1.0);",
    "    float sew = clamp((uLevel - uBlue) * 0.5, 0.0, 1.0);",
    "    float dark = sh * (0.16 + 0.22 * full + 0.45 * sew) * (uDark > 0.5 ? 1.0 : 0.75);",
    "    float glow = sh * smoothstep(0.2, -0.6, d) * caust(q * 0.9, uTime * 0.8) * clamp((uBlue + 1.0) * 0.5, 0.0, 1.0) * (1.0 - 0.9 * sew / max(full, 0.001)) * uPour;",
    "    C += T * uClean * glow * (uDark > 0.5 ? 0.42 : 0.0);",
    "    T *= 1.0 - dark;",
    "  }",
    "  gl_FragColor = vec4(C, 1.0 - T);",
    "}"
  ].join("\n");

  function jar(box) {
    var fill = parseFloat(box.dataset.fill) || 0, sew = parseFloat(box.dataset.sew) || 0;
    var cv = document.createElement("canvas");
    cv.className = "gljar";
    cv.setAttribute("aria-hidden", "true");
    var gl = cv.getContext("webgl", { premultipliedAlpha: true, antialias: false, alpha: true });
    if (!gl) return;
    function sh(type, src) {
      var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      return s;
    }
    var prog;
    try {
      prog = gl.createProgram();
      gl.attachShader(prog, sh(gl.VERTEX_SHADER, VERT));
      gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FRAG));
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    } catch (e) {
      return;   // the SVG stays
    }
    gl.useProgram(prog);
    var buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(prog, "a");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    var U = {};
    ["uRes", "uTime", "uLevel", "uBlue", "uAmp", "uYaw", "uPitch", "uPx", "uPour", "uTilt", "uLight2", "uClean", "uSludge", "uLid",
     "uEdge", "uLight", "uBub", "uDark"].forEach(function (n) { U[n] = gl.getUniformLocation(prog, n); });

    var colors = {};
    function readColors() {
      colors.clean = rgb(box.dataset.clean);
      colors.sludge = rgb(box.dataset.sludge);
      colors.lid = rgb(box.dataset.lid);
      colors.edge = rgb(cssVar("--faint"));
      var bg = rgb(cssVar("--bg"));
      colors.dark = (0.2126 * bg[0] + 0.7152 * bg[1] + 0.0722 * bg[2]) < 0.5 ? 1 : 0;
    }
    readColors();
    if (window.matchMedia) {
      var mq = window.matchMedia("(prefers-color-scheme: dark)");
      if (mq.addEventListener) mq.addEventListener("change", function () { readColors(); kick(); });
    }

    box.appendChild(cv);
    // Drawn at up to 1.5 pixels per CSS pixel, less when the device cannot keep up (quality, below).
    var W = 0, H = 0, quality = 1;
    function size() {
      var r = cv.getBoundingClientRect(), dpr = Math.min(1.5, window.devicePixelRatio || 1) * quality;
      W = Math.max(1, Math.round(r.width * dpr)); H = Math.max(1, Math.round(r.height * dpr));
      if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
      gl.viewport(0, 0, W, H);
    }

    // State: the camera turns around the jar; the liquid's tilt lives in world space and is turned into the jar's.
    var t0 = performance.now(), last = t0;
    var yaw = Math.PI / 4, yawVel = 0, baseYaw = Math.PI / 4;
    var tilt = [0, 0], tiltVel = [0, 0];
    var energy = reduce ? 0 : 1.0;       // extra waves from pouring or a push, fading
    var pour = reduce ? 1 : 0, pourStart = -1;
    var dragging = false, dragX = 0, dragged = 0;
    var lastDraw = 0, gaps = [], drawn = 0;
    var bubbles = [];
    for (var i = 0; i < 10; i++) bubbles.push({ x: 0, y: -2, z: 0, r: 0, v: 0, ph: Math.random() * 6.28 });
    function spawn(b, lo, hi, fresh) {
      b.x = (Math.random() * 2 - 1) * 0.78; b.z = (Math.random() * 2 - 1) * 0.78;
      b.r = 0.03 + Math.random() * 0.035;
      b.v = 0.28 + Math.random() * 0.3;
      b.y = fresh ? lo + Math.random() * (hi - lo) : lo + b.r;
    }

    var running = false, visible = true, raf = 0;
    function kick() { if (!running) { running = true; raf = requestAnimationFrame(frame); } }

    function frame(now) {
      running = false;
      // About 30 frames a second while it sways on its own, every frame while a hand turns it.
      if (!dragging && !reduce && lastDraw && now - lastDraw < 31) { kick(); return; }
      if (lastDraw) {
        if (now - lastDraw < 300) { gaps.push(now - lastDraw); if (gaps.length > 15) gaps.shift(); }   // not a pause offscreen
        // a device that cannot hold that rate gets fewer pixels, down to half
        if (++drawn > 40 && gaps.length === 15 && quality > 0.5 && gaps.reduce(function (a, b) { return a + b; }, 0) / 15 > 48) {
          quality = Math.max(0.5, quality * 0.8); gaps = [];
        }
      }
      lastDraw = now;
      var raw = Math.max(0, (now - last) / 1000), dt = Math.min(0.05, raw); last = now;
      var t = (now - t0) / 1000;
      if (pourStart < 0) pourStart = t;
      if (!reduce) {
        var pt = Math.min(1, (t - pourStart) / 2.2);
        pour = 1 - Math.pow(1 - pt, 3);
      }
      // the jar turns: by hand, coasting after a drag, or a slow sway around where it was left
      var prevYaw = yaw;
      if (!dragging) {
        if (Math.abs(yawVel) > 0.0005) { yaw += yawVel * dt; yawVel *= Math.pow(0.12, dt); baseYaw = yaw - 0.17 * Math.sin(0.23 * t); }
        else if (!reduce) yaw = baseYaw + 0.17 * Math.sin(0.23 * t);
      }
      var omega = (yaw - prevYaw) / Math.max(dt, 1e-3);
      // the liquid lags behind the turn: a damped spring driven by the change in turning speed, pushed sideways to the view
      var acc = (omega - (frame.om || 0)) / Math.max(dt, 1e-3); frame.om = omega;
      var push = Math.max(-6, Math.min(6, acc)) * 0.018;
      var k = 26, c = 3.2;
      var sx = Math.cos(yaw), sz = -Math.sin(yaw);   // the camera's right, in the jar's frame
      tiltVel[0] += (-k * tilt[0] - c * tiltVel[0]) * dt + push * sx;
      tiltVel[1] += (-k * tilt[1] - c * tiltVel[1]) * dt + push * sz;
      tilt[0] += tiltVel[0] * dt; tilt[1] += tiltVel[1] * dt;
      energy = Math.min(1.2, Math.max(0, energy - raw * 0.5) + Math.min(0.6, Math.abs(push) * 2.5));
      if (reduce) { tilt = [0, 0]; energy = 0; }

      // A full jar's surface is drawn 0.4% of the jar under the glass top, under a pixel at this size,
      // so the two never meet; the sewage under it keeps its depth.
      var level = -1 + 2 * Math.min(fill * pour, 0.998), blue = level - 2 * sew * pour;
      // Keep every slope inside the jar and inside each layer: the surface never reaches the top or the
      // floor, so the volume under it, the fill, stays what it is.
      var room = Math.min(level + 1, 1 - level, Math.max(0, level - blue) + (fill - sew) * pour * 2) * 0.45;
      var amp = Math.min(reduce ? 0.006 : 0.012 + 0.07 * energy, room * 0.5);
      var tl = Math.hypot(tilt[0], tilt[1]), tmax = Math.max(0, room - amp) / 1.42;
      var tx = tilt[0], tz = tilt[1];
      if (tl > tmax) { tx *= tmax / tl; tz *= tmax / tl; }

      // bubbles in the clean water only
      var cleanTop = blue - 0.06, b, arr = new Float32Array(40);
      for (var bi = 0; bi < bubbles.length; bi++) {
        b = bubbles[bi];
        var deep = cleanTop - (-1);
        if (deep < 0.25 || reduce) { arr[bi * 4 + 3] = 0; continue; }
        if (b.r === 0) spawn(b, -0.95, cleanTop - 0.05, true);
        b.y += b.v * dt;
        var bx = b.x + 0.03 * Math.sin(t * 2.1 + b.ph), bz = b.z + 0.03 * Math.cos(t * 1.7 + b.ph);
        var top = cleanTop + tx * bx + tz * bz - b.r;
        if (b.y > top) spawn(b, -0.95 + b.r, top, false);
        arr[bi * 4] = bx; arr[bi * 4 + 1] = b.y; arr[bi * 4 + 2] = bz; arr[bi * 4 + 3] = b.r;
      }

      size();
      var ly = [-0.55, 0.78, 0.30], ll = Math.hypot(ly[0], ly[1], ly[2]);
      var cyw = Math.cos(yaw), syw = Math.sin(yaw);
      // the light is fixed to the view, so turn it into the jar's frame with the camera
      var lx = (ly[0] * cyw + ly[2] * syw) / ll, lz = (-ly[0] * syw + ly[2] * cyw) / ll;
      var px = 4.3 / H;                    // world units per pixel: the view is 4.3 units tall
      gl.uniform2f(U.uRes, W, H);
      gl.uniform1f(U.uTime, reduce ? 0 : t);
      gl.uniform1f(U.uLevel, level);
      gl.uniform1f(U.uBlue, blue);
      gl.uniform1f(U.uAmp, amp);
      gl.uniform1f(U.uYaw, yaw);
      gl.uniform1f(U.uPitch, 0.50);
      gl.uniform1f(U.uPx, px);
      gl.uniform1f(U.uPour, pour);
      gl.uniform2f(U.uTilt, tx, tz);
      gl.uniform2f(U.uLight2, -lx * 0.55, -lz * 0.55);
      gl.uniform3fv(U.uClean, colors.clean);
      gl.uniform3fv(U.uSludge, colors.sludge);
      gl.uniform3fv(U.uLid, colors.lid);
      gl.uniform3fv(U.uEdge, colors.edge);
      gl.uniform3f(U.uLight, lx, ly[1] / ll, lz);
      gl.uniform4fv(U.uBub, arr);
      gl.uniform1f(U.uDark, colors.dark);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      if (!box.classList.contains("gl")) box.classList.add("gl");
      if (visible && !document.hidden && (!reduce || dragging || Math.abs(yawVel) > 0.0005)) kick();
    }

    // Turning by hand. A drag of more than a few pixels is not a click on the link around the jar.
    cv.addEventListener("pointerdown", function (e) {
      dragging = true; dragX = e.clientX; dragged = 0; yawVel = 0;
      try { cv.setPointerCapture(e.pointerId); } catch (err) {}
      kick();
    });
    cv.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      var dx = e.clientX - dragX; dragX = e.clientX; dragged += Math.abs(dx);
      var nowT = performance.now();
      yaw -= dx * 0.012;
      yawVel = -dx * 0.012 / Math.max(0.008, (nowT - (cv.lastMove || nowT)) / 1000);
      cv.lastMove = nowT;
      baseYaw = yaw;
      kick();
    });
    function up() { if (dragging) { dragging = false; if (performance.now() - (cv.lastMove || 0) > 80) yawVel = 0; kick(); } }
    cv.addEventListener("pointerup", up);
    cv.addEventListener("pointercancel", up);
    var link = box.closest("a");
    if (link) link.addEventListener("click", function (e) { if (dragged > 6) { e.preventDefault(); dragged = 0; } });

    if ("IntersectionObserver" in window) {
      new IntersectionObserver(function (es) { visible = es[0].isIntersecting; if (visible) kick(); }).observe(cv);
    }
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { last = performance.now(); kick(); } });
    window.addEventListener("resize", kick);
    kick();
  }

  // ------------------------------------------------------------------ every block since the fork

  var GRADE_NAMES = ["Pristine", "Tainted", "Foul", "Raw sewage"];
  function chain(box) {
    var cv = box.querySelector("canvas"), tipEl = box.querySelector(".ctip");
    var ctx = cv.getContext("2d"), PER_COL = +box.dataset.col || 144;   // blocks to a column, from site.py
    var sec = box.closest(".chainsec");
    if (!ctx || !window.fetch || !sec) return;
    sec.hidden = false;   // the chart is drawn here, so its section shows
    fetch(box.dataset.src).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); }).then(function (d) {
      var n = d.g.length, i, c;
      var G = new Uint8Array(n), T = new Float64Array(n), rowA = new Uint16Array(n), rowB = new Uint16Array(n), col = new Uint16Array(n);
      var acc = d.t0, Hh = new Uint32Array(n), hacc = d.lo;
      for (i = 0; i < n; i++) {
        hacc += d.dh[i]; Hh[i] = hacc;
        G[i] = "ptfr".indexOf(d.g[i]);
        acc += d.dt[i]; T[i] = acc;
        col[i] = Math.floor(i / PER_COL); rowA[i] = i % PER_COL;
      }
      // The file can be a build ahead of the page (the next build writes it just before the page): the chart
      // ends at the page's tip, so it holds as many blocks as the line above it says.
      var top = +box.dataset.tip;
      if (top) while (n > 0 && Hh[n - 1] > top) n--;
      var cols = Math.ceil(n / PER_COL);
      // Settled: within each column, by grade, cleanest at the bottom; blocks of one grade keep their order.
      for (c = 0; c < cols; c++) {
        var s0 = c * PER_COL, e0 = Math.min(n, s0 + PER_COL), ids = [];
        for (i = s0; i < e0; i++) ids.push(i);
        ids.sort(function (a, b) { return G[a] - G[b] || a - b; });
        for (var r = 0; r < ids.length; r++) rowB[ids[r]] = r;
      }
      // Blocks under each name the Hall of Shame counts, for the cells a pointed-at block lights up.
      var byWho = {};
      for (i = 0; i < n; i++) { var nm = d.pools[d.p[i]][0]; (byWho[nm] = byWho[nm] || []).push(i); }
      var delay = new Float32Array(n);
      for (i = 0; i < n; i++) delay[i] = Math.random() * 0.25 + (col[i] / cols) * 0.45;
      var ticks = [];
      for (var m = -1, k = 0; k < n; k++) {
        var dt = new Date(T[k] * 1000), mm = dt.getUTCFullYear() * 12 + dt.getUTCMonth();
        if (mm !== m) { if (m !== -1) ticks.push([col[k], dt.toLocaleString("en-US", { month: "short", timeZone: "UTC" })]); m = mm; }
      }

      var ink = {};
      function readColors() {
        ink.g = ["--c-pristine", "--c-tainted", "--c-foul", "--c-raw"].map(cssVar);
        ink.text = cssVar("--text"); ink.muted = cssVar("--muted"); ink.line = cssVar("--line");
      }
      readColors();
      var mono = '"Plex Mono", ui-monospace, monospace';
      var from = reduce ? 1 : 0, to = from, start = 0, DUR = 1.6, SPREAD = 0.7;
      var hover = -1, W = 0, H = 0, plotH = 0, cw = 0, ch = 0, dpr = 1, AXIS = 22;
      var buttons = Array.prototype.slice.call(box.parentNode.querySelectorAll(".chainmode button"));
      var cache = document.createElement("canvas"), cctx = cache.getContext("2d"), dirty = true;

      function size() {
        var rect = cv.getBoundingClientRect(), r = Math.min(2, window.devicePixelRatio || 1);
        // A canvas laid out with no size (its section hidden) keeps the size it had: drawImage throws on a cache of
        // no size, and the chart would stay blank until a resize found it showing. It measures again on showing.
        if (Math.round(rect.width * r) < 1 || Math.round(rect.height * r) < 1) return;
        dpr = r;
        W = rect.width; H = rect.height;
        cv.width = cache.width = Math.round(W * dpr); cv.height = cache.height = Math.round(H * dpr);
        plotH = H - AXIS;
        cw = W / cols; ch = plotH / PER_COL;
        dirty = true;
      }
      function ease(x) { return x <= 0 ? 0 : x >= 1 ? 1 : x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; }
      function moving(now) { return from !== to && (now - start) / 1000 < DUR + SPREAD; }
      function rowAt(j, now) {
        var a = from ? rowB[j] : rowA[j], b = to ? rowB[j] : rowA[j];
        if (a === b) return a;
        return a + (b - a) * ease(((now - start) / 1000 - delay[j] * SPREAD / 0.7) / DUR);
      }
      function snap(v) { return Math.round(v * dpr) / dpr; }
      function cellY(r) { var y0 = snap(plotH - (r + 1) * ch), y1 = snap(plotH - r * ch); return [y0, Math.max(1 / dpr, y1 - y0)]; }
      function cellX(j) { var g = cw >= 4 ? 1 : 0, x0 = Math.round(col[j] * cw); return [x0, Math.max(1, Math.round((col[j] + 1) * cw) - g - x0)]; }
      function paint(now) {
        var g2 = cctx;
        g2.setTransform(dpr, 0, 0, dpr, 0, 0);
        g2.clearRect(0, 0, W, H);
        var lit = hover >= 0 ? byWho[d.pools[d.p[hover]][0]] : null, litSet = null, j, q;
        if (lit) { litSet = new Uint8Array(n); for (q = 0; q < lit.length; q++) litSet[lit[q]] = 1; }
        for (var g = 0; g < 4; g++) {
          g2.fillStyle = ink.g[g];
          for (var pass = 0; pass < (lit ? 2 : 1); pass++) {
            g2.globalAlpha = lit ? (pass ? 1 : 0.14) : 1;
            for (j = 0; j < n; j++) {
              if (G[j] !== g || (lit && litSet[j] !== pass)) continue;
              var xw = cellX(j), yh = cellY(rowAt(j, now));
              g2.fillRect(xw[0], yh[0], xw[1], yh[1]);
            }
          }
        }
        g2.globalAlpha = 1;
        if (hover >= 0) {
          var hx = cellX(hover), hy = cellY(rowAt(hover, now));
          g2.strokeStyle = ink.text; g2.lineWidth = 1.5;
          g2.strokeRect(hx[0] - 1.5, hy[0] - 1.5, hx[1] + 3, hy[1] + 3);
        }
        // the axis: a tick and a name at the first block of each month
        g2.fillStyle = ink.muted; g2.font = "11px " + mono; g2.textBaseline = "top"; g2.textAlign = "left";
        g2.strokeStyle = ink.line; g2.lineWidth = 1;
        g2.beginPath(); g2.moveTo(0, plotH + 0.5); g2.lineTo(W, plotH + 0.5); g2.stroke();
        var lastX = -1e9;
        ticks.forEach(function (tk) {
          var x = Math.round(tk[0] * cw);
          g2.beginPath(); g2.moveTo(x + 0.5, plotH); g2.lineTo(x + 0.5, plotH + 5); g2.stroke();
          var tw = g2.measureText(tk[1]).width, tx = Math.min(x + 3, W - tw - 1);
          if (tx - lastX > 34) { g2.fillText(tk[1], tx, plotH + 7); lastX = tx; }
        });
      }
      var raf = 0, visible = true, lastPulse = 0;
      function frame(now) {
        raf = 0;
        var mv = moving(now);
        if (!mv && from !== to) { from = to; dirty = true; }
        var whole = mv || dirty;
        // With nothing moving, only the newest block's glow changes: about 30 frames a second will do.
        if (!whole && now - lastPulse < 33) { if (visible && !document.hidden && !reduce) raf = requestAnimationFrame(frame); return; }
        if (whole) {
          paint(now); dirty = mv;
          ctx.setTransform(1, 0, 0, 1, 0, 0);
          ctx.clearRect(0, 0, cv.width, cv.height);
          ctx.drawImage(cache, 0, 0);
        }
        if (!reduce) {   // the newest block glows, so the chart reads as live
          var li = n - 1, lx = cellX(li), ly = cellY(rowAt(li, now)), pulse = 0.5 + 0.5 * Math.sin(now / 340);
          if (!whole) {   // put the cell back as painted, in whole device pixels, before it glows again
            var rx = Math.floor(lx[0] * dpr) - 1, ry = Math.floor(ly[0] * dpr) - 1;
            var rw = Math.ceil((lx[0] + lx[1]) * dpr) + 1 - rx, rh = Math.ceil((ly[0] + ly[1]) * dpr) + 1 - ry;
            ctx.setTransform(1, 0, 0, 1, 0, 0);
            ctx.clearRect(rx, ry, rw, rh);
            ctx.drawImage(cache, rx, ry, rw, rh, rx, ry, rw, rh);
          }
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          ctx.globalAlpha = 0.25 + 0.75 * pulse; ctx.fillStyle = ink.text;
          ctx.fillRect(lx[0], ly[0], lx[1], ly[1]);
          ctx.globalAlpha = 1;
          lastPulse = now;
        }
        if (visible && !document.hidden && (mv || !reduce)) raf = requestAnimationFrame(frame);
      }
      function kick() { if (!raf) raf = requestAnimationFrame(frame); }
      function setMode(md) {
        if (md === to) return;
        var now = performance.now();
        if (moving(now)) return;   // let one move finish first
        from = to; to = md; start = now;
        if (reduce) from = to;
        dirty = true;
        buttons.forEach(function (b) { b.classList.toggle("on", +b.dataset.mode === md); b.setAttribute("aria-pressed", +b.dataset.mode === md ? "true" : "false"); });
        kick();
      }
      buttons.forEach(function (b) { b.addEventListener("click", function () { setMode(+b.dataset.mode); }); });

      function pick(ev) {
        var rect = cv.getBoundingClientRect(), x = ev.clientX - rect.left, y = ev.clientY - rect.top;
        if (y < 0 || y > plotH || x < 0 || x >= W) return -1;
        var cc = Math.floor(x / cw), rr = Math.floor((plotH - y) / ch);
        if (cc >= cols || rr < 0 || rr >= PER_COL) return -1;
        var s1 = cc * PER_COL, e1 = Math.min(n, s1 + PER_COL), now = performance.now();
        for (var j = s1; j < e1; j++) if (Math.round(rowAt(j, now)) === rr) return j;
        return -1;
      }
      function show(j, ev) {
        if (j === hover && j >= 0) { place(ev); return; }
        hover = j; dirty = true;
        if (j < 0) { tipEl.hidden = true; kick(); return; }
        var who = d.pools[d.p[j]];
        tipEl.textContent = "";   // every line below is a text node: pool names come from coinbase text
        var line = function (text, cls) { var el = document.createElement("div"); if (cls) el.className = cls; el.textContent = text; tipEl.appendChild(el); return el; };
        line("Block " + Hh[j], "th");
        var gl = line(GRADE_NAMES[G[j]] + (G[j] ? ", " + tenths(d.s[j]) + " sewage" : ""));
        var sw = document.createElement("i"); sw.style.background = ink.g[G[j]]; gl.insertBefore(sw, gl.firstChild);
        line(tenths(d.f[j]) + " full, " + who[1]);
        line(new Date(T[j] * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC", "faint");
        var cnt = byWho[who[0]].length;
        line("Lit: the " + (cnt === 1 ? "only block" : num(cnt) + " blocks") + " of " + who[0] + " since the fork.", "faint");
        tipEl.hidden = false;
        place(ev);
        kick();
      }
      function place(ev) {
        var rect = box.getBoundingClientRect(), x = ev.clientX - rect.left, y = ev.clientY - rect.top;
        var tw = tipEl.offsetWidth, th = tipEl.offsetHeight;
        tipEl.style.left = Math.max(4, Math.min(rect.width - tw - 4, x + 14)) + "px";
        tipEl.style.top = (y - th - 12 < 0 ? y + 18 : y - th - 12) + "px";
      }
      var lastType = "mouse";
      cv.addEventListener("pointerdown", function (ev) { lastType = ev.pointerType || "mouse"; });
      cv.addEventListener("pointermove", function (ev) { if (ev.pointerType === "mouse") show(pick(ev), ev); });
      cv.addEventListener("pointerleave", function (ev) { if (ev.pointerType === "mouse") show(-1); });
      cv.addEventListener("click", function (ev) {
        var j = pick(ev);
        if (j < 0) { show(-1); return; }
        // a tap shows the block first; a second tap on it opens it, as a click does
        if (lastType !== "mouse" && hover !== j) { show(j, ev); return; }
        window.location.href = "/block/" + Hh[j] + "/";
      });
      if ("IntersectionObserver" in window) new IntersectionObserver(function (es) {
        visible = es[0].isIntersecting;
        if (!visible) return;
        var rect = cv.getBoundingClientRect();
        if (rect.width !== W || rect.height !== H) size();   // resized while the canvas had no size
        kick();
      }).observe(cv);
      document.addEventListener("visibilitychange", function () { if (!document.hidden) kick(); });
      window.addEventListener("resize", function () { size(); kick(); });
      if (window.matchMedia) {
        var mq = window.matchMedia("(prefers-color-scheme: dark)");
        if (mq.addEventListener) mq.addEventListener("change", function () { readColors(); dirty = true; kick(); });
      }
      buttons.forEach(function (b) { b.classList.toggle("on", +b.dataset.mode === to); b.setAttribute("aria-pressed", +b.dataset.mode === to ? "true" : "false"); });
      size();
      box.classList.add("ready");
      // The first look: the blocks in the order they were mined, then the sewage floats to the top.
      if (!reduce) whenSeen(cv, function () { setTimeout(function () { setMode(1); }, 900); });
      if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { dirty = true; kick(); });
      kick();
    }).catch(function () { sec.hidden = true; });
  }

  document.querySelectorAll(".glass[data-fill]").forEach(jar);
  document.querySelectorAll(".chainbox[data-src]").forEach(chain);
  // The podium's gauges grow from nothing once they are in view. Until then, or when that never happens
  // (a print, a page saved or read without scrolling), they stand at their full share.
  if (!reduce && "IntersectionObserver" in window) {
    document.querySelectorAll(".podium").forEach(function (group) {
      var io = new IntersectionObserver(function (es) {
        if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); group.classList.add("grow"); }
      });
      io.observe(group);
    });
  }
})();
