from __future__ import annotations

from pathlib import Path

import pytest

import openrct_plugin_pm.autostart as autostart
from openrct_plugin_pm.errors import PluginManagerError


def test_linux_autostart_enable_is_deduplicated_and_disable_is_scoped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_home = tmp_path / "xdg"
    monkeypatch.setattr(autostart.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(autostart.sys, "argv", ["/usr/bin/openrct-plugin-manager"])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    plugin_dir = tmp_path / "game profile" / "plugin"

    first = autostart.enable_autostart(
        port=39771,
        plugin_dir=plugin_dir,
        allow_mutations=False,
    )
    path = config_home / "autostart" / "OpenRCT-Plugin-Manager.desktop"
    original = path.read_text(encoding="utf-8")
    second = autostart.enable_autostart(
        port=39771,
        plugin_dir=plugin_dir,
        allow_mutations=False,
    )

    assert first.enabled and second.enabled
    assert not first.mutations_enabled
    assert path.read_text(encoding="utf-8") == original
    assert original.count("OpenRCT-Plugin-Manager managed autostart") == 1
    assert f'"{plugin_dir.resolve()}"' in original
    assert "--from-autostart" in original

    disabled = autostart.disable_autostart()

    assert not disabled.enabled
    assert not path.exists()


def test_linux_autostart_refuses_unmanaged_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_home = tmp_path / "xdg"
    path = config_home / "autostart" / "OpenRCT-Plugin-Manager.desktop"
    path.parent.mkdir(parents=True)
    path.write_text("[Desktop Entry]\nName=User entry\n", encoding="utf-8")
    monkeypatch.setattr(autostart.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    with pytest.raises(PluginManagerError, match="unmanaged"):
        autostart.enable_autostart(port=39771, plugin_dir=tmp_path / "plugin")
    with pytest.raises(PluginManagerError, match="unmanaged"):
        autostart.disable_autostart()

    assert "User entry" in path.read_text(encoding="utf-8")


def test_autostart_rejects_invalid_port(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Port"):
        autostart.enable_autostart(port=0, plugin_dir=tmp_path / "plugin")
