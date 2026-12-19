# API identity, workspace and agent-session foundation

## Identity and tenant model

- `users`: internal Atlas user records. Email is optional metadata, not an authentication credential.
- `user_identities`: unique external issuer + subject mapping. Identity subjects must be verified by an upstream OIDC/JWT adapter before they are resolved to an internal user.
- `workspaces`: tenant boundary for private research data.
- `workspace_memberships`: per-workspace roles (owner, admin, researcher, reviewer, viewer), with revocation timestamps.
- `agent_sessions`: durable, workspace-owned agent conversation containers.
- `agent_messages`: bounded visible user messages and final assistant responses, linked to a session and its workspace with a composite foreign key and a durable per-session sequence number.

## Authorization rules

All private workspace queries must be scoped by both the authenticated internal user and workspace ID. A workspace ID supplied by a browser is only a selector; it is never proof of access. Use `require_workspace_role` before reading or mutating workspace-owned resources. Return the same not-found result for absent workspaces and non-members to reduce resource enumeration.

The role helpers are policy primitives, not a complete HTTP authentication implementation. Do not trust user IDs from request bodies, headers, or query parameters. Do not create accounts automatically from unverified email claims. An upstream identity adapter must validate token signature, issuer, audience, expiry, and token-use claims before calling `resolve_verified_identity`.

Protected session routes require trusted middleware to install an `AuthenticatedPrincipal` at `request.state.atlas_principal`. The application does not infer identity from browser-supplied headers. With no verified principal installed, routes return HTTP 401. A test middleware can simulate this trusted boundary; it is not a production identity provider.

## Agent session endpoints

- `POST /api/v1/workspaces/{workspace_id}/agent-sessions`: create an empty session. Owner, admin and researcher memberships can create sessions.
- `GET /api/v1/workspaces/{workspace_id}/agent-sessions`: list bounded session metadata for active workspace members.
- `GET /api/v1/workspaces/{workspace_id}/agent-sessions/{session_id}`: read one session and up to 200 most recent visible messages.

Every endpoint requires a verified principal and rechecks active workspace membership. A workspace selector or session UUID does not grant access. Session history is bounded and ordered by a database-allocated per-session sequence number, so same-transaction timestamps cannot reverse user/assistant messages. Database constraints bind each message to both its session and workspace, preventing cross-workspace message attachment.

The internal `append_completed_agent_turn` operation writes the user message and final assistant response atomically after a completed turn. It accepts no hidden-reasoning field and is not exposed as a public message-submission endpoint. Agent execution is not yet invoked by these routes; the provider/runtime, workspace dataset registry and job lifecycle must be connected before a public chat endpoint is enabled.

## Migrations

Set `ATLAS_DATABASE_URL` to a PostgreSQL connection URL, then run:

```bash
python -m pip install -e ".[api]"
alembic upgrade head
```

Generate later schema changes with Alembic and review generated migrations before applying them. Do not use `Base.metadata.create_all` in production; it is only suitable for isolated tests.

## Deployment boundary

This API is not ready for public production traffic until a trusted OIDC/JWT adapter installs the authenticated principal. Keep the API private until token verification is configured and every private route is tested under real identity-provider tokens. No live exchange execution, wallet, signing or withdrawal operation is exposed.
