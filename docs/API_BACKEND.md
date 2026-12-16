# API identity and workspace foundation

This milestone adds persistence boundaries for Atlas accounts and collaborative research workspaces.

## Data model

- `users`: internal Atlas user records. Email is optional metadata, not an authentication credential.
- `user_identities`: unique external issuer + subject mapping. Identity subjects must be verified by an upstream OIDC/JWT adapter before they are resolved to an internal user.
- `workspaces`: tenant boundary for private research data.
- `workspace_memberships`: per-workspace roles (owner, admin, researcher, reviewer, viewer), with revocation timestamps.

## Authorization rules

All private workspace queries must be scoped by both the authenticated internal user and workspace ID. A workspace ID supplied by a browser is only a selector; it is never proof of access. Use `require_workspace_role` before reading or mutating workspace-owned resources. Return the same not-found result for absent workspaces and non-members to reduce resource enumeration.

The role helpers are policy primitives, not a complete HTTP authentication implementation. Do not trust user IDs from request bodies, headers, or query parameters. Do not create accounts automatically from unverified email claims. An upstream identity adapter must validate token signature, issuer, audience, expiry, and token-use claims before calling `resolve_verified_identity`.

## Migrations

Set `ATLAS_DATABASE_URL` to a PostgreSQL connection URL, then run:

```bash
python -m pip install -e ".[api]"
alembic upgrade head
```

Generate later schema changes with Alembic and review generated migrations before applying them. Do not use `Base.metadata.create_all` in production; it is only suitable for isolated tests.

## Not yet implemented

This does not yet provide login, token verification, invitations, membership-management HTTP endpoints, workspace API routes, dataset storage, research jobs, or paper-portfolio persistence. The health endpoints remain the only public API routes. Keep the API private until authentication and authorization are wired into every data route and tested.
