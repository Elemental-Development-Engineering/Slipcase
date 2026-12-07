import { queryKeys } from "@/lib/api/query-keys";
import { createContext, useContext, useEffect, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { bindSessionUser, clearSessionForLogout, unbindSessionUser } from "@/features/scan/session";
import { api, ApiError, ok, setCsrfToken, setUnauthorizedHandler, type Schemas } from "@/lib/api/client";

export type Me = Schemas["Me"];
export type AuthResponse = Schemas["AuthResponse"];

let sessionLost = false;
/** True once a 401 dropped a live session (so the login page can say "expired"). */
export function wasSessionLost(): boolean {
  return sessionLost;
}

export const meKey = queryKeys.me;

export async function fetchMe(): Promise<Me | null> {
  try {
    const me = await ok(api.GET("/api/v1/auth/me"));
    setCsrfToken(me.csrf_token ?? null);
    return me;
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) {
      setCsrfToken(null);
      return null;
    }
    throw e;
  }
}

interface AuthState {
  me: Me | null;
  isAdmin: boolean;
  /** Holds `catalog:write` (editors and admins): may manage places and formats. */
  canWriteCatalog: boolean;
  /** Holds `proposals:approve` (admins, and editors with `can_review`): may decide proposals. */
  canReview: boolean;
  status: "pending" | "error" | "success";
  retry: () => void;
}

const AuthContext = createContext<AuthState>({ me: null, isAdmin: false, canWriteCatalog: false, canReview: false, status: "pending", retry: () => {} });

export function AuthProvider({ children }: { children: ReactNode }) {
  const q = useQuery({ queryKey: meKey, queryFn: fetchMe, networkMode: "always", staleTime: 60_000, retry: false });
  const me = q.data ?? null;
  const userId = me?.user?.id ?? null;
  useEffect(() => {
    if (userId) bindSessionUser(userId);
  }, [userId]);
  return (
    <AuthContext.Provider
      value={{
        me,
        isAdmin: me?.user?.role === "admin",
        canWriteCatalog: me?.effective_scopes.includes("catalog:write") ?? false,
        canReview: me?.effective_scopes.includes("proposals:approve") ?? false,
        status: q.status,
        retry: () => void q.refetch(),
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthState {
  return useContext(AuthContext);
}

/** After login or setup: remember the CSRF token and refresh `me`. */
export function useEstablishSession() {
  const qc = useQueryClient();
  return async (res: AuthResponse) => {
    sessionLost = false;
    setCsrfToken(res.csrf_token);
    await qc.invalidateQueries({ queryKey: meKey, refetchType: "none" });
    await qc.fetchQuery({ queryKey: meKey, queryFn: fetchMe, networkMode: "always", staleTime: 0, retry: false });
  };
}

export function useLogout() {
  const qc = useQueryClient();
  return async () => {
    try {
      await api.POST("/api/v1/auth/logout");
    } finally {
      setCsrfToken(null);
      clearSessionForLogout();
      // Null `me` on the live query first (its observer re-renders the gate), then drop every other
      // cached response. `qc.clear()` would detach the observer from the `me` query, leaving the
      // signed-out user's identity on screen until something else re-rendered the provider.
      qc.setQueryData(meKey, null);
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== meKey[0] });
    }
  };
}

/** Wire the global 401 handler to the cache so protected routes bounce to /login. */
export function useSessionExpiry() {
  const qc = useQueryClient();
  useEffect(() => {
    setUnauthorizedHandler(() => {
      sessionLost = true;
      setCsrfToken(null);
      unbindSessionUser();
      qc.setQueryData(meKey, null);
    });
    return () => setUnauthorizedHandler(null);
  }, [qc]);
}
