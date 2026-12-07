"""``accession.services.search.text_query``: safe FTS5 queries from user text (§8.9, §8.23)."""

from __future__ import annotations

import sqlite3

import pytest

from accession.services.search import MAX_QUERY_TOKENS, TextQuery, text_query


def test_words_are_quoted_prefix_tokens_and_all_must_match() -> None:
    query = text_query("Lantern  keeper")
    assert query == TextQuery(('"Lantern"*', '"keeper"*'))
    assert query.match == '"Lantern"* AND "keeper"*'
    assert query.within("creators") == '{creators} : ("Lantern"* AND "keeper"*)'
    assert query.within("title", any_token=True) == '{title} : ("Lantern"* OR "keeper"*)'


@pytest.mark.parametrize(
    ("q", "groups"),
    [
        # a 0-prefixed EAN-13 also matches its UPC-A and the GTIN-14 match key
        ("0099999000016", ('("0099999000016"* OR "099999000016" OR "00099999000016")',)),
        # a hyphenated ISBN-10: its words as text, or the code, its ISBN-13 and match key
        (
            "1-00-000010-9",
            (
                '(("1"* AND "00"* AND "000010"* AND "9"*) OR "1000000109" OR "9781000000108" '
                'OR "09781000000108")',
            ),
        ),
        # a UPC typed with spaces is also one code
        (
            "0 77000 00010 1",
            ('(("0"* AND "77000"* AND "00010"* AND "1"*) OR "077000000101" OR "00077000000101")',),
        ),
        # an 8-digit code valid as EAN-8 and as UPC-E is searched under both readings
        (
            "08501103",
            ('("08501103"* OR "00000008501103" OR "085000000113" OR "00085000000113")',),
        ),
        # a GTIN-14 that is its own match key
        ("15010000000551", ('("15010000000551"*)',)),
        # a wrong check digit is text only
        ("036000291453", ('"036000291453"*',)),
        # punctuation around a code does not hide it
        ("(0085000000229)", ('("0085000000229"* OR "085000000229" OR "00085000000229")',)),
    ],
)
def test_barcodes_also_match_their_canonical_forms(q: str, groups: tuple[str, ...]) -> None:
    assert text_query(q) == TextQuery(groups)


def test_a_code_next_to_words() -> None:
    query = text_query("lantern 1-00-000010-9")
    assert query is not None
    assert query.groups[0] == '"lantern"*'
    assert query.groups[1].startswith('(("1"* AND "00"*')
    assert '"9781000000108"' in query.groups[1]


@pytest.mark.parametrize("q", ["", "   ", "!!! ...", None])
def test_no_searchable_token(q: str | None) -> None:
    assert text_query(q) is None


@pytest.mark.parametrize(
    "q",
    ['"lantern', "lantern OR night", "lan*", "title:lantern", "-night", "NEAR(a b)", "a AND (b"],
)
def test_fts5_syntax_is_always_literal_text(q: str) -> None:
    """Every generated query is valid FTS5 whatever the input (operators become tokens)."""
    query = text_query(q)
    assert query is not None
    con = sqlite3.connect(":memory:")
    con.execute("CREATE VIRTUAL TABLE t USING fts5(title, creators)")
    con.execute("INSERT INTO t VALUES ('lantern or night', 'near a b')")
    con.execute("SELECT count(*) FROM t WHERE t MATCH ?", (query.match,)).fetchone()
    con.execute("SELECT count(*) FROM t WHERE t MATCH ?", (query.within("title"),)).fetchone()


def test_tokens_are_capped_and_deduplicated() -> None:
    query = text_query(" ".join(f"w{i}" for i in range(100)) + " w0 w0")
    assert query is not None and len(query.groups) == MAX_QUERY_TOKENS
    assert text_query("night night Night") == TextQuery(('"night"*', '"Night"*'))
