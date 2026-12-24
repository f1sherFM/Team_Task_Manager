from django.contrib import admin

from projects.models import Project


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
