# ADR-0002: Work → Release → Holding

Status: Accepted, 2026-11-07

## Context

Households own several editions of one book, combo packs, multi-film box sets, TV boxes that cover
some seasons, and digital entitlements of the same film. These cases are listed in spec §4.1–§4.7
and plan §5.5. A barcode identifies a retail package with varying reliability. It never identifies
an owned copy. The model must represent all of these cases without fake data, and without
special-case tables that pretend a box set is one movie.

## Decision

The model has three principal levels plus link tables. docs/domain-model.md gives the full schema
and worked examples.

- **Work** is the abstract title. Its type is `BOOK`, `FILM` or `TV_SERIES`, drawn from a
  `work_types` reference table (code, display name, activity type READ/WATCH). New media types are
  therefore a migration plus an adapter. Music and games stay out of the MVP (maintainer decision,
  2026-11-07).
- **Release** is a published or sold edition or package. It has:
  - `release_contents`: a many-to-many link to Works, with `sequence` and `content_role`. Every
    committed Release has at least one.
  - `release_formats`: zero or more media components (`format_code`, `quantity`). A DVD + Blu-ray
    combo pack is one Release with two format rows.
  - `release_season_coverage`: TV only. One row per `release_content` × season, with
    `coverage_status` `COMPLETE|PARTIAL|UNKNOWN` plus a separate `verified` flag. Season 0 holds
    specials. `release_contents.all_seasons_known` records whether the listed seasons are
    exhaustive.
- **Holding** is one owned physical copy, owned file or storefront entitlement.
  - It references exactly one Release.
  - `ownership_kind` is `PHYSICAL | OWNED_FILE | STOREFRONT_ENTITLEMENT`.
  - `status` is `OWNED | NO_LONGER_OWNED | LOST`. Holdings are retired, never deleted (D7).
  - A SQL `CHECK` keeps placement consistent: a PHYSICAL holding has no digital provider, and a
    digital holding has no shelf location.
  - Duplicate holdings of one Release are valid; they represent duplicate copies.
- **Format and kind are separate dimensions.** Release formats describe what is in the package.
  Holding ownership kind describes what is owned. The service enforces these compatibility rules:
  - `PHYSICAL` needs a Release with at least one physical format, or with no formats.
  - `STOREFRONT_ENTITLEMENT` needs at least one digital format, or no formats. Examples are a
    Blu-ray that includes a digital code, or a digital-only release.
  - `OWNED_FILE` may sit on any Release. A rip of the household's DVD is an `OWNED_FILE` Holding
    of the DVD Release, held alongside its `PHYSICAL` Holding (spec §4.1).
- **No barcode primary keys.** IDs are UUIDv4 text (D3). Barcodes live in `identifiers` with
  nullable `work_id`/`release_id` FKs and a `CHECK` that exactly one is non-null (D9).
- **Uncertainty.** A Work may exist with no Release. A Release may be `PROVISIONAL` with unknown
  format, date or region (ADR-0005). A Holding always needs a Release; when the edition is unknown,
  it uses an explicitly provisional one.
- **Activity attaches to Person + Work**, never to a Holding (spec §2.2). Optional `release_id` and
  `holding_id` fields give context only.
- **No accidental deletes.** All catalog FKs are `ON DELETE RESTRICT` and no FK cascades. Merging or
  retiring Works and Releases happens only through explicit services (M2-09+, D7).

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Single "item" table with barcode | Cannot represent two copies of one edition, bundles, or a Work that is read but not owned. |
| Work → Holding (no Release) | Loses the edition. A DVD and a UHD would look identical. |
| Release → exactly one Work | A trilogy box would need fake "collection" Works. |
| Box-set / season special tables | Special cases multiply. Multi-show releases would not fit. |
| Formats as a Release column | A combo pack would need a fake `DVD_BLURAY` format, or two Releases for one box. |
| Polymorphic `owner_type/owner_id` for identifiers/images | SQLite cannot enforce it. Rejected in plan §5.1. |

## Consequences

- Every query that summarises ownership joins Holding → Release → ReleaseContent → Work. Indexes
  for these joins are specified in docs/domain-model.md.
- The UI must keep the levels visibly distinct. For example, "Owned: DVD ×1, UHD ×1" is a Work
  summary, and its rows are concrete Holdings.
- Some invariants span tables and cannot be SQL CHECKs; the service layer enforces them. They are:
  - every Release has ≥ 1 content row;
  - holding kind is compatible with the Release's formats, per the rules above;
  - coverage rows appear only for TV content.
- Invariant tests over the plan §5.5 fixtures are part of the M2 gate.

## Tests/evidence that would cause reconsideration

- Any spec §4.7 or plan §5.5 example that cannot be stored without invented data.
- A household case that needs one Holding to span two Releases. Example: a box whose discs have
  been split up and are tracked separately.
- Measured search or browse latency over the joins exceeding targets at 10k Works / 20k Holdings
  (M8-06), with no index-level fix.
