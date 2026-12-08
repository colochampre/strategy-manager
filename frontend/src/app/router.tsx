import { Navigate, Route, Routes } from "react-router";

import { DiscrepanciesPage } from "@/features/discrepancies/DiscrepanciesPage";
import { ExchangesPage } from "@/features/exchanges/ExchangesPage";
import { GuidePage } from "@/features/guide/GuidePage";
import { NotificationsPage } from "@/features/notifications/NotificationsPage";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { PlanPage } from "@/features/plan/PlanPage";
import { PrivacyPage } from "@/features/privacy/PrivacyPage";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { ExplorePage } from "@/features/strategies/ExplorePage";
import { MySubscriptionsPage } from "@/features/strategies/MySubscriptionsPage";
import { PublicStrategyPage } from "@/features/strategies/PublicStrategyPage";
import { StrategiesLayout } from "@/features/strategies/StrategiesLayout";
import { StrategiesPage } from "@/features/strategies/StrategiesPage";
import { StrategyDetailPage } from "@/features/strategies/StrategyDetailPage";
import { TermsPage } from "@/features/terms/TermsPage";
import { MyTradesPage } from "@/features/trades/MyTradesPage";
import { WayOutPage } from "@/features/way-out/WayOutPage";
import { UsersPage } from "@/features/users/UsersPage";
import { AdminRoute } from "@/shared/auth/AdminRoute";
import { AppShell } from "@/shared/layout/AppShell";
import { NotFoundPage } from "@/shared/layout/NotFoundPage";

/**
 * The route map (design.md § 15). Every route lives inside the shell, the
 * client-side not-found included. The caller supplies the router: a
 * `BrowserRouter` in `App`, a `MemoryRouter` in tests.
 */
export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<OverviewPage />} />
        <Route path="trades" element={<MyTradesPage />} />
        <Route path="strategies" element={<StrategiesLayout />}>
          <Route index element={<MySubscriptionsPage />} />
          <Route path="explore" element={<ExplorePage />} />
          <Route path="authored" element={<StrategiesPage />} />
        </Route>
        <Route path="strategies/explore/:strategyId" element={<PublicStrategyPage />} />
        <Route path="strategies/:strategyId" element={<StrategyDetailPage />} />
        <Route element={<AdminRoute />}>
          <Route path="discrepancies" element={<DiscrepanciesPage />} />
          <Route path="users" element={<UsersPage />} />
        </Route>
        <Route path="notifications" element={<NotificationsPage />} />
        {/* The Safety events page merged into Notifications (RD.5): its old address goes there. */}
        <Route path="safety-events" element={<Navigate to="/notifications" replace />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="settings/plan" element={<PlanPage />} />
        <Route path="exchanges" element={<ExchangesPage />} />
        <Route path="guide" element={<GuidePage />} />
        <Route path="privacy" element={<PrivacyPage />} />
        <Route path="terms" element={<TermsPage />} />
        <Route path="way-out" element={<WayOutPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
