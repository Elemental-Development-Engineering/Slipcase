import { useCallback, useEffect, useMemo, useRef } from "react";
import { useLocation, useNavigate } from "react-router";

/**
 * Query-string state for a page. Equivalent to the router's `useSearchParams`, which is avoided
 * because its bundled dev-warning text contains a third-party URL and `check:assets` forbids those.
 * Successive updates in one tick compose (the ref holds the latest value).
 */
export function useUrlParams(): [URLSearchParams, (update: (cur: URLSearchParams) => URLSearchParams, opts?: { replace?: boolean }) => void] {
  const { search } = useLocation();
  const navigate = useNavigate();
  const latest = useRef(search);
  useEffect(() => {
    latest.current = search;
  }, [search]);
  const params = useMemo(() => new URLSearchParams(search), [search]);
  const set = useCallback(
    (update: (cur: URLSearchParams) => URLSearchParams, opts?: { replace?: boolean }) => {
      const next = update(new URLSearchParams(latest.current));
      const text = next.toString();
      latest.current = text ? `?${text}` : "";
      void navigate({ search: latest.current }, { replace: opts?.replace ?? false });
    },
    [navigate],
  );
  return [params, set];
}
