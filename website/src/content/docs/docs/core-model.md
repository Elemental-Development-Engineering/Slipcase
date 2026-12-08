---
title: Core Model
description: See how Slipcase connects creative titles, published editions, owned copies, and each person’s reading and viewing history.
---

**Work → Release → Holding** follows a title from the thing you read or watch to the copy your household owns.

| Record | What it tracks | Example |
| --- | --- | --- |
| **Work** | The creative title | A novel |
| **Release** | A published edition or package containing that Work | The paperback edition |
| **Holding** | One owned copy, file, or storefront entitlement | Your paperback on the living room shelf |

Two copies of the same paperback are two Holdings for one Release. A digital edition of the novel can be a separate Release for the same Work.

## Packages can contain more than one thing

A film trilogy box set is one Release with three Works in its contents. A DVD and Blu-ray combo can be one Release with two formats for the same film. In both cases, buying one package gives you one Holding. Slipcase records the package’s contents and formats so you can still find each title.

## A scan helps you find an edition

Barcodes are lookup identifiers and never primary keys. Two Releases can share a printed code, and some Releases have no barcode at all. If a scan returns several candidates, check the edition before attaching a copy. Leave an uncertain match open for review.

## TV coverage is recorded by season

For each listed season, a Release can record `COMPLETE` when it contains the whole season, `PARTIAL` when it contains only part of it, or `UNKNOWN` when episode coverage is unclear. Packaging that says “Seasons 1–5” can tell you which seasons are listed while leaving completeness unverified.

## History belongs to a person and a Work

You can log a book borrowed from the library before you ever own a copy. If you later buy or give away an edition, your reading history stays with the title. Another household member can have a separate history for that same Work.

[Read the full Domain Model](../synced/domain-model/) for the schema, coverage rules, and worked examples.
