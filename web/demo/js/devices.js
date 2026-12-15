/**
 * Equipos del lienzo: datos de diagnóstico, inspección y ventanas flotantes.
 */

const DEVICE_CLI = {
  dhcp_server: {
    title: "dhcp_server · 192.168.10.2 (dnsmasq)",
    sub: "Servidor DHCP autoritativo en red_oficina",
    cli: `# docker/dhcp/entrypoint.sh
dnsmasq --no-daemon --port=0 --interface=eth0 \\
  --dhcp-range=192.168.10.50,192.168.10.80,255.255.255.0,12h \\
  --dhcp-option=option:router,192.168.10.254 \\
  --dhcp-option=option:dns-server,8.8.8.8,1.1.1.1 \\
  --dhcp-host=02:42:ac:11:00:50,192.168.10.50,pc-oficina,12h

$ cat /tmp/dnsmasq.leases
<expira> 02:42:ac:11:00:50 192.168.10.50 pc-oficina 01:02:42:ac:11:00:50`,
  },
  pc_oficina: {
    title: "pc_oficina · cliente DHCP + web :8000",
    sub: "MAC fija 02:42:ac:11:00:50 · Descarta IP Docker y pide DHCP",
    cli: `# 1) Borrar IP asignada por Docker y pedir DORA real:
$ ip addr flush dev eth0
$ udhcpc -i eth0 -n -q -f -s /opt/pc/udhcpc.script
udhcpc: broadcasting discover
udhcpc: broadcasting select for 192.168.10.50, server 192.168.10.2
udhcpc: lease of 192.168.10.50 obtained, lease time 43200

$ ip route
default via 192.168.10.254 dev eth0
192.168.10.0/24 dev eth0 scope link src 192.168.10.50`,
  },
  nodo_red: {
    title: "nodo_red · 192.168.10.3/24 (host interno fijo)",
    sub: "Host testigo en la misma LAN",
    cli: `$ ip -brief addr show dev eth0
eth0@if11  UP  192.168.10.3/24

$ ip route
default via 192.168.10.254 dev eth0`,
  },
  sw_lan: {
    title: "SW-Oficina · Bridge LAN 192.168.10.0/24",
    sub: "Dominio de broadcast L2 donde viajan DISCOVER y REQUEST",
    cli: `# Bridge red_oficina (192.168.10.0/24)
# Reenvía frames broadcast (ff:ff:ff:ff:ff:ff) entre:
  Fa0/1 -> dhcp_server (192.168.10.2)
  Fa0/2 -> pc_oficina  (02:42:ac:11:00:50 -> 192.168.10.50)
  Fa0/3 -> nodo_red    (192.168.10.3)
  Gi0/1 -> router_nat  (192.168.10.254)`,
  },
  router_nat: {
    title: "router_nat · .10.254 (LAN) ⇄ 10.99.0.254 (WAN)",
    sub: "IP Forwarding + SNAT (MASQUERADE) + DNAT (:8080 -> :8000)",
    cli: `# Activar enrutamiento IPv4 entre subredes
$ sysctl -w net.ipv4.ip_forward=1

# SNAT / MASQUERADE: ocultar la red privada al salir a Internet
$ iptables -t nat -A POSTROUTING -s 192.168.10.0/24 -o eth1 -j MASQUERADE

# DNAT / Port Forwarding: publicar el servidor web interno
$ iptables -t nat -A PREROUTING -i eth1 -p tcp --dport 8080 \\
    -j DNAT --to-destination 192.168.10.50:8000`,
  },
  servidor_externo: {
    title: "servidor_externo · 10.99.0.2 (HTTP :8000)",
    sub: "Simula Internet · Solo ve la IP pública 10.99.0.254 del router",
    cli: `$ python3 -m http.server 8000 --directory /srv
[externo] Servidor web publico en 0.0.0.0:8000 (IP 10.99.0.2)
10.99.0.254 - - [..] "GET / HTTP/1.1" 200 -

# Nota: el log registra 10.99.0.254, nunca 192.168.10.50`,
  },
};

const $ = (id) => document.getElementById(id);

function makeWindowDraggable(winEl, handleEl) {
  if (!winEl || !handleEl) return;
  let dragging = false;
  let startX = 0;
  let startY = 0;
  let origLeft = 0;
  let origTop = 0;
  const viewport = $("workspace-viewport");

  handleEl.addEventListener("pointerdown", (event) => {
    if (event.target.closest("button")) return;
    dragging = true;
    const rect = winEl.getBoundingClientRect();
    const parentRect = viewport.getBoundingClientRect();
    origLeft = rect.left - parentRect.left;
    origTop = rect.top - parentRect.top;
    startX = event.clientX;
    startY = event.clientY;
    winEl.style.right = "auto";
    winEl.style.bottom = "auto";
    winEl.style.left = `${origLeft}px`;
    winEl.style.top = `${origTop}px`;
  });

  window.addEventListener("pointermove", (event) => {
    if (!dragging) return;
    winEl.style.left = `${Math.max(8, origLeft + (event.clientX - startX))}px`;
    winEl.style.top = `${Math.max(8, origTop + (event.clientY - startY))}px`;
  });

  window.addEventListener("pointerup", () => {
    dragging = false;
  });
}

export function initWindows() {
  makeWindowDraggable($("inspector-window"), $("inspector-titlebar"));
  makeWindowDraggable($("cli-window"), $("cli-titlebar"));
  makeWindowDraggable($("live-window"), $("live-titlebar"));
}

function liveHeader(id, state) {
  if (!state) return "";
  const contained = state.containers?.find((container) => container.name === id);
  let header = "";
  if (contained && !contained.running) header += "# ATENCIÓN: este contenedor está DOWN\n";
  if (id === "pc_oficina" && state.pc_ip) {
    header += `# Estado real: IP ${state.pc_ip} · GW ${state.pc_gateway || "-"}\n`;
  } else if (id === "dhcp_server" && state.lease?.ip) {
    header += `# Lease real: ${state.lease.ip} · ${state.lease.mac}\n`;
  } else if (id === "router_nat") {
    header += `# Contadores reales: SNAT ${state.nat.masquerade_pkts} · DNAT ${state.nat.dnat_pkts}\n`;
  }
  return header ? header + "\n" : "";
}

export function inspectDevice(id, state) {
  const info = DEVICE_CLI[id] || extraInfo(id, state);
  if (!info) return;

  document.querySelectorAll("[id^='sel-']").forEach((el) => el.classList.add("hidden"));
  $("sel-" + id)?.classList.remove("hidden");

  const title = $("cli-title");
  if (title) title.textContent = info.title;
  const sub = $("cli-sub");
  if (sub) sub.textContent = info.sub;
  const box = $("cli-box");
  if (box) box.textContent = liveHeader(id, state) + info.cli;

  $("live-window")?.classList.add("hidden");
  $("cli-window")?.classList.remove("hidden");
}

function extraInfo(id, state) {
  if (!id.startsWith("pc_extra_")) return null;
  const extra = state?.extras?.find((item) => item.name === id);
  const ip = extra?.ip || "(solicitando DHCP…)";
  const mac = extra?.mac || "(MAC desconocida)";
  return {
    title: `${id} · PC de oficina extra`,
    sub: "Cliente DHCP agregado en vivo desde el visualizador",
    cli: `# Contenedor efímero conectado a red_oficina
$ ip addr flush dev eth0          # descarta la IP que asignó Docker
$ udhcpc -i eth0 -n -q -f -s /opt/pc/udhcpc.script

$ ip -brief addr show dev eth0
eth0  UP  ${ip}

$ ip route
default via 192.168.10.254 dev eth0

# MAC: ${mac}
# Lease entregado por 192.168.10.2 (dnsmasq)`,
  };
}
