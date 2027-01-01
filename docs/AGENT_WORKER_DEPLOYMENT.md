# Atlas agent worker deployment

Atlas uses one Vercel project for its FastAPI API and its background agent worker. The API stores jobs in the existing Neon PostgreSQL queue. The Vercel Daemon claims those jobs, executes the bounded agent runtime, and writes results back to Neon. No separate Render service is required.

## 1. Hosting

The worker is declared in the backend repository's `vercel.json` and built from `Dockerfile.agent`.

- Daemon: `atlas-agent-worker`
- Region: Frankfurt (`fra1`)
- Memory: 1 GiB / 1 vCPU
- Instances: one
- Shutdown grace period: up to one hour, allowing an active job to finish before the daemon is replaced.
- Poll interval: five seconds while the queue is empty.

Vercel Daemons are in public beta and are available on Hobby. Hobby includes 5 Active CPU-hours and 420 GB-hours of provisioned memory per month across the team. One 1 GiB instance uses 420 GB-hours after 420 running hours (about 17.5 days). When either quota is exhausted, Vercel stops the team's daemons until the next month or a plan upgrade; Hobby daemon usage is not billed as paid daemon compute. This is a capped development allowance, not unlimited 24/7 hosting.

## 2. Production environment

Vercel Daemon instances receive the backend project's Production environment variables. The existing API configuration must include:

- `ATLAS_DATABASE_URL`
- `NEON_AUTH_BASE_URL`
- `NEON_AUTH_JWKS_URL`
- `ATLAS_EXCHANGE_ENCRYPTION_KEY`
- `ATLAS_ALLOWED_USER_EMAILS`

Add `TINKER_API_KEY` to the backend Vercel project's Production environment as an encrypted/sensitive variable. Do not use a `NEXT_PUBLIC_*` variable, commit the value, or put it in agent context. The frontend is a separate Vercel project and does not need this key.

The worker image defaults to the native Tinker Sampling provider and the Kimi K3.1-Pro renderer:

```dotenv
ATLAS_AGENT_PROVIDER=tinker
ATLAS_AGENT_MODEL=moonshotai/Kimi-K3.1-Pro:peft:262144
ATLAS_AGENT_REASONING_EFFORT=high
ATLAS_AGENT_MAX_TOKENS=4096
ATLAS_TINKER_MAX_PROMPT_TOKENS=16384
ATLAS_AGENT_MAX_REQUEST_COST_USD=0.25
ATLAS_AGENT_RUNTIME_FACTORY=atlas_quant.agents.workspace_runtime:build_runtime_factory
ATLAS_AGENT_WORKSPACE_ROOT=/tmp/atlas-agent-workspaces
ATLAS_AGENT_POLL_INTERVAL_SECONDS=5
```

These are worker defaults in the container image. Project Production variables can override them.

## 3. Durable workspace state and migration

Vercel daemon filesystems are ephemeral, so the worker does not treat `/tmp/atlas-agent-workspaces` as durable storage. Migration `20261231_0014` adds the Neon `agent_workspace_states` table. Apply the migration once to the target Neon branch **before deploying this worker version**:

```bash
ATLAS_DATABASE_URL='<Neon owner/migration connection string>' python -m alembic upgrade head
```

Run migrations with a Neon migration/owner role that has the required DDL and grant privileges; do not use the runtime `atlas_api` connection for migrations. Keep connection strings out of commits, tickets and logs. The API readiness endpoint expects schema revision `20270101_0015`.

Migration `20270101_0015` grants the runtime `atlas_api` role `USAGE` on the branch-local `neon_auth` schema and column-scoped `SELECT` on only `id`, `email`, `name`, `emailVerified` and `banned` in `neon_auth.user`. This is required for the API to validate the verified account before provisioning an Atlas identity and workspace.

To make the initial workbench usable without a dataset-upload flow, the runtime creates a starter workspace the first time it sees a workspace UUID without an operator manifest. It downloads 365 daily BTCUSDT and ETHUSDT candles from Binance's public market-data API and registers them as `btc` and `eth`. Existing operator-managed `workspace.json` manifests are not overwritten.

Before each job, the worker acquires a renewable, database-backed lease for the workspace, then restores its compressed snapshot from Neon. The lease uses short transactions and works with Neon's transaction-mode pooler; it is renewed during longer model calls and verified again before a snapshot is committed. After a successful job, the worker checkpoints SQLite write-ahead logs and writes the updated workspace back to Neon. This preserves registered CSV datasets, research-run artifacts, the paper ledger and its audit chain across jobs and daemon replacement. The snapshot is SHA-256 checked and bounded to 25 MB compressed, 100 MB expanded and 2,048 files. Symlinks, unsafe archive paths, oversized snapshots and integrity failures stop the job rather than being accepted.

A snapshot is committed only after a job completes successfully. A daemon crash before that checkpoint can discard unfinished workspace writes; agent jobs are deliberately not auto-replayed. Job status, final output and visible conversation messages remain in their Neon queue/session tables.

The built-in shared live-market snapshot tool is only registered when `ATLAS_MARKET_DATA_REDIS_URL` is configured. Without that Redis feed, agents can inspect the historical BTC/ETH starter datasets, but they do not receive the browser's live Binance/Bitget WebSocket stream.

## 4. Execution boundaries

The API only enqueues work; it does not call the model inside the request. The daemon claims jobs, renews leases while executing, observes cancellation, and persists completion or failure to Neon. The worker handles `SIGTERM` by finishing the accepted job before exiting, where the configured shutdown grace period permits.

Agent roles remain restricted by the host-side capability allowlist. The Trader role performs historical paper simulations only. The absence of current, operator-supplied instrument review evidence continues to block paper fills where policy requires that evidence. The agent has no live exchange order-submission tool or exchange credentials.

## 5. First verification

After the daemon is active and `TINKER_API_KEY` is configured:

1. Submit a Scout job to inspect the `btc` dataset.
2. Confirm the job transitions from queued to running and then succeeded in the Agent Workbench.
3. Run a Quant or Research task on the `btc` or `eth` dataset and verify its result/evidence.
4. Run a Trader paper simulation without instrument review evidence and confirm it produces no fills and records policy rejections.
5. Cancel a queued job and confirm it becomes cancelled.

A successful agent job proves bounded research or paper work ran. It is not evidence that a live venue is connected, an order was submitted, or a strategy is profitable.
