from django import forms
from django.utils.translation import gettext_lazy as _


class ProjectCreateForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=255)
    description = forms.CharField(label=_("Description"), widget=forms.Textarea, required=False)
