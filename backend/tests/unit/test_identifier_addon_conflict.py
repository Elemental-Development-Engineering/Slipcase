"""R1-05: a typed add-on and a different ``addon`` field are rejected, not silently merged."""

import pytest
from pydantic import ValidationError

from accession.schemas.identifiers import IdentifierInput


def test_conflicting_typed_and_separate_addon_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        IdentifierInput.model_validate(
            {"scheme": "ISBN_13", "value": "978-0-306-40615-7 51299", "addon": "90000"}
        )
    assert exc.value.errors()[0]["type"] == "addon_conflict"
    assert "51299" in str(exc.value) and "90000" in str(exc.value)


@pytest.mark.parametrize(
    "body",
    [
        {"scheme": "ISBN_13", "value": "978-0-306-40615-7 51299", "addon": "51299"},
        {"scheme": "ISBN_13", "value": "978-0-306-40615-7", "addon": "90000"},
        {"scheme": "ISBN_13", "value": "978-0-306-40615-7 51299"},
    ],
)
def test_matching_or_single_addon_is_accepted(body: dict[str, str]) -> None:
    IdentifierInput.model_validate(body)
