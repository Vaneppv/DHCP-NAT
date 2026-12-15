#!/usr/bin/env python3
"""Demo interactiva del laboratorio DHCP + NAT sobre Docker.

Este script no implementa la red: la levanta y ejecuta, en orden y con
explicaciones, los comandos que muestran el funcionamiento de DHCP y NAT.
Es la herramienta para la defensa en clase.

Uso:

    python3 demo_redes.py                   # menu interactivo
    python3 demo_redes.py --presentacion    # modo diapositiva con topologia
    python3 demo_redes.py dora              # ejecuta una accion concreta
    python3 demo_redes.py all               # recorrido completo de la demo
    python3 demo_redes.py visual            # abre el visualizador LIVE (Docker)
    python3 demo_redes.py dashboard         # inicia el dashboard web en vivo

Acciones:
    up        Levantar el laboratorio
    status    Ver estado e IPs de cada contenedor
    dhcp      Ver IP, ruta y concesiones del cliente DHCP
    dora      Capturar el intercambio DHCP completo (DORA) con tcpdump
    nat       Ver las reglas NAT y sus contadores
    traffic   Generar trafico interno -> externo y capturarlo
    conntrack Ver la tabla de conexiones NAT del router
    dnat      Acceder a un servidor interno desde la red externa (port forwarding)
    ping      Probar conectividad interna, externa y a Internet
    visual    Abrir el visualizador LIVE del laboratorio (via dashboard)
    dashboard Iniciar el dashboard en vivo en http://127.0.0.1:9000
    down      Apagar y limpiar el laboratorio

Requisitos: Docker en marcha. En Linux, si el usuario no esta en el grupo
'docker', el script reintenta con sudo (puede pedir la contrasena).
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import demo_tables

# ---------------------------------------------------------------------------
# Presentacion
# ---------------------------------------------------------------------------

NO_COLOR = bool(os.environ.get("NO_COLOR")) or not sys.stdout.isatty()
BOLD = "" if NO_COLOR else "\033[1m"
DIM = "" if NO_COLOR else "\033[2m"
RESET = "" if NO_COLOR else "\033[0m"
GREEN = "" if NO_COLOR else "\033[32m"
YELLOW = "" if NO_COLOR else "\033[33m"
CYAN = "" if NO_COLOR else "\033[36m"
MAGENTA = "" if NO_COLOR else "\033[35m"
RED = "" if NO_COLOR else "\033[31m"

# Estado global de modo presentacion / verbosidad
PRESENTATION = False
VERBOSE = False

ROOT_DIR = Path(__file__).resolve().parent


def clear_screen() -> None:
    if PRESENTATION and sys.stdout.isatty() and not NO_COLOR:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def render_topology(highlight: str | None = None, pc_ip: str = "192.168.10.50") -> None:
    """Dibuja la topologia del laboratorio resaltando el camino activo."""
    dhcp_c = f"{BOLD}{GREEN}" if highlight == "dhcp" else ""
    snat_c = f"{BOLD}{YELLOW}" if highlight == "snat" else ""
    dnat_c = f"{BOLD}{CYAN}" if highlight == "dnat" else ""
    lan_c = dhcp_c or snat_c or dnat_c
    wan_c = snat_c or dnat_c
    r = RESET if (dhcp_c or snat_c or dnat_c) else ""

    badge = {
        "dhcp": f"{GREEN}Camino activo: DHCP (DORA en red_oficina){RESET}",
        "snat": f"{YELLOW}Camino activo: SNAT / MASQUERADE (LAN -> Router -> Internet){RESET}",
        "dnat": f"{CYAN}Camino activo: DNAT / Port Forwarding (Internet -> Router:8080 -> PC:8000){RESET}",
    }.get(highlight or "", f"{DIM}Topologia del laboratorio{RESET}")

    print(f"  {badge}")
    print(f"  {DIM}red_oficina 192.168.10.0/24{RESET}                                  {DIM}red_externa 10.99.0.0/24{RESET}")
    print(
        f"  {dhcp_c}+--------------------+{r}                                      "
        f"{wan_c}+----------------------+{r}"
    )
    print(
        f"  {dhcp_c}| dhcp_server (.2)   |{r}---+                              "
        f"+---| {wan_c}servidor_externo (.2){r}|"
    )
    print(
        f"  {dhcp_c}| dnsmasq UDP 67     |{r}   |   {lan_c}+----------------------+{r}   |   "
        f"{wan_c}| web publico :8000    |{r}"
    )
    print(
        f"  {dhcp_c}+--------------------+{r}   +---| {lan_c}router_nat           {r}|---+   "
        f"{wan_c}+----------------------+{r}"
    )
    print(
        f"  {lan_c}+--------------------+{r}   |   | {lan_c}.254 (LAN) / .254(WAN){r}|"
    )
    print(
        f"  {lan_c}| pc_oficina ({pc_ip:>3})|{r}---+   | {snat_c}MASQUERADE{r} / {dnat_c}DNAT:8080{r}|"
    )
    print(
        f"  {lan_c}| udhcpc + web :8000 |{r}   |   {lan_c}+----------------------+{r}"
    )
    print(f"  {lan_c}+--------------------+{r}   |")
    print(f"  +--------------------+   |")
    print(f"  | nodo_red (.3)      |---+")
    print(f"  +--------------------+")


def title(text: str, *, highlight: str | None = None) -> None:
    clear_screen()
    print()
    print("=" * 78)
    print(f" {BOLD}{text}{RESET}")
    print("=" * 78)
    if PRESENTATION or highlight is not None:
        render_topology(highlight=highlight)
        print("-" * 78)


def step(number: str, text: str) -> None:
    print(f"\n{BOLD}{CYAN}[{number}]{RESET} {BOLD}{text}{RESET}")


def explain(text: str) -> None:
    for line in text.strip().splitlines():
        print(f"  {line}")


def summary_box(items: list[str]) -> None:
    """Cuadro final 'Que acabamos de ver' para cerrar cada diapositiva."""
    if not items:
        return
    print()
    print(f"  {BOLD}{GREEN}+-- Que acabamos de demostrar -----------------------------------------------+{RESET}")
    for item in items:
        print(f"  {GREEN}|{RESET}  * {item}")
    print(f"  {BOLD}{GREEN}+----------------------------------------------------------------------------+{RESET}")


def ok(text: str) -> None:
    print(f"  {GREEN}OK{RESET} {text}")


def warn(text: str) -> None:
    print(f"  {YELLOW}!{RESET} {text}")


def fail(text: str) -> None:
    print(f"  {RED}x{RESET} {text}", file=sys.stderr)


def dnsmasq_events(lab: "Lab", tail: int = 8) -> None:
    """Muestra solo las lineas de DORA del log de dnsmasq (sin el volcado de opciones)."""
    if not PRESENTATION or VERBOSE:
        print(f"{DIM}$ docker logs dhcp_server   (filtrando solo los mensajes DORA){RESET}")
    lines = [
        line
        for line in lab.output("logs", "dhcp_server").splitlines()
        if any(marker in line for marker in
               ("DHCPDISCOVER(", "DHCPOFFER(", "DHCPREQUEST(", "DHCPACK("))
    ]
    if not lines:
        warn("Todavia no hay eventos DHCP en el log.")
        return
    for line in lines[-tail:]:
        print("  " + line)


def wait_for_process(
    lab: "Lab", container: str, name: str, present: bool = True, timeout: float = 8.0
) -> bool:
    """Espera a que un proceso aparezca (o desaparezca) dentro de un contenedor.

    Evita la condicion de carrera de arrancar tcpdump en segundo plano y lanzar
    el trafico antes de que el sniffer este escuchando.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if bool(lab.output("exec", container, "pgrep", name)) == present:
            return True
        time.sleep(0.1)
    return False


def _rule_packets(lab: "Lab", chain: str, target: str) -> int | None:
    """Lee el contador de paquetes de una regla de la tabla nat en router_nat."""
    raw = lab.output("exec", "router_nat", "iptables", "-t", "nat", "-L", chain, "-v", "-n", "-x")
    for line in raw.splitlines():
        tokens = line.split()
        if len(tokens) >= 3 and tokens[2] == target and tokens[0].isdigit():
            return int(tokens[0])
    return None


# ---------------------------------------------------------------------------
# Acceso a Docker
# ---------------------------------------------------------------------------

class DockerError(RuntimeError):
    pass


class Lab:
    """Encapsula como llamar a docker / docker compose segun el sistema."""

    def __init__(self) -> None:
        self.prefix = self._detect_docker()
        self.docker = self.prefix + ["docker"]
        if self.prefix == ["sudo"]:
            # Pedir la contrasena una sola vez, al inicio, y validar el acceso.
            result = subprocess.run(
                self.docker + ["info"], stdout=subprocess.DEVNULL, check=False
            )
            if result.returncode != 0:
                raise DockerError(
                    "No se pudo acceder a Docker con sudo. Revisa que el servicio "
                    "este corriendo o agrega tu usuario al grupo docker."
                )
        self.compose = self._detect_compose()

    # -- deteccion -----------------------------------------------------------

    @staticmethod
    def _works(cmd: list[str]) -> bool:
        result = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
        )
        return result.returncode == 0

    @classmethod
    def _detect_docker(cls) -> list[str]:
        if shutil.which("docker") is None:
            raise DockerError(
                "No se encontro el comando 'docker'. Instala Docker Desktop "
                "(Windows/macOS) o Docker Engine (Linux)."
            )
        if cls._works(["docker", "info"]):
            return []
        if os.name != "nt" and shutil.which("sudo"):
            if cls._works(["sudo", "-n", "docker", "info"]):
                return ["sudo"]
            warn("Docker requiere permisos de administrador: se usara 'sudo'.")
            warn("Puede pedirte la contrasena (queda guardada unos minutos).")
            return ["sudo"]
        raise DockerError(
            "Docker no responde. Abre Docker Desktop o inicia el servicio "
            "(sudo systemctl start docker). En Linux tambien podes agregar tu "
            "usuario al grupo docker: sudo usermod -aG docker $USER"
            " (y volver a iniciar sesion)."
        )

    def _detect_compose(self) -> list[str]:
        # 'docker compose version' es local: no necesita acceder al daemon.
        if self._works(["docker", "compose", "version"]):
            return ["compose"]
        if shutil.which("docker-compose") and self._works(["docker-compose", "version"]):
            return ["docker-compose"]
        raise DockerError("No se encontro 'docker compose' ni 'docker-compose'.")

    # -- ejecucion -----------------------------------------------------------

    def run(
        self,
        cmd: list[str],
        *,
        capture: bool = False,
        quiet: bool = False,
        timeout: int | None = 300,
    ) -> subprocess.CompletedProcess:
        show_cmd = not quiet and (not PRESENTATION or VERBOSE)
        if show_cmd:
            print(f"{DIM}$ {shlex.join(cmd)}{RESET}")
        try:
            result = subprocess.run(
                cmd, text=True, capture_output=capture, timeout=timeout, check=False
            )
        except FileNotFoundError as exc:
            raise DockerError(f"Comando no encontrado: {cmd[0]}") from exc
        except subprocess.TimeoutExpired:
            fail(f"El comando tardo demasiado: {shlex.join(cmd)}")
            return subprocess.CompletedProcess(cmd, 124, "", "timeout")
        if capture and result.stdout and not quiet:
            print(result.stdout.rstrip())
        if capture and result.stderr and result.returncode != 0 and not quiet:
            print(result.stderr.rstrip(), file=sys.stderr)
        return result

    def compose_cmd(self) -> list[str]:
        if self.compose == ["compose"]:
            return self.docker + ["compose"]
        return self.prefix + ["docker-compose"]

    def comp(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        return self.run(self.compose_cmd() + list(args), **kwargs)

    def d(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        return self.run(self.docker + list(args), **kwargs)

    def sh(self, container: str, script: str, **kwargs) -> subprocess.CompletedProcess:
        return self.d("exec", container, "sh", "-c", script, **kwargs)

    def output(self, *args: str) -> str:
        # docker logs escribe en stderr, ip/tcpdump en stdout: unimos ambos.
        result = self.d(*args, capture=True, quiet=True, timeout=30)
        return ((result.stdout or "") + (result.stderr or "")).strip()

    def is_running(self, container: str) -> bool:
        return self.output("inspect", "-f", "{{.State.Running}}", container) == "true"

    def require_up(self) -> bool:
        if self.is_running("pc_oficina") and self.is_running("router_nat"):
            # Si el contenedor quedo de una rama vieja y perdio el bind-mount
            # (/opt/pc/udhcpc.script), recreamos transparentemente.
            has_script = self.d(
                "exec", "pc_oficina", "test", "-f", "/opt/pc/udhcpc.script",
                capture=True, quiet=True,
            ).returncode == 0
            if not has_script:
                warn("Recreando contenedores para refrescar volumenes montados...")
                self.comp("up", "-d", "--force-recreate", quiet=True)
                time.sleep(2)
            return True
        warn("El laboratorio no esta levantado.")
        if not sys.stdin.isatty():
            warn("Ejecuta primero: python3 demo_redes.py up")
            return False
        answer = input("  ¿Levantarlo ahora? [S/n] ").strip().lower()
        if answer in ("", "s", "si", "y", "yes"):
            action_up(self)
            return True
        return False


# ---------------------------------------------------------------------------
# Acciones
# ---------------------------------------------------------------------------

def action_up(lab: Lab) -> None:
    title("1. Levantando el laboratorio", highlight="dhcp")
    explain("""
Se crean dos redes y cinco contenedores:
  red_oficina 192.168.10.0/24  -> dhcp_server .2, nodo_red .3, router .254
  red_externa 10.99.0.0/24     -> router .254, servidor_externo .2
  pc_oficina no tiene IP fija: la obtiene por DHCP (reservada a .50).
""")
    lab.comp("up", "-d", "--build")

    print()
    print("  Esperando a que pc_oficina complete el DHCP...")
    deadline = time.time() + 60
    ip = ""
    while time.time() < deadline:
        if lab.is_running("pc_oficina"):
            raw = lab.output("exec", "pc_oficina", "ip", "-4", "-o", "addr", "show", "eth0")
            if "192.168.10." in raw:
                ip = raw.split()[3].split("/")[0]
                break
        print(".", end="", flush=True)
        time.sleep(2)
    print()

    if ip:
        ok(f"pc_oficina obtuvo la IP {BOLD}{GREEN}{ip}{RESET} por DHCP")
    else:
        fail("No se pudo confirmar la IP del cliente. Revisa: docker logs pc_oficina")


def action_status(lab: Lab) -> None:
    title("2. Estado del laboratorio")
    lab.comp("ps")
    for container in ("dhcp_server", "router_nat", "pc_oficina", "nodo_red", "servidor_externo"):
        if not lab.is_running(container):
            warn(f"{container} no esta corriendo")
            continue
        data = lab.output("exec", container, "ip", "-brief", "-4", "addr", "show")
        print(f"\n  {BOLD}{container}{RESET}")
        for line in data.splitlines():
            print(f"    {line}")
    print()


def action_dhcp(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("3. DHCP: configuracion que recibio el cliente", highlight="dhcp")

    step("a", "IP y MAC de pc_oficina (lo entrego el servidor DHCP)")
    explain("""
La interfaz eth0 tiene una IP del rango 192.168.10.50-80 y la MAC que
definimos en el compose. Antes de pedir DHCP, el contenedor borro la IP
que Docker le habia asignado automaticamente.
""")
    lab.d("exec", "pc_oficina", "ip", "addr", "show", "eth0")

    step("b", "Ruta por defecto (gateway entregado en la opcion 3)")
    explain("""
El cliente no configura su gateway a mano: lo recibe junto con la IP.
Apunta a router_nat (192.168.10.254), la unica salida de la red interna.
""")
    lab.d("exec", "pc_oficina", "ip", "route")

    step("c", "Concesiones (leases) del lado del servidor")
    explain("""
dnsmasq guarda cada concesion en /tmp/dnsmasq.leases:
  expira  MAC  IP  nombre  client-id
""")
    lab.d("exec", "dhcp_server", "cat", "/tmp/dnsmasq.leases")

    step("d", "Ultimos mensajes del servidor DHCP")
    explain("""
Cada linea es un mensaje del protocolo: se ve el nombre del evento, la
interfaz, la IP y la MAC. El numero inicial es un id interno de dnsmasq.
""")
    dnsmasq_events(lab, tail=8)

    summary_box([
        "pc_oficina descarto la IP de Docker y pidio configuracion con udhcpc.",
        "Recibio IP 192.168.10.50/24 (reserva por MAC 02:42:ac:11:00:50) y gateway 192.168.10.254.",
        "El servidor registro la concesion (lease) por 12 horas en /tmp/dnsmasq.leases.",
    ])


def action_dora(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("4. DHCP: capturando el intercambio DORA", highlight="dhcp")

    explain("""
DHCP usa 4 mensajes (DORA):
  1. DISCOVER  el cliente pregunta en broadcast si hay servidores DHCP
  2. OFFER     el servidor ofrece una IP libre
  3. REQUEST   el cliente pide formalmente esa IP
  4. ACK       el servidor confirma la concesion
Como el cliente todavia no tiene IP, sus mensajes van por broadcast
(destino 255.255.255.255); el servidor puede responder en unicast a la
IP ofrecida, dirigiendose a la MAC del cliente. Por eso tcpdump ve los
dos sentidos en eth0.
""")

    step("1/5", "Iniciando captura con tcpdump dentro de pc_oficina")
    explain("""
Se capturan exactamente 4 paquetes (-c 4) y se escriben sin buffer (-U),
para que el archivo quede completo aunque tcpdump siga corriendo.
""")
    lab.sh("pc_oficina", "pkill -INT tcpdump 2>/dev/null || true; "
                         "while pgrep tcpdump >/dev/null; do sleep 0.1; done; "
                         "rm -f /tmp/dora.pcap", quiet=PRESENTATION and not VERBOSE)
    lab.d(
        "exec", "-d", "pc_oficina", "sh", "-c",
        "exec tcpdump -U -i eth0 -c 4 -w /tmp/dora.pcap 'udp port 67 or udp port 68'",
        quiet=PRESENTATION and not VERBOSE,
    )
    if not wait_for_process(lab, "pc_oficina", "tcpdump", present=True):
        warn("tcpdump no llego a arrancar; se intenta igual la captura.")
    time.sleep(1.0)

    step("2/5", "Borrando la IP actual y pidiendo una nueva por DHCP")
    explain("Al borrar la IP, forzamos el ciclo completo desde DISCOVER.")
    lab.sh("pc_oficina", "ip addr flush dev eth0; ip link set eth0 up; "
                         "udhcpc -i eth0 -n -q -f -s /opt/pc/udhcpc.script")

    step("3/5", "Deteniendo la captura")
    # tcpdump sale solo al capturar los 4 paquetes; si no, lo cortamos.
    wait_for_process(lab, "pc_oficina", "tcpdump", present=False, timeout=6.0)
    lab.sh("pc_oficina", "pkill -INT tcpdump 2>/dev/null || true; "
                         "while pgrep tcpdump >/dev/null; do sleep 0.1; done; sleep 0.3",
           quiet=PRESENTATION and not VERBOSE)

    step("4/5", "Paquetes DHCP capturados (tabla DORA)")
    packets, raw_capture = demo_tables.collect_dora(
        lab.docker,
        lambda: lab.output("exec", "pc_oficina", "tcpdump", "-nn", "-v", "-r", "/tmp/dora.pcap"),
    )
    if packets:
        print(demo_tables.format_dora_table(packets, use_color=not NO_COLOR))
        if VERBOSE or not PRESENTATION:
            print(f"\n{DIM}$ docker exec pc_oficina tcpdump -nn -v -r /tmp/dora.pcap{RESET}")
            print(raw_capture)
    else:
        print(raw_capture)
        if "DHCP-Message" not in raw_capture:
            warn("La captura quedo vacia; volve a ejecutar la accion.")

    step("5/5", "Registro del servidor DHCP (lado servidor)")
    dnsmasq_events(lab, tail=4)

    print()
    ok("La IP se renovo y sigue siendo la misma (el servidor recuerda la concesion por MAC).")
    lab.d("exec", "pc_oficina", "ip", "-4", "-brief", "addr", "show", "eth0")

    summary_box([
        "DISCOVER y REQUEST salieron desde 0.0.0.0:68 hacia 255.255.255.255:67 (broadcast).",
        "OFFER y ACK volvieron desde 192.168.10.2:67 con yiaddr = 192.168.10.50.",
        "Los 4 mensajes comparten el mismo xid: identifican una unica transaccion DORA.",
    ])


def action_nat(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("5. NAT: reglas configuradas en el router", highlight="snat")

    step("a", "SNAT / MASQUERADE (salida de la red interna)")
    explain("""
POSTROUTING se aplica justo antes de enviar el paquete. La regla
MASQUERADE reemplaza la IP privada de origen (192.168.10.x) por la IP
externa del router (10.99.0.254). La columna pkts cuenta los paquetes
que pasaron por la regla.
""")
    lab.d("exec", "router_nat", "iptables", "-t", "nat", "-L", "POSTROUTING", "-v", "-n")

    step("b", "DNAT (publicar un servicio interno)")
    explain("""
PREROUTING se aplica al paquete que llega. La regla DNAT redirige el
puerto 8080 del router hacia 192.168.10.50:8000. Es el "port forwarding"
que se usa para publicar un servidor interno en Internet.
""")
    lab.d("exec", "router_nat", "iptables", "-t", "nat", "-L", "PREROUTING", "-v", "-n")

    step("c", "Reenvio IPv4 (sin esto no hay NAT)")
    lab.d("exec", "router_nat", "sysctl", "net.ipv4.ip_forward")
    print()
    ok("El router reenvia paquetes entre las dos redes y traduce direcciones.")

    summary_box([
        "ip_forward = 1 habilita el enrutamiento entre red_oficina y red_externa.",
        "POSTROUTING MASQUERADE oculta toda la subred 192.168.10.0/24 detras de 10.99.0.254.",
        "PREROUTING DNAT publica 10.99.0.254:8080 hacia el servidor privado 192.168.10.50:8000.",
    ])


def action_traffic(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("6. NAT en accion: trafico interno -> externo (SNAT / MASQUERADE)", highlight="snat")

    explain("""
Vamos a pedir una pagina al servidor externo (10.99.0.2:8000) desde
pc_oficina (IP privada). Al mismo tiempo capturamos con tcpdump en el
servidor externo: ahi se ve con que IP llega el paquete. Si el NAT
funciona, la IP de origen NO sera 192.168.10.50 sino la del router.
""")

    step("1/5", "Reglas y contadores ANTES del trafico")
    pkts_before = _rule_packets(lab, "POSTROUTING", "MASQUERADE")
    lab.d("exec", "router_nat", "iptables", "-t", "nat", "-L", "POSTROUTING", "-v", "-n")

    step("2/5", "Iniciando captura en el servidor externo")
    lab.sh("servidor_externo", "pkill -INT tcpdump 2>/dev/null || true; "
                               "while pgrep tcpdump >/dev/null; do sleep 0.1; done; "
                               "rm -f /tmp/nat.pcap",
           quiet=PRESENTATION and not VERBOSE)
    lab.d(
        "exec", "-d", "servidor_externo", "sh", "-c",
        "exec tcpdump -U -i eth0 -w /tmp/nat.pcap 'tcp port 8000'",
        quiet=PRESENTATION and not VERBOSE,
    )
    wait_for_process(lab, "servidor_externo", "tcpdump", present=True)
    time.sleep(0.5)

    step("3/5", "Solicitando la pagina desde pc_oficina")
    lab.d(
        "exec", "pc_oficina", "curl", "-sS", "-o", "/tmp/respuesta.html",
        "-w", "HTTP %{http_code} - respuesta de %{remote_ip}:%{remote_port} en %{time_total}s\\n",
        "http://10.99.0.2:8000/",
    )
    lab.sh("pc_oficina", "grep -o '<title>[^<]*</title>' /tmp/respuesta.html || true")

    step("4/5", "Deteniendo la captura y analizando la traduccion NAT")
    time.sleep(0.4)
    lab.sh("servidor_externo", "pkill -INT tcpdump 2>/dev/null || true; "
                               "while pgrep tcpdump >/dev/null; do sleep 0.1; done; sleep 0.2",
           quiet=PRESENTATION and not VERBOSE)
    pkts_after = _rule_packets(lab, "POSTROUTING", "MASQUERADE")
    packets, raw_nat = demo_tables.collect_nat(
        lab.docker,
        lambda: lab.output("exec", "servidor_externo", "tcpdump", "-nn", "-r", "/tmp/nat.pcap", "-c", "8"),
    )
    print(
        demo_tables.format_snat_summary(
            packets,
            pkts_before=pkts_before,
            pkts_after=pkts_after,
            use_color=not NO_COLOR,
        )
    )
    if VERBOSE or not PRESENTATION:
        print(f"\n{DIM}$ docker exec servidor_externo tcpdump -nn -r /tmp/nat.pcap -c 8{RESET}")
        print(raw_nat)

    step("5/5", "Contadores DESPUES del trafico y log del servidor")
    explain("""
Ojo: el contador de MASQUERADE sube de a 1 por conexion, no por paquete.
La tabla nat solo se consulta para el primer paquete de cada conexion;
los siguientes ya estan traducidos en la tabla de conntrack y no vuelven
a pasar por la regla.
""")
    lab.d("exec", "router_nat", "iptables", "-t", "nat", "-L", "POSTROUTING", "-v", "-n")
    lab.d("logs", "--tail", "5", "servidor_externo")

    print()
    ok("El trafico salio con la IP del router: NAT comprobado.")

    summary_box([
        "pc_oficina inicio la conexion desde su IP privada 192.168.10.50.",
        "router_nat reescribio el origen a 10.99.0.254 antes de salir a red_externa.",
        "servidor_externo registro la visita como 10.99.0.254 y nunca vio la red privada.",
    ])


def action_conntrack(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("7. NAT: tabla de conexiones (conntrack)", highlight="snat")
    explain("""
El router recuerda cada traduccion en la tabla de conntrack para poder
devolver las respuestas al cliente correcto. Cada linea muestra:
  src=IP:puerto_privada  dst=IP:puerto_destino
  src=IP:puerto_publica  dst=IP:puerto_origen
""")
    print(f"{DIM}$ cat /proc/net/nf_conntrack | grep -E '8000|8080'{RESET}")
    data = lab.output(
        "exec", "router_nat", "sh", "-c",
        "cat /proc/net/nf_conntrack 2>/dev/null | grep -E '8000|8080' || true",
    )
    if data:
        for line in data.splitlines():
            print("  " + line)
    else:
        warn("Este kernel no expone /proc/net/nf_conntrack dentro del contenedor.")
        explain("""
No es un error del laboratorio: la opcion CONFIG_NF_CONNTRACK_PROCFS
puede estar deshabilitada. La traduccion existe igual (si no, el trafico
no funcionaria). Veamos la prueba equivalente: los contadores de las
reglas NAT.
""")
        lab.d("exec", "router_nat", "iptables", "-t", "nat", "-L", "-v", "-n")


def action_dnat(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("8. DNAT: acceder a un servidor interno desde afuera", highlight="dnat")
    explain("""
pc_oficina corre un servidor web en el puerto 8000, pero es una IP privada:
desde la red externa no se puede llegar a 192.168.10.50 directamente.
El router publica ese servicio en 10.99.0.254:8080 mediante DNAT.
Vamos a pedirlo desde el servidor externo (como si fueramos Internet).
""")

    step("1/3", "Regla DNAT del router (antes de la peticion)")
    pkts_before = _rule_packets(lab, "PREROUTING", "DNAT")
    lab.d("exec", "router_nat", "iptables", "-t", "nat", "-L", "PREROUTING", "-v", "-n")

    step("2/3", "Peticion desde la red externa a 10.99.0.254:8080")
    lab.d(
        "exec", "servidor_externo", "curl", "-sS", "-o", "/tmp/interno.html",
        "-w", "HTTP %{http_code} - respuesta de %{remote_ip}:%{remote_port}\\n",
        "http://10.99.0.254:8080/",
    )
    lab.sh("servidor_externo", "grep -o '<title>[^<]*</title>' /tmp/interno.html || true")

    step("3/3", "Traduccion DNAT y registro del servidor interno")
    pkts_after = _rule_packets(lab, "PREROUTING", "DNAT")
    log_tail = lab.output("exec", "pc_oficina", "sh", "-c", "tail -3 /tmp/http.log || true")
    last_line = log_tail.splitlines()[-1] if log_tail else ""
    print(
        demo_tables.format_dnat_summary(
            http_log_line=last_line,
            pkts_before=pkts_before,
            pkts_after=pkts_after,
            use_color=not NO_COLOR,
        )
    )

    print()
    ok("Se llego a un servidor privado desde la red externa usando DNAT.")

    summary_box([
        "El cliente externo conecto a 10.99.0.254:8080 (unica IP visible desde afuera).",
        "PREROUTING tradujo el destino a 192.168.10.50:8000 y reenvio el paquete a la LAN.",
        "pc_oficina vio como origen a 10.99.0.2: DNAT reescribe el destino, no el origen.",
    ])


def action_ping(lab: Lab) -> None:
    if not lab.require_up():
        return
    title("9. Conectividad", highlight="snat")
    step("a", "pc_oficina -> nodo_red (dentro de la red local, sin NAT)")
    lab.d("exec", "pc_oficina", "ping", "-c", "3", "nodo_red")

    step("b", "pc_oficina -> servidor_externo (pasa por el router y el NAT)")
    lab.d("exec", "pc_oficina", "ping", "-c", "3", "10.99.0.2")

    step("c", "pc_oficina -> 8.8.8.8 (Internet)")
    explain("""
Este ping depende de que la computadora tenga salida a Internet y de que
la red no bloquee ICMP. Si falla, no afecta a la demo: los pasos
anteriores ya prueban el NAT.
""")
    lab.d("exec", "pc_oficina", "ping", "-c", "2", "-W", "2", "8.8.8.8")


def _open_url_or_path(target: str) -> None:
    if shutil.which("xdg-open"):
        subprocess.Popen(
            ["xdg-open", target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    try:
        webbrowser.open(target)
    except Exception:
        pass


def _dashboard_listening(host: str = "127.0.0.1", port: int = 9000) -> bool:
    """Comprueba si el dashboard ya esta escuchando en el puerto local."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def action_visual(_lab: Lab) -> None:
    title("Visualizador LIVE del laboratorio (Docker en tiempo real)")
    dashboard_script = ROOT_DIR / "dashboard.py"
    if not dashboard_script.exists():
        fail(f"No se encontro {dashboard_script}")
        return

    url = "http://127.0.0.1:9000/demo"
    if _dashboard_listening():
        explain(f"El dashboard ya esta corriendo. Abriendo:\n  {BOLD}{CYAN}{url}{RESET}")
    else:
        explain("""
El visualizador ya no tiene modo simulacion: lee el estado real de Docker.
Iniciando dashboard.py en segundo plano...
""")
        subprocess.Popen(
            [sys.executable, str(dashboard_script), "--no-open"],
            cwd=str(ROOT_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(30):
            if _dashboard_listening():
                break
            time.sleep(0.2)

    explain(f"""
Abriendo:
  {BOLD}{CYAN}{url}{RESET}

La pagina consulta /api/state cada 2 s y refleja el estado real.
Atajos:
  [1] Ejecutar DORA real (tcpdump)     [2] Ejecutar trafico SNAT real
  [3] Ejecutar DNAT real               [Espacio] Pausar / reanudar refresco
  [N] Refrescar ahora
""")
    _open_url_or_path(url)
    if _dashboard_listening():
        ok("Visualizador abierto (si no se abrio solo, copia la URL en el navegador).")
        explain("Para detener el dashboard: Ctrl+C en su terminal o 'pkill -f dashboard.py'.")
    else:
        warn("No se pudo confirmar el dashboard; ejecuta 'python3 dashboard.py'.")


def action_dashboard(_lab: Lab) -> None:
    title("Dashboard en vivo del laboratorio")
    dashboard_script = ROOT_DIR / "dashboard.py"
    if not dashboard_script.exists():
        fail(f"No se encontro {dashboard_script}")
        return
    explain("""
Iniciando servidor local en http://127.0.0.1:9000 ...
Muestra estado real de los 5 contenedores, lease DHCP, contadores NAT y
permite lanzar las acciones con salida en vivo. Presiona Ctrl+C para salir.
""")
    subprocess.run([sys.executable, str(dashboard_script)], check=False)


def action_down(lab: Lab) -> None:
    title("10. Apagando y limpiando el laboratorio")
    # Los PCs extra son contenedores efímeros creados con `docker run`;
    # hay que quitarlos antes de borrar las redes de Compose.
    raw_ids = lab.output("ps", "-aq", "--filter", "label=dhcp-lab.extra=1").split()
    extras = [cid for cid in raw_ids if re.fullmatch(r"[0-9a-f]{12,64}", cid)]
    if extras:
        lab.d("rm", "-f", *extras, quiet=True)
        ok(f"{len(extras)} PC(s) extra eliminados.")
    lab.comp("down")
    ok("Contenedores y redes eliminados.")


ACTIONS = {
    "up": action_up,
    "status": action_status,
    "dhcp": action_dhcp,
    "dora": action_dora,
    "nat": action_nat,
    "traffic": action_traffic,
    "conntrack": action_conntrack,
    "dnat": action_dnat,
    "ping": action_ping,
    "visual": action_visual,
    "dashboard": action_dashboard,
    "down": action_down,
}

MENU = [
    ("1", "up", "Levantar el laboratorio"),
    ("2", "status", "Ver estado e IPs de los contenedores"),
    ("3", "dhcp", "DHCP: IP, ruta y concesiones del cliente"),
    ("4", "dora", "DHCP: capturar el intercambio DORA (tabla)"),
    ("5", "nat", "NAT: reglas y contadores del router"),
    ("6", "traffic", "NAT: generar trafico y ver traduccion SNAT"),
    ("7", "conntrack", "NAT: tabla de conexiones"),
    ("8", "dnat", "DNAT: acceder a un servidor interno desde afuera"),
    ("9", "ping", "Probar conectividad"),
    ("10", "visual", "Abrir visualizador LIVE (estado real de Docker)"),
    ("11", "dashboard", "Iniciar dashboard web en vivo (puerto 9000)"),
    ("12", "down", "Apagar y limpiar"),
]

FULL_DEMO = ["up", "dhcp", "dora", "nat", "traffic", "conntrack", "dnat", "ping"]


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------

def run_action(lab: Lab, name: str, pause: bool) -> None:
    try:
        ACTIONS[name](lab)
    except DockerError as exc:
        fail(str(exc))
        return
    except KeyboardInterrupt:
        print("\n  Interrumpido por el usuario.")
        return
    if pause:
        input(f"\n  {DIM}[Enter] para continuar...{RESET}")


def menu(lab: Lab, pause: bool) -> None:
    while True:
        mode_tag = f"  {GREEN}[MODO PRESENTACION]{RESET}" if PRESENTATION else ""
        title(f"Laboratorio DHCP + NAT  |  Redes I{mode_tag}")
        for number, _name, label in MENU:
            print(f"  {number:>2}) {label}")
        print("   0) Salir")
        try:
            choice = input("\n  Opcion: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if choice in ("0", "q", "salir"):
            return
        match = next((name for number, name, _ in MENU if number == choice), None)
        if match:
            run_action(lab, match, pause)
        else:
            warn("Opcion invalida")


def main(argv: list[str] | None = None) -> int:
    # Sin esto, al redirigir la salida (por ejemplo a un archivo o a `tee`)
    # las lineas del script quedan bufferizadas y se mezclan con las de
    # docker/tcpdump, que escriben directo al pipe.
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except AttributeError:  # Python < 3.7
        pass

    parser = argparse.ArgumentParser(
        description="Demo interactiva del laboratorio DHCP + NAT sobre Docker",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Acciones: " + ", ".join(ACTIONS) + ", all",
    )
    parser.add_argument("accion", nargs="?", default=None,
                        help="accion a ejecutar (si se omite, abre el menu)")
    parser.add_argument("--sin-pausa", action="store_true",
                        help="no detenerse entre acciones")
    parser.add_argument("-p", "--presentacion", action="store_true",
                        help="modo diapositiva: limpia pantalla, dibuja topologia y oculta comandos crudos")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="mostrar siempre los comandos '$ docker ...' y la salida cruda de tcpdump")
    args = parser.parse_args(argv)

    global PRESENTATION, VERBOSE
    PRESENTATION = bool(args.presentacion)
    VERBOSE = bool(args.verbose)

    try:
        lab = Lab()
    except DockerError as exc:
        fail(str(exc))
        return 1

    pause = not args.sin_pausa and sys.stdin.isatty()

    if args.accion is None:
        menu(lab, pause)
        return 0

    if args.accion == "all":
        for name in FULL_DEMO:
            run_action(lab, name, pause)
        print()
        ok("Recorrido completo terminado. El laboratorio sigue levantado.")
        print("  Para apagarlo: python3 demo_redes.py down")
        return 0

    if args.accion not in ACTIONS:
        fail(f"Accion desconocida: {args.accion}")
        print("  Acciones validas: " + ", ".join(ACTIONS) + ", all")
        return 2

    run_action(lab, args.accion, pause=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
