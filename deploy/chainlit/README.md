# Chainlit native UI — deployment and operations

Chainlit (`packages/prete-chat`) is the production UI in the default Compose
topology. Direct local access uses `http://localhost:3000` (host port 3000,
container port 8000). Production A2A traffic requires the TLS overlay; the base
Compose file uses cleartext A2A for local and CI use. Caddy routes
`chat.prete-a-porter.dev` to `prete-chat:8000`.

```bash
# Local stack (A2A uses HTTP)
docker compose up -d --build

# Production stack (provision the TLS files described below first)
docker compose \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --build

# Public URL when DNS and Caddy TLS are configured
open https://chat.prete-a-porter.dev
```

OpenWebUI (`3001`) and the legacy Next.js frontend (`3003`) are local
development or rollback clients. With the default stack running, start those
two clients and their dependencies with:

```bash
docker compose --profile dev \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --build frontend openwebui
```

LibreChat (`3002`) uses that profile plus its overlay. With the default stack
running, start LibreChat and its dependencies with:

```bash
docker compose --profile dev \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  -f deploy/librechat/docker-compose.librechat.yml \
  up -d --build librechat
```

These clients keep their own stores; they do not replace the public production
route or migrate their accounts and history into Chainlit. For the legacy Next.js
client, use `AUTH_URL=http://localhost:3003`, `WS_URL=ws://localhost:8000/ws/chat`
and include `http://localhost:3003` in `CORS_ORIGINS` if overriding the defaults.
When using SSH tunnels, forward both ports 3003 and 8000. OpenWebUI remains pinned
to v0.13.0; upgrades are independent of this cutover.

| Service | Image | Port | Notes |
|---|---|---|---|
| `prete-chat` | built from `packages/prete-chat/Dockerfile` | `127.0.0.1:3000` → container `8000` | Chainlit 2.12.0; imports the chat core in-process |
| `prete-chat-db` | `postgres:17.6-alpine` (pinned minor) | none | conversation store; internal network only |

## Production cutover and rollback

The commands below are an operator runbook, not an automated migration. Schedule
a maintenance window and notify users that old accounts and chats remain in their
original client. The A2A SDK release changes the wire contract: `prete-chat`,
`chat-orchestrator`, `liturgy-agent`, and `homily-agent` must move together. Stop
public ingress and all four services before changing versions. Start the
candidate with the TLS overlay; the base Compose file uses HTTP between
services. Do not mix old and new A2A versions.

Keep the same Compose project name and deployment directory so named volumes
and relative agent-data bind mounts continue to point at the existing stores.
Use each revision's own Compose file list: the previous list to stop the old
services, the candidate list to start the new stack, and the previous list again
for rollback. If the candidate is in a separate checkout, pass its Compose files
while setting `--project-directory` and `--env-file` to the existing deployment
directory.

### Before switching

When deploying the chat-core extraction (ADR-012), check any external log
collectors, saved queries or alerts that match Python logger names. Shared
runtime modules now emit under `chat_core.*` rather than `chat_orchestrator.*`;
HTTP adapter loggers keep `chat_orchestrator.*`, and Chainlit adapter loggers
keep `prete_chat.*`. Container/service names and quota paths are unchanged.
Update external filters for the candidate and retain the old filters for rollback
as needed.

1. Record the current Git revision, effective Compose file list, project name,
   Caddyfile, and running image IDs/digests. Export that exact project name as
   `COMPOSE_PROJECT_NAME` for every command in this runbook, including commands
   run from a candidate checkout with a different directory name. Confirm the
   existing project with `docker compose ls`, then record its volumes with
   `docker volume ls --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME"`;
   Compose prefixes named volumes with the project name, so changing it selects
   empty stores. For example, replace the value below with the name shown by
   `docker compose ls` before running the remaining commands:

   ```bash
   export COMPOSE_PROJECT_NAME=recorded-project-name
   ```

   Preserve the previous release images (including OpenWebUI) under immutable
   rollback tags or in an image archive.
   Securely back up the runtime environment and any operator overrides; never
   print or commit credentials. Ensure the original revision and configuration
   can be restored. Do not overwrite or reset a dirty checkout.
2. Quiesce writes and take verified, restorable backups of all existing client
   stores (OpenWebUI, legacy SQLite, LibreChat if present, and Chainlit PostgreSQL
   if already initialized). For SQLite use a consistent backup or stop the writer
   first; for PostgreSQL see the backup section below. Preserve quota volumes,
   Caddy volumes and agent data. Do not run `down -v`, volume pruning or cleanup
   of rollback images.
3. Edit the existing ignored `.env` privately rather than replacing it with
   the template. Set `CHAINLIT_URL=https://chat.prete-a-porter.dev`. Verify
   `PRETE_CHAT_DB_PASSWORD` and `CHAINLIT_AUTH_SECRET` are non-empty, non-placeholder
   values. For an existing Chainlit database, retain its actual password and
   session secret; changing POSTGRES_PASSWORD does not update an initialized role.
   New installations can generate both with `openssl rand -hex 32`.
   Confirm A2A credentials and LLM configuration. For Google login, verify both
   credentials, the exact production callback and the explicit invitation list
   (see below). Ensure at least one authorized account can sign in.
   Provision `A2A_TLS_DIR` as described in [`../a2a-tls/README.md`](../a2a-tls/README.md);
   verify the CA and both service certificates, including the `liturgy-agent`
   and `homily-agent` DNS SANs. Keep private keys outside the repository.
4. In a clean checkout of the candidate revision, validate the production
   Compose model with both files. For a source build, pull the external images
   and build every service image before switching:

   ```bash
   docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml config --quiet
   docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml pull
   docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml build
   ```

   For a registry deployment, set `IMAGE_TAG` in the ignored `.env` to the
   tested immutable release tag. The repository publishing workflow currently
   emits `sha-<short-commit>` tags for manually dispatched builds; it does not
   emit a full commit-SHA tag. Set `PULL_POLICY=always` and pull the candidate
   stack:

   ```bash
   docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml pull
   ```

   `docker compose images` lists images referenced by created containers, so
   it does not verify a pre-start pull. Instead, list the candidate model's
   image references and inspect the local image IDs and registry digests:

   ```bash
   docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml config --images | sort -u | while IFS= read -r image; do
     docker image inspect --format '{{.Id}} {{join .RepoDigests ","}}' "$image"
   done
   ```

   Compare every reference, image ID and digest with the tested release record.
   Start only after the comparison succeeds; the start commands below use
   `--pull never --no-build` so Compose cannot replace a verified image with a
   cached or newly pulled tag. Keep the recorded `COMPOSE_PROJECT_NAME` for
   every pull, start, stop, and rollback command. Confirm that DNS/TLS and
   rollback backups are ready.

### Switch the existing deployment

Quiesce public traffic and stop the complete previous stack with that
revision's Compose file list, profiles and project name. For the PR #10 baseline
whose default stack uses the root Compose file:

```bash
docker compose --project-name "$COMPOSE_PROJECT_NAME" -f docker-compose.yml \
  stop caddy prete-chat chat-orchestrator liturgy-agent homily-agent
```

If the recorded previous stack used additional Compose files or profiles, include
that exact file list here. Stop any optional client that conflicts with the
candidate's ports. Check `docker compose ps -a`; stopping containers retains
named volumes. A fresh installation does not need this stop step.

Activate the candidate revision and its verified runtime configuration in the
original deployment directory, preserving `.env`, the project name and the
relative bind-mount roots. Start all four version-coupled services together; the
command also starts their database dependency:

```bash
docker compose --project-name "$COMPOSE_PROJECT_NAME" \
  -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --force-recreate --pull never --no-build \
  prete-chat chat-orchestrator liturgy-agent homily-agent
docker compose --project-name "$COMPOSE_PROJECT_NAME" \
  -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml ps
curl --fail --retry 30 --retry-connrefused --retry-delay 2 http://localhost:3000/health
```

This command uses the source-built images or the registry images verified in the
preflight step. A health response alone does not establish database access:
provision or verify an account, log in, send a test message and reopen the saved
thread before switching the public route. For OAuth-only environments the actual
browser check follows the public route switch; keep a rollback window open.

After the four services are healthy, start Caddy from the same candidate
configuration so public traffic returns only to the new stack:

```bash
docker compose --project-name "$COMPOSE_PROJECT_NAME" \
  -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --no-deps --force-recreate --pull never --no-build caddy
docker compose --project-name "$COMPOSE_PROJECT_NAME" \
  -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  exec -T caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
curl --fail https://chat.prete-a-porter.dev/health
```

Verify the public browser login, streaming, stop/refinement, history
resume after restart, and user isolation. If Google is configured, verify an
invited and an uninvited account, plus password login for an existing linked
account. Check agent errors and unexpected quota behavior without exposing
credentials or conversation content in logs. Separately test legacy login and
WebSocket on port 3003 in a development environment.

### Roll back the A2A release

If a gate fails, stop new traffic and writers before switching. Preserve a
backup of any new Chainlit data. Keep the same Compose project name so the
PostgreSQL and file-store volumes remain attached.

1. With the candidate configuration still active, stop ingress and all four
   candidate services together:

   ```bash
   docker compose --project-name "$COMPOSE_PROJECT_NAME" \
     -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
     stop caddy prete-chat chat-orchestrator liturgy-agent homily-agent
   ```

2. Restore the previous revision, Compose file list, Caddyfile, runtime settings
   and image versions in the same project and deployment directory. Use only the
   previous revision's files; do not pass it the candidate TLS overlay if that
   revision does not contain it. Do not remove volumes or replace PostgreSQL
   data with an older backup.
3. Pull or load the previous release's exact immutable images and confirm their
   IDs and digests match the recorded values. Start all four previous services
   together using that revision's file list, then restore public ingress. For
   the PR #10 baseline whose default stack uses the root Compose file:

   ```bash
   docker compose --project-name "$COMPOSE_PROJECT_NAME" -f docker-compose.yml \
     up -d --force-recreate --pull never --no-build \
     prete-chat chat-orchestrator liturgy-agent homily-agent
   docker compose --project-name "$COMPOSE_PROJECT_NAME" -f docker-compose.yml \
     up -d --no-deps --force-recreate --pull never --no-build caddy
   ```

4. Verify public login, streaming, saved history and health against the previous
   client. Read a saved thread under its owner after rollback. Keep the Chainlit
   and agent volumes intact for investigation or a later retry.

Starting OpenWebUI with the dev profile alone is **not** a public rollback:
the candidate Caddyfile always routes to prete-chat.

## Environment

| Variable | Where | Purpose |
|---|---|---|
| `PRETE_CHAT_DB_PASSWORD` | ignored `.env` | password of the `chainlit` PostgreSQL role; also embedded in the service's `DATABASE_URL` |
| `CHAINLIT_AUTH_SECRET` | ignored `.env` | signs the session cookie (`openssl rand -hex 32`). Rotating it logs everyone out |
| `CHAINLIT_URL` | ignored `.env` | public origin: `https://chat.prete-a-porter.dev` in production, `http://localhost:3000` locally |
| `DATABASE_URL` | Compose service environment | `postgresql+asyncpg://chainlit:…@prete-chat-db:5432/chainlit` enables persistence and login |
| `OAUTH_GOOGLE_CLIENT_ID` / `OAUTH_GOOGLE_CLIENT_SECRET` | ignored `.env` | optional Google OAuth Web application credentials; both required together |
| `PRETE_CHAT_GOOGLE_ALLOWED_EMAILS` | ignored `.env` | required with Google credentials; explicit comma-separated addresses, trimmed and lowercased before exact matching; wildcards are rejected |
| `PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS` | ignored `.env` | optional exact normalized email addresses exempt from this shell's message quota; invalid entries fail startup; empty means no exemptions |

The default Compose service enables PostgreSQL-backed persistence and login.
When running the package outside Compose, only a `postgresql+asyncpg://` URL
enables the data layer; without it, the standalone POC has no history or login.

Chainlit owns new production accounts and conversation history. The legacy
frontend's SQLite data remains in place; no account or conversation migration
runs automatically.

## Users

Password accounts are provisioned by an operator through `scripts/create_user.py`,
which stores a bcrypt hash in user metadata. Optional Google login lets explicitly
invited users create their account on first sign-in. Chainlit has no separate
registration form.

The bcrypt `password_hash` is persisted server-side in user metadata. The
`SerializedSQLAlchemyDataLayer.get_user()` getter is a public/session-safe read
that strips `password_hash`; `get_user_for_auth()` is the dedicated raw,
auth-only read used by the password verification callback. Keep these getters
separate: Chainlit reloads the persisted user when resolving authenticated
sessions and serving `GET /user`. Returning raw metadata from the public getter
would expose the credential verifier through session metadata or `/user`;
passing it into the session user would also expose it in the JWT.

Create or update an account (default stack running, from the repository root):

```bash
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  exec prete-chat uv run python scripts/create_user.py \
  --email don@example.com --name "Don Mario"
```

The password is read from the prompt (`getpass`), so it never lands in the shell
history or the process list. Do **not** add `-T` to `exec`: without a TTY the
prompt degrades.

Non-interactive variant — convenient in scripts, but the password stays in the
shell history and in the process list:

```bash
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  exec prete-chat uv run python scripts/create_user.py \
  --email don@example.com --name "Don Mario" --password 'the-password'
```

Semantics:

- `--email` is the login identifier, normalised with `strip().lower()`; `--name`
  is the display name. An empty password is rejected (`Password must not be
  empty.`).
- Idempotent: when the identifier exists, the command updates its name and hash
  and prints `User … updated.` — this is also how a password is **reset**
  (re-run with the same email). Otherwise it prints `User … created.`
- Storage: one row in `users` (UUID, unique `identifier`) with
  `metadata = {"name": …, "password_hash": "<bcrypt cost 10>"}`. Cost 10 matches
  the legacy frontend, so hashes stay portable.
- Login: the `password_auth` callback in
  `packages/prete-chat/src/prete_chat/auth.py`. An unknown user and a wrong
  password both return `None`, so the login page cannot be used to enumerate
  accounts.
- Runtime requirements: `DATABASE_URL=postgresql+asyncpg://…` (Compose sets
  it) and a non-empty `CHAINLIT_AUTH_SECRET`; without the secret the service
  fails at startup with `ConfigurationError`.
- The database publishes no port, so provisioning goes through `exec`; running
  the script from the host would first require publishing it.

Verification:

```bash
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  exec prete-chat-db psql -U chainlit -d chainlit \
  -c "select identifier, metadata->>'name' as name from users;"
```

`users` has no `display_name` column — the name lives in `metadata`. Deleting a
row from `users` cascades through `threads` and from there to `steps`,
`elements` and `feedbacks` (`ON DELETE CASCADE` in `init.sql`).

Then sign in at <http://localhost:3000> with the email and password, or at the
production hostname when deployed.

## Optional Google login

The native UI uses [Chainlit's built-in OAuth flow](https://docs.chainlit.io/authentication/oauth).
The agents and `/v1` API keep their existing authentication.

1. Create a Google Cloud OAuth client of type **Web application** and configure
   the consent screen for the intended audience. For testing, configure the
   Google-side test audience as required by your Cloud project.
2. Register the exact redirect URI `https://chat.prete-a-porter.dev/auth/oauth/google/callback`
   for production. For local use, register
   `http://localhost:3000/auth/oauth/google/callback`. Set `CHAINLIT_URL` to the
   matching origin. Public deployments require HTTPS; HTTP is accepted only for
   localhost/loopback. Subpath deployment is not supported by this integration.
3. Set both `OAUTH_GOOGLE_CLIENT_ID` and `OAUTH_GOOGLE_CLIENT_SECRET`, then set
   `PRETE_CHAT_GOOGLE_ALLOWED_EMAILS=don@example.com,another@example.com` in the
   ignored `.env`. This is an operator-managed allowlist: use exact addresses,
   with no wildcards or domain matching. Entries are trimmed and lowercased for
   comparison. The credentials, callback origin, and non-empty allowlist must be
   configured before starting the service; incomplete OAuth setup fails startup.
   Leave both credentials empty for password-only operation.
4. Recreate the default `prete-chat` service and sign in with an invited Google
   account:

   ```bash
   docker compose --project-name "$COMPOSE_PROJECT_NAME" \
     -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
     up -d --force-recreate --pull never --no-build prete-chat
   ```

   Check `GET /auth/config` advertises `google` and that the login page offers
   Google alongside the password form.
5. Verify an uninvited account is rejected. For an existing password account,
   sign in with Google, then with its original password, and reopen its history.

The callback requires Google's `verified_email` boolean and stable user `id`.
It rejects every other provider and never stores access tokens. A first allowed
login creates a user; a matching normalized email links to the existing account,
preserving its UUID, history, quota key and server-side password hash. The stored
Google subject must match on subsequent Google logins, including after a password
login. Public user responses never include the password hash.

The email invitation list is intentionally explicit: no wildcards, domain suffix
matching or automatic admission of all Google accounts. Only the operator can
change the list in `.env`. Removing an invitation blocks future Google logins;
it does **not** revoke already issued sessions or disable a separately
provisioned password. Rotate `CHAINLIT_AUTH_SECRET` if all sessions must be
invalidated.

Google Cloud credentials, DNS and public routing are operator configuration.
Unit tests and PostgreSQL callback tests cannot establish that a real Google
browser roundtrip or the production proxy is configured correctly.

## Schema and upgrades

- First boot applies `deploy/chainlit/init.sql` (mounted into
  `/docker-entrypoint-initdb.d`). It is idempotent (`CREATE TABLE IF NOT EXISTS`).
- The schema follows Chainlit's SQLAlchemy data layer DDL, including the columns
  added after 2.0: `steps.command` (2.1.0), `steps.defaultOpen` (2.3.0),
  `steps.modes` (2.9.4), plus `steps.autoCollapse`, which the 2.12.0 code writes
  but the published DDL does not list yet (its absence silently drops tool-step
  inserts: `UndefinedColumnError`). When the docs and the shipped code disagree,
  the code wins; check `Step.to_dict()` in the pinned release.
- **Upgrade procedure (no migration framework):** read the pinned release's
  migration guide → apply the listed `ALTER`s to the database → deploy the new
  image. `docker-entrypoint-initdb.d` runs only on an empty data directory, so an
  existing database needs the manual `psql -f` step. For this release:

  ```sql
  ALTER TABLE steps ADD COLUMN IF NOT EXISTS "autoCollapse" BOOLEAN;
  ```

## Backup and restore

```bash
# Backup
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  exec prete-chat-db pg_dump -U chainlit chainlit > chainlit-$(date +%F).sql

# Restore (empty database)
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  exec -T prete-chat-db psql -U chainlit -d chainlit < chainlit-2026-09-18.sql
```

Conversation content and feedback live in this database and in any backups;
deleting a thread from the UI cascades to its steps, elements and feedback rows.
Retention is an owner decision (plan §29).


For production A2A HTTPS, use the [consolidated TLS overlay](../a2a-tls/README.md)
with the root Compose file. It configures both the in-process Chainlit supervisor
and the separate orchestrator service with the HTTPS endpoints and trusted CA.

## Optional MCP credentials (local experiment only)

Existing databases must reapply the idempotent `deploy/chainlit/init.sql` before
starting the optional MCP overlay. New databases already have the schema.
The migration is additive; no user or thread changes. See [prete-mcp](../../packages/prete-mcp/README.md).
The default Caddy host denies the local credential management and internal
MCP authority paths. The MCP overlay is not a production release configuration.
