// The home page's moving parts, each over or beside markup that stands without this file:
// - the latest sample, a glass jar drawn with WebGL over the jar's SVG; the SVG stays when there is no WebGL
//   or the shader does not compile.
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

  document.querySelectorAll(".glass[data-fill]").forEach(jar);
})();
