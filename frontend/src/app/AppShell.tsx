import { useId, useReducer, useRef, useState, type Ref } from "react";
import { Link, NavLink, Navigate, Outlet, matchPath, useLocation, useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import {
  ArrowLeft, BookOpen, BookOpenCheck, ClipboardCheck, Ellipsis, House, Info, LogOut, MapPin,
  Palette, PanelLeftClose, PanelLeftOpen, Plus, ScanBarcode, Settings as SettingsIcon, UserRound, type LucideIcon,
} from "lucide-react";
import { DisplaySheet } from "@/components/DisplaySheet";
import { ServerUnavailable } from "@/components/ServerUnavailable";
import { SlipcaseMark } from "@/components/SlipcaseMark";
import { Alert } from "@/components/ui/alert";
import { Sheet } from "@/components/ui/sheet";
import { useAuth, useLogout, wasSessionLost } from "@/features/auth/auth";
import { setupLinkHash, useSetupStatus } from "@/features/setup/SetupPage";
import { api, ok } from "@/lib/api/client";
import { proposalsApi } from "@/lib/api/proposals";
import { queryKeys } from "@/lib/api/query-keys";
import { useDisplay } from "@/lib/display";
import { useIsDesktop } from "@/lib/use-media-query";
import { cn, tapLink } from "@/lib/utils";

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

type ShellOverlay = { kind: "closed" } | { kind: "more" } | { kind: "display" };
type ShellState = { overlay: ShellOverlay; pathname: string; isDesktop: boolean };
type ShellEvent =
  | { type: "open"; overlay: Exclude<ShellOverlay, { kind: "closed" }> }
  | { type: "close" }
  | { type: "navigation_changed"; pathname: string; isDesktop: boolean };

function shellReducer(state: ShellState, event: ShellEvent): ShellState {
  switch (event.type) {
    case "open":
      return { ...state, overlay: event.overlay };
    case "close":
      return { ...state, overlay: { kind: "closed" } };
    case "navigation_changed":
      return {
        pathname: event.pathname,
        isDesktop: event.isDesktop,
        overlay: state.overlay.kind === "more" ? { kind: "closed" } : state.overlay,
      };
  }
}

type NavItem = { to: string; label: string; icon: LucideIcon; count?: number };

const home: NavItem = { to: "/", label: "Home", icon: House };
const library: NavItem = { to: "/library", label: "Library", icon: BookOpen };
const activity: NavItem = { to: "/activity", label: "Activity", icon: BookOpenCheck };
const add: NavItem = { to: "/add", label: "Add", icon: Plus };
const scan: NavItem = { to: "/scan", label: "Scan", icon: ScanBarcode };
const review: NavItem = { to: "/review", label: "Review", icon: ClipboardCheck };
const places: NavItem = { to: "/places", label: "Places", icon: MapPin };
const settingsItem: NavItem = { to: "/settings", label: "Settings", icon: SettingsIcon };
const account: NavItem = { to: "/account", label: "Account", icon: UserRound };
const about: NavItem = { to: "/about/data-sources", label: "About data sources", icon: Info };

const secondaryRoutes = [
  { path: "/works/*", title: "Title details", back: library },
  { path: "/releases/*", title: "Release details", back: library },
  { path: "/holdings/*", title: "Copy details", back: library },
  { path: "/locations/*", title: "Location", back: places },
  { path: "/providers/*", title: "Digital provider", back: { ...places, to: "/places?tab=providers" } },
  { path: "/places", title: "Places", back: home },
  { path: "/activity/sessions/*", title: "Activity session", back: activity },
  { path: "/review/:id", title: "Suggested changes", back: review },
  { path: "/review/*", title: "Review", back: home },
  { path: "/settings/people", title: "People and accounts", back: { ...settingsItem, to: "/settings?tab=people" } },
  { path: "/settings/users/:id", title: "Account settings", back: { to: "/settings/people", label: "People and accounts" } },
  { path: "/settings/agents/:id", title: "Agent settings", back: { to: "/settings/agents", label: "Agents" } },
  { path: "/settings/agents", title: "Agents", back: { ...settingsItem, to: "/settings?tab=people" } },
  { path: "/settings/*", title: "Settings", back: home },
  { path: "/account", title: "Account", back: home },
  { path: "/about/*", title: "About data sources", back: home },
  { path: "/help/*", title: "Help", back: home },
];

const chromeAction = "inline-flex size-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground";
const navRow = "flex min-h-11 min-w-11 items-center gap-3 rounded-xl px-3 text-start text-sm hover:bg-muted";
const activeRow = "bg-accent-soft font-medium text-accent";
const tabClass = "relative flex min-h-12 min-w-11 flex-col items-center justify-center gap-0.5 rounded-xl px-1 text-xs leading-4 hover:bg-muted";

function Brand({ collapsed = false }: { collapsed?: boolean }) {
  return (
    <Link
      to="/"
      title={collapsed ? "Slipcase" : undefined}
      className={cn("inline-flex min-h-11 min-w-11 items-center gap-2 rounded-lg px-1 font-serif text-xl font-semibold", collapsed && "justify-center")}
    >
      <SlipcaseMark className="size-7 shrink-0" />
      <span className={collapsed ? "sr-only" : undefined}>Slipcase</span>
    </Link>
  );
}

function ShellLink({ item, collapsed = false, onClick }: { item: NavItem; collapsed?: boolean; onClick?: () => void }) {
  return (
    <NavLink
      to={item.to}
      end={item.to === "/"}
      onClick={onClick}
      title={collapsed ? item.label : undefined}
      className={({ isActive }) => cn(navRow, isActive && activeRow, collapsed && "relative justify-center px-0")}
    >
      <item.icon className="size-5 shrink-0" aria-hidden />
      <span className={collapsed ? "sr-only" : "min-w-0"}>{item.label}</span>
      {!!item.count && (
        <>
          <CountBadge n={item.count} className={collapsed ? "absolute -right-1 top-0" : "ml-auto"} />
          <span className="sr-only">, {item.count} waiting</span>
        </>
      )}
    </NavLink>
  );
}

function DisplayTrigger({ iconOnly, mobile, buttonRef, onClick }: { iconOnly: boolean; mobile?: boolean; buttonRef: Ref<HTMLButtonElement>; onClick: () => void }) {
  return (
    <button
      ref={buttonRef}
      type="button"
      aria-label="Display preferences"
      aria-haspopup="dialog"
      title={iconOnly ? "Display preferences" : undefined}
      className={cn(mobile ? chromeAction : navRow, iconOnly && "justify-center px-0")}
      onClick={onClick}
    >
      <Palette className="size-5 shrink-0" aria-hidden />
      {!iconOnly && "Display"}
    </button>
  );
}

function SignOut({ name, collapsed = false, onClick }: { name?: string; collapsed?: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={name ? `Sign out ${name}` : "Sign out"}
      title={collapsed ? "Sign out" : undefined}
      className={cn(navRow, collapsed && "justify-center px-0")}
      onClick={onClick}
    >
      <LogOut className="size-5 shrink-0" aria-hidden />
      {!collapsed && "Sign out"}
    </button>
  );
}

function MobileTab({ item }: { item: NavItem }) {
  return (
    <NavLink
      to={item.to}
      end={item.to === "/"}
      className={({ isActive }) => cn(tabClass, isActive ? "font-semibold text-accent" : "text-muted-foreground")}
    >
      <span className={item === scan ? "-mt-2 flex h-8 w-11 items-center justify-center rounded-xl bg-accent text-accent-foreground shadow-sm" : undefined}>
        <item.icon className="size-5" aria-hidden />
      </span>
      {item.label}
    </NavLink>
  );
}

function AppShell() {
  const { me, isAdmin, canWriteCatalog, canReview } = useAuth();
  const { preferences: { sidebarCollapsed }, dispatch: dispatchDisplay } = useDisplay();
  const isDesktop = useIsDesktop();
  const pending = usePendingCount(canReview);
  const logout = useLogout();
  const navigate = useNavigate();
  const location = useLocation();
  const { pathname } = location;
  const initialNotice = (location.state as { notice?: { base_url: string } } | null)?.notice ?? null;
  const [notice, setNotice] = useState(initialNotice);
  const [shell, dispatchShell] = useReducer(shellReducer, { pathname, isDesktop, overlay: { kind: "closed" } });
  const moreTrigger = useRef<HTMLButtonElement>(null);
  const displayTrigger = useRef<HTMLButtonElement>(null);
  const accountDescriptionId = useId();

  // Close More before committing a pathname or layout change, including browser history traversal.
  if (shell.pathname !== pathname || shell.isDesktop !== isDesktop) {
    dispatchShell({ type: "navigation_changed", pathname, isDesktop });
  }

  const { overlay } = shell;
  const closeOverlay = () => dispatchShell({ type: "close" });
  const openDisplay = () => dispatchShell({ type: "open", overlay: { kind: "display" } });
  const user = me?.user;
  const signOut = async () => {
    await logout();
    navigate("/login", { replace: true });
  };
  const reviewItem = { ...review, count: pending };
  const secondary = [
    ...(canReview ? [reviewItem] : []),
    ...(canWriteCatalog ? [places] : []),
    ...(isAdmin ? [settingsItem] : []),
  ];
  const mobilePage = secondaryRoutes.find(({ path }) => matchPath(path, pathname));
  const back = mobilePage?.back;
  const backTarget = (back === review && !canReview) ? home : (back === places && !canWriteCatalog) ? library : back;
  const SidebarToggle = sidebarCollapsed ? PanelLeftOpen : PanelLeftClose;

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
    <div className={cn("min-h-dvh", isDesktop && "flex")}>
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

      {isDesktop ? (
        <aside className={cn("sticky top-0 flex h-dvh shrink-0 flex-col gap-3 self-start overflow-y-auto border-r bg-card px-3 py-4", sidebarCollapsed ? "w-[72px]" : "w-60")}>
          <div className={cn("flex items-center justify-between", sidebarCollapsed && "flex-col gap-2")}>
            <Brand collapsed={sidebarCollapsed} />
            <button
              type="button"
              aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              aria-expanded={!sidebarCollapsed}
              title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              className={chromeAction}
              onClick={() => dispatchDisplay({ type: "toggle_sidebar" })}
            >
              <SidebarToggle className="size-5" aria-hidden />
            </button>
          </div>
          <nav aria-label="Main" className="flex flex-col gap-1">
            {[home, library, activity, ...(canWriteCatalog ? [add, scan] : [])].map((item) => (
              <ShellLink key={item.to} item={item} collapsed={sidebarCollapsed} />
            ))}
            <div className="mt-2 flex flex-col gap-1 border-t pt-3">
              {[...secondary, account].map((item) => <ShellLink key={item.to} item={item} collapsed={sidebarCollapsed} />)}
            </div>
          </nav>
          <footer className="mt-auto flex flex-col gap-1 border-t pt-3 text-muted-foreground">
            <DisplayTrigger iconOnly={sidebarCollapsed} buttonRef={displayTrigger} onClick={openDisplay} />
            <ShellLink item={about} collapsed={sidebarCollapsed} />
            <SignOut name={user?.display_name} collapsed={sidebarCollapsed} onClick={signOut} />
          </footer>
        </aside>
      ) : (
        <header className="sc-glass sticky top-0 z-10 border-b">
          <div className="mx-auto flex max-w-5xl items-center justify-between gap-2 px-2 py-1 sm:px-4">
            {mobilePage && backTarget ? (
              <div className="flex min-w-0 items-center gap-1">
                <Link to={backTarget.to} aria-label={`Back to ${backTarget.label}`} className={chromeAction}>
                  <ArrowLeft className="size-5" aria-hidden />
                </Link>
                <span className="truncate font-serif text-lg font-semibold">{mobilePage.title}</span>
              </div>
            ) : <Brand />}
            <div className="flex shrink-0 items-center gap-1">
              {canWriteCatalog && !matchPath("/add", pathname) && (
                <Link to="/add" aria-label="Add" className={chromeAction}><Plus className="size-5" aria-hidden /></Link>
              )}
              <DisplayTrigger mobile iconOnly buttonRef={displayTrigger} onClick={openDisplay} />
            </div>
          </div>
        </header>
      )}

      <div className={cn("min-w-0 flex-1", !isDesktop && "pb-24 pb-[calc(6rem+env(safe-area-inset-bottom))]")}>
        <div className="mx-auto flex max-w-5xl flex-col gap-4 px-4 py-6 md:px-6 md:py-8">
          {notice && (
            <Alert>
              <p>
                Base URL set to <code className="wrap-anywhere">{notice.base_url}</code> from your sign-in.{" "}
                <Link className={tapLink} to="/settings">Change it</Link>
              </p>
              <button
                type="button"
                className="mt-2 min-h-11 min-w-11 underline"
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
              <Link className={tapLink} to="/settings">Set the base URL</Link>
            </Alert>
          )}
          <main id="main" tabIndex={-1} className="min-w-0 scroll-mt-14 outline-none">
            <Outlet context={{ pending }} />
          </main>
        </div>
      </div>

      {!isDesktop && (
        <nav aria-label="Main" className="fixed inset-x-0 bottom-0 z-20 border-t sc-glass pb-safe">
          <div className={cn("mx-auto grid max-w-md gap-0.5 px-2 pt-1", canWriteCatalog ? "grid-cols-5" : "grid-cols-4")}>
            {[home, library, ...(canWriteCatalog ? [scan] : []), activity].map((item) => <MobileTab key={item.to} item={item} />)}
            <button
              ref={moreTrigger}
              type="button"
              aria-haspopup="dialog"
              aria-expanded={overlay.kind === "more"}
              aria-label={pending > 0 ? `More, ${pending} waiting for review` : "More"}
              className={cn(tabClass, overlay.kind === "more" ? activeRow : "text-muted-foreground")}
              onClick={() => dispatchShell({ type: "open", overlay: { kind: "more" } })}
            >
              <Ellipsis className="size-5" aria-hidden />
              More
              {pending > 0 && <CountBadge n={pending} className="absolute right-0 top-0" />}
            </button>
          </div>
        </nav>
      )}

      <Sheet
        open={overlay.kind === "more"}
        onClose={closeOverlay}
        fallbackFocus={moreTrigger}
        title="More"
        footer={
          <div className="flex flex-wrap items-center justify-between gap-x-2">
            <Link to={about.to} className={cn(tapLink, "text-sm")} onClick={closeOverlay}>{about.label}</Link>
            <SignOut name={user?.display_name} onClick={signOut} />
          </div>
        }
      >
        <div className="flex flex-col gap-1">
          {canReview && <ShellLink item={reviewItem} onClick={closeOverlay} />}
          {canWriteCatalog && <ShellLink item={{ ...add, label: "Add title manually" }} onClick={closeOverlay} />}
          {canWriteCatalog && <ShellLink item={places} onClick={closeOverlay} />}
          {isAdmin && <ShellLink item={settingsItem} onClick={closeOverlay} />}
          <button type="button" className={navRow} aria-haspopup="dialog" onClick={openDisplay}>
            <Palette className="size-5 shrink-0" aria-hidden />
            Display preferences
          </button>
          <NavLink
            to={account.to}
            aria-label="Account"
            aria-describedby={user ? accountDescriptionId : undefined}
            className={({ isActive }) => cn(navRow, isActive && activeRow)}
            onClick={closeOverlay}
          >
            <UserRound className="size-5 shrink-0" aria-hidden />
            <span className="min-w-0 py-1">
              <span className="block">Account</span>
              {user && <span id={accountDescriptionId} className="block text-xs text-muted-foreground wrap-anywhere">{user.display_name} · {user.role}</span>}
            </span>
          </NavLink>
        </div>
      </Sheet>
      <DisplaySheet open={overlay.kind === "display"} onClose={closeOverlay} fallbackFocus={displayTrigger} />
    </div>
  );
}
