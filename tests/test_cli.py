from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from openrct_plugin_pm.cli import _choose_plugin, build_parser, main
from openrct_plugin_pm.errors import AmbiguousPluginError
from openrct_plugin_pm.github import GitHubClient
from openrct_plugin_pm.http_client import HttpClient
from openrct_plugin_pm.manager import PluginManager
from openrct_plugin_pm.models import Installation, Plugin, RemoteFile, Repository
from openrct_plugin_pm.registry import PluginRegistry
from openrct_plugin_pm.storage import JsonCache, StateStore


class InteractiveInput(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_interactive_ambiguity_prompts_and_returns_selected_plugin(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugins = [
        Plugin("id-a", "Park Tools", author="Author A"),
        Plugin("id-b", "Park Tools", author="Author B"),
    ]
    monkeypatch.setattr("sys.stdin", InteractiveInput("2\n"))

    selected = _choose_plugin("Park", plugins)

    assert selected == plugins[1]
    assert "Multiple plugins match" in capsys.readouterr().out


def test_noninteractive_ambiguity_reports_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins = [Plugin("id-a", "Park Tools"), Plugin("id-b", "Park Tools")]
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    with pytest.raises(AmbiguousPluginError, match="id-a"):
        _choose_plugin("Park", plugins)


def test_common_options_can_follow_the_subcommand(tmp_path: Path) -> None:
    args = build_parser().parse_args(
        ["installed", "--plugin-dir", str(tmp_path), "--state-file", str(tmp_path / "state.json")]
    )

    assert args.plugin_dir == tmp_path
    assert args.state_file == tmp_path / "state.json"
    before_command = build_parser().parse_args(
        ["--plugin-dir", str(tmp_path), "--json", "installed"]
    )
    assert before_command.plugin_dir == tmp_path
    assert before_command.json is True


def test_ignore_and_include_ignored_cli_options_are_available() -> None:
    search_args = build_parser().parse_args(["search", "library", "--include-ignored"])
    catalog_args = build_parser().parse_args(["catalog", "--include-ignored"])
    ignore_args = build_parser().parse_args(["ignore", "remove", "OliUI"])

    assert search_args.include_ignored is True
    assert catalog_args.include_ignored is True
    assert (ignore_args.action, ignore_args.name) == ("remove", "OliUI")


def test_serve_and_autostart_options_select_profile_and_mutation_policy(
    tmp_path: Path,
) -> None:
    serve_args = build_parser().parse_args(
        [
            "serve",
            "--plugin-dir",
            str(tmp_path),
            "--port",
            "39772",
            "--allow-mutations",
        ]
    )
    assert serve_args.plugin_dir == tmp_path
    assert serve_args.port == 39772
    assert serve_args.allow_mutations is True

    autostart_args = build_parser().parse_args(
        ["autostart", "enable", "--plugin-dir", str(tmp_path), "--port", "39773"]
    )
    assert autostart_args.autostart_command == "enable"
    assert autostart_args.plugin_dir == tmp_path
    assert autostart_args.port == 39773
    assert autostart_args.allow_mutations is False


def test_serve_cli_starts_foreground_helper_with_read_only_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: dict[str, Any] = {}

    def fake_serve(manager: PluginManager, *, port: int, allow_mutations: bool) -> None:
        called["manager"] = manager
        called["port"] = port
        called["allow_mutations"] = allow_mutations

    monkeypatch.setattr("openrct_plugin_pm.cli.serve", fake_serve)

    assert main(["serve", "--plugin-dir", str(tmp_path), "--port", "39774"]) == 0
    assert called["port"] == 39774
    assert called["allow_mutations"] is False
    assert isinstance(called["manager"], PluginManager)


class EmptyHttpClient(HttpClient):
    def get_json(self, url: str) -> Any:
        raise AssertionError(f"Unexpected HTTP request: {url}")

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        raise AssertionError(f"Unexpected download: {url}")


class OfflineRegistry(PluginRegistry):
    def __init__(self, cache_path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(cache_path))
        self.plugin = Plugin("example-id", "Example Plugin", author="Plugin Author")

    def list_plugins(self, *, force: bool = False) -> list[Plugin]:
        return [self.plugin]

    def get_details(self, plugin_id: str, *, force: bool = False) -> dict[str, Any]:
        return {"url": "https://github.com/example/plugin"}


class OfflineGitHub(GitHubClient):
    def __init__(self, cache_path: Path) -> None:
        super().__init__(EmptyHttpClient(), JsonCache(cache_path))
        self.release_file = RemoteFile(
            "dist/plugin.js",
            "https://example.test/plugin.js",
            is_release=True,
            expected_sha256=hashlib.sha256(b"release build").hexdigest(),
            release_tag="v1.0.0",
        )
        self.repository_file = RemoteFile(
            "rollup.config.js",
            "https://example.test/rollup.config.js",
        )

    def get_repository(self, github_url: str, *, force: bool = False) -> Repository:
        return Repository("example", "plugin", "main", github_url)

    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        files = [self.release_file]
        if include_repository:
            files.append(self.repository_file)
        return files

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        body = b"release build" if remote_file.is_release else b"repository source"
        destination.write_bytes(body)
        return len(body)


def _install_offline_manager_factory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def create(
        _cls: type[PluginManager],
        *,
        plugin_dir: Path | None = None,
        state_file: Path | None = None,
        cache_file: Path | None = None,
        timeout_seconds: float = 20.0,
    ) -> PluginManager:
        del cache_file, timeout_seconds
        assert plugin_dir is not None
        state_path = state_file or plugin_dir / ".openrct-plugin-pm.json"
        state_store = StateStore(state_path, plugin_dir)
        return PluginManager(
            plugin_dir,
            state_store,
            state_store.load(),
            OfflineRegistry(tmp_path / "registry-cache.json"),
            OfflineGitHub(tmp_path / "github-cache.json"),
        )

    monkeypatch.setattr(PluginManager, "create", classmethod(create))


def test_cli_preview_install_update_and_remove_round_trip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_offline_manager_factory(monkeypatch, tmp_path)
    plugin_dir = tmp_path / "plugins"
    state_file = tmp_path / "state.json"
    shared_options = ["--plugin-dir", str(plugin_dir), "--state-file", str(state_file)]

    assert (
        main(
            [
                "install",
                "example-id",
                "--all",
                "--include-repository",
                "--dry-run",
                "--json",
                *shared_options,
            ]
        )
        == 0
    )
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "preview"
    assert [item["source_path"] for item in preview["files"]] == [
        "dist/plugin.js",
        "rollup.config.js",
    ]
    assert preview["files"][0]["release_tag"] == "v1.0.0"
    assert preview["files"][0]["expected_sha256"] == hashlib.sha256(b"release build").hexdigest()
    assert not plugin_dir.exists()

    assert (
        main(
            [
                "install",
                "example-id",
                "--all",
                "--json",
                *shared_options,
            ]
        )
        == 0
    )
    installed = json.loads(capsys.readouterr().out)
    assert installed["status"] == "installed"
    assert [item["source_path"] for item in installed["installation"]["files"]] == [
        "dist/plugin.js"
    ]
    assert installed["installation"]["files"][0]["release_tag"] == "v1.0.0"
    assert (plugin_dir / "plugin.js").read_bytes() == b"release build"
    assert not (plugin_dir / "rollup.config.js").exists()

    assert main(["installed", "--json", *shared_options]) == 0
    installed_list = json.loads(capsys.readouterr().out)
    assert installed_list["installations"][0]["plugin_id"] == "example-id"

    assert main(["update", "Example", "--json", *shared_options]) == 0
    update_result = json.loads(capsys.readouterr().out)
    assert update_result["results"][0]["message"] == "Example Plugin: already current"

    assert main(["remove", "Plugin", "--json", *shared_options]) == 0
    removal = json.loads(capsys.readouterr().out)
    assert removal["status"] == "removed"
    assert not (plugin_dir / "plugin.js").exists()


def test_install_cancellation_returns_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CandidateManager:
        plugin_dir = tmp_path / "plugins"

        def find_install_candidates(
            self,
            selector: str,
            *,
            force: bool = False,
        ) -> list[Plugin]:
            return [Plugin("id-a", "Park Tools"), Plugin("id-b", "Park Tools")]

    monkeypatch.setattr(
        PluginManager,
        "create",
        classmethod(lambda _cls, **_kwargs: CandidateManager()),
    )
    monkeypatch.setattr("sys.stdin", InteractiveInput("0\n"))

    assert main(["install", "Park", "--all"]) == 2


def test_remove_prompts_for_ambiguous_title_and_uses_selected_id(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class AmbiguousManager:
        plugin_dir = Path("plugins")
        selected: list[str] = []

        def remove(self, selector: str) -> tuple[Installation, list[str]]:
            self.selected.append(selector)
            if selector == "Park":
                raise AmbiguousPluginError(
                    selector,
                    [Plugin("id-a", "Park Pauser"), Plugin("id-b", "Park Pacer")],
                )
            return (
                Installation(
                    plugin_id="id-b",
                    name="Park Pacer",
                    author="",
                    github_url="https://github.com/author/repo",
                    installed_at=1,
                    remote_updated_at=None,
                    files=(),
                ),
                [],
            )

    manager = AmbiguousManager()
    monkeypatch.setattr(
        PluginManager,
        "create",
        classmethod(lambda _cls, **_kwargs: manager),
    )
    monkeypatch.setattr("sys.stdin", InteractiveInput("2\n"))

    assert main(["remove", "Park"]) == 0
    assert manager.selected == ["Park", "id-b"]
    assert "Removed Park Pacer" in capsys.readouterr().out


def test_doctor_reports_file_health_without_modifying_plugin_state(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "changed.js").write_bytes(b"modified content")
    (plugin_dir / "unverified.js").write_bytes(b"no recorded hash")
    (plugin_dir / "unmanaged.js").write_bytes(b"not in the manifest")
    state_file = tmp_path / "state.json"
    state = {
        "schema_version": 2,
        "installations": {
            "plugin-a": {
                "plugin_id": "plugin-a",
                "name": "Example",
                "author": "",
                "github_url": "https://github.com/example/plugin",
                "installed_at": 1,
                "remote_updated_at": None,
                "files": [
                    {
                        "source_path": "changed.js",
                        "destination_name": "changed.js",
                        "is_release": True,
                        "sha256": hashlib.sha256(b"original content").hexdigest(),
                    },
                    {
                        "source_path": "unverified.js",
                        "destination_name": "unverified.js",
                        "is_release": True,
                        "sha256": None,
                    },
                    {
                        "source_path": "missing.js",
                        "destination_name": "missing.js",
                        "is_release": True,
                        "sha256": hashlib.sha256(b"missing content").hexdigest(),
                    },
                ],
            }
        },
        "unresolved_legacy": [{"name": "Legacy plugin", "migration_status": "unmatched"}],
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    original_state = state_file.read_bytes()

    result = main(
        [
            "doctor",
            "--plugin-dir",
            str(plugin_dir),
            "--state-file",
            str(state_file),
            "--json",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert result == 1
    assert report["healthy"] is False
    assert {item["file"]: item["status"] for item in report["files"]} == {
        "changed.js": "modified",
        "unverified.js": "unverified",
        "missing.js": "missing",
    }
    assert report["unmanaged_js_files"] == ["unmanaged.js"]
    assert report["unresolved_legacy"][0]["name"] == "Legacy plugin"
    assert state_file.read_bytes() == original_state


def test_doctor_does_not_fail_when_manifest_has_no_hash(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "legacy.js").write_bytes(b"existing plugin")
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "installations": {
                    "plugin-a": {
                        "plugin_id": "plugin-a",
                        "name": "Example",
                        "files": [
                            {
                                "source_path": "legacy.js",
                                "destination_name": "legacy.js",
                                "sha256": None,
                            }
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    result = main(
        [
            "doctor",
            "--plugin-dir",
            str(plugin_dir),
            "--state-file",
            str(state_file),
            "--json",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert result == 0
    assert report["healthy"] is True
    assert report["files"][0]["status"] == "unverified"


def test_doctor_reports_plugin_directory_path_that_is_a_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.write_text("not a directory", encoding="utf-8")

    result = main(
        [
            "doctor",
            "--plugin-dir",
            str(plugin_dir),
            "--state-file",
            str(tmp_path / "state.json"),
            "--json",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert result == 1
    assert report["plugin_directory_exists"] is True
    assert report["plugin_directory_is_directory"] is False
    assert report["healthy"] is False
