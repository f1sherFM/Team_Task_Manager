"""Atomic batch workflows for task-related administrative actions."""

from django.db import transaction

from tasks.services import delete_checklist_item, delete_task, delete_task_tag


@transaction.atomic
def bulk_delete_tasks(*, tasks, actor) -> None:
    for task in sorted(tasks, key=lambda task: (task.project_id, task.pk)):
        delete_task(task=task, actor=actor)


@transaction.atomic
def bulk_delete_task_tags(*, tags, actor) -> None:
    for tag in sorted(tags, key=lambda tag: tag.pk):
        delete_task_tag(tag=tag, actor=actor)


@transaction.atomic
def bulk_delete_checklist_items(*, items, actor) -> None:
    for item in sorted(items, key=lambda item: (item.task.project_id, item.task_id, item.pk)):
        delete_checklist_item(item=item, actor=actor)
