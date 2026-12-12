"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  ChartNoAxesCombined,
  Database,
  FlaskConical,
  LayoutDashboard,
  Menu,
  ScrollText,
  ShieldCheck,
  X
} from "lucide-react";

const navigation = [
  {
    label: "Workspace",
    items: [
      { href: "/", label: "Overview", icon: LayoutDashboard },
      { href: "/datasets", label: "Datasets", icon: Database },
      { href: "/experiments", label: "Experiments", icon: FlaskConical }
    ]
  },
  {
    label: "Governance",
    items: [
      { href: "/compliance", label: "Compliance", icon: ShieldCheck },
      { href: "/audit", label: "Audit trail", icon: ScrollText }
    ]
  }
];

function Sidebar({
  pathname,
  open,
  onNavigate
}: {
  pathname: string;
  open: boolean;
  onNavigate: () => void;
}) {
  return (
    <aside className={`sidebar${open ? " open" : ""}`} aria-label="Main navigation">
      <Link href="/" className="brand" onClick={onNavigate}>
        <span className="brand-mark"><ChartNoAxesCombined size={19} strokeWidth={2.1} /></span>
        <span>
          <span className="brand-name">ATLAS</span>
          <span className="brand-subtitle">QUANTITATIVE RESEARCH</span>
        </span>
      </Link>

      <nav aria-label="Primary">
        {navigation.map((group) => (
          <div key={group.label}>
            <div className="nav-section">{group.label}</div>
            <div className="nav-list">
              {group.items.map((item) => {
                const Icon = item.icon;
                const active =
                  item.href === "/"
                    ? pathname === "/"
                    : pathname === item.href || pathname.startsWith(`${item.href}/`);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={onNavigate}
                    className={`nav-link${active ? " active" : ""}`}
                    aria-current={active ? "page" : undefined}
                  >
                    <Icon size={16} strokeWidth={1.8} />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      <div className="sidebar-spacer" />

      <div className="execution-card">
        <div className="execution-title">
          <span className="execution-dot" />
          Research environment
        </div>
        <p className="execution-copy">
          Order execution is unavailable. Market data and model output remain research-only.
        </p>
      </div>

      <div className="sidebar-footer">
        <div className="avatar" aria-hidden="true">AT</div>
        <div>
          <div className="sidebar-user-name">Atlas workspace</div>
          <div className="sidebar-user-role">Private research instance</div>
        </div>
      </div>
    </aside>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);

  return (
    <div className="app-frame">
      <Sidebar
        pathname={pathname}
        open={menuOpen}
        onNavigate={() => setMenuOpen(false)}
      />
      <button
        type="button"
        className={`mobile-scrim${menuOpen ? " visible" : ""}`}
        aria-label="Close navigation"
        onClick={() => setMenuOpen(false)}
        tabIndex={menuOpen ? 0 : -1}
      />
      <div className="main-column">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="mobile-menu-button"
              aria-label={menuOpen ? "Close navigation menu" : "Open navigation menu"}
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen((value) => !value)}
            >
              {menuOpen ? <X size={17} /> : <Menu size={17} />}
            </button>
            <span className="breadcrumb">Atlas workspace</span>
            <span className="topbar-divider" />
            <span className="breadcrumb-current">
              {pathname === "/" ? "Overview" : pathname.slice(1).replaceAll("-", " ")}
            </span>
          </div>
          <div className="topbar-right">
            <span className="environment-label">
              <Activity size={13} strokeWidth={2} />
              Local preview
            </span>
          </div>
        </header>
        <main className="main-content">{children}</main>
      </div>
    </div>
  );
}
