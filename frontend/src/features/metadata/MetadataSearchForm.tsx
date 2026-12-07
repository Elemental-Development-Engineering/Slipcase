import { queryKeys } from "@/lib/api/query-keys";
import { useReducer, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/field";
import { ApiError, NETWORK_ERROR_MESSAGE } from "@/lib/api/client";
import { metadata, type Candidate, type MetadataSearchRequest } from "@/lib/api/metadata";
import { WORK_TYPES } from "@/lib/labels";
import type { WarningModel, WorkType } from "@/lib/api/types";
import { providerUnavailableMessage } from "./useEnrich";
import { providerNotice, ProviderNoticeView, type ProviderNotice } from "./provider-errors";

export interface SearchSeed {
  query: string;
  type: WorkType | "";
  creator: string;
  year: string;
}

export interface SearchOutcome {
  candidates: Candidate[];
  warnings: WarningModel[];
  providers: string[];
}

/** Manual title/author/year/type search across the enabled providers (`POST /metadata/search`). */
export function MetadataSearchForm({ seed, onResults }: { seed: SearchSeed; onResults: (o: SearchOutcome) => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState(seed);
  type Search = { status: "idle" | "searching" } | { status: "invalid"; fields: Record<string, string> } | { status: "error"; message: string; notice?: ProviderNotice | null };
  const [state, dispatch] = useReducer((_: Search, next: Search) => next, { status: "idle" });
  const busy = state.status === "searching";
  const fieldError = state.status === "invalid" ? state.fields : {};

  async function submit(e: FormEvent) {
    e.preventDefault();
    const errs: Record<string, string> = {};
    if (f.query.trim() === "") errs["query"] = "Enter a title to search for.";
    const year = f.year.trim() === "" ? null : Number(f.year.trim());
    if (year !== null && !(Number.isInteger(year) && year >= 1000 && year <= 2999)) errs["year"] = "Enter a four-digit year, or leave it empty.";
    if (busy) return;
    if (Object.keys(errs).length) return dispatch({ status: "invalid", fields: errs });
    const body: MetadataSearchRequest = {
      query: f.query.trim(),
      limit: 10,
      ...(f.type && { type: f.type as "BOOK" | "FILM" | "TV_SERIES" }),
      ...(f.creator.trim() && { creator: f.creator.trim() }),
      ...(year !== null && { year }),
    };
    dispatch({ status: "searching" });
    try {
      const res = await metadata.search(body);
      dispatch({ status: "idle" });
      onResults({ candidates: res.candidates, warnings: res.warnings, providers: res.providers });
      void qc.invalidateQueries({ queryKey: queryKeys.candidates.all });
    } catch (err) {
      if (!(err instanceof ApiError)) dispatch({ status: "error", message: NETWORK_ERROR_MESSAGE });
      else if (err.status === 503 || err.status === 429) {
        dispatch({ status: "error", message: providerUnavailableMessage(err), notice: err.status === 503 ? providerNotice(err.details) : null });
      }
      else if (err.fieldIssues.length) dispatch({ status: "invalid", fields: Object.fromEntries(err.fieldIssues.map((i) => [i.field, i.message])) });
      else dispatch({ status: "error", message: err.message });

    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} noValidate aria-label="Search metadata providers" className="flex flex-col gap-3 rounded-md border bg-card p-4">
      {state.status === "error" && <Alert variant="warning">{state.notice ? <ProviderNoticeView notice={state.notice} /> : state.message}</Alert>}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Title" error={fieldError["query"]}>
          {(p) => <Input {...p} value={f.query} onChange={(e) => setF({ ...f, query: e.target.value })} autoComplete="off" />}
        </Field>
        <Field label="Author or director" error={fieldError["creator"]}>
          {(p) => <Input {...p} value={f.creator} onChange={(e) => setF({ ...f, creator: e.target.value })} autoComplete="off" />}
        </Field>
        <Field label="Year" error={fieldError["year"]}>
          {(p) => <Input {...p} inputMode="numeric" value={f.year} onChange={(e) => setF({ ...f, year: e.target.value })} />}
        </Field>
        <Field label="Type" error={fieldError["type"]}>
          {(p) => (
            <Select {...p} value={f.type} onChange={(e) => setF({ ...f, type: e.target.value as WorkType | "" })}>
              <option value="">Any</option>
              {WORK_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <Button type="submit" className="self-start" disabled={busy}>
        {busy ? "Searching…" : "Search"}
      </Button>
    </form>
  );
}
