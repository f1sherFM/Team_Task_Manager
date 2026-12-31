from django import template
from django.utils import timezone
from django.utils.dateformat import format as format_date
from django.utils.translation import gettext as _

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
    labels = {
        "task_created": _("Task created"),
        "task_assigned": _("Task assigned"),
        "task_status_changed": _("Task status changed"),
        "task_archived": _("Task archived"),
        "task_restored": _("Task restored"),
        "task_deleted": _("Task deleted"),
        "comment_added": _("Comment added"),
        "comment_deleted": _("Comment deleted"),
        "tag_created": _("Tag created"),
        "tag_updated": _("Tag updated"),
        "tag_deleted": _("Tag deleted"),
        "task_tags_updated": _("Task tags updated"),
        "checklist_item_added": _("Checklist item added"),
        "checklist_item_updated": _("Checklist item updated"),
        "checklist_item_toggled": _("Checklist item toggled"),
        "checklist_item_deleted": _("Checklist item deleted"),
        "checklist_reordered": _("Checklist reordered"),
        "project_archived": _("Project archived"),
        "project_unarchived": _("Project restored"),
        "workspace_created": _("Workspace created"),
        "project_created": _("Project created"),
        "invitation_created": _("Invitation created"),
        "invitation_accepted": _("Invitation accepted"),
        "invitation_revoked": _("Invitation revoked"),
        "membership_removed": _("Membership removed"),
        "membership_role_updated": _("Membership role updated"),
        "workspace_ownership_transferred": _("Workspace ownership transferred"),
    }
    return labels.get(action, str(action).replace("_", " ").capitalize())


@register.filter
def localized_label(label):
    # Only applied to program-owned choices, never user-authored text.
    return _(str(label))


@register.filter
def invitation_state_label(state):
    labels = {
        "pending": _("pending"),
        "accepted": _("accepted"),
        "expired": _("expired"),
        "superseded": _("superseded"),
    }
    return labels.get(state, state)


@register.filter
def target_label(target_type):
    labels = {
        "workspace": _("Workspace"),
        "project": _("Project"),
        "task": _("Task"),
        "comment": _("Comment"),
        "tag": _("Tag"),
    }
    return labels.get(target_type, str(target_type).title())


@register.simple_tag
def localized_now():
    return format_date(timezone.localtime(), _("l, M j"))
