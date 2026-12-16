import type { Metadata } from "next";
import type { ReactNode } from "react";
import { AppShell } from "@/components/app-shell";
import { ThemeProvider } from "@/components/theme-provider";
import "./globals.css";
import "./design-system.css";

export const metadata: Metadata = {
  title: {
    default: "Atlas | Research Workspace",
    template: "%s | Atlas"
  },
  description:
    "A disciplined quantitative research workspace for market data, experiments and cash-funded paper portfolios."
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body>
        <ThemeProvider>
          <AppShell>{children}</AppShell>
        </ThemeProvider>
      </body>
    </html>
  );
}
