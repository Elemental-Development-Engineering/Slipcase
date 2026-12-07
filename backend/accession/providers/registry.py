"""Provider adapters by name (M4-01). ``create_app`` builds an empty registry; wave 2 registers
Open Library and TMDB; tests register :class:`accession.providers.mock.MockProvider`."""

from __future__ import annotations

from accession.config import PROVIDER_NAME
from accession.providers.base import ProviderAdapter

__all__ = ["ProviderRegistry"]


class ProviderRegistry:
    def __init__(self, *adapters: ProviderAdapter) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: ProviderAdapter, *, replace: bool = False) -> None:
        name = adapter.policy.name
        if not PROVIDER_NAME.match(name):
            raise ValueError(f"invalid provider name {name!r}")
        if name in self._adapters and not replace:
            raise ValueError(f"provider {name!r} is already registered")
        self._adapters[name] = adapter

    def get(self, name: str) -> ProviderAdapter | None:
        return self._adapters.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters))

    def adapters(self) -> tuple[ProviderAdapter, ...]:
        return tuple(self._adapters[n] for n in self.names())

    def __contains__(self, name: object) -> bool:
        return name in self._adapters
