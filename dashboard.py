#!/usr/bin/env python3
"""Dashboard web en vivo para el laboratorio DHCP + NAT.

Levanta un servidor HTTP local (solo en 127.0.0.1, sin dependencias externas)
que consulta el estado real de los 5 contenedores Docker, las concesiones de
dnsmasq y los contadores de iptables, y permite lanzar las acciones de
`demo_redes.py` transmitiendo la salida en vivo por Server-Sent Events (SSE).

Uso:
    python3 dashboard.py                 # abre http://127.0.0.1:9000
    python3 dashboard.py --port 9000     # elegir puerto
    python3 dashboard.py --read-only     # ocultar botones de ejecucion
    python3 dashboard.py --no-open       # no abrir el navegador automaticamente
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import demo_redes

ROOT_DIR = Path(__file__).resolve().parent
DASHBOARD_HTML = ROOT_DIR / "web" / "dashboard" / "index.html"
DEMO_SVG_HTML = ROOT_DIR / "web" / "demo" / "index.html"

ALLOWED_ACTIONS = {"up", "status", "dhcp", "dora", "nat", "traffic", "conntrack", "dnat", "ping"}
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

CONTAINERS = [
    ("dhcp_server", "Servidor DHCP (dnsmasq)"),
    ("pc_oficina", "Cliente DHCP + Web interno :8000"),
    ("router_nat", "Router + SNAT/DNAT (iptables)"),
    ("nodo_red", "Host interno fijo (.3)"),
    ("servidor_externo", "Servidor de Internet :8000"),
]


class DashboardState:
    def __init__(self, lab: demo_redes.Lab, *, read_only: bool = False) -> None:
        self.lab = lab
        self.read_only = read_only
        self.action_lock = threading.Lock()

    def _rule_counter(self, chain: str, target: str) -> tuple[int, int]:
        raw = self.lab.output("exec", "router_nat", "iptables", "-t", "nat", "-L", chain, "-v", "-n", "-x")
        for line in raw.splitlines():
            tokens = line.split()
            if len(tokens) >= 3 and tokens[2] == target and tokens[0].isdigit() and tokens[1].isdigit():
                return int(tokens[0]), int(tokens[1])
        return 0, 0

    def snapshot(self) -> dict:
        containers_info = []
        running_count = 0
        pc_ip = ""
        pc_gw = ""

        for name, role in CONTAINERS:
            running = self.lab.is_running(name)
            ips_lines: list[str] = []
            if running:
                running_count += 1
                raw_addr = self.lab.output("exec", name, "ip", "-4", "-o", "addr", "show")
                for line in raw_addr.splitlines():
                    parts = line.split()
                    if len(parts) >= 4 and parts[1] != "lo":
                        iface = parts[1].split("@")[0]
                        ips_lines.append(f"{iface}: {parts[3]}")
                        if name == "pc_oficina":
                            pc_ip = parts[3]
            containers_info.append({
                "name": name,
                "role": role,
                "running": running,
                "ips": "\n".join(ips_lines),
            })

        if self.lab.is_running("pc_oficina"):
            routes = self.lab.output("exec", "pc_oficina", "ip", "route")
            for line in routes.splitlines():
                if line.startswith("default via "):
                    pc_gw = line.split()[2]
                    break

        lease = {"expiry": "", "mac": "", "ip": "", "host": ""}
        if self.lab.is_running("dhcp_server"):
            raw_leases = self.lab.output("exec", "dhcp_server", "cat", "/tmp/dnsmasq.leases")
            for line in raw_leases.splitlines():
                parts = line.split()
                if len(parts) >= 4:
                    lease = {
                        "expiry": parts[0],
                        "mac": parts[1],
                        "ip": parts[2],
                        "host": parts[3],
                    }
                    break

        masq_pkts, masq_bytes = (0, 0)
        dnat_pkts, dnat_bytes = (0, 0)
        if self.lab.is_running("router_nat"):
            masq_pkts, masq_bytes = self._rule_counter("POSTROUTING", "MASQUERADE")
            dnat_pkts, dnat_bytes = self._rule_counter("PREROUTING", "DNAT")

        dhcp_events: list[str] = []
        if self.lab.is_running("dhcp_server"):
            for line in self.lab.output("logs", "dhcp_server").splitlines():
                if any(k in line for k in ("DHCPDISCOVER(", "DHCPOFFER(", "DHCPREQUEST(", "DHCPACK(")):
                    dhcp_events.append(line)

        http_events: list[str] = []
        if self.lab.is_running("servidor_externo"):
            for line in self.lab.output("logs", "--tail", "4", "servidor_externo").splitlines():
                if "GET " in line:
                    http_events.append("[externo] " + line)
        if self.lab.is_running("pc_oficina"):
            raw_int = self.lab.output("exec", "pc_oficina", "sh", "-c", "tail -3 /tmp/http.log 2>/dev/null || true")
            for line in raw_int.splitlines():
                if "GET " in line:
                    http_events.append("[interno] " + line)

        return {
            "timestamp": time.strftime("%H:%M:%S"),
            "read_only": self.read_only,
            "all_running": running_count == len(CONTAINERS),
            "running_count": running_count,
            "containers": containers_info,
            "pc_ip": pc_ip,
            "pc_gateway": pc_gw,
            "lease": lease,
            "nat": {
                "masquerade_pkts": masq_pkts,
                "masquerade_bytes": masq_bytes,
                "dnat_pkts": dnat_pkts,
                "dnat_bytes": dnat_bytes,
            },
            "dhcp_events": "\n".join(dhcp_events[-4:]),
            "http_events": "\n".join(http_events[-4:]),
        }


def make_handler(state: DashboardState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # silenciar polling cada 2s
            return

        def _send_bytes(self, content: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                self._send_bytes(DASHBOARD_HTML.read_bytes(), "text/html; charset=utf-8")
                return

            if path in ("/demo", "/demo/"):
                self._send_bytes(DEMO_SVG_HTML.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/state":
                payload = json.dumps(state.snapshot(), ensure_ascii=False).encode("utf-8")
                self._send_bytes(payload, "application/json; charset=utf-8")
                return

            if path == "/api/run":
                self._handle_sse_run(parsed.query)
                return

            self._send_bytes(b"No encontrado", "text/plain; charset=utf-8", status=HTTPStatus.NOT_FOUND)

        def _sse_send(self, obj: dict) -> None:
            data = json.dumps(obj, ensure_ascii=False)
            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
            self.wfile.flush()

        def _handle_sse_run(self, query: str) -> None:
            params = urllib.parse.parse_qs(query)
            action = (params.get("action") or [""])[0].strip()

            self.close_connection = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            if state.read_only:
                self._sse_send({"line": "El dashboard está en modo solo lectura (--read-only).", "done": True})
                return

            if action not in ALLOWED_ACTIONS:
                self._sse_send({"line": f"Acción no permitida: {action}", "done": True})
                return

            if not state.action_lock.acquire(blocking=False):
                self._sse_send({"line": "Ya hay otra acción en ejecución; esperá a que termine.", "done": True})
                return

            try:
                env = dict(os.environ)
                env["NO_COLOR"] = "1"
                cmd = [
                    sys.executable,
                    "-u",
                    str(ROOT_DIR / "demo_redes.py"),
                    "--presentacion",
                    "--sin-pausa",
                    action,
                ]
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                )
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    clean = ANSI_RE.sub("", raw_line.rstrip("\r\n"))
                    self._sse_send({"line": clean})
                proc.wait(timeout=120)
                self._sse_send({"done": True, "code": proc.returncode})
            except BrokenPipeError:
                pass
            except Exception as exc:
                try:
                    self._sse_send({"line": f"Error: {exc}", "done": True})
                except BrokenPipeError:
                    pass
            finally:
                state.action_lock.release()

    return Handler


def _open_browser(url: str) -> None:
    if shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dashboard web en vivo del laboratorio DHCP + NAT")
    parser.add_argument("--host", default="127.0.0.1", help="direccion local donde escuchar")
    parser.add_argument("--port", type=int, default=9000, help="puerto HTTP local")
    parser.add_argument("--read-only", action="store_true", help="ocultar y deshabilitar botones de ejecucion")
    parser.add_argument("--no-open", action="store_true", help="no abrir el navegador al iniciar")
    args = parser.parse_args(argv)

    try:
        lab = demo_redes.Lab()
    except demo_redes.DockerError as exc:
        demo_redes.fail(str(exc))
        return 1

    state = DashboardState(lab, read_only=args.read_only)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    url = f"http://{args.host}:{args.port}/"

    print()
    print("=" * 74)
    print(f" Dashboard en vivo iniciado en: {url}")
    print(f" Topologia SVG animada en     : {url}demo")
    print(" Presiona Ctrl+C para detener el servidor.")
    print("=" * 74)

    if not args.no_open:
        _open_browser(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Dashboard detenido.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
