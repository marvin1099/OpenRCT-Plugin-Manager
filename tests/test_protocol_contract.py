from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

PROTOCOL_VERSION = "1.0.0"
OPERATIONS = {
    "manager.status",
    "plugins.search",
    "plugins.catalog",
    "plugins.installed",
    "plugins.doctor",
    "plugins.install_options",
    "plugins.install",
    "plugins.update",
    "plugins.remove",
    "companion.ensure",
}
FIXTURES = Path(__file__).parent / "fixtures" / "protocol" / "v1.0.0"
SPEC = Path(__file__).parents[1] / "docs" / "protocol" / "v1.0.0.md"
SCHEMA = Path(__file__).parents[1] / "docs" / "protocol" / "v1.0.0.schema.json"


def _fixture(name: str) -> dict[str, Any]:
    value = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_protocol_spec_documents_frozen_version_and_security_gate() -> None:
    spec = SPEC.read_text(encoding="utf-8")

    assert "serve protocol v1.0.0" in spec
    assert "127.0.0.1" in spec
    assert "not authentication" in spec
    assert "`serve --allow-mutations`" in spec
    assert "sharedStorage" in spec
    for operation in OPERATIONS:
        assert f"`{operation}`" in spec


def test_json_schema_lists_the_frozen_operation_surface() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    request_schema = schema["$defs"]["request"]

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert set(request_schema["properties"]["operation"]["enum"]) == OPERATIONS
    assert request_schema["additionalProperties"] is False
    assert "selection_token" in schema["$defs"]["installParams"]["required"]
    assert "selection_token" in schema["$defs"]["installOptionsResult"]["required"]


@pytest.mark.parametrize(
    ("name", "expected_type"),
    [
        ("hello-request.json", "hello"),
        ("hello-response.json", "hello"),
        ("search-request.json", "request"),
        ("install-request.json", "request"),
        ("search-response.json", "response"),
        ("install-options-response.json", "response"),
        ("progress.json", "progress"),
        ("mutation-disabled.json", "response"),
    ],
)
def test_protocol_fixtures_have_valid_common_envelopes(name: str, expected_type: str) -> None:
    message = _fixture(name)

    assert message["type"] == expected_type
    assert re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", message["id"])
    if expected_type != "hello" or name == "hello-response.json":
        assert message["protocol"] == PROTOCOL_VERSION
    if expected_type == "request":
        assert message["operation"] in OPERATIONS
        assert isinstance(message["params"], dict)
    elif expected_type == "response":
        assert isinstance(message["ok"], bool)
        assert ("result" in message) != ("error" in message)
    elif expected_type == "progress":
        assert message["stage"] == "working"
        assert isinstance(message["message"], str)


def test_hello_fixture_negotiates_only_a_supported_exact_version() -> None:
    request = _fixture("hello-request.json")
    response = _fixture("hello-response.json")

    assert request["protocols"] == [PROTOCOL_VERSION]
    assert response["protocol"] in request["protocols"]
    assert response["capabilities"]["mutations_enabled"] is False
    assert set(response["capabilities"]["operations"]) == OPERATIONS


def test_search_fixture_does_not_expose_paths_urls_or_file_contents() -> None:
    response = _fixture("search-response.json")
    plugin = response["result"]["plugins"][0]

    assert set(plugin) == {
        "id",
        "name",
        "author",
        "description",
        "stars",
        "updated_at",
        "tags",
    }
    encoded = json.dumps(response)
    assert "download_url" not in encoded
    assert "plugin_dir" not in encoded
    assert "file://" not in encoded
