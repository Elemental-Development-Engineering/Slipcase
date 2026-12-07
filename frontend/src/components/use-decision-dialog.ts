import { useReducer } from "react";

type Request<Failure> = { status: "editing" | "submitting" } | { status: "error"; failure: Failure };
type DialogState<Kind extends string, Failure> = { kind: "closed" } | { kind: Kind; reason: string; request: Request<Failure> };
type Action<Kind, Failure> =
  | { type: "open"; kind: Kind }
  | { type: "edit"; reason: string }
  | { type: "close" | "submit" | "success" }
  | { type: "error"; failure: Failure };

export function useDecisionDialog<Kind extends string, Failure>() {
  type State = DialogState<Kind, Failure>;
  function transition(state: State, action: Action<Kind, Failure>): State {
    if (action.type === "open" && state.kind === "closed") {
      return { kind: action.kind, reason: "", request: { status: "editing" } };
    }
    if (!("request" in state)) return state;
    switch (action.type) {
      case "close": return state.request.status === "submitting" ? state : { kind: "closed" };
      case "success": return { kind: "closed" };
      case "submit": return { ...state, request: { status: "submitting" } };
      case "error": return { ...state, request: { status: "error", failure: action.failure } };
      case "edit": return state.request.status === "submitting" ? state : { ...state, reason: action.reason, request: { status: "editing" } };
      default: return state;
    }
  }
  const [state, dispatch] = useReducer(transition, { kind: "closed" });
  return { state, dispatch };
}
