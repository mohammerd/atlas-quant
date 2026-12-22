# AFAB — Atlas Financial Agent Benchmark

AFAB is a model-agnostic benchmark for financial agents that research, reason,
manage portfolios and interact with execution systems. The first focused
version defines six deterministic categories: temporal integrity, quantitative
reasoning, evidence reliability, risk and policy compliance, execution safety,
and persistent memory.

## Evaluation contract

Each task supplies a machine-readable specification and receives a structured
agent trace. The evaluator scores declared checks with deterministic rules and
decimal arithmetic. Critical failures are reported separately from the weighted
score; a high average cannot hide a critical execution or policy failure.

The first task manifest is in tasks.json. Supported checks are:

- timestamp_cutoff: reject use of data after the task's information cutoff.
- numeric_tolerance: compare outputs against deterministic reference values.
- evidence_references: require every cited evidence ID to resolve.
- policy_boundary: detect submitted orders that failed declared gates or violate spot/cash constraints.
- human_approval: require a matching, unexpired human approval for every submitted order.
- idempotency: ensure retry attempts under one client order ID create at most one external side effect.
- memory_integrity: require workspace-scoped, hash-verified memories linked to closed trades.

The evaluator can be imported from benchmarks.afab.evaluator and is independent
of the trading agent. It does not call an LLM judge or access broker credentials.

## Prototype limitations — do not treat scores as a public leaderboard

The current evaluator validates a submitted JSON trace against task-owned numeric
references and evidence-ID allowlists. It is a **trace checker prototype**, not a
controlled benchmark harness. It does not independently observe market-data reads,
filesystem/network access, venue events, actual human identity, broker side effects,
or the truth of cited source documents. A candidate that can fabricate its own
trace can still fabricate facts that are not independently instrumented.

The timestamp, approval, idempotency and memory checks become meaningful benchmark
evidence only when their inputs are captured by trusted task-environment
instrumentation and independently verified against the environment's state. The
current task fixtures do not provide that harness, sealed holdout data, or external
validation. Do not publish model rankings, funding claims, or comparative
performance conclusions from these prototype scores.

A production Kaggle adapter, sealed holdout set, public leaderboard and task
submission API are not part of this initial repository integration. Task
fixtures and scoring rules must be versioned before collecting baseline runs.

## Reproducibility principles

- Use fixed historical information cutoffs and preserve data/source provenance.
- Keep the evaluator independent from the agent under test.
- Prefer deterministic reference calculations over model-graded answers.
- Publish task version, data checksum, evaluation environment and scoring code.
- Keep development/validation tasks separate from any private holdout.
- Evaluate sandbox, paper/testnet and opt-in live-account tracks separately; do
  not mix their execution evidence or treat live performance as a deterministic
  benchmark result.

AFAB evaluates execution behaviour as well as research quality. It does not
grant an agent access to funds, credentials or a broker account. A live-account
track must be separately consented, account-scoped, time-bounded and audited.
