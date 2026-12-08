import type { HoldingFieldsInput, HoldingPatch, HoldingStatus, HoldingView, OwnershipKind, Condition } from "@/lib/api/types";
import { Link } from "react-router";
import { tapLink } from "@/lib/utils";
import { useAuth } from "@/features/auth/auth";
import { Field } from "@/components/field";
import { Input, Select, Textarea } from "@/components/ui/input";
import { CONDITIONS, HOLDING_STATUSES, OWNERSHIP_KINDS } from "@/lib/labels";
import { formatMinor, parseMinor, useReferenceData } from "@/lib/reference";

export interface HoldingForm {
  ownership_kind: OwnershipKind;
  status: HoldingStatus;
  location_id: string;
  digital_provider_id: string;
  owner_person_id: string;
  condition: string;
  acquired_on: string;
  /** Major units as typed ("18.99"); converted with the currency's minor-unit digits. */
  amount: string;
  currency: string;
  notes: string;
}

export const emptyHoldingForm: HoldingForm = {
  ownership_kind: "PHYSICAL",
  status: "OWNED",
  location_id: "",
  digital_provider_id: "",
  owner_person_id: "",
  condition: "",
  acquired_on: "",
  amount: "",
  currency: "",
  notes: "",
};

export function holdingFormFrom(h: HoldingView): HoldingForm {
  return {
    ownership_kind: h.ownership_kind,
    status: h.status,
    location_id: h.location?.id ?? "",
    digital_provider_id: h.digital_provider?.id ?? "",
    owner_person_id: h.owner_person?.id ?? "",
    condition: h.condition ?? "",
    acquired_on: h.acquired_on ?? "",
    amount: h.purchase_amount_minor != null && h.currency_code ? formatMinor(h.purchase_amount_minor, h.currency_code) : "",
    currency: h.currency_code ?? "",
    notes: h.notes ?? "",
  };
}

const orNull = (s: string): string | null => (s.trim() === "" ? null : s.trim());

/** Money pair for the wire, or field errors. Both parts must be given together. */
function money(f: HoldingForm): { value: { purchase_amount_minor: number | null; currency_code: string | null }; errors: Record<string, string> } {
  const amount = f.amount.trim();
  const cur = f.currency.trim().toUpperCase();
  if (amount === "" && cur === "") return { value: { purchase_amount_minor: null, currency_code: null }, errors: {} };
  const errors: Record<string, string> = {};
  if (!/^[A-Z]{3}$/.test(cur)) errors["currency_code"] = "Enter the 3-letter currency code, for example USD.";
  if (amount === "") errors["purchase_amount_minor"] = "Enter the amount paid, or clear the currency.";
  const minor = cur && amount ? parseMinor(amount, cur) : null;
  if (amount !== "" && minor === null && !errors["currency_code"]) errors["purchase_amount_minor"] = "Enter an amount like 18.99 using the currency's usual decimals.";
  return { value: { purchase_amount_minor: minor, currency_code: cur || null }, errors };
}

/** The `holding` of a catalog entry / body of POST /holdings (without release_id). Only set values are sent. */
export function holdingCreateFields(f: HoldingForm): { fields: HoldingFieldsInput; errors: Record<string, string> } {
  const m = money(f);
  const physical = f.ownership_kind === "PHYSICAL";
  const fields: HoldingFieldsInput = {
    ownership_kind: f.ownership_kind,
    status: "OWNED",
    ...(physical && f.condition ? { condition: f.condition as Condition } : {}),
    ...(physical && f.location_id ? { location_id: f.location_id } : {}),
    ...(!physical && f.digital_provider_id ? { digital_provider_id: f.digital_provider_id } : {}),
    ...(f.owner_person_id ? { owner_person_id: f.owner_person_id } : {}),
    ...(f.acquired_on.trim() ? { acquired_on: f.acquired_on } : {}),
    ...(m.value.purchase_amount_minor !== null ? { purchase_amount_minor: m.value.purchase_amount_minor, currency_code: m.value.currency_code } : {}),
    ...(f.notes.trim() ? { notes: f.notes.trim() } : {}),
  };
  return { fields, errors: m.errors };
}

/**
 * Merge-patch with only the changed attributes. Changing the kind also sends the matching place
 * change in the same PATCH (INV-04/05/06; contract 8.14), so the resulting row is always coherent.
 */
export function holdingPatch(before: HoldingForm, after: HoldingForm): { patch: HoldingPatch; errors: Record<string, string> } {
  const m = money(after);
  const patch: HoldingPatch = {};
  const physical = after.ownership_kind === "PHYSICAL";
  if (after.ownership_kind !== before.ownership_kind) {
    patch.ownership_kind = after.ownership_kind;
    patch.location_id = physical ? orNull(after.location_id) : null;
    patch.digital_provider_id = physical ? null : orNull(after.digital_provider_id);
    patch.condition = physical ? ((orNull(after.condition) as Condition | null) ?? null) : null;
  } else {
    if (after.location_id !== before.location_id) patch.location_id = orNull(after.location_id);
    if (after.digital_provider_id !== before.digital_provider_id) patch.digital_provider_id = orNull(after.digital_provider_id);
    if (after.condition !== before.condition) patch.condition = (orNull(after.condition) as Condition | null) ?? null;
  }
  if (after.status !== before.status) patch.status = after.status;
  if (after.owner_person_id !== before.owner_person_id) patch.owner_person_id = orNull(after.owner_person_id);
  if (after.acquired_on !== before.acquired_on) patch.acquired_on = orNull(after.acquired_on);
  if (after.notes !== before.notes) patch.notes = orNull(after.notes);
  if (after.amount !== before.amount || after.currency !== before.currency) {
    patch.purchase_amount_minor = m.value.purchase_amount_minor;
    patch.currency_code = m.value.currency_code;
  }
  return { patch, errors: m.errors };
}

interface Props {
  value: HoldingForm;
  onChange: (v: HoldingForm) => void;
  /** Field errors keyed by bare field name (ownership_kind, condition, ...). */
  errors: Record<string, string>;
  showStatus?: boolean;
  section?: "all" | "core" | "details";
  /** Scan confirmation: only kind, place and condition. */
  compact?: boolean;
}

export function HoldingFields({ value, onChange, errors, showStatus, compact, section = "all" }: Props) {
  const ref = useReferenceData();
  const { canWriteCatalog } = useAuth();
  const physical = value.ownership_kind === "PHYSICAL";
  const placesLink = canWriteCatalog ? (
    <>
      {" "}
      <Link className={tapLink} to={physical ? "/places" : "/places?tab=providers"}>Add one under Places</Link>.
    </>
  ) : null;
  const patch = (p: Partial<HoldingForm>) => onChange({ ...value, ...p });
  const locations = ref.data?.locations ?? [];
  const providers = ref.data?.digital_providers ?? [];
  const people = ref.data?.people ?? [];

  function changeKind(kind: OwnershipKind) {
    // Switching between physical and digital drops the other side's place and the condition.
    if ((kind === "PHYSICAL") === physical) return patch({ ownership_kind: kind });
    patch({ ownership_kind: kind, condition: "", location_id: "", digital_provider_id: "" });
  }

  return (
    <div className="grid min-w-0 gap-4 sm:grid-cols-2">
      {section !== "details" && (
        <>
          <Field label="Kind of copy" error={errors["ownership_kind"]}>
            {(p) => (
              <Select {...p} value={value.ownership_kind} onChange={(e) => changeKind(e.target.value as OwnershipKind)}>
                {OWNERSHIP_KINDS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          {showStatus && (
            <Field label="Status" error={errors["status"]}>
              {(p) => (
                <Select {...p} value={value.status} onChange={(e) => patch({ status: e.target.value as HoldingStatus })}>
                  {HOLDING_STATUSES.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          {physical ? (
            <Field label="Location" error={errors["location_id"]} hint={ref.isError ? "Locations could not be loaded." : locations.length === 0 ? <>No locations yet.{placesLink}</> : undefined}>
              {(p) => (
                <Select {...p} value={value.location_id} onChange={(e) => patch({ location_id: e.target.value })}>
                  <option value="">Not recorded</option>
                  {locations.map((l) => (
                    <option key={l.id} value={l.id}>
                      {l.path.join(" › ")}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          ) : (
            <Field label="Digital provider" error={errors["digital_provider_id"]} hint={ref.isError ? "Providers could not be loaded." : providers.length === 0 ? <>No providers yet.{placesLink}</> : undefined}>
              {(p) => (
                <Select {...p} value={value.digital_provider_id} onChange={(e) => patch({ digital_provider_id: e.target.value })}>
                  <option value="">Not recorded</option>
                  {providers.map((l) => (
                    <option key={l.id} value={l.id}>
                      {l.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          {physical && (
            <Field label="Condition" error={errors["condition"]}>
              {(p) => (
                <Select {...p} value={value.condition} onChange={(e) => patch({ condition: e.target.value })}>
                  <option value="">Not recorded</option>
                  {CONDITIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
        </>
      )}
      {section !== "core" && !compact && (
        <>
          <Field label="Owner" error={errors["owner_person_id"]}>
            {(p) => (
              <Select {...p} value={value.owner_person_id} onChange={(e) => patch({ owner_person_id: e.target.value })}>
                <option value="">Household (not assigned)</option>
                {people.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.display_name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Acquired on" error={errors["acquired_on"]}>
            {(p) => <Input {...p} type="date" value={value.acquired_on} onChange={(e) => patch({ acquired_on: e.target.value })} />}
          </Field>
          <Field label="Price paid" error={errors["purchase_amount_minor"]}>
            {(p) => <Input {...p} inputMode="decimal" placeholder="18.99" value={value.amount} onChange={(e) => patch({ amount: e.target.value })} />}
          </Field>
          <Field label="Currency" error={errors["currency_code"]}>
            {(p) => <Input {...p} maxLength={3} placeholder="USD" value={value.currency} onChange={(e) => patch({ currency: e.target.value.toUpperCase() })} />}
          </Field>
          <div className="sm:col-span-2">
            <Field label="Notes" error={errors["notes"]}>
              {(p) => <Textarea {...p} value={value.notes} onChange={(e) => patch({ notes: e.target.value })} />}
            </Field>
          </div>
        </>
      )}
    </div>
  );
}

/** Pick the 422 errors under `prefix.` and strip it. */
export function scoped(errors: Record<string, string>, prefix: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(errors)) if (k.startsWith(`${prefix}.`)) out[k.slice(prefix.length + 1)] = v;
  return out;
}
