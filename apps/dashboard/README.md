# Atlas Research Dashboard

A responsive, research-first dashboard shell for Project Atlas.

## Stack

- Next.js 16.5.1 App Router and React 19.3
- TypeScript
- Tailwind CSS 4 with shadcn/ui-compatible local component conventions
- Lucide icons
- TradingView Lightweight Charts 5.4 for the financial chart surface

## Run locally

Use Node.js 22.3 or newer.

```bash
cd apps/dashboard
npm install
npm run dev
```

Open http://localhost:3000.

## Current integration boundary

This is a dashboard interface preview, not a connected trading terminal.

- The chart data is explicitly synthetic and exists only to demonstrate the chart layout.
- No broker, exchange account, live market feed, user authentication or order endpoint is connected.
- Dataset and experiment pages describe the Python CLI capabilities; they do not claim that runs are persisted in the dashboard.
- Transaction execution remains out of scope and disabled.
- Compliance text describes Atlas's current draft software policy. It is not a fatwa or instrument approval.
- The application should remain behind authenticated access before any deployment containing private research or user data.

The dashboard will connect to authenticated, read-only Atlas research APIs in a later integration milestone. Do not replace the synthetic preview with real prices until provider entitlement, data rights, adjustment policy and provenance are confirmed.

## Financial chart attribution

The chart uses TradingView Lightweight Charts, distributed under Apache-2.0. The required notice and TradingView link are displayed in the chart workspace.
