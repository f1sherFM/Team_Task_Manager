from django import forms
from django.utils.translation import gettext_lazy as _

from workspaces.models import MembershipRole


class WorkspaceCreateForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=255)


class InvitationCreateForm(forms.Form):
    email = forms.EmailField(
        label=_("Email"),
    )
    role = forms.ChoiceField(
        label=_("Role"),
        choices=(
            (MembershipRole.ADMIN, _("Admin")),
            (MembershipRole.MEMBER, _("Member")),
        ),
    )


class MembershipRoleUpdateForm(forms.Form):
    role = forms.ChoiceField(
        label=_("Role"),
        choices=(
            (MembershipRole.ADMIN, _("Admin")),
            (MembershipRole.MEMBER, _("Member")),
        ),
    )


class OwnershipTransferForm(forms.Form):
    membership_id = forms.IntegerField(label=_("Membership ID"), min_value=1)
