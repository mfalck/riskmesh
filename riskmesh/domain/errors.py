"""Domain errors shared by all tiers. The API maps them to HTTP status codes. They live in CoreMesh."""

from coremesh.errors import (
    AuthenticationError,
    ConflictError,
    DomainError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)

__all__ = ["AuthenticationError", "ConflictError", "DomainError", "NotFoundError", "PermissionDenied",
           "ValidationError"]
