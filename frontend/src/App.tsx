import type { ReactNode } from "react";
import {
  BrowserRouter,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";

import { AuthProvider, useAuth } from "./auth/AuthContext";
import { AppLayout } from "./components/AppLayout";
import { ErrorBanner, FullPageLoader } from "./components/Feedback";
import { CreateMonitorPage } from "./pages/CreateMonitorPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ForgotPasswordPage } from "./pages/ForgotPasswordPage";
import { LoginPage } from "./pages/LoginPage";
import { MonitorDetailPage } from "./pages/MonitorDetailPage";
import { NotificationSettingsPage } from "./pages/NotificationSettingsPage";
import { RegisterPage } from "./pages/RegisterPage";
import { ResetPasswordPage } from "./pages/ResetPasswordPage";

function BootGate({ children }: { children: ReactNode }) {
  const { user, loading, bootError, refresh } = useAuth();
  if (loading) {
    return <FullPageLoader label="Loading your workspace…" />;
  }
  if (bootError && !user) {
    return (
      <main className="auth-page">
        <section className="card boot-error-card">
          <h1>Unable to load CronPulse</h1>
          <p className="muted">We could not verify your session. Check the server and try again.</p>
          <ErrorBanner message={bootError} onRetry={() => void refresh()} />
        </section>
      </main>
    );
  }
  return <>{children}</>;
}

function RequireAuth() {
  const { user } = useAuth();
  const location = useLocation();
  if (!user) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  return <Outlet />;
}

function PublicOnly({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  if (user) {
    return <Navigate to="/" replace />;
  }
  return <>{children}</>;
}

export function AppRoutes() {
  return (
    <BootGate>
      <Routes>
        <Route
          path="/login"
          element={
            <PublicOnly>
              <LoginPage />
            </PublicOnly>
          }
        />
        <Route
          path="/register"
          element={
            <PublicOnly>
              <RegisterPage />
            </PublicOnly>
          }
        />
        <Route
          path="/forgot-password"
          element={
            <PublicOnly>
              <ForgotPasswordPage />
            </PublicOnly>
          }
        />
        <Route path="/reset-password" element={<ResetPasswordPage />} />
        <Route element={<RequireAuth />}>
          <Route element={<AppLayout />}>
            <Route index element={<DashboardPage />} />
            <Route path="monitors/new" element={<CreateMonitorPage />} />
            <Route path="monitors/:monitorId" element={<MonitorDetailPage />} />
            <Route path="settings/notifications" element={<NotificationSettingsPage />} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BootGate>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </BrowserRouter>
  );
}
