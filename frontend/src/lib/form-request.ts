import { useReducer } from "react";

type FormRequest<Result, Confirmation> =
  | { status: "editing" | "submitting" }
  | { status: "confirm"; value: Confirmation }
  | { status: "failed"; message: string | null; fields: Record<string, string> }
  | { status: "saved"; result: Result };

export function useFormRequest<Result = void, Confirmation = never>() {
  type State = FormRequest<Result, Confirmation>;
  const [state, dispatch] = useReducer((current: State, next: State) => {
    if (next.status === "saved" && current.status !== "submitting") return current;
    if (next.status === "editing" && current.status === "submitting") return current;
    return next;
  }, { status: "editing" });

  return {
    state,
    busy: state.status === "submitting",
    error: state.status === "failed" ? state.message : null,
    fields: state.status === "failed" ? state.fields : {},
    begin: () => dispatch({ status: "submitting" }),
    reset: () => dispatch({ status: "editing" }),
    confirm: (value: Confirmation) => dispatch({ status: "confirm", value }),
    fail: (message: string | null, fields: Record<string, string> = {}) => dispatch({ status: "failed", message, fields }),
    succeed: (result: Result) => dispatch({ status: "saved", result }),
  };
}
