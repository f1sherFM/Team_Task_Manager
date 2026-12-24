from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db import router, transaction
from django.http import HttpResponseRedirect
from django.urls import reverse

from core.exceptions import DomainError
from core.permissions import can_view_tags, can_view_task
from projects.models import Project
from projects.selectors import get_user_projects
from tasks.admin_services import (
    bulk_delete_checklist_items,
    bulk_delete_task_tags,
    bulk_delete_tasks,
)
from tasks.models import Task, TaskChecklistItem, TaskTag
from tasks.selectors import (
    get_project_task_candidates,
    get_user_checklist_items,
    get_user_task_candidates,
    get_user_task_tags,
    get_user_tasks,
    get_workspace_tags,
)
from tasks.services import (
    UNSET,
    add_checklist_item,
    archive_task,
    create_task,
    create_task_tag,
    delete_checklist_item,
    delete_task,
    delete_task_tag,
    restore_task,
    set_task_tags,
    update_checklist_item,
    update_task,
    update_task_tag,
)
from workspaces.selectors import get_user_workspaces


class DomainSafeAdmin(admin.ModelAdmin):
    """Let Django's transaction roll back before displaying domain errors."""

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        error = getattr(request, "_ttm_admin_domain_error", None)
        if error is None:
            return form

        class DomainFailureForm(form):
            def clean(self):
                cleaned_data = super().clean()
                self.add_error(None, error)
                return cleaned_data

        return DomainFailureForm

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            # Django itself wraps POST change forms (including inlines) in atomic().
            return super().changeform_view(request, object_id, form_url, extra_context)
        except DomainError as exc:
            # The entire write has rolled back. Rebind the submitted form with a
            # non-field error so the user can correct it without losing their input.
            request._ttm_admin_domain_error = str(exc)
            try:
                return super().changeform_view(request, object_id, form_url, extra_context)
            finally:
                del request._ttm_admin_domain_error

    def _changelist_redirect(self, request):
        return HttpResponseRedirect(
            reverse(
                f"admin:{self.opts.app_label}_{self.opts.model_name}_changelist",
                current_app=self.admin_site.name,
            )
        )

    def delete_view(self, request, object_id, extra_context=None):
        try:
            return super().delete_view(request, object_id, extra_context)
        except DomainError as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
            return self._changelist_redirect(request)

    def response_action(self, request, queryset):
        try:
            # Django's built-in delete_selected writes its admin log before
            # invoking the atomic domain batch service. Roll those entries back too.
            with transaction.atomic(using=router.db_for_write(self.model)):
                return super().response_action(request, queryset)
        except DomainError as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())


class TaskAdminForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        project = cleaned_data.get("project") or (
            self.instance.project if self.instance.pk else None
        )
        if self.instance.pk and project and project.id != self.instance.project_id:
            self.add_error("project", "Moving a task to a different project is not allowed.")

        tags = cleaned_data.get("tags")
        if project and tags:
            workspace = project.workspace
            invalid_tags = [tag.name for tag in tags if tag.workspace_id != workspace.id]
            if invalid_tags:
                raise ValidationError(
                    {
                        "tags": (
                            f"Tags do not belong to the task workspace: {', '.join(invalid_tags)}"
                        )
                    }
                )

        if self.instance.pk and self.instance.is_archived and self.has_changed():
            raise ValidationError(
                "Archived tasks cannot be edited. Restore the task first to make changes."
            )
        return cleaned_data


class TaskChecklistItemInline(admin.TabularInline):
    model = TaskChecklistItem
    extra = 1
    readonly_fields = ("position",)


@admin.register(Task)
class TaskAdmin(DomainSafeAdmin):
    form = TaskAdminForm
    list_display = (
        "title",
        "project",
        "status",
        "priority",
        "assignee",
        "due_date",
        "is_archived",
    )
    list_filter = (
        "status", "priority", "is_archived", ("project", admin.RelatedOnlyFieldListFilter)
    )
    search_fields = ("title", "slug", "project__name", "created_by__username")
    filter_horizontal = ("tags",)
    readonly_fields = ("slug", "is_archived", "created_by")
    actions = ("archive_selected_tasks", "restore_selected_tasks")
    inlines = [TaskChecklistItemInline]

    @admin.action(description="Archive selected tasks", permissions=["change"])
    def archive_selected_tasks(self, request, queryset):
        success_count = 0
        for task in sorted(queryset, key=lambda task: (task.project_id, task.pk)):
            try:
                archive_task(task=task, actor=request.user)
                success_count += 1
            except DomainError as exc:
                self.message_user(
                    request,
                    f"Failed to archive task '{task.title}': {exc}",
                    level=messages.ERROR,
                )
        if success_count:
            self.message_user(
                request,
                f"Successfully archived {success_count} task(s).",
                level=messages.SUCCESS,
            )

    @admin.action(description="Restore selected tasks", permissions=["change"])
    def restore_selected_tasks(self, request, queryset):
        success_count = 0
        for task in sorted(queryset, key=lambda task: (task.project_id, task.pk)):
            try:
                restore_task(task=task, actor=request.user)
                success_count += 1
            except DomainError as exc:
                self.message_user(
                    request,
                    f"Failed to restore task '{task.title}': {exc}",
                    level=messages.ERROR,
                )
        if success_count:
            self.message_user(
                request,
                f"Successfully restored {success_count} task(s).",
                level=messages.SUCCESS,
            )

    def get_queryset(self, request):
        return get_user_tasks(request.user)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) and (
            obj is None or can_view_task(task=obj, user=request.user)
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or can_view_task(task=obj, user=request.user)
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or can_view_task(task=obj, user=request.user)
        )

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return (*self.readonly_fields, "project")
        return self.readonly_fields

    def _form_project(self, request):
        # Only trust IDs selected from the current user's scope; use the actual
        # stored project for an existing task rather than a crafted POST value.
        object_id = (
            request.resolver_match.kwargs.get("object_id")
            if request.resolver_match
            else None
        )
        try:
            if object_id:
                return get_user_tasks(request.user).get(pk=object_id).project
            if request.POST.get("project"):
                return get_user_projects(request.user).get(pk=request.POST["project"])
        except (Task.DoesNotExist, Project.DoesNotExist, ValueError, ValidationError):
            return None
        return None

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = get_user_projects(request.user)
        elif db_field.name == "assignee":
            project = self._form_project(request)
            kwargs["queryset"] = (
                get_project_task_candidates(project=project)
                if project else get_user_task_candidates(request.user)
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "tags":
            project = self._form_project(request)
            kwargs["queryset"] = (
                get_workspace_tags(workspace=project.workspace)
                if project else get_user_task_tags(request.user)
            )
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change:
            task = create_task(
                project=obj.project,
                created_by=request.user,
                title=obj.title,
                description=obj.description,
                priority=obj.priority,
                due_date=obj.due_date,
                assignee=obj.assignee,
                status=obj.status,
            )
            obj.pk = task.pk
            obj._state.adding = False
            obj.refresh_from_db()
        else:
            db_task = get_user_tasks(request.user).get(pk=obj.pk)
            if db_task.is_archived:
                raise DomainError("Archived tasks cannot be edited. Restore the task first.")
            update_task(
                task=db_task,
                actor=request.user,
                title=form.cleaned_data.get("title", UNSET),
                description=form.cleaned_data.get("description", UNSET),
                priority=form.cleaned_data.get("priority", UNSET),
                due_date=form.cleaned_data.get("due_date", UNSET),
                assignee=form.cleaned_data.get("assignee", UNSET),
                status=form.cleaned_data.get("status", UNSET),
            )
            obj.refresh_from_db()

    def save_related(self, request, form, formsets, change):
        # Save inlines first without triggering form.save_m2m()
        for formset in formsets:
            self.save_formset(request, form, formset, change=change)

        # Handle tags explicitly through domain service without double saving
        if not change or "tags" in form.changed_data:
            tags = form.cleaned_data.get("tags")
            if tags is not None:
                set_task_tags(task=form.instance, tags=list(tags), actor=request.user)

    def save_formset(self, request, form, formset, change):
        if formset.model == TaskChecklistItem:
            formset.save(commit=False)
            if formset.deleted_objects:
                bulk_delete_checklist_items(items=formset.deleted_objects, actor=request.user)
            deleted_forms = set(formset.deleted_forms)
            for inline_form in formset.forms:
                # Django includes deleted extra forms in deleted_forms but not
                # deleted_objects: a cancelled new row must never be created.
                if inline_form in deleted_forms:
                    continue
                if inline_form.is_valid() and inline_form.has_changed():
                    instance = inline_form.instance
                    if instance.pk is None:
                        if inline_form.cleaned_data.get("text"):
                            add_checklist_item(
                                task=form.instance,
                                text=inline_form.cleaned_data["text"],
                                actor=request.user,
                                is_completed=inline_form.cleaned_data.get("is_completed", False),
                            )
                    else:
                        db_item = get_user_checklist_items(request.user).get(
                            pk=instance.pk, task=form.instance
                        )
                        update_checklist_item(
                            item=db_item,
                            actor=request.user,
                            text=inline_form.cleaned_data.get("text", UNSET),
                            is_completed=inline_form.cleaned_data.get("is_completed", UNSET),
                        )
        else:
            super().save_formset(request, form, formset, change)

    def delete_model(self, request, obj):
        delete_task(task=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        bulk_delete_tasks(tasks=queryset, actor=request.user)


class TaskTagAdminForm(forms.ModelForm):
    class Meta:
        model = TaskTag
        fields = ("workspace", "name", "color")

    def clean_workspace(self):
        workspace = self.cleaned_data.get("workspace")
        if self.instance.pk and self.instance.workspace_id != workspace.id:
            raise ValidationError("Moving a tag to a different workspace is not allowed.")
        return workspace


@admin.register(TaskTag)
class TaskTagAdmin(DomainSafeAdmin):
    form = TaskTagAdminForm
    list_display = ("name", "slug", "workspace", "color", "created_at")
    list_filter = (("workspace", admin.RelatedOnlyFieldListFilter),)
    search_fields = ("name", "slug", "workspace__name")

    def get_queryset(self, request):
        return get_user_task_tags(request.user)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) and (
            obj is None or can_view_tags(workspace=obj.workspace, user=request.user)
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or can_view_tags(workspace=obj.workspace, user=request.user)
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or can_view_tags(workspace=obj.workspace, user=request.user)
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "workspace":
            kwargs["queryset"] = get_user_workspaces(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ("slug", "workspace", "created_at")
        return ("slug", "created_at")

    def save_model(self, request, obj, form, change):
        if not change:
            tag = create_task_tag(
                workspace=obj.workspace,
                name=obj.name,
                color=obj.color,
                actor=request.user,
            )
            obj.pk = tag.pk
            obj._state.adding = False
            obj.refresh_from_db()
        else:
            db_tag = get_user_task_tags(request.user).get(pk=obj.pk)
            update_task_tag(
                tag=db_tag,
                actor=request.user,
                name=form.cleaned_data.get("name", UNSET),
                color=form.cleaned_data.get("color", UNSET),
            )

    def delete_model(self, request, obj):
        delete_task_tag(tag=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        bulk_delete_task_tags(tags=queryset, actor=request.user)


class TaskChecklistItemAdminForm(forms.ModelForm):
    class Meta:
        model = TaskChecklistItem
        fields = ("task", "text", "is_completed")

    def clean_task(self):
        task = self.cleaned_data.get("task")
        if self.instance.pk and self.instance.task_id != task.id:
            raise ValidationError("Moving a checklist item to a different task is not allowed.")
        return task


@admin.register(TaskChecklistItem)
class TaskChecklistItemAdmin(DomainSafeAdmin):
    form = TaskChecklistItemAdminForm
    list_display = ("text", "task", "position", "is_completed", "created_at")
    list_filter = ("is_completed",)
    search_fields = ("text", "task__title")

    def get_queryset(self, request):
        return get_user_checklist_items(request.user)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) and (
            obj is None or can_view_task(task=obj.task, user=request.user)
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or can_view_task(task=obj.task, user=request.user)
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or can_view_task(task=obj.task, user=request.user)
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "task":
            kwargs["queryset"] = get_user_tasks(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ("task", "position", "created_at")
        return ("position", "created_at")

    def save_model(self, request, obj, form, change):
        if not change:
            item = add_checklist_item(
                task=obj.task,
                text=obj.text,
                actor=request.user,
                is_completed=obj.is_completed,
            )
            obj.pk = item.pk
            obj._state.adding = False
            obj.refresh_from_db()
        else:
            db_item = get_user_checklist_items(request.user).get(pk=obj.pk)
            update_checklist_item(
                item=db_item,
                actor=request.user,
                text=form.cleaned_data.get("text", UNSET),
                is_completed=form.cleaned_data.get("is_completed", UNSET),
            )

    def delete_model(self, request, obj):
        delete_checklist_item(item=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        bulk_delete_checklist_items(items=queryset, actor=request.user)
