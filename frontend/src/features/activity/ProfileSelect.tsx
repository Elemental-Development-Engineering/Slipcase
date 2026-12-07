import { useId } from "react";
import { Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EVERYONE, type Profile } from "./profiles";

/** The profile switch control. Options are only the given (permitted) profiles. */
export function ProfileSelect({
  label,
  profiles,
  value,
  onChange,
  everyone = false,
}: {
  label: string;
  profiles: Profile[];
  value: string;
  onChange: (v: string) => void;
  /** Offer the household view (every permitted person). */
  everyone?: boolean;
}) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1.5 sm:max-w-xs">
      <Label htmlFor={id}>{label}</Label>
      <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        {everyone && <option value={EVERYONE}>Everyone (household)</option>}
        {profiles.map((p) => (
          <option key={p.person_id} value={p.person_id}>
            {p.display_name}
            {p.inactive ? " (inactive)" : p.permission === "view" ? " (view only)" : ""}
          </option>
        ))}
      </Select>
    </div>
  );
}
