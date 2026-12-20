from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from openrct_plugin_pm.errors import AmbiguousPluginError
from openrct_plugin_pm.http_client import HttpClient
from openrct_plugin_pm.ignore import load_default_ignore_names
from openrct_plugin_pm.registry import PluginRegistry
from openrct_plugin_pm.storage import JsonCache


class FakeHttpClient(HttpClient):
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.requested: list[str] = []

    def get_json(self, url: str) -> Any:
        self.requested.append(url)
        return self.responses[url]

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        raise AssertionError("This test does not download files")


@pytest.fixture
def registry(tmp_path: Path) -> tuple[PluginRegistry, FakeHttpClient]:
    url = "https://openrct2plugins.org/list/?sort=updated&p=1&results=100&json"
    response = {
        "info": {"pages": 1},
        "data": {
            "plugin-a": {
                "id": "plugin-a",
                "name": "Same title",
                "username": "Author One",
                "description": "First plugin",
                "tags": [{"tag": "park"}],
            },
            "plugin-b": {
                "id": "plugin-b",
                "name": "Same title",
                "username": "Author Two",
                "description": "Second plugin",
                "tags": [],
            },
            "plugin-c": {
                "id": "plugin-c",
                "name": "Same title extension",
                "username": "Author Three",
                "description": "Prefix match",
                "tags": [],
            },
            "plugin-d": {
                "id": "plugin-d",
                "name": "A title in the middle",
                "username": "Author Four",
                "description": "Substring match",
                "tags": [],
            },
        },
    }
    http = FakeHttpClient({url: response})
    return PluginRegistry(http, JsonCache(tmp_path / "cache.json")), http


def test_registry_ids_disambiguate_duplicate_titles(registry) -> None:
    client, _ = registry

    assert client.resolve("plugin-a").author == "Author One"
    with pytest.raises(AmbiguousPluginError, match="use a plugin ID"):
        client.resolve("Same title")


def test_search_matches_author_and_tag(registry) -> None:
    client, _ = registry

    assert [plugin.id for plugin in client.search("author park")] == ["plugin-a"]


def test_install_matching_uses_exact_then_prefix_then_substring(registry) -> None:
    client, _ = registry

    assert [plugin.id for plugin in client.find_matches("Same title")] == [
        "plugin-a",
        "plugin-b",
    ]
    assert [plugin.id for plugin in client.find_matches("same")] == [
        "plugin-a",
        "plugin-b",
        "plugin-c",
    ]
    assert [plugin.id for plugin in client.find_matches("title")] == [
        "plugin-a",
        "plugin-b",
        "plugin-c",
        "plugin-d",
    ]
    assert client.find_matches("not a plugin") == []


def test_index_request_uses_json_api_shape(registry) -> None:
    client, http = registry

    client.list_plugins()

    assert http.requested == ["https://openrct2plugins.org/list/?sort=updated&p=1&results=100&json"]


def test_bundled_ignore_data_matches_the_legacy_public_json() -> None:
    project_root = Path(__file__).resolve().parents[1]

    assert list(load_default_ignore_names()) == json.loads(
        (project_root / "ignore.json").read_text(encoding="utf-8")
    )
