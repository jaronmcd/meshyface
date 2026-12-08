import argparse
import re
import socket
import threading
from contextlib import suppress

try:
    import meshtastic.serial_interface as _meshtastic_serial_interface
    import meshtastic.tcp_interface as _meshtastic_tcp_interface
except Exception:
    _meshtastic_serial_interface = None
    _meshtastic_tcp_interface = None

from meshdash.config import DEFAULT_MESH_PORT
from meshdash.nodes_identity import get_local_node_id

DEFAULT_MESH_TCP_PORT = 4403
_MESHTASTIC_SERVICE = "_meshtastic._tcp.local."
_DISCOVERY_TIMEOUT_SECONDS = 3.0
_SERVICE_INFO_TIMEOUT_MS = 750
_TCP_CONNECT_TIMEOUT_SECONDS = 5.0
_RADIO_CONFIG_TIMEOUT_SECONDS = 30


if _meshtastic_tcp_interface is not None:
    class _DiscoveredTCPInterface(_meshtastic_tcp_interface.TCPInterface):
        def _readBytes(self, length: int) -> bytes:
            # Let Meshyface rediscover the radio when the socket closes.
            # The SDK otherwise reconnects to the old socket address on EOF.
            radio_socket = self.socket
            data = radio_socket.recv(length) if radio_socket is not None else b""
            if not data:
                self._wantExit = True
            return data

        def close(self) -> None:
            self._wantExit = True
            radio_socket, self.socket = self.socket, None
            if radio_socket is not None:
                with suppress(OSError):
                    radio_socket.shutdown(socket.SHUT_RDWR)
                radio_socket.close()
            if self._rxThread.is_alive() and self._rxThread is not threading.current_thread():
                self._rxThread.join(timeout=1.0)
            if self.heartbeatTimer is not None:
                self.heartbeatTimer.cancel()
else:
    _DiscoveredTCPInterface = None


def parse_mesh_host(value: str) -> str:
    if not value.startswith("!"):
        return value
    node_id = value.lower()
    if not re.fullmatch(r"![0-9a-f]{8}", node_id) or node_id == "!ffffffff":
        raise argparse.ArgumentTypeError("Enter a Meshtastic node ID such as !0123abcd.")
    return node_id


def add_mesh_connection_args(
    parser: argparse.ArgumentParser, *, default_mesh_port: str = DEFAULT_MESH_PORT
) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--mesh-port",
        default=default_mesh_port,
        help=f"Serial port for your radio (default: {default_mesh_port})",
    )
    group.add_argument(
        "--mesh-host",
        type=parse_mesh_host,
        help="Connect over TCP by hostname, IP, or a Meshtastic node ID such as !0123abcd.",
    )
    parser.add_argument(
        "--mesh-tcp-port",
        type=int,
        default=DEFAULT_MESH_TCP_PORT,
        help=f"TCP port for a hostname or IP (default: {DEFAULT_MESH_TCP_PORT}).",
    )


def _discover_radio(node_id: str) -> tuple[list[str], int]:
    try:
        from zeroconf import IPVersion, ServiceBrowser, ServiceStateChange, Zeroconf
    except ImportError as exc:
        raise RuntimeError("Install the runtime requirements to discover a radio by node ID.") from exc

    found = threading.Event()
    expected = node_id.encode("ascii")
    endpoint = None

    def on_service_change(zeroconf, service_type, name, state_change) -> None:
        nonlocal endpoint
        if found.is_set() or state_change is ServiceStateChange.Removed:
            return
        info = zeroconf.get_service_info(service_type, name, timeout=_SERVICE_INFO_TIMEOUT_MS)
        if info is None or (info.properties.get(b"id") or b"").lower() != expected:
            return
        addresses = info.parsed_scoped_addresses()
        if addresses and info.port:
            endpoint = (addresses, info.port)
            found.set()

    with Zeroconf(ip_version=IPVersion.All) as zeroconf:
        browser = ServiceBrowser(zeroconf, _MESHTASTIC_SERVICE, handlers=[on_service_change])
        try:
            found.wait(_DISCOVERY_TIMEOUT_SECONDS)
        finally:
            browser.cancel()
    if endpoint is None:
        raise ConnectionError(f"Radio {node_id} was not found on the local network via mDNS.")
    return endpoint


def _open_discovered_radio(node_id: str):
    if _DiscoveredTCPInterface is None:
        raise RuntimeError("The meshtastic Python package is required for TCP radio connections.")

    addresses, port = _discover_radio(node_id)
    last_error = None
    for host in addresses:
        iface = _DiscoveredTCPInterface(
            hostname=host,
            portNumber=port,
            connectNow=False,
            timeout=_RADIO_CONFIG_TIMEOUT_SECONDS,
        )
        try:
            iface.socket = socket.create_connection((host, port), timeout=_TCP_CONNECT_TIMEOUT_SECONDS)
            iface.socket.settimeout(None)
            iface.connect()
            actual_node_id = get_local_node_id(iface, broadcast_num=None)
            if actual_node_id != node_id:
                raise ConnectionError(f"Radio at {host!r} reported {actual_node_id}, expected {node_id}.")
            iface.waitForConfig()
        except Exception as exc:
            iface.close()
            last_error = exc
            continue
        print(f"Discovered radio {node_id} at {host!r} port {port}.")
        return iface

    raise ConnectionError(f"Unable to connect to radio {node_id} ({last_error}).") from last_error


def open_mesh_interface(args: argparse.Namespace):
    if _meshtastic_serial_interface is None or _meshtastic_tcp_interface is None:
        raise RuntimeError(
            "meshtastic Python package is required. Install with: pip install meshtastic"
        )
    host = getattr(args, "mesh_host", None)
    if host:
        host = parse_mesh_host(host)
        if host.startswith("!"):
            return _open_discovered_radio(host)
        return _meshtastic_tcp_interface.TCPInterface(
            hostname=host,
            portNumber=args.mesh_tcp_port,
        )
    return _meshtastic_serial_interface.SerialInterface(devPath=args.mesh_port)


def mesh_target_label(args: argparse.Namespace) -> str:
    host = getattr(args, "mesh_host", None)
    if host:
        if host.startswith("!"):
            return f"{host} (tcp via mDNS)"
        return f"{host}:{args.mesh_tcp_port} (tcp)"
    return f"{args.mesh_port} (serial)"
