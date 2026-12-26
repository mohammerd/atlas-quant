"use client";

import { useEffect, useRef, useState, type ReactNode, type Ref } from "react";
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
  onNavigate,
  onClose,
  sidebarRef
}: {
  pathname: string;
  open: boolean;
  onNavigate: () => void;
  onClose: () => void;
  sidebarRef: Ref<HTMLElement>;
}) {
  return (
    <aside
      ref={sidebarRef}
      id="atlas-sidebar"
      className={"sidebar" + (open ? " open" : "")}
      role={open ? "dialog" : undefined}
      aria-modal={open ? true : undefined}
      aria-labelledby="atlas-sidebar-title"
    >
      <div className="sidebar-brand-row">
        <Link href="/" className="brand" onClick={onNavigate}>
          <span className="brand-mark">
            <ChartNoAxesCombined size={19} strokeWidth={1.9} aria-hidden="true" />
          </span>
          <span className="brand-lockup">
            <span className="brand-name" id="atlas-sidebar-title">ATLAS</span>
            <span className="brand-subtitle">QUANTITATIVE RESEARCH</span>
          </span>
        </Link>
        <button
          type="button"
          className="sidebar-close"
          onClick={onClose}
          aria-label="Close navigation menu"
        >
          <X size={18} aria-hidden="true" />
        </button>
      </div>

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
  const sidebarRef = useRef<HTMLElement | null>(null);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const closeMenu = () => setMenuOpen(false);

  useEffect(() => {
    if (!menuOpen) return;

    const sidebar = sidebarRef.current;
    const menuButton = menuButtonRef.current;
    if (!sidebar) return;

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    const closeButton = sidebar.querySelector<HTMLButtonElement>(".sidebar-close");
    closeButton?.focus();

    const getFocusableElements = () =>
      Array.from(
        sidebar.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      ).filter((element) => !element.hasAttribute("hidden"));

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setMenuOpen(false);
        return;
      }

      if (event.key !== "Tab") return;

      const focusable = getFocusableElements();
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!first || !last) {
        event.preventDefault();
        return;
      }

      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    const desktopQuery = window.matchMedia("(min-width: 761px)");
    const closeOnDesktop = (event: MediaQueryListEvent) => {
      if (event.matches) setMenuOpen(false);
    };

    window.addEventListener("keydown", handleKeyDown);
    desktopQuery.addEventListener("change", closeOnDesktop);

    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      desktopQuery.removeEventListener("change", closeOnDesktop);
      document.body.style.overflow = previousOverflow;

      if (window.matchMedia("(max-width: 760px)").matches) {
        menuButton?.focus();
      }
    };
  }, [menuOpen]);

  const currentPage =
    navigation.flatMap((group) => group.items).find((item) =>
      item.href === "/" ? pathname === "/" : pathname === item.href || pathname.startsWith(item.href + "/")
    )?.label ?? "Workspace";

  return (
    <div className="app-frame">
      <a className="skip-link" href="#main-content" inert={menuOpen}>Skip to main content</a>
      <Sidebar
        pathname={pathname}
        open={menuOpen}
        onNavigate={closeMenu}
        onClose={closeMenu}
        sidebarRef={sidebarRef}
      />
      <button
        type="button"
        className={"mobile-scrim" + (menuOpen ? " visible" : "")}
        aria-hidden="true"
        onClick={closeMenu}
        tabIndex={-1}
      />

      <div className="main-column" inert={menuOpen}>
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="mobile-menu-button"
              aria-label={menuOpen ? "Close navigation menu" : "Open navigation menu"}
              aria-expanded={menuOpen}
              aria-controls="atlas-sidebar"
              onClick={() => setMenuOpen((value) => !value)}
              ref={menuButtonRef}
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
        <main id="main-content" className="main-content" tabIndex={-1}>{children}</main>
      </div>
    </div>
  );
}
