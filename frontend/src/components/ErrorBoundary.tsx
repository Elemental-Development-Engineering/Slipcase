import { Component, lazy, Suspense, useState, type ComponentType, type ReactNode } from "react";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";

export class ErrorBoundary extends Component<{ children: ReactNode; onRetry?: () => void }, { status: "ready" | "failed" }> {
  state: { status: "ready" | "failed" } = { status: "ready" };

  static getDerivedStateFromError() {
    return { status: "failed" };
  }

  render() {
    if (this.state.status === "ready") return this.props.children;
    return (
      <Alert variant="danger" className="m-4">
        <h2 className="font-medium">This page could not be displayed.</h2>
        <p>Try again, or reload to get the latest version.</p>
        <div className="mt-2 flex gap-2">
          <Button onClick={() => {
            this.props.onRetry?.();
            this.setState({ status: "ready" });
          }}>Retry</Button>
          <Button variant="outline" onClick={() => window.location.reload()}>Reload</Button>
        </div>
      </Alert>
    );
  }
}

/** React.lazy remembers a rejected import. A retry needs a fresh lazy component. */
export function LazyRoute({ load }: { load: () => Promise<{ default: ComponentType }> }) {
  const [Page, setPage] = useState(() => lazy(load));
  return (
    <ErrorBoundary onRetry={() => setPage(() => lazy(load))}>
      <Suspense fallback={<p className="text-sm text-muted-foreground">Loading…</p>}><Page /></Suspense>
    </ErrorBoundary>
  );
}
