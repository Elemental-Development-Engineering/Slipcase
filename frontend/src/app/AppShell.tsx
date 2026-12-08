import { queryKeys } from "@/lib/api/query-keys";
import { DisplaySheet } from "@/components/DisplaySheet";
import { ServerUnavailable } from "@/components/ServerUnavailable";
import { SlipcaseMark } from "@/components/SlipcaseMark";
import { useEffect, useId, useReducer, useRef, useState, type ComponentType } from "react";
import { Link, NavLink, Navigate, Outlet, useLocation, useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { BookOpen, BookOpenCheck, ClipboardCheck, LogOut, MapPin, Menu, Plus, ScanBarcode, Settings as SettingsIcon, UserRound } from "lucide-react";
import { api, ok } from "@/lib/api/client";
import { proposalsApi } from "@/lib/api/proposals";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useAuth, useLogout, wasSessionLost } from "@/features/auth/auth";
import { setupLinkHash, useSetupStatus } from "@/features/setup/SetupPage";
import { cn, tapLink } from "@/lib/utils";

const linkClass = ({ isActive }: { isActive: boolean }) =>
  cn("inline-flex min-h-11 min-w-11 items-center justify-center gap-2 rounded-md px-2 text-sm sm:px-3", isActive ? "bg-muted font-medium" : "hover:bg-muted");

interface MenuItem {
  to: string;
  label: string;
  icon: ComponentType<{ className?: string; "aria-hidden"?: boolean }>;
  /** A count shown beside the label (e.g. proposals waiting for review); hidden when 0. */
  count?: number;
}

/**
 * The compact "More" menu (spec: settings tucked away; primary navigation is Library, Scan and
 * Activity). A disclosure, not an ARIA menu: Tab moves through the links, Escape or a click
 * outside closes it and returns focus to the button.
 */
function MoreMenu({ items }: { items: MenuItem[] }) {
  const waiting = items.reduce((n, i) => n + (i.count ?? 0), 0);
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const { pathname } = useLocation();
  const active = items.some((i) => pathname === i.to || pathname.startsWith(`${i.to}/`));
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);
  return (
    <div
      ref={wrap}
      className="relative"
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) {
          setOpen(false);
          button.current?.focus();
        }
      }}
    >
      <button
        ref={button}
        type="button"
        aria-expanded={open}
        aria-controls={listId}
        className={cn(linkClass({ isActive: active || open }), "relative")}
        onClick={() => setOpen(!open)}
      >
        <Menu className="size-4" aria-hidden />
        {/* The name comes from one text node ("More, 1 waiting for review"); the visible "More" and the count
            badge are hidden from it. No aria-label, so the name is always built from what is on the button. */}
        <span className="sr-only">{waiting > 0 ? `More, ${waiting} waiting for review` : "More"}</span>
        <span aria-hidden className="hidden md:inline">
          More
        </span>
        {waiting > 0 && <CountBadge n={waiting} className="absolute right-0 top-0 md:static" />}
      </button>
      {open && (
        <ul id={listId} className="absolute right-0 top-full z-20 mt-1 flex min-w-44 flex-col rounded-md border bg-background p-1 shadow-md">
          {items.map((i) => (
            <li key={i.to}>
              <NavLink to={i.to} className={({ isActive }) => cn("flex min-h-11 items-center gap-2 rounded-md px-3 text-sm", isActive ? "bg-muted font-medium" : "hover:bg-muted")} onClick={() => setOpen(false)}>
                <i.icon className="size-4" aria-hidden /> {i.label}
                {i.count ? (
                  <>
                    <CountBadge n={i.count} className="ml-auto" />
                    <span className="sr-only">, {i.count} waiting</span>
                  </>
                ) : null}
              </NavLink>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function CountBadge({ n, className }: { n: number; className?: string }) {
  return (
    <span aria-hidden className={cn("min-w-5 rounded-full bg-accent px-1.5 text-center text-xs leading-5 font-medium text-accent-foreground", className)}>
      {n > 99 ? "99+" : n}
    </span>
  );
}

/** Gate for authenticated routes: redirect to setup or login (with return path). */
export function RequireAuth() {
  const { me, status, retry } = useAuth();
  const setup = useSetupStatus(status === "success" && !me);
  const location = useLocation();
  if (status === "error") return <ServerUnavailable retry={retry} />;
  if (status === "pending") return <p className="p-6 text-sm text-muted-foreground">Loading…</p>;
  if (!me) {
    if (setup.isError) return <ServerUnavailable retry={() => void setup.refetch()} />;
    if (setup.isPending) return <p className="p-6 text-sm text-muted-foreground">Loading…</p>;
    // Keep a setup link's `#code=…` when the visitor is sent to the setup page.
    if (setup.data?.setup_required) return <Navigate to={{ pathname: "/setup", hash: setupLinkHash(location.hash) }} replace />;
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}${wasSessionLost() ? "&expired=1" : ""}`} replace />;
  }
  return <AppShell />;
}

export function RequireCatalogWrite() {
  const { canWriteCatalog } = useAuth();
  return canWriteCatalog ? <Outlet /> : <Navigate to="/library" replace />;
}

/**
 * The review queue: a direct visit without `proposals:approve` says so instead of redirecting.
 * One proposal (`/review/:id`) is not behind this: its submitter may open it too (R1-06).
 */
export function RequireReview() {
  const { canReview } = useAuth();
  if (canReview) return <Outlet />;
  return (
    <div className="flex flex-col gap-4">
      <h1 className="font-serif text-2xl">Review</h1>
      <Alert variant="warning">You do not have access to review suggested changes. An administrator can turn on reviewing for your account in Settings.</Alert>
      <Link className={`${tapLink} self-start text-sm`} to="/library">
        Back to the library
      </Link>
    </div>
  );
}

/** Proposals waiting for a decision (reviewers only): the queue's `total`, refreshed each minute. */
export const PENDING_COUNT_KEY = queryKeys.proposals.pending;
function usePendingCount(enabled: boolean): number {
  const q = useQuery({
    queryKey: PENDING_COUNT_KEY,
    queryFn: () => proposalsApi.list({ status: "PENDING", limit: 1 }),
    enabled,
    retry: false,
    refetchInterval: 60_000,
  });
  return enabled ? (q.data?.total ?? 0) : 0;
}

export function RequireAdmin() {
  const { isAdmin } = useAuth();
  return isAdmin ? <Outlet /> : <Navigate to="/library" replace />;
}

type DisplaySheetState = { status: "open" } | { status: "closed" };
type DisplaySheetAction = { type: "open" } | { type: "close" };

function displaySheetReducer(_state: DisplaySheetState, action: DisplaySheetAction): DisplaySheetState {
  return action.type === "open" ? { status: "open" } : { status: "closed" };
}

function AppShell() {
  const { me, isAdmin, canWriteCatalog, canReview } = useAuth();
  const pending = usePendingCount(canReview);
  const logout = useLogout();
  const navigate = useNavigate();
  const location = useLocation();
  const initialNotice = (location.state as { notice?: { base_url: string } } | null)?.notice ?? null;
  const [notice, setNotice] = useState(initialNotice);
  const [displaySheet, dispatchDisplaySheet] = useReducer(displaySheetReducer, { status: "closed" });

  // Admins see a banner while no base URL is configured (ADR-0010).
  const settings = useQuery({
    queryKey: queryKeys.settings,
    queryFn: () => ok(api.GET("/api/v1/settings")),
    enabled: isAdmin,
    retry: false,
  });
  const baseUrlItem = settings.data?.base_url;
  const noBaseUrl = isAdmin && baseUrlItem !== undefined && !baseUrlItem.value;

  return (
    <div className="min-h-dvh">
      {/* First stop for keyboard users: skips the header to the page content (WCAG 2.4.1). A script, not a
          #hash link, so the router's URL is untouched. Hidden until it has focus. */}
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:inline-flex focus:min-h-11 focus:min-w-11 focus:items-center focus:rounded-xl focus:border focus:bg-background focus:px-3 focus:text-sm"
        onClick={(e) => {
          e.preventDefault();
          const main = document.getElementById("main");
          main?.focus();
          main?.scrollIntoView?.();
        }}
      >
        Skip to content
      </a>
      <header className="sc-glass sticky top-0 z-10 border-b">
        <div className="mx-auto flex max-w-5xl items-center px-1 py-2 sm:gap-2 sm:px-4">
          <Link to="/library" className="inline-flex min-h-11 min-w-11 items-center justify-center px-1 font-serif text-xl sm:mr-2 sm:px-0">
            <SlipcaseMark className="size-7 sm:hidden" />
            <span className="sr-only sm:not-sr-only">Slipcase</span>
          </Link>
          <nav aria-label="Main" className="flex flex-1 items-center sm:gap-1">
            <NavLink to="/library" className={linkClass}>
              <BookOpen className="size-4" aria-hidden /> <span className="sr-only md:not-sr-only">Library</span>
            </NavLink>
            <NavLink to="/activity" className={linkClass}>
              <BookOpenCheck className="size-4" aria-hidden /> <span className="sr-only md:not-sr-only">Activity</span>
            </NavLink>
            {canWriteCatalog && (
              <NavLink to="/add" className={linkClass}>
                <Plus className="size-4" aria-hidden /> <span className="sr-only md:not-sr-only">Add</span>
              </NavLink>
            )}
            {canWriteCatalog && (
              <NavLink to="/scan" className={linkClass}>
                <ScanBarcode className="size-4" aria-hidden /> <span className="sr-only md:not-sr-only">Scan</span>
              </NavLink>
            )}
            <MoreMenu
              items={[
                ...(canReview ? [{ to: "/review", label: "Review", icon: ClipboardCheck, count: pending }] : []),
                ...(canWriteCatalog ? [{ to: "/places", label: "Places", icon: MapPin }] : []),
                ...(isAdmin ? [{ to: "/settings", label: "Settings", icon: SettingsIcon }] : []),
                { to: "/account", label: "Account", icon: UserRound },
              ]}
            />
          </nav>
          <Button
            variant="ghost"
            size="sm"
            className="shrink-0 whitespace-nowrap px-2 sm:px-3"
            aria-label={`Sign out ${me?.user?.display_name ?? ""}`.trim()}
            onClick={async () => {
              await logout();
              navigate("/login", { replace: true });
            }}
          >
            <LogOut className="size-4" aria-hidden />
            <span className="hidden sm:inline">Sign out</span>
          </Button>
        </div>
      </header>

      <div className="mx-auto flex max-w-5xl flex-col gap-4 px-4 py-6">
        {notice && (
          <Alert>
            <p>
              Base URL set to <code>{notice.base_url}</code> from your sign-in.{" "}
              <Link className={tapLink} to="/settings">
                Change it
              </Link>
            </p>
            <button
              type="button"
              className="mt-2 min-h-11 underline"
              onClick={() => {
                setNotice(null);
                navigate(location.pathname + location.search, { replace: true, state: null });
              }}
            >
              Dismiss
            </button>
          </Alert>
        )}
        {noBaseUrl && !notice && (
          <Alert variant="warning">
            No base URL is configured yet, so links shared with agents and other devices may be wrong.{" "}
            <Link className={tapLink} to="/settings">
              Set the base URL
            </Link>
          </Alert>
        )}
        <main id="main" tabIndex={-1} className="outline-none">
          <Outlet />
        </main>
        <footer className="flex flex-wrap items-center justify-between gap-x-3 border-t pt-4 text-xs text-muted-foreground">
          <Link className="inline-flex min-h-11 items-center underline" to="/about/data-sources">
            About data sources
          </Link>
          <button
            type="button"
            aria-haspopup="dialog"
            className="min-h-11 min-w-11 underline"
            onClick={() => dispatchDisplaySheet({ type: "open" })}
          >
            Display preferences
          </button>
        </footer>
      </div>
      <DisplaySheet open={displaySheet.status === "open"} onClose={() => dispatchDisplaySheet({ type: "close" })} />
    </div>
  );
}
