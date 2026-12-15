"""execution/mt5_executor.py — MT5 implementation of Executor."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from execution.base import Executor, OrderRequest, OrderResult, Position

logger = logging.getLogger(__name__)

try:
    import MetaTrader5 as mt5
except ImportError:
    from data.providers import mt5_bridge as mt5


class MT5Executor(Executor):
    """Live MT5 order execution."""

    def __init__(self, magic: int = 123456, comment_prefix: str = "FOJ"):
        self.magic = magic
        self.comment_prefix = comment_prefix
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized and await self.health_check():
            return
        # MT5 initialize is sync; run in thread if needed
        import asyncio
        await asyncio.to_thread(self._init_sync)
        self._initialized = True

    def _init_sync(self) -> None:
        for attempt in range(3):
            if mt5.initialize():
                return
        raise RuntimeError(f"MT5 init failed: {mt5.last_error()}")

    async def shutdown(self) -> None:
        import asyncio
        await asyncio.to_thread(mt5.shutdown)
        self._initialized = False

    async def health_check(self) -> bool:
        import asyncio
        return await asyncio.to_thread(self._health_sync)

    def _health_sync(self) -> bool:
        info = mt5.terminal_info()
        return bool(info and getattr(info, "connected", False))

    async def place_order(self, request: OrderRequest) -> OrderResult:
        import asyncio
        return await asyncio.to_thread(self._place_sync, request)

    def _place_sync(self, request: OrderRequest) -> OrderResult:
        symbol = self._resolve_symbol(request.symbol)
        if not mt5.symbol_select(symbol, True):
            return OrderResult(False, error=f"Symbol select failed: {mt5.last_error()}")

        info = mt5.symbol_info(symbol)
        if not info:
            return OrderResult(False, error="Symbol info unavailable")

        # Normalize volume
        vol = self._normalize_volume(symbol, request.volume)
        if vol <= 0:
            return OrderResult(False, error="Invalid volume after normalization")

        # Determine order type
        tick = mt5.symbol_info_tick(symbol)
        if not tick:
            return OrderResult(False, error="No tick data")

        is_buy = request.direction.upper() == "BUY"
        order_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
        price = tick.ask if is_buy else tick.bid

        if request.entry_price is not None:
            # Limit/stop order
            if is_buy:
                order_type = mt5.ORDER_TYPE_BUY_LIMIT if request.entry_price < price else mt5.ORDER_TYPE_BUY_STOP
            else:
                order_type = mt5.ORDER_TYPE_SELL_LIMIT if request.entry_price > price else mt5.ORDER_TYPE_SELL_STOP
            price = request.entry_price

        sl = request.sl_price if request.sl_price is not None else 0.0
        tp = request.tp_price if request.tp_price is not None else 0.0

        req = {
            "action": mt5.TRADE_ACTION_DEAL if request.entry_price is None else mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": vol,
            "type": order_type,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": 20,
            "magic": self.magic,
            "comment": f"{self.comment_prefix}:{request.comment}"[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        result = mt5.order_send(req)
        if result is None:
            return OrderResult(False, error=f"order_send returned None: {mt5.last_error()}")

        if result.retcode != mt5.TRADE_RETCODE_DONE:
            return OrderResult(
                False,
                ticket=result.order if result.order else None,
                error=f"Retcode {result.retcode}: {result.comment}",
                raw_response=result,
            )

        return OrderResult(
            success=True,
            ticket=result.order,
            fill_price=result.price,
            raw_response=result,
        )

    async def modify_position(self, ticket: int, sl: float | None = None, tp: float | None = None) -> OrderResult:
        import asyncio
        return await asyncio.to_thread(self._modify_sync, ticket, sl, tp)

    def _modify_sync(self, ticket: int, sl: float | None, tp: float | None) -> OrderResult:
        pos = mt5.positions_get(ticket=ticket)
        if not pos:
            return OrderResult(False, error=f"Position {ticket} not found")
        pos = pos[0]

        req = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": pos.symbol,
            "sl": sl if sl is not None else pos.sl,
            "tp": tp if tp is not None else pos.tp,
        }
        result = mt5.order_send(req)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            return OrderResult(False, error=f"Modify failed: {getattr(result, 'comment', mt5.last_error())}")
        return OrderResult(success=True, ticket=ticket)

    async def close_position(self, ticket: int, volume: float | None = None) -> OrderResult:
        import asyncio
        return await asyncio.to_thread(self._close_sync, ticket, volume)

    def _close_sync(self, ticket: int, volume: float | None) -> OrderResult:
        pos = mt5.positions_get(ticket=ticket)
        if not pos:
            return OrderResult(False, error=f"Position {ticket} not found")
        pos = pos[0]

        vol = volume if volume is not None else pos.volume
        vol = self._normalize_volume(pos.symbol, vol)

        tick = mt5.symbol_info_tick(pos.symbol)
        if not tick:
            return OrderResult(False, error="No tick for close")

        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "position": ticket,
            "symbol": pos.symbol,
            "volume": vol,
            "type": mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY,
            "price": tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask,
            "deviation": 20,
            "magic": self.magic,
            "comment": f"{self.comment_prefix}:close",
        }
        result = mt5.order_send(req)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            return OrderResult(False, error=f"Close failed: {getattr(result, 'comment', mt5.last_error())}")
        return OrderResult(success=True, ticket=ticket, fill_price=result.price)

    async def get_positions(self, symbol: str | None = None) -> list[Position]:
        import asyncio
        return await asyncio.to_thread(self._positions_sync, symbol)

    def _positions_sync(self, symbol: str | None) -> list[Position]:
        if symbol:
            raw = mt5.positions_get(symbol=self._resolve_symbol(symbol))
        else:
            raw = mt5.positions_get()
        if not raw:
            return []

        out = []
        for p in raw:
            tick = mt5.symbol_info_tick(p.symbol)
            cur_price = tick.last if tick and tick.last else (tick.bid if p.type == mt5.ORDER_TYPE_BUY else tick.ask) if tick else p.price_open
            out.append(Position(
                ticket=p.ticket,
                symbol=p.symbol,
                direction="BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                volume=p.volume,
                entry_price=p.price_open,
                sl_price=p.sl if p.sl > 0 else None,
                tp_price=p.tp if p.tp > 0 else None,
                current_price=cur_price,
                profit=p.profit,
                swap=p.swap,
                magic=p.magic,
                comment=p.comment or "",
            ))
        return out

    async def get_account_info(self) -> dict[str, Any]:
        import asyncio
        return await asyncio.to_thread(self._account_sync)

    def _account_sync(self) -> dict[str, Any]:
        info = mt5.account_info()
        if not info:
            return {}
        return {
            "balance": info.balance,
            "equity": info.equity,
            "margin": info.margin,
            "free_margin": info.margin_free,
            "leverage": info.leverage,
            "currency": info.currency,
            "login": info.login,
            "server": info.server,
        }

    async def get_symbol_info(self, symbol: str) -> dict[str, Any]:
        import asyncio
        return await asyncio.to_thread(self._symbol_sync, symbol)

    def _symbol_sync(self, symbol: str) -> dict[str, Any]:
        sym = self._resolve_symbol(symbol)
        info = mt5.symbol_info(sym)
        if not info:
            return {}
        return {
            "point": info.point,
            "digits": info.digits,
            "volume_min": info.volume_min,
            "volume_max": info.volume_max,
            "volume_step": info.volume_step,
            "swap_long": info.swap_long,
            "swap_short": info.swap_short,
            "margin_currency": info.currency_margin,
            "trade_mode": info.trade_mode,
        }

    # --- Helpers ---
    def _resolve_symbol(self, symbol: str) -> str:
        from data.market_data import resolve_symbol
        return resolve_symbol(symbol)

    def _normalize_volume(self, symbol: str, volume: float) -> float:
        info = mt5.symbol_info(self._resolve_symbol(symbol))
        if not info:
            return volume
        step = info.volume_step or 0.01
        mn = info.volume_min or 0.01
        mx = info.volume_max or 100.0
        vol = max(mn, min(mx, round(volume / step) * step))
        return round(vol, int(round(-1 * (step.as_integer_ratio()[1]).bit_length())) if step < 1 else 2)