import type { ReactNode } from "react";
import { Link } from "react-router-dom";

export function AuthShell({
  title,
  subtitle,
  children,
  footer,
}: {
  title: string;
  subtitle: string;
  children: ReactNode;
  footer: ReactNode;
}) {
  return (
    <main className="auth-page">
      <section className="card auth-card" aria-labelledby="auth-heading">
        <Link className="brand auth-brand" to="/">
          <span className="brand-mark" aria-hidden="true" />
          CronPulse
        </Link>
        <h1 id="auth-heading">{title}</h1>
        <p className="muted auth-subtitle">{subtitle}</p>
        {children}
        <div className="auth-footer">{footer}</div>
      </section>
    </main>
  );
}
