"""GitHub repository discovery and downloadable plugin-file enumeration."""

from __future__ import annotations

import base64
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from .errors import InvalidResponseError, NetworkError, PluginManagerError
from .http_client import HttpClient
from .models import RemoteFile, Repository
from .storage import JsonCache


class GitHubClient:
    """Lists release assets and optionally includes files from the default branch."""

    API_BASE_URL = "https://api.github.com"
    API_TTL_SECONDS = 15 * 60

    def __init__(self, http: HttpClient, cache: JsonCache) -> None:
        self.http = http
        self.cache = cache

    def get_repository(self, github_url: str, *, force: bool = False) -> Repository:
        owner, name, html_url = self._parse_repository_url(github_url)
        url = f"{self.API_BASE_URL}/repos/{quote(owner)}/{quote(name)}"
        payload = self._get_json(url, force=force)
        if not isinstance(payload, dict):
            raise InvalidResponseError(f"GitHub repository response for {html_url} is invalid")
        default_branch = str(payload.get("default_branch") or "")
        if not default_branch:
            raise InvalidResponseError(f"GitHub did not report a default branch for {html_url}")
        return Repository(
            owner=owner,
            name=name,
            default_branch=default_branch,
            html_url=html_url,
            updated_at=self._parse_timestamp(payload.get("updated_at")),
        )

    def list_files(
        self,
        repository: Repository,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> list[RemoteFile]:
        owner, name = quote(repository.owner), quote(repository.name)
        files: list[RemoteFile] = []

        release_url = f"{self.API_BASE_URL}/repos/{owner}/{name}/releases/latest"
        try:
            release = self._get_json(release_url, force=force)
        except NetworkError as exc:
            if exc.status_code != 404:
                raise
        else:
            if isinstance(release, dict):
                assets = release.get("assets", [])
                release_tag = str(release.get("tag_name") or "") or None
                if isinstance(assets, list):
                    files.extend(
                        RemoteFile(
                            source_path=str(asset.get("name") or ""),
                            download_url=str(asset.get("browser_download_url") or ""),
                            is_release=True,
                            expected_sha256=self._parse_sha256_digest(asset.get("digest")),
                            release_tag=release_tag,
                            is_archive=str(asset.get("name") or "").casefold().endswith(".zip"),
                        )
                        for asset in assets
                        if isinstance(asset, dict)
                        and str(asset.get("name") or "").casefold().endswith((".js", ".zip"))
                        and asset.get("browser_download_url")
                    )

        if include_repository:
            branch = quote(repository.default_branch, safe="")
            tree_url = f"{self.API_BASE_URL}/repos/{owner}/{name}/git/trees/{branch}?recursive=1"
            tree_payload = self._get_json(tree_url, force=force)
            if not isinstance(tree_payload, dict) or not isinstance(tree_payload.get("tree"), list):
                raise InvalidResponseError(
                    f"GitHub returned an invalid repository tree for {repository.html_url}"
                )
            if tree_payload.get("truncated"):
                raise InvalidResponseError(
                    f"GitHub truncated the file listing for {repository.html_url}; "
                    "refusing to install from an incomplete list."
                )

            for item in tree_payload["tree"]:
                if (
                    not isinstance(item, dict)
                    or item.get("type") != "blob"
                    or not str(item.get("path") or "").lower().endswith(".js")
                    or not item.get("url")
                ):
                    continue
                files.append(
                    RemoteFile(
                        source_path=str(item["path"]),
                        download_url=str(item["url"]),
                        api_blob=True,
                    )
                )
        return files

    @staticmethod
    def _parse_sha256_digest(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        algorithm, separator, digest = value.partition(":")
        if not separator or algorithm.casefold() != "sha256":
            return None
        digest = digest.casefold()
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise InvalidResponseError("GitHub returned a malformed SHA-256 release digest")
        return digest

    def download(self, remote_file: RemoteFile) -> bytes:
        accept = "application/vnd.github.v3.raw" if remote_file.api_blob else None
        body = self.http.get_bytes(remote_file.download_url, accept=accept)
        return self._decode_download(remote_file, body)

    def download_to(self, remote_file: RemoteFile, destination: Path) -> int:
        if not remote_file.api_blob:
            return self.http.download_to(remote_file.download_url, destination)
        body = self.download(remote_file)
        destination.write_bytes(body)
        return len(body)

    @staticmethod
    def _decode_download(remote_file: RemoteFile, body: bytes) -> bytes:
        if not remote_file.api_blob or not body.startswith(b"{"):
            return body
        # Some API deployments return the regular blob JSON despite the raw
        # media type; support that response without weakening validation.
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return body
        if isinstance(payload, dict) and payload.get("encoding") == "base64":
            try:
                return base64.b64decode(payload["content"], validate=False)
            except (ValueError, TypeError, KeyError) as exc:
                raise InvalidResponseError(
                    f"GitHub returned invalid base64 for {remote_file.source_path}"
                ) from exc
        if isinstance(payload, dict) and {"sha", "url", "encoding"} <= payload.keys():
            raise InvalidResponseError(
                f"GitHub did not return raw file content for {remote_file.source_path}"
            )
        # A JSON-looking JavaScript file is still valid raw content.
        return body

    def _get_json(self, url: str, *, force: bool = False) -> Any:
        return self.cache.get_json(
            url,
            lambda: self.http.get_json(url),
            ttl_seconds=self.API_TTL_SECONDS,
            force=force,
        )

    @staticmethod
    def _parse_repository_url(url: str) -> tuple[str, str, str]:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc.casefold() not in {
            "github.com",
            "www.github.com",
        }:
            raise PluginManagerError(f"Expected a public GitHub repository URL, got {url!r}")
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        if len(parts) < 2:
            raise PluginManagerError(f"Invalid GitHub repository URL: {url!r}")
        owner, name = parts[0], parts[1].removesuffix(".git")
        if not owner or not name:
            raise PluginManagerError(f"Invalid GitHub repository URL: {url!r}")
        canonical = f"https://github.com/{owner}/{name}"
        return owner, name, canonical

    @staticmethod
    def _parse_timestamp(value: object) -> int | None:
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return int(parsed.astimezone(UTC).timestamp())
        except ValueError:
            return None
