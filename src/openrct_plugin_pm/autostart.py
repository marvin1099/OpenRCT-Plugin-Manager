"""User-scoped login autostart registration for the foreground serve helper."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from .errors import PluginManagerError
from .storage import atomic_write

_LINUX_FILENAME = "OpenRCT-Plugin-Manager.desktop"
_MAC_LABEL = "org.openrct.plugin-manager"
_MAC_FILENAME = f"{_MAC_LABEL}.plist"
_WINDOWS_REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_WINDOWS_VALUE_NAME = "OpenRCTPluginManager"
_MARKER = "OpenRCT-Plugin-Manager managed autostart"


@dataclass(frozen=True, slots=True)
class AutostartStatus:
    enabled: bool
    mutations_enabled: bool
    location: str


def enable_autostart(
    *,
    port: int,
    plugin_dir: Path,
    allow_mutations: bool = False,
    state_file: Path | None = None,
    cache_file: Path | None = None,
    timeout_seconds: float = 20.0,
) -> AutostartStatus:
    """Create or safely replace this helper's one user-level login entry."""
    if not 1 <= port <= 65535:
        raise ValueError("Port must be an integer from 1 through 65535.")
    arguments = _serve_arguments(
        port=port,
        plugin_dir=plugin_dir,
        allow_mutations=allow_mutations,
        state_file=state_file,
        cache_file=cache_file,
        timeout_seconds=timeout_seconds,
    )
    if sys.platform == "win32":
        _enable_windows(arguments)
    elif sys.platform == "darwin":
        _enable_macos(arguments)
    else:
        _enable_linux(arguments)
    return autostart_status()


def disable_autostart() -> AutostartStatus:
    """Remove only a registration carrying this helper's ownership marker."""
    if sys.platform == "win32":
        _disable_windows()
    elif sys.platform == "darwin":
        _disable_macos()
    else:
        _disable_linux()
    return autostart_status()


def autostart_status() -> AutostartStatus:
    """Return whether the manager's own user login entry is registered."""
    if sys.platform == "win32":
        command = _windows_command()
        return AutostartStatus(
            enabled=bool(command and "--from-autostart" in command),
            mutations_enabled=bool(command and "--allow-mutations" in command),
            location=f"HKCU\\{_WINDOWS_REGISTRY_KEY}\\{_WINDOWS_VALUE_NAME}",
        )
    if sys.platform == "darwin":
        path = _macos_path()
        try:
            data = plistlib.loads(path.read_bytes())
        except (FileNotFoundError, OSError, plistlib.InvalidFileException, ValueError):
            data = {}
        owned = isinstance(data, dict) and data.get("OpenRCTPluginManagerManaged") is True
        args = data.get("ProgramArguments", []) if owned else []
        return AutostartStatus(
            enabled=owned,
            mutations_enabled=isinstance(args, list) and "--allow-mutations" in args,
            location=str(path),
        )
    path = _linux_path()
    try:
        contents = path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        contents = ""
    owned = _MARKER in contents
    return AutostartStatus(
        enabled=owned,
        mutations_enabled=owned and "--allow-mutations" in contents,
        location=str(path),
    )


def _serve_arguments(
    *,
    port: int,
    plugin_dir: Path,
    allow_mutations: bool,
    state_file: Path | None,
    cache_file: Path | None,
    timeout_seconds: float,
) -> list[str]:
    arguments = [
        *_launch_prefix(),
        "serve",
        "--from-autostart",
        "--port",
        str(port),
        "--plugin-dir",
        str(plugin_dir.expanduser().resolve()),
        "--timeout",
        str(timeout_seconds),
    ]
    if state_file is not None:
        arguments.extend(["--state-file", str(state_file.expanduser().resolve())])
    if cache_file is not None:
        arguments.extend(["--cache-file", str(cache_file.expanduser().resolve())])
    if allow_mutations:
        arguments.append("--allow-mutations")
    return arguments


def _launch_prefix() -> list[str]:
    invoked_as = sys.argv[0]
    found = shutil.which(invoked_as)
    script = Path(found or invoked_as).expanduser().resolve()
    if script.name == "__main__.py" or script.suffix == ".py":
        return [sys.executable, "-m", "openrct_plugin_pm"]
    if script.suffix.casefold() in {".pyz", ".zip"}:
        return [sys.executable, str(script)]
    return [str(script)]


def _linux_path() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    return config_home / "autostart" / _LINUX_FILENAME


def _macos_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / _MAC_FILENAME


def _enable_linux(arguments: list[str]) -> None:
    path = _linux_path()
    _refuse_foreign_file(path, _MARKER)
    lines = [
        "[Desktop Entry]",
        f"# {_MARKER}",
        "Type=Application",
        "Name=OpenRCT2 Plugin Manager helper",
        "Comment=Local helper for the OpenRCT2 Plugin Companion",
        f"Exec={_desktop_exec(arguments)}",
        "Terminal=false",
        "X-GNOME-Autostart-enabled=true",
        "",
    ]
    atomic_write(path, "\n".join(lines).encode("utf-8"))
    os.chmod(path, 0o644)


def _disable_linux() -> None:
    path = _linux_path()
    if not path.exists():
        return
    _refuse_foreign_file(path, _MARKER)
    path.unlink()


def _enable_macos(arguments: list[str]) -> None:
    path = _macos_path()
    if path.exists():
        try:
            existing = plistlib.loads(path.read_bytes())
        except (OSError, plistlib.InvalidFileException, ValueError) as exc:
            raise PluginManagerError(
                f"Refusing to overwrite an unrecognized login item at {path}."
            ) from exc
        if (
            not isinstance(existing, dict)
            or existing.get("OpenRCTPluginManagerManaged") is not True
        ):
            raise PluginManagerError(f"Refusing to overwrite an unmanaged login item at {path}.")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": _MAC_LABEL,
        "ProgramArguments": arguments,
        "RunAtLoad": True,
        "KeepAlive": False,
        "OpenRCTPluginManagerManaged": True,
    }
    atomic_write(path, plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True))


def _disable_macos() -> None:
    path = _macos_path()
    if not path.exists():
        return
    try:
        existing = plistlib.loads(path.read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        raise PluginManagerError(
            f"Refusing to remove an unrecognized login item at {path}."
        ) from exc
    if not isinstance(existing, dict) or existing.get("OpenRCTPluginManagerManaged") is not True:
        raise PluginManagerError(f"Refusing to remove an unmanaged login item at {path}.")
    path.unlink()


def _enable_windows(arguments: list[str]) -> None:
    winreg = _winreg()
    command = subprocess.list2cmdline(arguments)
    existing = _windows_command()
    if existing is not None and "--from-autostart" not in existing:
        raise PluginManagerError("Refusing to overwrite an unmanaged Windows login entry.")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _WINDOWS_REGISTRY_KEY) as key:
        winreg.SetValueEx(key, _WINDOWS_VALUE_NAME, 0, winreg.REG_SZ, command)


def _disable_windows() -> None:
    winreg = _winreg()
    existing = _windows_command()
    if existing is None:
        return
    if "--from-autostart" not in existing:
        raise PluginManagerError("Refusing to remove an unmanaged Windows login entry.")
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        _WINDOWS_REGISTRY_KEY,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.DeleteValue(key, _WINDOWS_VALUE_NAME)


def _windows_command() -> str | None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _WINDOWS_REGISTRY_KEY,
            0,
            winreg.KEY_QUERY_VALUE,
        ) as key:
            value, _value_type = winreg.QueryValueEx(key, _WINDOWS_VALUE_NAME)
    except FileNotFoundError:
        return None
    return value if isinstance(value, str) else None


def _refuse_foreign_file(path: Path, marker: str) -> None:
    if not path.exists():
        return
    try:
        contents = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginManagerError(
            f"Refusing to overwrite an unreadable login entry at {path}."
        ) from exc
    if marker not in contents:
        raise PluginManagerError(f"Refusing to overwrite an unmanaged login entry at {path}.")


def _desktop_exec(arguments: list[str]) -> str:
    return " ".join(_desktop_quote(argument) for argument in arguments)


def _desktop_quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    )
    return f'"{escaped}"'


def _winreg() -> Any:
    return import_module("winreg")
