from __future__ import annotations

from pathlib import Path
from typing import Any

from openrct_plugin_pm.errors import NetworkError
from openrct_plugin_pm.github import GitHubClient
from openrct_plugin_pm.http_client import HttpClient
from openrct_plugin_pm.models import Repository
from openrct_plugin_pm.storage import JsonCache


class FakeHttpClient(HttpClient):
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.requested: list[str] = []

    def get_json(self, url: str) -> Any:
        self.requested.append(url)
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        raise AssertionError("This test does not download files")


def test_github_file_listing_uses_default_branch(tmp_path: Path) -> None:
    repository_url = "https://api.github.com/repos/author/plugin"
    release_url = f"{repository_url}/releases/latest"
    tree_url = f"{repository_url}/git/trees/main?recursive=1"
    http = FakeHttpClient(
        {
            repository_url: {
                "default_branch": "main",
                "html_url": "https://github.com/author/plugin",
                "updated_at": "2026-01-01T00:00:00Z",
            },
            release_url: NetworkError("no release", status_code=404),
            tree_url: {
                "tree": [
                    {
                        "type": "blob",
                        "path": "dist/plugin.js",
                        "url": f"{repository_url}/git/blobs/abc",
                    },
                    {"type": "blob", "path": "README.md", "url": "unused"},
                ]
            },
        }
    )
    github = GitHubClient(http, JsonCache(tmp_path / "cache.json"))

    repository = github.get_repository("https://github.com/author/plugin")
    files = github.list_files(repository, include_repository=True)

    assert repository.default_branch == "main"
    assert [item.source_path for item in files] == ["dist/plugin.js"]
    assert http.requested[-1] == tree_url


def test_github_repository_files_are_opt_in(tmp_path: Path) -> None:
    repository_url = "https://api.github.com/repos/author/plugin"
    release_url = f"{repository_url}/releases/latest"
    tree_url = f"{repository_url}/git/trees/main?recursive=1"
    http = FakeHttpClient(
        {
            release_url: {
                "assets": [
                    {
                        "name": "plugin.js",
                        "browser_download_url": "https://example.test/plugin.js",
                    }
                ]
            },
            tree_url: {
                "tree": [
                    {"type": "blob", "path": "src/plugin.js", "url": "blob-plugin"},
                    {"type": "blob", "path": "rollup.config.js", "url": "blob-config"},
                ]
            },
        }
    )
    github = GitHubClient(http, JsonCache(tmp_path / "cache.json"))
    repository = Repository("author", "plugin", "main", "https://github.com/author/plugin")

    default_files = github.list_files(repository)
    assert tree_url not in http.requested
    all_files = github.list_files(repository, include_repository=True)

    assert [item.source_path for item in default_files] == ["plugin.js"]
    assert [item.source_path for item in all_files] == [
        "plugin.js",
        "src/plugin.js",
        "rollup.config.js",
    ]


def test_release_listing_preserves_tag_and_optional_sha256(tmp_path: Path) -> None:
    release_url = "https://api.github.com/repos/author/plugin/releases/latest"
    expected_hash = "ab" * 32
    http = FakeHttpClient(
        {
            release_url: {
                "tag_name": "v1.2.3",
                "assets": [
                    {
                        "name": "plugin.js",
                        "browser_download_url": "https://example.test/plugin.js",
                        "digest": f"sha256:{expected_hash}",
                    },
                    {
                        "name": "no-digest.js",
                        "browser_download_url": "https://example.test/no-digest.js",
                    },
                    {
                        "name": "bundle.zip",
                        "browser_download_url": "https://example.test/bundle.zip",
                    },
                ],
            }
        }
    )
    github = GitHubClient(http, JsonCache(tmp_path / "cache.json"))
    repository = Repository("author", "plugin", "main", "https://github.com/author/plugin")

    files = github.list_files(repository)

    assert files[0].release_tag == "v1.2.3"
    assert files[0].expected_sha256 == expected_hash
    assert files[1].release_tag == "v1.2.3"
    assert files[1].expected_sha256 is None
    assert files[2].is_archive is True
    assert files[2].destination_name == "bundle.zip"
