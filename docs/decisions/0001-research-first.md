# ADR 0001: Research-first, Shariah-first MVP

- Status: accepted for demo scope.
- Decision: build a local-first research and paper-investment demo before live execution.
- Reason: market data, contract semantics, Shariah governance and strategy validity must be tested independently before capital is exposed.
- Consequences: no broker integration or real orders in Phase 1; equities require instrument-specific review; cash-funded crypto spot is enabled for paper simulation without mandatory per-token review by default (with an optional stricter review setting); FX remains disabled; futures and other derivatives remain blocked.
