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

## 3. Workspace data

The daemon's local filesystem is ephemeral. To make the initial workbench usable without a dataset-upload flow, the runtime creates a starter workspace the first time it sees a workspace UUID without an operator manifest. It downloads 365 daily BTCUSDT and ETHUSDT candles from Binance's public market-data API and registers them as `btc` and `eth`. Existing operator-managed `workspace.json` manifests are not overwritten.

The worker uses the same workspace runtime and role allowlists as the local worker. Agent job status and results are stored in Neon. The starter CSV files and SQLite paper ledger live in the daemon's temporary filesystem and are regenerated after a daemon replacement. Long-lived user-uploaded datasets and durable paper-ledger history still need external object storage or database-backed persistence before being treated as permanent records.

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
