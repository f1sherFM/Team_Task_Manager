from django.conf import settings
from django.db import models


class DemoSeedState(models.Model):
    """Provenance of the single local demo fixture, never inferred from names."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    workspace = models.OneToOneField(
        "workspaces.Workspace", related_name="+", null=True, on_delete=models.SET_NULL
    )
    owner_user = models.OneToOneField(
        settings.AUTH_USER_MODEL, related_name="+", null=True, on_delete=models.SET_NULL
    )
    admin_user = models.OneToOneField(
        settings.AUTH_USER_MODEL, related_name="+", null=True, on_delete=models.SET_NULL
    )
    member_user = models.OneToOneField(
        settings.AUTH_USER_MODEL, related_name="+", null=True, on_delete=models.SET_NULL
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="single_demo_seed_state"),
        ]
