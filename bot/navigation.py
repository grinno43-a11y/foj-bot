"""Reusable, per-user inline navigation for instrument catalog/watchlist."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
import data.symbol_catalog as catalog
import strategy.config as cfg
import data.watchlist_manager as wl

PAGE_SIZE = 12
SESSIONS: dict[tuple[int, int], dict] = {}
CATEGORY_LABELS = {
    "fx": "💱 Forex", "indices": "📊 Indices", "metals": "🥇 Metals",
    "energy": "⚡ Energies", "softs": "🌾 Soft commodities",
    "crypto": "₿ Crypto", "equities": "📈 Stocks & equities",
}


def _new(chat_id: int, user_id: int, kind: str) -> dict:
    session = {"id": uuid.uuid4().hex[:8], "chat_id": chat_id, "user_id": user_id,
               "kind": kind, "category": None, "group": None, "items": [], "page": 0}
    SESSIONS[(chat_id, user_id)] = session
    return session


def get_session(chat_id: int, user_id: int, sid: str):
    s = SESSIONS.get((chat_id, user_id))
    return s if s and s["id"] == sid else None


def start_navigation(chat_id: int, user_id: int, kind: str):
    s = _new(chat_id, user_id, kind)
    return s, render(s)


def _button_rows(buttons, width=2):
    rows, row = [], []
    for b in buttons:
        row.append(b)
        if len(row) == width:
            rows.append(row); row = []
    if row: rows.append(row)
    return rows


def render(s: dict):
    sid, kind = s["id"], s["kind"]
    rows = []
    if s["category"] is None:
        title = {"browse": "🌐 INSTRUMENT CATALOG", "add": "➕ ADD INSTRUMENT", "remove": "➖ REMOVE INSTRUMENT", "scan": "🎯 SELECT ASSET TO SCAN"}[kind]
        watched_rows = wl.list_watchlist()["watchlist"] if kind in {"remove", "scan"} else []
        watched_categories = {x["category"] for x in watched_rows}
        rows = _button_rows([InlineKeyboardButton(label, callback_data=f"nav:{sid}:cat:{cat}")
                             for cat, label in CATEGORY_LABELS.items()
                             if kind not in {"remove", "scan"} or cat in watched_categories])
        text = f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━\nSelect an asset class.\n\nAvailable instruments: <b>{catalog.total_instruments()}</b>" if kind in {"browse", "add"} else f"<b>{title}</b>\n━━━━━━━━━━━━━━━━━━━━\nChoose a category from your watchlist.\nWatched assets: <b>{len(cfg.ALL_PAIRS)}</b>"
    elif s["group"] is None:
        groups = s["groups"]
        rows = _button_rows([InlineKeyboardButton(f"{name} ({len(items)})", callback_data=f"nav:{sid}:grp:{i}")
                             for i, (name, items) in enumerate(groups.items())])
        rows.append([InlineKeyboardButton("◀ Categories", callback_data=f"nav:{sid}:back")])
        text = f"<b>{CATEGORY_LABELS[s['category']]}</b>\n━━━━━━━━━━━━━━━━━━━━\nSelect a group."
    else:
        items = s["items"]
        start = s["page"] * PAGE_SIZE
        page_items = items[start:start + PAGE_SIZE]
        rows = _button_rows([InlineKeyboardButton(x["symbol"], callback_data=f"nav:{sid}:item:{start+i}")
                             for i, x in enumerate(page_items)], 3)
        nav = []
        if s["page"] > 0: nav.append(InlineKeyboardButton("◀ Previous", callback_data=f"nav:{sid}:page:{s['page']-1}"))
        if start + PAGE_SIZE < len(items): nav.append(InlineKeyboardButton("Next ▶", callback_data=f"nav:{sid}:page:{s['page']+1}"))
        if nav: rows.append(nav)
        rows.append([InlineKeyboardButton("◀ Groups", callback_data=f"nav:{sid}:back")])
        text = (f"<b>{s['group']}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"Select an instrument · {len(items)} available · Page {s['page']+1}/{max(1, (len(items)+PAGE_SIZE-1)//PAGE_SIZE)}")
    rows.append([InlineKeyboardButton("✖ Close", callback_data=f"nav:{sid}:close")])
    return text, InlineKeyboardMarkup(rows)


def choose_category(s: dict, category: str):
    s["category"] = category
    grouped = catalog.grouped_browse(category)
    if s["kind"] in {"remove", "scan"}:
        watched = set(cfg.ALL_PAIRS)
        grouped = {g: [x for x in rows if x["symbol"] in watched] for g, rows in grouped.items()}
        grouped = {g: rows for g, rows in grouped.items() if rows}
    s["groups"] = grouped
    s["group"] = None
    return render(s)


def choose_group(s: dict, index: int):
    names = list(s["groups"])
    if not 0 <= index < len(names): return render(s)
    s["group"] = names[index]
    s["items"] = s["groups"][names[index]]
    s["page"] = 0
    return render(s)


def back(s: dict):
    if s["group"] is not None:
        s["group"] = None; s["items"] = []; s["page"] = 0
    else:
        s["category"] = None; s.pop("groups", None)
    return render(s)
