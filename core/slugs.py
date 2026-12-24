from collections.abc import Callable, Sequence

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
    get_reserved_slugs: Callable[[Sequence[str]], set[str]] | None = None,
) -> str:
    base_slug = generate_slug(value) or "item"
    max_length = model._meta.get_field(slug_field).max_length
    filters = scope or {}
    candidates = [base_slug[:max_length].rstrip("-")]
    counter = 2
    while True:
        taken = set(
            model.objects.filter(**filters, **{f"{slug_field}__in": candidates})
            .values_list(slug_field, flat=True)
        )
        if get_reserved_slugs is not None:
            taken.update(get_reserved_slugs(candidates))
        for slug in candidates:
            if slug not in taken:
                return slug

        # Probe the usual unsuffixed slug first, then bound SQL parameter count
        # by searching 32 suffixes at a time even for long reservation histories.
        candidates = []
        for number in range(counter, counter + 32):
            suffix = f"-{number}"
            candidates.append(f"{base_slug[:max_length - len(suffix)].rstrip('-')}{suffix}")
        counter += 32


def create_with_unique_slug(
    *,
    model,
    value: str,
    create_kwargs: dict,
    slug_field: str = "slug",
    scope: dict | None = None,
    max_attempts: int = 8,
    get_reserved_slugs: Callable[[Sequence[str]], set[str]] | None = None,
    reserve_slug: Callable[[str], None] | None = None,
):
    last_error = None

    for _ in range(max_attempts):
        slug = generate_unique_slug(
            model=model,
            value=value,
            slug_field=slug_field,
            scope=scope,
            get_reserved_slugs=get_reserved_slugs,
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
