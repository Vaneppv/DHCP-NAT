/**
 * Punto de entrada del visualizador LIVE.
 *
 * La página NO tiene modo simulación: siempre lee el estado real de Docker
 * desde dashboard.py. Si el dashboard no está disponible, muestra un overlay
 * con instrucciones y no dibuja datos inventados.
 */

import { fetchState, runAction, addPc, removePc } from "./js/api.js";
import * as ui from "./js/ui.js";
import * as anim from "./js/animation.js";
import { initWindows, inspectDevice } from "./js/devices.js";

const POLL_MS = 2000;
const TOUR_KIND = { dora: "dora", traffic: "snat", dnat: "dnat" };

const app = {
  timer: null,
  paused: false,
  running: false,
  ready: false,
  primed: false,
  last: null,
  lastCounters: null,
  seenDhcp: new Set(),
};

// Hook de depuración para inspeccionar el estado desde la consola del navegador.
window.__dhcpApp = app;

function markReady() {
  if (app.ready) return;
  app.ready = true;
  ui.showLiveButton();
}

function splitLines(text) {
  return (text || "")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

/**
 * Convierte cambios reales del laboratorio en animaciones de la topología:
 * nuevos eventos DHCP y aumentos de los contadores SNAT/DNAT.
 */
function handleLiveActivity(data) {
  const dhcpLines = splitLines(data.dhcp_events);
  const counters = {
    snat: data.nat.masquerade_pkts,
    dnat: data.nat.dnat_pkts,
  };

  // Primera lectura: solo tomamos línea base, sin animar el histórico.
  if (!app.primed) {
    for (const line of dhcpLines) app.seenDhcp.add(line);
    app.lastCounters = counters;
    app.primed = true;
    return;
  }

  const previous = app.lastCounters || counters;

  // Durante una demo, el tour animado ya está reproduciendo la secuencia.
  if (app.running) {
    for (const line of dhcpLines) app.seenDhcp.add(line);
    app.lastCounters = counters;
    return;
  }

  for (const line of dhcpLines) {
    if (app.seenDhcp.has(line)) continue;
    app.seenDhcp.add(line);
    const match = line.match(/DHCP(DISCOVER|OFFER|REQUEST|ACK)\b/);
    if (match) anim.playDoraEvent(`DHCP${match[1]}`);
  }
  if (app.seenDhcp.size > 500) app.seenDhcp.clear();

  if (counters.snat > previous.snat) anim.playActivity("snat");
  if (counters.dnat > previous.dnat) anim.playActivity("dnat");
  app.lastCounters = counters;
}

async function refresh() {
  try {
    const data = await fetchState();
    app.last = data;
    ui.renderState(data);
    ui.renderEvents(data);
    handleLiveActivity(data);
    ui.hideRequiredOverlay();
    markReady();
    return true;
  } catch (error) {
    ui.showRequiredOverlay(error?.message || String(error));
    return false;
  }
}

function startPolling() {
  if (app.timer) return;
  app.timer = setInterval(() => {
    if (!app.paused && !app.running) refresh();
  }, POLL_MS);
}

function togglePause() {
  app.paused = !app.paused;
  ui.setPaused(app.paused);
}

async function addExtraPc() {
  ui.openConsole("add-pc");
  ui.clearConsole("$ POST /api/pcs\n\nCreando contenedor PC de oficina…\n");
  try {
    const data = await addPc();
    ui.appendConsole(
      `[+] ${data.name} creado (MAC ${data.mac})\n` +
      `    red: ${data.network}\n` +
      `    pidiendo IP por DHCP a dnsmasq…\n`
    );
    await waitForExtra(data.name);
    ui.appendConsole("[ok] PC visible en la topología.\n");
  } catch (error) {
    ui.appendConsole(`[error] ${error.message}`);
  }
}

async function waitForExtra(name) {
  for (let attempt = 0; attempt < 8; attempt++) {
    await refresh();
    const extra = (app.last?.extras || []).find((item) => item.name === name);
    if (extra && extra.ip) return;
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
}

async function removeLastPc(name) {
  const extras = app.last?.extras || [];
  const last = name ? extras.find((extra) => extra.name === name) : extras[extras.length - 1];
  ui.openConsole("remove-pc");
  if (!last) {
    ui.clearConsole("No hay PCs extra para quitar.\n");
    return;
  }
  ui.clearConsole(`$ DELETE /api/pcs/${last.name}\n\nQuitando ${last.name}…\n`);
  try {
    await removePc(last.name);
    ui.appendConsole(`[+] ${last.name} eliminado.\n`);
    await refresh();
  } catch (error) {
    ui.appendConsole(`[error] ${error.message}`);
  }
}

function execute(action) {
  if (app.running) return;
  app.running = true;
  ui.setControlsBusy(true);

  const kind = TOUR_KIND[action];
  if (kind) anim.startTour(kind);

  ui.openConsole(action);
  ui.clearConsole(`$ python3 demo_redes.py --presentacion --sin-pausa ${action}\n`);

  runAction(action, {
    onLine: (line) => ui.appendConsole(line),
    onDone: async (code) => {
      ui.appendConsole(`\n[fin] código ${code}`);
      anim.stopTour();
      // Refrescamos con app.running todavía en true para que los contadores
      // actualizados queden como línea base (sin repetir la animación).
      await refresh();
      app.running = false;
      ui.setControlsBusy(false);
    },
    onError: () => {
      ui.appendConsole("\n[error] no se pudo conectar con /api/run");
      app.running = false;
      ui.setControlsBusy(false);
      anim.stopTour();
    },
  });
}

function bindEvents() {
  document.addEventListener("click", (event) => {
    const target = event.target.closest("[data-action]");
    if (target) {
      switch (target.dataset.action) {
        case "run":
          execute(target.dataset.run);
          return;
        case "add-pc":
          addExtraPc();
          return;
        case "remove-pc":
          removeLastPc(target.dataset.name);
          return;
        case "refresh":
          refresh();
          return;
        case "pause-live":
          togglePause();
          return;
        case "toggle-inspector":
          ui.toggleWindow("inspector-window");
          return;
        case "toggle-cli":
          ui.togglePanel("cli-window");
          return;
        case "toggle-live":
          ui.togglePanel("live-window");
          return;
        case "open-dashboard":
          location.href = "/";
          return;
      }
    }

    const device = event.target.closest("[data-device]");
    if (device) inspectDevice(device.dataset.device, app.last);
  });

  window.addEventListener("keydown", (event) => {
    if (event.target.matches("input, textarea")) return;
    if (event.key === "1") execute("dora");
    else if (event.key === "2") execute("traffic");
    else if (event.key === "3") execute("dnat");
    else if (event.key === " ") {
      event.preventDefault();
      togglePause();
    } else if (event.key.toLowerCase() === "n") refresh();
    else if (event.key.toLowerCase() === "a") addExtraPc();
    else if (event.key.toLowerCase() === "d") removeLastPc();
  });
}

async function init() {
  initWindows();
  bindEvents();

  if (location.protocol !== "http:" && location.protocol !== "https:") {
    ui.showRequiredOverlay("La página se abrió con file://; debe servirse desde dashboard.py.");
    return;
  }

  // Se reintenta solo: si el dashboard arranca después, la vista se recupera.
  startPolling();
  await refresh();
}

await init();
