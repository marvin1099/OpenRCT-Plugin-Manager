from __future__ import annotations

import json
import socket
import threading
from pathlib import Path
from typing import Any

from openrct_plugin_pm.errors import NetworkError
from openrct_plugin_pm.models import AppState, DoctorReport, Plugin
from openrct_plugin_pm.serve import (
    MAX_REQUEST_FRAME_BYTES,
    PROTOCOL_VERSION,
    CompanionProtocolService,
    ProtocolError,
    create_server,
)

FIXTURES = Path(__file__).parent / "fixtures" / "protocol" / "v1.0.0"


class FakeStateStore:
    def load(self) -> AppState:
        return AppState()


class FakeRegistry:
    offline = False

    def list_plugins(self, *, force: bool = False) -> list[Plugin]:
        if self.offline:
            raise NetworkError("offline")
        return [
            Plugin(
                "parktools",
                "Park Tools",
                author="Example",
                description="Tools for a park",
                stars=4,
                updated_at=1760000000,
                tags=("management",),
            )
        ]


class FakeManager:
    def __init__(self) -> None:
        self.state = AppState()
        self.state_store = FakeStateStore()
        self.registry = FakeRegistry()
        self.companion_ensure_calls = 0

    def search(self, query: str, *, force: bool = False) -> list[Plugin]:
        return self.registry.list_plugins(force=force)

    def list_plugins(self, *, force: bool = False) -> list[Plugin]:
        return self.registry.list_plugins(force=force)

    def doctor(self) -> DoctorReport:
        return DoctorReport("secret/path", False, False, (), (), ())

    def ensure_companion(self, *, refresh: bool = False) -> tuple[Any, str]:
        self.companion_ensure_calls += 1
        raise AssertionError("disabled mutations must not reach the manager")


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _running_server(
    manager: FakeManager,
    *,
    mutations_enabled: bool = False,
) -> tuple[Any, threading.Thread]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = create_server(
        CompanionProtocolService(manager, mutations_enabled=mutations_enabled),
        port=port,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _send(sock: socket.socket, payload: dict[str, Any]) -> None:
    sock.sendall(json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n")


def _read(stream: Any) -> dict[str, Any]:
    return json.loads(stream.readline().decode("utf-8"))


def test_v1_fixtures_interoperate_with_the_real_loopback_server() -> None:
    manager = FakeManager()
    server, thread = _running_server(manager)
    client = socket.create_connection(server.server_address, timeout=2)
    client.settimeout(2)
    stream = client.makefile("rb")
    try:
        _send(client, _fixture("hello-request.json"))
        hello = _read(stream)
        assert hello == _fixture("hello-response.json") | {
            "server": {"name": "OpenRCT-Plugin-Manager", "version": "1.0.0"}
        }

        _send(client, _fixture("search-request.json"))
        progress = _read(stream)
        response = _read(stream)
        expected = _fixture("search-response.json")
        assert progress["type"] == "progress"
        assert progress["id"] == "r-1"
        assert response["type"] == "response"
        assert response["id"] == "r-1"
        assert response["protocol"] == PROTOCOL_VERSION
        assert response["ok"] is True
        assert response["result"] == expected["result"]
    finally:
        stream.close()
        client.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_server_handles_partial_hello_and_negotiation_failure() -> None:
    manager = FakeManager()
    server, thread = _running_server(manager)
    try:
        client = socket.create_connection(server.server_address, timeout=2)
        stream = client.makefile("rb")
        hello = json.dumps(
            {
                "type": "hello",
                "id": "hello-unsupported",
                "protocols": ["2.0.0"],
                "client": {"name": "Companion", "version": "1.0"},
            }
        ).encode()
        client.sendall(hello[:12])
        client.sendall(hello[12:] + b"\n")
        response = _read(stream)
        assert response["error"]["code"] == "PROTOCOL_UNSUPPORTED"
        assert response["error"]["supported_protocols"] == [PROTOCOL_VERSION]
        stream.close()
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_untrusted_requests_are_bounded_and_mutations_stay_disabled() -> None:
    manager = FakeManager()
    server, thread = _running_server(manager)
    try:
        client = socket.create_connection(server.server_address, timeout=2)
        client.settimeout(2)
        stream = client.makefile("rb")
        _send(client, _fixture("hello-request.json"))
        _read(stream)

        _send(
            client,
            {
                "type": "request",
                "id": "bad-1",
                "protocol": PROTOCOL_VERSION,
                "operation": "manager.status",
                "params": {"path": "/tmp/not-allowed"},
            },
        )
        error = _read(stream)
        assert error["ok"] is False
        assert error["error"]["code"] == "BAD_REQUEST"
        assert "/tmp/not-allowed" not in json.dumps(error)

        _send(
            client,
            {
                "type": "request",
                "id": "mutate-1",
                "protocol": PROTOCOL_VERSION,
                "operation": "companion.ensure",
                "params": {},
            },
        )
        progress = _read(stream)
        error = _read(stream)
        assert progress["type"] == "progress"
        assert error["error"]["code"] == "MUTATIONS_DISABLED"
        assert manager.companion_ensure_calls == 0
        stream.close()
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_oversized_frame_is_closed_without_parsing() -> None:
    manager = FakeManager()
    server, thread = _running_server(manager)
    try:
        client = socket.create_connection(server.server_address, timeout=2)
        client.sendall(b"x" * (MAX_REQUEST_FRAME_BYTES + 2) + b"\n")
        client.settimeout(2)
        assert client.recv(1) == b""
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_offline_registry_returns_protocol_error_without_fake_success() -> None:
    manager = FakeManager()
    manager.registry.offline = True
    server, thread = _running_server(manager)
    client = socket.create_connection(server.server_address, timeout=2)
    client.settimeout(2)
    stream = client.makefile("rb")
    try:
        _send(client, _fixture("hello-request.json"))
        _read(stream)
        _send(
            client,
            {
                "type": "request",
                "id": "offline-1",
                "protocol": PROTOCOL_VERSION,
                "operation": "plugins.catalog",
                "params": {},
            },
        )
        progress = _read(stream)
        error = _read(stream)
        assert progress["type"] == "progress"
        assert error["ok"] is False
        assert error["error"]["code"] == "OFFLINE"
        assert "https://" not in json.dumps(error)
    finally:
        stream.close()
        client.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_doctor_result_redacts_plugin_directory_and_remove_requires_exact_id() -> None:
    manager = FakeManager()
    service = CompanionProtocolService(manager, mutations_enabled=True)

    doctor = service.dispatch("plugins.doctor", {})
    assert "secret/path" not in json.dumps(doctor)
    assert "plugin_dir" not in doctor

    try:
        service.dispatch("plugins.remove", {"plugin_id": "Park Tools"})
    except ProtocolError as exc:
        assert exc.code == "NOT_FOUND"
    else:
        raise AssertionError("remove must not fall back from an ID to a title selector")
