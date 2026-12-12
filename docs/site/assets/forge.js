/** DYNAMIS hero — the federation drawn as what it does.
 *
 *  cards      provider GPUs on the left, each on its own plinth: board, heatsink fins, a spinning fan, an edge light
 *             in its system's colour, and slot lamps (green free, amber busy)
 *  ghost      a dashed card that is no one's yet: "your GPU"
 *  relay      the hexagonal relay in the middle, its core glowing, two rings turning around it
 *  tunnels    each card's outbound tunnel into the relay; the relay's lines out to the buyers
 *  buyers     ARGUS, HESTIA, API clients and the AIMarket Hub floating on the right
 *  packets    a request leaves a buyer, passes the relay and reaches the card that will finish first; the answer
 *             comes back the same way
 *
 * LIVE when the relay answers GET /v1/providers: the cards are the providers online now, with their GPU, memory,
 * system and slots. ILLUSTRATION otherwise — badged as such, because a picture of a provider is not a provider.
 * Soft shadows (PCF with a blur radius) fall on a dark floor; bloom lights the cores and packets.
 */
import * as THREE from "./vendor/three/three.module.min.js";
import { EffectComposer } from "./vendor/three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "./vendor/three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "./vendor/three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "./vendor/three/addons/postprocessing/OutputPass.js";

const RELAY = "https://dynamis.modelmarket.dev";
const VIOLET = 0x7c5cff, TEAL = 0x22c3a6, AMBER = 0xffb547, GREEN = 0x3ddc84;
const OS_COLOR = { windows: 0x4f8cff, darwin: TEAL, linux: AMBER };

const ILLUSTRATION = [
  { name: "RTX 4060 Laptop", gpu: "NVIDIA RTX 4060", mem: "8 GB", os: "windows", engine: "ollama", slots: 2, running: 1 },
  { name: "Apple M4", gpu: "Apple M4", mem: "24 GB", os: "darwin", engine: "lmstudio", slots: 2, running: 0 },
];
const BUYERS = ["ARGUS", "HESTIA", "API", "Hub"];

async function fetchLive() {
  try {
    const res = await fetch(`${RELAY}/v1/providers`, { mode: "cors", cache: "no-store" });
    if (!res.ok) return null;
    const body = await res.json();
    const rows = Array.isArray(body?.providers) ? body.providers : [];
    return rows.filter((p) => p && typeof p.id === "string" && p.status !== "paused").slice(0, 5).map((p) => {
      const gpu = p.gpu || {};
      const load = p.load || {};
      return {
        name: String(gpu.name || p.name || p.id).replace(/^NVIDIA GeForce /, "").slice(0, 24),
        gpu: String(gpu.name || "GPU").slice(0, 28),
        mem: gpu.vramTotalGb ? `${Math.round(gpu.vramTotalGb)} GB` : "",
        os: String(p.os || "").split("/")[0],
        engine: String((p.models || []).find((m) => m && m.engine)?.engine || ""),
        slots: Number(load.slots) || 2,
        running: Number(load.running) || 0,
      };
    });
  } catch {
    return null; // the relay does not allow this origin yet, or is unreachable: draw the illustration
  }
}

function label(lines, { width = 512, accent = "#22c3a6" } = {}) {
  const c = document.createElement("canvas");
  c.width = width; c.height = 64 + 44 * (lines.length - 1);
  const g = c.getContext("2d");
  g.fillStyle = "rgba(14,17,34,0.82)";
  const r = 18; const w = c.width, h = c.height;
  g.beginPath(); g.moveTo(r, 0); g.arcTo(w, 0, w, h, r); g.arcTo(w, h, 0, h, r); g.arcTo(0, h, 0, 0, r); g.arcTo(0, 0, w, 0, r); g.fill();
  g.fillStyle = accent; g.fillRect(0, 14, 6, h - 28);
  g.textBaseline = "middle";
  lines.forEach((t, i) => {
    g.fillStyle = i === 0 ? "#ffffff" : "#aab0d6";
    g.font = i === 0 ? "600 34px Inter, Segoe UI, Helvetica, Arial, sans-serif" : "28px Inter, Segoe UI, Helvetica, Arial, sans-serif";
    g.fillText(t, 26, 34 + 44 * i);
  });
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 4;
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
  s.scale.set(c.width / 150, c.height / 150, 1);
  s.renderOrder = 10;
  return s;
}

export function mountForge(canvas, { reducedMotion = false, onLive = () => {}, text = (k, d) => d } = {}) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
  } catch {
    return null;
  }
  const small = Math.min(window.innerWidth, window.innerHeight) < 700;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, small ? 1.5 : 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.0;
  renderer.setClearColor(0x000000, 0);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;

  const scene = new THREE.Scene();
  scene.fog = new THREE.FogExp2(0x0d1020, 0.03);
  const camera = new THREE.PerspectiveCamera(34, 1, 0.1, 200);
  const stage = new THREE.Group();
  scene.add(stage);

  // ── light: a cool sky, a warm key that casts soft shadows, a violet rim from behind ──
  scene.add(new THREE.HemisphereLight(0xc4ccff, 0x0b0d1a, 1.1));
  const key = new THREE.DirectionalLight(0xfff1e0, 3.2);
  key.position.set(-6, 11, 7);
  key.castShadow = true;
  key.shadow.mapSize.set(small ? 1024 : 2048, small ? 1024 : 2048);
  key.shadow.camera.left = -14; key.shadow.camera.right = 14;
  key.shadow.camera.top = 10; key.shadow.camera.bottom = -10;
  key.shadow.camera.near = 1; key.shadow.camera.far = 40;
  key.shadow.radius = 6;            // soft penumbra
  key.shadow.blurSamples = 16;
  key.shadow.bias = -0.0006;
  key.shadow.normalBias = 0.02;
  scene.add(key);
  const rim = new THREE.PointLight(VIOLET, 40, 30, 1.8);
  rim.position.set(2, 4, -6);
  scene.add(rim);

  // ── floor ──
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(240, 240),
    new THREE.MeshStandardMaterial({ color: 0x10142a, roughness: 0.92, metalness: 0.1 }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = -1.2;
  floor.receiveShadow = true;
  stage.add(floor);
  const grid = new THREE.GridHelper(120, 120, 0x2a3160, 0x1a1f40);
  grid.position.y = -1.19;
  grid.material.transparent = true; grid.material.opacity = 0.35;
  stage.add(grid);

  // ── relay ──
  const relay = new THREE.Group();
  relay.position.set(0, 0.6, 0);
  const shell = new THREE.Mesh(new THREE.CylinderGeometry(1.25, 1.25, 1.7, 6, 1),
    new THREE.MeshStandardMaterial({ color: 0x2a2266, metalness: 0.75, roughness: 0.28, emissive: 0x1a1040, emissiveIntensity: 0.6 }));
  shell.castShadow = true; shell.receiveShadow = true;
  relay.add(shell);
  const core = new THREE.Mesh(new THREE.IcosahedronGeometry(0.62, 1),
    new THREE.MeshStandardMaterial({ color: 0x9a86ff, emissive: VIOLET, emissiveIntensity: 1.3, roughness: 0.3 }));
  core.position.y = 1.35;
  relay.add(core);
  const ringMat = new THREE.MeshStandardMaterial({ color: TEAL, emissive: TEAL, emissiveIntensity: 1.2, metalness: 0.4, roughness: 0.4 });
  const ringA = new THREE.Mesh(new THREE.TorusGeometry(1.9, 0.035, 12, 96), ringMat);
  const ringB = new THREE.Mesh(new THREE.TorusGeometry(2.3, 0.025, 12, 96), ringMat.clone());
  ringB.material.color.setHex(VIOLET); ringB.material.emissive.setHex(VIOLET);
  ringA.position.y = ringB.position.y = 0.6;
  ringA.castShadow = ringB.castShadow = true;
  relay.add(ringA, ringB);
  const plinth = new THREE.Mesh(new THREE.CylinderGeometry(1.7, 1.9, 0.5, 6),
    new THREE.MeshStandardMaterial({ color: 0x161a33, roughness: 0.7, metalness: 0.3 }));
  plinth.position.y = -1.0; plinth.castShadow = true; plinth.receiveShadow = true;
  relay.add(plinth);
  let relayLabel = null;
  function relabelRelay() {
    if (relayLabel) relay.remove(relayLabel);
    relayLabel = label([text("scene_relay", "relay"), text("scene_relay_sub", "route · queue · ETA")], { width: 440, accent: "#7c5cff" });
    relayLabel.position.set(3.4, 1.1, 0.8);
    relay.add(relayLabel);
  }
  relabelRelay();
  stage.add(relay);

  // ── a provider card ──
  const fans = [];
  function card(p, ghost = false) {
    const g = new THREE.Group();
    const color = OS_COLOR[p.os] ?? TEAL;
    if (ghost) {
      const box = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(2.6, 0.34, 1.4)),
        new THREE.LineDashedMaterial({ color: 0x8a90c0, dashSize: 0.12, gapSize: 0.09, transparent: true, opacity: 0.7 }));
      box.computeLineDistances();
      g.add(box);
      const l = label([text("scene_ghost", "your GPU"), text("scene_ghost_sub", "one command to join")], { width: 440, accent: "#8a90c0" });
      l.position.set(0, 1.15, 0);
      g.add(l);
      return { group: g, lamps: [] };
    }
    const metal = new THREE.MeshStandardMaterial({ color: 0x3a4272, metalness: 0.7, roughness: 0.32 });
    const board = new THREE.Mesh(new THREE.BoxGeometry(2.6, 0.18, 1.4), metal);
    board.castShadow = board.receiveShadow = true;
    g.add(board);
    const finMat = new THREE.MeshStandardMaterial({ color: 0x6b74a8, metalness: 0.85, roughness: 0.22 });
    for (let i = 0; i < (small ? 9 : 15); i++) {
      const fin = new THREE.Mesh(new THREE.BoxGeometry(0.035, 0.28, 1.15), finMat);
      fin.position.set(-1.1 + i * (2.2 / ((small ? 9 : 15) - 1)), 0.23, 0);
      fin.castShadow = true;
      g.add(fin);
    }
    const fan = new THREE.Group();
    const hub = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 0.06, 20),
      new THREE.MeshStandardMaterial({ color: 0x0e1124, metalness: 0.5, roughness: 0.5 }));
    fan.add(hub);
    for (let i = 0; i < 7; i++) {
      const blade = new THREE.Mesh(new THREE.BoxGeometry(0.36, 0.015, 0.09),
        new THREE.MeshStandardMaterial({ color: 0x5a6290, metalness: 0.4, roughness: 0.5 }));
      blade.position.x = 0.2; blade.rotation.x = 0.35;
      const arm = new THREE.Group(); arm.rotation.y = (i / 7) * Math.PI * 2; arm.add(blade); fan.add(arm);
    }
    fan.position.set(0.55, 0.42, 0);
    fan.castShadow = true;
    g.add(fan); fans.push(fan);
    const strip = new THREE.Mesh(new THREE.BoxGeometry(2.62, 0.05, 0.05),
      new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 2.2 }));
    strip.position.set(0, -0.05, 0.72);
    g.add(strip);
    const lamps = [];
    for (let i = 0; i < Math.min(4, p.slots); i++) {
      const busy = i < p.running;
      const lamp = new THREE.Mesh(new THREE.SphereGeometry(0.07, 16, 12),
        new THREE.MeshStandardMaterial({ color: busy ? AMBER : GREEN, emissive: busy ? AMBER : GREEN, emissiveIntensity: 2.4 }));
      lamp.position.set(-1.05 + i * 0.24, 0.13, 0.62);
      g.add(lamp); lamps.push(lamp);
    }
    const base = new THREE.Mesh(new THREE.BoxGeometry(2.9, 0.5, 1.7),
      new THREE.MeshStandardMaterial({ color: 0x151933, roughness: 0.75, metalness: 0.25 }));
    base.position.y = -0.55; base.castShadow = base.receiveShadow = true;
    g.add(base);
    const pillar = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.32, 2.4, 12),
      new THREE.MeshStandardMaterial({ color: 0x151933, roughness: 0.7, metalness: 0.35 }));
    pillar.position.y = -1.95; pillar.castShadow = true;
    g.add(pillar);
    const l = label([p.name, [p.mem, p.engine, p.os].filter(Boolean).join(" · ")],
      { width: 460, accent: "#" + color.toString(16).padStart(6, "0") });
    l.position.set(0, 1.2, 0);
    g.add(l);
    return { group: g, lamps };
  }

  // ── buyers ──
  const buyers = BUYERS.map((name, i) => {
    const g = new THREE.Group();
    const orb = new THREE.Mesh(new THREE.IcosahedronGeometry(0.32, 2),
      new THREE.MeshStandardMaterial({ color: 0xc9bfff, emissive: VIOLET, emissiveIntensity: 0.6, metalness: 0.3, roughness: 0.35 }));
    orb.castShadow = true;
    g.add(orb);
    const l = label([name], { width: 260, accent: "#7c5cff" });
    l.position.set(0, 0.62, 0);
    g.add(l);
    g.position.set((i - 1.5) * 1.85, 0.3, 4.2);
    g.userData.phase = i * 1.3;
    stage.add(g);
    return g;
  });

  // ── tunnels, packets ──
  let providers = [];
  const tunnels = new THREE.Group(); stage.add(tunnels);
  const tunnelMat = new THREE.MeshStandardMaterial({ color: TEAL, emissive: TEAL, emissiveIntensity: 0.5, transparent: true, opacity: 0.55 });
  const buyerMat = new THREE.MeshStandardMaterial({ color: VIOLET, emissive: VIOLET, emissiveIntensity: 0.5, transparent: true, opacity: 0.5 });
  const relayIn = new THREE.Vector3(relay.position.x, relay.position.y + 0.1, 0);
  function curve(a, b, lift) {
    const mid = a.clone().lerp(b, 0.5); mid.y += lift;
    return new THREE.CatmullRomCurve3([a, mid, b]);
  }
  function tube(c, mat) {
    const m = new THREE.Mesh(new THREE.TubeGeometry(c, 48, 0.025, 8, false), mat);
    tunnels.add(m);
  }
  const buyerCurves = buyers.map((b) => { const c = curve(relayIn, b.position.clone(), 0.9); tube(c, buyerMat); return c; });

  function layout(list) {
    for (const p of providers) stage.remove(p.group);
    tunnels.clear();
    buyerCurves.forEach((c) => tube(c, buyerMat));
    const all = [...list.map((p) => ({ p, ghost: false })), { p: {}, ghost: true }];
    providers = all.map(({ p, ghost }, i) => {
      const c = card(p, ghost);
      const n = all.length;
      const x = (i - (n - 1) / 2) * 3.0;
      c.group.position.set(x, 1.7, -4.6 - Math.abs(x) * 0.12);
      c.group.scale.setScalar(1.2);
      c.group.rotation.set(0.42, -x * 0.06, 0);   // tipped toward the camera: fins and fan in view
      stage.add(c.group);
      const from = c.group.position.clone(); from.y += 0.2; from.z += 0.8;
      c.curve = curve(from, relayIn, 1.1);
      if (!ghost) tube(c.curve, tunnelMat);
      c.ghost = ghost;
      return c;
    });
  }
  layout(ILLUSTRATION);

  const packetGeo = new THREE.SphereGeometry(0.09, 16, 12);
  const reqMat = new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: VIOLET, emissiveIntensity: 4 });
  const ansMat = new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: TEAL, emissiveIntensity: 4 });
  const packets = [];
  function sendRequest() {
    const live = providers.filter((p) => !p.ghost);
    if (!live.length) return;
    const b = Math.floor(Math.random() * buyerCurves.length);
    const target = live[Math.floor(Math.random() * live.length)];
    const m = new THREE.Mesh(packetGeo, reqMat);
    stage.add(m);
    packets.push({ mesh: m, legs: [{ c: buyerCurves[b], rev: true }, { c: target.curve, rev: true }], back: [{ c: target.curve, rev: false }, { c: buyerCurves[b], rev: false }], t: 0, leg: 0, target });
  }

  // ── framing ──
  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(256, 256), 0.55, 0.45, 0.32);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());
  const pointer = { x: 0, y: 0, tx: 0, ty: 0 };
  const look = new THREE.Vector3(0, 0, 0);
  let tall = false;
  function fit() {
    const w = canvas.clientWidth || window.innerWidth;
    const h = canvas.clientHeight || window.innerHeight;
    renderer.setSize(w, h, false);
    composer.setSize(w, h);
    bloom.resolution.set(w / 2, h / 2);
    camera.aspect = w / h;
    // On a wide screen the hero text owns the left: the scene shifts right. On a phone the text sits below the
    // scene, so the camera looks lower and the scene rises into the top of the frame.
    tall = camera.aspect < 0.8;
    stage.position.x = camera.aspect > 1.2 ? Math.min(5.4, 3.0 * camera.aspect) : 0;
    look.set(0, tall ? -6.5 : 0, 0);
    camera.position.set(0, tall ? 12 : 10, tall ? 30 : 19.5);
    camera.updateProjectionMatrix();
  }
  new ResizeObserver(() => { fit(); if (reducedMotion) frame(0); }).observe(canvas);
  fit();
  window.addEventListener("pointermove", (e) => {
    pointer.tx = (e.clientX / window.innerWidth - 0.5) * 2;
    pointer.ty = (e.clientY / window.innerHeight - 0.5) * 2;
  }, { passive: true });

  // ── time ──
  let elapsed = 0, nextSend = 0.3;
  function frame(dt) {
    elapsed += dt;
    pointer.x += (pointer.tx - pointer.x) * Math.min(1, dt * 2);
    pointer.y += (pointer.ty - pointer.y) * Math.min(1, dt * 2);
    const sway = Math.sin(elapsed * 0.12) * 0.12;
    camera.position.x = Math.sin(sway) * 3.5 + pointer.x * 1.6;
    camera.position.y = (tall ? 12 : 10) - pointer.y * 1.0;
    camera.lookAt(look);

    core.rotation.y += dt * 0.6; core.rotation.x += dt * 0.25;
    core.material.emissiveIntensity = 1.2 + Math.sin(elapsed * 2.2) * 0.3;
    ringA.rotation.x = Math.PI / 2 + Math.sin(elapsed * 0.5) * 0.25; ringA.rotation.z += dt * 0.5;
    ringB.rotation.x = Math.PI / 2 - Math.sin(elapsed * 0.4) * 0.3; ringB.rotation.z -= dt * 0.35;
    for (const f of fans) f.rotation.y += dt * 9;
    for (const b of buyers) b.children[0].position.y = Math.sin(elapsed * 1.1 + b.userData.phase) * 0.15;

    if (!reducedMotion && elapsed > nextSend) { sendRequest(); nextSend = elapsed + 0.7 + Math.random() * 0.9; }
    for (let i = packets.length - 1; i >= 0; i--) {
      const pk = packets[i];
      pk.t += dt * 0.55;
      const legs = pk.answer ? pk.back : pk.legs;
      const leg = legs[pk.leg];
      const u = Math.min(1, pk.t);
      pk.mesh.position.copy(leg.c.getPointAt(leg.rev ? 1 - u : u));
      if (pk.t >= 1) {
        pk.t = 0; pk.leg++;
        if (pk.leg >= legs.length) {
          if (!pk.answer) {
            pk.answer = true; pk.leg = 0; pk.mesh.material = ansMat;
            const lamp = pk.target.lamps[0];
            if (lamp) { lamp.material.emissive.setHex(AMBER); setTimeout(() => lamp.material.emissive.setHex(GREEN), 900); }
          } else { stage.remove(pk.mesh); packets.splice(i, 1); }
        }
      }
    }
    composer.render(dt);
  }

  // ── the loop: paused off screen and in a background tab ──
  let visible = true, last = performance.now();
  new IntersectionObserver((items) => { visible = items.some((it) => it.isIntersecting); }).observe(canvas);
  function loop() {
    requestAnimationFrame(loop);
    const now = performance.now();
    const dt = (now - last) / 1000; last = now;
    if (!visible || document.hidden) return;
    frame(Math.min(0.05, dt));
  }
  frame(0.016);
  if (reducedMotion) {
    sendRequest(); sendRequest();
    for (let i = 0; i < 30; i++) frame(0.04);
  } else {
    loop();
  }

  let current = ILLUSTRATION;
  // ── live data ──
  fetchLive().then((list) => {
    if (list && list.length) current = list;
    if (list && list.length) {
      layout(list);
      onLive(list);
    } else {
      onLive(null);
    }
    if (reducedMotion) frame(0);
  });
  return {
    get providers() { return providers.length; },
    relabel() { relabelRelay(); layout(current); if (reducedMotion) frame(0); },
  };
}
