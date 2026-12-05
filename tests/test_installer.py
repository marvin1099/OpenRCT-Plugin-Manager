from __future__ import annotations

import hashlib
import io
import os
import stat
import zipfile
from pathlib import Path

import pytest

from openrct_plugin_pm.errors import FileConflictError, PluginManagerError
from openrct_plugin_pm.installer import PluginInstaller
from openrct_plugin_pm.models import AppState, InstalledFile, Plugin, RemoteFile, Repository


class FakeDownloader:
    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        body = f"contents:{remote_file.source_path}".encode()
        destination.write_bytes(body)
        return len(body)


class FailingDownloader:
    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        if remote_file.source_path.endswith("second.js"):
            raise OSError("network failed")
        destination.write_bytes(b"staged")
        return len(b"staged")


class PrivateModeDownloader(FakeDownloader):
    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        size = super().download_to(remote_file, destination)
        destination.chmod(0o600)
        return size


class ArchiveDownloader:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        del remote_file
        destination.write_bytes(self.content)
        return len(self.content)


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_install_uses_stable_ids_and_blocks_cross_plugin_filename_collision(
    tmp_path: Path,
) -> None:
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, FakeDownloader())
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    first = Plugin("first-id", "Same title", author="Author A")
    second = Plugin("second-id", "Same title", author="Author B")
    first_file = RemoteFile("dist/index.js", "https://example.test/first")
    second_file = RemoteFile("build/index.js", "https://example.test/second")
    state = AppState()

    installed = installer.install(first, repository, [first_file], state)
    state.installations[first.id] = installed

    with pytest.raises(FileConflictError, match="already managed"):
        installer.install(second, repository, [second_file], state)

    assert (plugin_dir / "index.js").read_bytes() == b"contents:dist/index.js"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_install_makes_plugin_script_readable(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, PrivateModeDownloader())
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    plugin = Plugin("stable-id", "A plugin")

    installer.install(
        plugin,
        repository,
        [RemoteFile("plugin.js", "https://example.test/plugin")],
        AppState(),
    )

    assert stat.S_IMODE((plugin_dir / "plugin.js").stat().st_mode) == 0o644


def test_remove_preserves_locally_modified_plugin_file(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, FakeDownloader())
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    plugin = Plugin("stable-id", "A plugin")
    remote_file = RemoteFile("index.js", "https://example.test/index")
    installed = installer.install(plugin, repository, [remote_file], AppState())
    (plugin_dir / "index.js").write_bytes(b"user edits")

    preserved = installer.remove(installed)

    assert preserved == ["index.js"]
    assert (plugin_dir / "index.js").read_bytes() == b"user edits"


def test_case_insensitive_filename_collisions_are_rejected(tmp_path: Path) -> None:
    installer = PluginInstaller(tmp_path / "plugins", FakeDownloader())
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    plugin = Plugin("stable-id", "A plugin")
    files = [
        RemoteFile("dist/plugin.js", "https://example.test/one"),
        RemoteFile("build/Plugin.js", "https://example.test/two"),
    ]

    with pytest.raises(FileConflictError, match="collide"):
        installer.install(plugin, repository, files, AppState())


def test_install_does_not_overwrite_unmanaged_files(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    target = plugin_dir / "plugin.js"
    target.write_bytes(b"user file")
    installer = PluginInstaller(plugin_dir, FakeDownloader())
    plugin = Plugin("stable-id", "A plugin")
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")

    with pytest.raises(FileConflictError, match="not managed"):
        installer.install(
            plugin,
            repository,
            [RemoteFile("dist/plugin.js", "https://example.test/plugin")],
            AppState(),
        )

    assert target.read_bytes() == b"user file"


def test_download_failure_leaves_no_partial_install(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, FailingDownloader())
    plugin = Plugin("stable-id", "A plugin")
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    files = [
        RemoteFile("first.js", "https://example.test/first"),
        RemoteFile("second.js", "https://example.test/second"),
    ]

    with pytest.raises(OSError, match="network failed"):
        installer.install(plugin, repository, files, AppState())

    assert list(plugin_dir.glob("*.js")) == []


def test_missing_provider_hash_does_not_block_install(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, FakeDownloader())
    plugin = Plugin("stable-id", "A plugin")
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    remote_file = RemoteFile(
        "plugin.js",
        "https://example.test/plugin.js",
        is_release=True,
        release_tag="v1.2.3",
    )

    installation = installer.install(plugin, repository, [remote_file], AppState())

    assert (plugin_dir / "plugin.js").exists()
    assert installation.files[0].release_tag == "v1.2.3"
    assert installation.files[0].sha256


def test_matching_provider_hash_is_accepted(tmp_path: Path) -> None:
    import hashlib

    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, FakeDownloader())
    plugin = Plugin("stable-id", "A plugin")
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    expected = hashlib.sha256(b"contents:plugin.js").hexdigest()
    remote_file = RemoteFile(
        "plugin.js",
        "https://example.test/plugin.js",
        is_release=True,
        expected_sha256=expected,
        release_tag="v1.2.3",
    )

    installation = installer.install(plugin, repository, [remote_file], AppState())

    assert installation.files[0].sha256 == expected
    assert installation.files[0].provider_sha256 == expected
    assert installation.files[0].release_tag == "v1.2.3"


def test_provided_provider_hash_mismatch_blocks_install(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, FakeDownloader())
    plugin = Plugin("stable-id", "A plugin")
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")
    remote_file = RemoteFile(
        "plugin.js",
        "https://example.test/plugin.js",
        is_release=True,
        expected_sha256="0" * 64,
    )

    with pytest.raises(PluginManagerError, match="SHA-256 checksum mismatch"):
        installer.install(plugin, repository, [remote_file], AppState())

    assert list(plugin_dir.glob("*.js")) == []


def test_install_extracts_only_javascript_from_release_zip(tmp_path: Path) -> None:
    archive = _zip_bytes(
        {
            "OpenRCT2-NameGenerator.js": b"plugin script",
            "README.txt": b"documentation",
            "docs/example.js.txt": b"not a JavaScript file",
        }
    )
    expected_archive_hash = hashlib.sha256(archive).hexdigest()
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, ArchiveDownloader(archive))
    plugin = Plugin("stable-id", "Name Generator")
    repository = Repository("owner", "repo", "main", "https://github.com/owner/repo")

    installation = installer.install(
        plugin,
        repository,
        [
            RemoteFile(
                "NameGenerator-v1.zip",
                "https://example.test/NameGenerator-v1.zip",
                is_release=True,
                expected_sha256=expected_archive_hash,
                release_tag="v1",
                is_archive=True,
            )
        ],
        AppState(),
    )

    installed_file = installation.files[0]
    assert (plugin_dir / "OpenRCT2-NameGenerator.js").read_bytes() == b"plugin script"
    assert installed_file.source_path == "NameGenerator-v1.zip"
    assert installed_file.archive_member_path == "OpenRCT2-NameGenerator.js"
    assert installed_file.provider_sha256 == expected_archive_hash
    assert installed_file.release_tag == "v1"
    assert InstalledFile.from_dict(installed_file.to_dict()) == installed_file
    assert not (plugin_dir / "README.txt").exists()


def test_install_rejects_unsafe_zip_member_paths(tmp_path: Path) -> None:
    archive = _zip_bytes({"../outside.js": b"unsafe"})
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, ArchiveDownloader(archive))

    with pytest.raises(PluginManagerError, match="unsafe path"):
        installer.install(
            Plugin("stable-id", "A plugin"),
            Repository("owner", "repo", "main", "https://github.com/owner/repo"),
            [
                RemoteFile(
                    "plugin.zip",
                    "https://example.test/plugin.zip",
                    is_release=True,
                    is_archive=True,
                )
            ],
            AppState(),
        )

    assert not (tmp_path / "outside.js").exists()
    assert list(plugin_dir.glob("*.js")) == []


def test_install_rejects_symlink_entries_in_release_zip(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        symlink = zipfile.ZipInfo("plugin.js")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(symlink, "target.js")
    plugin_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugin_dir, ArchiveDownloader(buffer.getvalue()))

    with pytest.raises(PluginManagerError, match="symlink"):
        installer.install(
            Plugin("stable-id", "A plugin"),
            Repository("owner", "repo", "main", "https://github.com/owner/repo"),
            [
                RemoteFile(
                    "plugin.zip",
                    "https://example.test/plugin.zip",
                    is_release=True,
                    is_archive=True,
                )
            ],
            AppState(),
        )

    assert list(plugin_dir.glob("*.js")) == []


def test_install_rejects_duplicate_zip_member_filenames(tmp_path: Path) -> None:
    archive = _zip_bytes({"one/plugin.js": b"first", "two/plugin.js": b"second"})
    installer = PluginInstaller(tmp_path / "plugins", ArchiveDownloader(archive))

    with pytest.raises(FileConflictError, match="multiple JavaScript files"):
        installer.install(
            Plugin("stable-id", "A plugin"),
            Repository("owner", "repo", "main", "https://github.com/owner/repo"),
            [
                RemoteFile(
                    "plugin.zip",
                    "https://example.test/plugin.zip",
                    is_release=True,
                    is_archive=True,
                )
            ],
            AppState(),
        )


@pytest.mark.parametrize("destination", ["../outside.js", "CON.js", "bad?.js"])
def test_manifest_rejects_unsafe_destination_names(destination: str) -> None:
    with pytest.raises(ValueError):
        InstalledFile.from_dict({"source_path": "anything.js", "destination_name": destination})
