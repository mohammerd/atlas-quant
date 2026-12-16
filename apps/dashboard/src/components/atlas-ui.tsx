import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, type LucideIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";

export function PageHeader({
  eyebrow,
  title,
  description,
  action
}: {
  eyebrow: string;
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="page-heading">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        <h1 className="page-title">{title}</h1>
        <p className="page-description">{description}</p>
      </div>
      {action ? <div className="heading-actions">{action}</div> : null}
    </div>
  );
}

export function StatusChip({
  children,
  tone = "neutral"
}: {
  children: ReactNode;
  tone?: "success" | "warning" | "neutral" | "danger";
}) {
  return <Badge variant={tone} className="status-chip">{children}</Badge>;
}

export function Panel({
  title,
  subtitle,
  action,
  children,
  className = ""
}: {
  title: string;
  subtitle?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-header">
        <div>
          <h2 className="panel-title">{title}</h2>
          {subtitle ? <p className="panel-subtitle">{subtitle}</p> : null}
        </div>
        {action}
      </div>
      <div className="panel-body">{children}</div>
    </section>
  );
}

export function MetricCard({
  label,
  value,
  caption,
  icon: Icon,
  accent = false
}: {
  label: string;
  value: string;
  caption: string;
  icon: LucideIcon;
  accent?: boolean;
}) {
  return (
    <section className="metric-card">
      <div className="metric-topline">
        <span className="metric-label">{label}</span>
        <span className={`metric-icon${accent ? " green" : ""}`}>
          <Icon size={15} strokeWidth={1.8} />
        </span>
      </div>
      <div className="metric-value">{value}</div>
      <div className="metric-caption">{caption}</div>
    </section>
  );
}

export function EmptyState({
  icon: Icon,
  title,
  description,
  link
}: {
  icon: LucideIcon;
  title: string;
  description: string;
  link?: { href: string; label: string };
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon"><Icon size={17} strokeWidth={1.7} /></div>
      <div className="empty-title">{title}</div>
      <div className="empty-copy">{description}</div>
      {link ? (
        <Link className="text-link" href={link.href}>
          {link.label} <ArrowRight size={12} />
        </Link>
      ) : null}
    </div>
  );
}
