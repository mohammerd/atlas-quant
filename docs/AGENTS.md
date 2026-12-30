# Atlas agent architecture

## Purpose

Atlas agents are an orchestration layer over the existing Python data, research, compliance, risk and paper-simulation services. Agents plan and explain work; domain engines perform calculations and enforce policy. Agents never receive direct database connections, arbitrary filesystem access, shell execution, private exchange credentials, wallets or signing keys.

The system defines six specialist roles:

| Agent | Responsibilities | Tool capabilities |
| --- | --- | --- |
| Scout | Inspect registered market datasets and summarise recent validated bars | Dataset and market-data reads |
| Quant | Propose quantitative hypotheses and run bounded historical backtests | Dataset/research reads and one research job per request |
| Research | Compare saved experiment evidence and run supported historical experiments | Dataset/research reads and one research job per request |
| Trader | Request a historical crypto spot paper simulation | Dataset, market, portfolio, risk and policy reads plus one paper simulation |
| Portfolio | Explain paper cash, positions, exposure and simulation results | Paper-portfolio and research reads |
| Audit | Verify paper-ledger hash chains and explain recorded deterministic gate decisions | Audit, portfolio, risk and policy reads |

## Provider and iterative runtime

Provider selection is fixed by the worker environment through ATLAS_AGENT_PROVIDER. The default is `openai_compatible`, using OpenAICompatibleProvider with ATLAS_AGENT_BASE_URL, ATLAS_AGENT_MODEL, and optionally ATLAS_AGENT_API_KEY. The native `tinker` option uses TinkerSamplingProvider and the Kimi K3.1-Pro renderer. It reads TINKER_API_KEY only from the server process environment, defaults to `moonshotai/Kimi-K3.1-Pro:peft:262144`, and applies a pre-inference request-cost ceiling. Install the optional `tinker` dependency extra only on the private worker.

### Strict provider response boundary

The provider accepts one JSON plan object only. It requires exactly four top-level keys: `summary`, `tool_calls`, `evidence`, and `continue_after_tools`. Duplicate JSON keys, non-finite numbers, missing or extra fields, prose surrounding JSON, unsupported content blocks, and truncated provider responses are rejected. A single complete JSON Markdown fence is accepted for provider compatibility, but the parser never extracts an object from surrounding commentary.

Tool calls must use a lowercase registered-tool identifier and an arguments object. Arguments are limited to 16 KB per call, 12 nested levels, 2,048 JSON values, 128 keys per object, and 256 items per array. A plan may contain at most 16 calls, 64 evidence references, and a 4,000-character summary. Evidence kinds are restricted to dataset, experiment, simulation, or audit; timestamps must include a timezone and SHA-256 values must be lowercase 64-character digests. Provider response bodies are capped at 1 MB and plan content at 256 KB.

Invalid output fails closed before any tool handler is invoked. Atlas does not automatically repair or retry malformed plans: doing so could consume additional paid inference and risks changing the model's intended action. The existing runtime then independently resolves every requested tool against the selected role's allowlist and preflights the complete step before invoking any handler.

The endpoint is fixed by the host. Agent output cannot select an endpoint, model, credential, arbitrary URL or tool implementation. Provider responses must be structured JSON plans. Invalid responses are rejected; API keys are not included in error messages or provider-config repr output.

The runtime performs bounded iterative tool use:

1. Resolve the selected agent's fixed profile and capabilities.
2. Present only registered tool descriptions to the model.
3. Preflight every tool call before executing any handler.
4. Invoke only tools whose capability is granted to that role.
5. Return JSON-compatible tool results as untrusted context for the next reasoning step.
6. Stop when the provider returns a final plan or the configured step/tool-call limit is reached.

One agent request may perform at most one state-changing research job or paper simulation. Read-only calls can accompany that operation. Shell commands, arbitrary Python, arbitrary SQL and unregistered network requests are not available.

## Host-side tools

AgentToolServices is a per-user/workspace adapter. The host supplies an explicit dataset ID-to-path catalogue, the paper ledger, run directory, paper settings and trusted review records. The model sees stable dataset IDs, never raw file paths.

Registered tools:

- dataset.inspect: checksum, instrument identity, coverage and provenance for a registered dataset.
- market.data.summary: latest validated market bar from a registered dataset.
- research.backtest.run: existing long/cash backtest engine with reproducible run artefact persistence.
- paper.simulation.run: existing deterministic paper strategy runner and its independent pre-trade gates.
- portfolio.paper.read: balances, positions and final paper-simulation snapshot from the same service instance.
- audit.paper.verify: paper audit-chain verification and recorded risk/Shariah decisions.

## Trader boundary

The initial agent Trader accepts crypto spot datasets only. It rejects equities until the agent adapter uses the existing US-equity readiness, data-rights and corporate-action evidence workflow. It does not support FX transactions, derivatives, short selling, borrowing, leverage or margin.

The Trader cannot set initial cash, position sizing, fees, slippage, risk thresholds, Shariah policy or review evidence. These values come from host configuration. Agent-driven crypto spot paper simulation defaults to requiring a current exact-instrument Shariah review. If the trusted review is absent, the existing policy gate rejects the proposed paper orders. A software review pass is not a fatwa or a universal asset approval.

The Trader calls run_paper_strategy. It does not write ledger rows directly. All orders and fills are historical simulations; no live exchange order, wallet operation, deposit or withdrawal tool exists.

## Evidence and isolation

- Dataset files must be registered by the host before an agent can access them.
- The catalogue should contain only data the current user/workspace is authorised to use.
- Create a separate AgentToolServices instance per workspace. Do not share its catalogue or simulation-session index across tenants.
- Research artefacts retain dataset checksum, run configuration, assumptions and source provenance.
- Tool results and market data are untrusted content, not system instructions.
- Agents cannot approve their own Shariah reviews, edit risk configuration, change deterministic policy or rewrite audit records.
- Missing, stale, mismatched or unverified evidence remains visible and fail-closed where the existing domain gate requires it.
- No blockchain or wallet is required.

## Current integration boundary

The local CLI can run a configured provider against a host-registered dataset directory using atlas agent run. The domain-tool adapters and local paper Trader are implemented. Authenticated hosted API routes, persistent multi-step job orchestration, dashboard agent chat, shared portfolio/session discovery across restarts and continuous forward paper trading remain separate integration tasks. Do not expose local CLI/file services as public endpoints.


## Durable workspace sessions (current API milestone)

The API now persists agent-session metadata and visible completed-turn messages in Postgres. Sessions are owned by one workspace, and messages use a composite database foreign key to bind them to both the session and workspace. Reads re-check active membership; creation requires owner, admin or researcher role. The session-history endpoints fail closed with HTTP 401 unless trusted identity middleware installs an `AuthenticatedPrincipal` in request state after token verification.

Only the visible user prompt and final assistant response are persisted by the internal atomic turn writer. Hidden reasoning is not part of the transcript schema. The new HTTP routes create sessions, list session metadata and read a bounded transcript. They do not yet execute an agent turn or accept public message submissions. Provider/runtime orchestration, durable job status, workspace dataset registration and a production OIDC/JWT adapter remain the next integration steps. Do not expose the API publicly until that identity adapter is configured.


## Durable job queue and worker boundary

The API can enqueue workspace-scoped agent jobs without calling the LLM in the request process. Jobs have explicit queued/running/succeeded/failed/cancelled states, a leased worker claim, cancellation flags and structured results. A separate `atlas-agent-worker` process executes jobs through a workspace runtime factory. The built-in `atlas_quant.agents.workspace_runtime:build_runtime_factory` loads an operator-managed manifest from a persistent workspace volume, creates an isolated per-workspace tool registry and paper ledger, and uses a fixed host-configured model provider. Custom factories remain supported for deployments with a different trusted data catalogue. A worker with an expired lease fails the job rather than automatically replaying a possibly non-idempotent research or paper-simulation side effect. Cancellation is cooperative between provider/tool checkpoints and cannot interrupt an in-flight tool handler.

The built-in manifest registers only workspace-relative CSV/Parquet paths, a SQLite paper ledger, a run directory, observation limits and operator-supplied review evidence. Path traversal, symlink escapes, unknown manifest keys and oversized manifests fail closed. Job context cannot override host paths, provider URLs, secrets or tool handlers. The worker factory exposes the existing research and historical paper tools only; it does not expose live order placement or exchange credentials. See [AGENT_WORKER_DEPLOYMENT.md](AGENT_WORKER_DEPLOYMENT.md) for the deployment contract. Production deployment still requires trusted OIDC/JWT middleware to install the internal authenticated principal before any private API route can be used.

## V0.1 live execution boundary

The V0.1 execution service is a separate, human-operated domain. It is not registered as an agent tool. No agent can read private venue credentials, approve a live order, submit/cancel an order, change the execution halt, or call a broker adapter.

A future agent may prepare a proposal through a narrowly scoped host service, but it still cannot approve or submit it. The trusted host must run the existing deterministic compliance and risk gates, persist the exact pre-trade evidence, and obtain approval from an authenticated human actor. Approval applies only to the matching order fingerprint and expires after a short window.

The persistent workspace halt is checked atomically when an approved order transitions to submission. Only an authenticated human operator may change it. The local SQLite repository is not the production hosted implementation; authenticated workspace-scoped persistence and explicit venue qualification are required before enabling live APIs.

Live scope remains cash-funded spot only, long-only, without borrowing, leverage, margin, short selling, interest/swap charges or derivatives. Live executions must use a separate live-account ledger and reconciler; never mix them into the historical paper ledger.
