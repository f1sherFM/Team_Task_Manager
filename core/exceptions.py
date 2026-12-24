class DomainError(Exception):
    """Base exception for domain-level validation and workflow failures."""


class DomainPermissionError(DomainError):
    """The actor is not authorized to perform this domain operation."""
