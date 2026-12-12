"""
bot/ai/memory.py

Two-tier AI memory.

SHORT-TERM  rolling transcript in state.AI_CHAT_HISTORY (RAM, capped; not portable)
LONG-TERM   provider-independent nickname + notes in SetupStore.meta under ai:*:<chat_id>

The durable memory block is injected into every provider request. We deliberately
do not persist a duplicate full transcript: provider APIs do not magically share
conversation state, and only explicit durable memories should survive a switch.

NICKNAME CASING — ADR-015 applied to identity
---------------------------------------------
The model once stored "shogun", was told names are proper nouns, agreed in
prose, and never called the tool — so the lowercase name survived a restart.
The claim guard in handler.py fixes the unrun-tool half. This module fixes
the casing half deterministically, at the single write choke point, so
/nickname, the AI tool and the claim guard cannot store different things.

Rule: capitalise only when the user expressed NO case intent (entirely
lowercase). Any uppercase character means they typed case deliberately
(iPhone, McDonald, SHOGUN) and it is preserved verbatim.
"""

from __future__ import annotations

import json
from typing import Optional

import bot.state as state

MAX_HISTORY_EXCHANGES = 15

_store = None
_store_failed = False


def _get_store():
    global _store, _store_failed
    if _store is not None:
        return _store
    if _store_failed:
        return None
    try:
        from data.setup_store import SetupStore
        _store = SetupStore()
    except Exception as exc:
        print(f"⚠️ ai_memory: SetupStore unavailable ({exc}); memory disabled.")
        _store_failed = True
        _store = None
    return _store


# ============================================================
# SHORT-TERM (RAM transcript)
# ============================================================

def get_history(chat_id: int) -> list[dict]:
    return state.AI_CHAT_HISTORY.get(chat_id, [])


def append_history(chat_id: int, role: str, content: str) -> None:
    if not content:
        return
    hist = state.AI_CHAT_HISTORY.setdefault(chat_id, [])
    hist.append({"role": role, "content": content})
    if len(hist) > MAX_HISTORY_MESSAGES:
        del hist[: len(hist) - MAX_HISTORY_MESSAGES]




def append_exchange(chat_id: int, user_content: str, assistant_content: str) -> None:
    """Append one completed user/assistant turn as an indivisible unit.

    The short-term transcript remains process-local. Only complete exchanges
    are retained, so a failed provider request cannot leave an orphan user turn
    that later providers mistake for a completed conversation.
    """
    if not user_content or not assistant_content:
        return
    hist = state.AI_CHAT_HISTORY.setdefault(chat_id, [])
    # Normalize any legacy/incomplete in-memory entries to complete user/assistant
    # pairs before adding the new exchange.
    pairs = []
    for index in range(0, len(hist) - 1, 2):
        user_msg, assistant_msg = hist[index:index + 2]
        if user_msg.get("role") == "user" and assistant_msg.get("role") == "assistant":
            pairs.append((user_msg, assistant_msg))
    pairs.append((
        {"role": "user", "content": user_content},
        {"role": "assistant", "content": assistant_content},
    ))
    kept = pairs[-MAX_HISTORY_EXCHANGES:]
    state.AI_CHAT_HISTORY[chat_id] = [message for pair in kept for message in pair]


def clear_history(chat_id: int) -> None:
    """
    Wipe the rolling transcript. Called on an identity change: leaving 15
    turns of the bot using its OLD name in context will out-vote a single
    system line and the model keeps answering to the old name.
    """
    state.AI_CHAT_HISTORY.pop(chat_id, None)


def history_len(chat_id: int) -> int:
    return len(state.AI_CHAT_HISTORY.get(chat_id, []))


# ============================================================
# LONG-TERM (SQLite meta)
# ============================================================

def _key(chat_id: int, field: str) -> str:
    return f"ai:{field}:{chat_id}"


def normalize_nickname(name: str, *, preserve_case: bool = False) -> str:
    """
    Proper-noun capitalisation, applied ONLY when the user expressed no
    case intent.

    - whitespace collapsed
    - preserve_case=True  -> returned verbatim (quoted /nickname, or the
      AI tool's preserve_case flag)
    - ANY uppercase char  -> returned verbatim. The user demonstrably typed
      case deliberately: iPhone, McDonald, SHOGUN. We do not fight that.
    - entirely lowercase  -> capitalise the first letter of each
      space-separated word, leaving the rest of each word alone.

    Deliberate limit: splitting is on spaces only, so "mary-jane" becomes
    "Mary-jane", not "Mary-Jane". Use quotes for exact casing.
    """
    name = " ".join((name or "").split())
    if not name or preserve_case:
        return name
    if any(c.isupper() for c in name):
        return name
    return " ".join(w[:1].upper() + w[1:] for w in name.split(" "))


def get_nickname(chat_id: int) -> Optional[str]:
    store = _get_store()
    if store is None:
        return None
    val = store.get_meta(_key(chat_id, "nickname"))
    val = (val or "").strip()
    return val or None


def set_nickname(chat_id: int, name: str, *, preserve_case: bool = False) -> bool:
    """
    Overwrites any existing nickname (meta is an upsert).

    Casing is normalised HERE, not in the callers, so every write path
    agrees. Callers should read back get_nickname() to report what was
    actually stored rather than what was requested.
    """
    store = _get_store()
    name = normalize_nickname(name, preserve_case=preserve_case)
    if store is None or not name:
        return False
    store.set_meta(_key(chat_id, "nickname"), name[:64])
    return True


def clear_nickname(chat_id: int) -> bool:
    store = _get_store()
    if store is None:
        return False
    store.set_meta(_key(chat_id, "nickname"), "")
    return True


def get_notes(chat_id: int) -> list[str]:
    store = _get_store()
    if store is None:
        return []
    raw = store.get_meta(_key(chat_id, "notes"))
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def add_note(chat_id: int, note: str) -> bool:
    store = _get_store()
    note = (note or "").strip()
    if store is None or not note:
        return False
    notes = get_notes(chat_id)
    if note in notes:
        return True
    notes.append(note[:300])
    store.set_meta(_key(chat_id, "notes"), json.dumps(notes[-40:]))
    return True


def clear_notes(chat_id: int) -> bool:
    store = _get_store()
    if store is None:
        return False
    store.set_meta(_key(chat_id, "notes"), "[]")
    return True


def storage_ok() -> bool:
    return _get_store() is not None


# ============================================================
# SYSTEM-PROMPT INJECTION
# ============================================================

def build_memory_block(chat_id: int) -> str:
    nick = get_nickname(chat_id)
    notes = get_notes(chat_id)
    lines = []

    if nick:
        lines.append(
            f"Your CURRENT nickname is: {nick}. Use this name for yourself, "
            f"spelled and capitalised exactly as written here."
        )
        lines.append(
            "If the user asks to change, rename, or replace your nickname, you MUST "
            "call the set_nickname tool with the NEW name. It overwrites the old one. "
            "Do not just agree in prose — the change only exists once the tool runs. "
            "Never keep using a previous name after a change."
        )
    else:
        lines.append(
            "You have no nickname yet. If the user gives you one, you MUST call the "
            "set_nickname tool. Agreeing in prose does not save it."
        )

    lines.append(
        "Nicknames are stored in proper-noun case automatically when typed in flat "
        "lowercase (shogun -> Shogun). Names that already contain capitals are kept "
        "verbatim. Pass preserve_case=true ONLY if the user explicitly asks for exact, "
        "lowercase or stylised casing. Report the name the tool returns, not the one "
        "the user typed."
    )

    if notes:
        joined = "\n".join(f"  - {n}" for n in notes)
        lines.append(f"Long-term memory about this user:\n{joined}")
    else:
        lines.append(
            "No durable notes yet. Use the remember tool when the user states a "
            "lasting preference or fact."
        )

    return "\n".join(lines)