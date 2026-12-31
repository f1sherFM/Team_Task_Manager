# TTM 2.0 deployment and recovery

## Workbench release delta

The Workbench and bilingual release adds no schema migrations relative to the
immediately preceding stable application (master at `55dbeeab`). A fully
migrated predecessor therefore has no pending migrations on this release. An
older or partially deployed database may still need earlier migrations. Do not
assume the Git default branch is the revision currently running in production.
The Render blueprint declares `autoDeployTrigger: commit` and invokes
`migrate_for_deploy` before Gunicorn starts; verify the live configured branch,
deployed revision, backup and migration plan before triggering that deployment.
The production secret check now fails closed for missing or weak values; verify
the setting privately before deploying. It accepts a valid existing Render
generated 256-bit value without rotation (see the [signing-key contract](operations-guide.md#production-signing-key)).

Keep the preceding **security-reviewed** stable artifact and its configuration
for an application-only rollback, with the current schema intact. In particular,
`workspaces.0003` from the preceding audit preserves invitation history; its
reverse operation deliberately refuses when duplicate historical invitations
exist. Do not remove those records or force a reverse migration to make the old
constraint fit. If restoring a backup is necessary, account for writes accepted
after the snapshot; prefer a forward fix to data loss.

## Before deployment

- Take and verify a restorable PostgreSQL backup (including the current migration recorder) before the release. Test a restore into a separate database, not production.
- Check the pending migration plan against that database and validate available disk space and long-running transactions. The release adds `Task.is_archived`, tags, checklists, their relationships and indexes.
- For a large existing task table, schedule a maintenance window: the current migration creates a regular index, not a concurrent index. A two-second lock wait limit bounds each *wait*, not the duration of a migration that already obtained its locks.
- Keep a known-good 2.0 application artifact and its configuration for application-only recovery. Do not mix migration commands from different code versions.

## Release and failure behavior

Render Free runs `python manage.py migrate_for_deploy --no-input` before Gunicorn starts. Docker uses the same migration command. On PostgreSQL it sets `lock_timeout = '2s'` on the actual migration connection; the web-server workers do not inherit that session setting. SQLite local development can continue to use ordinary Django migrations.

The corrected `tasks.0003` installs `is_archived BOOLEAN NOT NULL DEFAULT false` in a single migration. Django's Python-only `default=False` would otherwise be removed from the database after adding the column. On databases that already applied the earlier form of `0003` and `0004`, the additive `0005` checks the physical column default and repairs it without dropping the new tables, relationships, or rows. New databases already have that default, so `0005` has nothing to repair.

`tasks.0006` adds a durable reservation table of SHA-256 digests of allocated task routes (`workspace_slug/project_slug/task_slug`). Gate task creation, deletion and parent-resource writes during this one-time backfill, and allow writes again only after all serving workers use the reservation-aware service. Current tasks (including archived tasks) and historical `task_deleted` events with both slug fields are backfilled. Historical deletions without recoverable audit metadata, including logs already lost with their workspace, cannot be reconstructed. The digest contains no readable slug labels, but predictable slugs can be guessed and hashed; it is not anonymization. Reservations deliberately survive task, project and workspace deletion and must not be purged or reversed in ordinary recovery.

If PostgreSQL cannot acquire the migration lock in two seconds, the migration fails and the startup command does not start Gunicorn. Investigate the blocking transaction, verify which migrations have been applied and retry only after it has cleared. Do not remove the timeout or blindly fake migrations. After a successful deployment, check `python manage.py migrate --check`, `python manage.py check_domain_integrity` (including URL reservations), `/healthz/`, `/readyz/`, and an authenticated task creation and archive workflow.

## Recovery / rollback without dropping accepted data

**Never reverse the 2.0 schema migrations in a live database to roll back the application.** Reversing `0003` removes persisted archive flags, tags, checklist data and their relationships. A mere pre-release database restore after accepting 2.0 writes would also discard those writes.

If a deployed application fails:

1. Stop or gate incoming writes during investigation. Take a new verified backup of the current database, including accepted 2.0 data.
2. If a migration timed out, inspect `python manage.py showmigrations tasks`, resolve the blocker and retry `migrate_for_deploy`. Do not start the new app on a partially applied schema.
3. For an application fault after schema upgrade, leave the schema at `0006` and redeploy a previously validated **2.0-compatible** app artifact that retains the authenticated, membership-scoped summary and archived-task permission checks and durable task URL reservations. Prefer a forward fix when such an artifact is unavailable. The older `master` application must not be put back into public service unmodified: it lacks those privacy and archive protections. Keep maintenance mode (or serve a verified compatible artifact) rather than expose the old summary or allow legacy writes to archived tasks solely because inserts are database-compatible.
4. Verify readiness, a new task insert, prior archive flags, and existing tag and checklist relationships before resuming incoming writes.

Regression `tasks.test_rollout_release.ArchiveDefaultRolloutTests` proves that historical `0002` task inserts succeed immediately after corrected `0003` and after `0005`, without providing `is_archived`, and that upgrading an existing schema with a missing default preserves already-accepted archive flags, tags and checklist data. This demonstrates database-level compatibility and an additive repair; it does not certify every legacy application operation against the new schema. `DeploymentMigrationTimeoutTests` exercises the deployment command against an actual PostgreSQL lock, checks that the migration fails safely, then verifies that it can be retried after releasing the blocker.

The complete production backup/restore and platform deployment remain operator checks; no migration is run on production by these regression tests.

### Permanent task deletion and discussion ownership

Workspace owners/admins retain the ability to permanently delete a task. A regular task creator may permanently delete their own task only when it has no comments by another user, including retained soft-deleted comments. Otherwise, archive it to retain its discussion. This rule is checked again after locking the project and task; comments added concurrently cannot bypass the permission check.


### Tag catalog deletion and archived classification

`DELETE /api/workspaces/{slug}/tags/{tag_id}/` accepts unused tags only. An assigned tag returns HTTP 400; the Django admin reports the same domain error. Detach it explicitly from all tasks before retrying deletion. Archived tasks or projects must be restored by an authorized user before changing those assignments. The assignment/delete row-lock protocol prevents races from silently removing newly committed associations. Tag name and color remain shared workspace catalog metadata: renaming or recoloring a tag updates its presentation everywhere, including archived tasks, without deleting their classification links.
