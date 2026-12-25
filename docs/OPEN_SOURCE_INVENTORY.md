# Open-source inventory — Atlas Quant

Atlas Quant's original project source code and documentation are licensed under Apache-2.0; see the repository-root LICENSE and NOTICE. This inventory records known direct dependencies, evaluated projects and data-rights boundaries. It is not a substitute for release-time software-composition analysis: re-check exact resolved versions, transitive dependencies, package metadata, bundled license files and notices before every distribution.

**Data-rights boundary:** the Apache license applies to Atlas-authored code and documentation only. It does not grant rights to market data, exchange data, provider responses, datasets, model weights, pretrained checkpoints or third-party indicators. Data source and redistribution terms must be reviewed independently for every dataset and release. The repository intentionally excludes local/private research datasets.

# Open-source inventory — Atlas V1

This file tracks what Atlas uses, what it has adopted for a narrow purpose, and what remains an evaluated candidate. Re-check the exact release, transitive dependency tree, licence files and data terms before every adoption or distribution.

## Integrated and used

| Project | Role in Atlas | Licence / status |
|---|---|---|
| Python standard library | Domain contracts, Decimal arithmetic, CSV, HTTP, checksums, local CLI and current research/backtest foundation | Standard library; used |
| LightGBM | Optional next-period direction classifier with chronological, leakage-aware evaluation | MIT; optional `research` extra |
| CCXT | Public spot OHLCV adapter through `atlas data fetch-ccxt` | MIT; optional `crypto` extra; read-only Atlas integration |
| NumPy | Numeric dependency for LightGBM research | BSD; optional `research` extra |
| PyArrow | Exact-decimal, UTC-aware canonical market-bar Parquet snapshots and schema metadata | Apache-2.0; optional `data` extra; integrated for storage and validation |
| DuckDB | SQL-based row counts and per-series coverage profiling over Parquet | MIT; optional `data` extra; integrated for local profiling |
| pytest / Ruff / mypy | Tests, lint and static typing | Development tools |
| Hatchling | Python package build | Build backend |
| Next.js / React / TypeScript | Analyst dashboard | MIT / MIT / Apache-2.0; pinned in dashboard package |
| Tailwind CSS | Dashboard styling | MIT |
| Lucide React | Dashboard icons | ISC |
| Lightweight Charts | Financial chart component retained for verified-data visualisation | Apache-2.0 with required attribution notice when displayed |
| GitHub Actions | CI runner | Hosted service; workflows are in the repository |

## Declared optional data stack

Polars remains declared in the `data` extra but is not yet used by the core workflows. Add it only when profiling demonstrates a concrete transformation bottleneck and benchmarks show a material benefit.

| Project | Intended role | Licence | V1 decision |
|---|---|---|---|
| Polars | Typed, lazy DataFrame transforms | MIT | Deferred; benchmark against the existing Python/Arrow path before adoption |

The transactional paper ledger remains separate from analytical Parquet files. SQLite from the Python standard library is the local V1 ledger. The research backtest, LightGBM, walk-forward, multi-asset portfolio-backtest and gated paper-simulation commands accept canonical CSV or Atlas Parquet input. The dataset inventory also scans both formats. CSV sidecars are checksum-verified; Parquet embedded source-manifest fields remain unauthenticated claims and do not grant data rights.

## Evaluated engines, frameworks and research libraries

| Project | Intended role | Licence | Decision |
|---|---|---|---|
| [QuantConnect LEAN](https://github.com/QuantConnect/Lean) | Event-driven, multi-market algorithm research and backtesting engine | Apache-2.0 | Strongest full-engine benchmark candidate. Compare fill, fee, data and portfolio semantics against Atlas before integration. |
| [Hummingbot](https://github.com/hummingbot/hummingbot) | Exchange connector and crypto automation framework | Apache-2.0 for core; current docs describe Apache-2.0 or MIT across modules | Strong later connector/execution candidate. V1 uses it as a reference only; connector and strategy paths must be restricted to approved spot use. |
| [PyPortfolioOpt](https://github.com/PyPortfolio/PyPortfolioOpt) | Constrained portfolio optimisation and risk models | MIT | Later research candidate; not a risk-control or compliance engine. |
| [Microsoft Qlib](https://github.com/microsoft/qlib) | AI-oriented quantitative research pipeline | MIT; project metadata marks development status Alpha | Research reference. Defer its larger dependency surface until Atlas baselines and datasets justify a comparison. |
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader) | Event-driven trading and backtesting engine | LGPL | Defer. Current 2.x docs specify Python 3.13–3.15 and pre-release wheels; Atlas currently targets Python 3.12. |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | Crypto strategy, backtesting and dry-run reference | GPL-3.0-only | Reference only until legal review confirms the distribution implications of any reuse. |
| [vectorbt](https://github.com/polakowo/vectorbt) | Vectorised strategy research/backtesting | Apache-2.0 with Commons Clause | Do not embed in a commercial Atlas product without a separate licence; the Commons Clause restricts selling products/services substantially deriving value from the software. |
| PyTorch | Neural-network experimentation | BSD-style plus bundled third-party notices | Defer until a well-defined dataset, baseline and evaluation result justify neural models. |

## Technology selection principles

1. Atlas owns the canonical data contract, strategy proposal interface, independent risk layer, Shariah integration, paper accounting and audit trail.
2. A library's backtester or strategy API cannot bypass Atlas risk and governance gates.
3. Prefer MIT, Apache-2.0 or BSD-style components for easier commercial review, while still checking notices, patents, optional modules and transitive packages.
4. GPL, LGPL and Commons Clause software require a deliberate distribution and legal review before embedding.
5. Software licences do not grant access to, redistribution rights for, or commercial rights to market data.
6. Model weights, pretrained checkpoints, datasets and third-party indicators have their own licence and use terms.
7. Pin dependencies and record the exact version and licence in the release manifest.

## Current sources checked 13 December 2026

- CCXT public/private API separation and unified market-data interface: https://github.com/ccxt/ccxt
- LEAN repository and engine: https://github.com/QuantConnect/Lean
- Hummingbot repository, licence and connector overview: https://github.com/hummingbot/hummingbot and https://hummingbot.org/docs/
- PyPortfolioOpt project and features: https://github.com/PyPortfolio/PyPortfolioOpt
- Qlib repository and project metadata: https://github.com/microsoft/qlib and https://github.com/microsoft/qlib/blob/main/pyproject.toml
- NautilusTrader installation and open-source policy: https://nautilustrader.io/docs/latest/getting_started/installation/ and https://nautilustrader.io/legal/open-source-licensing/
- Freqtrade licence: https://github.com/freqtrade/freqtrade/blob/develop/LICENSE
- vectorbt licence: https://github.com/polakowo/vectorbt/blob/master/LICENSE.md
- DuckDB / Polars integration: https://www.duckdb.org/docs/current/guides/python/polars

## Selective review — 20 December 2026

| Project | Verified licence | Atlas decision |
|---|---|---|
| [TradeMemory Protocol](https://github.com/mnemox-ai/tradememory-protocol) | MIT (master LICENSE checked 20 December 2026) | Adopt the design pattern for closed-trade recall and chained audit evidence. Atlas implements its own workspace-scoped outcome store. Do not embed the upstream single-tenant SQLite server/MCP service or use its integrated DQS calibration as an alpha/risk authority; upstream LIMITATIONS.md marks that calibration as research-stage/unvalidated. |
| [Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) | MIT (main LICENSE checked 20 December 2026) | Use its staged research workflow and broker lifecycle documentation as reference material. Keep Atlas's own data contracts, backtest, walk-forward, portfolio and agent-job engines. No Vibe-Trading runtime or broker code is copied into Atlas. Do not import its optional/bundled Qlib feature assets without their separate notices and licence review. |

The new TradeMemory-inspired store is a small Atlas-native component; it records realized outcomes only when trusted host code supplies a closed-trade record. It is workspace-scoped, append-only, idempotent on (workspace_id, trade_id) and hash-verifiable. It does not make predictions, rank strategies or alter policy/risk decisions.

The Vibe-Trading-inspired work is architectural rather than a package dependency: Atlas retains its own plan → ground → research/backtest → validate → persist evidence flow. Research agents remain unable to approve or submit live orders.
