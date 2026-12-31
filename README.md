# Team Task Manager

**NANDE • Tasks / Workbench 2.0**

[English](README.md) · [Русский](README.ru.md)

A collaborative workspace for turning projects into actionable tasks. TTM brings deadlines, assignments, checklists, discussions and team activity into one server-rendered workbench, backed by a permission-aware Django domain model.

`Python 3.13` · `Django 5.2 LTS` · `PostgreSQL 15+` · `DRF + JWT` · `Bootstrap / HTMX / SortableJS`

## A workbench for the whole team

![Today in English — upcoming deadlines, project activity and workspaces](docs/screenshots/workbench-today-en.webp)

| Workspace | What you can do |
| --- | --- |
| **Today** | See approaching deadlines, relevant activity and workspaces; open an authorized task directly. |
| **Workspaces & projects** | Organize team work, invite colleagues, manage memberships and roles, transfer ownership, and archive finished projects. |
| **Board & list** | Create tasks, filter by status, priority, assignee, deadline or visibility, and track progress. Quickly create or move cards on the Kanban board. |
| **Task detail** | Set status, priority and due date, assign members, maintain checklists and tags, and discuss work in comments. |
| **Activity** | Review recorded workspace events while keeping access scoped to membership. |

### Organize work visually

![Russian Kanban board — localized filters, task cards and status columns](docs/screenshots/workbench-board-ru.webp)

Board and List share the same task form and filters. HTMX updates the view without a full reload, and project-scoped drafts survive compatible swaps. On mobile, columns stack or scroll within the board. Native List, task creation, filtering and status changes remain available without JavaScript.

### English and Russian, including mobile

![Today in Russian — localized dates, navigation and actions](docs/screenshots/workbench-today-ru.webp)

<p>
  <img src="docs/screenshots/workbench-mobile-ru.webp" width="320" alt="Russian Today page on a narrow mobile viewport">
</p>

Switch **RU / EN** in the shared NANDE navigation. Your selected language is remembered and carried across configured ecosystem links. Menus, forms, validation, status labels and interactive messages follow the selected language; user-authored text, task identifiers and machine-facing contracts do not change. Screenshots are from the actual application running with synthetic local demonstration data, not design mockups.

## Run locally

Install Python 3.13 (the CI runtime) and PostgreSQL for the recommended setup. Clone the repository and work from its root.

```bash
git clone https://github.com/f1sherFM/Team_Task_Manager.git
cd Team_Task_Manager
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

On Windows Command Prompt, activate `.venv\Scripts\activate.bat` and use `copy .env.example .env` instead. Alternatively, after configuring `.env`, run `bootstrap_ttm_local.cmd` to install dependencies and migrate, then `start_ttm_local.cmd`.

Set `DJANGO_SECRET_KEY` to a development-only secret and `DATABASE_URL` to your own local PostgreSQL connection. A fresh SQLite database at `db.sqlite3` is an alternative for a quick local demonstration: remove the `DATABASE_URL` line from `.env` and unset the variable in your shell (an empty value is not a valid database URL). Keep `DEBUG=True` and local host/origin settings for this development flow.

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8104
```

Open [http://127.0.0.1:8104/](http://127.0.0.1:8104/), sign in and create a workspace.

> **Demo data:** on a separate, isolated local demo database you can run `python manage.py seed_demo_data` (or `seed_ttm_demo.cmd`). The command registers the fixture identities, refuses ambiguous existing records, and supports `--reset` only for the registered demo fixture. Never seed/reset a production or shared workspace database. See the [safe seeding and local tooling guide](docs/operations-guide.md#local-tooling).

## Architecture & access

The HTML workbench, REST API and local agent tools share domain services and authorization boundaries.

```text
HTML / HTMX     REST API     CLI / MCP
          \        |        /
      selectors / services
       centralized permissions
      transactions & activity log
                  |
              PostgreSQL
```

- **Reads:** selectors use scoped queries; views and serializers stay thin.
- **Writes:** services hold business rules; multi-step mutations use transactions.
- **Access:** workspace roles `owner`, `admin`, and `member` share centralized permission checks. Archived projects are read-only; removing members requires reassigning or clearing their tasks first.
- **History:** invitations preserve accepted and revoked records; comments support soft deletion; task route slugs are not reused after deletion. The activity log captures key mutations.

See [domain architecture and full route reference](docs/operations-guide.md#architecture) and [centralized permissions](core/permissions.py).

## REST API and agent automation

| Interface | Entry point |
| --- | --- |
| HTML workbench | `/`, `/workspaces/` |
| JWT authentication | `POST /api/auth/token/`, `POST /api/auth/token/refresh/` |
| Workspaces, projects, tasks, comments, activity | `/api/workspaces/`, `/api/projects/`, `/api/tasks/`, `/api/comments/`, `/api/activity/` |
| API documentation | `/api/docs/` (Swagger), `/api/schema/` (OpenAPI) |
| Health / readiness | `/healthz/`, `/readyz/` |
| Ecosystem summary | `/ecosystem/summary/` |

The management commands support local discovery and execution through the same domain rules, for example:

```bash
python manage.py agent_list_workspaces --actor owner
python manage.py agent_list_projects --actor owner --workspace engineering
python manage.py agent_list_tasks --actor owner --workspace engineering --project backend
```

The native [MCP server](core/mcp_server.py) offers context, list and task/project mutation tools for local agents. Use explicit `id:<pk>` references returned by discovery for writes, never infer an ID from a name or slug. The actor and workspace/project names above are illustrative; adapt them to your local data. See the [complete API and agent guide](docs/operations-guide.md#api) for structured requests, atomic batches, previews and MCP tools.

## Part of NANDE

TTM is the collaboration and task-execution product in the four-repository ecosystem:

- [Dev Dashboard](https://github.com/f1sherFM/Dev_Dashboard) — Home and project activity.
- [Knowledge System](https://github.com/f1sherFM/knowledge_System) — personal notes and connections.
- [Knowledge Base](https://github.com/f1sherFM/knowledge_base) — publishing and discovery.
- **Team Task Manager** — workspaces, projects and accountable tasks.

Configure `DEV_DASHBOARD_URL`, `KNOWLEDGE_SYSTEM_URL`, `KNOWLEDGE_BASE_URL` and `TASK_MANAGER_URL` in your environment to match the actual running services. The default development ports are Dashboard **8101**, Knowledge System **8102**, Knowledge Base **8103**, and TTM **8104**. For simultaneous authenticated use of multiple local apps, assign each service a distinct loopback host (see the [local ecosystem preview](docs/operations-guide.md#local-ecosystem-preview)); browser cookies are shared across ports on the same host. Docker Compose keeps its standalone host port 8000; when using it, set `TASK_MANAGER_URL` in the other services to its actual address. Navigation does not grant authorization or share session credentials. Keep each product's normal access controls intact.

## Quality & maintenance

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
python manage.py spectacular --validate --fail-on-warn --file schema.yaml
python -m ruff check .
python scripts/check_locales.py --audit-marked
node --test tasks/tests_js/kanban.test.cjs
```

CI (Python 3.13, PostgreSQL 15 and Node.js 22) runs lint, checks, the PostgreSQL suite and coverage with an 85% threshold. For the opt-in Chromium UX tests, catalog compilation and locale regression procedures, see [UX implementation](docs/nande-2.0-ux.md) and [localization](docs/localization.md).

### Deployment and deeper documentation

Production should use PostgreSQL, explicit hosts and trusted origins, TLS and secure cookies. With `DEBUG=False`, startup refuses missing, empty, known development, or weak signing keys. Set a unique `DJANGO_SECRET_KEY` (or fallback `SECRET_KEY`) of at least 50 characters with at least five distinct characters; Render-generated 256-bit keys are also accepted in their canonical base64 form. This repository includes a Render blueprint and a Docker Compose setup. Back up the database and verify restoration before migrations. Render may automatically deploy commits on its configured branch; this workbench documentation describes repository contents, not a confirmed production deployment. Verify the configured branch, currently deployed revision and migration plan before merging a release.

- [Technical and operations reference](docs/operations-guide.md) — setup, deployment, full API routes, local CLI/MCP, demo safety and recovery.
- [TTM 2.0 release and recovery runbook](docs/TTM_2_0_RELEASE.md) — migration safety, deployment and rollback.
- [Workbench UX implementation](docs/nande-2.0-ux.md) · [Shared design system](docs/design-system.md) · [Localization](docs/localization.md).
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [CI workflow](.github/workflows/ci.yml).
