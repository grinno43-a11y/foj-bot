"""
bot/ai/format.py
Telegram-safe rendering for LLM output.

LLMs emit Markdown by habit. Telegram supports only a small HTML subset
(<b>, <i>, <s>, <code>, <pre>, <a>) and rejects malformed entities with
"Can't parse entities". Relying on the model to emit valid HTML is not
reliable, so we convert deterministically and fall back to plain text.

Pipeline:
  1. Protect fenced/inline code from transformation
  2. Escape &, <, > in the remaining prose
  3. Convert Markdown constructs to the supported HTML subset
  4. Restore code as <pre>/<code>
  5. Chunk to Telegram's 4096-char limit without splitting a <pre> block
"""
from __future__ import annotations

import html
import re

# Telegram hard limit is 4096; leave headroom for tag repair on chunk edges.
MAX_MESSAGE_CHARS = 3800

_RULE = "─" * 16

_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n?(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def _protect_code(text: str) -> tuple[str, list[str]]:
    """Replace code spans with null-delimited placeholders."""
    vault: list[str] = []

    def _fence(m: re.Match) -> str:
        vault.append("<pre>" + html.escape(m.group(1).strip("\n")) + "</pre>")
        return f"\x00{len(vault) - 1}\x00"

    def _inline(m: re.Match) -> str:
        vault.append("<code>" + html.escape(m.group(1)) + "</code>")
        return f"\x00{len(vault) - 1}\x00"

    text = _FENCE_RE.sub(_fence, text)
    text = _INLINE_CODE_RE.sub(_inline, text)
    return text, vault


def _restore_code(text: str, vault: list[str]) -> str:
    for i, block in enumerate(vault):
        text = text.replace(f"\x00{i}\x00", block)
    return text


def markdown_to_telegram_html(text: str) -> str:
    """Convert common Markdown to Telegram's supported HTML subset."""
    if not text:
        return ""

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text, vault = _protect_code(text)

    # Escape prose BEFORE injecting our own tags.
    text = html.escape(text, quote=False)

    # Horizontal rules (---, ***, ___) -> a visual divider.
    text = re.sub(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$", _RULE, text, flags=re.MULTILINE)

    # ATX headings: Telegram has no <h1>, so bold them and drop the hashes.
    def _heading(m: re.Match) -> str:
        inner = m.group(1).strip()
        inner = re.sub(r"\*\*(.+?)\*\*", r"\1", inner)
        inner = inner.strip("# ").strip()
        return f"<b>{inner}</b>" if inner else ""

    text = re.sub(r"^[ \t]*#{1,6}[ \t]*(.+?)[ \t]*#*[ \t]*$", _heading, text, flags=re.MULTILINE)

    # Links [label](url)
    text = re.sub(
        r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)",
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        text,
    )

    # Bold, then italic (order matters: ** before *).
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.DOTALL)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text, flags=re.DOTALL)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<i>\1</i>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text, flags=re.DOTALL)

    # Blockquotes -> italic line with a bar.
    text = re.sub(r"^[ \t]*&gt;[ \t]*(.*)$", r"▏<i>\1</i>", text, flags=re.MULTILINE)

    # Unordered bullets -> a real bullet character.
    text = re.sub(r"^([ \t]*)[-*+][ \t]+", r"\1• ", text, flags=re.MULTILINE)

    # Collapse 3+ blank lines.
    text = re.sub(r"\n{3,}", "\n\n", text)

    return _restore_code(text, vault).strip()


def strip_markup(text: str) -> str:
    """Plain-text fallback: remove tags, unescape entities, drop Markdown noise."""
    if not text:
        return ""
    text = _FENCE_RE.sub(lambda m: m.group(1), text)
    text = text.replace("`", "")
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"^[ \t]*#{1,6}[ \t]*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$", _RULE, text, flags=re.MULTILINE)
    text = re.sub(r"^([ \t]*)[-*+][ \t]+", r"\1• ", text, flags=re.MULTILINE)
    return text.strip()


def chunk_html(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """
    Split on line boundaries. If a chunk ends inside a <pre> block, close it
    and reopen in the next chunk so every message is independently valid.
    """
    if len(text) <= limit:
        return [text] if text else []

    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    in_pre = False

    def _flush() -> None:
        nonlocal buf, size, in_pre
        if not buf:
            return
        body = "\n".join(buf)
        if in_pre:
            body += "</pre>"
        chunks.append(body)
        buf, size = [], 0

    for line in text.split("\n"):
        # +1 for the newline we will join with.
        if size + len(line) + 1 > limit and buf:
            _flush()
            if in_pre:
                buf.append("<pre>")
                size += 5
        buf.append(line)
        size += len(line) + 1
        # Track pre state across this line.
        opens = line.count("<pre>")
        closes = line.count("</pre>")
        if opens > closes:
            in_pre = True
        elif closes > opens:
            in_pre = False

    _flush()
    return [c for c in chunks if c.strip()]


async def send_ai_text(bot, chat_id: int, text: str, *, reply_to=None) -> bool:
    """
    Render and deliver AI output. HTML first; on entity-parse failure,
    retry as plain text so the user always gets the answer.
    """
    rendered = markdown_to_telegram_html(text)
    if not rendered:
        return False

    ok = True
    for part in chunk_html(rendered):
        sent = False
        try:
            if reply_to is not None:
                await reply_to.reply_text(part, parse_mode="HTML")
            else:
                await bot.send_message(chat_id=chat_id, text=part, parse_mode="HTML")
            sent = True
        except Exception as exc:
            # BadRequest (bad entities), TimedOut, NetworkError — all land here.
            print(f"AI HTML send failed ({type(exc).__name__}); retrying as plain text.")
        if sent:
            continue

        plain = strip_markup(part)
        if not plain:
            ok = False
            continue
        try:
            if reply_to is not None:
                await reply_to.reply_text(plain)
            else:
                await bot.send_message(chat_id=chat_id, text=plain)
        except Exception as exc:
            print(f"AI plain-text send also failed: {type(exc).__name__}: {exc}")
            ok = False
    return ok