/**
 * Motor de animación del sobre PDU.
 *
 * Mueve un sobre SVG por los enlaces de la topología y resalta los equipos
 * y cables involucrados. Se alimenta de actividad REAL:
 *   - eventos DHCP del log de dnsmasq (DISCOVER/OFFER/REQUEST/ACK)
 *   - incrementos de los contadores SNAT / DNAT
 *   - ejecución de las demos (tour animado mientras dura el comando)
 */

const POS = {
  dhcp: { x: 140, y: 175 },
  pc: { x: 140, y: 305 },
  nodo: { x: 140, y: 440 },
  sw: { x: 330, y: 295 },
  router: { x: 590, y: 295 },
  ext: { x: 880, y: 295 },
};

const DEVICE_BY_POINT = new Map([
  ["140,175", "dev-dhcp_server"],
  ["140,305", "dev-pc_oficina"],
  ["140,440", "dev-nodo_red"],
  ["330,295", "dev-sw_lan"],
  ["590,295", "dev-router_nat"],
  ["880,295", "dev-servidor_externo"],
]);

const STYLE = {
  dhcp: { fill: "#fef08a", stroke: "#0284c7", tag: "#1e3a5f" },
  snat: { fill: "#ffedd5", stroke: "#d97706", tag: "#92400e" },
  dnat: { fill: "#dcfce7", stroke: "#16a34a", tag: "#166534" },
};

const CABLE_CLASS = {
  dhcp: "active-path",
  snat: "active-snat",
  dnat: "active-dnat",
};

const DORA_STEPS = [
  {
    kind: "dhcp",
    title: "DHCPDISCOVER",
    sub: "0.0.0.0:68 → 255.255.255.255:67",
    points: [POS.pc, POS.sw, POS.dhcp],
    cables: ["cable-pc", "cable-dhcp"],
  },
  {
    kind: "dhcp",
    title: "DHCPOFFER",
    sub: "192.168.10.2:67 → 192.168.10.50",
    points: [POS.dhcp, POS.sw, POS.pc],
    cables: ["cable-dhcp", "cable-pc"],
  },
  {
    kind: "dhcp",
    title: "DHCPREQUEST",
    sub: "0.0.0.0:68 → 255.255.255.255:67",
    points: [POS.pc, POS.sw, POS.dhcp],
    cables: ["cable-pc", "cable-dhcp"],
  },
  {
    kind: "dhcp",
    title: "DHCPACK",
    sub: "yiaddr 192.168.10.50 · lease 43200 s",
    points: [POS.dhcp, POS.sw, POS.pc],
    cables: ["cable-dhcp", "cable-pc"],
  },
];

const SNAT_STEPS = [
  {
    kind: "snat",
    title: "SNAT · salida",
    sub: "192.168.10.50 → 10.99.0.254 → 10.99.0.2:8000",
    points: [POS.pc, POS.sw, POS.router, POS.ext],
    cables: ["cable-pc", "cable-router-lan", "cable-router-wan"],
  },
  {
    kind: "snat",
    title: "SNAT · respuesta",
    sub: "10.99.0.2:8000 → 10.99.0.254 → 192.168.10.50",
    points: [POS.ext, POS.router, POS.sw, POS.pc],
    cables: ["cable-router-wan", "cable-router-lan", "cable-pc"],
  },
];

const DNAT_STEPS = [
  {
    kind: "dnat",
    title: "DNAT · entrada",
    sub: "10.99.0.2 → 10.99.0.254:8080 → 192.168.10.50:8000",
    points: [POS.ext, POS.router, POS.sw, POS.pc],
    cables: ["cable-router-wan", "cable-router-lan", "cable-pc"],
  },
  {
    kind: "dnat",
    title: "DNAT · respuesta",
    sub: "192.168.10.50:8000 → 10.99.0.254 → 10.99.0.2",
    points: [POS.pc, POS.sw, POS.router, POS.ext],
    cables: ["cable-pc", "cable-router-lan", "cable-router-wan"],
  },
];

const PATHS = { dora: DORA_STEPS, snat: SNAT_STEPS, dnat: DNAT_STEPS };
const DORA_INDEX = { DHCPDISCOVER: 0, DHCPOFFER: 1, DHCPREQUEST: 2, DHCPACK: 3 };

const $ = (id) => document.getElementById(id);

let queue = [];
let busy = false;
let tourTimer = null;
let tourActive = false;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function setActivity(text) {
  const pill = $("activity-pill");
  if (pill) pill.textContent = text;
}

function showPdu() {
  $("pdu-packet")?.classList.remove("hidden");
}

function hidePdu() {
  $("pdu-packet")?.classList.add("hidden");
}

function applyStyle(kind) {
  const style = STYLE[kind] || STYLE.dhcp;
  $("pdu-env")?.setAttribute("fill", style.fill);
  $("pdu-env")?.setAttribute("stroke", style.stroke);
  $("pdu-flap")?.setAttribute("stroke", style.stroke);
  $("pdu-tag-bg")?.setAttribute("fill", style.tag);
}

function setTag(step) {
  const title = $("pdu-tag-title");
  if (title) title.textContent = step.title;
  const sub = $("pdu-sub");
  if (sub) sub.textContent = step.sub;
}

export function clearHighlights() {
  document.querySelectorAll(".cable-line").forEach((line) => {
    line.classList.remove("active-path", "active-snat", "active-dnat");
  });
  document.querySelectorAll(".device-node").forEach((node) => {
    node.classList.remove("playing", "playing-snat", "playing-dnat");
  });
}

function highlightStep(step) {
  clearHighlights();
  const cableClass = CABLE_CLASS[step.kind] || "active-path";
  for (const cableId of step.cables || []) {
    $(cableId)?.classList.add(cableClass);
  }

  const endpoints = [step.points[0], step.points[step.points.length - 1]];
  for (const point of endpoints) {
    const deviceId = DEVICE_BY_POINT.get(`${point.x},${point.y}`);
    const node = deviceId ? $(deviceId) : null;
    if (!node) continue;
    node.classList.add("playing");
    if (step.kind !== "dhcp") node.classList.add(`playing-${step.kind}`);
  }
}

function animateStep(step, duration = 950) {
  return new Promise((resolve) => {
    applyStyle(step.kind);
    setTag(step);
    setActivity(`${step.kind.toUpperCase()} · ${step.title}`);
    showPdu();
    highlightStep(step);

    const points = step.points;
    const segments = [];
    let total = 0;
    for (let i = 0; i < points.length - 1; i++) {
      const length = Math.hypot(points[i + 1].x - points[i].x, points[i + 1].y - points[i].y);
      segments.push({ from: points[i], to: points[i + 1], length });
      total += length;
    }

    let start = null;
    const lastIndex = segments.length - 1;

    function frame(timestamp) {
      if (start === null) start = timestamp;
      const progress = Math.min(1, (timestamp - start) / duration);
      let distance = progress * total;
      let position = points[points.length - 1];

      for (let i = 0; i < segments.length; i++) {
        const segment = segments[i];
        if (distance <= segment.length || i === lastIndex) {
          const t = segment.length === 0 ? 1 : Math.min(1, distance / segment.length);
          position = {
            x: segment.from.x + (segment.to.x - segment.from.x) * t,
            y: segment.from.y + (segment.to.y - segment.from.y) * t,
          };
          break;
        }
        distance -= segment.length;
      }

      $("pdu-packet")?.setAttribute("transform", `translate(${position.x}, ${position.y})`);
      if (progress < 1) requestAnimationFrame(frame);
      else resolve();
    }

    requestAnimationFrame(frame);
  });
}

async function drain() {
  if (busy) return;
  busy = true;
  while (queue.length) {
    const steps = queue.shift();
    for (const step of steps) {
      await animateStep(step);
      await sleep(110);
    }
  }
  busy = false;
  hidePdu();
  clearHighlights();
  setActivity("idle");
}

function enqueue(steps) {
  if (!steps || steps.length === 0) return;
  queue.push(steps);
  if (!busy) drain();
}

/** Reproduce una secuencia completa (p. ej. el ida y vuelta de SNAT). */
export function playActivity(kind) {
  const steps = PATHS[kind];
  if (steps) enqueue(steps);
}

/** Reproduce solo la pata DORA indicada por un evento real de dnsmasq. */
export function playDoraEvent(eventName) {
  const index = DORA_INDEX[eventName];
  if (index === undefined) return;
  enqueue([DORA_STEPS[index]]);
}

/** Tour animado en bucle mientras se ejecuta una demo real. */
export function startTour(kind) {
  stopTour();
  const steps = PATHS[kind];
  if (!steps) return;
  tourActive = true;
  let index = 0;
  const tick = () => {
    if (!tourActive) return;
    enqueue([steps[index % steps.length]]);
    index += 1;
    tourTimer = setTimeout(tick, 1500);
  };
  tick();
}

export function stopTour() {
  tourActive = false;
  if (tourTimer) {
    clearTimeout(tourTimer);
    tourTimer = null;
  }
  queue.length = 0;
}
