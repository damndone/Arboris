"""Errors shared by the contract layer and everything that validates against it."""

from __future__ import annotations


class OperationValidationError(RuntimeError):
    """Raised when a registered operation proposal is structurally invalid."""


class WorkflowExecutionError(RuntimeError):
    """Raised when a workflow cannot safely continue or resume."""


class OperationRecordTransitionError(RuntimeError):
    """Raised when an operation record attempts an invalid state transition."""


class OperationClaimConflict(RuntimeError):
    """Raised when an operation cannot safely claim or bind an execution."""
