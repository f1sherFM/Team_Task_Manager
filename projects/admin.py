from django.contrib import admin
from django.db import transaction

from projects.models import Project
from projects.services import lock_projects_for_cascade


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "workspace", "created_by", "is_archived", "created_at")
    list_filter = ("is_archived", "workspace")
    search_fields = ("name", "slug", "workspace__name", "created_by__username")

    def get_readonly_fields(self, request, obj=None):
        # Both components participate in the immutable public task URL. Do not
        # silently readdress every task in an existing project.
        if obj is not None:
            return ("slug", "workspace")
        return ()

    @transaction.atomic
    def delete_model(self, request, obj):
        lock_projects_for_cascade(Project.objects.filter(pk=obj.pk))
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        # Django's Collector may delete comments before tasks/project rows.
        # Serialize first on the same parent lock as task/comment writers.
        lock_projects_for_cascade(queryset)
        super().delete_queryset(request, queryset)
