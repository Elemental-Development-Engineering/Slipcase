import { useId } from "react";
import { FilterChip } from "@/components/ui/chip";
import { Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EVERYONE, type Profile } from "./profiles";

type ProfilePickerProps = {
  label: string;
  profiles: Profile[];
  value: string;
  onChange: (v: string) => void;
  /** Offer the household view (every permitted person). */
  everyone?: boolean;
};

const profileLabel = (p: Profile) => p.display_name + (p.inactive ? " (inactive)" : p.permission === "view" ? " (view only)" : "");

/** The profile switch control. Options are only the given (permitted) profiles. */
export function ProfileSelect({ label, profiles, value, onChange, everyone = false }: ProfilePickerProps) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1.5 sm:max-w-xs">
      <Label htmlFor={id}>{label}</Label>
      <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        {everyone && <option value={EVERYONE}>Everyone (household)</option>}
        {profiles.map((p) => (
          <option key={p.person_id} value={p.person_id}>
            {profileLabel(p)}
          </option>
        ))}
      </Select>
    </div>
  );
}

export function ProfilePills({ label, profiles, value, onChange, everyone = false }: ProfilePickerProps) {
  const options = [
    ...(everyone ? [{ id: EVERYONE, label: "Everyone (household)" }] : []),
    ...profiles.map((p) => ({ id: p.person_id, label: profileLabel(p) })),
  ];
  return (
    <div role="group" aria-label={label} className="no-scrollbar flex gap-1.5 overflow-x-auto py-0.5">
      {options.map((option) => (
        <FilterChip key={option.id} active={value === option.id} className="shrink-0 focus-visible:-outline-offset-2" onClick={() => onChange(option.id)}>
          {option.label}
        </FilterChip>
      ))}
    </div>
  );
}
