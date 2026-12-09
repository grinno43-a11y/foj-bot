"""
bot/utils.py
Telegram delivery helpers.

PARSE-MODE CONTRACT
  safe_send -> PLAIN TEXT by default. Trade signals and lifecycle
               notifications are structured plain text. Sending them with
               parse_mode="Markdown" made Telegram reject any body with an
               unmatched '_' or '*', and the failure was swallowed — so
               M15_FVG and M15_INDUCEMENT signals were silently lost.
  safe_edit -> Status panels ARE authored in Markdown by the handlers, so
               Markdown is attempted first, with a stripped plain-text
               retry on entity rejection (error summaries embed backend
               names like I_USATECH_IDX_USD).

This helper is for interactive replies and scan progress. Durable lifecycle
notifications use bot.notifier + SQLite outbox, with classified retries and
persisted backoff. Ambiguous timeouts can still produce duplicates.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from datetime import datetime, timezone

from telegram.error import BadRequest, NetworkError, TimedOut


def utc_now():
    return datetime.now(timezone.utc)


def format_time():
    return utc_now().strftime("%Y-%m-%d %H:%M UTC")


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts = []
    def handle_data(self, data): self.parts.append(data)


def strip_html(text: str) -> str:
    parser = _HTMLText()
    try:
        parser.feed(str(text)); return "".join(parser.parts)
    except Exception:
        return re.sub(r"<[^>]*>", "", str(text))


def strip_markdown(text: str) -> str:
    """
    Remove Markdown emphasis without damaging instrument or model names.
    The italic rule is word-bounded, so I_USATECH_IDX_USD and M15_INDUCEMENT
    survive untouched.
    """
    if not text:
        return ""
    out = str(text)
    out = re.sub(r"```[a-zA-Z0-9_+-]*\n?", "", out)
    out = out.replace("`", "")
    out = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", r"\1 (\2)", out)
    out = re.sub(r"\*\*(.+?)\*\*", r"\1", out, flags=re.DOTALL)
    out = re.sub(r"__(.+?)__", r"\1", out, flags=re.DOTALL)
    out = re.sub(r"\*(.+?)\*", r"\1", out, flags=re.DOTALL)
    out = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", out)
    return out.strip()


async def safe_send(bot, chat_id, text, *, parse_mode=None, reply_markup=None) -> bool:
    """Plain text unless a caller explicitly opts into a parse mode."""
    body = "" if text is None else str(text)
    if not body.strip():
        return False

    attempts = [(body, parse_mode)]
    if parse_mode is not None:
        fallback = strip_html(body) if str(parse_mode).upper() == "HTML" else strip_markdown(body)
        attempts.append((fallback, None))

    for payload, mode in attempts:
        if not payload.strip():
            continue
        try:
            await bot.send_message(
                chat_id=chat_id, text=payload,
                parse_mode=mode, reply_markup=reply_markup,
            )
            return True
        except BadRequest as exc:
            print(f"Telegram send rejected (parse_mode={mode}): {exc}")
        except (TimedOut, NetworkError) as exc:
            print(f"Telegram delivery error: {exc}")
            return False
        except Exception as exc:
            print(f"Unexpected delivery error: {exc}")
            return False
    return False


async def safe_edit(bot, chat_id, message_id, text, reply_markup=None,
                    *, parse_mode="Markdown") -> bool:
    """Markdown first, plain-text fallback so progress is never dropped."""
    body = "" if text is None else str(text)
    if not body.strip():
        return False

    attempts = [(body, parse_mode)]
    if parse_mode is not None:
        fallback = strip_html(body) if str(parse_mode).upper() == "HTML" else strip_markdown(body)
        attempts.append((fallback, None))

    for payload, mode in attempts:
        if not payload.strip():
            continue
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=message_id, text=payload,
                reply_markup=reply_markup, parse_mode=mode,
            )
            return True
        except BadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return True
            print(f"Telegram edit rejected (parse_mode={mode}): {exc}")
        except (TimedOut, NetworkError) as exc:
            print(f"Telegram edit error: {exc}")
            return False
        except Exception as exc:
            print(f"Unexpected edit error: {exc}")
            return False
    return False
