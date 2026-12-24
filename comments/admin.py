from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction

from comments.models import Comment
from comments.selectors import get_user_comments
from comments.services import add_comment, soft_delete_comment
from core.exceptions import DomainError
from tasks.admin import DomainSafeAdmin
from tasks.selectors import get_user_tasks


@admin.register(Comment)
class CommentAdmin(DomainSafeAdmin):
    """Use the comment services, never Django's generic comment writes."""

    list_display = ("id", "task", "author", "is_deleted", "created_at")
    list_filter = ("is_deleted",)
    search_fields = ("task__title", "author__username", "display_text")
    actions = ("soft_delete_selected_comments",)

    def get_queryset(self, request):
        return get_user_comments(request.user)

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("task", "text")
        return ("task", "author", "comment_text", "is_deleted", "created_at", "updated_at")

    def get_readonly_fields(self, request, obj=None):
        return self.get_fields(request, obj) if obj is not None else ()

    @admin.display(description="Text")
    def comment_text(self, obj):
        return "[deleted]" if obj.is_deleted else obj.text

    def has_change_permission(self, request, obj=None):
        # The domain supports adding and soft-deleting, not editing an existing
        # comment's author, task, text, or deletion state.
        return False

    def has_delete_permission(self, request, obj=None):
        # Hide and deny Django's physical deletion (including delete_selected).
        # Soft deletion is an explicitly named action below.
        return False

    def has_soft_delete_permission(self, request):
        return super().has_delete_permission(request)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "task":
            kwargs["queryset"] = get_user_tasks(request.user).prefetch_related(None)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if change:
            raise DomainError("Existing comments are read-only.")
        comment = add_comment(task=obj.task, author=request.user, text=obj.text)
        obj.pk = comment.pk
        obj._state.adding = False
        obj.refresh_from_db()

    def delete_model(self, request, obj):
        raise PermissionDenied("Use the soft-delete comments action.")

    def delete_queryset(self, request, queryset):
        raise PermissionDenied("Use the soft-delete comments action.")

    @admin.action(description="Soft-delete selected comments", permissions=["soft_delete"])
    @transaction.atomic
    def soft_delete_selected_comments(self, request, queryset):
        if not self.has_soft_delete_permission(request):
            raise PermissionDenied
        # Match the parent-first lock order used in task/project/workspace
        # deletion. A failure rolls back the entire action, including audit logs.
        for comment in sorted(queryset, key=lambda c: (c.task.project_id, c.task_id, c.pk)):
            deleted = soft_delete_comment(comment=comment, actor=request.user)
            self.log_change(request, deleted, "Soft-deleted comment")
        self.message_user(request, "Selected comments soft-deleted.", level=messages.SUCCESS)
