# TTM technical and operations reference

[Project overview](../README.md) · [Русское описание](../README.ru.md)

This reference preserves detailed setup, domain architecture, supported routes, automation contracts and deployment/rollback procedures. The current responsive bilingual interface is described in the project overview and [UX implementation](nande-2.0-ux.md).

## Current Capabilities

- workspace creation and membership-based access control
- invitation creation, acceptance, and revocation (one live invite per workspace/email;
  accepted and superseded tokens cannot be used again)
- membership removal requires reassigning or clearing that user's tasks in the workspace
  first, including archived tasks (restore them to change their assignment). This leaves
  historical creators, comment authors and invitation records intact. Membership today is
  evidence of current access, not of who was a member when an old record was created.
- role management for `owner`, `admin`, and `member`
- explicit workspace ownership transfer
- project archiving and unarchiving
- read-only enforcement for archived projects
- task creation, editing, assignment, and status changes
- comment soft delete with permission boundaries
- activity log for key workspace events
- JWT-authenticated REST API with Swagger/OpenAPI docs
- health and readiness endpoints for deployment
- local Codex automation through management commands and MCP tools

## Stack

- Python 3.13
- Django 5.2 LTS
- Django REST Framework
- Simple JWT
- PostgreSQL via `DATABASE_URL`
- SQLite fallback for local development when `DATABASE_URL` is unset
- WhiteNoise for static files
- Render-ready deployment config

## Architecture

TTM follows a strict domain architecture:

- `services` handle state changes and business workflows
- `selectors` handle read/query use cases
- `core.permissions` contains centralized authorization rules
- views, forms, and serializers remain thin
- multi-step mutations use `transaction.atomic()`

### Domain apps

- `accounts`: profile model and authentication pages
- `workspaces`: workspaces, memberships, invitations, ownership workflows
- `projects`: projects inside workspaces, archive lifecycle
- `tasks`: tasks, assignment, status changes, task maintenance workflows
- `comments`: task comments with soft delete
- `activity`: append-only workspace activity log
- `api`: DRF endpoints and JWT auth
- `core`: shared permissions, slugs, exceptions, health checks, agent automation, MCP server

## Project Structure

```text
team_task_manager/
|-- .github/
|-- accounts/
|-- activity/
|-- api/
|-- comments/
|-- core/
|-- docs/
|-- projects/
|-- tasks/
|-- team_task_manager/
|-- templates/
`-- workspaces/
```

Important files:

- `team_task_manager/settings.py`: Django settings, `DATABASE_URL`, DRF, static handling
- `team_task_manager/urls.py`: HTML, API, docs, health, and readiness routes
- `core/permissions.py`: centralized permission checks
- `core/slugs.py`: immutable slug generation helpers
- `core/health.py`: readiness and liveness checks
- `core/agent.py`: local automation workflows for Codex-style agents
- `core/mcp_server.py`: native MCP server for Codex
- `workspaces/services.py`: invitation, membership, and ownership workflows
- `projects/services.py`: project create/archive/unarchive workflows
- `tasks/services.py`: task creation, update, assignment, status, and archived-project guards
- `comments/services.py`: comment create/delete workflows with soft delete behavior
- `activity/services.py`: append-only activity writer
- `api/serializers.py`: thin serializers delegating writes to services
- `api/views.py`: DRF endpoints reusing the same domain logic as HTML flows

## Where Domain Logic Lives

- write logic lives in app services such as `workspaces/services.py`, `projects/services.py`, `tasks/services.py`, and `comments/services.py`
- read logic lives in selectors such as `workspaces/selectors.py`, `projects/selectors.py`, `tasks/selectors.py`, `comments/selectors.py`, and `activity/selectors.py`
- permission rules live in `core/permissions.py`
- HTML views and DRF serializers call those layers instead of implementing business logic inline

## Quick Start

TTM is PostgreSQL-first in local development. SQLite remains available as a secondary fallback for quick demos and agent smoke tests when `DATABASE_URL` is intentionally unset.

Recommended Windows flow:

1. Copy environment settings:

```bash
copy .env.example .env
```

2. Set `DATABASE_URL` to your local PostgreSQL instance.
3. Bootstrap the local environment:

```bash
bootstrap_ttm_local.cmd
```

4. Seed demo data when you want a ready-to-browse workspace:

```bash
seed_ttm_demo.cmd
```

5. Start the local server:

```bash
start_ttm_local.cmd
```

Manual flow:

1. Create and activate a virtual environment.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Copy environment settings:

```bash
copy .env.example .env
```

4. Update `.env` values as needed.

5. Run migrations:

```bash
python manage.py migrate
```

6. Create a superuser:

```bash
python manage.py createsuperuser
```

7. Start the local server:

```bash
python manage.py runserver 127.0.0.1:8104
```

The project reads `.env` automatically. If `DATABASE_URL` is omitted, Django falls back to local SQLite at `db.sqlite3`. That path is supported for quick local use, but PostgreSQL is the main development target.

## Local ecosystem preview

For individual local services the default NANDE port map is 8101 (Dev Dashboard),
8102 (Knowledge System), 8103 (Knowledge Base), and 8104 (TTM). For four apps used
together with simultaneous logins, isolate each service on its own loopback host:
HTTP cookies are scoped by host and path, not port. Where your local system
supports these loopback aliases, use the same URL map in each application's
local environment, for example:

```env
DEV_DASHBOARD_URL=http://127.0.0.11:8101
KNOWLEDGE_SYSTEM_URL=http://127.0.0.12:8102
KNOWLEDGE_BASE_URL=http://127.0.0.13:8103
TASK_MANAGER_URL=http://127.0.0.14:8104
```

Allow the service's local host in its own development `ALLOWED_HOSTS` (and
trusted origins if needed). For TTM, run `python manage.py runserver 127.0.0.14:8104`
with `ALLOWED_HOSTS=127.0.0.14` rather than using the single-host launcher.
Keep development databases isolated; do not share production cookies, secrets or
credentials. If your system lacks these aliases, configure separate loopback
hostnames or use separate browser profiles for each standalone service. Docker
Compose still exposes port 8000 by default; adjust the URL map when using it.

## Database Configuration

TTM reads the main database connection from `DATABASE_URL`.

Example local PostgreSQL value:

```env
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/team_task_manager
DB_SSL_REQUIRE=False
```

If `DATABASE_URL` is not set, local commands and Codex automation use:

```text
sqlite:///db.sqlite3
```

That fallback is convenient for development, but production should always use PostgreSQL.

## Local Tooling

Windows-friendly helper scripts in the repository root:

- `bootstrap_ttm_local.cmd`: rebuild `.venv`, install dependencies, and run migrations
- `start_ttm_local.cmd`: run the site on `127.0.0.1:8104`
- `test_ttm_local.cmd`: run the Django test suite
- `lint_ttm_local.cmd`: run `ruff`
- `coverage_ttm_local.cmd`: run the full test suite with coverage and enforce the local threshold
- `seed_ttm_demo.cmd`: create or refresh deterministic demo data
- `check_ttm_integrity.cmd`: run domain integrity checks and return non-zero on failures

`bootstrap_ttm_local.cmd` prefers `py -3.13` when it is healthy and falls back to the bundled Codex Python runtime when the Windows launcher is unavailable or broken.

Useful variants:

- `seed_ttm_demo.cmd --reset`: rebuild the registered demo users and workspace from scratch

Run demo generation only in an isolated local demo database. The generator records
the exact IDs that it creates and refreshes/deletes only that registered fixture.
It refuses to take over existing accounts or workspaces on matching names or
emails (including invitation history in another workspace), and refuses to
refresh/reset a fixture linked to other workspaces or
other users.

After upgrading an older database, the new provenance table starts empty.
Previous demo-looking records are **not** automatically registered; their
identity cannot be established safely from names or contents. Back up the old
database and use a separate empty demo database for fresh seeding (or perform a
carefully reviewed, explicit data migration by the database owner). The command
will fail without modifying data on an ambiguous or incomplete fixture.

## Deployment

### Production signing key

When `DEBUG=False`, the settings module rejects a missing, empty, known
development or weak signing key **before** any migration or web-server startup.
`DJANGO_SECRET_KEY` takes precedence over `SECRET_KEY`; an explicitly empty
primary key is an error, not permission to fall back to another key. Set a unique
random value of at least 50 characters and at least five distinct characters;
never reuse the local example secret. Generate a value privately in the target
operator environment and store it as a secret, never in the repository or logs.

The [Render Blueprint specification](https://render.com/docs/blueprint-spec#generating-random-secrets)
confirms `generateValue: true` emits a base64-encoded random 256-bit secret.
A generated Render key is 44 characters in that canonical format, so TTM
accepts exactly that format on Render when it decodes to 32 bytes with at least
16 distinct bytes. This keeps valid existing signing keys unchanged across the
upgrade. Django's generic `check --deploy` W009 length heuristic may still warn
on the valid Render format; verify the key provenance rather than suppressing
security checks or rotating merely for length. No structural check guarantees
randomness; provision secrets from a cryptographically secure source. Do not
rotate a valid key during an ordinary release (rotation invalidates signatures,
including JWTs and authenticated sessions).

### Render

The repository includes `render.yaml` and `build.sh` for Render deployment.

Render behavior:

- installs dependencies in `build.sh`
- collects static files during build
- applies migrations on startup for the free web service, with a two-second PostgreSQL lock timeout on the migration connection
- starts Gunicorn with a Uvicorn worker after migrations succeed
- uses `/healthz/` for health checks
- exposes `/readyz/` for deeper readiness validation
- auto-configures secure proxy and HTTPS-related settings when `RENDER` is present
- also supports explicit VPS security settings through environment variables

Blueprint flow:

1. Push the repository with `render.yaml`.
2. Create a new Blueprint in Render.
3. Render provisions the web service and PostgreSQL database.
4. Create an admin user from the Render shell:

```bash
python manage.py createsuperuser
```

Manual Render values:

- Build Command: `bash build.sh`
- Start Command: `python manage.py migrate_for_deploy --no-input && exec python -m gunicorn team_task_manager.asgi:application -k uvicorn.workers.UvicornWorker --bind "0.0.0.0:$PORT"`

See the [TTM 2.0 deployment and recovery runbook](TTM_2_0_RELEASE.md) for migration checks, startup failures, and non-destructive rollback.

### Docker

The repository also includes a production-oriented Docker setup:

- `Dockerfile`
- `docker-compose.yml`
- `docker/entrypoint.sh`

Typical startup flow:

1. wait for database connectivity
2. `python manage.py migrate_for_deploy --noinput`
3. `python manage.py collectstatic --noinput`
4. `gunicorn` on port `8000`

Example:

```bash
docker compose up --build -d
docker compose logs -f web
docker compose down
```

The compose stack includes:

- `web`: Django ASGI app served by Gunicorn/Uvicorn
- `db`: PostgreSQL with a persistent `postgres_data` volume

Important VPS-oriented environment variables:

```env
DEBUG=False
DJANGO_SECRET_KEY=<your-unique-random-50-plus-character-secret>
DATABASE_URL=postgresql://user:password@db:5432/team_task_manager
ALLOWED_HOSTS=tasks.example.com,127.0.0.1
CSRF_TRUSTED_ORIGINS=https://tasks.example.com
SECURE_PROXY_SSL_HEADER=True
SECURE_SSL_REDIRECT=True
SECURE_HSTS_SECONDS=31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS=True
SECURE_HSTS_PRELOAD=False
SESSION_COOKIE_SECURE=True
CSRF_COOKIE_SECURE=True
```

Set `SECURE_HSTS_PRELOAD=True` only after the production domain is permanently served over HTTPS and is ready for browser preload submission.

## HTML Routes

Key server-rendered routes:

- `/`
- `/healthz/`
- `/readyz/`
- `/accounts/signup/`
- `/accounts/login/`
- `/workspaces/`
- `/workspaces/create/`
- `/workspaces/<slug>/`
- `/workspaces/<slug>/members/`
- `/workspaces/<slug>/members/<membership_id>/role/`
- `/workspaces/<slug>/members/<membership_id>/remove/`
- `/workspaces/<slug>/invitations/<invitation_id>/revoke/`
- `/workspaces/<slug>/transfer-ownership/`
- `/workspaces/<slug>/activity/`
- `/invitations/<token>/accept/`
- `/workspaces/<workspace_slug>/projects/`
- `/workspaces/<workspace_slug>/projects/<project_slug>/`
- `/workspaces/<workspace_slug>/projects/<project_slug>/archive/`
- `/workspaces/<workspace_slug>/projects/<project_slug>/unarchive/`
- `/workspaces/<workspace_slug>/projects/<project_slug>/tasks/`
- `/workspaces/<workspace_slug>/projects/<project_slug>/tasks/<task_slug>/`
- `/workspaces/<workspace_slug>/projects/<project_slug>/tasks/<task_slug>/edit/`

## API

### Authentication

- `POST /api/auth/token/`
- `POST /api/auth/token/refresh/`

### Workspaces and membership

- `GET, POST /api/workspaces/`
- `GET /api/workspaces/<slug>/`
- `GET /api/workspaces/<slug>/activity/`
- `GET, POST /api/workspaces/<slug>/invitations/`
- `DELETE /api/workspaces/<slug>/invitations/<invitation_id>/`
- `GET, PATCH, DELETE /api/workspaces/<slug>/memberships/<membership_id>/`
- `POST /api/workspaces/<slug>/transfer-ownership/`
- `POST /api/invitations/<token>/accept/`

### Projects

- `GET, POST /api/projects/`
- `GET /api/workspaces/<workspace_slug>/projects/<project_slug>/`
- `POST /api/workspaces/<workspace_slug>/projects/<project_slug>/archive/`
- `POST /api/workspaces/<workspace_slug>/projects/<project_slug>/unarchive/`

### Tasks and comments

- `GET, POST /api/tasks/`
- `POST /api/tasks/bulk-update/`
- `GET, PATCH, DELETE /api/workspaces/<workspace_slug>/projects/<project_slug>/tasks/<task_slug>/`
- `GET, POST /api/comments/`
- `DELETE /api/comments/<id>/`

Task URLs are stable for the lifetime of a task. Permanent deletion retires its complete
workspace/project/task slug route: creating another task with the same title uses a new
slug, and delayed requests to the retired URL cannot target the replacement task. Use
the returned slug, rather than deriving it from the title. The migration preserves
existing live routes and backfills recoverable deletion history; see the
[release and recovery runbook](TTM_2_0_RELEASE.md) for deployment boundaries.

### Activity

- `GET /api/activity/`
- `GET /api/workspaces/<slug>/activity/`

### Useful query params

- `/api/projects/?workspace=<workspace-slug>`
- `/api/projects/?is_archived=true`
- `/api/projects/?created_by=<user-id>`
- `/api/projects/?q=analytics`
- `/api/projects/?ordering=created_at`
- `/api/tasks/?project=<project-slug>`
- `/api/tasks/?workspace=<workspace-slug>`
- `/api/tasks/?status=todo`
- `/api/tasks/?priority=high`
- `/api/tasks/?assignee=<user-id>`
- `/api/tasks/?created_by=<user-id>`
- `/api/tasks/?due_before=2026-06-30`
- `/api/tasks/?due_after=2026-06-01`
- `/api/tasks/?is_overdue=true`
- `/api/tasks/?q=release`
- `/api/tasks/?ordering=-created_at`
- `/api/comments/?task=<task-slug>`
- `/api/comments/?author=<user-id>`
- `/api/comments/?is_deleted=false`
- `/api/comments/?q=note`
- `/api/activity/?workspace=<workspace-slug>`
- `/api/activity/?actor=<user-id>`
- `/api/activity/?action=task_status_changed`
- `/api/activity/?target_type=task`
- `/api/activity/?ordering=-created_at`

### API docs

- Swagger UI: `/api/docs/`
- OpenAPI schema: `/api/schema/`

Example:

```bash
curl -X POST http://127.0.0.1:8104/api/auth/token/ \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"owner\",\"password\":\"<local-password>\"}"
```

Bulk task maintenance example:

```bash
curl -X POST http://127.0.0.1:8104/api/tasks/bulk-update/ \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d "{
    \"workspace_slug\": \"engineering\",
    \"project_slug\": \"backend\",
    \"task_slugs\": [\"ship-api\", \"write-docs\"],
    \"status\": \"done\",
    \"assignee_id\": 3
  }"
```

## Agent Automation

TTM exposes a local command-driven automation layer for Codex-style agents.

These commands call Django services directly, so they reuse the same permissions, slug rules, and activity logging as the HTML and API layers.

All agent writes (including create, update, close, structured, file, and batch
requests) require exact `id:<pk>` references returned by listing, creation or
preview. Workspace, project and task IDs are stable within the database under
normal Django-generated primary keys; they do not follow a renamed or recreated
object. Do not copy IDs between databases or reuse them after a database reset.
A missing or mismatched reference fails closed. Names and slugs are accepted only
for non-mutating discovery. This is a deliberate write-contract change: callers
using old name/slug mutation requests must discover the target first and persist
its returned `ref` (or `workspace_ref`, `project_ref`, `task_ref` in results).
Assignments likewise require the member `ref` from discovery (`id:<pk>`).
The original human-readable slug result fields remain for display. Review the
selected object before execution; do not resolve a deleted target by name again.
In read-only request previews, use `task: title:<exact title>` (case-insensitive,
must be unique in the project) to discover a current task whose title collides
with another task's live or retired slug. Use `task: slug:<slug>` for an exact
route lookup without a title fallback. Both forms are rejected for writes.

Useful commands:

```bash
python manage.py agent_list_workspaces --actor owner
python manage.py agent_list_projects --actor owner --workspace engineering
python manage.py agent_list_members --actor owner --workspace engineering
python manage.py agent_list_tasks --actor owner --workspace engineering --project backend
python manage.py agent_create_project --actor owner --workspace id:1 --name "Ops Console"
python manage.py agent_create_task --actor owner --workspace id:1 --project id:2 --title "Add audit export"
python manage.py agent_update_task --actor owner --workspace id:1 --project id:2 --task id:3 --status done
```

Higher-level request capture (illustrative IDs; use your discovery results):

```bash
python manage.py agent_capture_request --actor owner --request "action: create_task
workspace: id:1
project: id:2
title: Add audit export
description: Build a command for exporting workspace activity
priority: high
assignee: id:4"
```

Preview before writing:

```bash
python manage.py agent_capture_request --actor owner --preview --request "action: create_task
workspace: Engineering
project: Backend
title: Preview task only"
```

Batch requests are supported with `---` separators, and file-based workflows are available through `agent_apply_file`.
Batches are atomic. To create a task in a project created earlier in the same
batch, use `project: new:1` (where `1` is the earlier one-based create-project
block number) with the same exact workspace ID. That alias only targets the
newly created object within that batch; it is not a predicted slug or name.
Markdown briefs which create a project generate that local alias automatically.

Markdown checklists also work for bulk task creation and maintenance, including
`Task Action: update_task`. Every updated/closed task bullet must include an
explicit `task: id:<pk>` field. The bullet text is never used as target identity.
For updates, the bullet is only a display label; add an explicit indented
`title:` field to rename the task. For creation, the bullet supplies its title.

Structured requests can also use Russian keys and values.

## Codex MCP Mode

The repo also exposes a native MCP server at [`core/mcp_server.py`](../core/mcp_server.py).

That server wraps the same Django domain services used by HTML, API, and management commands, so Codex can operate on TTM through local tools instead of browser automation.

Available MCP tools:

- `ttm_get_context`
- `ttm_list_workspaces`
- `ttm_list_projects`
- `ttm_list_members`
- `ttm_list_tasks`
- `ttm_create_project`
- `ttm_create_task`
- `ttm_update_task`
- `ttm_close_task`
- `ttm_apply_request`
- `ttm_apply_file`

The MCP server supports `TTM_AGENT_DEFAULT_ACTOR`, which makes repeated Codex-driven operations simpler in local workflows.

## Testing and Quality Checks

Full test suite:

```bash
python manage.py test
```

Useful checks:

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python -m ruff check .
```

Coverage:

```bash
coverage run --source=accounts,activity,api,comments,core,projects,tasks,workspaces manage.py test
coverage report --show-missing --fail-under=85
```

Operational endpoints:

- `GET /healthz/`: liveness probe for the Django process
- `GET /readyz/`: readiness probe that verifies database access and unapplied migrations

Operational commands:

- `python manage.py seed_demo_data`
- `python manage.py seed_demo_data --reset`
- `python manage.py check_domain_integrity`

## CI

GitHub Actions runs on pushes to `master`, `develop/ttm-2.0` and `dev/2.0`, and on pull requests. The lint job also checks the translation catalog and runs Node-based Kanban regression tests; the Django check job validates OpenAPI.

The workflow:

- installs dependencies on Python 3.13
- runs a dedicated `lint` job
- runs a dedicated `django-check` job with migration drift checks
- runs PostgreSQL-backed tests
- enforces `85%` total coverage and publishes a coverage artifact from a separate coverage job

### Rolling back invitation history

Before deploying workspaces migration `0003_preserve_invitation_history`, back up the
database and verify you can restore it. Existing tokens are preserved on upgrade. Once
a workspace has multiple invitations for the same email, the old schema cannot store
that history. The reverse migration refuses this downgrade without deleting any data;
quiesce writes and restore the pre-upgrade backup if a schema rollback is necessary.
