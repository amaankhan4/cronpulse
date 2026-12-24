import { useState } from "react";
import { Link, NavLink, Outlet, useNavigate } from "react-router-dom";

import { errorMessage } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { ErrorBanner } from "./Feedback";

function navClass({ isActive }: { isActive: boolean }): string {
  return isActive ? "nav-link active" : "nav-link";
}

export function AppLayout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [signingOut, setSigningOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);

  async function handleLogout() {
    setSigningOut(true);
    setLogoutError(null);
    try {
      await logout();
      navigate("/login", { replace: true });
    } catch (error) {
      setLogoutError(errorMessage(error));
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <header className="site-header">
        <div className="site-header-inner">
          <Link className="brand" to="/">
            <span className="brand-mark" aria-hidden="true" />
            CronPulse
          </Link>
          <nav className="main-nav" aria-label="Main navigation">
            <NavLink to="/" end className={navClass}>
              Dashboard
            </NavLink>
            <NavLink to="/monitors/new" className={navClass}>
              New monitor
            </NavLink>
            <NavLink to="/settings/notifications" className={navClass}>
              Notifications
            </NavLink>
          </nav>
          <div className="account-area">
            {user ? <span className="account-email">{user.email}</span> : null}
            <button
              type="button"
              className="btn btn-secondary btn-small"
              onClick={() => void handleLogout()}
              disabled={signingOut}
            >
              {signingOut ? "Signing out…" : "Sign out"}
            </button>
          </div>
        </div>
      </header>
      <main id="main-content" className="page-container" tabIndex={-1}>
        {logoutError ? <ErrorBanner message={logoutError} /> : null}
        <Outlet />
      </main>
    </div>
  );
}
