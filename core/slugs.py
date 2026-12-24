from collections.abc import Callable

from django.db import IntegrityError, transaction
from django.utils.text import slugify


def generate_slug(value: str) -> str:
    return slugify(value).strip("-")


def generate_unique_slug(
    *,
    model,
    value: str,
    slug_field: str = "slug",
    scope: dict | None = None,
    is_reserved: Callable[[str], bool] | None = None,
) -> str:
    base_slug = generate_slug(value) or "item"
    max_length = model._meta.get_field(slug_field).max_length
    slug = base_slug[:max_length].rstrip("-")
    counter = 2
    filters = scope or {}

    while model.objects.filter(**filters, **{slug_field: slug}).exists() or (
        is_reserved is not None and is_reserved(slug)
    ):
        suffix = f"-{counter}"
        slug = f"{base_slug[:max_length - len(suffix)].rstrip('-')}{suffix}"
        counter += 1

    return slug


def create_with_unique_slug(
    *,
    model,
    value: str,
    create_kwargs: dict,
    slug_field: str = "slug",
    scope: dict | None = None,
    max_attempts: int = 8,
    is_reserved: Callable[[str], bool] | None = None,
    reserve_slug: Callable[[str], None] | None = None,
):
    last_error = None

    for _ in range(max_attempts):
        slug = generate_unique_slug(
            model=model,
            value=value,
            slug_field=slug_field,
            scope=scope,
            is_reserved=is_reserved,
        )
        try:
            with transaction.atomic():
                # Reservation and domain row are one claim; rollback both if either
                # insert loses a uniqueness race or raises an integrity error.
                if reserve_slug is not None:
                    reserve_slug(slug)
                return model.objects.create(**create_kwargs, **{slug_field: slug})
        except IntegrityError as exc:
            last_error = exc

    if last_error is not None:
        raise last_error
