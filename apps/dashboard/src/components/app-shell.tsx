"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  ChartNoAxesCombined,
  Database,
  FlaskConical,
  LayoutDashboard,
  LockKeyhole,
  Menu,
  Wallet,
  ScrollText,
  ShieldCheck,
  X
} from "lucide-react";
import { ThemeToggle } from "@/components/theme-toggle";

const navigation = [
  {
    label: "Workspace",
    items: [
      { href: "/", label: "Overview", icon: LayoutDashboard },
      { href: "/datasets", label: "Datasets", icon: Database },
      { href: "/experiments", label: "Experiments", icon: FlaskConical },
      { href: "/paper", label: "Paper portfolio", icon: Wallet }
    ]
  },
  {
    label: "Controls",
    items: [
      { href: "/compliance", label: "Instrument review", icon: ShieldCheck },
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
    <aside className={"sidebar" + (open ? " open" : "")} aria-label="Main navigation">
      <Link href="/" className="brand" onClick={onNavigate}>
        <span className="brand-mark">
          <ChartNoAxesCombined size={19} strokeWidth={1.9} aria-hidden="true" />
        </span>
        <span className="brand-lockup">
          <span className="brand-name">ATLAS</span>
          <span className="brand-subtitle">QUANTITATIVE RESEARCH</span>
        </span>
      </Link>

      <div className="workspace-switcher" aria-label="Current workspace">
        <span className="workspace-avatar">AQ</span>
        <span className="workspace-switcher-copy">
          <span className="workspace-switcher-name">Atlas Quant</span>
          <span className="workspace-switcher-meta">Local research workspace</span>
        </span>
      </div>

      <nav id="atlas-primary-navigation" className="primary-navigation" aria-label="Primary">
        {navigation.map((group) => (
          <div className="navigation-group" key={group.label}>
            <div className="nav-section">{group.label}</div>
            <div className="nav-list">
              {group.items.map((item) => {
                const Icon = item.icon;
                const active =
                  item.href === "/"
                    ? pathname === "/"
                    : pathname === item.href || pathname.startsWith(item.href + "/");
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={onNavigate}
                    className={"nav-link" + (active ? " active" : "")}
                    aria-current={active ? "page" : undefined}
                  >
                    <Icon size={17} strokeWidth={1.8} aria-hidden="true" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      <div className="sidebar-spacer" />

      <section className="execution-card" aria-label="Execution boundary">
        <div className="execution-title">
          <LockKeyhole size={14} aria-hidden="true" /> Research-only access
        </div>
        <p className="execution-copy">
          No broker connection, order routing or movement of funds is available in this workspace.
        </p>
      </section>

      <div className="sidebar-footer">
        <div className="avatar" aria-hidden="true">AT</div>
        <div className="sidebar-user-copy">
          <div className="sidebar-user-name">Atlas workspace</div>
          <div className="sidebar-user-role">Local research instance</div>
        </div>
      </div>
    </aside>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);
  const currentPage =
    navigation.flatMap((group) => group.items).find((item) =>
      item.href === "/" ? pathname === "/" : pathname === item.href || pathname.startsWith(item.href + "/")
    )?.label ?? "Workspace";

  return (
    <div className="app-frame">
      <Sidebar pathname={pathname} open={menuOpen} onNavigate={() => setMenuOpen(false)} />
      <button
        type="button"
        className={"mobile-scrim" + (menuOpen ? " visible" : "")}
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
              aria-controls="atlas-primary-navigation"
              onClick={() => setMenuOpen((value) => !value)}
            >
              {menuOpen ? <X size={18} aria-hidden="true" /> : <Menu size={18} aria-hidden="true" />}
            </button>
            <span className="breadcrumb">Atlas Quant</span>
            <span className="topbar-divider" />
            <span className="breadcrumb-current">{currentPage}</span>
          </div>
          <div className="topbar-right">
            <span className="environment-label" role="status">
              <span className="environment-dot" />
              Local preview
            </span>
            <ThemeToggle />
          </div>
        </header>
        <main className="main-content">{children}</main>
      </div>
    </div>
  );
}
