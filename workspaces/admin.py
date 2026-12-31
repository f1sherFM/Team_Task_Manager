from django.contrib import admin
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.utils.html import escape

from core.exceptions import DomainError
from projects.models import Project
from projects.services import lock_projects_for_cascade
from workspaces.models import Invitation, Membership, Workspace
from workspaces.services import remove_membership_from_admin


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "owner", "created_at")
    search_fields = ("name", "slug", "owner__username", "owner__email")
    readonly_fields = ("slug", "created_at", "updated_at")

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return (*self.readonly_fields, "owner")
        return self.readonly_fields

    @transaction.atomic
    def delete_model(self, request, obj):
        lock_projects_for_cascade(Project.objects.filter(workspace_id=obj.pk))
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        workspace_ids = list(queryset.values_list("pk", flat=True))
        lock_projects_for_cascade(Project.objects.filter(workspace_id__in=workspace_ids))
        super().delete_queryset(request, queryset)


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("workspace", "user", "role", "joined_at")
    list_filter = ("role",)
    search_fields = ("workspace__name", "user__username", "user__email")
    readonly_fields = ("joined_at",)

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return (*self.readonly_fields, "workspace", "user", "role")
        return self.readonly_fields

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def delete_model(self, request, obj):
        remove_membership_from_admin(membership=obj)

    def delete_view(self, request, object_id, extra_context=None):
        try:
            return super().delete_view(request, object_id, extra_context)
        except DomainError as exc:
            return HttpResponseBadRequest(escape(str(exc)))

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.role == "owner":
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    list_display = ("workspace", "email", "role", "invited_by", "created_at", "accepted_at")
    list_filter = ("role", "accepted_at")
    search_fields = ("workspace__name", "email", "invited_by__username")
