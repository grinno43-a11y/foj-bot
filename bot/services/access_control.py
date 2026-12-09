"""Telegram role checks and access decorators.

Roles:
  admin      operator configured in TELEGRAM_ADMIN_IDS
  subscriber customer with a currently active paid/trial entitlement
  none       no current entitlement

All permission checks use Telegram's numeric user ID, never username or chat
text. The guard is applied to slash commands, callbacks and AI tool execution.
"""
from __future__ import annotations

from functools import wraps

import strategy.config as cfg
from data.access_store import role_for_user as _stored_role


def role_for_user(user_id: int | None) -> str:
    if user_id is None:
        return "none"
    return _stored_role(int(user_id), cfg.TELEGRAM_ADMIN_IDS)


def is_admin(user_id: int | None) -> bool:
    return role_for_user(user_id) == "admin"


def has_access(user_id: int | None) -> bool:
    return role_for_user(user_id) in {"admin", "subscriber"}


def _guard(required: str):
    def decorate(func):
        @wraps(func)
        async def wrapped(update, context, *args, **kwargs):
            user = getattr(update, "effective_user", None)
            user_id = getattr(user, "id", None)
            role = role_for_user(user_id)
            allowed = role == "admin" if required == "admin" else role in {"admin", "subscriber"}
            if not allowed:
                message = getattr(update, "effective_message", None)
                if message is not None:
                    if required == "admin":
                        await message.reply_text("⛔ This operation is restricted to FOJ administrators.")
                    else:
                        await message.reply_text(
                            "🔒 FOJ access is not active for this Telegram account. "
                            "Contact the bot administrator to activate a subscription."
                        )
                query = getattr(update, "callback_query", None)
                if query is not None:
                    try:
                        await query.answer("Subscription required.", show_alert=True)
                    except Exception:
                        pass
                return None
            # Interactive commands for every role are private-chat only. An
            # operator-owned broadcast destination can be configured separately
            # through FOJ_ALERT_CHAT_ID; user commands never run in public groups.
            chat = getattr(update, "effective_chat", None)
            if chat is not None and getattr(chat, "type", None) != "private":
                message = getattr(update, "effective_message", None)
                if message is not None:
                    await message.reply_text("Please use FOJ in a private chat.")
                return None
            return await func(update, context, *args, **kwargs)
        return wrapped
    return decorate


admin_required = _guard("admin")
subscriber_required = _guard("subscriber")
