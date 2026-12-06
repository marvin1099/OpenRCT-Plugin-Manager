from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from openrct_plugin_pm.errors import NetworkError
from openrct_plugin_pm.github import GitHubClient
from openrct_plugin_pm.http_client import HttpClient
from openrct_plugin_pm.manager import PluginManager
from openrct_plugin_pm.models import AppState, Plugin, RemoteFile, Repository
from openrct_plugin_pm.registry import PluginRegistry
from openrct_plugin_pm.serve import CompanionProtocolService, ProtocolError
from openrct_plugin_pm.storage import JsonCache, StateStore

PLUGIN = Plugin("park-tools-id", "Park Tools", author="Example")
PLUGIN_URL = "https://github.com/example/park-tools"


class EmptyHttpClient(HttpClient):
    def get_json(self, url: str) -> Any:
        raise AssertionError(f"Unexpected HTTP request: {url}")

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        raise AssertionError(f"Unexpected download: {url}")


class FakeRegistry(PluginRegistry):
    def __init__(self, path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(path))
        self.offline = False

    def list_plugins(self, *, force: bool = False) -> list[Plugin]:
        if self.offline:
            raise NetworkError("offline; URL should not be sent to companion")
        return [PLUGIN]

    def get_details(self, plugin_id: str, *, force: bool = False) -> dict[str, Any]:
        assert plugin_id == PLUGIN.id
        return {"url": PLUGIN_URL}


class FakeGitHub(GitHubClient):
    def __init__(self, path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(path))
        self.tag = "v1.0.0"
        self.content = b"release 1"
        self.repository_requests = 0

    def get_repository(self, github_url: str, *, force: bool = False) -> Repository:
        self.repository_requests += 1
        assert github_url == PLUGIN_URL
        return Repository("example", "park-tools", "main", github_url)

    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        assert repository.name == "park-tools"
        files = [
            RemoteFile(
                "dist/park-tools.js",
                "https://example.test/private-download-url",
                is_release=True,
                release_tag=self.tag,
            )
        ]
        if include_repository:
            files.append(
                RemoteFile(
                    "src/dev.js",
                    "https://example.test/repository-download-url",
                )
            )
        return files

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        del remote_file
        destination.write_bytes(self.content)
        return len(self.content)


def _service(tmp_path: Path) -> tuple[CompanionProtocolService, FakeRegistry, FakeGitHub]:
    plugin_dir = tmp_path / "plugin"
    registry = FakeRegistry(tmp_path / "registry-cache.json")
    github = FakeGitHub(tmp_path / "github-cache.json")
    manager = PluginManager(
        plugin_dir,
        StateStore(plugin_dir / ".openrct-plugin-pm.json", plugin_dir),
        AppState(),
        registry,
        github,
    )
    return CompanionProtocolService(manager, mutations_enabled=True), registry, github


def test_install_update_and_remove_use_safe_manager_semantics(tmp_path: Path) -> None:
    service, _registry, github = _service(tmp_path)
    options = service.dispatch(
        "plugins.install_options",
        {"plugin_id": PLUGIN.id},
    )

    assert options["files"][0]["index"] == 1
    assert options["files"][0]["destination_name"] == "park-tools.js"
    assert isinstance(options["selection_token"], str)
    assert "private-download-url" not in json.dumps(options)

    installed = service.dispatch(
        "plugins.install",
        {
            "plugin_id": PLUGIN.id,
            "selection_token": options["selection_token"],
            "file_indices": [1],
        },
    )
    target = tmp_path / "plugin" / "park-tools.js"
    assert installed["status"] == "installed"
    assert target.read_bytes() == b"release 1"
    # Installation consumes the exact in-memory snapshot; it must not resolve
    # the repository/options again after the user selected a filename.
    assert github.repository_requests == 1
    with pytest.raises(ProtocolError) as consumed:
        service.dispatch(
            "plugins.install",
            {
                "plugin_id": PLUGIN.id,
                "selection_token": options["selection_token"],
                "file_indices": [1],
            },
        )
    assert consumed.value.code == "STALE_SELECTION"

    github.tag = "v1.1.0"
    github.content = b"release 2"
    updated = service.dispatch("plugins.update", {"plugin_id": PLUGIN.id})
    assert updated["results"][0]["status"] == "updated"
    assert target.read_bytes() == b"release 2"

    target.write_bytes(b"local edit")
    github.tag = "v1.2.0"
    github.content = b"release 3"
    update_after_edit = service.dispatch("plugins.update", {"plugin_id": PLUGIN.id})
    assert update_after_edit["results"][0]["status"] == "failed"
    assert target.read_bytes() == b"local edit"

    removed = service.dispatch("plugins.remove", {"plugin_id": PLUGIN.id})
    assert removed["status"] == "removed"
    assert removed["preserved_files"] == ["park-tools.js"]
    assert target.read_bytes() == b"local edit"


def test_install_selection_is_checked_and_unknown_force_is_rejected(tmp_path: Path) -> None:
    service, _registry, _github = _service(tmp_path)
    options = service.dispatch(
        "plugins.install_options",
        {"plugin_id": PLUGIN.id},
    )

    with pytest.raises(ProtocolError) as stale:
        service.dispatch(
            "plugins.install",
            {
                "plugin_id": PLUGIN.id,
                "selection_token": options["selection_token"],
                "file_indices": [2],
            },
        )
    assert stale.value.code == "STALE_SELECTION"

    with pytest.raises(ProtocolError) as force:
        service.dispatch("plugins.update", {"plugin_id": PLUGIN.id, "force": True})
    assert force.value.code == "BAD_REQUEST"


def test_cached_status_works_offline_but_catalog_reports_offline(tmp_path: Path) -> None:
    service, registry, _github = _service(tmp_path)
    registry.offline = True

    status = service.dispatch("manager.status", {})
    assert status["protocol"] == "1.0.0"

    with pytest.raises(NetworkError, match="offline"):
        service.dispatch("plugins.catalog", {})
