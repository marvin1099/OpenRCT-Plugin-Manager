from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest

import openrct_plugin_pm.http_client as http_client_module
from openrct_plugin_pm.errors import NetworkError
from openrct_plugin_pm.http_client import UrllibHttpClient


class FakeResponse(BytesIO):
    def __init__(self, body: bytes, content_length: str | None = None) -> None:
        super().__init__(body)
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = content_length


def test_download_to_streams_and_rejects_body_over_size_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        http_client_module,
        "urlopen",
        lambda _request, timeout: FakeResponse(b"123456"),
    )
    destination = tmp_path / "artifact.js"
    client = UrllibHttpClient(max_response_bytes=5)

    with pytest.raises(NetworkError, match="Response from .* exceeds the 5-byte limit"):
        client.download_to("https://example.test/artifact.js", destination)

    assert not destination.exists()


def test_download_to_rejects_oversized_content_length_without_reading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = FakeResponse(b"")
    response.headers["Content-Length"] = "6"
    monkeypatch.setattr(http_client_module, "urlopen", lambda _request, timeout: response)
    destination = tmp_path / "artifact.js"

    with pytest.raises(NetworkError, match="Content-Length exceeds the 5-byte limit"):
        UrllibHttpClient(max_response_bytes=5).download_to(
            "https://example.test/artifact.js",
            destination,
        )

    assert not destination.exists()


def test_failed_download_preserves_existing_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        http_client_module,
        "urlopen",
        lambda _request, timeout: FakeResponse(b"123456"),
    )
    destination = tmp_path / "artifact.js"
    destination.write_bytes(b"existing file")

    with pytest.raises(NetworkError):
        UrllibHttpClient(max_response_bytes=5).download_to(
            "https://example.test/artifact.js",
            destination,
        )

    assert destination.read_bytes() == b"existing file"


def test_download_to_writes_streamed_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        http_client_module,
        "urlopen",
        lambda _request, timeout: FakeResponse(b"plugin source"),
    )
    destination = tmp_path / "artifact.js"

    UrllibHttpClient(max_response_bytes=100).download_to(
        "https://example.test/artifact.js",
        destination,
    )

    assert destination.read_bytes() == b"plugin source"


def test_get_bytes_also_enforces_response_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        http_client_module,
        "urlopen",
        lambda _request, timeout: FakeResponse(b"123456"),
    )

    with pytest.raises(NetworkError, match="exceeds the 5-byte limit"):
        UrllibHttpClient(max_response_bytes=5).get_bytes("https://example.test/api")
