"""A small injectable HTTP client built on Python's standard library."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import __version__
from .errors import InvalidResponseError, NetworkError

MAX_HTTP_RESPONSE_BYTES = 64 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024


class HttpClient(Protocol):
    """The HTTP operations used by the registry and GitHub adapters."""

    def get_json(self, url: str) -> Any: ...

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes: ...

    def download_to(
        self,
        url: str,
        destination: Path,
        *,
        accept: str | None = None,
    ) -> int: ...


class UrllibHttpClient:
    """Network client with a bounded timeout and descriptive failures."""

    def __init__(
        self,
        timeout_seconds: float = 20.0,
        *,
        max_response_bytes: int = MAX_HTTP_RESPONSE_BYTES,
    ) -> None:
        if max_response_bytes < 1:
            raise ValueError("max_response_bytes must be positive")
        self.timeout_seconds = timeout_seconds
        self.max_response_bytes = max_response_bytes
        self.user_agent = (
            f"OpenRCT-Plugin-Manager/{__version__} "
            "(+https://github.com/marvin1099/OpenRCT-Plugin-Manager)"
        )

    def get_json(self, url: str) -> Any:
        body = self.get_bytes(url, accept="application/json")
        try:
            return json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidResponseError(f"Expected JSON from {url}: {exc}") from exc

    def get_bytes(self, url: str, *, accept: str | None = None) -> bytes:
        request = Request(
            url,
            headers={
                "Accept": accept or "application/octet-stream",
                "User-Agent": self.user_agent,
            },
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                self._check_content_length(url, response.headers.get("Content-Length"))
                body = bytearray()
                while True:
                    remaining = self.max_response_bytes - len(body)
                    chunk = response.read(min(_READ_CHUNK_BYTES, remaining + 1))
                    if not chunk:
                        break
                    if len(body) + len(chunk) > self.max_response_bytes:
                        raise NetworkError(
                            f"Response from {url} exceeds the {self.max_response_bytes}-byte limit"
                        )
                    body.extend(chunk)
                return bytes(body)
        except HTTPError as exc:
            detail = exc.read(256).decode("utf-8", errors="replace").strip()
            suffix = f": {detail}" if detail else ""
            raise NetworkError(
                f"HTTP {exc.code} requesting {url}{suffix}",
                status_code=exc.code,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise NetworkError(f"Could not request {url}: {exc}") from exc

    def download_to(
        self,
        url: str,
        destination: Path,
        *,
        accept: str | None = None,
    ) -> int:
        """Stream a response to disk while enforcing a per-response size limit."""
        request = Request(
            url,
            headers={
                "Accept": accept or "application/octet-stream",
                "User-Agent": self.user_agent,
            },
        )
        temporary_path: Path | None = None
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                self._check_content_length(url, response.headers.get("Content-Length"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                total_bytes = 0
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=destination.parent,
                    prefix=f".{destination.name}.",
                    suffix=".part",
                    delete=False,
                ) as output:
                    temporary_path = Path(output.name)
                    while True:
                        remaining = self.max_response_bytes - total_bytes
                        chunk = response.read(min(_READ_CHUNK_BYTES, remaining + 1))
                        if not chunk:
                            break
                        if total_bytes + len(chunk) > self.max_response_bytes:
                            raise NetworkError(
                                f"Response from {url} exceeds the "
                                f"{self.max_response_bytes}-byte limit"
                            )
                        output.write(chunk)
                        total_bytes += len(chunk)
            if temporary_path is None:
                raise NetworkError(f"Could not stage response from {url}")
            os.replace(temporary_path, destination)
            return total_bytes
        except HTTPError as exc:
            detail = exc.read(256).decode("utf-8", errors="replace").strip()
            suffix = f": {detail}" if detail else ""
            raise NetworkError(
                f"HTTP {exc.code} requesting {url}{suffix}",
                status_code=exc.code,
            ) from exc
        except NetworkError:
            raise
        except (URLError, TimeoutError, OSError) as exc:
            raise NetworkError(f"Could not request {url}: {exc}") from exc
        finally:
            if temporary_path is not None:
                with suppress(OSError):
                    temporary_path.unlink()

    def _check_content_length(self, url: str, value: str | None) -> None:
        if value is None:
            return
        try:
            content_length = int(value)
        except ValueError:
            return
        if content_length > self.max_response_bytes:
            raise NetworkError(
                f"Content-Length exceeds the {self.max_response_bytes}-byte limit for {url}"
            )
