from django import forms
from django.utils.translation import gettext_lazy as _

from tasks.models import TaskPriority, TaskStatus


class TaskCreateForm(forms.Form):
    title = forms.CharField(label=_("Title"), max_length=255)
    description = forms.CharField(label=_("Description"), widget=forms.Textarea, required=False)
    priority = forms.ChoiceField(
        label=_("Priority"), choices=[(value, _(label)) for value, label in TaskPriority.choices]
    )
    due_date = forms.DateField(
        label=_("Due date"),
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    assignee = forms.ChoiceField(label=_("Assignee"), required=False)

    def __init__(self, *args, members, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [("", "---------")]
        choices.extend((str(member.id), member.username) for member in members)
        self.fields["assignee"].choices = choices
        self._members = {str(member.id): member for member in members}

    def clean_assignee(self):
        value = self.cleaned_data["assignee"]
        if not value:
            return None
        return self._members[value]


class TaskUpdateForm(forms.Form):
    title = forms.CharField(label=_("Title"), max_length=255)
    description = forms.CharField(label=_("Description"), widget=forms.Textarea, required=False)
    priority = forms.ChoiceField(
        label=_("Priority"), choices=[(value, _(label)) for value, label in TaskPriority.choices]
    )
    due_date = forms.DateField(
        label=_("Due date"),
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    status = forms.ChoiceField(
        label=_("Status"), choices=[(value, _(label)) for value, label in TaskStatus.choices]
    )
    assignee = forms.ChoiceField(label=_("Assignee"), required=False)

    def __init__(self, *args, task, members, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [("", "---------")]
        choices.extend((str(member.id), member.username) for member in members)
        self.fields["assignee"].choices = choices
        self._members = {str(member.id): member for member in members}
        self.fields["title"].initial = task.title
        self.fields["description"].initial = task.description
        self.fields["priority"].initial = task.priority
        self.fields["due_date"].initial = task.due_date
        self.fields["status"].initial = task.status
        self.fields["assignee"].initial = str(task.assignee_id) if task.assignee_id else ""

    def clean_assignee(self):
        value = self.cleaned_data["assignee"]
        if not value:
            return None
        return self._members[value]
