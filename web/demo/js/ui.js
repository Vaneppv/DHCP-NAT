/**
 * Render del estado real del laboratorio en el lienzo SVG y los paneles.
 * No hace fetch: recibe el snapshot ya resuelto por api.js.
 */

const DEVICE_BY_CONTAINER = {
  dhcp_server: "dev-dhcp_server",
  pc_oficina: "dev-pc_oficina",
  nodo_red: "dev-nodo_red",
  router_nat: "dev-router_nat",
  servidor_externo: "dev-servidor_externo",
};

const ACTION_LABELS = {
  dora: "Capturando intercambio DORA",
  traffic: "Generando tráfico SNAT / MASQUERADE",
  dnat: "Probando DNAT / Port Forwarding",
  "add-pc": "Agregando PC de oficina",
  "remove-pc": "Quitando PC de oficina",
};

const SVG_NS = "http://www.w3.org/2000/svg";
const extraNodes = new Map();

const $ = (id) => document.getElementById(id);

function setText(id, value) {
  const el = $(id);
  if (!el) return;
  const text = value === undefined || value === null || value === "" ? "—" : String(value);
  el.textContent = text;
  el.title = text;
}

export function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

function leaseText(lease) {
  if (!lease || !lease.ip) return "";
  let text = `${lease.ip} · ${lease.mac}`;
  const expiry = parseInt(lease.expiry, 10);
  if (expiry) {
    const remaining = expiry * 1000 - Date.now();
    if (remaining > 0) text += ` (restan ${fmtDuration(remaining / 1000)})`;
  }
  return text;
}

export function setBadge(text, kind) {
  const badge = $("live-badge");
  if (!badge) return;
  badge.textContent = text;
  badge.className = "live-badge" + (kind ? " " + kind : "");
}

export function renderState(data) {
  const total = data.containers.length || 5;
  const running = data.running_count;
  const pct = Math.round((running / total) * 100);
  const lease = leaseText(data.lease);

  // Barra superior
  $("hud-progress-fill").style.width = pct + "%";
  $("hud-progress-pct").textContent = `${running}/${total}`;
  setText("hud-scenario-tag", data.all_running ? "LIVE · laboratorio completo" : `LIVE · ${running}/${total} UP`);
  setText("hud-step-timer", "⏱ " + data.timestamp);
  setText("hud-proto-pill", "actualizado " + data.timestamp);
  setBadge(data.all_running ? `LIVE · ${running}/${total} UP` : `LIVE · ${running}/${total} UP`, data.all_running ? "ok" : "warn");

  // Panel LIVE
  setText("live-containers", `${running}/${total} UP`);
  setText("live-pc-ip", data.pc_ip);
  setText("live-gw", data.pc_gateway);
  setText("live-snat", `${data.nat.masquerade_pkts} conex · ${data.nat.masquerade_bytes} B`);
  setText("live-dnat", `${data.nat.dnat_pkts} conex · ${data.nat.dnat_bytes} B`);
  setText("live-lease", lease);
  $("live-dhcp").textContent = data.dhcp_events || "(sin eventos DORA todavía)";
  $("live-http").textContent = data.http_events || "(sin visitas HTTP todavía)";
  setText("live-updated", "Actualizado " + data.timestamp);
  setText("live-origin", location.host);

  // Inspector
  setText("st-pc-ip", data.pc_ip);
  setText("st-gw", data.pc_gateway);
  setText("st-nat", `SNAT ${data.nat.masquerade_pkts} · DNAT ${data.nat.dnat_pkts}`);
  setText("st-seen", lease);
  setText("pdu-device-pill", `${running}/${total} contenedores · ${data.pc_ip || "sin IP"}`);

  // Lienzo
  const svgIp = $("svg-pc-ip");
  if (svgIp) svgIp.textContent = data.pc_ip || "sin concesión";
  applyDeviceStatus(data.containers);
  renderExtras(data.extras || []);
  setToast(data, running, total, lease);
}

function applyDeviceStatus(containers) {
  for (const container of containers) {
    const element = $(DEVICE_BY_CONTAINER[container.name]);
    if (element) element.classList.toggle("dev-down", !container.running);
  }
}

function extraPosition(slot) {
  const index = Math.max(1, slot) - 1;
  return { x: 470, y: 130 + index * 68 };
}

function createExtraNode(extra) {
  const { x, y } = extraPosition(extra.slot);
  const group = document.createElementNS(SVG_NS, "g");
  group.setAttribute("id", `extra-${extra.name}`);
  group.setAttribute("class", "device-node extra-node");
  group.setAttribute("data-device", extra.name);
  group.setAttribute("transform", `translate(${x}, ${y})`);
  group.innerHTML = `
    <line class="cable-line" x1="-46" y1="0" x2="${330 - x}" y2="${295 - y}" />
    <circle cx="-44" cy="0" r="3.5" fill="#16a34a" stroke="#ffffff" stroke-width="1" />
    <rect x="-26" y="-22" width="52" height="34" rx="3" fill="#cbd5e1" stroke="#334155" stroke-width="1.5" />
    <rect x="-22" y="-18" width="44" height="26" rx="1.5" fill="#0f172a" />
    <text x="0" y="-3" text-anchor="middle" fill="#38bdf8" font-family="Consolas, monospace" font-size="8" font-weight="700">DHCP</text>
    <rect x="-9" y="12" width="18" height="5" fill="#64748b" />
    <rect x="-19" y="17" width="38" height="4" rx="2" fill="#475569" />
    <text x="0" y="32" text-anchor="middle" fill="#0f172a" font-size="10.5" font-weight="700">${extra.name}</text>
    <text id="extra-ip-${extra.slot}" x="0" y="44" text-anchor="middle" fill="#16a34a" font-size="9" font-family="Consolas, monospace" font-weight="700">solicitando…</text>
    <g data-action="remove-pc" data-name="${extra.name}" style="cursor:pointer">
      <circle cx="24" cy="-22" r="8" fill="#dc2626" stroke="#ffffff" stroke-width="1" />
      <text x="24" y="-19" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="700">×</text>
    </g>
  `;
  return group;
}

export function renderExtras(extras) {
  const layer = $("extras-layer");
  if (!layer) return;

  const seen = new Set();
  for (const extra of extras) {
    seen.add(extra.name);
    let group = extraNodes.get(extra.name);
    if (!group) {
      group = createExtraNode(extra);
      layer.appendChild(group);
      extraNodes.set(extra.name, group);
    }
    group.classList.toggle("dev-down", !extra.running);
    const ipLabel = $(`extra-ip-${extra.slot}`);
    if (ipLabel) {
      ipLabel.textContent = extra.running
        ? (extra.ip || "solicitando DHCP…")
        : "detenido";
    }
  }

  for (const [name, group] of [...extraNodes]) {
    if (!seen.has(name)) {
      group.remove();
      extraNodes.delete(name);
    }
  }
}

function setToast(data, running, total, lease) {
  const toast = $("status-toast");
  if (!toast) return;
  if (data.all_running) {
    toast.textContent =
      `LIVE: ${running}/${total} contenedores activos. ` +
      `pc_oficina ${data.pc_ip || "sin IP"} · GW ${data.pc_gateway || "-"} · ` +
      `lease ${lease || "-"}. Usá 1/2/3 para ejecutar demos reales.`;
  } else {
    toast.textContent =
      `LIVE: ${running}/${total} contenedores activos. ` +
      `Revisá "docker compose up -d"; algunos recursos no estarán disponibles.`;
  }
}

export function renderEvents(data) {
  const list = $("event-list");
  if (!list) return;
  list.innerHTML = "";

  const rows = [];
  for (const line of (data.dhcp_events || "").split("\n")) {
    if (line.trim()) rows.push({ tag: "DHCP", text: line.trim() });
  }
  for (const line of (data.http_events || "").split("\n")) {
    if (line.trim()) rows.push({ tag: "HTTP", text: line.trim() });
  }

  if (rows.length === 0) {
    const empty = document.createElement("li");
    empty.className = "event-row live-row";
    const desc = document.createElement("div");
    desc.className = "event-desc";
    desc.textContent = "Sin eventos todavía. Ejecutá una demo real con los botones 1 / 2 / 3.";
    empty.appendChild(desc);
    list.appendChild(empty);
    return;
  }

  for (const row of rows) {
    const item = document.createElement("li");
    item.className = "event-row live-row";

    const head = document.createElement("div");
    head.className = "event-head";
    const tag = document.createElement("span");
    tag.className = "event-tag" + (row.tag === "HTTP" ? " http" : "");
    tag.textContent = row.tag;
    head.appendChild(tag);

    const text = document.createElement("div");
    text.className = "event-pkt";
    text.textContent = row.text;

    item.appendChild(head);
    item.appendChild(text);
    list.appendChild(item);
  }
}

export function showRequiredOverlay(detail) {
  const overlay = $("live-required");
  if (!overlay) return;
  overlay.classList.remove("hidden");
  const detailEl = $("live-required-detail");
  if (detailEl) detailEl.textContent = detail ? `Detalle: ${detail}` : "";
  setBadge("sin conexión", "err");
  setText("hud-proto-pill", "sin conexión");
}

export function hideRequiredOverlay() {
  $("live-required")?.classList.add("hidden");
}

export function showLiveButton() {
  $("btn-live")?.classList.remove("hidden");
}

export function openWindow(id) {
  $(id)?.classList.remove("hidden");
}

export function toggleWindow(id) {
  $(id)?.classList.toggle("hidden");
}

/** Alterna consola/panel LIVE sin que se superpongan. */
export function togglePanel(id) {
  const element = $(id);
  if (!element) return;
  const willOpen = element.classList.contains("hidden");
  element.classList.toggle("hidden");
  if (willOpen) {
    const other = id === "cli-window" ? "live-window" : id === "live-window" ? "cli-window" : null;
    if (other) $(other)?.classList.add("hidden");
  }
}

export function setPaused(paused) {
  const button = $("btn-play-pause");
  if (button) button.textContent = paused ? "▶ Reanudar LIVE (Espacio)" : "⏸ Pausa LIVE (Espacio)";
}

export function setControlsBusy(busy) {
  document.querySelectorAll('[data-action="run"]').forEach((button) => {
    button.disabled = busy;
  });
}

export function openConsole(action) {
  const title = $("cli-title");
  if (title) title.textContent = `Consola · ${ACTION_LABELS[action] || action}`;
  const sub = $("cli-sub");
  if (sub) sub.textContent = "Salida en vivo (SSE) desde demo_redes.py";
  $("live-window")?.classList.add("hidden");
  openWindow("cli-window");
}

export function clearConsole(text) {
  const box = $("cli-box");
  if (box) box.textContent = text || "";
}

export function appendConsole(line) {
  const box = $("cli-box");
  if (!box) return;
  box.textContent += line + "\n";
  box.scrollTop = box.scrollHeight;
}
