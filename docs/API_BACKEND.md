# Vercel deployment and Neon environment

## Deployment topology

The FastAPI backend is deployed as its own Vercel project from the root of this repository. The repository-root `main.py` exports `atlas_quant.api.main:app`; the quantitative package and its API dependencies are installed from `pyproject.toml`.

The Next.js application is maintained separately in [mohammerd/atlas-quant-web](https://github.com/mohammerd/atlas-quant-web) and has its own Vercel project. It calls this backend using the public API base origin configured in its `NEXT_PUBLIC_ATLAS_API_URL` environment variable. The value is an origin only (for example `https://atlas-quant-mu.vercel.app`); the frontend adds the versioned `/api/v1` path. The backend does not host Next.js pages or the Neon Auth browser proxy.

The API exposes health and application routes under `/api/v1`. The backend is not a public database endpoint: identity is verified from Neon Auth bearer JWTs and workspace permissions are checked by the API.

## Preview and Development environment

Use the isolated Neon branch `atlas-quant-backend-dev` for Preview and Development only. Configure these variables on the backend Vercel project:

- `ATLAS_DATABASE_URL`: pooled PostgreSQL connection using the restricted `atlas_api` role. It has read/write access only to the Atlas `public` schema and read-only access to `neon_auth."user"`.
- `NEON_AUTH_BASE_URL` and `NEON_AUTH_JWKS_URL`: exact branch-specific URLs from the same Neon Auth configuration.
- `ATLAS_ALLOWED_USER_EMAILS`: comma-separated verified email addresses for invite-only access. Keep this in Vercel encrypted environment variables, never in committed source.
- `ATLAS_OPEN_REGISTRATION`: set to `true` to admit any verified, non-banned Neon Auth account. Each first-time account receives its own Atlas workspace. Leave `false` for invite-only access. This is an explicit opt-in, not a wildcard email address.
- `ATLAS_CORS_ORIGINS`: JSON array of exact web origins, for example `["https://atlas-quant-web.vercel.app","http://localhost:3000"]`. Wildcards are rejected.
- `ATLAS_ENV=development`: keep Preview and Development on development-safe settings.

The web project separately stores `NEON_AUTH_BASE_URL` and `NEON_AUTH_COOKIE_SECRET). The cookie secret belongs to the Next.js web application and must not be copied into this backend project. The web project also stores `NEXT_PUBLIC_ATLAS_API_URL`; this is a public API origin, not a credential.

For invite-only deployments, populate the email allowlist with the exact approved addresses. For open registration, set `ATLAS_OPEN_REGISTRATION=true`; the allowlist is not used to block registration in that mode. Both modes still require a valid Neon Auth JWT, a verified email in the branch-local Neon Auth database, and a non-banned account. `GET /api/v1/me` provisions a separate Atlas user and owner workspace for each verified identity. API access to other workspaces remains denied without an active membership and an allowed workspace role.

## Production remains separate

Do not copy Preview/Development database credentials or Auth endpoints into Production. Before enabling a Production API deployment, create and migrate a dedicated production Neon branch/database, provision a restricted production database role, configure production Auth email delivery and the exact trusted web origin, and set an explicit account allowlist. Production must have its own values for every database and Auth variable. Do not enable live order capabilities merely by deploying the API.

## Local development

Install the API dependencies and start FastAPI from the repository root:

```bash
python -m pip install -e ".[api]"
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Run the web application separately from [atlas-quant-web](https://github.com/mohammerd/atlas-quant-web), setting `NEXT_PUBLIC_ATLAS_API_URL=http://127.0.0.1:8000`. Neon Auth already permits localhost on the development branch. The web app's local dataset inventory and experiment-artifact routes are development-only; they are not public API endpoints.


# API identity, workspace, sessions and durable agent jobs

## Authentication with Neon Managed Better Auth

The dashboard uses Neon Managed Better Auth for sign-in. The FastAPI API verifies
short-lived EdDSA bearer JWTs against the branch-specific
`NEON_AUTH_JWKS_URL` and checks the issuer against the origin of
`NEON_AUTH_BASE_URL`. The API never trusts an email, user ID, or role supplied
in a request body or custom header.

After token verification, the API reads the matching account from
`neon_auth."user"` on the same Neon branch. It always requires a verified email
and rejects banned accounts. In invite-only mode (`ATLAS_OPEN_REGISTRATION=false`),
the normalized email must match `ATLAS_ALLOWED_USER_EMAILS`. In open-registration
mode (`ATLAS_OPEN_REGISTRATION=true`), any verified, non-banned Neon Auth account
may be provisioned. Email/name profile fields are taken from the trusted Neon Auth
database record, not browser-supplied values.

The first authenticated request provisions the internal Atlas user and
`user_identities` mapping. `GET /api/v1/me` returns the profile and active
workspace memberships, creating the initial `Atlas Quant` owner workspace when
none exists. Workspace roles and per-object authorization remain enforced by
the API on every operation. Neon Auth users and Atlas users are distinct
records; deleting or banning an auth account does not silently transfer its
Atlas workspace ownership.

Local development can use a test identity adapter in tests. Do not add a
development header-based identity shortcut to a deployed API. Production
settings require the Neon Auth base URL, JWKS URL, PostgreSQL connection, and
an explicit admission choice: an email allowlist or `ATLAS_OPEN_REGISTRATION=true`.
Open registration should not be enabled for public production until signup abuse
controls, API rate limits, workspace/job quotas, monitoring and an account recovery
process have been reviewed.

## Identity and tenant model

- `users` and `user_identities` map verified external subjects to active Atlas accounts.
- `workspaces` and `workspace_memberships` form the tenant boundary and role policy.
- `agent_sessions` persist conversations.
- `agent_messages` persist visible user messages and final assistant replies, ordered by a durable per-session sequence.
- `agent_jobs` store queued/running/completed work, request context, lease state, cancellation, and structured final results.

Legacy messages migrated before sequence numbers were introduced may share the same database timestamp. Their original order cannot always be reconstructed from timestamp and UUID metadata alone; do not present ambiguous legacy ordering as verified. New turns allocate consecutive per-session sequence numbers while locking the session row. Back up and review existing transcripts before applying migrations to a database with user conversations.

## Identity and authorization

Every private API endpoint requires an internal `AuthenticatedPrincipal` installed by trusted middleware after cryptographic identity verification. Client headers and request-body user IDs are not trusted. The production adapter verifies Neon Managed Better Auth tokens and resolves the verified account through the branch-local `neon_auth` schema.

Every operation re-checks current workspace membership. Job submission and cancellation require owner, admin or researcher role. Viewers and reviewers may read jobs if they have active workspace membership. A workspace ID or job UUID is never proof of access.

## Current-user endpoint

- `GET /api/v1/me`: provision or resolve the verified Atlas identity admitted by the configured invite-only/open-registration policy and return the account plus active workspaces. The first request creates that user's own default owner workspace if needed.

## Agent job endpoints

- `POST /api/v1/workspaces/{workspace_id}/agent-jobs`: enqueue one agent request. The JSON body contains `session_id`, `task` (up to 10,000 characters), and optional JSON `context` (up to 64 KB).
- `GET /api/v1/workspaces/{workspace_id}/agent-jobs/{job_id}`: inspect state and the final structured result.
- `POST /api/v1/workspaces/{workspace_id}/agent-jobs/{job_id}/cancel`: cancel queued work immediately or request cooperative cancellation of running work.

The HTTP request never calls the model. Enqueuing a job and appending its user message happen in one database transaction. A successful worker completion stores the final assistant message, structured output and job status atomically. Only visible prompts and final assistant summaries enter the conversation transcript; hidden reasoning traces are not persisted.

## Worker process

Workers poll the database and claim jobs under row locks. Each claim receives a lease and one execution attempt. An expired lease is marked failed instead of automatically replayed: this avoids an unsafe automatic duplicate if a worker crashes after a non-idempotent research or paper-simulation tool has already run but before its result is committed. Retrying requires a new user-submitted job.

The worker renews its database lease on a background heartbeat while provider and tool calls are in flight, and also checks cancellation/current workspace research permission at runtime checkpoints. Cancellation cannot interrupt an in-flight provider HTTP call or a tool handler already executing; it is cooperative at runtime checkpoints. If heartbeat renewal or workspace access fails, the worker stops at the next checkpoint and does not automatically replay the job. Tool execution remains bounded by the existing agent runtime, tool allowlist, risk checks and Shariah review gates.

The worker requires an operator-supplied runtime factory because dataset catalogues, paper ledgers, and policy/review configurations are host-owned and workspace-specific. Configure `ATLAS_AGENT_RUNTIME_FACTORY` as `module.path:callable`. The callable is imported by the worker process and must return a function with signature `(workspace_id: UUID) -> AgentRuntime`. That function constructs the workspace's trusted `AgentToolServices`, provider and tool registry. Never derive dataset paths, ledger locations or provider credentials from job context.

Example deployment configuration:

```bash
ATLAS_DATABASE_URL=postgresql+psycopg://...
NEON_AUTH_BASE_URL=https://.../neondb/auth
NEON_AUTH_JWKS_URL=https://.../neondb/auth/.well-known/jwks.json
ATLAS_ALLOWED_USER_EMAILS=owner@example.com
ATLAS_AGENT_BASE_URL=https://your-openai-compatible-provider/v1
ATLAS_AGENT_MODEL=your-configured-model
ATLAS_AGENT_API_KEY=...
ATLAS_AGENT_RUNTIME_FACTORY=my_atlas_runtime:build_runtime_factory
atlas-agent-worker
```

Install the API extra before running migrations or starting a worker:

```bash
python -m pip install -e ".[api]"
alembic upgrade head
```

## Human-approved trading mandates

The API includes persistent mandate approval and revocation records:

- `POST /api/v1/workspaces/{workspace_id}/trading-mandates` stores a new mandate only when the request includes `approval_confirmation: true` and the authenticated actor is a workspace owner or admin. The request contains the complete immutable terms: exact strategy/version, instrument allowlist, side/order/time-in-force scope, quote currency, order/position/gross-exposure and daily-loss caps, slippage, freshness windows and validity dates.
- `GET /api/v1/workspaces/{workspace_id}/trading-mandates` and `GET .../{mandate_id}` expose the mandate and its approval/revocation state to active workspace members.
- `POST .../{mandate_id}/revoke` allows a workspace owner or admin to permanently revoke the mandate with a reason. A revoked mandate cannot be reactivated; a new approval requires a new mandate.

The database stores the exact mandate JSON plus its SHA-256 fingerprint, authenticated approving user, approval time, revocation state and an append-only hash-chained event record. The API verifies the stored terms and event chain before returning a mandate. This detects ordinary data changes but is not tamper-proof against an administrator who can rewrite the database and its event history.

These routes create authority records only. The trusted host-side function `authorize_persisted_mandate` in `src/atlas_quant/api/mandate_authorization.py` now loads the mandate, verifies the full persisted approval/revocation chain, and calls the deterministic `authorize_mandated_order` policy with a host-derived order, pre-trade decision and account snapshot. It returns an allow/block decision only: it does not create an execution proposal, call `ExecutionService`, submit an order or contact a broker. The function is not exposed as a browser or agent tool. An "active" mandate means only that its stored terms are within their date window and it has not been revoked; it does not prove account connectivity, available funds, current market evidence, strategy approval or trading readiness.

All routes depend on `require_authenticated_principal`. The API verifies Neon Auth tokens, checks the corresponding verified Auth user, then maps that identity into Atlas's internal user/workspace model. Only active owner/admin membership can approve or revoke; agents cannot approve, modify or revoke mandates.

## Operational boundaries

This milestone adds a durable queue and worker execution interface, not live trading. Trader tools remain historical crypto spot paper simulations only, using the existing cash-only engine, deterministic risk controls and configured Shariah review policy. There are no exchange trading credentials, live order, wallet, signing, deposit or withdrawal capabilities.

The API does not start workers automatically. Deploy at least one separately managed `atlas-agent-worker` process alongside the API after the runtime factory and identity middleware are configured. Configure database backups, monitoring and worker restart supervision operationally. Result payloads are capped at 1 MB; transcript pages remain bounded.
