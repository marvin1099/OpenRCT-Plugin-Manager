"""Loopback-only TCP server for the OpenRCT2 Plugin Companion protocol."""

from __future__ import annotations

import json
import logging
import re
import secrets
import socket
import socketserver
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .errors import (
    AmbiguousPluginError,
    FileConflictError,
    NetworkError,
    PluginManagerError,
    PluginNotFoundError,
)
from .manager import PluginManager
from .models import DoctorReport, Installation, Plugin, RemoteFile, Repository
from .runtime_metadata import (
    MAX_RUNTIME_METADATA_BYTES,
    RuntimeMetadata,
    scan_runtime_metadata,
)

PROTOCOL_VERSION = "1.1.0"
SUPPORTED_PROTOCOL_VERSIONS = (PROTOCOL_VERSION, "1.0.0")
DEFAULT_PORT = 39771
MAX_REQUEST_FRAME_BYTES = 65_536
MAX_RESPONSE_FRAME_BYTES = 1_048_576
MAX_CONNECTIONS = 4
MAX_REQUESTS_PER_CONNECTION = 32
HELLO_TIMEOUT_SECONDS = 5.0
FRAME_TIMEOUT_SECONDS = 15.0
IDLE_TIMEOUT_SECONDS = 60.0

OPERATIONS = (
    "manager.status",
    "plugins.search",
    "plugins.catalog",
    "plugins.installed",
    "plugins.doctor",
    "plugins.install_options",
    "plugins.install",
    "plugins.update",
    "plugins.remove",
    "companion.ensure",
)
MUTATING_OPERATIONS = {
    "plugins.install",
    "plugins.update",
    "plugins.remove",
    "companion.ensure",
}
_ID_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,64}\Z")
_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
_PROGRESS_MESSAGES = {
    "plugins.search": "Searching the plugin catalogue",
    "plugins.catalog": "Loading the plugin catalogue",
    "plugins.doctor": "Checking managed plugin files",
    "plugins.install_options": "Loading install options",
    "plugins.install": "Installing selected plugin files",
    "plugins.update": "Updating managed plugin files",
    "plugins.remove": "Removing manager-owned plugin files",
    "companion.ensure": "Checking or setting up the companion",
}
_SELECTION_TTL_SECONDS = 10 * 60
_MAX_SELECTIONS = 32

_LOG = logging.getLogger(__name__)


class ProtocolError(Exception):
    """A stable client-facing protocol error."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message[:512]
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class _SelectionSnapshot:
    plugin: Plugin
    repository: Repository
    files: tuple[RemoteFile, ...]
    expires_at: float


class CompanionProtocolService:
    """Dispatch validated protocol operations through the existing manager."""

    def __init__(self, manager: PluginManager, *, mutations_enabled: bool = False) -> None:
        self.manager = manager
        self.mutations_enabled = mutations_enabled
        self._operation_lock = threading.RLock()
        self._selection_snapshots: dict[str, _SelectionSnapshot] = {}

    def dispatch(
        self,
        operation: str,
        params: dict[str, Any],
        *,
        protocol_version: str = PROTOCOL_VERSION,
    ) -> dict[str, Any]:
        if operation not in OPERATIONS:
            raise ProtocolError("UNKNOWN_OPERATION", "This operation is not supported.")
        if operation in MUTATING_OPERATIONS and not self.mutations_enabled:
            raise ProtocolError(
                "MUTATIONS_DISABLED",
                "Mutating operations are disabled by the server.",
            )
        _validate_params(operation, params)
        with self._operation_lock:
            # Refresh persisted state before every call: a foreground CLI command
            # may have changed the same profile while the service was running.
            self.manager.state = self.manager.state_store.load()
            return self._dispatch_locked(operation, params, protocol_version=protocol_version)

    def _dispatch_locked(
        self,
        operation: str,
        params: dict[str, Any],
        *,
        protocol_version: str,
    ) -> dict[str, Any]:
        if operation == "manager.status":
            return {
                "manager_version": __version__,
                "protocol": protocol_version,
                "mutations_enabled": self.mutations_enabled,
                "operations": list(OPERATIONS),
            }
        if operation == "plugins.search":
            query = _string_param(params, "query", default="", maximum=256)
            limit = _int_param(params, "limit", default=50, minimum=1, maximum=50)
            plugins = self.manager.search(query, force=_bool_param(params, "refresh"))
            return _catalog_result(plugins, limit)
        if operation == "plugins.catalog":
            limit = _int_param(params, "limit", default=50, minimum=1, maximum=50)
            plugins = self.manager.list_plugins(force=_bool_param(params, "refresh"))
            return _catalog_result(plugins, limit)
        if operation == "plugins.installed":
            installations = sorted(
                self.manager.state.installations.values(),
                key=lambda item: (item.name.casefold(), item.plugin_id),
            )
            result = installations[:200]
            return {
                "installations": [
                    _installation_summary(
                        item,
                        plugin_dir=self.manager.plugin_dir,
                        include_runtime_metadata=protocol_version == "1.1.0",
                    )
                    for item in result
                ],
                "truncated": len(installations) > len(result),
            }
        if operation == "plugins.doctor":
            return _doctor_result(self.manager.doctor())
        if operation == "plugins.install_options":
            plugin_id = _string_param(params, "plugin_id", maximum=128)
            plugin = self._find_registry_plugin(plugin_id, _bool_param(params, "refresh"))
            repository, available = self.manager.get_install_options(
                plugin,
                force=_bool_param(params, "refresh"),
                include_repository=_bool_param(params, "include_repository"),
            )
            shown = available[:500]
            selection_token = self._save_selection(plugin, repository, available)
            return {
                "plugin": _plugin_summary(plugin),
                "selection_token": selection_token,
                "files": [
                    _remote_file_summary(index, item) for index, item in enumerate(shown, start=1)
                ],
                "truncated": len(available) > len(shown),
            }
        if operation == "plugins.install":
            plugin_id = _string_param(params, "plugin_id", maximum=128)
            selection_token = _selection_token_param(params)
            indices = _indices_param(params)
            snapshot = self._selection_snapshots.get(selection_token)
            if snapshot is None:
                raise ProtocolError(
                    "STALE_SELECTION",
                    "The install options expired; fetch the options again.",
                )
            if snapshot.expires_at <= time.monotonic():
                self._selection_snapshots.pop(selection_token, None)
                raise ProtocolError(
                    "STALE_SELECTION",
                    "The install options expired; fetch the options again.",
                )
            if snapshot.plugin.id != plugin_id:
                raise ProtocolError(
                    "STALE_SELECTION",
                    "The selection does not match that plugin; fetch the options again.",
                )
            plugin = snapshot.plugin
            if plugin.id in self.manager.state.installations:
                raise ProtocolError(
                    "CONFLICT",
                    "This plugin is already managed; use the update operation.",
                )
            if any(index > min(len(snapshot.files), 500) for index in indices):
                raise ProtocolError(
                    "STALE_SELECTION",
                    "The install options changed; fetch the options again.",
                )
            selected = [snapshot.files[index - 1] for index in indices]
            installation = self.manager.install(plugin, snapshot.repository, selected)
            self._selection_snapshots.pop(selection_token, None)
            return {
                "status": "installed",
                "installation": _installation_summary(installation),
            }
        if operation == "plugins.update":
            update_plugin_id: str | None = params.get("plugin_id")
            if (
                update_plugin_id is not None
                and update_plugin_id not in self.manager.state.installations
            ):
                raise ProtocolError("NOT_FOUND", "No managed installation has that plugin ID.")
            before = list(self.manager.state.installations.values())
            if update_plugin_id is not None:
                before = [self.manager.state.installations[update_plugin_id]]
            outcomes = self.manager.update(
                update_plugin_id,
                force=False,
                refresh=_bool_param(params, "refresh"),
            )
            results: list[dict[str, Any]] = []
            for old, (updated, _message) in zip(before, outcomes, strict=False):
                if updated is None:
                    results.append(
                        {
                            "plugin_id": old.plugin_id,
                            "name": _clean_text(old.name, 256),
                            "status": "failed",
                            "message": "Update failed; locally modified files are not replaced.",
                        }
                    )
                else:
                    status = "updated" if _files_changed(old, updated) else "current"
                    results.append(
                        {
                            "plugin_id": updated.plugin_id,
                            "name": _clean_text(updated.name, 256),
                            "status": status,
                            "message": (
                                "Plugin updated." if status == "updated" else "Already current."
                            ),
                        }
                    )
            return {"results": results}
        if operation == "plugins.remove":
            plugin_id = _string_param(params, "plugin_id", maximum=128)
            if plugin_id not in self.manager.state.installations:
                raise ProtocolError("NOT_FOUND", "No managed installation has that plugin ID.")
            installation, preserved = self.manager.remove(plugin_id)
            return {
                "status": "removed",
                "installation": _installation_summary(installation),
                "preserved_files": [_clean_text(name, 256) for name in sorted(set(preserved))],
            }
        if operation == "companion.ensure":
            installation, status = self.manager.ensure_companion(
                refresh=_bool_param(params, "refresh")
            )
            return {
                "status": status,
                "installation": _installation_summary(installation),
            }
        raise ProtocolError("UNKNOWN_OPERATION", "This operation is not supported.")

    def _find_registry_plugin(self, plugin_id: str, refresh: bool) -> Plugin:
        plugins = self.manager.registry.list_plugins(force=refresh)
        for plugin in plugins:
            if plugin.id == plugin_id:
                return plugin
        raise ProtocolError("NOT_FOUND", "No plugin with that registry ID was found.")

    def _save_selection(
        self,
        plugin: Plugin,
        repository: Repository,
        files: list[RemoteFile],
    ) -> str:
        now = time.monotonic()
        self._selection_snapshots = {
            token: snapshot
            for token, snapshot in self._selection_snapshots.items()
            if snapshot.expires_at > now
        }
        while len(self._selection_snapshots) >= _MAX_SELECTIONS:
            oldest = min(
                self._selection_snapshots,
                key=lambda token: self._selection_snapshots[token].expires_at,
            )
            del self._selection_snapshots[oldest]
        token = secrets.token_urlsafe(24)
        self._selection_snapshots[token] = _SelectionSnapshot(
            plugin=plugin,
            repository=repository,
            files=tuple(files[:500]),
            expires_at=now + _SELECTION_TTL_SECONDS,
        )
        return token


class _BoundedThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    address_family = socket.AF_INET
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = MAX_CONNECTIONS

    def __init__(
        self,
        server_address: tuple[str, int],
        service: CompanionProtocolService,
    ) -> None:
        self.service = service
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        if server_address[0] != "127.0.0.1":
            raise ValueError("The companion server must bind to IPv4 loopback only.")
        super().__init__(server_address, _ProtocolRequestHandler)

    def process_request(  # type: ignore[override]
        self,
        request: socket.socket,
        client_address: tuple[str, int],
    ) -> None:
        if not self._slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(  # type: ignore[override]
        self,
        request: socket.socket,
        client_address: tuple[str, int],
    ) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class _ProtocolRequestHandler(socketserver.StreamRequestHandler):
    server: _BoundedThreadingTCPServer

    def setup(self) -> None:
        super().setup()
        self.request.settimeout(HELLO_TIMEOUT_SECONDS)

    def handle(self) -> None:
        self._pending = bytearray()
        try:
            hello = self._read_message(
                MAX_REQUEST_FRAME_BYTES,
                idle_timeout=HELLO_TIMEOUT_SECONDS,
            )
            if hello is None:
                return
            hello_id = _valid_id(hello.get("id"))
            if self._pending or not self._valid_hello(hello):
                return
            offered = hello["protocols"]
            protocol_version = next(
                (version for version in SUPPORTED_PROTOCOL_VERSIONS if version in offered),
                None,
            )
            if protocol_version is None:
                self._write_message(
                    {
                        "type": "error",
                        "id": hello_id,
                        "protocol": None,
                        "error": {
                            "code": "PROTOCOL_UNSUPPORTED",
                            "message": "No mutually supported protocol version.",
                            "retryable": False,
                            "supported_protocols": list(SUPPORTED_PROTOCOL_VERSIONS),
                        },
                    }
                )
                return
            self._protocol_version = protocol_version
            service = self.server.service
            self._write_message(
                {
                    "type": "hello",
                    "id": hello_id,
                    "protocol": protocol_version,
                    "server": {"name": "OpenRCT-Plugin-Manager", "version": __version__},
                    "capabilities": {
                        "operations": list(OPERATIONS),
                        "mutations_enabled": service.mutations_enabled,
                    },
                }
            )
            seen_ids = {hello_id}
            for _ in range(MAX_REQUESTS_PER_CONNECTION):
                message = self._read_message(
                    MAX_REQUEST_FRAME_BYTES,
                    idle_timeout=IDLE_TIMEOUT_SECONDS,
                )
                if message is None:
                    return
                try:
                    request_id = _valid_id(message.get("id"))
                except ProtocolError:
                    return
                if request_id in seen_ids:
                    self._write_error(
                        request_id,
                        ProtocolError("BAD_REQUEST", "Request IDs cannot be reused."),
                    )
                    return
                seen_ids.add(request_id)
                if not self._valid_request(message):
                    self._write_error(
                        request_id,
                        ProtocolError("BAD_REQUEST", "The request envelope is invalid."),
                    )
                    return
                if self._pending:
                    self._write_error(
                        request_id,
                        ProtocolError("BAD_REQUEST", "Requests cannot be pipelined."),
                    )
                    return
                if message["protocol"] != protocol_version:
                    self._write_error(
                        request_id,
                        ProtocolError("PROTOCOL_MISMATCH", "Request protocol does not match."),
                    )
                    continue
                operation = message["operation"]
                if not isinstance(operation, str):
                    self._write_error(
                        request_id,
                        ProtocolError("BAD_REQUEST", "Operation must be a string."),
                    )
                    continue
                if operation not in OPERATIONS:
                    self._write_error(
                        request_id,
                        ProtocolError("UNKNOWN_OPERATION", "This operation is not supported."),
                    )
                    continue
                if operation in _PROGRESS_MESSAGES:
                    self._write_message(
                        {
                            "type": "progress",
                            "id": request_id,
                            "protocol": protocol_version,
                            "stage": "working",
                            "message": _PROGRESS_MESSAGES[operation],
                        }
                    )
                try:
                    result = service.dispatch(
                        operation,
                        message["params"],
                        protocol_version=protocol_version,
                    )
                    response: dict[str, Any] = {
                        "type": "response",
                        "id": request_id,
                        "protocol": protocol_version,
                        "ok": True,
                        "result": result,
                    }
                except ProtocolError as exc:
                    response = _error_response(request_id, exc, protocol_version=protocol_version)
                except PluginNotFoundError:
                    response = _error_response(
                        request_id,
                        ProtocolError("NOT_FOUND", "No matching plugin or installation was found."),
                        protocol_version=protocol_version,
                    )
                except AmbiguousPluginError:
                    response = _error_response(
                        request_id,
                        ProtocolError(
                            "AMBIGUOUS",
                            "The operation matched multiple entries; use an exact plugin ID.",
                        ),
                        protocol_version=protocol_version,
                    )
                except FileConflictError:
                    response = _error_response(
                        request_id,
                        ProtocolError(
                            "CONFLICT",
                            "A target file is unmanaged, shared, or locally modified.",
                        ),
                        protocol_version=protocol_version,
                    )
                except NetworkError:
                    response = _error_response(
                        request_id,
                        ProtocolError(
                            "OFFLINE",
                            "The manager could not reach the plugin index or release service.",
                            retryable=True,
                        ),
                        protocol_version=protocol_version,
                    )
                except PluginManagerError:
                    response = _error_response(
                        request_id,
                        ProtocolError(
                            "INTERNAL",
                            "The manager could not complete this operation.",
                        ),
                        protocol_version=protocol_version,
                    )
                except (OSError, ValueError):
                    response = _error_response(
                        request_id,
                        ProtocolError(
                            "INTERNAL",
                            "The manager could not complete this operation.",
                        ),
                        protocol_version=protocol_version,
                    )
                except Exception:
                    _LOG.exception("Unhandled companion protocol operation failure")
                    response = _error_response(
                        request_id,
                        ProtocolError(
                            "INTERNAL",
                            "The manager could not complete this operation.",
                        ),
                        protocol_version=protocol_version,
                    )
                self._write_message(response)
        except (OSError, TimeoutError, ProtocolError):
            return

    def _read_message(
        self,
        limit: int,
        *,
        idle_timeout: float,
    ) -> dict[str, Any] | None:
        frame_started = bool(self._pending)
        while True:
            newline = self._pending.find(b"\n")
            if newline >= 0:
                if newline + 1 > limit:
                    return None
                frame = bytes(self._pending[: newline + 1])
                del self._pending[: newline + 1]
                break
            if len(self._pending) > limit:
                return None
            self.request.settimeout(FRAME_TIMEOUT_SECONDS if frame_started else idle_timeout)
            try:
                chunk = self.request.recv(min(4096, limit + 1 - len(self._pending)))
            except (OSError, TimeoutError):
                return None
            if not chunk:
                return None
            self._pending.extend(chunk)
            frame_started = True
        try:
            text = frame[:-1].decode("utf-8", errors="strict")
            _check_json_nesting(text)
            payload = json.loads(
                text,
                object_pairs_hook=_unique_members,
                parse_constant=_reject_non_finite,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            return None
        return payload if isinstance(payload, dict) else None

    def _write_message(self, message: dict[str, Any]) -> None:
        try:
            body = json.dumps(
                message,
                ensure_ascii=True,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError):
            return
        frame = body + b"\n"
        if len(frame) > MAX_RESPONSE_FRAME_BYTES:
            request_id = message.get("id")
            if isinstance(request_id, str) and _ID_PATTERN.fullmatch(request_id):
                frame = _encode_message(
                    _error_response(
                        request_id,
                        ProtocolError(
                            "RESPONSE_TOO_LARGE",
                            "The response exceeds the protocol size limit.",
                        ),
                        protocol_version=getattr(self, "_protocol_version", PROTOCOL_VERSION),
                    )
                )
            else:
                return
        try:
            self.wfile.write(frame)
            self.wfile.flush()
        except OSError:
            return

    def _write_error(self, request_id: str, error: ProtocolError) -> None:
        self._write_message(
            _error_response(
                request_id,
                error,
                protocol_version=getattr(self, "_protocol_version", PROTOCOL_VERSION),
            )
        )

    @staticmethod
    def _valid_hello(message: dict[str, Any]) -> bool:
        if set(message) != {"type", "id", "protocols", "client"}:
            return False
        if message.get("type") != "hello":
            return False
        if not isinstance(message.get("id"), str) or not _ID_PATTERN.fullmatch(message["id"]):
            return False
        protocols = message.get("protocols")
        if (
            not isinstance(protocols, list)
            or not protocols
            or len(protocols) > 32
            or any(
                not isinstance(item, str) or _VERSION_PATTERN.fullmatch(item) is None
                for item in protocols
            )
            or len(set(protocols)) != len(protocols)
        ):
            return False
        client = message.get("client")
        return (
            isinstance(client, dict)
            and set(client) == {"name", "version"}
            and isinstance(client.get("name"), str)
            and 1 <= len(client["name"]) <= 128
            and isinstance(client.get("version"), str)
            and 1 <= len(client["version"]) <= 64
        )

    @staticmethod
    def _valid_request(message: dict[str, Any]) -> bool:
        return (
            set(message) == {"type", "id", "protocol", "operation", "params"}
            and message.get("type") == "request"
            and isinstance(message.get("protocol"), str)
            and isinstance(message.get("operation"), str)
            and isinstance(message.get("params"), dict)
        )


def create_server(
    service: CompanionProtocolService,
    *,
    port: int = DEFAULT_PORT,
) -> _BoundedThreadingTCPServer:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Port must be an integer from 1 through 65535.")
    return _BoundedThreadingTCPServer(("127.0.0.1", port), service)


def serve(
    manager: PluginManager,
    *,
    port: int = DEFAULT_PORT,
    allow_mutations: bool = False,
) -> None:
    """Run the foreground helper; it blocks without polling while idle."""
    service = CompanionProtocolService(manager, mutations_enabled=allow_mutations)
    with create_server(service, port=port) as server:
        print(
            f"OpenRCT2 Plugin Companion helper listening on 127.0.0.1:{port} "
            f"(mutations {'enabled' if allow_mutations else 'disabled'})."
        )
        if allow_mutations:
            print(
                "Warning: loopback is not authentication; every local process that can connect "
                "to this port can invoke the bounded mutating operations."
            )
        try:
            server.serve_forever(poll_interval=30.0)
        except KeyboardInterrupt:
            print("\nStopping OpenRCT2 Plugin Companion helper.")


def _validate_params(operation: str, params: dict[str, Any]) -> None:
    allowed: dict[str, set[str]] = {
        "manager.status": set(),
        "plugins.search": {"query", "limit", "refresh"},
        "plugins.catalog": {"limit", "refresh"},
        "plugins.installed": set(),
        "plugins.doctor": set(),
        "plugins.install_options": {"plugin_id", "include_repository", "refresh"},
        "plugins.install": {
            "plugin_id",
            "selection_token",
            "file_indices",
        },
        "plugins.update": {"plugin_id", "refresh"},
        "plugins.remove": {"plugin_id"},
        "companion.ensure": {"refresh"},
    }
    if set(params) - allowed[operation]:
        raise ProtocolError("BAD_REQUEST", "The operation contains unknown parameters.")
    if operation in {"plugins.install_options", "plugins.install", "plugins.remove"}:
        _string_param(params, "plugin_id", maximum=128)
    if operation == "plugins.install":
        _selection_token_param(params)
        _indices_param(params)
    if operation == "plugins.update" and "plugin_id" in params:
        plugin_id = params["plugin_id"]
        if plugin_id is not None:
            _validate_plugin_id(plugin_id)
    if operation == "plugins.search":
        _string_param(params, "query", default="", maximum=256)
        _int_param(params, "limit", default=50, minimum=1, maximum=50)
    if operation in {"plugins.catalog"}:
        _int_param(params, "limit", default=50, minimum=1, maximum=50)
    for key in ("refresh", "include_repository"):
        if key in params and type(params[key]) is not bool:
            raise ProtocolError("BAD_REQUEST", f"{key} must be a boolean.")


def _valid_id(value: object) -> str:
    if not isinstance(value, str) or not _ID_PATTERN.fullmatch(value):
        raise ProtocolError("BAD_REQUEST", "A valid request ID is required.")
    return value


def _validate_plugin_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or any(not character.isprintable() for character in value)
    ):
        raise ProtocolError("BAD_REQUEST", "A valid exact plugin ID is required.")
    return value


def _string_param(
    params: dict[str, Any],
    key: str,
    *,
    default: str | None = None,
    maximum: int,
) -> str:
    value = params.get(key, default)
    if not isinstance(value, str) or len(value) > maximum:
        raise ProtocolError("BAD_REQUEST", f"{key} must be a string of at most {maximum} chars.")
    if key == "plugin_id":
        return _validate_plugin_id(value)
    return value


def _int_param(
    params: dict[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = params.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProtocolError("BAD_REQUEST", f"{key} must be an integer from {minimum} to {maximum}.")
    return value


def _bool_param(params: dict[str, Any], key: str) -> bool:
    value = params.get(key, False)
    if type(value) is not bool:
        raise ProtocolError("BAD_REQUEST", f"{key} must be a boolean.")
    return value


def _indices_param(params: dict[str, Any]) -> list[int]:
    indices = params.get("file_indices")
    if (
        not isinstance(indices, list)
        or not 1 <= len(indices) <= 500
        or any(type(index) is not int or not 1 <= index <= 500 for index in indices)
        or len(set(indices)) != len(indices)
    ):
        raise ProtocolError(
            "BAD_REQUEST",
            "file_indices must contain 1–500 unique positive option indices.",
        )
    return indices


def _selection_token_param(params: dict[str, Any]) -> str:
    token = _string_param(params, "selection_token", maximum=64)
    if re.fullmatch(r"[A-Za-z0-9_-]+", token) is None:
        raise ProtocolError("BAD_REQUEST", "selection_token is malformed.")
    return token


def _catalog_result(plugins: list[Plugin], limit: int) -> dict[str, Any]:
    shown = plugins[:limit]
    return {
        "plugins": [_plugin_summary(plugin) for plugin in shown],
        "truncated": len(plugins) > len(shown),
    }


def _plugin_summary(plugin: Plugin) -> dict[str, Any]:
    return {
        "id": _clean_text(plugin.id, 128),
        "name": _clean_text(plugin.name, 256),
        "author": _clean_text(plugin.author, 256),
        "description": _clean_text(plugin.description, 4096),
        "stars": max(0, int(plugin.stars)),
        "updated_at": plugin.updated_at,
        "tags": [_clean_text(tag, 64) for tag in plugin.tags[:32]],
    }


def _remote_file_summary(index: int, remote_file: RemoteFile) -> dict[str, Any]:
    return {
        "index": index,
        "source_name": _clean_text(remote_file.source_path, 512),
        "is_release": remote_file.is_release,
        "release_tag": (
            _clean_text(remote_file.release_tag, 256) if remote_file.release_tag else None
        ),
        "is_archive": remote_file.is_archive,
        "destination_name": (
            None if remote_file.is_archive else _clean_text(remote_file.destination_name, 256)
        ),
    }


def _installation_summary(
    installation: Installation,
    *,
    plugin_dir: Path | None = None,
    include_runtime_metadata: bool = False,
) -> dict[str, Any]:
    files = installation.files[:500]
    summary = {
        "plugin_id": _clean_text(installation.plugin_id, 128),
        "name": _clean_text(installation.name, 256),
        "author": _clean_text(installation.author, 256),
        "installed_at": installation.installed_at,
        "remote_updated_at": installation.remote_updated_at,
        "files": [_installed_file_summary(item) for item in files],
        "files_truncated": len(installation.files) > len(files),
    }
    if include_runtime_metadata:
        metadata = _installation_runtime_metadata(installation, plugin_dir)
        summary["runtime_names"] = list(metadata.names)
        summary["runtime_names_resolved"] = metadata.resolved
    return summary


def _installation_runtime_metadata(
    installation: Installation, plugin_dir: Path | None
) -> RuntimeMetadata:
    if plugin_dir is None:
        return RuntimeMetadata((), False)
    names: list[str] = []
    resolved = True
    for installed_file in installation.files:
        if not installed_file.destination_name.casefold().endswith(".js"):
            continue
        path = plugin_dir / installed_file.destination_name
        try:
            with path.open("rb") as source_file:
                source = source_file.read(MAX_RUNTIME_METADATA_BYTES + 1)
            metadata = scan_runtime_metadata(source)
        except OSError:
            metadata = RuntimeMetadata((), False)
        if not metadata.resolved:
            resolved = False
        for name in metadata.names:
            if name not in names:
                names.append(name)
    return RuntimeMetadata(tuple(names), resolved and bool(names))


def _installed_file_summary(installed_file: Any) -> dict[str, Any]:
    return {
        "source_name": _clean_text(installed_file.source_path, 512),
        "destination_name": _clean_text(installed_file.destination_name, 256),
        "is_release": installed_file.is_release,
        "release_tag": (
            _clean_text(installed_file.release_tag, 256) if installed_file.release_tag else None
        ),
        "archive_member_name": (
            _clean_text(installed_file.archive_member_path, 512)
            if installed_file.archive_member_path
            else None
        ),
        "sha256": _clean_sha256(installed_file.sha256),
    }


def _doctor_result(report: DoctorReport) -> dict[str, Any]:
    files = report.files[:200]
    unmanaged = report.unmanaged_js_files[:200]
    return {
        "healthy": report.healthy,
        "plugin_directory_exists": report.plugin_directory_exists,
        "plugin_directory_is_directory": report.plugin_directory_is_directory,
        "files": [
            {
                "plugin_id": _clean_text(item.plugin_id, 128),
                "plugin_name": _clean_text(item.plugin_name, 256),
                "file": _clean_text(item.file, 256),
                "status": item.status,
                "expected_sha256": _clean_sha256(item.expected_sha256),
                "actual_sha256": _clean_sha256(item.actual_sha256),
            }
            for item in files
        ],
        "files_truncated": len(report.files) > len(files),
        "unmanaged_js_files": [_clean_text(name, 256) for name in unmanaged],
        "unmanaged_js_files_truncated": len(report.unmanaged_js_files) > len(unmanaged),
        "unresolved_legacy_count": len(report.unresolved_legacy),
    }


def _clean_text(value: str | None, maximum: int) -> str:
    if not value:
        return ""
    cleaned = "".join(
        " " if ord(character) < 32 or ord(character) == 127 else character for character in value
    )
    return cleaned[:maximum]


def _clean_sha256(value: str | None) -> str | None:
    if value is None or re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        return None
    return value.casefold()


def _files_changed(previous: Installation, current: Installation) -> bool:
    previous_hashes = {item.destination_name: item.sha256 for item in previous.files}
    current_hashes = {item.destination_name: item.sha256 for item in current.files}
    return previous_hashes != current_hashes


def _error_response(
    request_id: str,
    error: ProtocolError,
    *,
    protocol_version: str = PROTOCOL_VERSION,
) -> dict[str, Any]:
    return {
        "type": "response",
        "id": request_id,
        "protocol": protocol_version,
        "ok": False,
        "error": {
            "code": error.code,
            "message": error.message,
            "retryable": error.retryable,
        },
    }


def _encode_message(message: dict[str, Any]) -> bytes:
    return (
        json.dumps(
            message,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_non_finite(value: str) -> None:
    raise ValueError(f"non-finite number: {value}")


def _check_json_nesting(text: str) -> None:
    depth = 0
    in_string = False
    escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > 32:
                raise ValueError("JSON nesting exceeds the protocol limit")
        elif character in "]}":
            depth -= 1
