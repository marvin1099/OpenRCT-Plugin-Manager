"""Default ignore-list loading and plugin-name normalization."""

from __future__ import annotations

import json
from importlib.resources import files


def load_default_ignore_names() -> tuple[str, ...]:
    """Load the curated ignore list bundled with the package."""
    data_file = files("openrct_plugin_pm").joinpath("data", "ignore.json")
    try:
        value = json.loads(data_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not load bundled plugin ignore list: {exc}") from exc
    if not isinstance(value, list) or any(
        not isinstance(name, str) or not name.strip() for name in value
    ):
        raise RuntimeError("The bundled plugin ignore list must be a JSON array of names.")

    result: dict[str, str] = {}
    for name in value:
        result.setdefault(normalize_plugin_name(name), name.strip())
    return tuple(result.values())


def normalize_plugin_name(name: str) -> str:
    """Return a case-insensitive key for an exact plugin name."""
    return name.strip().casefold()
