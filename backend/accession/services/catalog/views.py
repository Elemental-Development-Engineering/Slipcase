"""Shared catalog read helpers: ``ui_url`` construction (api-contract §1).

``WorkSummary`` pages and search live in :mod:`accession.services.search`; detail views
(``WorkDetail``, ``ReleaseDetail``, ``Holding``) in :mod:`accession.services.catalog.detail`.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from accession.config import Settings, effective_base_url
from accession.services.app_settings import stored_base_url

__all__ = ["UiLinks", "links_for"]


@dataclass(frozen=True, slots=True)
class UiLinks:
    """``ui_url`` builder: absolute when a base URL is configured, else root-relative (§1)."""

    base: str | None

    def _url(self, path: str) -> str:
        return f"{self.base}{path}" if self.base else path

    def work(self, work_id: str) -> str:
        return self._url(f"/works/{work_id}")

    def release(self, release_id: str) -> str:
        return self._url(f"/releases/{release_id}")

    def holding(self, holding_id: str) -> str:
        return self._url(f"/holdings/{holding_id}")

    def location(self, location_id: str) -> str:
        return self._url(f"/locations/{location_id}")

    def provider(self, provider_id: str) -> str:
        return self._url(f"/providers/{provider_id}")

    def review(self, proposal_id: str) -> str:
        """The review page of a proposal (api-contract §13.3)."""
        return self._url(f"/review/{proposal_id}")


def links_for(session: Session, settings: Settings) -> UiLinks:
    return UiLinks(effective_base_url(settings, stored_base_url(session)))
