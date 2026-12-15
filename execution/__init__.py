"""execution package — Pluggable execution backends."""

from execution.base import (
    Executor,
    OrderRequest,
    OrderResult,
    Position,
)

from execution.mt5_executor import MT5Executor

__all__ = [
    "Executor",
    "OrderRequest",
    "OrderResult",
    "Position",
    "MT5Executor",
]