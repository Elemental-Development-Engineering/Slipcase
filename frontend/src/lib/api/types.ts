/**
 * Named aliases over the generated OpenAPI schema (`schema.d.ts`). Nothing here is a hand-written
 * shape: every type is `Schemas[...]`, so `pnpm api:types` keeps the UI in step with the backend.
 */
import type { Schemas } from "./client";
import type { paths } from "./schema";

type Enums = Schemas["ReferenceEnums"];
type El<T> = T extends readonly (infer U)[] ? U : never;

/* Literals (from the reference-data enums) */
export type WorkType = Schemas["WorkSummary"]["type"];
export type MetadataState = El<Enums["metadata_states"]>;
export type ContentRole = El<Enums["content_roles"]>;
export type Cut = El<Enums["cuts"]>;
export type OwnershipKind = El<Enums["ownership_kinds"]>;
export type HoldingStatus = El<Enums["holding_statuses"]>;
export type Condition = El<Enums["conditions"]>;
export type CreatorRole = El<Enums["creator_roles"]>;
export type SeriesKind = El<Enums["series_kinds"]>;
export type CoverageStatus = El<Enums["coverage_statuses"]>;
export type ProviderKind = El<Enums["provider_kinds"]>;
export type Symbology = El<Enums["symbologies"]>;
export type IdentifierSource = El<Enums["identifier_sources"]>;
export type FormatKind = El<Enums["format_kinds"]>;
export type StoredScheme = El<Enums["identifier_schemes"]>;
export type InputScheme = El<Enums["identifier_input_schemes"]>;
export type MatchedOn = Schemas["WorkSummary"]["matched_on"][number];
export type StoredValidationState = Schemas["IdentifierView"]["validation_state"];

/* Shared */
export type WarningModel = Schemas["WarningModel"];

/* Write models */
export type CreatorInput = Schemas["CreatorInput"];
export type SeriesMembershipInput = Schemas["SeriesMembershipInput"];
export type ReleaseFormatInput = Schemas["ReleaseFormatInput"];
export type SeasonCoverageInput = Schemas["SeasonCoverageInput"];
export type IdentifierInput = Schemas["IdentifierInput"];
export type IdentifierAttachRequest = Schemas["IdentifierAttachRequest"];
export type ReleaseContentInput = Schemas["ReleaseContentInput"];
export type WorkPatch = Schemas["WorkPatch"];
export type ReleasePatch = Schemas["ReleasePatch"];
export type HoldingCreate = Schemas["HoldingCreateRequest"];
export type HoldingFieldsInput = Schemas["HoldingFields"];
export type HoldingPatch = Schemas["HoldingPatch"];
export type NewWorkInput = Schemas["NewWorkInput"];
export type ExistingWorkRef = Schemas["ExistingWorkRef"];
export type NewReleaseInput = Schemas["NewReleaseInput"];
export type ClaimEvidence = Schemas["ClaimEvidence"];
export type CatalogEntryRequest = Schemas["CatalogEntryRequest"];
export type MediaFormatCreate = Schemas["MediaFormatCreate"];
export type MediaFormatPatch = Schemas["MediaFormatPatch"];
export type LocationCreate = Schemas["LocationCreate"];
export type LocationPatch = Schemas["LocationPatch"];
export type DigitalProviderCreate = Schemas["DigitalProviderCreate"];
export type DigitalProviderPatch = Schemas["DigitalProviderPatch"];

/* Read models */
export type WorkRef = Schemas["WorkRef"];
export type ReleaseRef = Schemas["ReleaseRef"];
export type PersonRef = Schemas["PersonRef"];
export type CreatorBrief = Schemas["CreatorBrief"];
export type CreatorView = Schemas["CreatorView"];
export type SeriesMembershipView = Schemas["SeriesMembershipView"];
export type FormatBrief = Schemas["FormatBrief"];
export type ReleaseFormatView = Schemas["ReleaseFormatView"];
export type SeasonCoverageView = Schemas["SeasonCoverageView"];
export type HoldingLocation = Schemas["HoldingLocation"];
export type DigitalProviderRef = Schemas["DigitalProviderRef"];
export type IdentifierSummary = Schemas["IdentifierSummary"];
export type IdentifierView = Schemas["IdentifierView"];
export type WorkSummary = Schemas["WorkSummary"];
export type WorkPage = Schemas["WorkPage"];
export type ReleaseSummary = Schemas["ReleaseSummary"];
export type HoldingBrief = Schemas["HoldingBrief"];
export type HoldingSummary = Schemas["HoldingSummary"];
export type SeasonSummary = Schemas["SeasonSummary"];
export type WorkDetail = Schemas["WorkDetail"];
export type WorkResponse = Schemas["WorkResponse"];
export type ReleaseContentView = Schemas["ReleaseContentView"];
export type ReleaseDetail = Schemas["ReleaseDetail"];
export type ReleaseResponse = Schemas["ReleaseResponse"];
export type HoldingView = Schemas["HoldingView"];
export type HoldingResponse = Schemas["HoldingResponse"];
export type CatalogEntryResponse = Schemas["CatalogEntryResponse"];
export type IdentifierOwnerRef = Schemas["IdentifierOwnerRef"];
export type IdentifierAttachResponse = Schemas["IdentifierAttachResponse"];
export type IdentifierDeleteResponse = Schemas["IdentifierDeleteResponse"];
export type MediaFormatView = Schemas["MediaFormatView"];
export type MediaFormatPage = Schemas["MediaFormatPage"];
export type MediaFormatResponse = Schemas["MediaFormatResponse"];
export type LocationView = Schemas["LocationView"];
export type LocationDetail = Schemas["LocationDetail"];
export type LocationPage = Schemas["LocationPage"];
export type LocationResponse = Schemas["LocationResponse"];
export type DigitalProviderView = Schemas["DigitalProviderView"];
export type DigitalProviderPage = Schemas["DigitalProviderPage"];
export type DigitalProviderResponse = Schemas["DigitalProviderResponse"];
export type SeriesGroupView = Schemas["SeriesGroupView"];
export type SeriesGroupPage = Schemas["SeriesGroupPage"];
export type ReferenceData = Schemas["ReferenceData"];
export type ReferenceLocation = Schemas["ReferenceLocation"];
export type ReferenceProvider = Schemas["ReferenceProvider"];
export type ReferencePerson = Schemas["ReferencePerson"];
export type ReferenceFormat = Schemas["ReferenceFormat"];

/** Query of GET /api/v1/search; list values are comma-joined strings on the wire. */
export type SearchParams = NonNullable<paths["/api/v1/search"]["get"]["parameters"]["query"]>;
export type SearchSort = NonNullable<SearchParams["sort"]>;
