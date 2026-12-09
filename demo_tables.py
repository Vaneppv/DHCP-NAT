#!/usr/bin/env python3
"""Formateo visual de capturas DHCP (DORA) y NAT (SNAT/DNAT) para la demo.

Lee un archivo .pcap copiado desde el contenedor y lo decodifica con `tshark`
si esta instalado en el host. Si no, parsea la salida textual de `tcpdump`
ejecutado dentro del contenedor (fallback sin dependencias en el host).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable

# ---------------------------------------------------------------------------
# Colores ANSI (se pasan o se desactivan con use_color=False)
# ---------------------------------------------------------------------------

DHCP_TYPES = {
    "1": "DISCOVER",
    "2": "OFFER",
    "3": "REQUEST",
    "4": "DECLINE",
    "5": "ACK",
    "6": "NAK",
    "7": "RELEASE",
    "8": "INFORM",
    "Discover": "DISCOVER",
    "Offer": "OFFER",
    "Request": "REQUEST",
    "Decline": "DECLINE",
    "ACK": "ACK",
    "NACK": "NAK",
    "NAK": "NAK",
    "Release": "RELEASE",
    "Inform": "INFORM",
}


@dataclass
class DoraPacket:
    index: int
    time_s: float
    src: str
    dst: str
    msg_type: str
    xid: str
    yiaddr: str
    extra: str = ""


@dataclass
class NatPacket:
    index: int
    time_s: float
    src_ip: str
    src_port: str
    dst_ip: str
    dst_port: str
    info: str


# ---------------------------------------------------------------------------
# Extraccion de archivo .pcap desde el contenedor
# ---------------------------------------------------------------------------

def _copy_pcap(docker_cmd: list[str], container: str, remote_path: str) -> str | None:
    """Copia un .pcap del contenedor a un archivo temporal del host."""
    base_dir = "/tmp/opencode" if os.path.isdir("/tmp/opencode") else None
    fd, local_path = tempfile.mkstemp(prefix="redes_", suffix=".pcap", dir=base_dir)
    os.close(fd)
    res = subprocess.run(
        docker_cmd + ["cp", f"{container}:{remote_path}", local_path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    if res.returncode != 0 or not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
        try:
            os.remove(local_path)
        except OSError:
            pass
        return None
    return local_path


# ---------------------------------------------------------------------------
# DORA: tshark + fallback tcpdump
# ---------------------------------------------------------------------------

def parse_dora_tshark(pcap_path: str) -> list[DoraPacket]:
    if shutil.which("tshark") is None:
        return []
    fields = [
        "-e", "frame.time_relative",
        "-e", "ip.src",
        "-e", "udp.srcport",
        "-e", "ip.dst",
        "-e", "udp.dstport",
        "-e", "dhcp.option.dhcp",
        "-e", "dhcp.id",
        "-e", "dhcp.ip.your",
        "-e", "dhcp.option.requested_ip_address",
        "-e", "dhcp.option.dhcp_server_id",
    ]
    res = subprocess.run(
        ["tshark", "-r", pcap_path, "-T", "fields"] + fields,
        capture_output=True, text=True, timeout=15, check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        # Versiones viejas de tshark usan el prefijo bootp.*
        bootp_fields = [
            "-e", "frame.time_relative",
            "-e", "ip.src",
            "-e", "udp.srcport",
            "-e", "ip.dst",
            "-e", "udp.dstport",
            "-e", "bootp.option.dhcp",
            "-e", "bootp.id",
            "-e", "bootp.ip.your",
            "-e", "bootp.option.requested_ip_address",
            "-e", "bootp.option.dhcp_server_id",
        ]
        res = subprocess.run(
            ["tshark", "-r", pcap_path, "-T", "fields"] + bootp_fields,
            capture_output=True, text=True, timeout=15, check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []

    packets: list[DoraPacket] = []
    for idx, line in enumerate(res.stdout.strip().splitlines(), start=1):
        cols = (line.split("\t") + [""] * 10)[:10]
        t_raw, src_ip, src_p, dst_ip, dst_p, kind, xid, yiaddr, req_ip, srv_id = cols
        try:
            t_val = float(t_raw)
        except ValueError:
            t_val = 0.0
        msg_type = DHCP_TYPES.get(kind.strip(), kind.strip() or "?")
        yi_clean = yiaddr if yiaddr and yiaddr != "0.0.0.0" else "-"
        extra_parts = []
        if req_ip:
            extra_parts.append(f"pide {req_ip}")
        if srv_id:
            extra_parts.append(f"srv {srv_id}")
        packets.append(
            DoraPacket(
                index=idx,
                time_s=t_val,
                src=f"{src_ip}:{src_p}" if src_p else src_ip,
                dst=f"{dst_ip}:{dst_p}" if dst_p else dst_ip,
                msg_type=msg_type,
                xid=xid or "-",
                yiaddr=yi_clean,
                extra=", ".join(extra_parts),
            )
        )
    return packets


_HDR_RE = re.compile(
    r"(?P<h>\d+):(?P<m>\d+):(?P<s>\d+\.\d+)\s+IP\s+.*?"
    r"(?P<src>\d+\.\d+\.\d+\.\d+)\.(?P<sp>\d+)\s*>\s*"
    r"(?P<dst>\d+\.\d+\.\d+\.\d+)\.(?P<dp>\d+):.*?xid\s+(?P<xid>0x[0-9a-fA-F]+)",
    re.DOTALL,
)


def parse_dora_tcpdump(raw: str) -> list[DoraPacket]:
    """Fallback: extrae los 4 mensajes DORA del texto de `tcpdump -nn -v`."""
    blocks = re.split(r"(?=\d{2}:\d{2}:\d{2}\.\d+\s+IP\s+)", raw)
    packets: list[DoraPacket] = []
    t0: float | None = None
    for block in blocks:
        m = _HDR_RE.search(block)
        if not m:
            continue
        ts = int(m.group("h")) * 3600 + int(m.group("m")) * 60 + float(m.group("s"))
        if t0 is None:
            t0 = ts
        rel = max(0.0, ts - t0)
        kind_m = re.search(r"DHCP-Message[^:]*:\s*([A-Za-z]+)", block)
        yi_m = re.search(r"Your-IP\s+(\d+\.\d+\.\d+\.\d+)", block)
        req_m = re.search(r"Requested-IP[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", block)
        srv_m = re.search(r"Server-ID[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", block)
        kind = DHCP_TYPES.get(kind_m.group(1), kind_m.group(1).upper()) if kind_m else "?"
        extra_parts = []
        if req_m:
            extra_parts.append(f"pide {req_m.group(1)}")
        if srv_m:
            extra_parts.append(f"srv {srv_m.group(1)}")
        packets.append(
            DoraPacket(
                index=len(packets) + 1,
                time_s=rel,
                src=f"{m.group('src')}:{m.group('sp')}",
                dst=f"{m.group('dst')}:{m.group('dp')}",
                msg_type=kind,
                xid=m.group("xid"),
                yiaddr=yi_m.group(1) if yi_m else "-",
                extra=", ".join(extra_parts),
            )
        )
    return packets


def collect_dora(
    docker_cmd: list[str],
    tcpdump_runner: Callable[[], str],
    container: str = "pc_oficina",
    remote_path: str = "/tmp/dora.pcap",
) -> tuple[list[DoraPacket], str]:
    """Devuelve (paquetes_decodificados, salida_cruda_tcpdump)."""
    raw = tcpdump_runner()
    packets: list[DoraPacket] = []
    local = _copy_pcap(docker_cmd, container, remote_path)
    if local:
        try:
            packets = parse_dora_tshark(local)
        finally:
            try:
                os.remove(local)
            except OSError:
                pass
    if not packets and raw:
        packets = parse_dora_tcpdump(raw)
    return packets, raw


def format_dora_table(packets: list[DoraPacket], *, use_color: bool = True) -> str:
    if not packets:
        return ""
    bold = "\033[1m" if use_color else ""
    dim = "\033[2m" if use_color else ""
    reset = "\033[0m" if use_color else ""
    cyan = "\033[36m" if use_color else ""
    green = "\033[32m" if use_color else ""
    yellow = "\033[33m" if use_color else ""
    magenta = "\033[35m" if use_color else ""

    type_color = {
        "DISCOVER": yellow,
        "OFFER": cyan,
        "REQUEST": magenta,
        "ACK": green,
    }

    lines = [
        f"  {bold}+---+--------+-----------------------+-----------------------+----------+------------+---------------+----------------------+{reset}",
        f"  {bold}| # |  t(s)  | Origen                | Destino               | Mensaje  | xid        | IP (yiaddr)   | Opciones clave       |{reset}",
        f"  {bold}+---+--------+-----------------------+-----------------------+----------+------------+---------------+----------------------+{reset}",
    ]
    for pkt in packets:
        c = type_color.get(pkt.msg_type, "")
        msg_cell = f"{c}{bold}{pkt.msg_type:<8}{reset}" if c else f"{pkt.msg_type:<8}"
        yi_cell = f"{green}{pkt.yiaddr:<13}{reset}" if pkt.yiaddr != "-" else f"{dim}{'-':<13}{reset}"
        xid_cell = f"{cyan}{pkt.xid:<10}{reset}"
        lines.append(
            f"  | {pkt.index:<1} | {pkt.time_s:6.3f} | {pkt.src:<21} | {pkt.dst:<21} | "
            f"{msg_cell} | {xid_cell} | {yi_cell} | {pkt.extra:<20.20} |"
        )
    lines.append(
        f"  {bold}+---+--------+-----------------------+-----------------------+----------+------------+---------------+----------------------+{reset}"
    )

    xids = {p.xid for p in packets if p.xid != "-"}
    if len(xids) == 1:
        only_xid = next(iter(xids))
        lines.append(
            f"  {dim}Nota:{reset} los {len(packets)} mensajes comparten {cyan}{only_xid}{reset} (misma transaccion) "
            f"y los dos primeros salen de {yellow}0.0.0.0:68 -> 255.255.255.255:67{reset} (broadcast)."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# NAT (SNAT / MASQUERADE): tshark + fallback tcpdump
# ---------------------------------------------------------------------------

def parse_nat_tshark(pcap_path: str) -> list[NatPacket]:
    if shutil.which("tshark") is None:
        return []
    res = subprocess.run(
        [
            "tshark", "-r", pcap_path, "-T", "fields",
            "-e", "frame.time_relative",
            "-e", "ip.src", "-e", "tcp.srcport",
            "-e", "ip.dst", "-e", "tcp.dstport",
            "-e", "_ws.col.Info",
        ],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    packets: list[NatPacket] = []
    for idx, line in enumerate(res.stdout.strip().splitlines(), start=1):
        cols = (line.split("\t") + [""] * 6)[:6]
        t_raw, src_ip, src_p, dst_ip, dst_p, info = cols
        try:
            t_val = float(t_raw)
        except ValueError:
            t_val = 0.0
        packets.append(
            NatPacket(
                index=idx,
                time_s=t_val,
                src_ip=src_ip,
                src_port=src_p,
                dst_ip=dst_ip,
                dst_port=dst_p,
                info=info.strip(),
            )
        )
    return packets


_NAT_LINE_RE = re.compile(
    r"(?P<h>\d+):(?P<m>\d+):(?P<s>\d+\.\d+)\s+IP\s+"
    r"(?P<sip>\d+\.\d+\.\d+\.\d+)\.(?P<sp>\d+)\s*>\s*"
    r"(?P<dip>\d+\.\d+\.\d+\.\d+)\.(?P<dp>\d+):\s*(?P<info>.*)"
)


def parse_nat_tcpdump(raw: str) -> list[NatPacket]:
    packets: list[NatPacket] = []
    t0: float | None = None
    for line in raw.splitlines():
        m = _NAT_LINE_RE.search(line)
        if not m:
            continue
        ts = int(m.group("h")) * 3600 + int(m.group("m")) * 60 + float(m.group("s"))
        if t0 is None:
            t0 = ts
        packets.append(
            NatPacket(
                index=len(packets) + 1,
                time_s=max(0.0, ts - t0),
                src_ip=m.group("sip"),
                src_port=m.group("sp"),
                dst_ip=m.group("dip"),
                dst_port=m.group("dp"),
                info=m.group("info").strip(),
            )
        )
    return packets


def collect_nat(
    docker_cmd: list[str],
    tcpdump_runner: Callable[[], str],
    container: str = "servidor_externo",
    remote_path: str = "/tmp/nat.pcap",
) -> tuple[list[NatPacket], str]:
    raw = tcpdump_runner()
    packets: list[NatPacket] = []
    local = _copy_pcap(docker_cmd, container, remote_path)
    if local:
        try:
            packets = parse_nat_tshark(local)
        finally:
            try:
                os.remove(local)
            except OSError:
                pass
    if not packets and raw:
        packets = parse_nat_tcpdump(raw)
    return packets, raw


def format_snat_summary(
    packets: list[NatPacket],
    *,
    client_ip: str = "192.168.10.50",
    router_ext_ip: str = "10.99.0.254",
    server_ip: str = "10.99.0.2",
    server_port: str = "8000",
    pkts_before: int | None = None,
    pkts_after: int | None = None,
    use_color: bool = True,
) -> str:
    bold = "\033[1m" if use_color else ""
    dim = "\033[2m" if use_color else ""
    reset = "\033[0m" if use_color else ""
    cyan = "\033[36m" if use_color else ""
    green = "\033[32m" if use_color else ""
    yellow = "\033[33m" if use_color else ""

    first = next((p for p in packets if p.dst_ip == server_ip), packets[0] if packets else None)
    translated_src = first.src_ip if first else router_ext_ip
    sport = first.src_port if first and first.src_port else "efimero"

    box = [
        f"  {bold}Traduccion SNAT / MASQUERADE observada en el servidor externo:{reset}",
        f"  +-----------------------------------------------------------------------------+",
        f"  |  1. Sale de pc_oficina (LAN)     : {yellow}{client_ip}:{sport:<6}{reset} -> {server_ip}:{server_port:<5}  |",
        f"  |  2. router_nat aplica MASQUERADE : reescribe IP origen ({yellow}{client_ip}{reset} -> {green}{translated_src}{reset}) |",
        f"  |  3. Llega a servidor_externo     : {green}{bold}{translated_src}:{sport:<6}{reset} -> {server_ip}:{server_port:<5}  |",
        f"  +-----------------------------------------------------------------------------+",
        f"  {dim}Nota:{reset} el servidor externo {bold}nunca ve {client_ip}{reset}; ve la IP publica del router ({green}{translated_src}{reset}).",
        f"        El puerto origen ({cyan}{sport}{reset}) se conserva salvo que choque con otra conexion activa (PAT).",
    ]
    if pkts_before is not None and pkts_after is not None:
        delta = pkts_after - pkts_before
        box.append(
            f"        Contador iptables MASQUERADE: {pkts_before} -> {bold}{green}{pkts_after}{reset} "
            f"(+{delta} conexion nueva; el resto va por conntrack)."
        )

    if packets:
        box.append("")
        box.append(f"  {bold}+---+--------+-----------------------+-----------------------+----------------------------------+{reset}")
        box.append(f"  {bold}| # |  t(s)  | Origen visto afuera   | Destino               | Detalle TCP / HTTP               |{reset}")
        box.append(f"  {bold}+---+--------+-----------------------+-----------------------+----------------------------------+{reset}")
        for pkt in packets[:6]:
            src = f"{pkt.src_ip}:{pkt.src_port}"
            dst = f"{pkt.dst_ip}:{pkt.dst_port}"
            src_col = f"{green}{src:<21}{reset}" if pkt.src_ip == router_ext_ip else f"{src:<21}"
            box.append(
                f"  | {pkt.index:<1} | {pkt.time_s:6.3f} | {src_col} | {dst:<21} | {pkt.info:<32.32} |"
            )
        box.append(f"  {bold}+---+--------+-----------------------+-----------------------+----------------------------------+{reset}")
    return "\n".join(box)


def format_dnat_summary(
    *,
    ext_client_ip: str = "10.99.0.2",
    router_ext_ip: str = "10.99.0.254",
    router_port: str = "8080",
    internal_ip: str = "192.168.10.50",
    internal_port: str = "8000",
    http_log_line: str = "",
    pkts_before: int | None = None,
    pkts_after: int | None = None,
    use_color: bool = True,
) -> str:
    bold = "\033[1m" if use_color else ""
    dim = "\033[2m" if use_color else ""
    reset = "\033[0m" if use_color else ""
    cyan = "\033[36m" if use_color else ""
    green = "\033[32m" if use_color else ""
    yellow = "\033[33m" if use_color else ""

    lines = [
        f"  {bold}Traduccion DNAT (port forwarding) observada:{reset}",
        f"  +---------------------------------------------------------------------------------+",
        f"  |  1. Peticion desde Internet : {cyan}{ext_client_ip}{reset} -> {yellow}{router_ext_ip}:{router_port}{reset} (IP publica del router) |",
        f"  |  2. PREROUTING aplica DNAT  : reescribe destino ({yellow}{router_ext_ip}:{router_port}{reset} -> {green}{internal_ip}:{internal_port}{reset}) |",
        f"  |  3. Recibe pc_oficina       : origen {cyan}{ext_client_ip}{reset} intacto -> destino {green}{bold}{internal_ip}:{internal_port}{reset}   |",
        f"  +---------------------------------------------------------------------------------+",
    ]
    if http_log_line:
        lines.append(f"  Log real en pc_oficina (/tmp/http.log): {green}{http_log_line.strip()}{reset}")
    if pkts_before is not None and pkts_after is not None:
        delta = pkts_after - pkts_before
        lines.append(
            f"  Contador iptables DNAT: {pkts_before} -> {bold}{green}{pkts_after}{reset} (+{delta} conexion entrante)."
        )
    lines.append(
        f"  {dim}Nota:{reset} DNAT cambia el {bold}destino{reset}; por eso el servidor interno ve la IP real del visitante ({cyan}{ext_client_ip}{reset})."
    )
    return "\n".join(lines)
