# Atlas agent worker deployment

This guide configures the built-in runtime for the existing durable agent-job queue. The worker executes research and historical paper-simulation tools only. It does not have a live broker adapter, exchange credentials, order-submission tool, or authority to approve a trading mandate.

## 1. Install and configure the worker

Run the worker as a separate, long-lived process alongside the authenticated Atlas API. Use Python 3.12 and install the API and data extras:

```bash
python -m pip install -e ".[api,data,tinker]"
```

Configure the same production database and Neon Auth values used by the API. The worker currently instantiates the shared `Settings` contract, so production validation also requires an encrypted exchange-key setting and an explicit email allowlist (even though agent tools do not receive exchange credentials).

Required environment:

```dotenv
ATLAS_ENV=production
ATLAS_DATABASE_URL=<hosted-postgresql-url>
NEON_AUTH_BASE_URL=<neon-auth-base-url>
NEON_AUTH_JWKS_URL=<neon-auth-jwks-url>
ATLAS_EXCHANGE_ENCRYPTION_KEY=<64-hex-character-key>
ATLAS_ALLOWED_USER_EMAILS=<owner-email>

ATLAS_AGENT_RUNTIME_FACTORY=atlas_quant.agents.workspace_runtime:build_runtime_factory
ATLAS_AGENT_WORKSPACE_ROOT=/var/lib/atlas/agent-workspaces

ATLAS_AGENT_PROVIDER=tinker
ATLAS_AGENT_MODEL=moonshotai/Kimi-K3.1-Pro:peft:262144
TINKER_API_KEY=<Tinker-key-from-secret-manager>
ATLAS_AGENT_REASONING_EFFORT=max
ATLAS_AGENT_MAX_TOKENS=8192
ATLAS_TINKER_MAX_PROMPT_TOKENS=32768
ATLAS_AGENT_MAX_REQUEST_COST_USD=0.25

# Optional shared public spot feed (same private Redis URL used by the API/feed worker)
ATLAS_MARKET_DATA_REDIS_URL=rediss://<private-redis-endpoint>
```

The model endpoint and credentials are process configuration. Do not put them in a workspace manifest, user message, agent context, source file, or Git repository. The provider adapter accepts HTTPS endpoints (HTTP is allowed only for localhost development). Optional provider controls are `ATLAS_AGENT_TIMEOUT_SECONDS` and `ATLAS_AGENT_MAX_TOKENS`. The adapter rejects malformed, ambiguous, oversized, or truncated model plans before tool execution; it requires the exact Atlas JSON plan contract and does not issue automatic repair retries. The Tinker provider uses the native `SamplingClient` SDK and the `tml-renderers` Kimi K3.1-Pro renderer; it does not route Kimi through the Tinker Serving OpenAI-compatible beta. Install the optional `tinker` extra only on the private worker image. The provider uses the model's maximum reasoning effort by default and parses the renderer's final assistant content before applying the same strict Atlas JSON-plan validator.

The default Kimi preflight spend ceiling is USD 0.25 per provider request. Before sampling, Atlas estimates input at the uncached prefill rate and output at the configured maximum sample-token rate, then rejects a request that exceeds the configured ceiling. Defaults are 32,768 prompt tokens and 8,192 generated tokens. Set `ATLAS_AGENT_MAX_REQUEST_COST_USD` only to a value explicitly approved by the operator; it is not a substitute for monitoring account-level usage. Invalid model JSON is rejected without an application-level repair call. The Tinker SDK may perform its own transport-level handling for transient API failures.

For the previous OpenAI-compatible path, set `ATLAS_AGENT_PROVIDER=openai_compatible`, then configure `ATLAS_AGENT_BASE_URL`, `ATLAS_AGENT_MODEL`, and optionally `ATLAS_AGENT_API_KEY`. The provider defaults to `openai_compatible` if the selector is omitted.

For the existing Neon project, the built-in provider can use Neon AI Gateway without an additional adapter. Configure its branch-scoped `NEON_AI_GATEWAY_BASE_URL` and `NEON_AI_GATEWAY_TOKEN` plus `ATLAS_AGENT_MODEL`; omit `ATLAS_AGENT_BASE_URL` and `ATLAS_AGENT_API_KEY` in this mode. Explicit Atlas provider variables override the Neon gateway values. Use the model ID returned by the gateway's `/v1/models` endpoint. The gateway supports OpenAI-compatible chat completions, so the existing structured-output provider continues to validate every plan and tool call. Enabling the gateway and buying prepaid credits are separate operator actions; the worker will not provision them.

When `ATLAS_MARKET_DATA_REDIS_URL` is configured, the runtime also registers read-only `market.data.live_snapshot` and `market.data.recent_events` tools for every specialist role. These tools consume the same Redis-backed public feed as the Markets terminal. The Redis URL stays in process configuration; it is never placed in agent context or tool arguments. Without the URL, the live-feed tools are omitted and existing workspace dataset tools continue to work. See [shared live market-data plane](SHARED_MARKET_DATA.md).

Create the workspace root on a persistent worker volume and start the process:

```bash
mkdir -p /var/lib/atlas/agent-workspaces
atlas-agent-worker
```

The API enqueues jobs in PostgreSQL; the worker polls that queue, renews the job lease, observes cancellation between provider/tool checkpoints, and persists the result. Start with one worker process for the single-owner V1 deployment. Keep the worker process private; it has no public HTTP listener.

## 2. Register each workspace's data

Create one directory named with the exact Atlas workspace UUID:

```text
/var/lib/atlas/agent-workspaces/
  <workspace-uuid>/
    workspace.json
    datasets/
      BTCUSDT-1d.csv
    state/
```

The operator-managed `workspace.json` is the only source of dataset registration and paper-ledger locations. Example:

```json
{
  "datasets": {
    "btc-1d": "datasets/BTCUSDT-1d.csv"
  },
  "paper_ledger": "state/paper-ledger.sqlite3",
  "run_dir": "state/runs",
  "max_dataset_observations": 100000,
  "shariah_reviews": {}
}
```

Supported manifest fields are:

| Field | Requirement |
| --- | --- |
| `datasets` | Required; 1–100 stable dataset IDs mapped to workspace-relative CSV or Parquet files. |
| `paper_ledger` | Optional; defaults to `paper-ledger.sqlite3` in the workspace. Must be a SQLite file. |
| `run_dir` | Optional; defaults to `runs` in the workspace. |
| `max_dataset_observations` | Optional; integer from 3 to 1,000,000. Defaults to 100,000. |
| `shariah_reviews` | Optional; operator-supplied instrument review records. Defaults to an empty mapping, which keeps crypto paper trades rejected where review is required. |

All dataset, ledger, and run paths are resolved inside the workspace directory. Absolute paths, parent-directory traversal, symlink escapes, duplicate dataset registrations, unsupported fields and oversized manifests are rejected. Use filesystem permissions to keep source datasets read-only and allow the worker to write only to the workspace state directory. Keep this volume private and backed up.

A review record must include the exact `instrument_id`, a supported status, reviewer, methodology, decision reference, timezone-aware ISO-8601 `reviewed_at` and `expires_at`, and optional `transaction_scope: "spot"`. Expiry must follow the review time. The worker does not create, infer or approve review evidence. Missing, expired or non-approved evidence remains subject to the existing deterministic policy gates; a manifest entry is not a replacement for independent human review.

## 3. Runtime and permission boundary

Set `ATLAS_AGENT_RUNTIME_FACTORY` to `atlas_quant.agents.workspace_runtime:build_runtime_factory`. The worker supplies the workspace UUID from the claimed database job; the factory then loads only that UUID's manifest and creates a separate `AgentToolServices`, `PaperLedger`, tool registry and bounded `AgentRuntime`.

The model receives stable dataset IDs and tool descriptions, never raw filesystem paths, database connections, credentials or arbitrary handlers. Job context is untrusted and cannot override the manifest or provider endpoint. Each role keeps its existing capability allowlist. Trader can request a historical paper simulation only; the existing one-side-effect and step/tool-call limits remain active.

This factory does **not** enable autonomous live trading. The V1 live path remains disabled until trusted account-derived RiskContext, authenticated order proposal/approval/submit/reconcile/cancel routes, a separate reconciled live ledger, venue Testnet qualification, a persistent halt, and the documented failure/recovery drills are complete. LLM agents must never receive private exchange credentials or a broker adapter.

## 4. Operational checks

Before allowing workspace jobs:

1. Verify the worker can connect to the same PostgreSQL database as the API and that the workspace UUID has a valid operator manifest.
2. Submit a Scout task that inspects one registered dataset; confirm the output includes the dataset checksum and no absolute path.
3. Submit a Quant or Research task to run a supported historical backtest; verify the saved run artefact is present under the workspace run directory.
4. Submit a Trader paper-simulation task without review evidence; confirm it produces no fills and records deterministic rejections. Add only genuine, current, instrument-specific evidence through the operator process before testing any approved paper path.
5. Cancel a queued/running job and confirm the job reaches a terminal state. Test worker restart and lease-expiry behavior before relying on the service.
6. Back up PostgreSQL and the persistent workspace volume together; exercise restore before production sign-off.

The worker's success means a research or paper job ran. It is not evidence that a live venue is connected, that an order was submitted, or that a strategy is profitable.
