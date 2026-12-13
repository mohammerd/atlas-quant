# Open-source inventory — Phase 1 / Research v0.5

This inventory distinguishes dependencies already used from upstream projects evaluated as candidates. Re-check exact versions, transitive dependencies and licences before adopting or commercially distributing any dependency.

## Currently used

| Project | Role | Status |
|---|---|---|
| Python standard library | Data contracts, CSV, HTTP, Decimal arithmetic, feature construction, chronological split logic, baseline backtester and dataset manifest/checksum support | Used |
| LightGBM 4.7.x | Optional binary classifier for the next-period direction research experiment | Optional research dependency; MIT |
| CCXT | Unified public crypto spot OHLCV ingestion across supported exchanges | Optional `crypto` extra; Atlas adapter is read-only and MIT-licensed |
| NumPy | LightGBM numeric dependency and future quantitative analysis | Optional research dependency; BSD |
| pytest | Unit tests, including optional LightGBM integration | Development dependency |
| Ruff | Lint | Development dependency |
| Hatchling | Python package build backend | Build dependency |
| GitHub Actions | CI runner | Hosted service; official checkout and setup-python actions are used |

## Evaluated candidates — not currently embedded as runtime dependencies

| Repository | Intended role | Upstream licence | Decision |
|---|---|---|---|
| [Microsoft Qlib](https://github.com/microsoft/qlib) | Quant ML research workflows and data tooling | MIT | Still held: upstream installation guidance and current release/source compatibility need resolution against Atlas Python 3.12 before adoption. |
| [LightGBM](https://github.com/lightgbm-org/LightGBM) | First tabular ML model | MIT | Adopted as optional `research` extra, constrained to >=4.7,<5; used for a supervised next-period direction experiment, not LLM fine-tuning. |
| [PyTorch](https://github.com/pytorch/pytorch) | Deep-learning experiments | BSD-style; distributions include third-party notices and component licences | Defer until tabular baselines justify neural models. |
| [QuantConnect LEAN](https://github.com/QuantConnect/Lean) | Multi-asset research/backtesting engine | Apache-2.0 | Leading engine candidate for a later reproducible comparison. |
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader) | Event-driven multi-asset engine | LGPL-3.0; optional build features have additional notices | Defer: current official install docs support Python 3.13–3.15; Atlas CI currently uses Python 3.12. |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | Crypto strategy/backtest platform reference | GPL-3.0 | Reference only; require explicit copyleft/commercial distribution review before embedding. |
| [Hummingbot](https://github.com/hummingbot/hummingbot) | Market-making/execution reference | Verify component and dependency licences | Not adopted; market-making is outside demo scope. |

## Integration decisions checked 13 December 2026

- **CCXT — adopt now for public spot data only.** The Atlas adapter uses the unified OHLCV interface, requires an exchange's native `fetchOHLCV` capability and an explicitly identified spot market, and never configures credentials or calls private/order endpoints. OHLCV coverage, rate limits, symbol formats and the latest possibly incomplete candle remain exchange-specific.
- **Polars, DuckDB and PyArrow — keep optional.** They are already declared in the `data` extra. Adopt them in the production data path only after measured dataset size or query needs justify the added runtime surface. DuckDB is a particularly good local analytical store for CSV/Parquet; Polars is suitable for typed, lazy columnar transforms; PyArrow supplies interoperable columnar formats.
- **QuantConnect LEAN — leading later engine-comparison candidate.** Its Apache-2.0 engine is modular and supports multi-market research/backtesting, but its documented Python algorithm interface currently targets Python 3.11 while Atlas CI uses 3.12. Evaluate it as an isolated engine or container before considering a migration; do not replace Atlas's research contract without parity tests.
- **NautilusTrader — defer.** The project is technically strong and event-driven, but its current 2.x installation guidance requires Python 3.13–3.15 and labels 2.x wheels as release candidates. Its LGPL-3.0 licence and pre-release/runtime boundary need a separate integration and distribution review.
- **vectorbt — do not embed in a commercial Atlas product without a separate licence.** The current upstream project applies Apache-2.0 with the Commons Clause, which restricts selling products or services whose value substantially derives from the software.
- **Microsoft Qlib — research reference, not a runtime dependency yet.** It is MIT-licensed and provides a broad quant-ML research framework, but its package brings a much wider dependency surface and is marked Alpha in its current project metadata. Benchmark selected ideas against Atlas's existing LightGBM/walk-forward pipeline before adopting it.

External references:
- CCXT manual: https://docs.ccxt.com/docs/manual
- LEAN repository and engine docs: https://github.com/QuantConnect/Lean and https://www.quantconnect.com/docs/v2/lean-engine/getting-started
- NautilusTrader installation and licence: https://nautilustrader.io/docs/latest/getting_started/installation/ and https://github.com/nautechsystems/nautilus_trader
- vectorbt licence: https://github.com/polakowo/vectorbt/blob/master/LICENSE.md
- Microsoft Qlib project metadata: https://github.com/microsoft/qlib/blob/main/pyproject.toml

## Model-training clarification
Atlas has **not fine-tuned an LLM or foundation model**. The current v0.3 experiment trains a LightGBM binary classifier on engineered historical features to estimate whether the next bar closes above the decision close. That is supervised tabular model training, not LLM fine-tuning. Qlib is a research framework, not a pretrained trading model. PyTorch is a framework, not a ready-made profitable trading model.

## Compliance obligations
- Retain upstream copyright and licence notices when distributing covered source.
- Review transitive and optional dependencies, model weights, datasets and market-data-provider terms separately.
- Open-source software licensing does not grant financial-data redistribution rights.
- Obtain legal review before a commercial hosted or distributed product.
