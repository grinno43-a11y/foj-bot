"""
bot/ai/instruments.py
Instrument tools for the AI. The model supplies SEARCH INTENT; code owns
the catalog and validation. It never guesses a backend attribute name.

BULK OPERATIONS
---------------
add_instrument handles ONE name. Asking the model to add 28 pairs meant 28
separate calls, and it fabricated a success report instead of making them
(ADR-015 failure mode, watchlist variant). bulk_add_instruments and
clear_watchlist give it a single call that actually does the work, and both
return the READ-BACK watchlist so the reply can be grounded in verified
state rather than prose.
"""
from __future__ import annotations

import asyncio
import json

import data.symbol_catalog as catalog
import data.watchlist_manager as wl


TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "search_instruments",
        "description": ("Search the real MT5 symbol universe by descriptive "
                        "intent. Use this whenever the user names an instrument in their own "
                        "words (ustec, dj30, gold, cable, dax, nikkei, bitcoin, 'the French "
                        "index', 'US small caps'). Returns real symbols + backend attributes. "
                        "You do NOT need to know the backend naming convention."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Descriptive intent, e.g. 'US tech 100 nasdaq'."},
            "limit": {"type": "integer"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "add_instrument",
        "description": ("Resolve ONE name, LIVE-PROBE the feed, and only if real bars return, add "
                        "it to the watchlist permanently. Rejects duplicates and dead feeds. "
                        "For more than two names use bulk_add_instruments instead."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "bulk_add_instruments",
        "description": ("Add MANY instruments in ONE call. Each name is resolved and live-probed "
                        "individually; failures are reported per name and do not abort the rest. "
                        "Use this whenever the user asks for a list, a group, or 'the 28 pairs'. "
                        "Returns added/failed counts and the verified final watchlist. "
                        "Takes roughly one second per name because each is probed."),
        "parameters": {"type": "object", "properties": {
            "queries": {"type": "array", "items": {"type": "string"},
                        "description": "Every symbol to add, e.g. ['EURUSD','GBPUSD','USDJPY']."},
            "replace": {"type": "boolean",
                        "description": ("True to CLEAR the watchlist first (rebuild). "
                                        "Default false (append).")}},
            "required": ["queries"]}}},
    {"type": "function", "function": {
        "name": "clear_watchlist",
        "description": ("Remove EVERY instrument from the watchlist in one call. "
                        "Persists as empty. Returns the verified count afterwards."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "remove_instrument",
        "description": "Remove ONE instrument from the watchlist. Accepts aliases.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "browse_instruments",
        "description": ("List available instruments by category: fx, indices, metals, energy, "
                        "softs, crypto, equities. Use when the user asks what else they can trade."),
        "parameters": {"type": "object", "properties": {
            "category": {"type": "string"},
            "limit": {"type": "integer"}}, "required": ["category"]}}},
    {"type": "function", "function": {
        "name": "list_watchlist",
        "description": "Show every watched instrument with its backend mapping, category and tick size.",
        "parameters": {"type": "object", "properties": {}}}},
]


def _bulk(queries: list, replace: bool) -> str:
    """Runs in a worker thread. Each add is probe-gated by watchlist_manager."""
    names = [str(q).strip() for q in (queries or []) if str(q).strip()]
    cleared = None
    if replace:
        cleared = wl.clear_watchlist()

    added, failed = [], []
    for q in names:
        try:
            res = wl.add_symbol(q)
        except Exception as exc:
            failed.append({"query": q, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"})
            continue
        if res.get("added"):
            added.append({"query": q, "symbol": res.get("symbol"),
                          "instrument": res.get("instrument")})
        else:
            failed.append({"query": q, "reason": res.get("reason", "unknown"),
                           "detail": res.get("detail"),
                           "suggestions": [s["symbol"] for s in (res.get("suggestions") or [])][:4]})

    final = wl.list_watchlist()
    return json.dumps({
        "requested": len(names),
        "added_count": len(added),
        "failed_count": len(failed),
        "cleared_first": cleared,
        "added": added,
        "failed": failed,
        "watchlist_count": final["count"],
        "watchlist": [r["symbol"] for r in final["watchlist"]],
        "note": ("Report ONLY added_count / failed_count and watchlist_count from this "
                 "result. Do not claim any name that is not in 'added'."),
    })


async def dispatch(name: str, args: dict) -> str | None:
    """Return JSON if handled, else None so the caller falls through."""
    if name == "search_instruments":
        rows = await asyncio.to_thread(catalog.search, args.get("query", ""), int(args.get("limit", 10)))
        return json.dumps({"query": args.get("query"), "count": len(rows),
                           "total_universe": catalog.total_instruments(), "results": rows})

    if name == "add_instrument":
        return json.dumps(await asyncio.to_thread(wl.add_symbol, args.get("query", "")))

    if name == "bulk_add_instruments":
        return await asyncio.to_thread(
            _bulk, args.get("queries") or [], bool(args.get("replace"))
        )

    if name == "clear_watchlist":
        return json.dumps(await asyncio.to_thread(wl.clear_watchlist))

    if name == "remove_instrument":
        return json.dumps(await asyncio.to_thread(wl.remove_symbol, args.get("query", "")))

    if name == "browse_instruments":
        cat = (args.get("category") or "indices").lower().strip()
        if cat not in catalog.CATEGORIES:
            return json.dumps({"error": f"unknown category '{cat}'", "valid": list(catalog.CATEGORIES)})
        rows = await asyncio.to_thread(catalog.browse, cat, min(int(args.get("limit", 40)), 80))
        return json.dumps({"category": cat, "count": len(rows), "instruments": rows})

    if name == "list_watchlist":
        return json.dumps(await asyncio.to_thread(wl.list_watchlist))

    return None