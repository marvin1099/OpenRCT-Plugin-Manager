"""Client for the JSON API served by openrct2plugins.org."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

from .errors import AmbiguousPluginError, InvalidResponseError, PluginNotFoundError
from .http_client import HttpClient
from .models import Plugin
from .storage import JsonCache


class PluginRegistry:
    """Loads the plugin index and resolves stable registry IDs."""

    BASE_URL = "https://openrct2plugins.org/"
    INDEX_TTL_SECONDS = 60 * 60
    DETAIL_TTL_SECONDS = 60 * 60 * 24

    def __init__(self, http: HttpClient, cache: JsonCache) -> None:
        self.http = http
        self.cache = cache

    def list_plugins(self, *, force: bool = False) -> list[Plugin]:
        first_page, page_count = self._load_page(1, force=force)
        records = dict(first_page)
        for page_number in range(2, page_count + 1):
            page, _ = self._load_page(page_number, force=force)
            records.update(page)

        plugins: list[Plugin] = []
        for identifier, payload in records.items():
            if not isinstance(payload, dict):
                continue
            try:
                plugins.append(Plugin.from_api(str(identifier), payload))
            except ValueError as exc:
                raise InvalidResponseError(f"Invalid plugin record {identifier!r}: {exc}") from exc
        return plugins

    def _load_page(self, page_number: int, *, force: bool) -> tuple[dict[str, Any], int]:
        url = f"{self.BASE_URL}list/?sort=updated&p={page_number}&results=100&json"
        payload = self.cache.get_json(
            url,
            lambda: self.http.get_json(url),
            ttl_seconds=self.INDEX_TTL_SECONDS,
            force=force,
        )
        if not isinstance(payload, dict):
            raise InvalidResponseError(f"Plugin index page {page_number} is not an object")
        data = payload.get("data")
        info = payload.get("info", {})
        if not isinstance(data, dict) or not isinstance(info, dict):
            raise InvalidResponseError(f"Plugin index page {page_number} has an unexpected shape")
        try:
            page_count = max(1, int(info.get("pages", 1)))
        except (TypeError, ValueError) as exc:
            raise InvalidResponseError("Plugin index has an invalid page count") from exc
        if page_count > 2000:
            raise InvalidResponseError(f"Refusing to load unreasonable page count: {page_count}")
        return data, page_count

    def get_details(self, plugin_id: str, *, force: bool = False) -> dict[str, Any]:
        url = f"{self.BASE_URL}plugin/{quote(plugin_id, safe='')}?json"
        payload = self.cache.get_json(
            url,
            lambda: self.http.get_json(url),
            ttl_seconds=self.DETAIL_TTL_SECONDS,
            force=force,
        )
        if not isinstance(payload, dict):
            raise InvalidResponseError(f"Plugin details for {plugin_id} are not an object")
        return payload

    def resolve(
        self,
        selector: str,
        plugins: Iterable[Plugin] | None = None,
        *,
        force: bool = False,
    ) -> Plugin:
        matches = self.find_matches(selector, plugins, force=force)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousPluginError(selector, matches)
        raise PluginNotFoundError(
            f"No plugin ID or title match for {selector!r}; search first to find its registry ID."
        )

    def find_matches(
        self,
        query: str,
        plugins: Iterable[Plugin] | None = None,
        *,
        force: bool = False,
    ) -> list[Plugin]:
        """Return matches from the strongest title tier: exact, prefix, then substring."""
        available = list(plugins) if plugins is not None else self.list_plugins(force=force)
        exact_id = [plugin for plugin in available if plugin.id == query]
        if exact_id:
            return exact_id

        title = query.strip().casefold()
        if not title:
            return []
        exact_title = [plugin for plugin in available if plugin.name.casefold() == title]
        if exact_title:
            return exact_title

        title_prefix = [plugin for plugin in available if plugin.name.casefold().startswith(title)]
        if title_prefix:
            return title_prefix

        return [plugin for plugin in available if title in plugin.name.casefold()]

    def search(self, query: str, *, force: bool = False) -> list[Plugin]:
        terms = query.casefold().split()
        plugins = self.list_plugins(force=force)
        if not terms:
            return plugins
        return [
            plugin for plugin in plugins if all(term in self._search_text(plugin) for term in terms)
        ]

    @staticmethod
    def _search_text(plugin: Plugin) -> str:
        return " ".join((plugin.name, plugin.author, plugin.description, *plugin.tags)).casefold()
