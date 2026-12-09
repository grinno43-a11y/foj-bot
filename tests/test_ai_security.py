import asyncio
import json

import pytest

# This module exercises the AI adapter; the pure strategy suite can still run
# without installing the optional messaging/LLM runtime dependencies.
pytest.importorskip("telegram")
pytest.importorskip("openai")

import bot.ai.handler as ai_handler

def _tool_names(user_id):
    return {
        item["function"]["name"]
        for item in ai_handler._tools_for_user(user_id)
    }


def test_subscriber_is_not_offered_admin_tools(monkeypatch):
    monkeypatch.setattr(ai_handler, "is_admin", lambda user_id: False)
    names = _tool_names(222)
    assert "watchlist_action" not in names
    assert "manage_subscription" not in names
    assert "list_customers" not in names
    assert "get_recent_admin_actions" not in names
    assert "get_system_status" not in names
    assert "trigger_scan" in names
    assert "get_active_setups" in names
    assert "manage_alerts" in names


def test_admin_receives_admin_tools(monkeypatch):
    monkeypatch.setattr(ai_handler, "is_admin", lambda user_id: user_id == 111)
    names = _tool_names(111)
    assert "watchlist_action" in names
    assert "manage_subscription" in names
    assert "list_customers" in names
    assert "get_recent_admin_actions" in names
    assert "get_system_status" in names


def test_service_layer_blocks_subscriber_even_if_admin_tool_is_called(monkeypatch):
    monkeypatch.setattr(ai_handler, "role_for_user", lambda user_id: "subscriber")
    result = asyncio.run(ai_handler.execute_tool(
        "manage_subscription", {"action": "grant", "user_id": 777},
        chat_id=222, bot=None, actor_id=222,
    ))
    payload = json.loads(result)
    assert "error" in payload
    assert "Administrator" in payload["error"]
