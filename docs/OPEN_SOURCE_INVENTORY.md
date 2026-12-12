# Open-source inventory — Phase 1 / Research v0.5

This inventory distinguishes dependencies already used from upstream projects evaluated as candidates. Re-check exact versions, transitive dependencies and licences before adopting or commercially distributing any dependency.

## Currently used

| Project | Role | Status |
|---|---|---|
| Python standard library | Data contracts, CSV, HTTP, Decimal arithmetic, feature construction, chronological split logic, baseline backtester and dataset manifest/checksum support | Used |
| LightGBM 4.7.x | Optional binary classifier for the next-period direction research experiment | Optional research dependency; MIT |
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
| [CCXT](https://github.com/ccxt/ccxt) | Crypto exchange market-data interface | MIT | Not currently needed: Atlas uses a narrow read-only Binance public spot adapter. Do not enable private/order APIs by default. |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | Crypto strategy/backtest platform reference | GPL-3.0 | Reference only; require explicit copyleft/commercial distribution review before embedding. |
| [Hummingbot](https://github.com/hummingbot/hummingbot) | Market-making/execution reference | Verify component and dependency licences | Not adopted; market-making is outside demo scope. |

## Model-training clarification
Atlas has **not fine-tuned an LLM or foundation model**. The current v0.3 experiment trains a LightGBM binary classifier on engineered historical features to estimate whether the next bar closes above the decision close. That is supervised tabular model training, not LLM fine-tuning. Qlib is a research framework, not a pretrained trading model. PyTorch is a framework, not a ready-made profitable trading model.

## Compliance obligations
- Retain upstream copyright and licence notices when distributing covered source.
- Review transitive and optional dependencies, model weights, datasets and market-data-provider terms separately.
- Open-source software licensing does not grant financial-data redistribution rights.
- Obtain legal review before a commercial hosted or distributed product.
