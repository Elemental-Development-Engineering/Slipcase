# ADR-0005: Uncertain edition and provenance

Status: Accepted, 2026-11-07

## Context

Spec principle 2 puts accurate ownership ahead of perfect metadata. In practice:

- A UPC on a disc rarely resolves to an exact retail pressing.
- TMDB identifies creative works, not discs.
- Open Library may return a Work without the matching edition.
- AI output is a candidate, not a fact.

Spec §4.4, §6.2 and plan SC-02, SC-07, SC-15 and §5.3 forbid fabricated editions, fabricated
ISBN-10s and fabricated season completeness. They also forbid silently overwriting user-corrected
fields.

## Decision

1. **Metadata state** on Work and Release: `VERIFIED`, `PROVISIONAL`, `NEEDS_VERIFICATION`. The UI
   shows these as Known / Provisional / Needs verification (D8).
   - A Release with zero `release_formats` is allowed only when it is not `VERIFIED`. The UI shows
     it as "Format not verified".
   - This rule applies from DB-002. That migration downgrades any M1 `VERIFIED` Release without
     formats to `NEEDS_VERIFICATION`.
2. **Confidence categories** (D8): `EXACT_IDENTIFIER`, `PROBABLE_WORK`, `TITLE_ONLY`,
   `UNVERIFIED_RELEASE`. There are no percentages. Match strength follows this order:
   1. A matching identifier on a **local** Release is the strongest match.
   2. A TMDB or title match identifies only a Work.
3. **Field provenance.** DB-004 adds a `field_provenance` JSON column on `works` and `releases`. It
   maps each field to `{source, evidence, confidence, at, accepted_by, user_confirmed}`. Allowed
   sources are `OPTICAL_SCAN`, `MANUAL_ENTRY`, `PROVIDER`, `AI_INFERRED` and `IMPORT`.
   Re-enrichment never overwrites a `user_confirmed` field; a change to one goes through a merge
   preview or proposal (spec §6.2, plan §9.5). Observations live in `metadata_candidates` (DB-004)
   until a human or an authorized command accepts specific fields.
4. **Identifier canonicalization.** docs/domain-model.md has the full rules and examples.
   - Store `raw_value`, `symbology`, `input_scheme`, canonical `scheme` and `normalized_value`,
     plus `source` and `evidence`.
   - **ISBN family**
     - An EAN-13 with prefix `978` or `979` is stored as `ISBN_13`.
     - Typed ISBN-10 input is converted to its 978-prefixed `ISBN_13`.
     - ISBN-10 is never stored. It is derived for display only, and only for 978.
     - A 979 ISBN has no ISBN-10, and no ISBN-10 is fabricated for it.
   - **GTIN family**
     - A 13-digit code with a leading `0` is stored as `UPC_A` (12 digits), so iOS-style
       EAN-13 reads and UPC-A reads match.
     - UPC-E is expanded to `UPC_A`.
     - The scanned representation is preserved.
   - **Unrelated namespaces are never conflated.**
   - **EAN-2/EAN-5 add-ons** are kept only as raw evidence in `identifiers.evidence`. They are
     never concatenated onto the code and never used for matching.
   - **Check digits are validated server-side.**
     - `validation_state` is computed: `VALID`, `UNCHECKED` or `INVALID_CHECKSUM`.
     - An invalid code returns `400 INVALID_IDENTIFIER`.
     - The code may be saved as `CUSTOM` + `INVALID_CHECKSUM` only after explicit confirmation.
       Digits are never "repaired".
   - **Uniqueness.** Identifiers are indexed on `(scheme, normalized_value)` and unique only per
     owner (D9). The same code on two Releases is allowed and surfaces as several candidates.
5. **No SKU from a Work match.** A disc UPC that is unknown locally resolves at most to Work
   candidates. The Release stays `PROVISIONAL` until the user confirms format, packaging and
   region.
6. **TV coverage.** `coverage_status` (`COMPLETE`/`PARTIAL`/`UNKNOWN`) and `verified` are separate.
   A packaging claim such as "complete series" is recorded as unverified. The UI shows "Seasons
   1–5 listed; episode coverage unverified".
7. **Agent uncertainty is gated.** Uncertain edition mappings, coverage claims and changes to
   user-confirmed fields require review for agents (ADR-0006).

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Numeric confidence scores | False precision on weak evidence (plan §9.5). |
| Store ISBN-10 and ISBN-13 rows side by side | Duplicates one identifier and invites a fabricated ISBN-10 for 979. Equivalence is mechanical, so derive it. |
| Rewrite scanned EAN-13 `0…` to `EAN_13` canonical | UPC-A and EAN-13 reads of one package would not match under `(scheme, value)`. |
| Globally unique identifiers | Real-world duplicates and bad provider data exist (spec §4.4). It would block legitimate data. |
| Auto-commit high-confidence provider data | Violates "candidates, not facts". Discs have no reliable SKU source. |

## Consequences

- Provisional records are first-class. Search and UI must show their state rather than hide them.
- Every provider and AI adapter must emit provenance and a confidence category. Tests assert that
  no accepted canonical record carries fabricated editions, coverage or ISBN-10s (plan §15.3).
- The normalizer is a pure, unit-tested module shared by intake, identifier edits and search.

## Tests/evidence that would cause reconsideration

- Fixture or real-scan cases where canonical `UPC_A` folding causes a false match between distinct
  products. An example would be a non-zero-prefixed EAN that collides after normalization.
- Users routinely needing to see a stored ISBN-10 that differs from the mechanical derivation.
  Some misprinted books carry a wrong ISBN-10, which would argue for keeping `raw_value` as a
  second display identifier.
- Review queues filling with low-value items, showing that the categories are too coarse.
