"""main.py wiring for /timezone (ADR-046).

timezone_cmd already had its own tests, but nothing proved main.py actually
registers it. Without the CommandHandler the command silently does nothing;
without the BotCommand it is invisible in Telegram's slash-menu.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("telegram")
pytest.importorskip("openai")

from telegram.ext import CommandHandler

import main
import strategy.config as cfg
from bot import timezone_cmd


class _FakeBuilder:
    def __init__(self, app):
        self._app = app

    def __getattr__(self, _name):          # token/request/post_init/proxy/...
        return lambda *a, **k: self

    def build(self):
        return self._app


class _FakeApp:
    def __init__(self):
        self.handlers = []
        self.bot_data = {}

    def add_handler(self, handler, *a, **k):
        self.handlers.append(handler)

    def add_error_handler(self, *a, **k):
        pass

    def run_polling(self, *a, **k):
        pass


@pytest.fixture
def registered_app(monkeypatch):
    """Run main.main() against a fake Application and return that fake."""
    import bot.scanner as scanner

    app = _FakeApp()
    monkeypatch.setattr(main, "TOKEN", "123:test-token")
    monkeypatch.setattr(main, "PROXY_URL", None)
    monkeypatch.setattr(main, "initialize_data", lambda: None)
    monkeypatch.setattr(main, "shutdown_data", lambda: None)
    monkeypatch.setattr(main, "HTTPXRequest", lambda **kw: object())
    monkeypatch.setattr(main, "Application",
                        SimpleNamespace(builder=lambda: _FakeBuilder(app)))
    # main()'s finally-block shuts the scanner executor down; a real shutdown
    # would break every later test that submits work to it.
    monkeypatch.setattr(scanner, "_executor",
                        SimpleNamespace(shutdown=lambda wait=False: None))
    main.main()
    return app


def _command_handlers(app):
    out = {}
    for h in app.handlers:
        if isinstance(h, CommandHandler):
            for name in h.commands:
                out.setdefault(name, []).append(h.callback)
    return out


def test_timezone_command_is_registered_exactly_once(registered_app):
    handlers = _command_handlers(registered_app)
    assert handlers.get("timezone") == [timezone_cmd.timezone_cmd]


def _run_post_init(monkeypatch):
    async def _idle(_app):
        return None

    for name in ("_outbox_loop", "_autoscan_loop", "_fast_monitor_loop",
                 "_economic_calendar_loop", "_health_watchdog_loop"):
        monkeypatch.setattr(main, name, _idle)
    monkeypatch.setattr(cfg, "TELEGRAM_ADMIN_IDS", {4242})

    calls = []

    class _Bot:
        async def set_my_commands(self, commands, scope=None):
            calls.append((scope, [c.command for c in commands]))

        async def set_chat_menu_button(self, **kwargs):
            pass

    app = SimpleNamespace(bot=_Bot(), bot_data={})
    asyncio.run(main._post_init(app))
    return calls


def test_timezone_is_in_public_and_admin_slash_menus(monkeypatch):
    calls = _run_post_init(monkeypatch)
    assert len(calls) == 2, "expected one public and one admin menu"
    for _scope, commands in calls:
        assert commands.count("timezone") == 1


def test_every_menu_command_has_a_registered_handler(monkeypatch, registered_app):
    """A BotCommand with no CommandHandler is a dead menu entry."""
    menu = set()
    for _scope, commands in _run_post_init(monkeypatch):
        menu.update(commands)
    missing = menu - set(_command_handlers(registered_app))
    assert not missing, f"menu entries without a handler: {sorted(missing)}"
