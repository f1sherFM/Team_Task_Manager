from itertools import groupby

from django.db import IntegrityError, connections, transaction

from activity.services import log_activity
from core.exceptions import DomainError, DomainPermissionError
from core.permissions import (
    can_archive_task,
    can_assign_task,
    can_change_task_status,
    can_create_task,
    can_delete_task,
    can_manage_tags,
    can_restore_task,
    can_update_task,
)
from core.slugs import create_with_unique_slug
from projects.models import Project
from tasks.models import (
    Task,
    TaskChecklistItem,
    TaskPriority,
    TaskStatus,
    TaskTag,
    TaskUrlReservation,
)
from tasks.url_identity import get_reserved_task_slugs, task_url_digest
from tasks.validators import validate_hex_color
from workspaces.models import Membership, Workspace

UNSET = object()


def _lock_project_for_write(project_id: int) -> Project:
    # Parent first, then task, then any checklist/comment row. This also keeps
    # a project's archive transition and task writes from crossing each other.
    try:
        return (
            Project.objects.select_for_update(of=("self",))
            .select_related("workspace")
            .get(pk=project_id)
        )
    except Project.DoesNotExist as exc:
        raise DomainError("Project no longer exists.") from exc


def lock_task_for_write(*, task: Task) -> Task:
    """Reload the task under the shared write-lock protocol inside atomic()."""
    project = _lock_project_for_write(task.project_id)
    try:
        locked_task = Task.objects.select_for_update(of=("self",)).get(
            pk=task.pk, project_id=project.pk
        )
    except Task.DoesNotExist as exc:
        raise DomainError("Task no longer exists.") from exc
    locked_task.project = project
    return locked_task


def _lock_checklist_item_for_write(item: TaskChecklistItem) -> TaskChecklistItem:
    task = lock_task_for_write(task=item.task)
    try:
        locked_item = TaskChecklistItem.objects.select_for_update().get(pk=item.pk, task=task)
    except TaskChecklistItem.DoesNotExist as exc:
        raise DomainError("Checklist item no longer exists.") from exc
    locked_item.task = task
    return locked_item


def _lock_tags_for_workspace(
    *, tags: list[TaskTag], workspace_id: int, current_ids=()
) -> list[TaskTag]:
    """Reload requested tags and lock affected catalog rows before M2M writes.

    Task writers already hold project/task locks, then acquire tags by PK.
    Catalog deletion holds its tag lock before cascading through associations.
    Missing old associations are harmless; missing requested tags are not.
    """
    requested_ids = [tag.pk for tag in tags]
    if None in requested_ids:
        raise DomainError("Tag no longer exists.")
    affected_ids = set(requested_ids) | set(current_ids)
    locked = {
        tag.pk: tag
        for tag in TaskTag.objects.select_for_update(of=("self",))
        .filter(pk__in=affected_ids)
        .order_by("pk")
    }
    if any(pk not in locked for pk in requested_ids):
        raise DomainError("Tag no longer exists.")
    selected = [locked[pk] for pk in requested_ids]
    if any(tag.workspace_id != workspace_id for tag in selected):
        raise DomainError("Cannot assign a tag from a different workspace.")
    return selected


def _lock_catalog_tag(tag: TaskTag) -> TaskTag:
    try:
        return (
            TaskTag.objects.select_for_update(of=("self",))
            .select_related("workspace")
            .get(pk=tag.pk)
        )
    except TaskTag.DoesNotExist as exc:
        raise DomainError("Tag no longer exists.") from exc


def _validate_assignee_membership(project: Project, assignee) -> None:
    if assignee is None:
        return
    db = connections[project._state.db]
    if db.vendor == "postgresql":
        # Removal holds FOR UPDATE on this row before checking outstanding assignments.
        # A shared key lock blocks removal, not other assignments (including atomic batches
        # assigning the same members in opposite orders). Django has no FOR KEY SHARE API.
        table = db.ops.quote_name(Membership._meta.db_table)
        with db.cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM {table} WHERE workspace_id = %s AND user_id = %s FOR KEY SHARE",
                [project.workspace_id, assignee.pk],
            )
            is_member = cursor.fetchone() is not None
    else:
        is_member = (
            Membership.objects.using(db.alias)
            .select_for_update()
            .filter(workspace_id=project.workspace_id, user_id=assignee.pk)
            .exists()
        )
    if not is_member:
        raise DomainError("Assignee must be a workspace member.")


def _validate_task_fields(*, title=UNSET, priority=UNSET):
    if title is not UNSET:
        if not isinstance(title, str) or not title.strip():
            raise DomainError("Task title is required.")
        limit = Task._meta.get_field("title").max_length
        if len(title) > limit:
            raise DomainError(f"Task title cannot exceed {limit} characters.")
    if priority is not UNSET and priority not in TaskPriority.values:
        raise DomainError("Task priority must be low, medium, or high.")


@transaction.atomic
def create_task(
    *,
    project: Project,
    title: str,
    description: str,
    priority: str,
    due_date,
    assignee,
    created_by,
    tags: list[TaskTag] | None = None,
    status: str = TaskStatus.TODO,
) -> Task:
    project = _lock_project_for_write(project.pk)
    if project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    _validate_task_fields(title=title, priority=priority)

    if not can_create_task(project=project, user=created_by):
        raise DomainError("Task creation requires workspace membership.")

    if status not in TaskStatus.values:
        raise DomainError(f"Invalid task status '{status}'.")

    if status != TaskStatus.TODO:
        task_stub = _build_task_stub(project=project, assignee=assignee)
        if not can_change_task_status(task=task_stub, user=created_by):
            raise DomainError("Status change requires admin access or assignee role.")

    if assignee and not can_assign_task(task=_build_task_stub(project=project), user=created_by):
        raise DomainError("Only workspace admins can assign tasks.")

    _validate_assignee_membership(project, assignee)

    if tags:
        tags = _lock_tags_for_workspace(tags=tags, workspace_id=project.workspace_id)

    def reserve_slug(slug: str) -> None:
        TaskUrlReservation.objects.create(url_digest=task_url_digest(project=project, slug=slug))

    task = create_with_unique_slug(
        model=Task,
        value=title,
        scope={"project": project},
        get_reserved_slugs=lambda slugs: get_reserved_task_slugs(project=project, slugs=slugs),
        reserve_slug=reserve_slug,
        create_kwargs={
            "project": project,
            "title": title,
            "description": description,
            "priority": priority,
            "created_by": created_by,
            "assignee": assignee,
            "due_date": due_date,
            "status": status,
        },
    )
    if tags:
        task.tags.set(tags)

    log_activity(
        workspace=project.workspace,
        actor=created_by,
        action="task_created",
        target_type="task",
        target_id=str(task.id),
        metadata={"project_id": project.id, "task_title": task.title},
    )

    if status != TaskStatus.TODO:
        log_activity(
            workspace=project.workspace,
            actor=created_by,
            action="task_status_changed",
            target_type="task",
            target_id=str(task.id),
            metadata={"previous_status": TaskStatus.TODO, "status": status},
        )
    return task


@transaction.atomic
def assign_task(*, task: Task, assignee, actor) -> Task:
    task = lock_task_for_write(task=task)
    if task.project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    if getattr(task, "is_archived", False):
        raise DomainError("Archived tasks cannot be changed.")

    if not can_assign_task(task=task, user=actor):
        raise DomainError("Only workspace admins can assign tasks.")

    _validate_assignee_membership(task.project, assignee)

    previous_assignee_id = task.assignee_id
    task.assignee = assignee
    task.save(update_fields=["assignee", "updated_at"])
    log_activity(
        workspace=task.project.workspace,
        actor=actor,
        action="task_assigned",
        target_type="task",
        target_id=str(task.id),
        metadata={
            "previous_assignee_id": previous_assignee_id,
            "assignee_id": assignee.id if assignee else None,
        },
    )
    return task


@transaction.atomic
def change_task_status(*, task: Task, status: str, actor) -> Task:
    if status not in TaskStatus.values:
        raise DomainError(f"Invalid task status '{status}'.")

    task = lock_task_for_write(task=task)
    if task.project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    if getattr(task, "is_archived", False):
        raise DomainError("Archived tasks cannot be changed.")

    if not can_change_task_status(task=task, user=actor):
        raise DomainError("Status change requires admin access or assignee role.")

    previous_status = task.status
    task.status = status
    task.save(update_fields=["status", "updated_at"])
    log_activity(
        workspace=task.project.workspace,
        actor=actor,
        action="task_status_changed",
        target_type="task",
        target_id=str(task.id),
        metadata={"previous_status": previous_status, "status": status},
    )
    return task


@transaction.atomic
def update_task(
    *,
    task: Task,
    actor,
    title=UNSET,
    description=UNSET,
    priority=UNSET,
    due_date=UNSET,
    assignee=UNSET,
    status=UNSET,
    tags=UNSET,
) -> Task:
    if tags is not UNSET:
        for tag in tags:
            if tag.workspace_id != task.project.workspace_id:
                raise DomainError("Cannot assign a tag from a different workspace.")

    task = update_task_details(
        task=task,
        actor=actor,
        title=title,
        description=description,
        priority=priority,
        due_date=due_date,
    )

    if assignee is not UNSET and assignee != task.assignee:
        task = assign_task(task=task, assignee=assignee, actor=actor)
    if status is not UNSET and status != task.status:
        task = change_task_status(task=task, status=status, actor=actor)
    if tags is not UNSET:
        task = set_task_tags(task=task, tags=tags, actor=actor)
    return task


@transaction.atomic
def bulk_update_tasks(
    *,
    tasks: list[Task],
    actor,
    title=UNSET,
    description=UNSET,
    priority=UNSET,
    due_date=UNSET,
    assignee=UNSET,
    status=UNSET,
) -> list[Task]:
    if not tasks:
        raise DomainError("At least one task is required for bulk update.")

    project_id = tasks[0].project_id
    if any(task.project_id != project_id for task in tasks):
        raise DomainError("Bulk task updates must target a single project.")

    updated_tasks: list[Task] = []
    for task in tasks:
        updated_tasks.append(
            update_task(
                task=task,
                actor=actor,
                title=title,
                description=description,
                priority=priority,
                due_date=due_date,
                assignee=assignee,
                status=status,
            )
        )
    return updated_tasks


@transaction.atomic
def update_task_details(
    *,
    task: Task,
    actor,
    title=UNSET,
    description=UNSET,
    priority=UNSET,
    due_date=UNSET,
) -> Task:
    task = lock_task_for_write(task=task)
    if task.project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    if getattr(task, "is_archived", False):
        raise DomainError("Archived tasks cannot be changed.")

    if not can_update_task(task=task, user=actor):
        raise DomainError("Task updates are not allowed.")

    _validate_task_fields(title=title, priority=priority)
    update_fields = []
    for field_name, value in (
        ("title", title),
        ("description", description),
        ("priority", priority),
        ("due_date", due_date),
    ):
        if value is UNSET or getattr(task, field_name) == value:
            continue
        setattr(task, field_name, value)
        update_fields.append(field_name)

    if not update_fields:
        return task

    task.save(update_fields=[*update_fields, "updated_at"])
    return task


@transaction.atomic
def archive_task(*, task: Task, actor) -> Task:
    locked_task = lock_task_for_write(task=task)
    if locked_task.project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    if not can_archive_task(task=locked_task, user=actor):
        raise DomainError("Permission denied to archive this task.")

    if locked_task.is_archived:
        return locked_task

    locked_task.is_archived = True
    locked_task.save(update_fields=["is_archived", "updated_at"])
    log_activity(
        workspace=locked_task.project.workspace,
        actor=actor,
        action="task_archived",
        target_type="task",
        target_id=str(locked_task.id),
        metadata={"task_title": locked_task.title, "project_id": locked_task.project_id},
    )
    return locked_task


@transaction.atomic
def restore_task(*, task: Task, actor) -> Task:
    locked_task = lock_task_for_write(task=task)
    if locked_task.project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    if not can_restore_task(task=locked_task, user=actor):
        raise DomainError("Permission denied to restore this task.")

    if not locked_task.is_archived:
        return locked_task

    locked_task.is_archived = False
    locked_task.save(update_fields=["is_archived", "updated_at"])
    log_activity(
        workspace=locked_task.project.workspace,
        actor=actor,
        action="task_restored",
        target_type="task",
        target_id=str(locked_task.id),
        metadata={"task_title": locked_task.title, "project_id": locked_task.project_id},
    )
    return locked_task


@transaction.atomic
def delete_task(*, task: Task, actor) -> None:
    task = lock_task_for_write(task=task)
    if task.project.is_archived:
        raise DomainError("Tasks cannot be changed in archived projects.")

    # Comment creation/deletion also takes the project and task locks above.
    # Recheck after locking so a comment committed since the API permission check
    # cannot be silently cascaded by a non-admin task creator.
    if not can_delete_task(task=task, user=actor):
        raise DomainPermissionError(
            "Only a workspace admin or a task creator without other users' comments "
            "can permanently delete the task. Archive it instead if discussion must be retained."
        )

    # Legacy rows inserted before the reservation deployment may not have a
    # claim yet. Never release a URL even when its task is permanently deleted.
    TaskUrlReservation.objects.get_or_create(
        url_digest=task_url_digest(project=task.project, slug=task.slug)
    )
    workspace = task.project.workspace
    task_id = str(task.id)
    metadata = {
        "task_title": task.title,
        "task_slug": task.slug,
        "project_id": task.project_id,
        "project_slug": task.project.slug,
        "comments_deleted": task.comments.count(),
        "checklist_items_deleted": task.checklist_items.count(),
    }
    log_activity(
        workspace=workspace,
        actor=actor,
        action="task_deleted",
        target_type="task",
        target_id=task_id,
        metadata=metadata,
    )
    task.delete()


# ---------------------------------------------------------------------------
# Task Tags (Catalog & Association)
# ---------------------------------------------------------------------------


@transaction.atomic
def create_task_tag(
    *,
    workspace: Workspace,
    name: str,
    color: str = "#6c757d",
    actor,
) -> TaskTag:
    if not can_manage_tags(workspace=workspace, user=actor):
        raise DomainError("Only workspace admins can manage tags.")

    clean_name = name.strip()
    if not clean_name:
        raise DomainError("Tag name cannot be empty.")
    if len(clean_name) > 50:
        raise DomainError("Tag name cannot exceed 50 characters.")

    clean_color = color.strip().lower()
    try:
        validate_hex_color(clean_color)
    except Exception as exc:
        raise DomainError(str(exc)) from exc

    if workspace.tags.filter(name__iexact=clean_name).exists():
        raise DomainError(f"Tag with name '{clean_name}' already exists in this workspace.")

    try:
        tag = create_with_unique_slug(
            model=TaskTag,
            value=clean_name,
            scope={"workspace": workspace},
            create_kwargs={
                "workspace": workspace,
                "name": clean_name,
                "color": clean_color,
            },
        )
    except IntegrityError as exc:
        raise DomainError(
            f"Tag with name '{clean_name}' already exists in this workspace."
        ) from exc

    log_activity(
        workspace=workspace,
        actor=actor,
        action="tag_created",
        target_type="workspace",
        target_id=str(workspace.id),
        metadata={"tag_id": tag.id, "tag_name": tag.name, "tag_color": tag.color},
    )
    return tag


@transaction.atomic
def update_task_tag(
    *,
    tag: TaskTag,
    actor,
    name: str = UNSET,
    color: str = UNSET,
) -> TaskTag:
    # The serializer may have read this instance before another writer committed.
    # Compare and audit the current row, not the caller's stale field values.
    tag = _lock_catalog_tag(tag)
    if not can_manage_tags(workspace=tag.workspace, user=actor):
        raise DomainError("Only workspace admins can manage tags.")

    update_fields = []
    clean_name = None
    if name is not UNSET:
        clean_name = name.strip()
        if not clean_name:
            raise DomainError("Tag name cannot be empty.")
        if len(clean_name) > 50:
            raise DomainError("Tag name cannot exceed 50 characters.")
        if tag.workspace.tags.filter(name__iexact=clean_name).exclude(id=tag.id).exists():
            raise DomainError(f"Tag with name '{clean_name}' already exists in this workspace.")
        if tag.name != clean_name:
            tag.name = clean_name
            update_fields.append("name")

    if color is not UNSET:
        clean_color = color.strip().lower()
        try:
            validate_hex_color(clean_color)
        except Exception as exc:
            raise DomainError(str(exc)) from exc
        if tag.color != clean_color:
            tag.color = clean_color
            update_fields.append("color")

    if update_fields:
        try:
            tag.save(update_fields=update_fields)
        except IntegrityError as exc:
            raise DomainError(
                f"Tag with name '{clean_name or tag.name}' already exists in this workspace."
            ) from exc

        log_activity(
            workspace=tag.workspace,
            actor=actor,
            action="tag_updated",
            target_type="workspace",
            target_id=str(tag.workspace_id),
            metadata={"tag_id": tag.id, "tag_name": tag.name, "tag_color": tag.color},
        )
    return tag


@transaction.atomic
def delete_task_tag(*, tag: TaskTag, actor) -> None:
    # Lock before Django's deletion collector touches association rows.
    tag = _lock_catalog_tag(tag)
    if not can_manage_tags(workspace=tag.workspace, user=actor):
        raise DomainError("Only workspace admins can manage tags.")

    # Never cascade across existing task associations: that would silently
    # mutate archived tasks/projects. Require detaching from writable tasks
    # explicitly first. The same catalog lock serializes assignment/removal,
    # so a concurrent attach either wins before this check or fails as stale.
    if tag.tasks.exists():
        raise DomainError("Cannot delete a tag that is assigned to tasks. Detach it first.")

    workspace = tag.workspace
    metadata = {"tag_id": tag.id, "tag_name": tag.name}
    log_activity(
        workspace=workspace,
        actor=actor,
        action="tag_deleted",
        target_type="workspace",
        target_id=str(workspace.id),
        metadata=metadata,
    )
    tag.delete()


@transaction.atomic
def assign_tag_to_task(*, task: Task, tag: TaskTag, actor) -> Task:
    task = lock_task_for_write(task=task)
    if not can_update_task(task=task, user=actor):
        raise DomainError("Permission denied to update task.")

    [tag] = _lock_tags_for_workspace(tags=[tag], workspace_id=task.project.workspace_id)
    task.tags.add(tag)
    log_activity(
        workspace=task.project.workspace,
        actor=actor,
        action="task_tags_updated",
        target_type="task",
        target_id=str(task.id),
        metadata={"action": "add", "tag_id": tag.id, "tag_name": tag.name},
    )
    return task


@transaction.atomic
def remove_tag_from_task(*, task: Task, tag: TaskTag, actor) -> Task:
    task = lock_task_for_write(task=task)
    if not can_update_task(task=task, user=actor):
        raise DomainError("Permission denied to update task.")

    [tag] = _lock_tags_for_workspace(tags=[tag], workspace_id=task.project.workspace_id)
    task.tags.remove(tag)
    log_activity(
        workspace=task.project.workspace,
        actor=actor,
        action="task_tags_updated",
        target_type="task",
        target_id=str(task.id),
        metadata={"action": "remove", "tag_id": tag.id, "tag_name": tag.name},
    )
    return task


@transaction.atomic
def set_task_tags(*, task: Task, tags: list[TaskTag], actor) -> Task:
    task = lock_task_for_write(task=task)
    if not can_update_task(task=task, user=actor):
        raise DomainError("Permission denied to update task.")

    # Lock both incoming and outgoing tags in one deterministic order before
    # touching through rows. A concurrent catalog delete either wins first
    # (a requested missing tag becomes a domain error), or waits until commit.
    tags = _lock_tags_for_workspace(
        tags=tags,
        workspace_id=task.project.workspace_id,
        current_ids=task.tags.values_list("pk", flat=True),
    )
    task.tags.set(tags)
    log_activity(
        workspace=task.project.workspace,
        actor=actor,
        action="task_tags_updated",
        target_type="task",
        target_id=str(task.id),
        metadata={"tag_ids": [t.id for t in tags], "tag_names": [t.name for t in tags]},
    )
    return task


# ---------------------------------------------------------------------------
# Task Checklists
# ---------------------------------------------------------------------------


@transaction.atomic
def add_checklist_item(
    *,
    task: Task,
    text: str,
    actor,
    position: int | None = None,
    is_completed: bool = False,
) -> TaskChecklistItem:
    locked_task = lock_task_for_write(task=task)
    if not can_update_task(task=locked_task, user=actor):
        raise DomainError("Permission denied to update task checklist.")

    clean_text = text.strip()
    if not clean_text:
        raise DomainError("Checklist item text cannot be empty.")

    if position is None:
        position = locked_task.checklist_items.count()

    item = TaskChecklistItem.objects.create(
        task=locked_task,
        text=clean_text,
        is_completed=bool(is_completed),
        position=position,
    )
    log_activity(
        workspace=locked_task.project.workspace,
        actor=actor,
        action="checklist_item_added",
        target_type="task",
        target_id=str(locked_task.id),
        metadata={
            "item_id": item.id,
            "text": item.text,
            "position": item.position,
            "is_completed": item.is_completed,
        },
    )
    return item


@transaction.atomic
def update_checklist_item(
    *,
    item: TaskChecklistItem,
    actor,
    text: str = UNSET,
    is_completed: bool = UNSET,
) -> TaskChecklistItem:
    locked_item = _lock_checklist_item_for_write(item)
    if not can_update_task(task=locked_item.task, user=actor):
        raise DomainError("Permission denied to update task checklist.")

    update_fields = []
    if text is not UNSET:
        clean_text = text.strip()
        if not clean_text:
            raise DomainError("Checklist item text cannot be empty.")
        if locked_item.text != clean_text:
            locked_item.text = clean_text
            update_fields.append("text")

    if is_completed is not UNSET:
        val = bool(is_completed)
        if locked_item.is_completed != val:
            locked_item.is_completed = val
            update_fields.append("is_completed")

    if update_fields:
        locked_item.save(update_fields=[*update_fields, "updated_at"])
        log_activity(
            workspace=locked_item.task.project.workspace,
            actor=actor,
            action="checklist_item_updated",
            target_type="task",
            target_id=str(locked_item.task_id),
            metadata={
                "item_id": locked_item.id,
                "text": locked_item.text,
                "is_completed": locked_item.is_completed,
            },
        )
    return locked_item


@transaction.atomic
def toggle_checklist_item(*, item: TaskChecklistItem, actor) -> TaskChecklistItem:
    locked_item = _lock_checklist_item_for_write(item)
    if not can_update_task(task=locked_item.task, user=actor):
        raise DomainError("Permission denied to update task checklist.")

    locked_item.is_completed = not locked_item.is_completed
    locked_item.save(update_fields=["is_completed", "updated_at"])
    log_activity(
        workspace=locked_item.task.project.workspace,
        actor=actor,
        action="checklist_item_toggled",
        target_type="task",
        target_id=str(locked_item.task_id),
        metadata={"item_id": locked_item.id, "is_completed": locked_item.is_completed},
    )
    return locked_item


def delete_checklist_item(*, item: TaskChecklistItem, actor) -> None:
    delete_checklist_items(items=[item], actor=actor)


@transaction.atomic
def delete_checklist_items(*, items, actor) -> None:
    """Delete selected items atomically and normalize each affected task once."""
    # Preserve the global project -> task -> checklist-row lock order.
    ordered = sorted(items, key=lambda item: (item.task.project_id, item.task_id, item.pk))
    for _, group in groupby(ordered, key=lambda item: (item.task.project_id, item.task_id)):
        selected = list(group)
        locked_task = lock_task_for_write(task=selected[0].task)
        if not can_update_task(task=locked_task, user=actor):
            raise DomainError("Permission denied to update task checklist.")

        expected_ids = {item.pk for item in selected}
        locked_items = locked_task.checklist_items.filter(pk__in=expected_ids)
        locked_ids = list(
            locked_items.select_for_update().order_by("pk").values_list("pk", flat=True)
        )
        if set(locked_ids) != expected_ids:
            raise DomainError("Checklist item no longer exists.")
        locked_items.delete()

        # All checklist writes hold the task lock. Re-normalize once rather than
        # updating the same remaining rows repeatedly for every deleted item.
        for pos, item in enumerate(locked_task.checklist_items.order_by("position", "id")):
            if item.position != pos:
                item.position = pos
                item.save(update_fields=["position", "updated_at"])

        for item_id in locked_ids:
            log_activity(
                workspace=locked_task.project.workspace,
                actor=actor,
                action="checklist_item_deleted",
                target_type="task",
                target_id=str(locked_task.id),
                metadata={"item_id": item_id},
            )


@transaction.atomic
def reorder_checklist_items(
    *,
    task: Task,
    item_ids: list[int],
    actor,
) -> list[TaskChecklistItem]:
    locked_task = lock_task_for_write(task=task)
    if not can_update_task(task=locked_task, user=actor):
        raise DomainError("Permission denied to update task checklist.")

    current_items = list(locked_task.checklist_items.all())
    current_ids = {it.id for it in current_items}
    if set(item_ids) != current_ids or len(item_ids) != len(current_items):
        raise DomainError("Invalid checklist item IDs provided for reordering.")

    items_map = {it.id: it for it in current_items}
    for pos, item_id in enumerate(item_ids):
        it = items_map[item_id]
        if it.position != pos:
            it.position = pos
            it.save(update_fields=["position", "updated_at"])

    log_activity(
        workspace=locked_task.project.workspace,
        actor=actor,
        action="checklist_reordered",
        target_type="task",
        target_id=str(locked_task.id),
        metadata={"ordered_item_ids": item_ids},
    )
    return list(locked_task.checklist_items.order_by("position", "id"))


def _build_task_stub(*, project: Project, assignee=None) -> Task:
    return Task(project=project, assignee=assignee)
