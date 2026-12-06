from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openrct_plugin_pm.errors import FileConflictError, PluginManagerError
from openrct_plugin_pm.github import GitHubClient
from openrct_plugin_pm.http_client import HttpClient
from openrct_plugin_pm.manager import (
    COMPANION_PLUGIN_ID,
    COMPANION_RELEASE_ASSET,
    COMPANION_REPOSITORY_URL,
    PluginManager,
)
from openrct_plugin_pm.models import AppState, RemoteFile, Repository
from openrct_plugin_pm.registry import PluginRegistry
from openrct_plugin_pm.storage import JsonCache, StateStore


class EmptyHttpClient(HttpClient):
    def get_json(self, url: str) -> Any:
        raise AssertionError(f"Unexpected HTTP request: {url}")

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        raise AssertionError(f"Unexpected download: {url}")


class CompanionGitHub(GitHubClient):
    def __init__(self, cache_path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(cache_path))
        self.tag = "v1.0.0"
        self.content = b"companion build"
        self.downloads = 0
        self.include_repository_values: list[bool] = []
        self.available = True

    def get_repository(self, github_url: str, *, force: bool = False) -> Repository:
        assert github_url == COMPANION_REPOSITORY_URL
        return Repository("marvin1099", "OpenRCT-Plugin-Companion", "main", github_url)

    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        self.include_repository_values.append(include_repository)
        if not self.available:
            return []
        return [
            RemoteFile(
                COMPANION_RELEASE_ASSET,
                "https://example.test/release.js",
                is_release=True,
                release_tag=self.tag,
            )
        ]

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        self.downloads += 1
        destination.write_bytes(self.content)
        return len(self.content)


def _manager(tmp_path: Path) -> tuple[PluginManager, CompanionGitHub]:
    plugin_dir = tmp_path / "plugin"
    store = StateStore(tmp_path / "state.json", plugin_dir)
    github = CompanionGitHub(tmp_path / "cache.json")
    manager = PluginManager(
        plugin_dir,
        store,
        AppState(),
        PluginRegistry(EmptyHttpClient(), JsonCache(tmp_path / "cache.json")),
        github,
    )
    return manager, github


def test_ensure_companion_installs_then_is_idempotent(tmp_path: Path) -> None:
    manager, github = _manager(tmp_path)

    installation, status = manager.ensure_companion()
    assert status == "installed"
    assert installation.plugin_id == COMPANION_PLUGIN_ID
    assert (manager.plugin_dir / COMPANION_RELEASE_ASSET).read_bytes() == github.content
    assert github.downloads == 1

    same_installation, status = manager.ensure_companion()

    assert status == "current"
    assert same_installation == installation
    assert github.downloads == 1
    assert github.include_repository_values == [False, False]


def test_ensure_companion_refuses_to_overwrite_unmanaged_file(tmp_path: Path) -> None:
    manager, _github = _manager(tmp_path)
    manager.plugin_dir.mkdir()
    unmanaged = manager.plugin_dir / COMPANION_RELEASE_ASSET
    unmanaged.write_bytes(b"locally installed plugin")

    with pytest.raises(FileConflictError, match="not managed"):
        manager.ensure_companion()

    assert unmanaged.read_bytes() == b"locally installed plugin"
    assert COMPANION_PLUGIN_ID not in manager.state.installations


def test_ensure_companion_preserves_a_locally_modified_managed_file(tmp_path: Path) -> None:
    manager, github = _manager(tmp_path)
    manager.ensure_companion()
    installed = manager.plugin_dir / COMPANION_RELEASE_ASSET
    installed.write_bytes(b"user edit")
    github.tag = "v1.0.1"
    github.content = b"new release"

    with pytest.raises(FileConflictError, match="modified"):
        manager.ensure_companion()

    assert installed.read_bytes() == b"user edit"
    assert manager.state.installations[COMPANION_PLUGIN_ID].files[0].release_tag == "v1.0.0"


def test_ensure_companion_reports_missing_release_asset(tmp_path: Path) -> None:
    manager, github = _manager(tmp_path)
    github.available = False

    with pytest.raises(PluginManagerError, match="does not contain"):
        manager.ensure_companion()

    assert not manager.plugin_dir.exists()
