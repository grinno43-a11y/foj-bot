"""
web/ai_bridge.py
Web-side orchestrator that reuses the bot's LLM tool-calling pipeline
without Telegram objects.

The bot's ai_handler.handle_message drives the whole flow (system prompt,
tool rounds, claim enforcement, chat memory). We mirror it here but redirect
the final text into a per-request buffer instead of bot.send_message. The
bridge is created per request; the buffer is discarded after the response, so
concurrent web requests cannot cross-contaminate each other's output.

It accepts the real app.bot (for trigger_scan's background send) but that
path is rarely hit from the web.
"""
from __future__ import annotations

import asyncio
import json
from typing import Optional

from bot.ai import handler as ai_handler
from bot.ai import memory as ai_memory
from bot.services.access_control import role_for_user


class _BufferBot:
    """Minimal bot substitute: its send_message writes into a list buffer."""
    __slots__ = ("messages",)

    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send_message(self, *, chat_id: int, text: str, parse_mode: str | None = None):
        self.messages.append(str(text))
        return None

    async def send_chat_action(self, chat_id: int, action: str) -> None:
        return None


async def run_web_ai(chat_id: int, user_id: int, prompt: str, bot=None) -> dict:
    """Run one AI turn from the web and return the rendered reply text.

    Returns {"ok": bool, "text": str, "role": str}. `text` is the raw LLM
    markdown; the frontend renders it as Markdown. A tool result that would
    normally be sent separately (scan start acknowledgement) is returned as
    text too, so the web shows a complete answer.
    """
    role = role_for_user(user_id)
    if role not in {"admin", "subscriber"}:
        return {"ok": False, "text": "Your FOJ access is not active.", "role": role}

    if not (ai_handler.ai_client or ai_handler.fallback_client):
        return {"ok": False, "role": role,
                "text": "⚠️ The AI assistant is disabled or no AI_API_KEY is configured."}

    buffer_bot = _BufferBot()
    real_bot = bot if bot is not None else buffer_bot

    messages = ([{"role": "system", "content": ai_handler.get_system_prompt(chat_id, user_id)}]
                + list(ai_memory.get_history(chat_id))
                + [{"role": "user", "content": prompt}])
    try:
        response = await asyncio.to_thread(
            ai_handler._create_completion,
            messages=messages,
            tools=ai_handler._tools_for_user(user_id),
            tool_choice="auto",
            **ai_handler._generation_limits(),
        )
        ai_handler._log_llm("web_first", response)
        msg = response.choices[0].message
        tools_run: set[str] = set()
        tools_called: set[str] = set()
        tools_succeeded: set[str] = set()
        final_text, _ = await ai_handler._run_tool_rounds(
            messages, msg, chat_id, real_bot, None, tools_run,
            tools_called=tools_called, tools_succeeded=tools_succeeded,
        )
        if final_text:
            final_text = await ai_handler._enforce_claim(
                messages, final_text, chat_id, real_bot, tools_run, None,
                tools_called, tools_succeeded=tools_succeeded,
            )
            if not final_text.startswith("⚠️"):
                ai_memory.append_exchange(chat_id, prompt, final_text)
        return {"ok": True, "text": final_text or "", "role": role}
    except Exception as exc:
        return {"ok": False, "role": role,
                "text": f"⚠️ The AI service encountered an error: {type(exc).__name__}: {exc}"}


async def run_web_tool(tool_name: str, arguments: dict, user_id: int, chat_id: int,
                       bot=None) -> dict:
    """Execute a single tool directly and return its JSON-decoded result."""
    role = role_for_user(user_id)
    if role not in {"admin", "subscriber"}:
        return {"error": "Your FOJ access is not active."}
    buffer_bot = _BufferBot()
    real_bot = bot if bot is not None else buffer_bot
    raw = await ai_handler.execute_tool(
        tool_name, arguments, chat_id, real_bot,
        actor_id=user_id, message_id=None,
    )
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = {"raw": raw}
    return parsed
