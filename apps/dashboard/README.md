# Atlas Research Dashboard

The analyst-facing workspace for Project Atlas. It is designed for dataset preparation, quantitative research review and governance evidence—not transaction execution.

## Stack

- Next.js App Router and React
- TypeScript
- Tailwind CSS 4 with repository-owned UI components and design tokens
- Lucide icons
- Lightweight Charts retained for future verified-data visualisations

## Run locally

Use Node.js 22.3 or newer.

    cd apps/dashboard
    npm install
    npm run dev

Open http://localhost:3000.

## Current integration boundary

This is a local interface preview, not a connected financial terminal.

- The primary overview does not display synthetic prices or invented investment performance.
- No live market feed, broker, exchange account, authentication or order endpoint is connected.
- Dataset and experiment pages describe Python CLI capabilities; they do not claim that local files or run histories are persisted in the dashboard.
- Transaction execution remains disabled and out of scope.
- Compliance text describes the current draft software policy. It is not a fatwa or instrument approval.
- Keep the application behind authenticated access before deployment with private research or user data.

## Product design

See [DASHBOARD_DESIGN_RESEARCH.md](../../docs/DASHBOARD_DESIGN_RESEARCH.md) for the benchmark review, UI audit, design principles and roadmap. See [DASHBOARD_ARCHITECTURE.md](../../docs/DASHBOARD_ARCHITECTURE.md) for the application and integration boundaries.

## Financial chart attribution

The Lightweight Charts package is retained for a later verified-data result view. The current primary dashboard does not mount a financial chart. When the chart component is used in a public page or application, display the required TradingView creator notice and link in accordance with the upstream licence and notice.
