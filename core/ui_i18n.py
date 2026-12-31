"""Translation at HTML boundaries; REST/CLI/domain identifiers remain stable."""

import re

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop, ngettext

# Mark raw domain strings without changing their API/CLI representations.
# The same messages are translated only when presented by the web UI.
DOMAIN_MESSAGES = (
    gettext_noop("A verified email is required to accept this invitation."),
    gettext_noop("Accepted invitations cannot be revoked."),
    gettext_noop("Admin access required."),
    gettext_noop("An active invitation already exists for this email."),
    gettext_noop("Another change is in progress. Please retry the invitation."),
    gettext_noop("Archived tasks cannot be changed."),
    gettext_noop("Assignee must be a workspace member."),
    gettext_noop("At least one task is required for bulk update."),
    gettext_noop("Bulk task updates must target a single project."),
    gettext_noop("Cannot assign a tag from a different workspace."),
    gettext_noop("Cannot delete a tag that is assigned to tasks. Detach it first."),
    gettext_noop("Checklist item no longer exists."),
    gettext_noop("Checklist item text cannot be empty."),
    gettext_noop("Comment deletion requires author or admin access."),
    gettext_noop("Comment no longer exists."),
    gettext_noop("Comments cannot be changed in archived projects."),
    gettext_noop("Invalid checklist item IDs provided for reordering."),
    gettext_noop("Invitation creation requires admin access."),
    gettext_noop("Invitation has already been accepted."),
    gettext_noop("Invitation has expired."),
    gettext_noop("Invitation matching query does not exist."),
    gettext_noop("Invitation no longer exists."),
    gettext_noop("Invitation revocation requires admin access."),
    gettext_noop("Invitations cannot grant the owner role."),
    gettext_noop("Membership matching query does not exist."),
    gettext_noop("Membership no longer exists."),
    gettext_noop("Membership removal requires elevated access."),
    gettext_noop("Membership role changes require elevated access."),
    gettext_noop("New owner must already be a member of this workspace."),
    gettext_noop(
        "Only a workspace admin or a task creator without other users' comments can "
        "permanently delete the task. Archive it instead if discussion must be retained."
    ),
    gettext_noop("Only workspace admins can assign tasks."),
    gettext_noop("Only workspace admins can manage tags."),
    gettext_noop("Only workspace members can comment on tasks."),
    gettext_noop("Owner membership cannot be changed."),
    gettext_noop("Owner membership cannot be removed."),
    gettext_noop("Owner role can only be assigned during workspace creation."),
    gettext_noop("Ownership transfer requires the current workspace owner."),
    gettext_noop("Permission denied to archive this task."),
    gettext_noop("Permission denied to restore this task."),
    gettext_noop("Permission denied to update task checklist."),
    gettext_noop("Permission denied to update task."),
    gettext_noop("Project archiving requires admin access."),
    gettext_noop("Project creation requires admin access."),
    gettext_noop("Project no longer exists."),
    gettext_noop("Status change requires admin access or assignee role."),
    gettext_noop("Tag name cannot be empty."),
    gettext_noop("Tag name cannot exceed 50 characters."),
    gettext_noop("Tag no longer exists."),
    gettext_noop("Task creation requires workspace membership."),
    gettext_noop("Task no longer exists."),
    gettext_noop("Task priority must be low, medium, or high."),
    gettext_noop("Task title is required."),
    gettext_noop("Task updates are not allowed."),
    gettext_noop("Tasks cannot be changed in archived projects."),
    gettext_noop("This invitation is intended for a different email address."),
    gettext_noop("User is already a member of this workspace."),
    gettext_noop("Workspace access denied."),
    gettext_noop("Workspace deletion requires the current workspace owner."),
)


def localize_ui_error(error):
    """Preserve raw error text for status classification; localize presentation."""
    message = str(error)
    for pattern, template in (
        (
            r"Task title cannot exceed (\d+) characters\.",
            _("Task title cannot exceed %(value)s characters."),
        ),
        (
            r"Invalid task status '(.+)'\.",
            _("Invalid task status '%(value)s'."),
        ),
        (
            r"Reassign or unassign these tasks before removing this member: (.+)\.",
            _("Reassign or unassign these tasks before removing this member: %(value)s."),
        ),
        (
            r"Tag with name '(.+)' already exists in this workspace\.",
            _("Tag with name '%(value)s' already exists in this workspace."),
        ),
    ):
        match = re.fullmatch(pattern, message, flags=re.DOTALL)
        if match:
            return template % {"value": match.group(1)}
    return _(message)


def javascript_messages(_request):
    """Pass translated strings to inert JSON; no inline script or eval."""
    return {
        "ttm_js_messages": {
            "close": _("Close"),
            "forbidden": _("Permission denied. You do not have permission to perform this action."),
            "invalid": _("Invalid request. Please check your input and try again."),
            "not_found": _("The requested resource was not found."),
            "server_error": _("A server error occurred. Please try again later."),
            "request_failed": _("Request failed with status %(status)s."),
            "network_error": _("Network error. Please check your connection."),
            "todo": _("To Do"),
            "done": _("Done"),
            "in_progress": _("In Progress"),
            "due": _("Due date"),
            "overdue": _("Due date (Overdue!)"),
            "denied_status": _("Permission denied. You cannot change status of this task."),
            "missing_identity": _("Task identity is missing. Refreshing the board."),
            "status_failed": _("Failed to update task status."),
            "stale_task": _("This card no longer matches the current task. Refreshing the board."),
            "session_expired": _(
                "Your session has expired. Please log in again to perform changes."
            ),
            "unexpected_response": _("Unexpected server response. Please refresh the page."),
            "drafts_expired": _(
                "Session expired. Copy your unsaved task drafts before signing in again."
            ),
            "pending_status": _("Status update is still pending. Try again after it completes."),
            "pending_create": _(
                "Task creation is still pending. Wait for its result before submitting again."
            ),
            "request_error": _("Error %(status)s"),
            "result_one": ngettext("%(count)s task found", "%(count)s tasks found", 1),
            "result_few": ngettext("%(count)s task found", "%(count)s tasks found", 2),
            "result_many": ngettext("%(count)s task found", "%(count)s tasks found", 5),
        }
    }
