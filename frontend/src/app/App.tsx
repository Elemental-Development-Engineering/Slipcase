import { ErrorBoundary, LazyRoute } from "@/components/ErrorBoundary";
import { Route, Routes } from "react-router";
import { AuthProvider, useSessionExpiry } from "@/features/auth/auth";
import { LoginPage } from "@/features/auth/LoginPage";
import { SetupPage } from "@/features/setup/SetupPage";
import { HomePage } from "@/features/home/HomePage";
import { LibraryPage } from "@/features/library/LibraryPage";
import { AddPage } from "@/features/library/AddPage";
import { WorkPage } from "@/features/library/WorkPage";
import { ReleasePage } from "@/features/library/ReleasePage";
import { HoldingPage } from "@/features/library/HoldingPage";
import { LocationPage, ProviderPage } from "@/features/places/PlacePages";
import { PlacesPage } from "@/features/places/PlacesPage";
import { DataSourcesPage } from "@/features/about/DataSourcesPage";
import { HttpsHelpPage } from "@/features/help/HttpsHelpPage";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { PeopleAdminPage, UserAdminPage } from "@/features/settings/PeopleAdmin";
import { AgentAdminPage, AgentsAdminPage } from "@/features/settings/AgentsAdmin";
import { ActivityPage } from "@/features/activity/ActivityPage";
import { SessionPage } from "@/features/activity/SessionPage";
import { AccountPage } from "@/features/account/AccountPage";
import { ReviewListPage } from "@/features/review/ReviewListPage";
import { ReviewPage } from "@/features/review/ReviewPage";
import { DisplayProvider } from "@/lib/display";
import { RequireAdmin, RequireAuth, RequireCatalogWrite, RequireReview } from "./AppShell";
import { HostNotAllowedNotice } from "./HostNotAllowed";

// Lazy: keeps the scanner (and its wasm decoder) out of the main chunk.
const loadScanPage = () => import("@/features/scan/ScanPage").then((m) => ({ default: m.ScanPage }));

function NotFound() {
  return (
    <div className="flex flex-col gap-2">
      <h1 className="font-serif text-2xl">Page not found</h1>
      <p className="text-muted-foreground">That page does not exist.</p>
    </div>
  );
}

/** The caller provides the Router and QueryClientProvider. */
export function App() {
  return (
    <ErrorBoundary>
      <DisplayProvider>
        <AppRoutes />
      </DisplayProvider>
    </ErrorBoundary>
  );
}

function AppRoutes() {
  useSessionExpiry();
  return (
    <AuthProvider>
      <HostNotAllowedNotice />
      <Routes>
        <Route path="/setup" element={<SetupPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAuth />}>
          <Route index element={<HomePage />} />
          <Route path="/library" element={<LibraryPage />} />
          <Route path="/works/:id" element={<WorkPage />} />
          <Route path="/releases/:id" element={<ReleasePage />} />
          <Route path="/holdings/:id" element={<HoldingPage />} />
          <Route path="/activity" element={<ActivityPage />} />
          <Route path="/activity/sessions/:id" element={<SessionPage />} />
          <Route path="/account" element={<AccountPage />} />
          <Route path="/locations/:id" element={<LocationPage />} />
          <Route path="/providers/:id" element={<ProviderPage />} />
          <Route path="/help/https" element={<HttpsHelpPage />} />
          <Route path="/about/data-sources" element={<DataSourcesPage />} />
          <Route element={<RequireCatalogWrite />}>
            <Route path="/scan" element={<LazyRoute load={loadScanPage} />} />
            <Route path="/add" element={<AddPage />} />
            <Route path="/places" element={<PlacesPage />} />
          </Route>
          <Route element={<RequireReview />}>
            <Route path="/review" element={<ReviewListPage />} />
          </Route>
          {/* Open to every signed-in user: the server answers 404 unless the caller may see the
              proposal (a reviewer, or its submitter, P10), and can_decide / can_withdraw say what
              they may do, so a proposals:write submitter can follow their ui_url and withdraw. */}
          <Route path="/review/:id" element={<ReviewPage />} />
          <Route element={<RequireAdmin />}>
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/settings/people" element={<PeopleAdminPage />} />
            <Route path="/settings/users/:id" element={<UserAdminPage />} />
            <Route path="/settings/agents" element={<AgentsAdminPage />} />
            <Route path="/settings/agents/:id" element={<AgentAdminPage />} />
          </Route>
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </AuthProvider>
  );
}
