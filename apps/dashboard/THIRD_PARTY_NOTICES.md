# Dashboard third-party notices

Atlas Quant does not relicense third-party packages. Each dependency retains its own copyright, license and attribution requirements. The authoritative resolved package metadata and license texts are distributed with the package manager's installed package contents. Review the exact resolved dependency tree before redistributing a built dashboard or publishing a new release.

## TradingView Lightweight Charts™

TradingView Lightweight Charts™
Copyright © 2025 TradingView, Inc. https://www.tradingview.com/

The package is distributed under the Apache License, Version 2.0. It is retained for future research-result visualisations and is not currently mounted in the primary dashboard. When it is used in a public page or application, display the creator attribution and TradingView link required by the upstream notice. See the upstream LICENSE (https://github.com/tradingview/lightweight-charts/blob/master/LICENSE) and NOTICE (https://github.com/tradingview/lightweight-charts/blob/master/NOTICE).

## Lucide

Lucide icons are distributed under the ISC License. See https://github.com/lucide-icons/lucide and the license text in the installed lucide-react package.

## Other dashboard dependencies

The dashboard's direct dependencies are declared in apps/dashboard/package.json. This includes Next.js, React, Tailwind CSS, Radix UI, Playwright and supporting packages. Their respective licenses and notices remain in force; consult the exact installed package distributions and preserve all applicable notices when redistributing them. The inventory in docs/OPEN_SOURCE_INVENTORY.md records the current known direct dependency license families but is not a complete transitive software bill of materials.
