"""execution/base.py — Abstract execution interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    direction: str          # "BUY" | "SELL"
    volume: float
    entry_price: float | None = None  # None = market
    sl_price: float | None = None
    tp_price: float | None = None
    comment: str = ""
    magic: int = 0


@dataclass(frozen=True)
class OrderResult:
    success: bool
    ticket: int | None = None
    fill_price: float | None = None
    error: str | None = None
    raw_response: Any = None


@dataclass(frozen=True)
class Position:
    ticket: int
    symbol: str
    direction: str
    volume: float
    entry_price: float
    sl_price: float | None
    tp_price: float | None
    current_price: float
    profit: float
    swap: float
    magic: int
    comment: str


class Executor(ABC):
    """Abstract execution backend. Implementations: MT5, Copier, Simulator."""

    @abstractmethod
    async def initialize(self) -> None:
        """Connect to execution venue."""

    @abstractmethod
    async def shutdown(self) -> None:
        """Clean disconnect."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Verify connection is alive."""

    @abstractmethod
    async def place_order(self, request: OrderRequest) -> OrderResult:
        """Place a new order. Returns ticket on success."""

    @abstractmethod
    async def modify_position(self, ticket: int, sl: float | None = None, tp: float | None = None) -> OrderResult:
        """Modify SL/TP of open position."""

    @abstractmethod
    async def close_position(self, ticket: int, volume: float | None = None) -> OrderResult:
        """Close position fully or partially."""

    @abstractmethod
    async def get_positions(self, symbol: str | None = None) -> list[Position]:
        """Open positions, optionally filtered by symbol."""

    @abstractmethod
    async def get_account_info(self) -> dict[str, Any]:
        """Balance, equity, margin, free_margin, leverage, currency."""

    @abstractmethod
    async def get_symbol_info(self, symbol: str) -> dict[str, Any]:
        """Contract specs: point, digits, min/max volume, step, swap, margin currency."""

    # --- Optional helpers (default implementations delegate to above) ---
    async def place_market_order(self, symbol: str, direction: str, volume: float,
                                  sl: float | None = None, tp: float | None = None,
                                  comment: str = "", magic: int = 0) -> OrderResult:
        return await self.place_order(OrderRequest(
            symbol=symbol, direction=direction, volume=volume,
            entry_price=None, sl_price=sl, tp_price=tp,
            comment=comment, magic=magic,
        ))

    async def place_limit_order(self, symbol: str, direction: str, volume: float,
                                 price: float, sl: float | None = None, tp: float | None = None,
                                 comment: str = "", magic: int = 0) -> OrderResult:
        return await self.place_order(OrderRequest(
            symbol=symbol, direction=direction, volume=volume,
            entry_price=price, sl_price=sl, tp_price=tp,
            comment=comment, magic=magic,
        ))