from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from typing import Any

import pytest

from openrct_plugin_pm.errors import AmbiguousPluginError, PluginNotFoundError, StateError
from openrct_plugin_pm.github import GitHubClient
from openrct_plugin_pm.http_client import HttpClient
from openrct_plugin_pm.manager import PluginManager
from openrct_plugin_pm.models import (
    AppState,
    Installation,
    InstalledFile,
    Plugin,
    RemoteFile,
    Repository,
)
from openrct_plugin_pm.registry import PluginRegistry
from openrct_plugin_pm.storage import JsonCache, StateStore


class EmptyHttpClient(HttpClient):
    def get_json(self, url: str) -> Any:
        raise AssertionError(f"Unexpected HTTP request: {url}")

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        raise AssertionError(f"Unexpected download: {url}")


class DuplicateTitleRegistry(PluginRegistry):
    def __init__(self, plugins: list[Plugin], cache_path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(cache_path))
        self.plugins = plugins

    def list_plugins(self, *, force: bool = False) -> list[Plugin]:
        return self.plugins

    def get_details(self, plugin_id: str, *, force: bool = False) -> dict[str, Any]:
        return {"url": f"https://github.com/{plugin_id}/repo"}


class PerPluginGitHub(GitHubClient):
    def __init__(self, cache_path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(cache_path))

    def get_repository(self, github_url: str, *, force: bool = False) -> Repository:
        owner = github_url.rstrip("/").split("/")[-2]
        return Repository(owner, "repo", "main", github_url, updated_at=100)

    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        source = f"{repository.owner}.js"
        return [RemoteFile(source, f"https://example.test/{source}")]

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        body = f"updated:{remote_file.source_path}".encode()
        destination.write_bytes(body)
        return len(body)


class RenamedReleaseGitHub(PerPluginGitHub):
    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        return [
            RemoteFile(
                "soft-guest-cap-calculator-v2.0.3.js",
                "https://example.test/soft-guest-cap-calculator-v2.0.3.js",
                is_release=True,
                release_tag="v2.0.3",
            )
        ]


class ArchiveReleaseGitHub(PerPluginGitHub):
    def __init__(
        self,
        cache_path: Path,
        archive: bytes,
        asset_name: str = "plugin-v2.zip",
    ) -> None:
        super().__init__(cache_path)
        self.archive = archive
        self.asset_name = asset_name

    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        del repository, force, include_repository
        return [
            RemoteFile(
                self.asset_name,
                f"https://example.test/{self.asset_name}",
                is_release=True,
                release_tag="v2",
                is_archive=True,
            )
        ]

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        del remote_file
        destination.write_bytes(self.archive)
        return len(self.archive)


class FailingStateStore(StateStore):
    def save(self, state: AppState) -> None:
        raise StateError("test state write failure")


def _zip_bytes(name: str, content: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, content)
    return buffer.getvalue()


def test_ignore_list_filters_catalogue_but_keeps_id_escape_hatch(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugins = [
        Plugin("manager-id", "OpenRCT-Plugin-Manager"),
        Plugin("tool-id", "OliUI"),
        Plugin("normal-id", "Normal Plugin"),
    ]
    state_store = StateStore(tmp_path / "state.json", plugin_dir)
    manager = PluginManager(
        plugin_dir,
        state_store,
        AppState(),
        DuplicateTitleRegistry(plugins, tmp_path / "registry-cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )

    assert [plugin.id for plugin in manager.list_plugins()] == ["normal-id"]
    assert [plugin.id for plugin in manager.list_plugins(include_ignored=True)] == [
        "manager-id",
        "tool-id",
        "normal-id",
    ]
    assert manager.search("OliUI") == []
    assert [plugin.id for plugin in manager.search("OliUI", include_ignored=True)] == ["tool-id"]
    with pytest.raises(PluginNotFoundError, match="Use its registry ID"):
        manager.find_install_candidates("OliUI")
    assert [plugin.id for plugin in manager.find_install_candidates("tool-id")] == ["tool-id"]

    assert manager.remove_ignored_plugin("OliUI")
    assert [plugin.id for plugin in manager.search("OliUI")] == ["tool-id"]
    assert state_store.load().ignored_plugins_removed == ["OliUI"]
    assert manager.add_ignored_plugin("Local Preview")
    assert manager.is_ignored_plugin("local preview")
    assert state_store.load().ignored_plugins_added == ["Local Preview"]
    assert manager.remove_ignored_plugin("local preview")
    assert not manager.is_ignored_plugin("Local Preview")


def test_update_keeps_same_title_plugins_separate(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    plugins = [
        Plugin("plugin-a", "Same title", author="Author A"),
        Plugin("plugin-b", "Same title", author="Author B"),
    ]
    state = AppState()
    for plugin in plugins:
        filename = f"{plugin.id}.js"
        original = f"old:{plugin.id}".encode()
        (plugin_dir / filename).write_bytes(original)
        state.installations[plugin.id] = Installation(
            plugin_id=plugin.id,
            name=plugin.name,
            author=plugin.author,
            github_url=f"https://github.com/{plugin.id}/repo",
            installed_at=1,
            remote_updated_at=1,
            files=(
                InstalledFile(
                    source_path=filename,
                    destination_name=filename,
                    is_release=False,
                    sha256=hashlib.sha256(original).hexdigest(),
                ),
            ),
        )

    state_store = StateStore(tmp_path / "state.json", plugin_dir)
    manager = PluginManager(
        plugin_dir,
        state_store,
        state,
        DuplicateTitleRegistry(plugins, tmp_path / "registry-cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )

    results = manager.update()

    assert [message for _, message in results] == [
        "Same title: updated",
        "Same title: updated",
    ]
    assert (plugin_dir / "plugin-a.js").read_bytes() == b"updated:plugin-a.js"
    assert (plugin_dir / "plugin-b.js").read_bytes() == b"updated:plugin-b.js"
    assert set(state.installations) == {"plugin-a", "plugin-b"}


def test_update_follows_a_renamed_single_release_asset(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    old_destination = "openrct2_soft_guest_cap_calculator.js"
    old_content = b"previous release"
    (plugin_dir / old_destination).write_bytes(old_content)
    plugin = Plugin("plugin-a", "Soft Guest Cap Calculator")
    old_installation = Installation(
        plugin_id=plugin.id,
        name=plugin.name,
        author="Sadret",
        github_url="https://github.com/Sadret/openrct2-soft-guest-cap-calculator",
        installed_at=1,
        remote_updated_at=1,
        files=(
            InstalledFile(
                source_path="openrct2-soft-guest-cap-calculator-2.0.2.js",
                destination_name=old_destination,
                is_release=True,
                sha256=hashlib.sha256(old_content).hexdigest(),
                release_tag="v2.0.2",
            ),
        ),
    )
    state = AppState(installations={plugin.id: old_installation})
    manager = PluginManager(
        plugin_dir,
        StateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([plugin], tmp_path / "registry-cache.json"),
        RenamedReleaseGitHub(tmp_path / "github-cache.json"),
    )

    updated, message = manager.update(plugin.id)[0]

    new_destination = "soft-guest-cap-calculator-v2.0.3.js"
    assert updated is not None
    assert message == f"{plugin.name}: updated"
    assert not (plugin_dir / old_destination).exists()
    assert (plugin_dir / new_destination).read_bytes() == (
        b"updated:soft-guest-cap-calculator-v2.0.3.js"
    )
    assert updated.files[0].release_tag == "v2.0.3"


def test_update_tracks_and_replaces_files_from_a_renamed_release_archive(
    tmp_path: Path,
) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    old_content = b"old plugin"
    (plugin_dir / "plugin.js").write_bytes(old_content)
    plugin = Plugin("plugin-a", "Example")
    old_installation = Installation(
        plugin_id=plugin.id,
        name=plugin.name,
        author="",
        github_url="https://github.com/plugin-a/repo",
        installed_at=1,
        remote_updated_at=1,
        files=(
            InstalledFile(
                source_path="plugin-v1.zip",
                destination_name="plugin.js",
                is_release=True,
                sha256=hashlib.sha256(old_content).hexdigest(),
                release_tag="v1",
                archive_member_path="dist/plugin.js",
            ),
        ),
    )
    state = AppState(installations={plugin.id: old_installation})
    state_file = tmp_path / "state.json"
    manager = PluginManager(
        plugin_dir,
        StateStore(state_file, plugin_dir),
        state,
        DuplicateTitleRegistry([plugin], tmp_path / "registry-cache.json"),
        ArchiveReleaseGitHub(
            tmp_path / "github-cache.json",
            _zip_bytes("dist/plugin.js", b"new plugin"),
        ),
    )

    updated, message = manager.update(plugin.id)[0]

    assert updated is not None
    assert message == "Example: updated"
    assert (plugin_dir / "plugin.js").read_bytes() == b"new plugin"
    assert updated.files[0].source_path == "plugin-v2.zip"
    assert updated.files[0].archive_member_path == "dist/plugin.js"
    assert updated.files[0].release_tag == "v2"
    reloaded = StateStore(state_file, plugin_dir).load().installations[plugin.id]
    assert reloaded.files[0].archive_member_path == "dist/plugin.js"


def test_update_removes_files_dropped_from_a_release_archive(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    current_files = {
        "plugin.js": b"old plugin",
        "retired.js": b"retired plugin",
    }
    for name, content in current_files.items():
        (plugin_dir / name).write_bytes(content)
    plugin = Plugin("plugin-a", "Example")
    old_installation = Installation(
        plugin_id=plugin.id,
        name=plugin.name,
        author="",
        github_url="https://github.com/plugin-a/repo",
        installed_at=1,
        remote_updated_at=1,
        files=tuple(
            InstalledFile(
                source_path="plugin-bundle.zip",
                destination_name=name,
                is_release=True,
                sha256=hashlib.sha256(content).hexdigest(),
                release_tag="v1",
                archive_member_path=f"dist/{name}",
            )
            for name, content in current_files.items()
        ),
    )
    state = AppState(installations={plugin.id: old_installation})
    manager = PluginManager(
        plugin_dir,
        StateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([plugin], tmp_path / "registry-cache.json"),
        ArchiveReleaseGitHub(
            tmp_path / "github-cache.json",
            _zip_bytes("dist/plugin.js", b"new plugin"),
            asset_name="plugin-bundle.zip",
        ),
    )

    updated, message = manager.update(plugin.id)[0]

    assert updated is not None
    assert message == "Example: updated"
    assert (plugin_dir / "plugin.js").read_bytes() == b"new plugin"
    assert not (plugin_dir / "retired.js").exists()
    assert [item.destination_name for item in updated.files] == ["plugin.js"]


def test_explicit_install_resolves_matching_ambiguous_legacy_record(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin = Plugin("benchwarmer-id", "openrct2-benchwarmer")
    legacy_record = {
        "name": plugin.name,
        "files": [{"path": "benchwarmer.js", "clean_name": "benchwarmer.js", "release": True}],
        "migration_status": "ambiguous",
    }
    state = AppState(unresolved_legacy=[legacy_record])
    manager = PluginManager(
        plugin_dir,
        StateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([plugin], tmp_path / "registry-cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )
    repository = Repository("author", "repo", "main", "https://github.com/author/repo")

    manager.install(
        plugin,
        repository,
        [RemoteFile("benchwarmer.js", "https://example.test/benchwarmer.js", is_release=True)],
    )

    assert state.unresolved_legacy == []
    assert state.installations[plugin.id].files[0].destination_name == "benchwarmer.js"


def test_install_rolls_back_files_and_state_when_manifest_save_fails(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    state = AppState()
    manager = PluginManager(
        plugin_dir,
        FailingStateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([Plugin("plugin-a", "Example")], tmp_path / "cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )
    plugin = Plugin("plugin-a", "Example")
    repository = Repository("author", "repo", "main", "https://github.com/author/repo")
    remote_file = RemoteFile("dist/plugin-a.js", "https://example.test/plugin-a.js")

    with pytest.raises(StateError, match="test state write failure"):
        manager.install(plugin, repository, [remote_file])

    assert not (plugin_dir / "plugin-a.js").exists()
    assert state.installations == {}


def test_update_rolls_back_replaced_files_when_manifest_save_fails(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    original = b"installed version"
    (plugin_dir / "plugin-a.js").write_bytes(original)
    plugin = Plugin("plugin-a", "Example")
    installation = Installation(
        plugin_id=plugin.id,
        name=plugin.name,
        author="",
        github_url="https://github.com/plugin-a/repo",
        installed_at=1,
        remote_updated_at=1,
        files=(
            InstalledFile(
                source_path="plugin-a.js",
                destination_name="plugin-a.js",
                is_release=False,
                sha256=hashlib.sha256(original).hexdigest(),
            ),
        ),
    )
    state = AppState(installations={plugin.id: installation})
    manager = PluginManager(
        plugin_dir,
        FailingStateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([plugin], tmp_path / "cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )

    result, message = manager.update(plugin.id)[0]

    assert result is None
    assert "test state write failure" in message
    assert (plugin_dir / "plugin-a.js").read_bytes() == original
    assert state.installations[plugin.id] == installation


def test_remove_rolls_back_deleted_files_when_manifest_save_fails(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    original = b"installed version"
    (plugin_dir / "plugin-a.js").write_bytes(original)
    installation = Installation(
        plugin_id="plugin-a",
        name="Example",
        author="",
        github_url="https://github.com/plugin-a/repo",
        installed_at=1,
        remote_updated_at=1,
        files=(
            InstalledFile(
                source_path="plugin-a.js",
                destination_name="plugin-a.js",
                is_release=False,
                sha256=hashlib.sha256(original).hexdigest(),
            ),
        ),
    )
    state = AppState(installations={"plugin-a": installation})
    manager = PluginManager(
        plugin_dir,
        FailingStateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([], tmp_path / "cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )

    with pytest.raises(StateError, match="test state write failure"):
        manager.remove("plugin-a")

    assert (plugin_dir / "plugin-a.js").read_bytes() == original
    assert state.installations == {"plugin-a": installation}


@pytest.mark.parametrize("selector", ["Park Rat", "Inspector"])
def test_remove_resolves_prefix_and_substring_titles(
    tmp_path: Path,
    selector: str,
) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    installation = Installation(
        plugin_id="park-rating",
        name="Park Rating Inspector",
        author="",
        github_url="https://github.com/author/repo",
        installed_at=1,
        remote_updated_at=None,
        files=(),
    )
    state = AppState(installations={installation.plugin_id: installation})
    manager = PluginManager(
        plugin_dir,
        StateStore(tmp_path / "state.json", plugin_dir),
        state,
        DuplicateTitleRegistry([], tmp_path / "cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )

    removed, preserved = manager.remove(selector)

    assert removed == installation
    assert preserved == []
    assert state.installations == {}


def test_remove_rejects_ambiguous_title_prefix(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    installations = {
        plugin_id: Installation(
            plugin_id=plugin_id,
            name=name,
            author="",
            github_url="https://github.com/author/repo",
            installed_at=1,
            remote_updated_at=None,
            files=(),
        )
        for plugin_id, name in (
            ("park-pauser", "Park Pauser"),
            ("park-pacer", "Park Pacer"),
        )
    }
    manager = PluginManager(
        plugin_dir,
        StateStore(tmp_path / "state.json", plugin_dir),
        AppState(installations=installations),
        DuplicateTitleRegistry([], tmp_path / "cache.json"),
        PerPluginGitHub(tmp_path / "github-cache.json"),
    )

    with pytest.raises(AmbiguousPluginError, match="park-pauser"):
        manager.remove("Park P")
