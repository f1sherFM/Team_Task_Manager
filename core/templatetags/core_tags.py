from django import template
from django.utils import timezone

from core.permissions import (
    can_change_task_status,
    can_change_task_status_for_membership,
    get_workspace_membership,
)

register = template.Library()


@register.simple_tag(takes_context=True)
def url_replace(context, **kwargs):
    request = context.get("request")
    if not request:
        return ""
    query = request.GET.copy()
    for key, value in kwargs.items():
        if value is None or value == "":
            query.pop(key, None)
        else:
            query[key] = str(value)
    return query.urlencode()


@register.filter
def checklist_progress(task):
    if not hasattr(task, "checklist_items"):
        return ""
    items = task.checklist_items.all()
    total = len(items)
    if not total:
        return ""
    completed = sum(1 for item in items if item.is_completed)
    return f"{completed}/{total}"


@register.filter
def is_task_overdue(task):
    if getattr(task, "is_archived", False) or not getattr(task, "due_date", None):
        return False
    return task.due_date < timezone.localdate() and task.status != "done"


@register.filter
def can_user_drag_task(task, user):
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(task, "is_archived", False):
        return False
    project = getattr(task, "project", None)
    if project and getattr(project, "is_archived", False):
        return False
    return can_change_task_status(task=task, user=user)




@register.simple_tag(takes_context=True)
def can_user_drag_task_cached(context, task):
    # This cache is tied to one render request, never used for write permissions.
    request = context.get("request")
    if request is None or not getattr(request.user, "is_authenticated", False):
        return False
    if task.is_archived or task.project.is_archived:
        return False
    cache = getattr(request, "_ttm_drag_memberships", None)
    if cache is None:
        cache = request._ttm_drag_memberships = {}
    workspace_id = task.project.workspace_id
    key = (request.user.id, workspace_id)
    if key not in cache:
        cache[key] = get_workspace_membership(workspace=task.project.workspace, user=request.user)
    return can_change_task_status_for_membership(
        task=task, user=request.user, membership=cache[key]
    )


@register.filter
def action_label(action):
    return str(action).replace("_", " ").capitalize()
