"""Regression: search filter errors interpolate the bad item (not a literal template)."""

import pytest
from pydantic import ValidationError

from accession.schemas.search import SearchQuery


def test_unknown_missing_item_is_interpolated() -> None:
    with pytest.raises(ValidationError) as exc:
        SearchQuery.model_validate({"missing": "creators"})
    msg = str(exc.value)
    assert "'creators'" in msg
    assert "{item" not in msg
