"""Stable route identity for task URLs, independent of domain object lifetimes."""

import hashlib
from collections.abc import Sequence

from tasks.models import TaskUrlReservation


def task_url_digest(*, project, slug: str) -> str:
    # Each route component is a Django slug: slash is not a valid slug character.
    # Preserve case so this matches the exact, case-sensitive URL lookup contract.
    route = f"{project.workspace.slug}/{project.slug}/{slug}"
    return hashlib.sha256(route.encode("utf-8")).hexdigest()


def is_task_url_reserved(*, project, slug: str) -> bool:
    return TaskUrlReservation.objects.filter(
        url_digest=task_url_digest(project=project, slug=slug)
    ).exists()


def get_reserved_task_slugs(*, project, slugs: Sequence[str]) -> set[str]:
    digests = {task_url_digest(project=project, slug=slug): slug for slug in slugs}
    return {
        digests[digest]
        for digest in TaskUrlReservation.objects.filter(url_digest__in=digests).values_list(
            "url_digest", flat=True
        )
    }
