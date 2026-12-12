# Atlas dashboard design research

**Prepared:** 12 December 2026  
**Scope:** Product positioning, interface audit, competitor benchmarks, design principles and implementation roadmap for the Atlas Quant dashboard.

## Executive recommendation

Atlas should be designed as a **quantitative research workstation**, not a retail trading terminal and not a generic fintech SaaS dashboard.

The product's job is to help an analyst move through a defensible research cycle:

1. Identify and prepare a dataset.
2. Verify the data's provenance and quality.
3. Configure and execute a historical research experiment.
4. Inspect out-of-sample evidence and diagnostics.
5. Review instrument-specific governance evidence.
6. Preserve the configuration, result and decision trail.

The interface must make it easy to answer four questions at all times:

- What data am I looking at?
- Where did it come from, and has it been verified?
- What assumptions and evaluation method produced this result?
- What remains unreviewed or uncertain?

The design must not use fake market prices or placeholder performance to create the appearance of a connected product. A restrained interface with honest empty states is more credible than a visually impressive but misleading trading screen.

## 1. Benchmark review

The review prioritised public product documentation and product screenshots. The benchmarks are references for interaction patterns and information hierarchy, not templates to copy.

### Koyfin — market research workspace

Koyfin presents a broad market-research environment: market dashboards, reusable watchlists, advanced graphing, financial analysis and custom dashboards. Its custom-dashboard documentation emphasises saved views and the ability to arrange data for a user's own workflow.

**What Atlas should learn:** make the workspace reusable and organised around analyst tasks. Dataset views, research runs and diagnostic views should eventually be saved and compared. A dashboard should be a useful working surface, not just a static landing page.

**What Atlas should not copy:** a broad live-market monitoring surface before Atlas has verified market-data entitlements and a connected read-only data service.

References:
- https://www.koyfin.com/features/
- https://www.koyfin.com/features/custom-dashboards/
- https://www.koyfin.com/help/mydashboards-myd/

### OpenBB — composable financial workspace

OpenBB describes dashboards as collections of analytical widgets. Its widget model includes a data source, metadata, visual presentation and parameters. The documentation also explains linked parameters so multiple views can respond to a shared instrument or date selection.

**What Atlas should learn:** every analytical surface should identify its source, purpose, category, parameters and output format. A future instrument or date-range selector should synchronise across the related chart, metrics, diagnostics and table rather than leaving users with inconsistent views.

**What Atlas should not copy:** an open-ended drag-and-drop canvas as an early milestone. Atlas should first provide a few coherent, opinionated analyst workflows and add layout customisation after the data model is stable.

References:
- https://docs.openbb.co/workspace/analysts/dashboards
- https://docs.openbb.co/workspace/analysts/widgets/overview
- https://docs.openbb.co/workspace/developers/json-specs/widgets-json-reference

### QuantConnect — experiment and backtest inspection

QuantConnect's backtest-results documentation describes an analytical result view with an equity curve, trades, logs and performance statistics. Its documented statistics include drawdown, net profit, Sharpe ratio, win/loss metrics, fees, annualised return, tracking error and other diagnostics. Its research environment supports analysis of backtest results, drawdowns, benchmark data, exposure, turnover and custom series.

**What Atlas should learn:** a research run is not adequately represented by one headline metric or one chart. The result page needs a layered explanation: summary, equity and benchmark, drawdown, rolling measures, fold-level out-of-sample diagnostics, assumptions, data provenance and run logs. Comparisons should make it easy to see whether a result is robust across evaluation windows.

**What Atlas should not copy:** live deployment or order workflow language. Atlas remains a historical-research product.

References:
- https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results
- https://www.quantconnect.com/docs/v2/research-environment/meta-analysis/backtest-analysis

### TradingView — focused chart interaction

TradingView's charting material emphasises configurable appearance, responsiveness and financial chart types. Lightweight Charts documentation supports automatic sizing based on the container, which is preferable to hard-coded pixel dimensions in responsive layouts.

**What Atlas should learn:** charts should be fast, legible, and responsive to their actual container. Use a chart only when the selected data and analysis question justify it. Keep date range, units and series labels explicit, and preserve the required library attribution when the chart is displayed.

**What Atlas should not copy:** chart-first trading controls or price movement as a substitute for research diagnostics.

References:
- https://www.tradingview.com/lightweight-charts/
- https://tradingview.github.io/lightweight-charts/docs/api/interfaces/ChartOptionsBase

### Bloomberg — analytical density and hierarchy

Bloomberg's published portfolio-analytics material illustrates an information-dense approach: a small number of important performance figures, attribution tables and breakdowns appear together in a tightly structured analytical view.

**What Atlas should learn:** density is useful when alignment, labels and hierarchy are strong. Professional does not mean oversized cards and large decorative charts; it means the user can scan related figures and understand their definitions.

**What Atlas should not copy:** legacy-terminal complexity or an unbounded number of metrics on the first screen.

Reference:
- https://professional.bloomberg.com/products/bloomberg-terminal/portfolio-analytics/

## 2. Research and accessibility guidance

### Use charts to answer a question

The GOV.UK data-visualisation guidance recommends choosing a visual form based on the relationship being shown, prioritising clarity, and avoiding reliance on colour alone. It also recommends alternative representations when a chart is not equally accessible.

For Atlas:
- Use a line chart for equity or benchmark time series.
- Use an area or line chart for drawdown over time.
- Use a table for exact performance values and fold metrics.
- Use a scatter plot only when comparing distributions or relationships.
- Use a heatmap only when the user needs to compare many fold/parameter combinations.
- Pair every chart with a table or text summary.
- Explain any discontinuity, missing period or adjustment limitation.

Reference:
- https://brand.design-system.service.gov.uk/data/

### Treat accessibility as an engineering requirement

WCAG 2.2 Success Criterion 1.4.3 specifies a minimum contrast ratio of 4.5:1 for normal text. The criterion on use of colour says colour must not be the only visual means of conveying information.

For Atlas:
- Maintain readable body and table text; avoid 9px labels for essential information.
- Use text and/or icons alongside status colours.
- Provide visible keyboard focus and usable control targets.
- Respect reduced-motion preferences.
- Make charts keyboard- and screen-reader-accessible, and provide a data-table alternative.

References:
- https://www.w3.org/TR/wcag/
- https://www.w3.org/TR/2023/REC-WCAG22-20231005/
- https://analysisfunction.civilservice.gov.uk/policy-store/data-visualisation-testing-dashboards-for-design-and-accessibility/

### Make data tables operational

IBM Carbon's data-table guidance treats tables as tools for finding and acting on records. It documents sorting, row expansion, batch actions, search, filters and table settings as appropriate table capabilities.

For Atlas, the dataset and experiment tables should eventually support:
- Search by symbol, dataset name, run ID or model.
- Sort by date, data coverage, validation result and evaluation metric.
- Filter by asset type, source, status and date range.
- Expand a row for provenance or experiment configuration.
- Export only when the underlying data licence allows it.

Reference:
- https://www.carbondesignsystem.com/building-blocks/core/components/data-table/guidelines

## 3. Audit of the current implementation

The first dashboard release established a usable route structure and a clear research-only product boundary. The current interface is an initial shell, not yet a mature research product.

### Strengths to preserve

- The Python package remains the source of truth for calculations and policy decisions.
- The dashboard does not connect to broker accounts or transaction endpoints.
- The dataset page distinguishes adapter availability from dashboard connectivity.
- The compliance page distinguishes software controls from a qualified Shariah ruling.
- The audit page correctly says that dataset manifests are not an append-only audit log.
- The codebase has a shared shell, reusable panels, status chips and responsive CSS.

### Issues to address

**The overview is too static.** It foregrounds counts of configured adapters and workflows. Those counts describe the codebase, not the analyst's actual research state. An analyst needs to know which datasets are registered, which have passed validation, and which experiments can be inspected. Until those APIs exist, the interface should say that the inventory is not connected.

**The synthetic candlestick chart is a poor primary visual.** It is labelled synthetic, but the largest visual area on the overview is still a generated price series. Removing it from the primary overview avoids suggesting that Atlas is already displaying a market instrument or investment result.

**The typography is too small.** The initial styling uses many 9–10px labels and descriptions. Important table content and explanatory text should be comfortably readable during extended analytical use.

**The surfaces are over-cardified.** Almost every group is presented as a rounded, shadowed card. This creates a generic SaaS feel and fragments information that should be read together. Use cards for meaningful modules; use aligned rows and tables for related records.

**The interface is not yet an operational workspace.** Dataset and experiment pages describe the CLI but do not expose registered files, filterable run records, experiment configurations, result charts or diagnostic tables. This is acceptable for an interface milestone but must be treated as incomplete product functionality.

**The top-level navigation is too generic.** The hierarchy should map cleanly to the research cycle and distinguish workspace work from governance evidence. Labels should be consistent across the sidebar, page title and links.

## 4. Atlas visual direction

### Design concept: quiet precision

Use a restrained, high-contrast workstation aesthetic:
- Deep graphite navigation rail.
- Light neutral analytical canvas.
- White working surfaces with thin, low-contrast borders.
- One muted teal accent for navigation and primary links.
- Amber for pending review and unresolved evidence.
- Red only for explicit failures or negative results.
- No gradients, oversized marketing-style typography, decorative chart shapes or excessive pills.

The visual system should feel stable and deliberate. It should not mimic a crypto exchange, brokerage terminal or consumer banking app.

### Typography and density

- Primary body text: 14px.
- Panel descriptions and table values: 12–13px.
- Secondary metadata: generally 11–12px, never used for essential warnings.
- Numeric columns: right-aligned and tabular.
- Labels: sentence case; avoid cryptic abbreviations unless users can identify them.
- Use consistent spacing increments and reduce one-off inline styling as components mature.

### Layout and navigation

- Persistent left navigation with Overview, Datasets and Experiments under Workspace.
- Governance navigation for Shariah review and Audit trail.
- A compact top bar that identifies the current page and local/production environment.
- The overview should prioritise research readiness and next steps.
- Detailed result pages should use tabs or sections for Summary, Performance, Diagnostics, Data and Configuration.
- Mobile navigation should become a drawer; analytical tables should scroll horizontally or switch to a readable record layout rather than shrink their type.

### Status language

Keep these concepts separate:
- **Implemented in CLI:** functionality exists in the Python package.
- **Connected to dashboard:** an authenticated read-only web endpoint exists.
- **Verified:** a particular dataset or result passed a named verification procedure.
- **Review required:** evidence is missing, expired or awaiting a qualified reviewer.
- **Disabled:** a prohibited or out-of-scope capability cannot be invoked.

Do not use a green badge to imply that an instrument is Shariah-compliant. Do not treat API connectivity as permission to redistribute market data. Do not show a green "online" state for a static local preview.

## 5. Recommended information architecture

### Overview

Answer: "What can I research here, and what is missing?"

Recommended sections:
- Workspace integration status.
- Research workflow checklist.
- Data-source adapter availability.
- Most recent experiment records, when persisted.
- Governance and integrity alerts.
- Clear local-preview or connection state.

### Datasets

Answer: "What data am I using, and can I trust its provenance?"

Future dataset list columns:
- Dataset / instrument.
- Asset class and venue.
- Source / provider.
- Frequency and timezone.
- First and last observation.
- Row count and missing observations.
- Adjustment / corporate-action method.
- Rights review.
- Manifest checksum state.
- Last verification time.

Dataset detail view:
- Coverage summary.
- Schema and validation report.
- Provenance manifest.
- Provider and usage-rights note.
- Corporate-action and survivorship-bias limitations.
- Immutable file checksum and version history.

### Experiments

Answer: "What did I run, under which assumptions, and how robust was the result?"

Future experiment list columns:
- Run ID and experiment name.
- Strategy or model family.
- Instrument/dataset version.
- Training and test periods.
- Validation protocol.
- Run status.
- Key metric, clearly labelled as in-sample or out-of-sample.
- Created timestamp and code/config version.

Experiment detail:
- Result summary and assumptions.
- Equity and benchmark series when appropriate.
- Drawdown and rolling diagnostics.
- Walk-forward fold comparison.
- Confusion matrix and classification diagnostics for predictive models.
- Fees, slippage and data-adjustment settings.
- Warnings, logs and downloadable report.
- Links to the exact dataset manifest and configuration.

### Shariah review

Answer: "What evidence exists, who reviewed it, and what is the review scope?"

A future review record should preserve instrument identity, methodology version, reviewer credentials, evidence references, effective date, expiry, scope, restrictions and unresolved questions. A software check must never be presented as a fatwa or independent religious approval.

### Audit trail

Answer: "Who changed what, when, and which evidence supports the change?"

A future audit store should be append-only and access-controlled. Record dataset additions/replacements, manifest verification, experiment creation/completion, configuration changes, policy decisions and reviewer actions. Hashing a CSV alone is not an audit log.

## 6. Priority roadmap

### P0 — establish the visual and product standard

- Apply the graphite navigation rail and neutral analytical canvas.
- Raise essential type sizes and improve contrast.
- Replace the synthetic chart hero with honest workspace and integration states.
- Make the overview action-oriented around the research cycle.
- Standardise status wording and spacing.
- Keep the interface responsive and keyboard navigable.

### P1 — connect actual research state

- Build authenticated read-only API endpoints.
- List local datasets and show real manifest verification results.
- Persist experiment metadata and artefact locations.
- Display result pages only from real, versioned runs.
- Link every result to its source dataset and configuration.

### P2 — analyst-grade evaluation

- Add side-by-side experiment comparison.
- Add equity/benchmark and drawdown charts.
- Add fold-level walk-forward comparison.
- Add classification metrics and confusion matrices for ML experiments.
- Add fee/slippage, corporate-action and benchmark assumptions to result summaries.
- Provide table alternatives and downloadable reports.

### P3 — evidence and governance

- Add role-based access for researchers and reviewers.
- Add instrument-specific review records and expiry controls.
- Add append-only audit events.
- Add export and sharing controls consistent with data rights.
- Add security review, backup/recovery and retention policies before production use.

## 7. Acceptance criteria

A dashboard release should not be called production-ready until:

- Every displayed metric has a documented source, unit, evaluation period and computation.
- No synthetic or placeholder value can be mistaken for a real market or experiment result.
- A user can navigate from an experiment result to the exact dataset version and configuration.
- Data-quality warnings and corporate-action limitations are visible near the affected result.
- Charts have a table or text alternative and do not rely on colour alone.
- Keyboard focus, mobile layout and contrast are tested.
- Authentication and authorization protect private datasets and result artefacts.
- Audit events are immutable and independently reviewable.
- Shariah approval is evidence-backed and never inferred solely from a software flag.
- No route or interface element suggests live trading or fund movement.

## 8. Source register

The benchmark review was prepared using these public sources, checked on 12 December 2026:

1. Koyfin feature overview — https://www.koyfin.com/features/
2. Koyfin custom dashboards — https://www.koyfin.com/features/custom-dashboards/
3. Koyfin dashboard help — https://www.koyfin.com/help/mydashboards-myd/
4. OpenBB dashboards — https://docs.openbb.co/workspace/analysts/dashboards
5. OpenBB widgets — https://docs.openbb.co/workspace/analysts/widgets/overview
6. QuantConnect backtest results — https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results
7. QuantConnect backtest analysis — https://www.quantconnect.com/docs/v2/research-environment/meta-analysis/backtest-analysis
8. TradingView Lightweight Charts — https://www.tradingview.com/lightweight-charts/
9. Lightweight Charts sizing API — https://tradingview.github.io/lightweight-charts/docs/api/interfaces/ChartOptionsBase
10. Bloomberg portfolio analytics — https://professional.bloomberg.com/products/bloomberg-terminal/portfolio-analytics/
11. GOV.UK data visualisation guidance — https://brand.design-system.service.gov.uk/data/
12. WCAG 2.2 — https://www.w3.org/TR/wcag/
13. IBM Carbon data-table guidelines — https://www.carbondesignsystem.com/building-blocks/core/components/data-table/guidelines
14. Government Analysis Function dashboard accessibility and testing guidance — https://analysisfunction.civilservice.gov.uk/policy-store/data-visualisation-testing-dashboards-for-design-and-accessibility/
