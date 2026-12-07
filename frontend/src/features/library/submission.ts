import { useReducer } from "react";
import { NETWORK_ERROR_MESSAGE } from "@/lib/api/client";

export interface DuplicateMatch {
  release_id: string;
  owned_count?: number;
}

type Submission<Result, Retry> =
  | { status: "idle" | "submitting" }
  | { status: "duplicate_warning"; matches: DuplicateMatch[] }
  | { status: "validation_error"; fields: Record<string, string>; messages: string[] }
  | { status: "network_error"; retry: Retry }
  | { status: "submitted"; result: Result };

const emptyFields: Record<string, string> = {};

export function useSubmission<Result, Retry = undefined>() {
  type State = Submission<Result, Retry>;
  const [state, dispatch] = useReducer((current: State, next: State): State => {
    if (next.status === "idle" && current.status === "submitting") return current;
    if (next.status === "submitted" || next.status === "network_error" || next.status === "duplicate_warning") {
      return current.status === "submitting" ? next : current;
    }
    return next;
  }, { status: "idle" });
  return {
    state, dispatch,
    edit: () => dispatch({ status: "idle" }),
    invalid: (fields: Record<string, string>, messages: string[] = []) => dispatch({ status: "validation_error", fields, messages }),
    busy: state.status === "submitting",
    errors: state.status === "validation_error" ? state.fields : emptyFields,
    formErrors: state.status === "network_error" ? [NETWORK_ERROR_MESSAGE] : state.status === "validation_error" ? state.messages : [],
    duplicates: state.status === "duplicate_warning" ? state.matches : null,
  };
}
