import hashlib

from django.db import migrations, models

BATCH_SIZE = 1000


def route_digest(workspace_slug, project_slug, task_slug):
    # Freeze this representation: an allocated URL identity cannot be rehashed
    # under a later service's mutable implementation.
    route = f"{workspace_slug}/{project_slug}/{task_slug}"
    return hashlib.sha256(route.encode("utf-8")).hexdigest()


def reserve_existing_urls(apps, schema_editor):
    reservation = apps.get_model("tasks", "TaskUrlReservation")
    task = apps.get_model("tasks", "Task")
    activity = apps.get_model("activity", "ActivityLog")
    database = schema_editor.connection.alias
    batch = []

    def reserve(workspace_slug, project_slug, task_slug):
        if not all(
            isinstance(slug, str) and slug and "/" not in slug
            for slug in (workspace_slug, project_slug, task_slug)
        ):
            return
        batch.append(
            reservation(url_digest=route_digest(workspace_slug, project_slug, task_slug))
        )
        if len(batch) == BATCH_SIZE:
            reservation.objects.using(database).bulk_create(batch, ignore_conflicts=True)
            batch.clear()

    # The current row's actual URL (including archived tasks) is authoritative.
    current_routes = task.objects.using(database).order_by().values_list(
        "project__workspace__slug", "project__slug", "slug"
    )
    for workspace_slug, project_slug, task_slug in current_routes.iterator(chunk_size=BATCH_SIZE):
        reserve(workspace_slug, project_slug, task_slug)

    # Historical deletion events retain the complete route only when both
    # project_slug and task_slug are present. Never guess from a title/ID.
    deleted_routes = activity.objects.using(database).filter(
        action="task_deleted", target_type="task"
    ).order_by().values_list("workspace__slug", "metadata")
    for workspace_slug, metadata in deleted_routes.iterator(chunk_size=BATCH_SIZE):
        if isinstance(metadata, dict):
            reserve(workspace_slug, metadata.get("project_slug"), metadata.get("task_slug"))

    if batch:
        reservation.objects.using(database).bulk_create(batch, ignore_conflicts=True)


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0005_repair_task_archive_db_default"),
        ("activity", "0002_activitylog_activity_ac_workspa_d5a040_idx"),
    ]

    operations = [
        migrations.CreateModel(
            name="TaskUrlReservation",
            fields=[
                (
                    "url_digest",
                    models.CharField(
                        editable=False, max_length=64, primary_key=True, serialize=False
                    ),
                ),
            ],
        ),
        migrations.RunPython(reserve_existing_urls, migrations.RunPython.noop),
    ]
