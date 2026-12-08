import argparse
from types import SimpleNamespace

import pytest
import zeroconf

import mesh_connection
import mesh_dashboard


NODE_ID = "!0123abcd"


@pytest.fixture
def services(monkeypatch):
    records = []

    class FakeZeroconf:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def get_service_info(self, service_type, name, **_kwargs):
            assert service_type == "_meshtastic._tcp.local."
            return records[name]

    class FakeBrowser:
        def __init__(self, discovery, service_type, *, handlers):
            for name in range(len(records)):
                handlers[0](discovery, service_type, name, zeroconf.ServiceStateChange.Added)

        def cancel(self):
            pass

    monkeypatch.setattr(zeroconf, "Zeroconf", FakeZeroconf)
    monkeypatch.setattr(zeroconf, "ServiceBrowser", FakeBrowser)
    return records


def _service(node_id, *addresses, port=4403):
    return SimpleNamespace(
        properties={b"id": node_id.encode()},
        parsed_scoped_addresses=lambda: list(addresses),
        port=port,
    )


def test_node_discovery_uses_fresh_address_and_rejects_wrong_radio(monkeypatch, services):
    services[:] = [_service("!76543210", "192.0.2.15"), _service(NODE_ID, "192.0.2.10")]
    sockets = []
    interfaces = []

    def connect(endpoint, *, timeout):
        assert timeout > 0
        sockets.append(endpoint)
        return SimpleNamespace(settimeout=lambda _value: None)

    class FakeRadio:
        def __init__(self, *, hostname, portNumber, connectNow, timeout):
            assert connectNow is False
            assert timeout > 0
            self.endpoint = (hostname, portNumber)
            self.closed = False
            number = 0x76543210 if hostname == "192.0.2.20" else 0x0123ABCD
            self.myInfo = {"my_node_num": number}
            interfaces.append(self)

        def connect(self):
            assert sockets[-1] == self.endpoint

        def waitForConfig(self):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(mesh_connection.socket, "create_connection", connect)
    monkeypatch.setattr(mesh_connection, "_DiscoveredTCPInterface", FakeRadio)
    args = argparse.Namespace(mesh_host=NODE_ID, mesh_tcp_port=4403)

    first = mesh_connection.open_mesh_interface(args)
    assert first.endpoint == ("192.0.2.10", 4403)
    first.close()

    services[-1] = _service(NODE_ID, "192.0.2.20", "192.0.2.30", port=4410)
    second = mesh_connection.open_mesh_interface(args)
    assert second.endpoint == ("192.0.2.30", 4410)
    assert interfaces[1].closed
    assert sockets == [("192.0.2.10", 4403), ("192.0.2.20", 4410), ("192.0.2.30", 4410)]


def test_discovery_without_matching_id_remains_offline(monkeypatch, services):
    services.append(_service("!76543210", "192.0.2.15"))
    monkeypatch.setattr(mesh_connection, "_DISCOVERY_TIMEOUT_SECONDS", 0)

    with pytest.raises(ConnectionError, match="!0123abcd was not found"):
        mesh_connection._discover_radio(NODE_ID)


def test_end_of_stream_exits_reader_for_rediscovery():
    iface = mesh_connection._DiscoveredTCPInterface(
        hostname="192.0.2.10", portNumber=4403, connectNow=False
    )
    iface.socket = SimpleNamespace(recv=lambda _length: b"")

    assert iface._readBytes(1) == b""
    assert iface._wantExit is True


def test_node_id_works_as_default_gateway():
    parser = argparse.ArgumentParser()
    mesh_connection.add_mesh_connection_args(parser)
    args = parser.parse_args([])
    args.default_gateway_host = "!0123ABCD"

    mesh_dashboard._apply_default_gateway(args)

    assert args.mesh_host == NODE_ID
    assert mesh_connection.mesh_target_label(args) == "!0123abcd (tcp via mDNS)"
