# Third-party notices

Atlas Quant's original project code and documentation are licensed under Apache-2.0. Third-party components are not relicensed by Atlas Quant and remain subject to their own licenses, copyright statements, patent terms, trademarks and attribution requirements.

This notice records known direct dependencies and components with particular attribution requirements. It is not a complete software bill of materials. Before each source or binary distribution, inspect the resolved direct and transitive dependencies, verify each exact package version and license, and include all required copyright/license/NOTICE texts. Package manager metadata and upstream license files are authoritative for the resolved version.

## Python dependencies

The direct and optional dependencies are declared in pyproject.toml. The current inventory records these license families for the principal components:

| Component | Purpose | Known license family |
|---|---|---|
| LightGBM | Optional research model | MIT |
| CCXT | Public spot market-data adapter | MIT |
| NumPy | Numeric research dependency | BSD |
| PyArrow | Parquet data handling | Apache-2.0 |
| DuckDB | Local analytical queries | MIT |
| Polars | Optional declared data dependency; not used in core workflows | MIT |
| Hatchling | Python package build backend | MIT |
| pytest and Ruff | Development and testing tools | MIT / MIT |
| FastAPI and SQLAlchemy | Optional API foundation | MIT |
| Alembic | Database migrations | MIT |

Some dependencies may bring transitive packages with different license terms. Review the installed distributions and retain their notices.

## Dashboard dependencies

The dashboard's direct dependencies are declared in apps/dashboard/package.json. The current inventory records the principal framework and UI licenses as MIT, Apache-2.0 or ISC, as applicable. Review every exact installed package and transitive dependency, not only the packages listed in the inventory.

### TradingView Lightweight Charts™

TradingView Lightweight Charts™
Copyright © 2025 TradingView, Inc. https://www.tradingview.com/

The package is distributed under Apache-2.0. It is retained for future research-result visualisations and is not currently mounted in the primary dashboard. When used in a public page or application, display the creator attribution and TradingView link required by the upstream notice. See upstream LICENSE (https://github.com/tradingview/lightweight-charts/blob/master/LICENSE) and NOTICE (https://github.com/tradingview/lightweight-charts/blob/master/NOTICE).

### Lucide

Lucide icons are distributed under the ISC License. See https://github.com/lucide-icons/lucide and the license text in the installed lucide-react package.

## Data, datasets and model artifacts

The Atlas Quant Apache-2.0 license applies to original project code and documentation only. It does not grant rights to market data, exchange data, provider responses, datasets, model weights, pretrained checkpoints, indicators or other external materials.

The repository's sample bars are illustrative fixtures, not market history. Real provider data and user datasets are intentionally excluded from the public source tree. Before sharing any data or model artifact, review its exact license, terms of use, redistribution rights, privacy implications and any attribution requirements.
