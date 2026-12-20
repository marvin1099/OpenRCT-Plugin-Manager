from __future__ import annotations

import json
from pathlib import Path

import pytest

from openrct_plugin_pm.errors import PluginDirectoryAmbiguousError
from openrct_plugin_pm.models import AppState, Installation, InstalledFile
from openrct_plugin_pm.storage import JsonCache, StateStore, default_plugin_directory


def test_default_plugin_directory_uses_xdg_path_when_it_does_not_exist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openrct_plugin_pm.storage as storage

    config_home = tmp_path / "xdg-config"
    monkeypatch.setattr(storage.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("OPENRCT2_PLUGIN_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    plugin_dir = default_plugin_directory()

    assert plugin_dir == config_home / "OpenRCT2" / "plugin"
    assert not plugin_dir.exists()


def test_default_plugin_directory_ignores_relative_xdg_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openrct_plugin_pm.storage as storage

    monkeypatch.setattr(storage.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("OPENRCT2_PLUGIN_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-config")

    assert default_plugin_directory() == tmp_path / ".config" / "OpenRCT2" / "plugin"


def test_openrct2_plugin_directory_environment_override_takes_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_directory = tmp_path / "custom" / "plugin"
    monkeypatch.setenv("OPENRCT2_PLUGIN_DIR", str(custom_directory))

    assert default_plugin_directory() == custom_directory


def test_default_plugin_directory_discovers_flatpak_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openrct_plugin_pm.storage as storage

    home = tmp_path / "home"
    flatpak_user_dir = home / ".var" / "app" / "io.openrct2.OpenRCT2" / "config" / "OpenRCT2"
    flatpak_user_dir.mkdir(parents=True)
    (flatpak_user_dir / "config.ini").write_text("[general]\n", encoding="utf-8")
    monkeypatch.setattr(storage.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("OPENRCT2_PLUGIN_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    assert default_plugin_directory() == flatpak_user_dir / "plugin"


def test_default_plugin_directory_requires_override_for_multiple_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openrct_plugin_pm.storage as storage

    home = tmp_path / "home"
    native = home / ".config" / "OpenRCT2"
    flatpak = home / ".var" / "app" / "io.openrct2.OpenRCT2" / "config" / "OpenRCT2"
    native.mkdir(parents=True)
    flatpak.mkdir(parents=True)
    (native / "config.ini").write_text("[general]\n", encoding="utf-8")
    (flatpak / "config.ini").write_text("[general]\n", encoding="utf-8")
    monkeypatch.setattr(storage.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("OPENRCT2_PLUGIN_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    with pytest.raises(PluginDirectoryAmbiguousError, match="--plugin-dir"):
        default_plugin_directory()


def test_custom_xdg_path_is_discovered_before_native_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openrct_plugin_pm.storage as storage

    home = tmp_path / "home"
    custom_config = tmp_path / "custom-xdg"
    openrct_user_dir = custom_config / "OpenRCT2"
    openrct_user_dir.mkdir(parents=True)
    (openrct_user_dir / "config.ini").write_text("[general]\n", encoding="utf-8")
    native_user_dir = home / ".config" / "OpenRCT2"
    native_user_dir.mkdir(parents=True)
    (native_user_dir / "config.ini").write_text("[general]\n", encoding="utf-8")
    monkeypatch.setattr(storage.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("OPENRCT2_PLUGIN_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(custom_config))

    assert default_plugin_directory() == openrct_user_dir / "plugin"


def test_manifest_round_trips_release_tag(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    state_store = StateStore(tmp_path / "state.json", plugin_dir)
    state = AppState(
        installations={
            "plugin-a": Installation(
                plugin_id="plugin-a",
                name="Example",
                author="",
                github_url="https://github.com/example/plugin",
                installed_at=1,
                remote_updated_at=None,
                files=(
                    InstalledFile(
                        source_path="plugin.js",
                        destination_name="plugin.js",
                        is_release=True,
                        sha256="a" * 64,
                        release_tag="v1.2.3",
                        provider_sha256="b" * 64,
                    ),
                ),
            )
        },
        ignored_plugins_added=["Local Preview"],
        ignored_plugins_removed=["OliUI"],
    )

    state_store.save(state)

    loaded = state_store.load()
    assert loaded.installations["plugin-a"].files[0].release_tag == "v1.2.3"
    assert loaded.installations["plugin-a"].files[0].provider_sha256 == "b" * 64
    assert loaded.ignored_plugins_added == ["Local Preview"]
    assert loaded.ignored_plugins_removed == ["OliUI"]
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["schema_version"] == 3


def test_v2_state_migrates_with_empty_ignore_overrides(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps({"schema_version": 2, "installations": {}, "unresolved_legacy": []}),
        encoding="utf-8",
    )

    state = StateStore(state_path, tmp_path / "plugins").load()

    assert state.ignored_plugins_added == []
    assert state.ignored_plugins_removed == []


def test_legacy_migration_keeps_ambiguous_names_unresolved(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "same.js").write_text("legacy plugin", encoding="utf-8")
    legacy_path = tmp_path / "orct-pldl.json"
    legacy_path.write_text(
        json.dumps(
            {
                "online_plugins": [
                    {"name": "Unique", "url_identifier": "one", "author": "Author"},
                    {"name": "Duplicate", "url_identifier": "two"},
                    {"name": "Duplicate", "url_identifier": "three"},
                ],
                "local_plugins": [
                    {
                        "name": "Unique",
                        "last_updated": 123,
                        "download_time": 456,
                        "files": [{"path": "dist/same.js", "clean_name": "same.js"}],
                    },
                    {"name": "Duplicate", "files": []},
                    {"name": "Offline", "files": []},
                ],
            }
        ),
        encoding="utf-8",
    )
    store = StateStore(tmp_path / "new-state.json", plugin_dir, legacy_path)

    state = store.load()

    assert list(state.installations) == ["one"]
    assert state.installations["one"].files[0].sha256
    assert [item["migration_status"] for item in state.unresolved_legacy] == [
        "ambiguous",
        "unmatched",
    ]


def test_cache_uses_last_good_response_after_network_failure(tmp_path: Path) -> None:
    cache = JsonCache(tmp_path / "cache.json")
    calls = 0

    def success() -> dict[str, str]:
        nonlocal calls
        calls += 1
        return {"status": "ok"}

    assert cache.get_json("https://example.test", success, ttl_seconds=0) == {"status": "ok"}

    from openrct_plugin_pm.errors import NetworkError

    def network_failure() -> dict[str, str]:
        raise NetworkError("offline")

    assert cache.get_json(
        "https://example.test",
        network_failure,
        ttl_seconds=0,
    ) == {"status": "ok"}
    assert calls == 1
