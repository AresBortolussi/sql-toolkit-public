"""Domain-level error taxonomy for the SQL Toolkit platform.

Every error carries a stable ``code`` (machine-readable, for CLI/API/exit-code
mapping) and a human ``message``. Domain errors NEVER leak infrastructure detail
and are raised explicitly — the platform forbids silently swallowed exceptions.

These errors are pure-domain: they depend on nothing outside the standard
library and are safe to import from any layer.
"""

from __future__ import annotations


class DomainError(Exception):
    """Base class for all domain errors.

    Attributes:
        code: Stable machine-readable identifier (e.g. ``"schema.duplicate_column"``).
        message: Human-readable explanation.
    """

    code: str = "domain.error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class SchemaModelError(DomainError):
    """Raised when the intermediate schema model is structurally invalid."""

    code = "schema.model_error"


class DuplicateObjectError(SchemaModelError):
    """Raised when two objects share an identity that must be unique."""

    code = "schema.duplicate_object"


class UnresolvedReferenceError(SchemaModelError):
    """Raised when a foreign key references a table/column that does not exist."""

    code = "schema.unresolved_reference"


class DependencyGraphError(DomainError):
    """Base class for dependency-graph errors."""

    code = "graph.error"


class UnbreakableCycleError(DependencyGraphError):
    """Raised when a cyclic dependency cannot be resolved even by deferring FKs.

    This happens only when a strongly connected component contains a mandatory
    (NOT NULL, non-deferrable) foreign key edge that the target dialect cannot
    satisfy via ``ALTER TABLE ... ADD CONSTRAINT`` after row-less table creation.
    """

    code = "graph.unbreakable_cycle"
