# Contributing to Atlas Quant

Thank you for considering a contribution.

## Before opening a pull request

1. Read the README, architecture, agent boundaries, and relevant data/research contracts.
2. Check open issues and pull requests so work is not duplicated.
3. For a substantial change, open an issue or discussion first to agree on scope.
4. Keep changes focused. Avoid introducing dependencies unless there is a clear need and their license, maintenance and security posture have been reviewed.
5. Never commit API keys, credentials, private research data, exchange exports, account information, local databases, or generated private artifacts.

## Development environment

Python 3.12 or newer is required. The dashboard uses Node.js 22.3 or newer.

Python:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,research,crypto,data,api]"
pytest
ruff check src tests
```

Dashboard:

```bash
cd apps/dashboard
npm install --no-audit --no-fund
npm run typecheck
npm run lint
npm run build
npm run test:e2e
```

Run the checks relevant to the files you changed. Include tests for changed behavior and update documentation when public behavior, interfaces, data contracts or policy boundaries change.

## Research and financial safety

- Do not present illustrative or synthetic data as historical market data.
- Do not claim that backtest results establish future performance.
- Preserve timestamp cutoffs, chronological splits, provenance and reproducibility.
- Do not weaken default-deny controls, risk checks, audit records or human approval boundaries to make a test pass.
- Never add live order placement, credential access, withdrawals, wallet signing or unattended execution without a separately reviewed design and explicit maintainer approval.
- Do not describe a software policy result as investment advice, regulatory approval, or a universal religious ruling.

## Pull request expectations

A pull request should explain the problem, the design, user-visible effects, tests run, data/licensing implications and any security considerations. Keep unrelated formatting changes out of functional pull requests. Avoid committing generated build artifacts or local datasets.

By intentionally submitting a contribution for inclusion, you agree that it is submitted under the Apache License, Version 2.0, as described in section 5 of that license, unless you clearly state otherwise at the time of submission. This does not override a separate written agreement.

## Questions

Use GitHub Issues for public project questions. Do not disclose security vulnerabilities in public issues; follow SECURITY.md.
